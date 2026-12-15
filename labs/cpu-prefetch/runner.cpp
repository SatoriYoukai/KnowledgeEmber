// ke-llama-lab: local one-turn test only, never a server. Linked with b13267's
// libllama, JSON adapter and Jinja interpreter. See load-prefetch.diff and expert.diff for the local patches.
#define NOMINMAX
#include <windows.h>
#include <cpuid.h>
#include <fcntl.h>
#include <io.h>
#include "llama.h"
#include "json.h"
#include "jinja/parser.h"
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#if defined(KE_TRIAL_EXPERT)
#define KE_VARIANT "expert"
extern "C" int ke_lab_expert_details;
#else
#define KE_VARIANT "sched4"
#endif

bool ke_lab_prefetch_on_load = false;
using std::string;
using clock_type = std::chrono::steady_clock;
static const auto started = clock_type::now();
static int verbosity = 5;
static bool evaluation = false;
static std::atomic<size_t> library_log_bytes{0};

static void check(bool value, const char * error) {
    if (!value) throw std::runtime_error(error);
}

static double seconds() {
    return std::chrono::duration<double>(clock_type::now() - started).count();
}

static void event(const char * name) {
    if (verbosity >= 3) {
        std::fprintf(stderr,"KE_EVENT %s t=%.6f\n", name, seconds());
        std::fflush(stderr);
    }
}

static void logger(ggml_log_level level, const char * text, void *) {
    static thread_local int last = 3;
    if (level != GGML_LOG_LEVEL_CONT) {
        last = level == GGML_LOG_LEVEL_DEBUG ? 5 : level == GGML_LOG_LEVEL_INFO ? 3 :
               level == GGML_LOG_LEVEL_WARN ? 2 : level == GGML_LOG_LEVEL_ERROR ? 1 : 0;
    }
    if (last <= verbosity) {
        if (evaluation) {
            // Keep lifecycle events separate from verbose library diagnostics.
            // Allow for Windows CRLF expansion under the existing 8 MiB pipe limit.
            constexpr size_t cap = 2 * 1024 * 1024;
            const size_t n = std::strlen(text);
            const size_t used = library_log_bytes.fetch_add(n, std::memory_order_relaxed);
            if (used > cap || n > cap - used) {
                if (used <= cap) std::fputs("KE_LOG library_truncated=1\n", stderr);
                return;
            }
        }
        std::fputs(text, stderr);
        std::fflush(stderr);
    }
}

static string utf8(const wchar_t * value) {
    int n = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value, -1, nullptr, 0, nullptr, nullptr);
    check(n > 0, "Invalid UTF-16 argument");
    string s(size_t(n), '\0');
    check(WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value, -1, &s[0], n, nullptr, nullptr) == n,
          "UTF-8 conversion failed");
    s.pop_back();
    return s;
}

static void cpu_gate() {
    unsigned a,b,c,d;
    const unsigned ecx = (1u<<0)|(1u<<9)|(1u<<12)|(1u<<19)|(1u<<20)|(1u<<23)|(1u<<26)|(1u<<27)|(1u<<28)|(1u<<29);
    const unsigned ebx = (1u<<5)|(1u<<8);
    check(__get_cpuid_count(1,0,&a,&b,&c,&d) && (c & ecx) == ecx, "Need SSE4.2, POPCNT, AVX, OSXSAVE, FMA and F16C");
    check(__get_cpuid_count(7,0,&a,&b,&c,&d) && (b & ebx) == ebx, "Need AVX2 and BMI2");
    check(IsProcessorFeaturePresent(17) && IsProcessorFeaturePresent(39) && IsProcessorFeaturePresent(40) &&
          (GetEnabledXStateFeatures() & 6) == 6, "Windows AVX2/XMM/YMM state unavailable");
}

