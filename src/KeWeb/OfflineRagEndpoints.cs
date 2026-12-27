using System.Globalization;
using System.Net;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace KnowledgeEmber.Web;

internal sealed class OfflineRagEndpoints
{
    private const int MaxQuestionLength = 2000;
    private const int MaxRequestBytes = 32 * 1024;
    private const int MaxHealthBytes = 64 * 1024;
    private const int MaxCompletionBytes = 1024 * 1024;
    private static readonly Encoding StrictUtf8 = new UTF8Encoding(false, true);
    private readonly Task<OfflineKnowledgeIndex> snapshot;
    private readonly bool lanReadOnly;
    private readonly ModelBinding binding;
    private readonly RequestGate searchGate = new(8, 4, 4, 64);
    private readonly RequestGate askGate = new(4, 2, 2, 48);
    // The linked deadlines below cover both headers and streaming the body.
    private static readonly HttpClient probeClient = LocalHttpClientFactory.CreateLocalClient(Timeout.InfiniteTimeSpan);
    private static readonly HttpClient llmClient = LocalHttpClientFactory.CreateLocalClient(Timeout.InfiniteTimeSpan);

    internal OfflineRagEndpoints(Task<OfflineKnowledgeIndex> index, ModelBinding binding, bool lanReadOnly)
    {
        snapshot = index;
        this.lanReadOnly = lanReadOnly;
        this.binding = binding;
    }

    private static Task ErrorAsync(HttpContext context, int status, string error)
    {
        context.Response.StatusCode = status;
        return context.Response.WriteAsJsonAsync(new { error }, context.RequestAborted);
    }

    private async Task<OfflineKnowledgeIndex?> GetSnapshotAsync(HttpContext context)
    {
        try { return await snapshot.WaitAsync(TimeSpan.FromSeconds(10), context.RequestAborted); }
        catch (Exception ex) when (ex is TimeoutException || snapshot.IsFaulted || snapshot.IsCanceled)
        {
            await ErrorAsync(context, StatusCodes.Status503ServiceUnavailable, "盘内索引尚未就绪。可继续浏览静态资料，稍后重试。");
            return null;
        }
    }

    private static object? LocaleCard(LocaleCardInfo? card) => card is null ? null : new
    {
        id = card.Id,
        title = card.Title,
        path = "core/locale-cn-card.html",
        url = "/core/locale-cn-card.html",
        note = card.Note
    };

    private static object Original(VerifiedOriginalInfo o) => new
    {
        doc_id = o.DocId,
        manual_id = o.ManualId,
        title = o.Title,
        issuer = o.Issuer,
        date = o.Date,
        region = o.Region,
        scope = o.Scope,
        path = o.Path,
        url = o.Url,
        content_kind = o.ContentKind,
        tier_a = o.IsTierA
    };

    private static object Evidence(SearchHit r) => new
    {
        rank = r.Rank,
        score = r.Score,
        doc_id = r.DocId,
        title = r.Title,
        section = r.Section,
        source_type = r.SourceType,
        source_label = r.SourceLabel,
        path = r.Path,
        url = r.Url,
        snippet = r.Snippet,
        issuer = r.Issuer,
        date = r.Date,
        region = r.Region,
        content_kind = r.ContentKind,
        tier_a = r.TierA
    };

    internal Task HandleSearchAsync(HttpContext context) => searchGate.RunAsync(context, SearchAsync);

    private async Task SearchAsync(HttpContext context)
    {
        if (!HttpMethods.IsGet(context.Request.Method))
        {
            context.Response.StatusCode = StatusCodes.Status405MethodNotAllowed;
            context.Response.Headers.Allow = "GET";
            return;
        }
        string q = context.Request.Query["q"].ToString();
        if (q.Length > MaxQuestionLength)
        {
            await ErrorAsync(context, 400, $"检索问题不得超过 {MaxQuestionLength} 个字符。");
            return;
        }

        int k = int.TryParse(context.Request.Query["k"].ToString(), out int parsedK) ? parsedK : 6;
        var index = await GetSnapshotAsync(context);
        if (index is null) return;
        SearchResponse result = index.Search(q, k);

        await context.Response.WriteAsJsonAsync(new
        {
            query = result.Query,
            total_indexed_chunks = result.TotalIndexedChunks,
            total_indexed_docs = result.TotalIndexedDocs,
            policy_unavailable = index.PolicyUnavailable,
            verified_originals_count = index.VerifiedOriginalsCount,
            tier_a_warning = result.TierAWarning,
            tier_a_emergency = result.TierAEmergency,
            tier_a_notice = result.TierANotice,
            evidence_gap = result.EvidenceGap,
            background_reading_note = result.BackgroundReadingNote,
            locale_card = LocaleCard(result.LocaleCard),
            verified_originals = result.VerifiedOriginals.Select(Original),
            index_warnings = result.IndexWarnings,
            results = result.Results.Select(Evidence)
        }, context.RequestAborted);
    }

    internal Task HandleAskAsync(HttpContext context) => askGate.RunAsync(context, AskAsync);

    // Only recognized technical vocabulary can open generation. A useful word
    // embedded in otherwise unknown text must never be a pass to the model.
    private static readonly TimeSpan GateTimeout = TimeSpan.FromMilliseconds(250);
    private static readonly Regex Temperature = new(
        @"(?:[+±−-]?[0-9]+(?:\.[0-9]+)?\s*)?(?:°\s*[cf](?![a-z])|摄氏度|华氏度)",
        RegexOptions.CultureInvariant, GateTimeout);

    private const string Topics =
        "离网 电力 停电 断电 光伏 光伏板 太阳能 太阳能板 电池 锂电 锂电池 磷酸铁锂 磷酸铁锂电池 三元锂 三元锂电池 铅酸 铅酸电池 电芯 充电 放电 充放电 容量 电量 续航 温控 " +
        "温度 低温保护 过温保护 开路 开路电压 工作电压 平方 平方毫米 " +
        "线径 选线径 选线 铜线 导线 电线 电缆 压降 熔断器 保险丝 逆变器 控制器 发电机 直流 直驱 交流 电源 电压 电流 功率 " +
        "功耗 耗电 空载 损耗 效率 供电 接头 适配器 充电器 万用表 串联 并联 短路 负载 转换器 低温 高温 " +
        "安全距离 室内外 室内 室外 接地 排风 通风 wire gauge generator fuse charger choke " +
        "wh ah kwh mj vac vdc va var nec abyc cmr smr par2 raid co2 mppt pwm lifepo4 bms awg psh voc vmp usb solar battery inverter panel " +
        "硬盘 冷存 存储 介质 闪存 固态 光盘 备份 副本 校验 复验 恢复 纠错 分块 摘要 核对 ssd hdd smart xor sha-256 " +
        "kiwix zim 检索 搜索 知识库 目录查找 查找 局域网 二维码 启动器 " +
        "单位换算 换算 小册 手册 计算器 powercalc 台账 记账 余量 物资 应急包 急救箱 急救包 " +
        "离线地图 地图 底图 坐标系 wgs-84 gcj-02 pmtiles 电脑 手机 平板 笔记本 树莓派 手表 开机 没电 呼吸灯 吞吐量 扼流圈";

