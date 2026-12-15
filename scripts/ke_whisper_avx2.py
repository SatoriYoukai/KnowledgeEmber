"""Offline experimental Windows x64 Whisper. No automatic installation, selection or execution."""

import argparse
import ctypes
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import stat
import statistics
import subprocess
import sys
import time
import wave


SCRIPTS = Path(__file__).resolve().parent


def _module(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


STATIC = _module("prepare-whisper-static")
PREVIOUS = STATIC.load_existing_producer()
BUILDER = PREVIOUS.builder_module()
FS = _module("ke_integrity")
MODEL = PREVIOUS.MODEL
DOCS = [{"id": "whisper-model-" + name, "name": name, "url": url, "bytes": size, "sha256": pin}
        for name, url, size, pin in PREVIOUS.DOCUMENTS if name != "WHISPER-CPP-LICENSE.txt"]
INPUTS = STATIC.ASSETS + DOCS + [MODEL]
KIT_ID = "w64devkit-2.11.0-x64"
SOURCE_ID = "whisper-v1.9.5-source"
EXE = "whisper-cli-avx2-lab.exe"
ISA_OPTIONS = ["GGML_SSE42", "GGML_F16C", "GGML_FMA", "GGML_BMI2", "GGML_AVX", "GGML_AVX2"]
ISA_FLAGS = ["-msse4.2", "-mf16c", "-mfma", "-mbmi2", "-mavx", "-mavx2"]
SCOPE = "ke-whisper-avx2-experiment-v1"
# Bits from CPUID.01H:ECX and CPUID.07H.0:EBX. F16C is separate from AVX2.
ECX = {"SSE3": 0, "SSSE3": 9, "FMA": 12, "SSE4.1": 19, "SSE4.2": 20, "POPCNT": 23,
       "XSAVE": 26, "OSXSAVE": 27, "AVX": 28, "F16C": 29}
EBX = {"AVX2": 5, "BMI2": 8}
PROBE = r"""
$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitProcess -or -not [System.Runtime.Intrinsics.X86.X86Base]::IsSupported) {exit 2}
$one = [System.Runtime.Intrinsics.X86.X86Base]::CpuId(1,0)
$seven = [System.Runtime.Intrinsics.X86.X86Base]::CpuId(7,0)
if (-not ([System.Runtime.Intrinsics.X86.Avx2]::IsSupported -and
          [System.Runtime.Intrinsics.X86.Fma]::IsSupported -and
          [System.Runtime.Intrinsics.X86.Bmi2]::IsSupported)) {exit 3}
[Console]::WriteLine([string]$one.Item3 + ' ' + [string]$seven.Item2)
"""


def require(ok, message):
    if not ok:
        raise ValueError(message)


def plan():
    return {"scope": SCOPE, "release": False, "download_bytes": 0, "verified": False,
            "inputs": INPUTS, "locked_bytes": sum(a["bytes"] for a in INPUTS),
            "source_commit": STATIC.WHISPER_COMMIT, "toolchain_commit": STATIC.W64_COMMIT,
            "program": EXE, "parallel_jobs": 1, "build_launches_program": False,
            "run_requires": [*ECX, *EBX, "Windows XSAVE/AVX/AVX2", "enabled XMM/YMM state"],
            "ggml_cpu_flags": ISA_FLAGS, "generic_flags": STATIC.BASELINE_FLAGS,
            "link_flags": STATIC.LINK_FLAGS, "options": options()}


def options():
    require(set(ISA_OPTIONS) < set(STATIC.OFF_OPTIONS), "Review upstream CPU switches.")
    values = {key: "ON" if key in ISA_OPTIONS else "OFF" for key in STATIC.OFF_OPTIONS}
    values.update(GGML_STATIC="ON", GGML_CPU="ON", WHISPER_BUILD_EXAMPLES="ON",
                  FETCHCONTENT_FULLY_DISCONNECTED="ON", FETCHCONTENT_UPDATES_DISCONNECTED="ON",
                  CMAKE_DISABLE_FIND_PACKAGE_Git="ON", CMAKE_FIND_USE_PACKAGE_REGISTRY="OFF",
                  CMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY="OFF")
    return values


def local(path, **kind):
    require(path.is_absolute() and not path.drive.startswith("\\"), "Use an absolute local path.")
    if os.name == "nt":
        require(ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 6), "Local storage required.")
    return FS._checked(path, **kind)


def fresh_directory(path):
    new = local(path, directory=True, new=True)
    reserved = {"assets-derived", "runtimes", "package", "models", "whisper-static"}
    require(not reserved.intersection(part.casefold() for part in new.parts),
            "Keep the experiment outside production component and packaging directories.")
    return new