struct options {
    std::vector<string> files;
    string question = utf8(L"有8张纸，送出3张，还剩几张？只回答数字。");
    int threads = 3, batch_threads = 0, context = 512, batch = 64, ubatch = 64, predict = 8;
    bool prefetch = false;
};

static options parse(const std::vector<string> & args) {
    options o;
    bool context_set = false, predict_set = false;
    for (size_t i=0; i<args.size(); ++i) {
        const string & key = args[i];
        auto value = [&]() -> const string & {
            check(++i < args.size() && !args[i].empty(), "Missing option value");
            return args[i];
        };
        auto number = [&](int low, int high) {
            const auto & s = value();
            check(s.size() <= 8 && s.find_first_not_of("0123456789") == string::npos, "Expected a decimal integer");
            int n = std::stoi(s);
            check(n >= low && n <= high, "Numeric argument outside the lab range");
            return n;
        };
        if (key == "-m" || key == "--model") {
            check(o.files.empty(), "Use -m only for the first GGUF");
            o.files.push_back(value());
        } else if (key == "--split") {
            check(!o.files.empty() && o.files.size()<3, "Expected -m FIRST and two optional --split paths");
            o.files.push_back(value());
        } else if (key == "-p" || key == "--prompt") o.question = value();
        else if (key == "-t" || key == "--threads") o.threads = number(3,3);
        else if (key == "-tb" || key == "--threads-batch") o.batch_threads = number(3,3);
        else if (key == "-c" || key == "--ctx-size") {
            check(!context_set, "Duplicate context size");
            context_set = true;
            o.context = number(512,2048);
        } else if (key == "-b" || key == "--batch-size") o.batch = number(64,64);
        else if (key == "-ub" || key == "--ubatch-size") o.ubatch = number(64,64);
        else if (key == "-n" || key == "--predict" || key == "--n-predict") {
            check(!predict_set, "Duplicate prediction limit");
            predict_set = true;
            o.predict = number(8,192);
        } else if (key == "-lv" || key == "--log-verbosity" || key == "--verbosity") verbosity = number(0,5);
        else if (key == "--prefetch") {
            const auto & v = value();
            check(v == "off", "Full-map prefetch disabled in both variants");
        } else if (key == "--reasoning" || key == "-rea") check(value()=="off", "Non-thinking only");
        else if (key == "--load-mode") check(value()=="mmap", "mmap only");
        else if (key == "--lazy-mode") check(value()=="on", "Lazy rows are enabled");
        else if (key == "--device") check(value()=="none", "CPU only");
        else if (key == "--temp") check(value()=="0", "Greedy decoding only");
        else if (key == "-ngl" || key == "--gpu-layers") check(value()=="0", "GPU offload disabled");
        else if (key == "--no-warmup" || key == "--no-repack" || key == "-nr" || key == "--offline" ||
                 key == "--single-turn" || key == "-st" || key == "--simple-io" || key == "--no-display-prompt") {
            // These settings are always enforced. There is no alternate execution path.
        } else throw std::runtime_error("Unsupported argument: "+key);
    }
    check((o.context == 512 && o.predict == 8) || (o.context == 2048 && o.predict == 192),
          "Use -c 512 -n 8 or -c 2048 -n 192");
    check(o.files.size()==1 || o.files.size()==3, "Specify -m FIRST or -m FIRST --split SECOND --split THIRD");
    for (const auto & path : o.files) {
        check(path.size()>5 && path.substr(path.size()-5)==".gguf" && path.find("://")==string::npos &&
              path.rfind("\\\\",0)!=0 && path.rfind("//",0)!=0, "Use a local .gguf file");
    }
    check(o.question.size()<=8192, "Short local prompts only");
    if (!o.batch_threads) o.batch_threads=o.threads;
    o.batch=std::min(o.batch,o.context);
    o.ubatch=std::min(o.ubatch,o.batch);
    return o;
}

struct fragment { string text; bool user; };

