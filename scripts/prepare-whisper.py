"""Prepare the pinned Windows CPU transcription module on the KE mother drive."""

import argparse
import base64
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import wave


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".ke"
MODEL_COMMIT = "90a64d80ea254cf67575b41a5971f972c79f7b45"
RUNTIME_VERSION = "v1.9.2"
MODEL = {
    "id": "whisper-small-multilingual", "kind": "file",
    "url": f"https://huggingface.co/ggerganov/whisper.cpp/resolve/{MODEL_COMMIT}/ggml-small.bin",
    "target": "models/ggml-small.bin", "bytes": 487601967,
    "sha256": "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b",
    "commit": MODEL_COMMIT, "license": "MIT", "platforms": ["windows-x64"],
}
RUNTIME = {
    "id": "whisper-windows-x64-cpu", "kind": "archive",
    "url": "https://github.com/ggml-org/whisper.cpp/releases/download/v1.9.2/whisper-bin-x64.zip",
    "target": "runtimes/windows-x64-whisper", "bytes": 8194445,
    "sha256": "49dcc16de826f20bd53d44f947a1ae49dfa81f86cad67a64d80820cb192d674a",
    "version": RUNTIME_VERSION, "license": "MIT", "platforms": ["windows-x64"],
}
DOCUMENTS = [
    ("MODEL-CARD.md", f"https://huggingface.co/ggerganov/whisper.cpp/raw/{MODEL_COMMIT}/README.md",
     1177, "dfe40b857cc716bf9a7a834ec1a5c230c2dfa0e2074aa196767e7ef5e895047d"),
    ("MODEL-LFS.txt", f"https://huggingface.co/ggerganov/whisper.cpp/raw/{MODEL_COMMIT}/ggml-small.bin",
     134, "011b03c941e2cc461d8abb811244ad4d912c47cf6f4aac11f0b1a2814a613731"),
    ("WHISPER-CPP-LICENSE.txt", "https://raw.githubusercontent.com/ggml-org/whisper.cpp/v1.9.2/LICENSE",
     1078, "94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d"),
    ("OPENAI-WHISPER-LICENSE.txt", "https://raw.githubusercontent.com/openai/whisper/v20231117/LICENSE",
     1063, "b5d65a59060e68c4ff940e1eddfa6f94b2d68fdf58ed7f4dd57721c997e35e9d"),
]
EXTERNAL_DLLS = ["MSVCP140.dll", "VCRUNTIME140.dll", "VCRUNTIME140_1.dll", "VCOMP140.DLL"]
FIXTURE_TEXT = "这是智识火种的离线录音转写测试。明天上午九点，我们在东门广场集合。请把结果保存到移动硬盘。"


