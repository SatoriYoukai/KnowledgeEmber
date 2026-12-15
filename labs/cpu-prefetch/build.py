"""Rebuild two private CPU-only variants from pinned local inputs. No download path."""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tarfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from guard import (LAB, REPO, MIB, RESERVE, MAX_WORK, fs, check_input, guarded, host, local, require, sha)

COMMIT = "fe1563f36b91a9c99b99e1a347e43edde8e5f880"
TREE = "b16e9c0ae30024b4d2bb6eff61870645df49ae42"
SOURCE = dict(id="llama.cpp-b13267", bytes=41_068_194,
              sha256="b0482e0588ccfb4bda4a46f76672fe7de4f6fb2d5fb0cb06a7b8234944c586fe",
              url="https://codeload.github.com/ggml-org/llama.cpp/tar.gz/" + COMMIT)
KIT_LOCK = "54c2bb9962e8a30c8270e34c5efc3d5fee579f53087fa7d435b95fbba2af7b2b"
KIT_TREE = "c0f69c38005d7f0b9271288bbc543c0607c964afcc77d8fa96a6ed356302b692"
KIT_LISTING = "e29d4d14a83e57f47f2a2bed0d008677b5903680a751d61d6e41d68b5a33b54b"
PATCHES = {
    "src/llama-model.cpp": ("load-prefetch.diff", "f7ad364c21b0b7e73955ad101e9a25cd9d45187c4aa8cfb0feeb8c17e8bd5c97",
                           "20efad890471e48ca421ee2241311ea8fbe6fe88e831dd1cf22d46849cb6fec9"),
    "ggml/src/ggml-cpu/ggml-cpu.c": ("expert.diff", "3a272333c875397cd3706f16977610ca8c140b82831da99f6f21465ef451a476",
                                     "b30bdf2ab5c495c6c2912e36ccacecbc6f0f1e2da83ca24b2771f0ab0ef1460b"),
}
PARTS = {"ggml", "src", "include", "cmake", "vendor", "common", "licenses", "CMakeLists.txt", "LICENSE",
         "AUTHORS", "llama.cpp.pc.in", "llama-config.cmake.in", ".gitattributes", ".gitmodules"}
LOCAL_INPUTS = ("CMakeLists.txt", "runner.cpp", "ke-expert-prefetch.h", "test-prefetch.c", "test-operator.c")
VARIANTS = ("sched4", "expert")


def kit_lock():
    """Read the existing KE producer lock as data without executing its fetch or installation code."""
    tree = ast.parse((REPO / "scripts/prepare-whisper-static.py").read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.Assign) and
                any(isinstance(t, ast.Name) and t.id == "ASSETS" for t in n.targets))
    rows = [ast.literal_eval(n) for n in node.value.elts if isinstance(n, ast.Dict)
            and any(isinstance(v, ast.Constant) and v.value == "w64devkit-2.11.0-x64" for v in n.values)]
    require(len(rows) == 1 and rows[0]["sha256"] == KIT_LOCK and rows[0]["bytes"] == 68_801_240,
            "Unexpected KE toolchain lock.")
    return rows[0]


def check_kit(kit):
    entries = []
    for here, dirs, files in os.walk(local(kit, directory=True), followlinks=False):
        for d in dirs:
            fs._inspect(Path(here) / d)
        for f in files:
            file = Path(here) / f
            size = fs._inspect(file).st_size
            entries.append(dict(path=file.relative_to(kit).as_posix(), bytes=size, sha256=sha(file)))
    entries.sort(key=lambda e: e["path"])
    canonical = json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()
    require(len(entries) == 9451 and hashlib.sha256(canonical).hexdigest() == KIT_TREE, "Changed toolchain tree.")
    return {e["path"]: e["sha256"] for e in entries if e["path"] in
            {"bin/" + name + ".exe" for name in ("gcc", "g++", "ld", "cmake", "ninja", "objdump", "ar")}}