static std::vector<fragment> render(const string & tmpl, const string & question,
                                    const string & bos, const string & eos) {
    check(!tmpl.empty() && tmpl.size() < 1024*1024, "A supported embedded GGUF chat template is required");
    jinja::lexer lexer;
    auto tokens = lexer.tokenize(tmpl);
    auto prog = jinja::parse_from_tokens(tokens);
    jinja::context ctx(tokens.source);
    common_json vars = {
        {"messages",common_json::array({common_json{{"role","user"},{"content",question}}})},
        {"enable_thinking",false},{"add_generation_prompt",true}
    };
    jinja::global_from_json(ctx,vars,true);
    ctx.set_val("bos_token",jinja::mk_val<jinja::value_string>(bos));
    ctx.set_val("eos_token",jinja::mk_val<jinja::value_string>(eos));
    jinja::runtime rt(ctx);
    auto parts=jinja::runtime::gather_string_parts(rt.execute(prog));
    std::vector<fragment> result;
    size_t total=0;
    for (const auto & part : parts->val_str.parts) {
        if (part.val.empty()) continue;
        total+=part.val.size();
        check(total < 1024*1024, "Template output exceeds the short-prompt limit");
        result.push_back({part.val,bool(part.mark & 1)});
    }
    check(!result.empty(), "The model chat template produced no text");
    return result;
}

static string piece(const llama_vocab * vocab, llama_token id, bool special) {
    if (id == LLAMA_TOKEN_NULL) return {};
    string out(128,'\0');
    int n=llama_token_to_piece(vocab,id,&out[0],int32_t(out.size()),0,special);
    if (n<0) {
        check(n > -1048576,"Oversized token");
        out.resize(size_t(-n));
        n=llama_token_to_piece(vocab,id,&out[0],int32_t(out.size()),0,special);
    }
    check(n>=0,"Token conversion failed");
    out.resize(size_t(n));
    return out;
}

static std::vector<llama_token> prompt_tokens(const llama_model * model, const options & o) {
    const auto * vocab=llama_model_get_vocab(model);
    const auto * tmpl=llama_model_chat_template(model,nullptr);
    check(vocab && tmpl,"Missing vocabulary or embedded chat template");
    const auto bos=llama_vocab_bos(vocab),eos=llama_vocab_eos(vocab);
    auto parts=render(tmpl,o.question,piece(vocab,bos,true),piece(vocab,eos,true));
    std::vector<llama_token> ids;
    for (const auto & part:parts) {
        const auto len=int32_t(part.text.size());
        const auto need=llama_tokenize(vocab,part.text.data(),len,nullptr,0,false,!part.user);
        if (need==0) continue;
        check(need<0 && need>=-o.context,"Chat text exceeds context");
        size_t begin=ids.size();
        ids.resize(begin+size_t(-need));
        check(llama_tokenize(vocab,part.text.data(),len,ids.data()+begin,-need,false,!part.user)==-need,
              "Tokenization failure");
        check(ids.size()<=size_t(o.context),"Prompt exceeds context");
    }
    check(!ids.empty(),"Empty tokenized question");
    if (llama_vocab_get_add_bos(vocab) && bos!=LLAMA_TOKEN_NULL && ids.front()!=bos) ids.insert(ids.begin(),bos);
    if (llama_vocab_get_add_eos(vocab) && eos!=LLAMA_TOKEN_NULL && ids.back()!=eos) ids.push_back(eos);
    check(ids.size()+o.predict<=size_t(o.context),"Prompt plus output exceeds requested context");
    return ids;
}

static void decode(llama_context * ctx, llama_batch_ext * batch, const llama_token * ids, int count, int first) {
    llama_batch_ext_clear(batch);
    for (int i=0; i<count; ++i) {
        const auto index=llama_batch_ext_add_token(batch,0,ids[i]);
        llama_pos pos=first+i;
        check(index>=0 && llama_batch_ext_set_pos(batch,index,&pos),"Batch position rejected");
    }
    check(llama_batch_ext_set_output_logits(batch,count-1,true),"Batch output rejected");
    auto rc=llama_process(ctx,LLAMA_PROCESS_TYPE_DECODE,batch);
    if (rc) throw std::runtime_error("Decode failed, code "+std::to_string(rc));
}

