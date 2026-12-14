"""Prepare bundled OpenAI Codex CLI (Windows x64, Apache-2.0) and its upstream source/license records."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".ke"
SPEC = importlib.util.spec_from_file_location("ke_prepare_codex", ROOT / "prepare-ke.py")
PREPARE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PREPARE)

CODEX_TAG = "rust-v0.169.0"
CODEX_PKG_ASSET = {
    "id": "codex-windows-x64-package",
    "target": "runtimes/windows-x64-codex",
    "kind": "file",
    "url": f"https://github.com/openai/codex/releases/download/{CODEX_TAG}/codex-package-x86_64-pc-windows-msvc.tar.gz",
    "bytes": 208476260,
    "sha256": "456db280d16f4393cd99a398f11b4a14a3ede68b6bd31610ce41fb10d6b65737",
}
CODEX_SRC_URL = f"https://github.com/openai/codex/archive/refs/tags/{CODEX_TAG}.tar.gz"
CODEX_SRC_ASSET = {
    "id": "codex-source",
    "url": CODEX_SRC_URL,
    "bytes": 20_106_159,
    "sha256": "d9b6335151f66d1d4ae9123f55553164ff339f30b14f64a358ea78139c4c093e",
}


def check_pe_x64(path: Path) -> None:
    with path.open("rb") as f:
        if f.read(2) != b"MZ":
            raise ValueError(f"Not a valid PE binary: {path}")
        f.seek(0x3C)
        pe_off = struct.unpack("<I", f.read(4))[0]
        f.seek(pe_off)
        if f.read(4) != b"PE\x00\x00":
            raise ValueError(f"Missing PE signature: {path}")
        machine = struct.unpack("<H", f.read(2))[0]
        if machine != 0x8664:
            raise ValueError(f"Expected x64 PE machine 0x8664, found 0x{machine:04x}: {path}")


def extract_tar_safe(archive: Path, dest: Path) -> list[Path]:
    extracted = []
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tf:
        members = tf.getmembers()
        for member in members:
            if member.issym() or member.islnk():
                raise ValueError(f"Symlink/hardlink prohibited in archive: {member.name}")
            if not member.isfile():
                continue
            rel_raw = member.name.replace("\\", "/")
            while rel_raw.startswith("./"):
                rel_raw = rel_raw[2:]
            if rel_raw.startswith("/") or ".." in rel_raw.split("/"):
                raise ValueError(f"Unsafe Codex archive entry: {member.name}")
            parts = [p for p in rel_raw.split("/") if p]
            if not parts:
                continue
            rel = PREPARE.safe_path("/".join(parts))
            out = PREPARE.output_path(dest, rel.as_posix())
            out.parent.mkdir(parents=True, exist_ok=True)
            with tf.extractfile(member) as src, out.open("wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            extracted.append(out)
    return extracted


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-store", type=Path, default=WORK / "assets")
    parser.add_argument("--derived", type=Path, default=WORK / "assets-derived/codex")
    parser.add_argument("--staging", type=Path, default=WORK / "staging/codex")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify", action="store_true")
    modes.add_argument("--plan", action="store_true")
    args = parser.parse_args()

    paths = [args.asset_store, args.derived, args.staging]
    if any(not path.is_absolute() or path == Path(path.anchor) or path.resolve() != path for path in paths):
        parser.error("Use dedicated absolute directories without links.")
    if any(path.is_relative_to(other) or other.is_relative_to(path)
           for index, path in enumerate(paths) for other in paths[index + 1:]):
        parser.error("Cache, output and staging directories must be independent.")
    asset_store = args.asset_store.resolve()
    derived = args.derived.resolve()
    staging = args.staging.resolve()
    if args.plan:
        print(json.dumps({"asset_store": str(asset_store), "staging": str(staging),
                          "derived": str(derived), "assets": [CODEX_PKG_ASSET, CODEX_SRC_ASSET]},
                         ensure_ascii=False, indent=2))
        return 0
    runtime_dir = derived / "runtimes" / "windows-x64-codex"
    licenses_dir = derived / "licenses"
    sources_dir = derived / "sources"
    manifest_path = derived / "manifest.json"

    for path in (runtime_dir, licenses_dir, sources_dir, manifest_path):
        if path.resolve() != path or path.is_symlink():
            raise ValueError(f"Derived output must use direct paths: {path}")
    if args.verify:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (manifest.get("package_sha256") != CODEX_PKG_ASSET["sha256"]
                or manifest.get("source_archive_sha256") != CODEX_SRC_ASSET["sha256"]
                or not PREPARE.verify(sources_dir / f"codex-{CODEX_TAG}.tar.gz",
                                      CODEX_SRC_ASSET["sha256"], CODEX_SRC_ASSET["bytes"])):
            raise ValueError("The Codex package or source archive differs from its pinned version.")
        if not any(item["path"] == "runtimes/windows-x64-codex/codex.exe" for item in manifest["files"]):
            raise ValueError("Codex runtime is absent from the manifest.")
        for rec in manifest["files"]:
            if not PREPARE.verify(PREPARE.output_path(derived, rec["path"]), rec["sha256"], rec["bytes"]):
                raise ValueError(f"Codex derived artifact failed verification: {rec['path']}")
        print(f"Codex offline verification passed: {len(manifest['files'])} files.")
        return 0

    curl = shutil.which("curl.exe") or shutil.which("curl")
    if not curl:
        raise OSError("curl.exe is required.")

    with PREPARE.prepare_locks(derived, asset_store, staging):
        cached_pkg = PREPARE.cached_asset(CODEX_PKG_ASSET, asset_store, staging, curl)
        src_archive = PREPARE.output_path(sources_dir, f"codex-{CODEX_TAG}.tar.gz")
        source = PREPARE.cached_asset(CODEX_SRC_ASSET, asset_store, staging, curl, src_archive)
        PREPARE.atomic_copy(source, src_archive, CODEX_SRC_ASSET["sha256"], CODEX_SRC_ASSET["bytes"])

        with tempfile.TemporaryDirectory(dir=staging, prefix="codex-extract-") as tmp_str:
            tmp = Path(tmp_str)
            extract_tar_safe(cached_pkg, tmp / "pkg")
            runtime_dir.mkdir(parents=True, exist_ok=True)
            copied_bins = []
            for file in sorted((tmp / "pkg").rglob("*")):
                if not file.is_file():
                    continue
                name = file.name
                # Normalize architecture-suffixed names to expected launcher names while preserving all helpers
                out_name = "codex.exe" if name == "codex-x86_64-pc-windows-msvc.exe" else name
                target_file = PREPARE.output_path(runtime_dir, out_name)
                if out_name.lower().endswith(".exe"):
                    check_pe_x64(file)
                PREPARE.atomic_copy(file, target_file, PREPARE.digest(file), file.stat().st_size)
                copied_bins.append(out_name)

            if "codex.exe" not in copied_bins or not (runtime_dir / "codex.exe").is_file():
                raise ValueError(f"codex.exe was not produced from package archive. Found: {copied_bins}")

            expected = {runtime_dir / name for name in copied_bins} | {src_archive}
            # Extract LICENSE / NOTICE from upstream source tarball
            licenses_dir.mkdir(parents=True, exist_ok=True)
            with tarfile.open(src_archive, "r:gz") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    norm = member.name.replace("\\", "/")
                    parts = norm.split("/")
                    # Root dir is codex-rust-v0.169.0/
                    if len(parts) == 2 and parts[1].upper() in ("LICENSE", "NOTICE"):
                        out_lic = PREPARE.output_path(licenses_dir, parts[1])
                        with tf.extractfile(member) as src:
                            data = src.read()
                        expected.add(out_lic)
                        if out_lic.is_symlink() or (out_lic.exists() and out_lic.read_bytes() != data):
                            raise ValueError(f"Preserving a changed license output: {out_lic}")
                        if not out_lic.exists():
                            with out_lic.open("xb") as stream:
                                stream.write(data)
        # Never fold unrelated personal files from a reused directory into a new receipt.
        if not any(path.name.upper() == "LICENSE" for path in expected):
            raise ValueError("Codex source archive did not contain its LICENSE.")
        for path in derived.rglob("*"):
            if path.resolve() != path or path.is_symlink() or (
                    path.is_file() and path != manifest_path and path not in expected):
                raise ValueError(f"Unexpected Codex output, preserved for review: {path}")

        # Keep generated CLI configuration and temporary files in the chosen staging area.
        codex_home = staging / "smoke-codex-home"
        codex_home.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["CODEX_HOME"] = str(codex_home)
        env["TEMP"] = str(staging)
        env["TMP"] = str(staging)
        ver = subprocess.run([str(runtime_dir / "codex.exe"), "--version"], capture_output=True, text=True, env=env, timeout=30)
        if ver.returncode != 0:
            raise OSError(f"codex.exe --version failed ({ver.returncode}): {ver.stderr}")

        records = []
        for path in sorted(expected):
            rel = path.relative_to(derived).as_posix()
            records.append({
                "path": rel,
                "bytes": path.stat().st_size,
                "sha256": PREPARE.digest(path)
            })
        manifest = {
            "schema": 1,
            "component": "openai-codex-cli",
            "version": CODEX_TAG,
            "license": "Apache-2.0",
            "package_source_url": CODEX_PKG_ASSET["url"],
            "package_sha256": CODEX_PKG_ASSET["sha256"],
            "source_archive_url": CODEX_SRC_URL,
            "source_archive_sha256": PREPARE.digest(src_archive),
            "version_output": ver.stdout.strip(),
            "files": records
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Prepared Codex CLI {CODEX_TAG}: {ver.stdout.strip()} ({len(records)} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