def listing_digest(listing):
    """The common subprocess adapter separates stdout and stderr with one newline."""
    seen = {}
    lines = listing.rstrip("\r\n").splitlines()
    for name in lines:
        clean = name.rstrip("/")
        key = fs._key(clean)
        require(clean.split("/")[0] == "w64devkit", "Unexpected toolkit root.")
        # Exactly these two upstream directory records differ in case, with distinct children.
        # The complete listing AND extracted inventory are pinned independently.
        if key in seen:
            require({seen[key], name} == {"w64devkit/share/nsis/Bin/", "w64devkit/share/nsis/bin/"},
                    "Unexpected case collision.")
        seen[key] = name
    return hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()


def extract_kit(work, archive):
    archive = check_input(archive, kit_lock())
    tar = Path(os.environ["SYSTEMROOT"]) / "System32/tar.exe"
    require(listing_digest(run(work, [tar, "-tf", archive], limit=320)) == KIT_LISTING,
            "Unexpected toolchain archive listing.")
    check_input(archive, kit_lock())
    target = work / "kit"
    target.mkdir()
    run(work, [tar, "-xf", archive, "-C", target], limit=600)
    return target / "w64devkit"


def patch(rel, content):
    """Strict unified diff for a single pinned file. Neither offsets nor fuzz are accepted."""
    name, before, after = PATCHES[rel]
    require(hashlib.sha256(content).hexdigest() == before, "Patch preimage changed.")
    src = content.decode().splitlines(True)
    diff = (LAB / name).read_text(encoding="utf-8").splitlines(True)
    require(diff[:2] == ["--- a/" + rel + "\n", "+++ b/" + rel + "\n"], "Patch paths changed.")
    out = []
    i, pos = 2, 0
    while i < len(diff):
        m = re.fullmatch(r"@@ -(\d+),(\d+) \+(\d+),(\d+) @@\n", diff[i])
        require(m, "Expected a patch hunk.")
        a, count, b, changes = map(int, m.groups())
        require(a - 1 >= pos, "Overlapping patch.")
        out.extend(src[pos:a-1])
        pos = a - 1
        require(b - 1 == len(out), "Unexpected line offset.")
        i += 1
        while i < len(diff) and not diff[i].startswith("@@ "):
            mark, line = diff[i][0], diff[i][1:]
            require(mark in " +-", "Unexpected patch line.")
            if mark != "+":
                require(pos < len(src) and src[pos] == line, "Patch context changed.")
                pos += 1
            if mark != "-":
                out.append(line)
            i += 1
        require(pos == a - 1 + count and len(out) == b - 1 + changes, "Patch span mismatch.")
    result = "".join(out + src[pos:]).encode()
    require(hashlib.sha256(result).hexdigest() == after, "Patch result changed.")
    return result


def git_id(category,data):
    return hashlib.sha1(f"{category} {len(data)}\0".encode()+data).digest()


def tree_id(node):
    rows=[]
    for name,obj in node.items():
        key=name.encode("utf-8")
        if isinstance(obj,dict):
            mode=b"40000"
            value=tree_id(obj)
            sort=key+b"/"
        else:
            mode,value=obj
            sort=key
        rows.append((sort,mode+b" "+key+b"\0"+value))
    return git_id("tree",b"".join(record for _,record in sorted(rows)))


def expert_header(data):
    """Only gate the two direct stderr writes in the private CPU compilation copy.

    The long test can invoke this operator tens of thousands of times. Both
    prefetch and the unmodified operator smoke test must remain active.
    """
    begin = b"#ifndef KE_TEST_PLANNER_ONLY\n"
    report = b'fprintf(stderr, "KE_EXPERT '
    require(data.count(begin) == 1 and data.count(report) == 2, "Review expert diagnostic sites.")
    data = data.replace(begin, begin + b"int ke_lab_expert_details = 1;\n")
    return data.replace(report, b"if (ke_lab_expert_details) " + report)