static void emit_utf8(string & pending) {
    // A token can be only part of a CJK character. Retain up to three unfinished bytes.
    if (pending.empty()) return;
    for (size_t suffix=0; suffix<=3 && suffix<pending.size(); ++suffix) {
        const int n=int(pending.size()-suffix);
        if (MultiByteToWideChar(CP_UTF8,MB_ERR_INVALID_CHARS,pending.data(),n,nullptr,0)>0) {
            check(std::fwrite(pending.data(),1,size_t(n),stdout)==size_t(n),"Cannot write output");
            std::fflush(stdout);
            pending.erase(0,size_t(n));
            return;
        }
    }
    check(pending.size()<=3,"Invalid UTF-8 generated");
}

struct backend_scope {
    backend_scope() { llama_backend_init(); }
    ~backend_scope() { llama_backend_free(); }
};

static void check_guard() {
    BOOL member = FALSE;
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION job = {};
    SIZE_T low = 0, high = 0;
    DWORD flags = 0;
    constexpr auto required = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_JOB_MEMORY;
    check(IsProcessInJob(GetCurrentProcess(), nullptr, &member) && member &&
          QueryInformationJobObject(nullptr, JobObjectExtendedLimitInformation, &job, sizeof(job), nullptr) &&
          (job.BasicLimitInformation.LimitFlags & required) == required &&
          job.JobMemoryLimit > 0 && job.JobMemoryLimit <= 1550ULL*1024*1024 &&
          GetProcessWorkingSetSizeEx(GetCurrentProcess(), &low, &high, &flags) &&
          (flags & QUOTA_LIMITS_HARDWS_MAX_ENABLE) && high <= 3000ULL*1024*1024,
          "Use trial.py with the memory and time guards");
}