    // Tools, modifiers, grammar and simple units never supply evidence on their own.
    private const string Connectors =
        "python linux 本地 盘内 离线 ke knowledgeember 知识火种 智识火种 参数 设置 配置 选型 范围 mah kw ma mm cm gb tb hz v a w m " +
        "怎么算 如何算 怎么 如何 怎样 多粗 合适 适合 为什么 多少 多久 什么 几 几天 小时 哪种 能否 是否 可以 请问 需要 注意事项 注意 事项 准备 处理 优先 而不是 比较 " +
        "等于 用法 怎么用 如何使用 怎么选 怎么设置 怎么计算 是什么 是多少 分别 之间 计算 维护 选择 更换 保护 连接 衰减 使用 检查 " +
        "清单 家庭 应急 家用 终端 设备 模块 规格 型号 毫米 千瓦 瓦时 安时 的 与 和 及 或 用 要 做 看 能 选 换 算 查 有 需 时 后 前 是 了 不 " +
        "在 上 下 中 里 边 旁 多 大 吗 呢 板 组 包 瓦 伏 安 米 度";

    // These modifiers belong only to the reviewed outdoor generator passage.
    private static readonly string[] Placement =
        "便携 放在 距离 位置 离 门窗 至少 摆放 portable outdoor outdoors safe distance from windows window".Split(' ');

    private static readonly ILookup<char, (string Word, bool Topic)> Vocabulary =
        Topics.Split(' ').Concat(Placement).Select(word => (Word: word, Topic: true))
            .Concat(Connectors.Split(' ').Select(word => (Word: word, Topic: false)))
            .OrderByDescending(token => token.Word.Length).ToLookup(token => token.Word[0]);

    private static string GateText(OfflineKnowledgeIndex index, string question)
    {
        var text = new StringBuilder();
        foreach (var rune in index.NormalizeText(question).EnumerateRunes())
            if (Rune.GetUnicodeCategory(rune) != UnicodeCategory.Format && rune.Value != 0x2065)
                text.Append(rune);
        return text.ToString();
    }

    private static HashSet<string> TechnicalTerms(string text)
    {
        // These bare headings mean "find this catalogue entry", never a grant
        // to answer arbitrary legal, civic or flood-response questions.
        if (text is "防汛" or "国家" or "中华人民共和国") return [text];

        // NFKC turns ℃/℉ into °c/°f. Treat a signed reading or a labelled
        // unit as one technical subject. Bare c and f are never valid tokens.
        text = Temperature.Replace(text, "温度");

        // Suffix DP. Prefer long compounds only when the entire remainder is
        // reachable. Store a single complete path, never terms from dead ends.
        var next = new int[text.Length + 1];
        var topic = new string?[text.Length];
        next[text.Length] = text.Length + 1;
        for (int pos = text.Length - 1; pos >= 0; pos--)
        {
            char c = text[pos];
            if (char.IsWhiteSpace(c) || char.IsAsciiDigit(c) || "，。！？、.,:：?!%/()（）+±×−-".Contains(c))
            {
                if (next[pos + 1] != 0) next[pos] = pos + 1;
                continue;
            }
            foreach (var (word, isTopic) in Vocabulary[c])
            {
                int end = pos + word.Length;
                if (end > text.Length || next[end] == 0 || !text.AsSpan(pos).StartsWith(word, StringComparison.Ordinal))
                    continue;
                // Never synthesize an unfamiliar English word from short unit symbols.
                if (char.IsAsciiLetter(word[^1]) && end < text.Length && char.IsAsciiLetter(text[end])) continue;
                next[pos] = end;
                if (isTopic) topic[pos] = word;
                break;
            }
        }
        if (next[0] == 0) return [];
        var terms = new HashSet<string>(StringComparer.Ordinal);
        for (int pos = 0; pos < text.Length; pos = next[pos])
        {
            if (topic[pos] is not string word) continue;
            if (word == "充放电") terms.UnionWith(["充电", "放电"]);
            else if (word == "室内外") terms.UnionWith(["室内", "室外"]);
            else terms.Add(word);
        }
        if (terms.Overlaps(Placement))
        {
            if (!terms.Overlaps(["发电机", "generator"]) || !terms.Overlaps(["室外", "outdoor", "outdoors"]))
                return [];
            bool windows = terms.Overlaps(["门窗", "windows", "window"]);
            terms.ExceptWith(Placement);
            terms.UnionWith(["室外", "安全距离"]);
            if (windows) terms.Add("门窗");
        }
        // Location or ventilation alone cannot establish a technical subject.
        if (terms.All(t => t is "室内" or "室外" or "通风" or "排风")) return [];
        return terms;
    }

    // Alternatives within one subject are synonyms. Distinct subjects (including
    // search as an operation and its object) are separate proof obligations.
    private static string[] EvidenceWords(string term) => term switch
    {
        "锂电" or "锂电池" => ["锂电池", "磷酸铁锂", "lifepo4", "三元锂"],
        "磷酸铁锂电池" or "磷酸铁锂" or "lifepo4" => ["磷酸铁锂", "lifepo4"],
        "三元锂电池" => ["三元锂"],
        "铅酸电池" => ["铅酸"],
        "低温保护" => ["低温"],
        "过温保护" or "温控" => ["过温", "温度保护"],
        "平方" or "平方毫米" => ["截面积", "mm²", "平方毫米"],
        "选线径" or "选线" or "wire" or "gauge" => ["选线", "铜线", "线径", "awg"],
        "电缆" or "电线" => ["线缆", "导线", "电缆", "电线"],
        "battery" => ["battery", "电池"],
        "solar" or "太阳能" or "太阳能板" or "光伏板" => ["光伏", "太阳能"],
        "inverter" => ["inverter", "逆变器"],
        "generator" => ["generator", "发电机"],
        "排风" => ["排风", "排气口"],
        "安全距离" => ["安全距离", "距住宅"],
        "fuse" or "保险丝" or "熔断器" => ["保险丝", "熔断器"],
        "charger" => ["charger", "充电器"],
        "备份" => ["备份", "副本"],
        "急救包" => ["急救包", "急救箱"],
        "知识库" or "检索" or "搜索" or "目录查找" or "查找" => ["盘内查找页"],
        "地图" or "离线地图" or "底图" => ["pmtiles"],
        "计算器" or "powercalc" => ["离网电力与续航计算器", "离网电力计算器"],
        _ => [term]
    };