def unpack_source(work, archive):
    check_input(archive, SOURCE)
    src = work / "src"
    src.mkdir()
    seen, tree, saved = set(), {}, {}
    files = total = 0
    with tarfile.open(archive, "r:gz") as tar:
        require(tar.pax_headers.get("comment") == COMMIT, "Source commit mismatch.")
        for entry in tar:
            key = fs._key(entry.name)
            parts = entry.name.split("/")
            require(parts.pop(0) == "llama.cpp-" + COMMIT and key not in seen and len(seen) < 9000,
                    "Unexpected source member.")
            seen.add(key)
            require(entry.type in (b"0", b"5") and not entry.issparse(), "Unsupported archive entry.")
            if entry.isdir():
                continue
            total += entry.size
            files += 1
            require(parts and 0 <= entry.size <= 24_000_000 and total <= 240_000_000, "Archive size limit.")
            with tar.extractfile(entry) as stream:
                data = stream.read(entry.size + 1)
            require(len(data) == entry.size, "Short source entry.")
            node = tree
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = (b"100755" if entry.mode & 0o111 else b"100644", git_id("blob", data))
            if parts[0] not in PARTS:
                continue
            rel = "/".join(parts)
            if rel in PATCHES:
                data = patch(rel, data)
            path = src / rel
            require(path.is_relative_to(src) and len(str(path)) < 255, "Choose a shorter local work path.")
            path.parent.mkdir(parents=True, exist_ok=True)
            with local(path, new=True).open("xb") as f:
                f.write(data)
            saved[path] = hashlib.sha256(data).hexdigest()
    require(tree_id(tree).hex() == TREE and files == 5154, "Source Git tree mismatch.")
    require(all(src / rel in saved for rel in PATCHES), "Missing patched files.")
    for name in LOCAL_INPUTS:
        data = local(LAB / name).read_text(encoding="utf-8").encode()
        with (work / name).open("xb") as f:
            f.write(data)
        saved[work / name] = hashlib.sha256(data).hexdigest()
    header = src / "ggml/src/ggml-cpu/ke-expert-prefetch.h"
    private_header = expert_header((work / header.name).read_bytes())
    with header.open("xb") as f:
        f.write(private_header)
    saved[header] = hashlib.sha256(private_header).hexdigest()
    require(all(sha(p) == pin for p, pin in saved.items()), "Extracted sources changed.")
    return saved


ON="""CMAKE_EXPORT_COMPILE_COMMANDS GGML_CPU GGML_STATIC GGML_AVX GGML_AVX2 GGML_BMI2 GGML_FMA GGML_F16C GGML_SSE42
FETCHCONTENT_FULLY_DISCONNECTED FETCHCONTENT_UPDATES_DISCONNECTED CMAKE_DISABLE_FIND_PACKAGE_Git""".split()
OFF="""BUILD_SHARED_LIBS LLAMA_BUILD_IS_DEV LLAMA_BUILD_COMMON LLAMA_BUILD_TESTS LLAMA_BUILD_TOOLS LLAMA_BUILD_EXAMPLES
LLAMA_BUILD_SERVER LLAMA_BUILD_APP LLAMA_BUILD_UI LLAMA_BUILD_MTMD LLAMA_CONNECT LLAMA_OPENSSL LLAMA_SUBPROCESS
LLAMA_USE_PREBUILT_UI LLAMA_LLGUIDANCE LLAMA_USE_SYSTEM_GGML LLAMA_TOOLS_INSTALL LLAMA_TESTS_INSTALL
GGML_NATIVE GGML_CCACHE GGML_CPU_ALL_VARIANTS GGML_BACKEND_DL GGML_OPENMP GGML_OPENMP_FETCH GGML_LTO
GGML_AVX_VNNI GGML_AVX512 GGML_AVX512_VBMI GGML_AVX512_VNNI GGML_AVX512_BF16 GGML_AMX_TILE GGML_AMX_INT8 GGML_AMX_BF16
GGML_CPU_REPACK GGML_CUDA GGML_HIP GGML_VULKAN GGML_SYCL GGML_OPENCL GGML_RPC GGML_BLAS GGML_BUILD_TESTS
GGML_BUILD_EXAMPLES GGML_METAL GGML_CPU_KLEIDIAI GGML_CPU_HBM CMAKE_FIND_USE_PACKAGE_REGISTRY CMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY""".split()
OPTIONS={**{k:"OFF" for k in OFF},**{k:"ON" for k in ON}}
BASE="-march=x86-64 -mtune=generic -mno-avx -mno-avx2 -mno-fma -mno-f16c"