static int answer(const options & o) {
    cpu_gate();
    check_guard();
    evaluation = o.context == 2048;
#if defined(KE_TRIAL_EXPERT)
    // Set once before worker creation. Only the two diagnostic writes are gated.
    ke_lab_expert_details = !evaluation;
#endif
    if (evaluation) std::fputs("KE_LOG expert_details=off library_cap_B=2097152\n", stderr);
    ke_lab_prefetch_on_load=o.prefetch;
    llama_log_set(logger,nullptr);
    backend_scope runtime;
    check(llama_supports_mmap(),"Plain mmap is not supported by this build");
    auto mp=llama_model_default_params();
    ggml_backend_dev_t devices[]={nullptr};
    mp.devices=devices;
    mp.n_gpu_layers=0;
    mp.load_mode=LLAMA_LOAD_MODE_MMAP;
    mp.lazy_mode=LLAMA_LAZY_MODE_ON;
    mp.use_extra_bufts=false;
    mp.check_tensors=false;
    mp.load_mtp=false;
    std::vector<const char *> paths;
    for (const auto & f:o.files) paths.push_back(f.c_str());
    if (verbosity>=3) std::fprintf(stderr,
        "KE_RUN b13267 variant=" KE_VARIANT " cpu=1 mmap=1 lazy_mode=on prefetch=%d warmup=0 repack=0 check_tensors=0 ngl=0 "
        "greedy=1 enable_thinking=0 threads=%d threads_batch=%d ctx=%d batch=%d ubatch=%d predict=%d\n",
        int(o.prefetch),o.threads,o.batch_threads,o.context,o.batch,o.ubatch,o.predict);
    event("load_begin");
    std::unique_ptr<llama_model,decltype(&llama_model_free)> model(
        paths.size()==1 ? llama_model_load_from_file(paths.front(),mp) :
                          llama_model_load_from_splits(paths.data(),paths.size(),mp),llama_model_free);
    check(bool(model),"Model load failed");
    event("load_end");
    check(!llama_model_has_encoder(model.get()),"Decoder-only models required");
    const auto * vocab=llama_model_get_vocab(model.get());
    auto ids=prompt_tokens(model.get(),o);
    if (verbosity>=3) std::fprintf(stderr,"KE_CHAT embedded_jinja=1 prompt_tokens=%zu\n",ids.size());
    auto cp=llama_context_default_params();
    cp.n_ctx=o.context; cp.n_batch=o.batch; cp.n_ubatch=o.ubatch;
    cp.n_threads=o.threads; cp.n_threads_batch=o.batch_threads;
    cp.n_seq_max=1; cp.n_outputs_max=1; cp.n_outputs_max_per_seq=1;
    cp.offload_kqv=false; cp.op_offload=false;
    cp.moe_cache_size=0; cp.no_perf=false;
    event("context_begin");
    std::unique_ptr<llama_context,decltype(&llama_free)> ctx(llama_init_from_model(model.get(),cp),llama_free);
    check(bool(ctx),"Context initialization failed");
    event("context_end");
    check(llama_n_ctx(ctx.get())>=ids.size()+o.predict,"Insufficient active context");
    std::unique_ptr<llama_batch_ext,decltype(&llama_batch_ext_free)> batch(
        llama_batch_ext_init(ctx.get()),llama_batch_ext_free);
    std::unique_ptr<llama_sampler,decltype(&llama_sampler_free)> sampler(
        llama_sampler_chain_init(llama_sampler_chain_default_params()),llama_sampler_free);
    check(bool(batch) && bool(sampler),"Batch/sampler initialization failed");
    llama_sampler_chain_add(sampler.get(),llama_sampler_init_greedy());
    int pos=0;
    event("prompt_begin");
    while (pos<int(ids.size())) {
        int n=std::min(o.batch,int(ids.size())-pos);
        decode(ctx.get(),batch.get(),ids.data()+pos,n,pos);
        pos+=n;
    }
    event("prompt_end");
    int produced=0;
    bool ended=false;
    string pending;
    while (produced<o.predict) {
        llama_token next=llama_sampler_sample(sampler.get(),ctx.get(),-1);
        check(next!=LLAMA_TOKEN_NULL,"Sampler returned no token");
        if (llama_vocab_is_eog(vocab,next)) { ended=true; break; }
        if (produced==0) event("first_token");
        ++produced;
        pending+=piece(vocab,next,false);
        emit_utf8(pending);
        if (produced<o.predict) {
            decode(ctx.get(),batch.get(),&next,1,pos);
            ++pos;
        }
    }
    std::fputc('\n',stdout);
    std::fflush(stdout);
    if (verbosity>=3) std::fprintf(stderr,"KE_END output_tokens=%d stop=%s partial_utf8=%zu t=%.6f\n",
        produced,ended?"eog":"limit",pending.size(),seconds());
    check(produced>0,"No generated text");
    return 0;
}