def builder_module():
    spec = importlib.util.spec_from_file_location("ke_builder", ROOT / "prepare-ke.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    return builder


def write_json(path, value):
    pending = path.with_suffix(path.suffix + ".pending")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


@contextmanager
def preparation_locks(destination, staging):
    acquired = []
    try:
        paths = [destination / ".prepare-whisper.lock", staging / "prepare-whisper.lock"]
        for path in sorted(paths, key=lambda item: str(item).casefold()):
            try:
                handle = path.open("x", encoding="ascii")
            except FileExistsError as error:
                raise RuntimeError(f"Another Whisper preparation or interrupted run owns {path}") from error
            acquired.append(path)
            with handle:
                handle.write(str(os.getpid()))
        yield
    finally:
        for path in reversed(acquired):
            path.unlink(missing_ok=True)


def prepare_documents(builder, staging, destination, curl):
    license_dir = destination / "licenses"
    license_dir.mkdir(parents=True, exist_ok=True)
    records = []
    for name, url, size, sha256 in DOCUMENTS:
        output = license_dir / name
        if not builder.existing_matches(output, sha256, size):
            # Metadata URLs are fixed and independently pinned above.
            asset = {"id": name, "url": url, "bytes": size, "sha256": sha256}
            partial = builder.download(asset, staging, curl)
            builder.atomic_copy(partial, output, sha256, size)
            partial.unlink()
        records.append({"path": "licenses/" + name, "url": url, "bytes": size, "sha256": sha256})
    return records


def runtime_smoke(runtime_dir, destination):
    if os.name != "nt":
        return {"status": "requires_windows_x64", "arguments": ["--help"]}
    result = subprocess.run([str(runtime_dir / "whisper-cli.exe"), "--help"],
                            cwd=runtime_dir, capture_output=True, timeout=30)
    output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
    (destination / "whisper-cli-help.txt").write_text(output, encoding="utf-8")
    if result.returncode != 0 or "--language" not in output or "--output-txt" not in output:
        raise RuntimeError(f"Whisper help smoke failed, exit {result.returncode}. See {destination / 'whisper-cli-help.txt'}")
    system_dir = Path(os.environ["SystemRoot"]) / "System32"
    return {
        "status": "help_passed_on_producer", "exit_code": result.returncode,
        "arguments": ["--help"],
        "producer_system_dlls_present": {name: (system_dir / name).is_file() for name in EXTERNAL_DLLS},
    }


def make_synthetic_fixture(builder, staging):
    fixture_dir = staging / "fixtures"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    output = fixture_dir / "mandarin-synthetic-huihui.wav"
    expected = fixture_dir / "mandarin-synthetic-huihui.expected.json"
    if expected.is_file():
        record = json.loads(expected.read_text(encoding="utf-8"))
        if builder.verify(output, record["sha256"], record["bytes"]):
            return record
        raise ValueError(f"Existing synthetic fixture changed, preserving {output}")
    if output.exists():
        raise ValueError(f"Existing unrecorded fixture is preserved {output}")
    pending = fixture_dir / "mandarin-synthetic-huihui.pending.wav"
    if pending.exists():
        raise ValueError(f"Previous fixture attempt is preserved {pending}")
    env = os.environ.copy()
    env["KE_WHISPER_WAV"] = str(pending)
    env["KE_WHISPER_TEXT_B64"] = base64.b64encode(FIXTURE_TEXT.encode("utf-8")).decode("ascii")
    command = r"""
$ErrorActionPreference = 'Stop'
$keSpeech = New-Object -ComObject SAPI.SpVoice
$keTokens = @($keSpeech.GetVoices())
$keToken = $keTokens | Where-Object { $_.GetDescription() -eq 'Microsoft Huihui Desktop - Chinese (Simplified)' }
if (@($keToken).Count -ne 1) { throw 'The pinned Huihui Desktop voice is unavailable.' }
$keSpeech.Voice = $keToken
$keSpeech.Rate = 0
$keSpeech.Volume = 100
$keStream = New-Object -ComObject SAPI.SpFileStream
$keStream.Format.Type = 18
try {
    $keStream.Open($env:KE_WHISPER_WAV, 3, $false)
    $keSpeech.AudioOutputStream = $keStream
    $keText = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:KE_WHISPER_TEXT_B64))
    [void]$keSpeech.Speak($keText)
} finally {
    $keStream.Close()
}
"""
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                   env=env, check=True, timeout=60)
    with wave.open(str(pending), "rb") as wav:
        parameters = {"channels": wav.getnchannels(), "sample_width_bytes": wav.getsampwidth(),
                      "sample_rate": wav.getframerate(), "frames": wav.getnframes()}
    if (parameters["channels"], parameters["sample_width_bytes"], parameters["sample_rate"]) != (1, 2, 16000):
        raise ValueError("Synthetic fixture does not have the required PCM WAV format.")
    pending.replace(output)
    record = {
        "path": str(output), "kind": "synthetic", "text": FIXTURE_TEXT,
        "creator": "KE test fixture", "voice": "Microsoft Huihui Desktop - Chinese (Simplified)",
        "engine": "Windows SAPI.SpVoice", "rate": 0, "volume": 100,
        "audio": parameters, "duration_seconds": parameters["frames"] / 16000,
        "bytes": output.stat().st_size, "sha256": builder.digest(output),
        "evaluation_phrases": ["明天上午九点", "东门广场", "移动硬盘"],
    }
    write_json(expected, record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=WORK / "assets-derived/whisper")
    parser.add_argument("--asset-store", type=Path, default=WORK / "assets")
    parser.add_argument("--staging", type=Path, default=WORK / "staging/whisper")
    parser.add_argument("--make-synthetic-fixture", action="store_true")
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
    print(json.dumps({"destination": str(destination), "asset_store": str(asset_store),
                      "staging": str(staging), "assets": [MODEL, RUNTIME]}, ensure_ascii=False, indent=2))
    if args.plan:
        return
    builder = builder_module()
    for asset in [MODEL, RUNTIME]:
        builder.validate_asset(asset)
    for path in [destination, asset_store, staging]:
        builder.check_space(path, 0)
        path.mkdir(parents=True, exist_ok=True)
    curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
    if not curl:
        raise RuntimeError("The producer needs curl.")
    with preparation_locks(destination, staging):
        runtime_archive = builder.cached_asset(RUNTIME, asset_store, staging, curl)
        runtime_dir = destination / RUNTIME["target"]
        builder.extract_windows(runtime_archive, runtime_dir, staging, RUNTIME)
        model_cache = builder.cached_asset(MODEL, asset_store, staging, curl)
        documents = prepare_documents(builder, staging, destination, curl)
        smoke = runtime_smoke(runtime_dir, destination)
        files = [{"path": path.relative_to(destination).as_posix(), "bytes": path.stat().st_size,
                  "sha256": builder.digest(path)} for path in sorted(runtime_dir.rglob("*")) if path.is_file()]
        deployment_names = {"whisper-cli.exe", "whisper.dll", "ggml.dll", "ggml-base.dll"}
        deployment_files = [record for record in files
                            if Path(record["path"]).name in deployment_names
                            or Path(record["path"]).name.startswith("ggml-cpu-")]
        manifest = {
            "schema": 1, "module": "whisper-windows-x64-cpu", "runtime": RUNTIME,
            "model": {**MODEL, "cache_path": str(model_cache)}, "files": files,
            "deployment_files": deployment_files, "documents": documents,
            "required_external_dlls": EXTERNAL_DLLS,
            "app_local_dependency_status": "pending_consultation", "runtime_smoke": smoke,
            "input_format": {"container": "WAV", "encoding": "PCM signed 16-bit", "sample_rate": 16000, "channels": 1},
            "command": ["whisper-cli.exe", "--no-gpu", "--threads", "2", "--language", "zh",
                        "--model", "<bundle>/models/ggml-small.bin", "--file", "<input.wav>",
                        "--output-txt", "--output-file", "<output-prefix>"],
            "windows_path_status": "cross_locale_argv_test_pending",
        }
        if args.make_synthetic_fixture:
            manifest["synthetic_fixture"] = make_synthetic_fixture(builder, staging)
        write_json(destination / "manifest.json", manifest)
        print(f"Prepared Whisper resources. Manifest {destination / 'manifest.json'}")


if __name__ == "__main__":
    main()