def plain(path):
    # Only for pinned read-only cache files, or an explicitly trusted installed pwsh.
    # Those may have legitimate hard links. New outputs and the candidate use the stricter FS._checked.
    FS._part(path.name)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
            f"Not an ordinary file: {path}")
    return path


def locked(store, assets):
    paths = {}
    for asset in assets:
        pin = FS._hash(asset["sha256"])
        path = plain(store / (pin + ".asset"))
        require(BUILDER.verify(path, pin, asset["bytes"]), f"Cache mismatch: {asset['id']}")
        paths[asset["id"]] = path
    return paths


def write_new(path, data):
    with path.open("x", encoding="utf-8") as out:
        json.dump(data, out, indent=2, ensure_ascii=False)
        out.write("\n")


def environment(root, kit=None):
    system = Path(os.environ["SYSTEMROOT"])
    temporary = root / "tmp"
    temporary.mkdir(exist_ok=True)
    paths = ([kit / "bin"] if kit else []) + [system / "System32", system]
    env = {k: v for k, v in os.environ.items() if k.upper() in
           {"SYSTEMROOT", "WINDIR", "PATHEXT", "SYSTEMDRIVE", "OS", "PROCESSOR_ARCHITECTURE"}}
    env.update({k: str(temporary) for k in
                ["TMP", "TEMP", "TMPDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOME"]})
    env.update(PATH=os.pathsep.join(map(str, paths)), COMSPEC=str(system / "System32/cmd.exe"),
               SOURCE_DATE_EPOCH="0", CMAKE_BUILD_PARALLEL_LEVEL="1",
               OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
               GIT_CEILING_DIRECTORIES=str(root), POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off")
    return env


def cpu_features(ecx, ebx, windows, xstate):
    checks = {name: bool(ecx & (1 << bit)) for name, bit in ECX.items()}
    checks.update({name: bool(ebx & (1 << bit)) for name, bit in EBX.items()})
    checks.update({"Windows " + name: bool(windows.get(code)) for name, code in
                   [("XSAVE", 17), ("AVX", 39), ("AVX2", 40)]})
    checks["XMM/YMM"] = xstate & 6 == 6
    missing = [name for name, ok in checks.items() if not ok]
    require(not missing, "Unsupported CPU/OS: " + ", ".join(missing))
    return checks


def check_host(pwsh, env, cwd):
    # Use only the operator's trusted, absolute PowerShell 7 path. No PATH or profile lookup.
    local(pwsh.parent, directory=True)
    require(plain(pwsh).name.casefold() == "pwsh.exe", "Supply your installed x64 pwsh.exe.")
    result = subprocess.run([str(pwsh), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", PROBE],
                            cwd=cwd, env=env, capture_output=True, check=True, timeout=20,
                            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    ecx, ebx = map(int, result.stdout.split())
    kernel = ctypes.windll.kernel32
    kernel.GetEnabledXStateFeatures.restype = ctypes.c_uint64
    flags = {code: kernel.IsProcessorFeaturePresent(code) for code in (17, 39, 40)}
    return cpu_features(ecx, ebx, flags, kernel.GetEnabledXStateFeatures())


def configuration(kit, source, build):
    tools = kit / "bin"
    cmd = [tools / "cmake.exe", "-S", source, "-B", build, "-G", "Ninja",
           f"-DCMAKE_MAKE_PROGRAM={tools / 'ninja.exe'}", f"-DCMAKE_C_COMPILER={tools / 'gcc.exe'}",
           f"-DCMAKE_CXX_COMPILER={tools / 'g++.exe'}", "-DCMAKE_BUILD_TYPE=Release",
           "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", "-DGIT_EXECUTABLE:FILEPATH=", "-DGIT_EXE:FILEPATH=",
           f"-DCMAKE_C_FLAGS={STATIC.BASELINE_FLAGS}", f"-DCMAKE_CXX_FLAGS={STATIC.BASELINE_FLAGS}",
           "-DCMAKE_C_FLAGS_RELEASE=-O2 -DNDEBUG", "-DCMAKE_CXX_FLAGS_RELEASE=-O2 -DNDEBUG",
           f"-DCMAKE_EXE_LINKER_FLAGS={STATIC.LINK_FLAGS}"]
    return cmd + [f"-D{k}={v}" for k, v in options().items()]


def audit_flags(entries, source, kit):
    cpu, generic = [], []
    for entry in entries:
        unit = FS._checked(Path(entry["file"]))
        require(unit.is_relative_to(source), f"Source outside extracted tree: {unit}")
        tokens = entry.get("arguments") or shlex.split(entry["command"], posix=False)
        flags = [token.strip('"') for token in tokens]
        require(Path(flags[0]) in {kit / "bin/gcc.exe", kit / "bin/g++.exe"}, "Unexpected compiler.")
        require("-O2" in flags and "-DNDEBUG" in flags, f"Release flags missing: {unit}")
        for arg in flags:
            require(not arg.lower().startswith(("@", "-fplugin", "-specs=", "--specs=", "/arch:", "-flto",
                                                "-xclang", "-wrapper", "-wa,", "-xassembler")),
                    f"Unaudited compiler directive: {arg}")
        machine = [arg for arg in flags if arg.lower().startswith("-m")]
        tuned = unit.is_relative_to(source / "ggml/src/ggml-cpu")
        expected = STATIC.BASELINE_FLAGS.split() + (ISA_FLAGS if tuned else [])
        require(machine == expected, f"Unexpected ISA or flag order in {unit}: {machine}")
        if tuned:
            cpu.append(unit.relative_to(source).as_posix())
        else:
            generic.append(entry)
    require(cpu and generic, "Missing CPU or generic compilation units.")
    return cpu, generic


def audit_configuration(work, kit):
    commands = work / "build/compile_commands.json"
    cache = work / "build/CMakeCache.txt"
    values = {line.split(":", 1)[0]: line.split("=", 1)[1] for line in cache.read_text(encoding="utf-8").splitlines()
              if not line.startswith(("//", "#")) and ":" in line and "=" in line}
    for name, value in {**options(), "CMAKE_EXE_LINKER_FLAGS": STATIC.LINK_FLAGS}.items():
        require(values.get(name) == value, f"Unexpected CMake value: {name}")
    cpu, generic = audit_flags(json.loads(commands.read_bytes()), work / "source", kit)
    subset = work / "generic-units.json"
    write_new(subset, generic)
    return {"ggml_cpu": cpu, "ggml_cpu_flags": ISA_FLAGS,
            "generic_only": STATIC.audit_compile_commands(subset, BUILDER),
            "compile_commands_sha256": BUILDER.digest(commands), "cmake_cache_sha256": BUILDER.digest(cache)}


def inspect_isa(lines):
    counts = dict(avx2=0, fma=0, f16c=0, bmi2=0)
    # Intel objdump prints address, raw bytes and assembly as tab-separated columns.
    for line in lines:
        fields = line.split("\t", 2)
        if len(fields) != 3 or not fields[0].strip().endswith(":"):
            continue
        raw, assembly = fields[1].strip(), fields[2].lower().strip()
        if not assembly:
            continue
        mnemonic = assembly.split()[0]
        require(not raw.startswith("62 ") and not re.search(r"\b(?:zmm\d+|k[0-7]|tmm\d+)\b", assembly),
                "Unexpected EVEX, AVX-512 or AMX indication.")
        if mnemonic in {"vpermd", "vpbroadcastd", "vpmaddwd", "vpmaddubsw", "vpaddd"} and "ymm" in assembly:
            counts["avx2"] += 1
        elif mnemonic.startswith(("vfmadd", "vfmsub", "vfnmadd", "vfnmsub")):
            counts["fma"] += 1
        elif mnemonic in {"vcvtph2ps", "vcvtps2ph"}:
            counts["f16c"] += 1
        elif mnemonic in {"bzhi", "mulx", "pdep", "pext", "rorx", "sarx", "shlx", "shrx"}:
            counts["bmi2"] += 1
    require(all(counts.values()), f"Missing ISA evidence: {counts}")
    return counts


def prepare_sources(work, cache):
    archive = Path(os.environ["SYSTEMROOT"]) / "System32/tar.exe"
    specs = {a["id"]: a for a in STATIC.ASSETS}
    # Copy just the two unpacked archives into our new tree, rechecking each private copy.
    for key in (SOURCE_ID, KIT_ID):
        dest = work / (key + ".asset")
        BUILDER.atomic_copy(cache[key], dest, specs[key]["sha256"], specs[key]["bytes"])
        cache[key] = dest
    # A self-extracting archive is data. Only the Windows archive reader is invoked.
    listing = work / "kit-list.log"
    STATIC.run_logged([archive, "-tvf", cache[KIT_ID]], listing, environment(work), work)
    for line in listing.read_bytes().splitlines():
        fields = line.split(None, 8)  # The date field uses the local ANSI codepage.
        require(len(fields) == 9 and fields[0][:1] in (b"-", b"d"), "Unsupported archive member.")
        name = BUILDER.safe_path(fields[-1].decode("ascii").replace("\\", "/").rstrip("/").removeprefix("./"))
        require(name.parts[0] == "w64devkit", "Unexpected toolchain root.")
    kit = STATIC.prepare_toolchain(BUILDER, PREVIOUS, cache[KIT_ID], specs[KIT_ID], archive, work)
    STATIC.prepare_zip_tree(BUILDER, PREVIOUS, cache[SOURCE_ID], specs[SOURCE_ID], work / "source", work)
    return kit


def script_hashes():
    paths = [Path(__file__), Path(STATIC.__file__), Path(PREVIOUS.__file__),
             Path(BUILDER.__file__), Path(FS.__file__)]
    return {p.name: BUILDER.digest(p) for p in paths}


def build_candidate(store, lab):
    scripts = script_hashes()
    cached = locked(store, INPUTS)
    BUILDER.check_space(lab.parent, 1_200_000_000)
    lab.mkdir()
    work = lab / "work"
    work.mkdir()
    with PREVIOUS.preparation_locks(lab, work):
        kit = prepare_sources(work, cached)
        source, build = work / "source", work / "build"
        env = environment(work, kit)
        tools = STATIC.tool_versions(BUILDER, kit, env)
        command = configuration(kit, source, build)
        STATIC.run_logged(command, work / "configure.log", env, work)
        audit = audit_configuration(work, kit)
        compile_cmd = [kit / "bin/cmake.exe", "--build", build, "--target", "whisper-cli", "--parallel", "1", "--verbose"]
        STATIC.run_logged(compile_cmd, work / "build.log", env, work)
        require(BUILDER.digest(build / "compile_commands.json") == audit["compile_commands_sha256"] and
                BUILDER.digest(build / "CMakeCache.txt") == audit["cmake_cache_sha256"], "Build settings changed.")
        binary = FS._checked(build / "bin/whisper-cli.exe")
        objdump = kit / "bin/objdump.exe"
        imports = STATIC.audit_imports(binary, objdump, env, work, BUILDER)
        disassembly = work / "disassembly.log"
        STATIC.run_logged([objdump, "-d", "-M", "intel", binary], disassembly, env, work)
        with disassembly.open(encoding="ascii", errors="replace") as stream:
            isa = inspect_isa(stream)
        notices = STATIC.archive_licenses(BUILDER, source, kit, lab, cached, DOCS)
        require(script_hashes() == scripts, "Build scripts changed. Use a stable checkout.")
        BUILDER.atomic_copy(binary, lab / EXE, imports["sha256"], binary.stat().st_size)
        report = {**plan(), "verified": True, "executed": False, "sha256": imports["sha256"],
                  "program_bytes": binary.stat().st_size, "tools": tools, "imports": imports["imports"],
                  "configure": list(map(str, command)), "compile": list(map(str, compile_cmd)),
                  "audit": audit, "instruction_samples": isa, "licenses": notices, "scripts": scripts}
        write_new(lab / "avx2-lab.json", report)
        return {"scope": SCOPE, "program": str(lab / EXE), "sha256": imports["sha256"], "executed": False}


def run_candidate(store, lab, out, pwsh, exe_sha256, wav, threads, repeat):
    require(threads in (1, 2) and 1 <= repeat <= 3, "Use 1 or 2 threads, 1 to 3 sequential trials.")
    pin = FS._hash(exe_sha256)
    candidate = FS._checked(lab / EXE)
    require(BUILDER.verify(candidate, pin), "Candidate does not match the independently retained SHA-256.")
    # The separate pin authenticates the executable. This label only rejects unfinished or mixed builds.
    info = FS._checked(lab / "avx2-lab.json")
    require(info.stat().st_size <= 1024 * 1024, "Unexpected experiment report size.")
    label = json.loads(info.read_bytes())
    require(isinstance(label, dict) and label.get("scope") == SCOPE and label.get("release") is False
            and label.get("verified") is True and label.get("program") == EXE and label.get("sha256") == pin,
            "Missing or mixed experimental build evidence.")
    with wave.open(str(wav), "rb") as audio:
        require((audio.getnchannels(), audio.getframerate(), audio.getsampwidth()) == (1, 16000, 2)
                and audio.getnframes() > 0, "Use a non-empty mono 16 kHz 16-bit PCM WAV.")
        duration = audio.getnframes() / audio.getframerate()
    audio_hash = BUILDER.digest(wav)
    model = locked(store, [MODEL])[MODEL["id"]]
    out.mkdir()
    env = environment(out)
    cpu = check_host(pwsh, env, out)
    # No execution from a reused directory, which might contain side-loaded libraries.
    for src, dest, sha in [(candidate, out / EXE, pin), (model, out / MODEL["target"], MODEL["sha256"]),
                           (wav, out / "input.wav", audio_hash)]:
        BUILDER.atomic_copy(src, dest, sha, src.stat().st_size)
    runs = []
    for index in range(1, repeat + 1):
        stem = f"trial-{index}"
        text = FS._checked(out / (stem + ".txt"), new=True)
        log = FS._checked(out / (stem + ".log"), new=True)
        command = [out / EXE, "--no-gpu", "--language", "zh", "--threads", str(threads),
                   "--model", MODEL["target"], "--file", "input.wav", "--output-txt", "--output-file", stem]
        require(BUILDER.verify(FS._checked(out / EXE), pin), "Staged candidate changed.")
        start = time.perf_counter()
        STATIC.run_logged(command, log, env, out)
        elapsed = time.perf_counter() - start
        details = log.read_text(encoding="utf-8", errors="replace")
        require(all(s in details for s in ("AVX2 = 1", "FMA = 1", "F16C = 1", "BMI2 = 1",
                                           f"n_threads = {threads} /")) and re.search(r"use gpu\s*=\s*0\b", details),
                "CPU settings were not confirmed by the program.")
        require(FS._checked(text).read_text(encoding="utf-8-sig").strip(), "Missing transcription.")
        runs.append({"seconds": elapsed, "file": text.name, "sha256": BUILDER.digest(text),
                     "log_sha256": BUILDER.digest(log), "arguments": command[1:]})
    require(BUILDER.verify(FS._checked(out / MODEL["target"]), MODEL["sha256"], MODEL["bytes"]) and
            BUILDER.verify(FS._checked(out / "input.wav"), audio_hash), "Trial inputs changed.")
    report = {"scope": SCOPE, "release": False, "cpu": cpu, "threads": threads, "audio_seconds": duration,
              "wav_sha256": audio_hash, "model_sha256": MODEL["sha256"], "program_sha256": pin, "runs": runs,
              "median_seconds": statistics.median(r["seconds"] for r in runs),
              "same_output_bytes": len({r["sha256"] for r in runs}) == 1}
    write_new(out / "avx2-trials.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true", help="Print the offline requirements. No I/O on the cache.")
    mode.add_argument("--build", action="store_true", help="Build only in a new lab. Never launches the candidate.")
    mode.add_argument("--run", action="store_true", help="Explicit guarded transcription in a new output directory.")
    parser.add_argument("--asset-store", type=Path, help="Existing, local, read-only pinned cache.")
    parser.add_argument("--lab", type=Path, help="Dedicated lab directory, new for --build.")
    parser.add_argument("--out", type=Path, help="New trial output directory.")
    parser.add_argument("--pwsh", type=Path, help="Absolute path to your trusted x64 PowerShell 7 pwsh.exe.")
    parser.add_argument("--exe-sha256", help="Trusted candidate digest retained independently at build time.")
    parser.add_argument("--wav", type=Path, help="Existing local 16 kHz mono PCM WAV.")
    parser.add_argument("--threads", type=int, choices=(1, 2))
    parser.add_argument("--repeat", type=int, choices=(1, 2, 3))
    args = parser.parse_args(argv)
    run_only = (args.out, args.pwsh, args.exe_sha256, args.wav, args.threads, args.repeat)
    if not args.run and any(value is not None for value in run_only):
        parser.error("Transcription settings require --run.")
    if args.plan:
        return plan()
    if not args.asset_store or not args.lab or (args.run and not all(run_only[:4])):
        parser.error("Use --asset-store and --lab. --run also requires --out --pwsh --exe-sha256 --wav.")
    require(os.name == "nt" and ctypes.sizeof(ctypes.c_void_p) == 8, "Use x64 Windows and x64 Python.")
    store = local(args.asset_store, directory=True)
    lab = fresh_directory(args.lab) if args.build else local(args.lab, directory=True)
    FS._separate(store, lab)
    if args.build:
        require(not any(c in str(lab) for c in "%!&^;"), "Use a build path without shell substitutions.")
        return build_candidate(store, lab)
    out = fresh_directory(args.out)
    wav = local(args.wav)
    FS._separate(store, lab, out, args.pwsh)
    FS._separate(out, wav)
    return run_candidate(store, lab, out, args.pwsh, args.exe_sha256, wav, args.threads or 1, args.repeat or 1)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except (ValueError, OSError, RuntimeError, AttributeError, EOFError, wave.Error, subprocess.SubprocessError) as error:
        print(f"Whisper AVX2 lab stopped: {error}", file=sys.stderr)
        raise SystemExit(1)