static int self_test() {
    cpu_gate();
    check(!ke_lab_prefetch_on_load,"Wrong initial prefetch setting");
    auto a=parse({"-m","first.gguf","--split","second.gguf","--split","third.gguf","-t","3",
                  "-c","512","--reasoning","off","-n","8","--no-repack","--no-warmup","-lv","5","--lazy-mode","on"});
    check(a.files.size()==3 && !a.prefetch && a.predict==8 && a.batch_threads==3 && verbosity==5,"Invalid defaults");
    check(a.batch == 64 && a.ubatch == 64 && a.context == 512, "Invalid lab dimensions");
    const auto defaults = parse({"-m","a.gguf"});
    check(defaults.context == 512 && defaults.predict == 8, "Default short run changed");
    const auto longer = parse({"-m","a.gguf","-c","2048","-n","192"});
    const auto aliases = parse({"-m","a.gguf","--n-predict","192","--ctx-size","2048"});
    check(longer.context == 2048 && longer.predict == 192 && aliases.context == 2048 && aliases.predict == 192 &&
          longer.threads == 3 && longer.batch_threads == 3 && longer.batch == 64 && longer.ubatch == 64 &&
          !longer.prefetch, "Invalid evaluation settings");
    const std::vector<std::vector<string>> invalid = {
        {"--prefetch","on"}, {"-c","2048"}, {"-n","192"}, {"-c","512","-n","192"},
        {"-c","2048","-n","8"}, {"-c","1024","-n","8"}, {"-c","2048","-n","64"},
        {"-c","512","--ctx-size","2048","-n","192"}, {"-n","192","--predict","8"},
        {"-c","2048","-n","192","-b","32"}, {"-c","2048","-n","192","--reasoning","on"}
    };
    for (const auto & flags : invalid) {
        std::vector<string> args{"-m","a.gguf"};
        args.insert(args.end(),flags.begin(),flags.end());
        bool caught = false;
        try { parse(args); }
        catch (const std::runtime_error &) { caught = true; }
        check(caught,"Invalid option combination accepted");
    }
    string question=utf8(L"你好");
    string tmpl="{% for m in messages %}{{ '<|im_start|>' + m.role + '\n' + m.content + '<|im_end|>\n' }}{% endfor %}"
                "{% if add_generation_prompt %}{{ '<|im_start|>assistant\n' }}{% if not enable_thinking %}{{ '<think></think>\n' }}{% endif %}{% endif %}";
    string rendered;
    bool marked=false;
    for (auto & part:render(tmpl,question,"","<|im_end|>")) {
        rendered+=part.text;
        marked|=part.user && part.text.find(question)!=string::npos;
    }
    check(rendered==utf8(L"<|im_start|>user\n你好<|im_end|>\n<|im_start|>assistant\n<think></think>\n") && marked,
          "Synthetic chat template or input mark mismatch");
    std::puts("OK: CPU/OS features, CLI pairs 512/8 and 2048/192, three path arguments, synthetic UTF-8 Jinja, generation prompt, no reasoning. No model loaded.");
    return 0;
}

int wmain(int argc,wchar_t ** argv) {
    _setmode(_fileno(stdout),_O_BINARY);
    try {
        std::vector<string> args;
        for (int i=1;i<argc;++i) args.push_back(utf8(argv[i]));
        if (args.size()==1 && args[0]=="--version") {
            std::puts("KE private CPU lab b13267 fe1563f36b91a9c99b99e1a347e43edde8e5f880 variant=" KE_VARIANT "");
            return 0;
        }
        if (args.size()==1 && args[0]=="--self-test") return self_test();
        if (args.size()==1 && args[0]=="--test-guard") { check_guard(); std::puts("Guard OK. No model loaded."); return 0; }
        if (args.size()==1 && (args[0]=="--help" || args[0]=="-h")) {
            std::puts("KE private CPU-only b13267 variant=" KE_VARIANT ". Use a guarded caller (trial.py for 512/8).\n"
                      "  -m FIRST.gguf [--split SECOND.gguf --split THIRD.gguf] [-p QUESTION]\n"
                      "  [--prefetch off] [-t 3] [-tb 3] [-b 64] [-ub 64] [-lv 5]\n"
                      "  Fixed pairs: -c 512 -n 8 (default) or -c 2048 -n 192 (compact logs).\n"
                      "  Always: --offline --load-mode mmap --lazy-mode on --device none -ngl 0 --no-warmup --no-repack\n"
                      "          --temp 0 --reasoning off -st --simple-io --no-display-prompt\n"
                      "  Full-map prefetch disabled. --self-test uses synthetic text, no model.");
            return 0;
        }
        return answer(parse(args));
    } catch (const std::exception & error) {
        std::fprintf(stderr,"KE_ERROR %s\n",error.what());
        return 1;
    }
}