LINK="-static -static-libgcc -static-libstdc++ -Wl,--no-insert-timestamp"
ISA=["-msse4.2","-mf16c","-mfma","-mbmi2","-mavx","-mavx2"]


def run(work, args, tools=None, limit=1060, compile=False):
    attempts = 20 if compile else 1
    for _ in range(attempts):
        stats, stdout, stderr = guarded(args, work, work / "tmp", tools=tools, limit=limit)
        if compile and stats["stopped"] == "memory":
            print("Host memory fluctuated. Rechecking before continuing the same single-job build.", flush=True)
            continue
        if stats["exit_code"] or stats["stopped"]:
            print((stdout + "\n" + stderr)[-2300:], file=sys.stderr)
            raise RuntimeError("Guarded step failed: " + str(stats))
        return stdout + "\n" + stderr
    raise RuntimeError("Host memory did not stabilize.")


def configure(work, kit, variant):
    tools = kit / "bin"
    build = work / "build"
    flags = BASE + " -D_WIN32_WINNT=0x0A00 -DWINVER=0x0A00"
    flags += " -ffile-prefix-map=" + work.as_posix() + "=ke-lab -ffile-prefix-map=" + kit.as_posix() + "=w64devkit"
    cmd = [tools / "cmake.exe", "-S", work, "-B", build, "-G", "Ninja", "-DKE_VARIANT=" + variant,
           f"-DCMAKE_MAKE_PROGRAM={tools/'ninja.exe'}", f"-DCMAKE_C_COMPILER={tools/'gcc.exe'}",
           f"-DCMAKE_CXX_COMPILER={tools/'g++.exe'}", "-DCMAKE_BUILD_TYPE=Release", "-DGIT_EXECUTABLE:FILEPATH=",
           "-DGIT_EXE:FILEPATH=", "-DCMAKE_C_FLAGS=" + flags, "-DCMAKE_CXX_FLAGS=" + flags,
           "-DCMAKE_C_FLAGS_RELEASE=-O2 -DNDEBUG", "-DCMAKE_CXX_FLAGS_RELEASE=-O2 -DNDEBUG",
           "-DCMAKE_EXE_LINKER_FLAGS=" + LINK]
    run(work, cmd + [f"-D{k}={v}" for k,v in OPTIONS.items()], tools, 580)
    return audit(work, kit, variant)


def audit(work, kit, variant):
    build = work / "build"
    cache = (build / "CMakeCache.txt").read_text(encoding="utf-8").splitlines()
    opts = {l.split(":", 1)[0]: l.split("=", 1)[1] for l in cache if ":" in l and "=" in l
            and not l.startswith(("//", "#"))}
    for k, v in {**OPTIONS, "KE_VARIANT": variant, "CMAKE_EXE_LINKER_FLAGS": LINK}.items():
        require(opts.get(k) == v, "Unexpected CMake setting: " + k)
    commands = json.loads((build / "compile_commands.json").read_text(encoding="utf-8"))
    cpu = 0
    seen = set()
    for item in commands:
        src = Path(item["file"])
        require(src.is_relative_to(work) and ".." not in src.parts, "Unexpected compilation unit.")
        rel = src.relative_to(work).as_posix()
        tokens = [a.strip('"') for a in shlex.split(item["command"], posix=False)]
        require(Path(tokens[0]) in (kit / "bin/gcc.exe", kit / "bin/g++.exe"), "Unexpected compiler.")
        require(not any(t.lower().startswith(("@", "-fplugin", "-specs=", "--specs=", "-flto", "/arch:", "-wa,"))
                        for t in tokens), "Compiler override.")
        tuned = src.is_relative_to(work / "src/ggml/src/ggml-cpu")
        require([t for t in tokens if t.lower().startswith("-m")] == BASE.split() + (ISA if tuned else []),
                "Unexpected ISA: " + rel)
        require({"-D_WIN32_WINNT=0x0A00", "-DWINVER=0x0A00", "-DNDEBUG"} <= set(tokens), "Wrong platform.")
        for flag, unit, enabled in (
            ("GGML_SCHED_MAX_SPLIT_INPUTS=4", "src/ggml/src/ggml-backend.cpp", True),
            ("KE_PREFETCH_EXPERTS=1", "src/ggml/src/ggml-cpu/ggml-cpu.c", variant == "expert"),
            ("KE_TRIAL_EXPERT=1", "runner.cpp", variant == "expert"),
        ):
            values = [v for v in tokens if v.startswith("-D" + flag.split("=")[0])]
            require(values == (["-D" + flag] if enabled and rel == unit else []), "Macro scope: " + rel)
        seen.add(rel)
        cpu += int(tuned)
    require(cpu == 17 and {"runner.cpp", "src/ggml/src/ggml-backend.cpp", "src/ggml/src/ggml-cpu/ggml-cpu.c",
            "test-operator.c", "test-prefetch.c"} <= seen, "Unexpected target set.")
    return {f: sha(build / f) for f in ("CMakeCache.txt", "compile_commands.json", "build.ninja", "CMakeFiles/rules.ninja")}