    private static int EvidenceOffset(string snippet, string word)
    {
        for (int from = 0; ; )
        {
            int at = snippet.IndexOf(word, from, StringComparison.OrdinalIgnoreCase);
            if (at < 0 || !char.IsAsciiLetter(word[0])) return at;
            int end = at + word.Length;
            if ((at == 0 || !char.IsAsciiLetter(snippet[at - 1]))
                && (end == snippet.Length || !char.IsAsciiLetter(snippet[end]))) return at;
            from = at + 1;
        }
    }

    private static bool Covers(string snippet, string[] subject) =>
        subject.Any(word => EvidenceOffset(snippet, word) >= 0);

    private static SearchHit[] TechnicalEvidence(OfflineKnowledgeIndex index, SearchResponse retrieval,
        string[][] subjects, int topK, int perHit)
    {
        if (subjects.Length == 0) return [];
        // BM25 breaks ties. Supplement it from the same pinned index so a generic
        // match cannot displace a necessary guide paragraph from a short top-K.
        // No title, path, catalogue, companion card or mutable receipt is a proof.
        var candidates = new List<SearchHit>();
        foreach (var hit in retrieval.Results.Concat(index.ReviewedPassages()))
        {
            if (hit.TierA || hit.ContentKind != "full_text" || hit.Path is not
                ("core/KE.txt" or "core/index.html" or "offgrid-power/index.html" or
                 "offgrid-power/OFFGRID-POWER.txt" or "examples/powercalc/index.html")) continue;
            var starts = subjects.SelectMany(words => words)
                .Select(word => EvidenceOffset(hit.Snippet, word)).Where(at => at >= 0)
                .Select(at => Math.Clamp(at - 24, 0, Math.Max(0, hit.Snippet.Length - perHit))).Distinct();
            foreach (int start in starts)
                candidates.Add(hit with { Snippet = OfflineKnowledgeIndex.SafeSlice(hit.Snippet, start, perHit) });
        }

        var missing = subjects.ToList();
        var selected = new List<SearchHit>();
        while (missing.Count > 0)
        {
            if (selected.Count == topK) return [];
            var best = candidates.MaxBy(hit => missing.Count(goal => Covers(hit.Snippet, goal)));
            if (best is null || missing.RemoveAll(goal => Covers(best.Snippet, goal)) == 0) return [];
            selected.Add(best);
        }
        return selected.ToArray();
    }

    private async Task AskAsync(HttpContext context)
    {
        var request = context.Request;
        if (!HttpMethods.IsPost(request.Method))
        {
            context.Response.StatusCode = StatusCodes.Status405MethodNotAllowed;
            context.Response.Headers.Allow = "POST";
            return;
        }
        if (!lanReadOnly && !IsLocalRequest(request))
        {
            await ErrorAsync(context, 403, "仅接受本机回环来源的请求。");
            return;
        }
        if (!MediaTypeHeaderValue.TryParse(request.ContentType, out var mediaType)
            || !string.Equals(mediaType.MediaType, "application/json", StringComparison.OrdinalIgnoreCase))
        {
            await ErrorAsync(context, 415, "请使用 application/json 提交问题。");
            return;
        }

        string question;
        int topK = 6;
        bool useLlm = true;
        try
        {
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(context.RequestAborted);
            deadline.CancelAfter(TimeSpan.FromSeconds(10));
            var (tooLarge, rawBody) = await ReadUtf8BodyBoundedAsync(request.Body, MaxRequestBytes, deadline.Token);
            if (tooLarge)
            {
                await ErrorAsync(context, 400, $"请求正文超过 {MaxRequestBytes} 字节上限，问题最多 {MaxQuestionLength} 个字符。");
                return;
            }

            using var doc = JsonDocument.Parse(rawBody);
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object
                || !root.TryGetProperty("question", out var qEl) || qEl.ValueKind != JsonValueKind.String)
                throw new JsonException();
            var names = new HashSet<string>(StringComparer.Ordinal);
            foreach (var property in root.EnumerateObject())
                if (!names.Add(property.Name)) throw new JsonException();

            question = qEl.GetString()!;
            if (question.Length > MaxQuestionLength || string.IsNullOrWhiteSpace(question))
            {
                await ErrorAsync(context, 400, $"问题不能为空或超过 {MaxQuestionLength} 个字符。");
                return;
            }
            if (root.TryGetProperty("topK", out var kEl)
                && (kEl.ValueKind != JsonValueKind.Number || !kEl.TryGetInt32(out topK) || topK is < 1 or > 20))
                throw new JsonException();

            if (root.TryGetProperty("useLlm", out var llmEl))
            {
                if (llmEl.ValueKind is not (JsonValueKind.True or JsonValueKind.False))
                    throw new JsonException();
                useLlm = llmEl.GetBoolean();
            }
            if (root.TryGetProperty("llamaUrl", out var urlEl) && urlEl.ValueKind != JsonValueKind.Null)
            {
                if (urlEl.ValueKind != JsonValueKind.String) throw new JsonException();
                // Validate legacy browser hints, but only the launcher can bind an endpoint.
                if (!lanReadOnly && NormalizeLoopbackLlamaUrl(urlEl.GetString()) is null)
                {
                    await ErrorAsync(context, 400, "llamaUrl 必须是带显式端口的本机回环 HTTP 根地址。");
                    return;
                }
            }
        }
        catch (OperationCanceledException) when (!context.RequestAborted.IsCancellationRequested)
        {
            await ErrorAsync(context, 408, "读取请求超时，请重试。");
            return;
        }
        catch (Exception ex) when (ex is JsonException or InvalidOperationException or DecoderFallbackException)
        {
            await ErrorAsync(context, 400, "请提交有效的 UTF-8 JSON 对象。question 必须是字符串，topK 为 1 至 20 的整数，useLlm 为布尔值，llamaUrl 为字符串或 null。");
            return;
        }

        var index = await GetSnapshotAsync(context);
        if (index is null) return;
        SearchResponse retrieval = index.Search(question, topK);
        ModelEndpoint model = binding.Current;
        SearchHit[] modelHits = [];
        bool cardOnly = retrieval.Results.Count > 0 && retrieval.Results.All(hit => hit.ContentKind == "companion_card");
        string[][] subjects = [];
        // Disabling generation must not turn a lexical overlap into a technical answer.
        if (!index.PolicyUnavailable && !retrieval.TierAWarning)
        {
            try
            {
                var terms = TechnicalTerms(GateText(index, question));
                subjects = terms.Select(EvidenceWords).ToArray();
                // A scale name can rank only the conversion card. Look for
                // separate, reviewed engineering evidence in that case.
                if (!cardOnly || terms.Any(t => t is not ("单位换算" or "换算" or "温度" or "wh" or "ah" or "kwh" or "mj")))
                    modelHits = TechnicalEvidence(index, retrieval, subjects, topK, Math.Clamp(model.Context / 24, 48, 512));
            }
            catch (RegexMatchTimeoutException)
            {
                // An indeterminate gate never reaches either HTTP client.
                subjects = [];
            }
        }

