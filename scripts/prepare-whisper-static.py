"""Build the pinned KE Windows x64 CPU whisper-cli with static open-source runtimes."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".ke"
WHISPER_COMMIT = "d1be6fde11ac6e0407606b4e42fe72d34add8037"
W64_COMMIT = "b00934e5a47f4cb9c096d47c9eee488730994c67"
ASSETS = [
    {"id": "whisper-v1.9.5-source", "url": f"https://codeload.github.com/ggml-org/whisper.cpp/zip/{WHISPER_COMMIT}",
     "bytes": 10802365, "sha256": "6be93b881acb415c5a25d0ef85bb6a488099de0296e072e22a66d50f20ec40b9"},
    {"id": "w64devkit-2.11.0-x64", "url": "https://github.com/skeeto/w64devkit/releases/download/v2.11.0/w64devkit-x64-2.11.0.7z.exe",
     "bytes": 68801240, "sha256": "54c2bb9962e8a30c8270e34c5efc3d5fee579f53087fa7d435b95fbba2af7b2b"},
    {"id": "w64devkit-2.11.0-source", "url": "https://github.com/skeeto/w64devkit/releases/download/v2.11.0/source.tar",
     "bytes": 237045760, "sha256": "50ee43ca02b9ca49e0e16da7eaf9701c9a396a019ebb2416a93d16769d53e5ff"},
    {"id": "gcc-16.2-runtime-exception", "url": "https://raw.githubusercontent.com/gcc-mirror/gcc/releases/gcc-16.2.0/COPYING.RUNTIME",
     "bytes": 3324, "sha256": "9d6b43ce4d8de0c878bf16b54d8e7a10d9bd42b75178153e3af6a815bdc90f74"},
    {"id": "gcc-16.2-license", "url": "https://raw.githubusercontent.com/gcc-mirror/gcc/releases/gcc-16.2.0/COPYING3",
     "bytes": 35147, "sha256": "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903"},
    {"id": "ggml-0.26.0-mit", "url": "https://raw.githubusercontent.com/ggml-org/ggml/v0.26.0/LICENSE",
     "bytes": 1078, "sha256": "94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d"},
]
OFF_OPTIONS = [
    "BUILD_SHARED_LIBS", "WHISPER_BUILD_IS_DEV", "WHISPER_BUILD_TESTS", "WHISPER_BUILD_SERVER",
    "WHISPER_USE_SYSTEM_GGML", "WHISPER_USE_SYSTEM_LLAMA", "WHISPER_CURL", "WHISPER_SDL2",
    "WHISPER_COMMON_FFMPEG", "WHISPER_COREML", "WHISPER_OPENVINO", "WHISPER_VITISAI",
    "GGML_BACKEND_DL", "GGML_NATIVE", "GGML_CPU_ALL_VARIANTS", "GGML_OPENMP", "GGML_OPENMP_FETCH",
    "GGML_CUDA", "GGML_VULKAN", "GGML_BLAS", "GGML_RPC", "GGML_SYCL", "GGML_LTO", "GGML_CCACHE",
    "GGML_SSE42", "GGML_AVX", "GGML_AVX_VNNI", "GGML_AVX2", "GGML_BMI2", "GGML_FMA", "GGML_F16C",
    "GGML_AVX512", "GGML_AVX512_VBMI", "GGML_AVX512_VNNI", "GGML_AVX512_BF16",
    "GGML_AMX_TILE", "GGML_AMX_INT8", "GGML_AMX_BF16", "GGML_CPU_HBM", "GGML_CPU_KLEIDIAI",
]
BASELINE_FLAGS = "-march=x86-64 -mtune=generic -mno-avx -mno-avx2 -mno-fma -mno-f16c"
LINK_FLAGS = "-static -static-libgcc -static-libstdc++ -Wl,--no-insert-timestamp"
WINDOWS_DLLS = {"advapi32.dll", "bcrypt.dll", "crypt32.dll", "gdi32.dll", "kernel32.dll", "kernelbase.dll",
                "msvcrt.dll", "ntdll.dll", "ole32.dll", "oleaut32.dll", "rpcrt4.dll", "secur32.dll",
                "shell32.dll", "shlwapi.dll", "user32.dll", "version.dll", "winmm.dll", "ws2_32.dll"}


def load_existing_producer():
    spec = importlib.util.spec_from_file_location("ke_whisper_producer", ROOT / "scripts" / "prepare-whisper.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_logged(command, path, environment, cwd=None):
    options = {"cwd": cwd, "env": environment, "check": True}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    with path.open("wb") as output:
        subprocess.run([str(item) for item in command], stdout=output, stderr=subprocess.STDOUT, **options)


def build_environment(toolchain, staging):
    environment = os.environ.copy()
    for key in ["CC", "CXX", "CFLAGS", "CXXFLAGS", "CPPFLAGS", "LDFLAGS", "CPATH", "LIBRARY_PATH",
                "INCLUDE", "LIB", "PKG_CONFIG_PATH", "CMAKE_GENERATOR", "CMAKE_TOOLCHAIN_FILE", "MAKEFLAGS"]:
        environment.pop(key, None)
    system_root = Path(environment["SYSTEMROOT"])
    environment["PATH"] = os.pathsep.join(str(path) for path in
                                         [toolchain / "bin", system_root / "System32", system_root])
    temporary = staging / "tmp"
    temporary.mkdir(exist_ok=True)
    environment.update({"TMP": str(temporary), "TEMP": str(temporary), "TMPDIR": str(temporary),
                        "SOURCE_DATE_EPOCH": "0", "CMAKE_BUILD_PARALLEL_LEVEL": "1"})
    return environment


def tool_versions(builder, toolchain, environment):
    expected = {"gcc": r"\b16\.2\.0\b", "g++": r"\b16\.2\.0\b", "objdump": r"\b2\.47\b",
                "cmake": r"^cmake version 4\.4\.4$", "ninja": r"^1\.13\.2$"}
    tools = {}
    for name, pattern in expected.items():
        program = toolchain / "bin" / (name + ".exe")
        result = subprocess.run([str(program), "--version"], env=environment, check=True, capture_output=True,
                                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        version = result.stdout.decode("utf-8", errors="strict")
        if not version.splitlines() or not re.search(pattern, version.splitlines()[0]):
            raise ValueError(f"The pinned tool version did not match: {name}: {version!r}")
        tools[name] = {"version_output": version, "sha256": builder.digest(program),
                       "distribution": "w64devkit-2.11.0-x64"}
    return tools


def audit_compile_commands(path, builder):
    entries = json.loads(path.read_text(encoding="utf-8"))
    baseline_machine_flags = {"-march=x86-64", "-mtune=generic", "-m64", "-msse2", "-mmmx", "-mthreads",
                              "-mms-bitfields", "-mstackrealign", "-maccumulate-outgoing-args", "-mconsole",
                              "-mfpmath=sse", "-mfpmath=387"}
    for entry in entries:
        tokens = entry.get("arguments") or shlex.split(entry["command"], posix=False)
        flags = [token.strip('"') for token in tokens]
        for flag in flags:
            lowered = flag.lower()
            if lowered.startswith(("@", "-fplugin", "-specs=")):
                raise ValueError(f"Unexpanded compiler configuration in {entry['file']}: {flag}")
            if lowered.startswith("-m") and lowered not in baseline_machine_flags and not lowered.startswith("-mno-"):
                raise ValueError(f"Non-baseline machine flag in {entry['file']}: {flag}")
            if lowered.startswith("/arch:") and lowered != "/arch:sse2":
                raise ValueError(f"Non-baseline ISA flag in {entry['file']}: {flag}")
        architectures = [flag.partition("=")[2] for flag in flags if flag.startswith("-march=")]
        if architectures != ["x86-64"]:
            raise ValueError(f"Unexpected architecture selection in {entry['file']}: {architectures}")
    return {"entries": len(entries), "sha256": builder.digest(path), "baseline": "x86-64",
            "forbidden_positive_isa_flags": [], "source_date_epoch": "0"}


def audit_imports(executable, objdump, environment, staging, builder):
    result = subprocess.run([str(objdump), "-p", str(executable)], env=environment, check=True,
                            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    text = result.stdout.decode("utf-8", errors="replace")
    (staging / "objdump-imports.txt").write_text(text, encoding="utf-8")
    imports = sorted(set(re.findall(r"DLL Name:\s*(\S+)", text)), key=str.casefold)
    if "pei-x86-64" not in text:
        raise ValueError("The built CLI is not an x64 PE image.")
    if not imports or "kernel32.dll" not in {name.casefold() for name in imports}:
        raise ValueError("The PE import audit did not find the expected Windows loader dependency.")
    unexpected = [name for name in imports if name.casefold() not in WINDOWS_DLLS
                  and not name.casefold().startswith(("api-ms-win-", "ext-ms-"))]
    if unexpected:
        raise ValueError(f"The CLI still requires non-system DLLs: {unexpected}")
    return {"imports": imports, "windows_system_dlls_only": True, "sha256": builder.digest(executable)}


def archive_licenses(builder, source, toolchain, destination, cached, model_documents):
    inputs = [(source / "LICENSE", "WHISPER-MIT.txt"),
              (cached["ggml-0.26.0-mit"], "GGML-MIT.txt"),
              (cached["gcc-16.2-license"], "COPYING.GCC.txt"),
              (cached["gcc-16.2-runtime-exception"], "COPYING.RUNTIME"),
              (toolchain / "COPYING.MinGW-w64-runtime.txt", "COPYING.MinGW-w64-runtime.txt")]
    inputs.extend((cached[document["id"]], document["name"]) for document in model_documents)
    # Preserve the full upstream notices embedded in the audio helper headers.
    for relative in ["examples/dr_wav.h", "examples/miniaudio.h", "examples/stb_vorbis.c"]:
        path = source / relative
        if path.is_file():
            inputs.append((path, "third-party/" + path.name))
    output_dir = destination / "licenses"
    records = []
    for path, name in inputs:
        if not path.is_file():
            raise ValueError(f"Required upstream license is missing: {path}")
        sha256 = builder.digest(path)
        output = output_dir / name
        builder.atomic_copy(path, output, sha256, path.stat().st_size)
        records.append({"path": "licenses/" + name, "bytes": path.stat().st_size, "sha256": sha256})
    gcc_text = (output_dir / "COPYING.RUNTIME").read_text(encoding="utf-8")
    if "GCC RUNTIME LIBRARY EXCEPTION" not in gcc_text or "Version 3.1" not in gcc_text:
        raise ValueError("The toolchain did not carry GCC Runtime Exception 3.1.")
    return records


def reusable_tree(builder, target, receipt, archive_sha256):
    if receipt.is_file():
        record = json.loads(receipt.read_text(encoding="utf-8"))
        if record["archive_sha256"] != archive_sha256:
            raise ValueError(f"The extraction receipt names a different archive: {receipt}")
        expected = {item["path"] for item in record["files"]}
        actual = {path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file()}
        if expected != actual:
            raise ValueError(f"The extracted file set changed: {target}. Select a fresh staging directory.")
        for item in record["files"]:
            output = builder.output_path(target, item["path"])
            if not builder.verify(output, item["sha256"], item["bytes"]):
                raise ValueError(f"The extracted file changed: {output}")
        return True
    return False


def publish_tree(builder, previous, candidate, target, receipt, archive_sha256, staging):
    files = [{"path": path.relative_to(candidate).as_posix(), "bytes": path.stat().st_size,
              "sha256": builder.digest(path)} for path in sorted(candidate.rglob("*")) if path.is_file()]
    expected = {item["path"] for item in files}
    existing = {path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file()}
    if existing - expected:
        raise ValueError(f"The unrecorded extraction contains extra files: {target}")
    for item in files:
        output = builder.output_path(target, item["path"])
        builder.existing_matches(output, item["sha256"], item["bytes"])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.resolve().relative_to(staging.resolve())
    candidate.resolve().relative_to(staging.resolve())
    if not target.exists():
        candidate.replace(target)
    else:
        for item in files:
            builder.atomic_copy(candidate / item["path"], target / item["path"], item["sha256"], item["bytes"])
    previous.write_json(receipt, {"archive_sha256": archive_sha256, "files": files})


def prepare_zip_tree(builder, previous, archive, asset, target, staging):
    receipt = staging / (asset["id"] + "-receipt.json")
    if reusable_tree(builder, target, receipt, asset["sha256"]):
        return
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        for entry in entries:
            builder.safe_path(entry.filename.rstrip("/"))
            if stat.S_ISLNK(entry.external_attr >> 16):
                raise ValueError(f"The producer ZIP contains a symbolic link: {asset['id']}")
        files = [builder.safe_path(entry.filename) for entry in entries if not entry.is_dir()]
        if not files:
            raise ValueError(f"The producer ZIP is empty: {asset['id']}")
        names = [path.as_posix().casefold() for path in files]
        if len(names) != len(set(names)):
            raise ValueError(f"The producer ZIP has duplicate paths: {asset['id']}")
        builder.check_space(staging, sum(entry.file_size for entry in entries))
        with tempfile.TemporaryDirectory(dir=staging, prefix=asset["id"] + "-") as temporary:
            temporary = Path(temporary).resolve()
            temporary.relative_to(staging.resolve())
            payload = temporary / "payload"
            payload.mkdir()
            source.extractall(payload)
            roots = {path.parts[0] for path in files}
            candidate = payload / next(iter(roots)) if len(roots) == 1 and all(len(path.parts) > 1 for path in files) else payload
            publish_tree(builder, previous, candidate, target, receipt, asset["sha256"], staging)


def prepare_toolchain(builder, previous, archive, archive_asset, archive_tool, staging):
    target = staging / "toolchain" / "w64devkit"
    receipt = staging / "toolchain-receipt.json"
    if reusable_tree(builder, target, receipt, archive_asset["sha256"]):
        return target
    listing = staging / "toolchain-contents.txt"
    run_logged([archive_tool, "-tf", archive], listing, os.environ.copy())
    names = {line.replace("\\", "/").rstrip("/").removeprefix("./")
             for line in listing.read_text(encoding="utf-8", errors="strict").splitlines()}
    if not {"w64devkit/bin/cmake.exe", "w64devkit/bin/ninja.exe"}.issubset(names):
        raise ValueError("The pinned toolchain archive did not contain its declared CMake and Ninja.")
    with tempfile.TemporaryDirectory(dir=staging, prefix="toolchain-extract-") as temporary:
        temporary = Path(temporary).resolve()
        temporary.relative_to(staging.resolve())
        run_logged([archive_tool, "-xf", archive], staging / "toolchain-extract.log", os.environ.copy(), temporary)
        candidate = temporary / "w64devkit"
        required = ["bin/gcc.exe", "bin/g++.exe", "bin/objdump.exe", "bin/cmake.exe", "bin/ninja.exe",
                    "share/cmake-4.4/Modules/CMake.cmake", "COPYING.MinGW-w64-runtime.txt", "VERSION.txt"]
        if not all((candidate / relative).is_file() for relative in required):
            raise ValueError("The pinned toolchain did not extract to the expected complete layout.")
        for name in ["libgcc.a", "libstdc++.a", "libwinpthread.a"]:
            if not any(candidate.rglob(name)):
                raise ValueError(f"The pinned static runtime is missing: {name}")
        publish_tree(builder, previous, candidate, target, receipt, archive_asset["sha256"], staging)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=WORK / "assets-derived/whisper-static")
    parser.add_argument("--asset-store", type=Path, default=WORK / "assets")
    parser.add_argument("--staging", type=Path, default=WORK / "staging/whisper-static")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    paths = [args.destination, args.asset_store, args.staging]
    if any(not path.is_absolute() or path == Path(path.anchor) or path.resolve() != path for path in paths):
        parser.error("Use dedicated absolute directories.")
    destination, asset_store, staging = [path.resolve() for path in paths]
    if any(path.is_relative_to(other) or other.is_relative_to(path)
           for index, path in enumerate([destination, asset_store, staging])
           for other in [destination, asset_store, staging][index + 1:]):
        parser.error("Destination, asset store and staging must be separate.")
    previous = load_existing_producer()
    model_documents = [{"id": "whisper-model-" + name, "name": name, "url": url, "bytes": size, "sha256": sha256}
                       for name, url, size, sha256 in previous.DOCUMENTS if name != "WHISPER-CPP-LICENSE.txt"]
    inputs = ASSETS + model_documents
    print(json.dumps({"destination": str(destination), "staging": str(staging), "assets": inputs,
                      "model": previous.MODEL,
                      "maximum_download_bytes": sum(asset["bytes"] for asset in inputs) + previous.MODEL["bytes"],
                      "cmake_off_options": OFF_OPTIONS, "c_cxx_flags": BASELINE_FLAGS,
                      "link_flags": LINK_FLAGS, "parallel_jobs": 1,
                      "build_tools": {"distribution": "w64devkit-2.11.0-x64", "cmake": "4.4.4", "ninja": "1.13.2"},
                      "standalone_build_tool_packages": []}, ensure_ascii=False, indent=2), flush=True)
    if args.plan:
        return
    if os.name != "nt":
        parser.error("This producer builds with the pinned native Windows x64 toolchain.")
    builder = previous.builder_module()
    producer_digest = builder.digest(Path(__file__))
    helper_digest = builder.digest(ROOT / "scripts/prepare-whisper.py")
    for path in [destination, asset_store, staging]:
        builder.check_space(path, 0)
        path.mkdir(parents=True, exist_ok=True)
    curl = shutil.which("curl.exe")
    if not curl:
        raise RuntimeError("The producer needs curl.exe.")
    archive_tool = Path(os.environ["SYSTEMROOT"]) / "System32" / "tar.exe"
    if not archive_tool.is_file():
        raise RuntimeError("The producer needs the Windows system bsdtar archive reader.")
    with previous.preparation_locks(destination, staging):
        run_logged([archive_tool, "--version"], staging / "archive-reader-version.txt", os.environ.copy())
        archive_reader = {"path": str(archive_tool), "sha256": builder.digest(archive_tool),
                          "version_output": (staging / "archive-reader-version.txt").read_text(encoding="utf-8")}
        cached = {}
        source_records = []
        for asset in inputs:
            output = builder.cached_asset(asset, asset_store, staging, curl)
            cached[asset["id"]] = output
            source_records.append({**asset, "cache_path": str(output)})
        asset = next(item for item in ASSETS if item["id"] == "w64devkit-2.11.0-x64")
        print("Inspecting and extracting the pinned w64devkit with bundled CMake and Ninja", flush=True)
        toolchain = prepare_toolchain(builder, previous, cached[asset["id"]], asset, archive_tool, staging)
        environment = build_environment(toolchain, staging)
        tools = tool_versions(builder, toolchain, environment)
        previous.write_json(staging / "tool-versions.json", tools)
        cmake = toolchain / "bin" / "cmake.exe"
        ninja = toolchain / "bin" / "ninja.exe"
        source = staging / "source"
        asset = next(item for item in ASSETS if item["id"] == "whisper-v1.9.5-source")
        print(f"Extracting verified ZIP {asset['id']}", flush=True)
        prepare_zip_tree(builder, previous, cached[asset["id"]], asset, source, staging)
        build = staging / "build"
        command = [cmake, "-S", source, "-B", build, "-G", "Ninja",
                   f"-DCMAKE_MAKE_PROGRAM={ninja}",
                   f"-DCMAKE_C_COMPILER={toolchain / 'bin' / 'gcc.exe'}",
                   f"-DCMAKE_CXX_COMPILER={toolchain / 'bin' / 'g++.exe'}",
                   "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
                   f"-DCMAKE_C_FLAGS={BASELINE_FLAGS}", f"-DCMAKE_CXX_FLAGS={BASELINE_FLAGS}",
                   "-DCMAKE_C_FLAGS_RELEASE=-O2 -DNDEBUG", "-DCMAKE_CXX_FLAGS_RELEASE=-O2 -DNDEBUG",
                   f"-DCMAKE_EXE_LINKER_FLAGS={LINK_FLAGS}", "-DGGML_STATIC=ON", "-DGGML_CPU=ON",
                   "-DWHISPER_BUILD_EXAMPLES=ON"]
        command.extend(f"-D{name}=OFF" for name in OFF_OPTIONS)
        run_logged(command, staging / "configure.log", environment)
        isa = audit_compile_commands(build / "compile_commands.json", builder)
        run_logged([cmake, "--build", build, "--target", "whisper-cli", "--parallel", "1", "--verbose"],
                   staging / "build.log", environment)
        executable = build / "bin" / "whisper-cli.exe"
        imports = audit_imports(executable, toolchain / "bin" / "objdump.exe", environment, staging, builder)
        runtime_dir = destination / "runtimes" / "windows-x64-whisper"
        runtime_dir.mkdir(parents=True, exist_ok=True)
        installed = runtime_dir / "whisper-cli.exe"
        builder.atomic_copy(executable, installed, imports["sha256"], executable.stat().st_size)
        licenses = archive_licenses(builder, source, toolchain, destination, cached, model_documents)
        smoke_environment = os.environ.copy()
        smoke_environment["PATH"] = str(Path(smoke_environment["SYSTEMROOT"]) / "System32")
        run_logged([installed, "--help"], destination / "whisper-cli-help.txt", smoke_environment, runtime_dir)
        helper_text = (destination / "whisper-cli-help.txt").read_text(encoding="utf-8", errors="replace")
        if "--no-gpu" not in helper_text or "--output-txt" not in helper_text:
            raise ValueError("The built CLI did not expose the expected transcription interface.")
        model_cache = builder.cached_asset(previous.MODEL, asset_store, staging, curl)
        if (builder.digest(Path(__file__)) != producer_digest
                or builder.digest(ROOT / "scripts/prepare-whisper.py") != helper_digest):
            raise ValueError("Whisper producer changed during the build. Rebuild from a stable checkout.")
        manifest = {
            "schema": 1, "module": "whisper-windows-x64-static", "version": "1.9.5",
            "producer_script_sha256": producer_digest, "prerequisite_script_sha256": helper_digest,
            "source_commit": WHISPER_COMMIT, "toolchain_commit": W64_COMMIT, "inputs": source_records,
            "tools": tools, "standalone_build_tool_packages": [],
            "archive_reader": archive_reader,
            "configure_command": [str(item) for item in command], "parallel_jobs": 1,
            "isa_audit": isa, "pe_audit": imports, "licenses": licenses,
            "deployment_files": [{"path": "runtimes/windows-x64-whisper/whisper-cli.exe",
                                  "bytes": installed.stat().st_size, "sha256": imports["sha256"]}],
            "model": {**previous.MODEL, "cache_path": str(model_cache)},
            "validation": {"producer_help": "passed", "ASR": "awaiting_main_execution_schedule", "clean_windows_offline": "pending"},
        }
        previous.write_json(destination / "manifest.json", manifest)
        print(f"Prepared static Whisper module {destination / 'manifest.json'}", flush=True)


if __name__ == "__main__":
    main()