def check_variant(work, kit, variant):
    folder = work / "build/bin"
    exe = folder / ("ke-llama-lab-" + variant + ".exe")
    pe = run(work, [kit / "bin/objdump.exe", "-p", exe], kit / "bin", 250)
    dlls = sorted(set(re.findall(r"DLL Name:\s*(\S+)", pe)))
    require("pei-x86-64" in pe and dlls == ["ADVAPI32.dll", "KERNEL32.dll", "msvcrt.dll"] and
            "PrefetchVirtualMemory" not in pe, "Unexpected PE dependencies.")
    require((b"KE_EXPERT tick_ms=" in exe.read_bytes()) == (variant == "expert"), "Variant marker mismatch.")
    summaries = {}
    for name in ("ke-llama-lab", "ke-prefetch-test", "ke-op-test"):
        program = local(folder / (name + "-" + variant + ".exe"))
        text = run(work, [program, "--self-test"], limit=200)
        require("No model loaded." in text, "Self-test did not complete.")
        if name == "ke-llama-lab":
            require("CLI pairs 512/8 and 2048/192" in text, "Missing fixed profile checks.")
        if name == "ke-op-test":
            good = [l for l in text.splitlines() if l.startswith("PASS cpu=1 split=1 copy=1 ")]
            require(len(good) == 4, "CPU arithmetic test failure.")
            summaries["operator"] = good
            events = [dict(p.split("=", 1) for p in line.split()[1:])
                      for line in text.splitlines() if line.startswith("KE_EXPERT ")]
            if variant == "expert":
                require(len(events) == 4, "Expert event count.")
                for event, ids, size in ((events[0], "0-2,6", "32768"), (events[1], "0,2", "16384")):
                    require(event["ids"] == event["sent_ids"] == event["accepted_ids"] == ids and
                            event["status"] == "ok" and event["submitted_B"] == event["accepted_B"] == size,
                            "Windows did not accept the expected synthetic ranges.")
                require(events[2]["status"] == "not_readonly_map" and events[3]["status"] == "not_weights"
                        and all(e["submitted_B"] == "0" for e in events[2:]), "Unsafe prefetch skipped incorrectly.")
                summaries["accepted_bytes"] = [int(e["accepted_B"]) for e in events]
            else:
                require(not events, "Control triggered prefetch.")
        if name == "ke-prefetch-test":
            require("Planner bounds" in text and "synthetic_windows_readonly=ok" in text, "Planner test.")
        summaries[name] = sha(program)
    return dict(exe=exe.name, sha256=sha(exe), bytes=exe.stat().st_size, imports=dlls, tests=summaries)