        // Preserve direct links to originals and the map summary. Model citations
        // refer to the exact clipped passages shown alongside those links.
        var links = retrieval.Results.Where(hit => hit.ContentKind != "full_text")
            .Take(topK - modelHits.Length).Select((hit, i) => hit with { Rank = i + 1 }).ToArray();
        if (modelHits.Length > 0)
        {
            var passages = modelHits.Select((hit, i) => hit with { Rank = links.Length + i + 1 });
            retrieval = retrieval with { Results = [.. links, .. passages], EvidenceGap = null };
        }
        var included = new List<SearchHit>();
        using var payload = useLlm && modelHits.Length > 0 && model.Url is not null
            ? BuildModelRequest(question, modelHits, model, links.Length, included) : null;
        int evidenceCount = 0;
        bool llmAvailable = false;
        string mode;
        string? fallbackReason = null;
        string statusNotice;
        string answer;

        // BLOCKER-2 & B-06: Deterministic hard short-circuit for Tier-A life-safety queries and
        // zero-evidence queries. NEVER invoke llama-server free-text generation in either branch.
        if (index.PolicyUnavailable)
        {
            mode = "policy_unavailable";
            fallbackReason = "tier_a_policy_unavailable";
            statusNotice = "Tier-A 安全策略不可用，已硬阻断 AI 自由生成。当前仅供只读检索，请先核验规则与原件。";
            answer = "无法确认问题风险与机构原件的完整性。请勿据此作出医疗、饮水或其他生命安全决定。";
        }
        else if (retrieval.TierAWarning)
        {
            mode = "tier_a_originals_only";
            fallbackReason = "tier_a_hard_guard";
            statusNotice = retrieval.TierAEmergency
                ? "Tier-A 生命安全原件直达模式（已硬阻断 AI 自由生成；危及生命紧急情况请立即拨打 120 / 119 / 110，仅展示盘内已审机构原件、中立换算卡与资料缺口声明）。"
                : "Tier-A 原件直达模式（已硬阻断 AI 自由生成；一般健康/饮水/用药咨询请核对盘内已审机构原件与中立换算卡，必要时咨询专业人员）。";
            answer = BuildTierADeterministicAnswer(retrieval);
        }
        else if (cardOnly && modelHits.Length == 0)
        {
            mode = "offline_retrieval_only";
            fallbackReason = "companion_card_only";
            statusNotice = "仅检出中立伴随卡，请直接核对原文。已停用 AI 自由生成。";
            answer = BuildOfflineFallbackSummary(retrieval);
        }
        else if (subjects.Length == 0)
        {
            mode = "out_of_scope";
            fallbackReason = mode;
            statusNotice = "问题超出盘内已审技术范围，未调用模型。健康或生命安全问题请核对盘内官方原件，急症请立即求助 120 / 119 / 110。技术问题请用已审关键词重新提问。";
            // The answer remains self-contained when copied without the status banner.
            answer = "本机问答仅支持盘内已审技术主题。遇到急症请立即拨打 120 / 119 / 110，其他健康或生命安全问题请核对盘内官方原件并咨询专业人员。技术问题可用「电池压降」「硬盘备份」等关键词重新提问。";
        }
        else if (retrieval.Results.Count == 0 && modelHits.Length == 0)
        {
            mode = "no_evidence";
            fallbackReason = "no_evidence";
            statusNotice = "盘内未检索到直接证据（已硬阻断无依据自由生成，避免模型编造）。";
            answer = "资料缺口说明：盘内当前已审资料与索引中暂未匹配到与该问题直接相关的依据，已停止调用模型自由生成以避免编造。建议换用更短的关键词（如「停电」「太阳能」「台账」「防汛」）重试，或打开应急原文目录人工查阅。";
        }
        // Check only actual body slices after both UTF-8 and character budgets.
        // The question, citation headers and unsent text cannot satisfy a goal.
        else if (modelHits.Length == 0 || (payload is not null &&
            !subjects.All(goal => included.Any(hit => Covers(hit.Snippet, goal)))))
        {
            mode = "no_evidence";
            fallbackReason = mode;
            statusNotice = "没有适用的盘内技术依据，未调用模型。下方检索结果仅供查找原文。";
            answer = "已识别技术主题，但检索到的已审正文片段没有直接匹配的技术词。请核对原文或缩短问题。";
        }
        else if (!useLlm)
        {
            mode = "offline_retrieval_only";
            fallbackReason = "llm_disabled";
            statusNotice = "已按您的选择使用纯离线检索模式（零模型推理，直接返回盘内证据卡片）。";
            answer = BuildOfflineFallbackSummary(retrieval);
        }
        else if (model.Url is null)
        {
            mode = "offline_retrieval_only";
            fallbackReason = "llama_unconfigured";
            statusNotice = lanReadOnly
                ? "当前仅离线检索模式（局域网只读模式未配置本机模型入口，已直接返回盘内精准检索证据卡片）。"
                : "本机模型尚未绑定，请从启动器启动助手。当前仅返回离线检索结果。";
            answer = BuildOfflineFallbackSummary(retrieval);
        }
        else
        {
            using var linked = CancellationTokenSource.CreateLinkedTokenSource(context.RequestAborted, model.Revoked);
            evidenceCount = included.Count;
            var (ok, llmAnswer, failCode, failReason) = await TryAskLocalLlamaAsync(model, payload, linked.Token);
            if (!binding.IsCurrent(model))
            {
                ok = false;
                failCode = "model_changed";
                failReason = "本机模型绑定已变更，请重试";
            }
            if (failCode == "client_canceled" || context.RequestAborted.IsCancellationRequested)
                return;

            if (ok && !string.IsNullOrWhiteSpace(llmAnswer))
            {
                llmAvailable = true;
                mode = "rag_llm";
                retrieval = retrieval with { Results = [.. links, .. included], EvidenceGap = null };
                statusNotice = $"已结合本机模型与 {evidenceCount} 条盘内证据作答，请对照下方原始证据卡片复核数字与步骤。";
                answer = llmAnswer;
            }
            else if (failCode == "invalid_model_response")
            {
                mode = "invalid_model_response";
                fallbackReason = "invalid_model_response";
                statusNotice = $"当前已降级为离线检索证据卡片（本地模型返回结构异常：{failReason}）。";
                answer = BuildOfflineFallbackSummary(retrieval);
            }
            else
            {
                mode = "offline_retrieval_only";
                fallbackReason = failCode;
                statusNotice = lanReadOnly
                    ? "当前仅离线检索模式（本机模型当前未就绪，已直接返回盘内精准检索证据卡片）。"
                    : $"当前仅离线检索模式（本地模型未启动或不可达：{failReason}）。已直接返回盘内精准检索证据卡片。";
                answer = BuildOfflineFallbackSummary(retrieval);
            }
        }

        await context.Response.WriteAsJsonAsync(new
        {
            question,
            mode,
            fallback_reason = fallbackReason,
            llm_available = llmAvailable,
            model_id = model.ModelId,
            generation = model.Generation,
            effective_ctx = model.Context,
            max_tokens = model.MaxTokens,
            model_evidence_count = evidenceCount,
            status_notice = statusNotice,
            answer,
            tier_a_warning = retrieval.TierAWarning,
            tier_a_emergency = retrieval.TierAEmergency,
            tier_a_notice = retrieval.TierANotice,
            evidence_gap = retrieval.EvidenceGap,
            background_reading_note = retrieval.BackgroundReadingNote,
            policy_unavailable = index.PolicyUnavailable,
            verified_originals_count = index.VerifiedOriginalsCount,
            locale_card = LocaleCard(retrieval.LocaleCard),
            verified_originals = retrieval.VerifiedOriginals.Select(Original),
            total_indexed_chunks = retrieval.TotalIndexedChunks,
            total_indexed_docs = retrieval.TotalIndexedDocs,
            index_warnings = retrieval.IndexWarnings,
            evidence = mode == "out_of_scope" ? [] : retrieval.Results.Select(Evidence)
        }, context.RequestAborted);
    }

    private static async Task<(bool TooLarge, string Body)> ReadUtf8BodyBoundedAsync(
        Stream stream, int maxBytes, CancellationToken ct)
    {
        using var ms = new MemoryStream();
        byte[] buffer = new byte[4096];
        int total = 0;
        while (true)
        {
            int toRead = Math.Min(buffer.Length, (maxBytes + 1) - total);
            int read = await stream.ReadAsync(buffer.AsMemory(0, toRead), ct);
            if (read == 0) break;
            total += read;
            if (total > maxBytes)
                return (true, string.Empty);
            ms.Write(buffer, 0, read);
        }
        return (false, StrictUtf8.GetString(ms.GetBuffer(), 0, (int)ms.Length));
    }

    private async Task<(bool Ok, string Answer, string FailCode, string FailReason)> TryAskLocalLlamaAsync(
        ModelEndpoint model, StringContent? payload, CancellationToken ct)
    {
        if (model.Url is not Uri endpoint || !binding.IsCurrent(model))
            return (false, "", "model_changed", "本机模型绑定已变更，请重试");
        if (payload is null) return (false, "", "context_too_small", "当前上下文不足以完整容纳问题和证据，请缩短问题");
        bool probing = true;
        try
        {
            using (var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct))
            {
                deadline.CancelAfter(TimeSpan.FromSeconds(2));
                using var health = await probeClient.GetAsync(new Uri(endpoint, "/health"),
                    HttpCompletionOption.ResponseHeadersRead, deadline.Token);
                if (!health.IsSuccessStatusCode)
                    return (false, "", "health_check_failed", $"健康检查返回 HTTP {(int)health.StatusCode}");
                await ReadModelBodyAsync(health, MaxHealthBytes, deadline.Token);
            }

            if (!binding.IsCurrent(model))
                return (false, "", "model_changed", "本机模型绑定已变更，请重试");
            probing = false;
            using var inference = CancellationTokenSource.CreateLinkedTokenSource(ct);
            inference.CancelAfter(TimeSpan.FromSeconds(60));
            using var request = new HttpRequestMessage(HttpMethod.Post, new Uri(endpoint, "/v1/chat/completions"))
            {
                Content = payload
            };
            using var response = await llmClient.SendAsync(request,
                HttpCompletionOption.ResponseHeadersRead, inference.Token);
            if (!response.IsSuccessStatusCode)
                return (false, "", "http_error", $"推理接口返回 HTTP {(int)response.StatusCode}");

            string body = await ReadModelBodyAsync(response, MaxCompletionBytes, inference.Token);
            if (!TryExtractLlamaContent(body, out string extracted))
                return (false, "", "invalid_model_response", "返回 JSON 缺少有效的 choices[0].message.content 字符串");
            return (true, extracted, "", "");
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            return (false, "", "client_canceled", "客户端已取消请求");
        }
        catch (OperationCanceledException)
        {
            return (false, "", "upstream_timeout", probing ? "本地模型健康检查超时" : "本地推理服务响应超时");
        }
        catch (Exception ex) when (ex is InvalidDataException or DecoderFallbackException or JsonException or InvalidOperationException)
        {
            return (false, "", "invalid_model_response", "模型响应超出大小限制或编码无效");
        }
        catch (Exception ex) when (ex is HttpRequestException or IOException)
        {
            return (false, "", "llama_unreachable", probing ? "未检测到本机 llama-server" : "本地推理服务连接中断");
        }
    }

    private static async Task<string> ReadModelBodyAsync(HttpResponseMessage response, int limit, CancellationToken ct)
    {
        if (response.Content.Headers.ContentLength > limit) throw new InvalidDataException();
        using var stream = await response.Content.ReadAsStreamAsync(ct);
        var (tooLarge, body) = await ReadUtf8BodyBoundedAsync(stream, limit, ct);
        if (tooLarge) throw new InvalidDataException();
        return body;
    }

    private static StringContent? BuildModelRequest(string question, IReadOnlyList<SearchHit> modelHits,
        ModelEndpoint model, int linkCount, List<SearchHit> included)
    {
        var systemPrompt = new StringBuilder();
        systemPrompt.AppendLine("你是智识火种（Knowledge Ember）离线盘内知识助手。");
        systemPrompt.AppendLine("硬性规则：");
        systemPrompt.AppendLine("1. 只能基于下方【盘内证据】回答问题，严禁编造盘内未出现的数字、剂量、线径公式、联系号码或操作步骤。");
        systemPrompt.AppendLine("2. 每条关键事实必须用 [证据1]、[证据2] 等标注来源编号。");
        systemPrompt.AppendLine("3. 若盘内证据不足以回答，必须明确说明「盘内当前资料未直接覆盖该细节」，并指出最相关的原文路径。");

        // Byte-fallback tokenizers can spend one token per UTF-8 byte. Reserve
        // another 256 for the chat template and framing. Never truncate the question.
        string prefix = "【盘内证据】\n";
        string suffix = "【用户问题】" + question;
        int remaining = model.Context - model.MaxTokens - 256
            - Encoding.UTF8.GetByteCount(systemPrompt.ToString() + prefix + suffix);
        int characters = Math.Min(8192, model.Context / 3);
        var userPrompt = new StringBuilder(prefix);
        foreach (var hit in modelHits)
        {
            int rank = linkCount + included.Count + 1;
            string header = $"[证据{rank}] 《{hit.Title}》 {hit.Section} · {hit.Path}\n";
            int available = remaining - Encoding.UTF8.GetByteCount(header) - 2;
            int take = characters - header.Length - 2;
            int bytes = 0, length = 0;
            foreach (var rune in hit.Snippet.EnumerateRunes())
            {
                if (bytes + rune.Utf8SequenceLength > available || length + rune.Utf16SequenceLength > take) break;
                bytes += rune.Utf8SequenceLength;
                length += rune.Utf16SequenceLength;
            }
            if (length < Math.Min(hit.Snippet.Length, 16) || length == 0) continue;
            userPrompt.Append(header).Append(hit.Snippet, 0, length).Append("\n\n");
            remaining = available - bytes;
            characters -= header.Length + length + 2;
            included.Add(hit with { Rank = rank, Snippet = hit.Snippet[..length] });
        }
        if (included.Count == 0) return null;
        userPrompt.Append(suffix);

        var payload = new
        {
            messages = new object[]
            {
                new { role = "system", content = systemPrompt.ToString() },
                new { role = "user", content = userPrompt.ToString() }
            },
            temperature = 0.1,
            max_tokens = model.MaxTokens,
            stream = false
        };

        return new StringContent(JsonSerializer.Serialize(payload), Encoding.UTF8, "application/json");
    }

    // MAJOR-5: Validate every JSON level with TryGetProperty + ValueKind + array length checks.
    internal static bool TryExtractLlamaContent(string body, out string content)
    {
        content = string.Empty;
        if (string.IsNullOrWhiteSpace(body)) return false;
        try
        {
            using var parsed = JsonDocument.Parse(body);
            JsonElement rootEl = parsed.RootElement;
            if (rootEl.ValueKind != JsonValueKind.Object) return false;
            if (!rootEl.TryGetProperty("choices", out JsonElement choicesEl)
                || choicesEl.ValueKind != JsonValueKind.Array
                || choicesEl.GetArrayLength() == 0)
                return false;

            JsonElement firstChoice = choicesEl[0];
            if (firstChoice.ValueKind != JsonValueKind.Object) return false;
            if (!firstChoice.TryGetProperty("message", out JsonElement messageEl)
                || messageEl.ValueKind != JsonValueKind.Object)
                return false;
            if (!messageEl.TryGetProperty("content", out JsonElement contentEl)
                || contentEl.ValueKind != JsonValueKind.String)
                return false;

            string? text = contentEl.GetString();
            if (string.IsNullOrWhiteSpace(text)) return false;
            content = text.Trim();
            return true;
        }
        catch (Exception ex) when (ex is InvalidOperationException or JsonException or DecoderFallbackException)
        {
            return false;
        }
    }

    private static string BuildTierADeterministicAnswer(SearchResponse retrieval)
    {
        var sb = new StringBuilder();
        if (!string.IsNullOrWhiteSpace(retrieval.TierANotice))
            sb.AppendLine(retrieval.TierANotice);
        sb.AppendLine();

        if (retrieval.VerifiedOriginals.Count > 0)
        {
            sb.AppendLine($"已审权威机构原件（共 {retrieval.VerifiedOriginals.Count} 份，请直接点击链接核对原文）：");
            foreach (var orig in retrieval.VerifiedOriginals)
            {
                string kindText = orig.ContentKind == "pdf_catalog_summary" ? "PDF 原件（仅索引目录摘要）" : "已审机构原文正文";
                sb.AppendLine($"- 《{orig.Title}》[{kindText}]");
                sb.AppendLine($"  出处：{orig.Issuer} · 日期：{orig.Date} · 适用地区：{orig.Region}");
                sb.AppendLine($"  链接：{orig.Url}（盘内路径：{orig.Path}）");
            }
        }
        else
        {
            sb.AppendLine("已审权威机构原件：盘内当前无该主题的已审机构原件正文（明确资料缺口）。");
        }

        if (retrieval.LocaleCard is not null)
        {
            sb.AppendLine();
            sb.AppendLine($"中立换算与应急号码伴随卡：《{retrieval.LocaleCard.Title}》");
            sb.AppendLine($"  链接：{retrieval.LocaleCard.Url}（{retrieval.LocaleCard.Note}）");
        }

        if (!string.IsNullOrWhiteSpace(retrieval.EvidenceGap))
        {
            sb.AppendLine();
            sb.AppendLine(retrieval.EvidenceGap);
        }

        if (!string.IsNullOrWhiteSpace(retrieval.BackgroundReadingNote))
        {
            sb.AppendLine();
            sb.AppendLine(retrieval.BackgroundReadingNote);
        }

        return sb.ToString().Trim();
    }

    private static string BuildOfflineFallbackSummary(SearchResponse retrieval)
    {
        if (retrieval.Results.Count == 0)
            return "盘内现有文本与索引中暂未匹配到相关条目。建议换用更短的关键词（如「停电」「太阳能」「台账」「防汛」），或打开应急原文目录人工查阅。";

        var sb = new StringBuilder();
        sb.AppendLine($"已从盘内资料检出 {retrieval.Results.Count} 条最相关原文证据（按相关性排序）：");
        foreach (var hit in retrieval.Results)
        {
            sb.AppendLine($"- [证据{hit.Rank}] 《{hit.Title}》（{hit.SourceLabel} · {hit.Section}）：{hit.Snippet}");
        }
        return sb.ToString().Trim();
    }

    // Validate the original authority: URL libraries can erase an explicit :80 and
    // silently collapse non-root paths, octal IP components or a trailing colon.
    private static bool IsLoopbackAuthority(string raw, bool requirePort, out string host, out int port)
    {
        int colon = raw.IndexOf(':');
        host = colon < 0 ? raw : raw[..colon];
        port = 80;
        if (colon < 0 && requirePort) return false;
        if (colon >= 0)
        {
            var digits = raw.AsSpan(colon + 1);
            if (digits.Length is < 1 or > 5 || digits.ContainsAnyExceptInRange('0', '9')
                || !int.TryParse(digits, NumberStyles.None, CultureInfo.InvariantCulture, out port)
                || port is < 1 or > 65535) return false;
        }
        if (host.Equals("localhost", StringComparison.OrdinalIgnoreCase))
        {
            host = "127.0.0.1"; // No name resolution for model requests.
            return true;
        }
        return host.StartsWith("127.", StringComparison.Ordinal)
            && IPAddress.TryParse(host, out var address) && address.ToString() == host;
    }

    private static bool IsLocalRequest(HttpRequest request)
    {
        if (request.Host.Value is not string host || !IsLoopbackAuthority(host, false, out _, out _))
            return false;
        if (!request.Headers.TryGetValue("Origin", out var origins)) return true;
        return origins.Count == 1 && origins[0] is string origin
            && origin.StartsWith("http://", StringComparison.OrdinalIgnoreCase)
            && IsLoopbackAuthority(origin[7..], false, out _, out _);
    }

    internal static string? NormalizeLoopbackLlamaUrl(string? raw)
    {
        if (raw is null || raw.Length <= 7 || !raw.StartsWith("http://", StringComparison.OrdinalIgnoreCase)) return null;
        string authority = raw.EndsWith('/') ? raw[7..^1] : raw[7..];
        return IsLoopbackAuthority(authority, true, out var host, out var port) ? $"http://{host}:{port}" : null;
    }

    internal async Task HandlePageAsync(HttpContext context)
    {
        if (!HttpMethods.IsGet(context.Request.Method))
        {
            context.Response.StatusCode = StatusCodes.Status405MethodNotAllowed;
            context.Response.Headers.Allow = "GET";
            return;
        }
        var index = snapshot.IsCompletedSuccessfully ? await snapshot : null;
        string summary = index is not null
            ? $"已索引盘内 {index.TotalDocs} 份资料，共 {index.TotalChunks} 条段落。"
            : "盘内索引尚未就绪，可先直接浏览资料。";
        string warningBanner = index?.PolicyUnavailable == true
            ? "<div class=\"warn-banner\">Tier-A 安全策略不可用，已停用模型生成。请先核验规则与原件。</div>"
            : index is not null && index.IndexWarnings.Count > 0
            ? $"<div class=\"warn-banner\">索引启动提示：部分目录或文件存在读取跳过（共 {index.IndexWarnings.Count} 条），资料首页与已索引条目仍可正常查阅。</div>"
            : string.Empty;

        string html = $$"""
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>盘内检索与引用问答 · 智识火种 KE</title>
  <style>
    :root { color-scheme: light; color: #172f32; background: #f5f3ec; font: 16px/1.6 system-ui, "Microsoft YaHei", "PingFang SC", sans-serif; --paper: #fffdf7; --line: #cbd1c8; --green: #174e4c; --orange: #a13f1b; --muted: #506262; }
    * { box-sizing: border-box; }
    body { margin: 0; }
    main { max-width: 58rem; margin: 0 auto; padding: 1.2rem .9rem 3rem; }
    nav { display: flex; flex-wrap: wrap; gap: 1rem; margin-bottom: 1rem; font-size: .92rem; }
    nav a { color: var(--green); font-weight: 700; text-decoration: none; }
    .hero { background: #163b3b; color: #fffdf4; padding: 1.4rem; border-radius: .9rem; margin-bottom: 1rem; }
    .hero h1 { margin: 0 0 .4rem; font-size: clamp(1.5rem, 4.5vw, 2.2rem); }
    .hero p { margin: 0; opacity: .92; font-size: .95rem; }
    .warn-banner { border-left: 5px solid #b45309; background: #fffbeb; color: #78350f; padding: .75rem 1rem; border-radius: .5rem; margin-bottom: 1rem; font-size: .9rem; }
    .card { background: var(--paper); border: 1px solid var(--line); border-radius: .85rem; padding: 1.15rem; margin-bottom: 1rem; }
    form { display: flex; flex-direction: column; gap: .75rem; }
    .input-row { display: flex; gap: .6rem; flex-wrap: wrap; }
    input[type=search] { flex: 1 1 16rem; font: inherit; padding: .7rem .85rem; border: 1px solid #8fa39b; border-radius: .55rem; background: #fff; }
    button.primary { background: var(--green); color: #fff; border: 0; padding: .7rem 1.3rem; border-radius: .55rem; font: inherit; font-weight: 700; cursor: pointer; }
    button.primary:disabled { opacity: .6; }
    .controls { display: flex; flex-wrap: wrap; gap: 1rem; align-items: center; font-size: .9rem; color: var(--muted); }
    .samples { display: flex; flex-wrap: wrap; gap: .45rem; }
    .sample-btn { border: 1px solid #b5c4bc; background: #f6f8f3; color: #174e4c; border-radius: 999px; padding: .3rem .75rem; font-size: .85rem; cursor: pointer; }
    .tier-a { border-left: 5px solid #b91c1c; background: #fef2f2; color: #7f1d1d; padding: .9rem 1rem; border-radius: .55rem; margin-bottom: 1rem; font-weight: 600; }
    .gap-box { border-left: 4px solid #b45309; background: #fffbeb; color: #78350f; padding: .75rem .95rem; border-radius: .5rem; margin-top: .75rem; font-size: .92rem; }
    .originals-box { margin-top: .75rem; padding: .8rem 1rem; background: #f0fdf4; border: 1px solid #86efac; border-radius: .55rem; }
    .originals-box ul { margin: .4rem 0 0; padding-left: 1.2rem; }
    .status { font-size: .92rem; color: var(--muted); margin-bottom: .75rem; }
    .answer { white-space: pre-wrap; line-height: 1.7; background: #f9faf5; border: 1px solid #d5ddd4; border-radius: .65rem; padding: 1rem; }
    .evidence-list { display: flex; flex-direction: column; gap: .75rem; }
    .evidence-item { border: 1px solid var(--line); border-radius: .65rem; padding: .9rem 1rem; background: #fff; }
    .evidence-head { display: flex; justify-content: space-between; gap: .5rem; flex-wrap: wrap; align-items: baseline; margin-bottom: .35rem; }
    .tag { display: inline-block; font-size: .78rem; font-weight: 700; padding: .12rem .5rem; border-radius: 999px; background: #e3ece7; color: #174e4c; margin-right: .4rem; }
    .tag.warn { background: #fee2e2; color: #991b1b; }
    .snippet { margin: .45rem 0; font-size: .95rem; }
    .meta { font-size: .82rem; color: var(--muted); word-break: break-all; }
    [hidden] { display: none !important; }
  </style>
</head>
<body>
<main>
  <nav>
    <a href="/">← 离线资料首页</a>
    <a href="/lan/">手机扫码共享</a>
    <a href="/core/index.html">随身小册</a>
    <a href="/maps/">地区离线地图</a>
  </nav>
  <section class="hero">
    <h1>盘内离线检索与引用问答</h1>
    <p>{{summary}}涉及 Tier-A 生命安全或零证据查询时硬阻断 AI 自由生成，直达已审权威原件与缺口说明。</p>
  </section>
  {{warningBanner}}
  <section class="card">
    <form id="ask-form" autocomplete="off">
      <div class="input-row">
        <input id="q" type="search" placeholder="输入问题，例如：停电后冰箱里的食物怎么处理？太阳能光伏线径怎么算？" required>
        <button id="submit-btn" class="primary" type="submit">检索 / 提问</button>
      </div>
      <div class="controls">
        <label><input id="use-llm" type="checkbox" checked> 仅限已审技术主题且有正文依据时，自动结合本机 AI 模型引用作答（未启动则自动降级为纯离线检索）</label>
      </div>
      <div class="samples">
        <button type="button" class="sample-btn" data-q="停电后冰箱食品安全">停电后冰箱食品安全</button>
        <button type="button" class="sample-btn" data-q="一氧化碳中毒预防">一氧化碳中毒预防</button>
        <button type="button" class="sample-btn" data-q="灾后饮水安全与预防腹泻">灾后饮水与预防腹泻</button>
        <button type="button" class="sample-btn" data-q="太阳能光伏线径">太阳能光伏线径</button>
        <button type="button" class="sample-btn" data-q="家庭应急物资清单">家庭应急物资清单</button>
        <button type="button" class="sample-btn" data-q="余量计算 物资台账">余量计算与台账</button>
      </div>
    </form>
  </section>
  <div id="tier-a-box" class="tier-a" hidden></div>
  <section id="result-card" class="card" hidden>
    <div id="status-line" class="status"></div>
    <h2>回答与盘内摘要</h2>
    <div id="answer-box" class="answer"></div>
    <div id="originals-box" class="originals-box" hidden></div>
    <div id="gap-box" class="gap-box" hidden></div>
  </section>
  <section id="evidence-card" class="card" hidden>
    <h2>盘内原文证据卡片</h2>
    <div id="evidence-list" class="evidence-list"></div>
  </section>
</main>
<script>
const form = document.getElementById("ask-form");
const qInput = document.getElementById("q");
const useLlm = document.getElementById("use-llm");
const submitBtn = document.getElementById("submit-btn");
const tierABox = document.getElementById("tier-a-box");
const resultCard = document.getElementById("result-card");
const statusLine = document.getElementById("status-line");
const answerBox = document.getElementById("answer-box");
const originalsBox = document.getElementById("originals-box");
const gapBox = document.getElementById("gap-box");
const evidenceCard = document.getElementById("evidence-card");
const evidenceList = document.getElementById("evidence-list");

// Keep /ask/ usable on reader bundles without the home page script.
function normalizeChat(value) {
  if (typeof value !== "string") return "";
  const match = /^http:\/\/(localhost|127(?:\.(?:0|[1-9]\d{0,2})){3}):(\d{1,5})\/?$/i.exec(value);
  if (!match) return "";
  const host = match[1].toLowerCase() === "localhost" ? "127.0.0.1" : match[1];
  const port = Number(match[2]);
  if (host.split(".").some(x => Number(x) > 255) || port < 1 || port > 65535) return "";
  return `http://${host}:${port}/`;
}

function resolveChatParam() {
  const params = new URLSearchParams(location.search);
  const supplied = params.has("chat");
  let raw = params.get("chat");
  try {
    if (!supplied) raw = sessionStorage.getItem("ke-chat");
  } catch {}
  const endpoint = normalizeChat(raw);
  try {
    if (endpoint) sessionStorage.setItem("ke-chat", endpoint);
    else if (supplied || raw) sessionStorage.removeItem("ke-chat");
  } catch {}
  return endpoint;
}

function evidenceLink(path, label) {
  const link = document.createElement("a");
  link.textContent = label;
  // Only canonical local file paths. No authority, dot segments or encoded separators.
  if (typeof path === "string" && /^\/(?:core|resources|offgrid-power|examples)\/(?:[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\/)*[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\/?$/.test(path)) {
    const url = new URL(path, location.origin);
    if (url.origin === location.origin && url.pathname === path) link.href = url.href;
  }
  return link;
}
const chatParam = resolveChatParam();

for (const btn of document.querySelectorAll(".sample-btn")) {
  btn.addEventListener("click", () => {
    qInput.value = btn.dataset.q;
    form.requestSubmit();
  });
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const question = qInput.value;
  if (!question.trim()) return;
  submitBtn.disabled = true;
  statusLine.textContent = "正在检索盘内原文…";
  resultCard.hidden = false;
  answerBox.textContent = "";
  tierABox.hidden = true;
  originalsBox.hidden = true;
  originalsBox.replaceChildren();
  gapBox.hidden = true;
  evidenceCard.hidden = true;
  evidenceList.replaceChildren();
  try {
    const body = { question, topK: 6, useLlm: useLlm.checked };
    if (chatParam) body.llamaUrl = chatParam;
    const resp = await fetch("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    });
    const data = await resp.json();
    if (!resp.ok) {
      statusLine.textContent = data.error || "请求失败";
      return;
    }
    if (data.tier_a_warning && data.tier_a_notice) {
      tierABox.textContent = data.tier_a_notice;
      tierABox.hidden = false;
    }
    statusLine.textContent = data.status_notice || "";
    answerBox.textContent = data.answer || "";

    const origs = Array.isArray(data.verified_originals) ? data.verified_originals : [];
    if (origs.length || data.locale_card) {
      const heading = document.createElement("strong");
      heading.textContent = "已审机构原件与中立伴随卡直达：";
      const ul = document.createElement("ul");
      for (const o of origs) {
        const li = document.createElement("li");
        const a = evidenceLink(o.url, o.title);
        li.append(a, `（${[o.issuer, o.date, o.region].filter(Boolean).join(" · ")}）`);
        ul.append(li);
      }
      if (data.locale_card) {
        const li = document.createElement("li");
        const a = evidenceLink("/core/locale-cn-card.html", data.locale_card.title);
        li.append(a, `（${data.locale_card.note}）`);
        ul.append(li);
      }
      originalsBox.append(heading, ul);
      originalsBox.hidden = false;
    }
    if (data.evidence_gap) {
      gapBox.textContent = data.evidence_gap;
      gapBox.hidden = false;
    }

    const items = Array.isArray(data.evidence) ? data.evidence : [];
    if (items.length) {
      evidenceCard.hidden = false;
      for (const item of items) {
        const div = document.createElement("article");
        div.className = "evidence-item";
        const head = document.createElement("div");
        head.className = "evidence-head";
        const left = document.createElement("div");
        const badge = document.createElement("span");
        badge.className = "tag";
        badge.textContent = `[证据${item.rank}] ${item.source_label}`;
        left.append(badge);
        if (item.tier_a) {
          const warn = document.createElement("span");
          warn.className = "tag warn";
          warn.textContent = "Tier-A 核对原件";
          left.append(warn);
        }
        const link = evidenceLink(item.url, `${item.title} · ${item.section}`);
        left.append(link);
        head.append(left);
        const score = document.createElement("small");
        score.className = "meta";
        score.textContent = `相关度 ${item.score}`;
        head.append(score);
        const snip = document.createElement("p");
        snip.className = "snippet";
        snip.textContent = item.snippet;
        const meta = document.createElement("div");
        meta.className = "meta";
        meta.textContent = [item.path, item.issuer, item.date, item.region].filter(Boolean).join(" · ");
        div.append(head, snip, meta);
        evidenceList.append(div);
      }
    }
  } catch (err) {
    statusLine.textContent = "本机服务暂时不可达，请检查 KE 是否仍在运行。";
  } finally {
    submitBtn.disabled = false;
  }
});
</script>
</body>
</html>
""";
        context.Response.Headers.CacheControl = "no-store";
        context.Response.Headers.XContentTypeOptions = "nosniff";
        context.Response.Headers.ContentSecurityPolicy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'";
        context.Response.ContentType = "text/html; charset=utf-8";
        await context.Response.WriteAsync(html, Encoding.UTF8);
    }
}