def build(args):
    host()
    work = local(args.work, directory=True, new=True)
    require(not work.is_relative_to(REPO) and work.drive and
            not {"package", "assets-derived", "models", "runtimes"}.intersection(p.lower() for p in work.parts),
            "Keep the lab separate from the repository and products.")
    archive = check_input(args.source, SOURCE)
    kit_lock()
    kit = local(args.toolchain, directory=True) if args.toolchain else None
    require(not kit or not work.is_relative_to(kit), "Do not write into the toolchain.")
    # CMake command fragments must not be interpreted as cmd.exe syntax.
    for path in (work, kit):
        if path:
            require(re.fullmatch(r"[A-Za-z]:/[A-Za-z0-9_./+-]+", path.as_posix()) and len(str(path)) <= 125,
                    "Choose a short ASCII build/toolchain path without spaces or shell metacharacters.")
    budget = 355_000_000 if kit else MAX_WORK
    require(shutil.disk_usage(work.parent).free > RESERVE + budget, "Insufficient free space.")
    work.mkdir()
    (work / "tmp").mkdir()
    if not kit:
        kit = extract_kit(work, args.kit_archive)
    print("Verifying all 9451 toolchain files ...", flush=True)
    tools = check_kit(kit)
    print("Reconstructing fixed Git tree and applying two checked patches ...", flush=True)
    saved = unpack_source(work, archive)
    reports = {}
    for name in VARIANTS:
        print("Configuring", name, flush=True)
        state = configure(work, kit, name)
        print("Compiling", name, "offline, one job ...", flush=True)
        cmd = [kit / "bin/cmake.exe", "--build", work / "build", "--target", "ke-llama-lab",
               "ke-op-test", "ke-prefetch-test", "--parallel", "1"]
        run(work, cmd, kit / "bin", compile=True)
        require(audit(work, kit, name) == state and all(sha(p) == v for p, v in saved.items()),
                "Compilation inputs changed.")
        reports[name] = check_variant(work, kit, name)
        print(name, reports[name]["sha256"], "synthetic tests passed.", flush=True)
    require(reports["sched4"]["tests"]["operator"] == reports["expert"]["tests"]["operator"], "Control mismatch.")
    out = work / "out"
    out.mkdir()
    for report in reports.values():
        exe = work / "build/bin" / report["exe"]
        check_input(exe, report)
        shutil.copyfile(exe, out / exe.name)
        check_input(out / exe.name, report)
    for license_file in (work / "src/LICENSE", work / "src/licenses/LICENSE-jsonhpp", kit / "COPYING.MinGW-w64-runtime.txt"):
        shutil.copyfile(license_file, out / license_file.name)
    result = dict(scope="KE private offline experiment only", model_loaded=False, source=SOURCE, git_tree=TREE,
                  toolchain=kit_lock(), kit_tree_sha256=KIT_TREE, tools=tools, variants=reports,
                  private_expert_header_sha256=saved[work / "src/ggml/src/ggml-cpu/ke-expert-prefetch.h"],
                  lab_sources={name: sha(LAB / name) for name in
                               (*LOCAL_INPUTS, "expert.diff", "load-prefetch.diff", "guard.py", "build.py")})
    with (out / "checks.json").open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=True, indent=2)
    used = sum(p.stat().st_size for p in work.rglob("*") if p.is_file())
    require(used <= budget and shutil.disk_usage(work).free > RESERVE, "Storage budget exceeded.")
    print("Finished, bytes", used, "out/checks.json sha256", sha(out / "checks.json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", action="store_true", help="Explicit offline build and model-free tests.")
    parser.add_argument("--work", type=Path, help="New local work directory outside the repository.")
    parser.add_argument("--source", type=Path, help="Local SHA-pinned source tar.gz.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--toolchain", type=Path, help="Read-only extracted w64devkit root.")
    group.add_argument("--kit-archive", type=Path, help="Local w64devkit 7z.exe. Never executed.")
    args = parser.parse_args()
    if not args.build:
        print(json.dumps(dict(downloads=False, model_loaded=False, inputs=[SOURCE, kit_lock()], git_tree=TREE,
                              kit_tree_sha256=KIT_TREE, variants=VARIANTS, max_work_bytes=MAX_WORK), indent=2))
        return
    if not (args.source and args.work and (args.toolchain or args.kit_archive)):
        parser.error("--build requires --source, --work and either --toolchain or --kit-archive.")
    build(args)


if __name__ == "__main__":
    main()
