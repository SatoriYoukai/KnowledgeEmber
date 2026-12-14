"""Prepare the fixed Chinese Wikipedia ZIM and Windows Kiwix tools."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".ke"
STAGING = WORK / "staging/wiki"
STORE = WORK / "assets"
DERIVED = WORK / "assets-derived/wiki"
ZIM_NAME = "wikipedia_zh_all_maxi_2026-08.zim"
ZIM_URL = "https://download.kiwix.org/zim/wikipedia/" + ZIM_NAME
ZIM_BYTES = 26_601_056_121
ZIM_SHA256 = "704b43f43d2e8026990cc5577cf7571c25ab2ca5d4e4f2624a182b5f0fe57c10"
TOOLS_NAME = "kiwix-tools_win-x86_64-3.8.1.zip"
TOOLS_URL = "https://download.kiwix.org/release/kiwix-tools/" + TOOLS_NAME
TOOLS_BYTES = 18_301_924
TOOLS_MD5 = "95f953f726aac8f320c7038f85785df9"
ARIA2_URL = ("https://github.com/aria2/aria2/releases/download/release-1.37.0/"
             "aria2-1.37.0-win-64bit-build1.zip")
ARIA2_BYTES = 2_475_379
ARIA2_SHA256 = "67d015301eef0b612191212d564c5bb0a14b5b9c4796b76454276a4d28d9b288"
ARIA2_PROOF = ("https://raw.githubusercontent.com/microsoft/winget-pkgs/"
               "cf01bb7b2cdd177bb318903fa6a71a12352f4ccc/manifests/a/aria2/aria2/1.37.0/"
               "aria2.aria2.installer.yaml")
ARIA2_PROOF_SHA256 = "d809c8ab15f731f0084d6e4334d1cee9e0d3204c455e1fc4b051aa67c99fd44c"
SPARSE_FILE_ATTRIBUTE = 0x200

spec = importlib.util.spec_from_file_location("ke_prepare", ROOT / "prepare-ke.py")
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


def md5_file(path):
    checksum = hashlib.md5()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def fetch_metadata(curl, url, name):
    output = STAGING / name
    pending = output.with_suffix(output.suffix + ".pending")
    subprocess.run([curl, "--disable", "--fail", "--location", "--silent", "--show-error",
                    "--proto", "=https", "--proto-redir", "=https", "--max-time", "60",
                    "--max-filesize", "1048576", "--output", str(pending), url], check=True)
    pending.replace(output)
    return output


def check_metadata(curl):
    sha_path = fetch_metadata(curl, ZIM_URL + ".sha256", "wikipedia.sha256")
    metalink_path = fetch_metadata(curl, ZIM_URL + ".meta4", "wikipedia.meta4")
    md5_path = fetch_metadata(curl, TOOLS_URL + ".md5", "kiwix.md5")
    if sha_path.read_text(encoding="utf-8").split() != [ZIM_SHA256, ZIM_NAME]:
        raise ValueError("The official ZIM SHA-256 file differs from the locked asset.")
    namespace = {"m": "urn:ietf:params:xml:ns:metalink"}
    entries = ET.parse(metalink_path).getroot().findall("m:file", namespace)
    if len(entries) != 1:
        raise ValueError("The official metalink must describe exactly the locked ZIM.")
    entry = entries[0]
    if (entry.get("name") != ZIM_NAME
            or entry.findtext("m:size", namespaces=namespace) != str(ZIM_BYTES)
            or entry.findtext("m:hash[@type='sha-256']", namespaces=namespace) != ZIM_SHA256):
        raise ValueError("The official ZIM metalink differs from the locked size or SHA-256.")
    if md5_path.read_text(encoding="utf-8").split() != [TOOLS_MD5, TOOLS_NAME]:
        raise ValueError("The official Kiwix MD5 file differs from the locked asset.")
    records = [{"url": url, "file": path.name, "bytes": path.stat().st_size,
                "sha256": prepare.digest(path)} for url, path in
               [(ZIM_URL + ".sha256", sha_path), (ZIM_URL + ".meta4", metalink_path),
                (TOOLS_URL + ".md5", md5_path)]]
    for element in list(entry):
        if element.tag == "{urn:ietf:params:xml:ns:metalink}metaurl":
            entry.remove(element)
        if element.tag == "{urn:ietf:params:xml:ns:metalink}url":
            parsed = urlparse(element.text or "")
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                entry.remove(element)
    if not entry.findall("m:url", namespace):
        raise ValueError("The official metalink has no HTTPS file mirrors.")
    filtered = STAGING / "wikipedia-https-only.meta4"
    ET.register_namespace("", "urn:ietf:params:xml:ns:metalink")
    filtered_root = ET.Element("{urn:ietf:params:xml:ns:metalink}metalink")
    filtered_root.append(entry)
    ET.ElementTree(filtered_root).write(filtered, encoding="utf-8", xml_declaration=True)
    records.append({"file": filtered.name, "bytes": filtered.stat().st_size,
                    "sha256": prepare.digest(filtered), "derived_from": ZIM_URL + ".meta4",
                    "transform": "retain HTTPS file mirrors and remove metaurl"})
    return records, filtered


def prepare_aria2(curl):
    proof = fetch_metadata(curl, ARIA2_PROOF, "aria2-winget-installer.yaml")
    if prepare.digest(proof) != ARIA2_PROOF_SHA256:
        raise ValueError("The fixed independent aria2 checksum manifest has changed.")
    tool_asset = {"id": "aria2-windows-x64-maker", "url": ARIA2_URL,
                  "bytes": ARIA2_BYTES, "sha256": ARIA2_SHA256}
    archive = STAGING / "aria2-1.37.0-win-64bit-build1.zip"
    if not prepare.existing_matches(archive, ARIA2_SHA256, ARIA2_BYTES):
        prepare.download(tool_asset, STAGING, curl).replace(archive)
    tool_dir = STAGING / "aria2-1.37.0"
    prepare.extract_windows(archive, tool_dir, STAGING, tool_asset)
    exe = tool_dir / "aria2c.exe"
    result = subprocess.run([str(exe), "--no-conf=true", "--version"], cwd=tool_dir,
                            capture_output=True, timeout=30, check=True)
    (STAGING / "aria2-version.txt").write_bytes(result.stdout + result.stderr)
    return exe, {**tool_asset, "executable_sha256": prepare.digest(exe),
                 "version": "1.37.0", "checksum_source": ARIA2_PROOF,
                 "checksum_source_sha256": ARIA2_PROOF_SHA256, "production_tool_only": True}


def prepare_zim(aria2, metalink):
    cached = STORE / (ZIM_SHA256 + ".asset")
    if prepare.existing_matches(cached, ZIM_SHA256, ZIM_BYTES):
        return cached
    partial = STAGING / ZIM_NAME
    control = partial.with_name(partial.name + ".aria2")
    for candidate in (partial, control):
        if (candidate.resolve() != candidate or candidate.is_symlink()
                or candidate.exists() and (not candidate.is_file() or candidate.stat().st_nlink != 1)):
            raise ValueError(f"ZIM staging must only use direct, unshared files: {candidate}")
    if partial.exists() and not control.is_file():
        if prepare.verify(partial, ZIM_SHA256, ZIM_BYTES):
            partial.replace(cached)
            return cached
        raise ValueError("The existing ZIM has no aria2 control file. Preserve it for review.")
    # Sparse logical length does not measure the disk space still needed to fill its holes.
    prepare.check_space(STAGING, ZIM_BYTES)
    if not partial.exists():
        partial.touch(exist_ok=False)
    previous_size = partial.stat().st_size
    if not (partial.stat().st_file_attributes & SPARSE_FILE_ATTRIBUTE):
        subprocess.run(["fsutil", "sparse", "setflag", str(partial)],
                       capture_output=True, check=True)
    query = subprocess.run(["fsutil", "sparse", "queryflag", str(partial)],
                           capture_output=True, check=True)
    if (partial.stat().st_size != previous_size
            or not (partial.stat().st_file_attributes & SPARSE_FILE_ATTRIBUTE)):
        raise ValueError("Sparse preparation changed the ZIM length or did not set the required flag.")
    (STAGING / "sparse-query.txt").write_bytes(query.stdout + query.stderr)
    command = [
        str(aria2), "--no-conf=true", "--no-netrc=true", "--enable-rpc=false",
        "--follow-torrent=false", "--follow-metalink=false", "--enable-dht=false",
        "--enable-dht6=false", "--enable-peer-exchange=false", "--check-certificate=true",
        "--split=4", "--max-connection-per-server=2", "--max-concurrent-downloads=1",
        "--file-allocation=none", "--check-integrity=true", "--realtime-chunk-checksum=true",
        "--metalink-preferred-protocol=https", "--metalink-enable-unique-protocol=true",
        "--continue=true", "--auto-file-renaming=false", "--allow-overwrite=true",
        "--disk-cache=4M", "--connect-timeout=20", "--timeout=60", "--max-tries=5",
        "--retry-wait=10", "--summary-interval=60", "--show-console-readout=false",
        "--log-level=notice", "--log=" + str(STAGING / "aria2-zim.log"),
        "--server-stat-of=" + str(STAGING / "aria2-server-stats.txt"),
        "--dir=" + str(STAGING), str(metalink)]
    print("Starting fixed HTTPS ZIM download with four connections and NTFS sparse staging.", flush=True)
    process = subprocess.Popen(command, cwd=STAGING,
                               creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    while process.poll() is None:
        if shutil.disk_usage(STAGING).free < prepare.RESERVE + prepare.GIB:
            process.terminate()
            process.wait()
            raise OSError("ZIM download stopped to retain at least 5 GiB of free disk space.")
        time.sleep(1)
    if process.returncode:
        raise OSError(f"ZIM download is incomplete (aria2 exit {process.returncode}). Retained {partial}.")
    print("Checking the completed ZIM's fixed size and independent full SHA-256.", flush=True)
    if not prepare.verify(partial, ZIM_SHA256, ZIM_BYTES):
        raise ValueError(f"ZIM size or SHA-256 mismatch. Retained {partial}.")
    partial.replace(cached)
    return cached


def prepare_tools(curl):
    previous = DERIVED / "manifest.json"
    if previous.is_file():
        record = json.loads(previous.read_text(encoding="utf-8"))["kiwix"]
        sha256 = record["sha256"]
        if not re.fullmatch(r"[a-f0-9]{64}", sha256):
            raise ValueError("The previous Kiwix cache key is invalid.")
        cached = STORE / (sha256 + ".asset")
        if prepare.verify(cached, sha256, TOOLS_BYTES) and md5_file(cached) == TOOLS_MD5:
            return cached, record
    partial = STAGING / (TOOLS_NAME + ".part")
    if partial.exists() and partial.stat().st_size >= TOOLS_BYTES and md5_file(partial) != TOOLS_MD5:
        prepare.retain_failed_partial(partial)
    prepare.check_space(STAGING, TOOLS_BYTES)
    if not (partial.is_file() and partial.stat().st_size == TOOLS_BYTES and md5_file(partial) == TOOLS_MD5):
        common = [curl, "--disable", "--fail", "--location", "--proto", "=https", "--proto-redir", "=https",
                  "--connect-timeout", "20", "--retry", "3", "--max-filesize", str(TOOLS_BYTES),
                  "--output", str(partial)]
        result = subprocess.run([*common, "--continue-at", "-", TOOLS_URL], check=False)
        if result.returncode == 33 and partial.exists():
            prepare.retain_failed_partial(partial)
            result = subprocess.run([*common, TOOLS_URL], check=False)
        if result.returncode:
            raise OSError(f"Kiwix download is incomplete. Retained {partial}.")
    if partial.stat().st_size != TOOLS_BYTES or md5_file(partial) != TOOLS_MD5:
        raise ValueError(f"Kiwix size or official MD5 mismatch. Retained {partial}.")
    sha256 = prepare.digest(partial)
    cached = STORE / (sha256 + ".asset")
    if prepare.existing_matches(cached, sha256, TOOLS_BYTES):
        partial.unlink()
    else:
        partial.replace(cached)
    return cached, {"id": "kiwix-windows-x64", "version": "3.8.1", "source": TOOLS_URL,
                    "bytes": TOOLS_BYTES, "official_md5": TOOLS_MD5, "sha256": sha256,
                    "sha256_origin": "KE measured bytes checked against the official MD5",
                    "cache": str(cached), "platforms": ["windows-x64"],
                    "license": "GPL-3.0-or-later"}


def write_manifest(record):
    DERIVED.mkdir(parents=True, exist_ok=True)
    pending = DERIVED / "manifest.json.pending"
    pending.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(DERIVED / "manifest.json")


def copy_license_materials(source, destination):
    receipt = source / "SOURCES.json"
    materials = json.loads(receipt.read_text(encoding="utf-8"))["files"]
    verified = []
    for material in materials:
        relative = Path(material["file"])
        original = source / relative
        if (relative.is_absolute() or not original.resolve().is_relative_to(source.resolve())
                or "gnupg" in relative.parts
                or relative.suffix in {".part", ".partial", ".pending"}):
            raise ValueError(f"Invalid license distribution path: {relative}")
        if not prepare.verify(original, material["sha256"], material["bytes"]):
            raise ValueError(f"License material differs from its source receipt: {relative}")
        verified.append(relative)
    for relative in verified:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, target)
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copy2(receipt, destination / receipt.name)


def main():
    global STAGING, STORE, DERIVED
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging", type=Path, default=STAGING)
    parser.add_argument("--asset-store", type=Path, default=STORE)
    parser.add_argument("--destination", type=Path, default=DERIVED)
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    paths = [args.staging, args.asset_store, args.destination]
    if any(not path.is_absolute() or path == Path(path.anchor) or path.resolve() != path for path in paths):
        parser.error("Use dedicated absolute directories without links.")
    if any(path.is_relative_to(other) or other.is_relative_to(path)
           for index, path in enumerate(paths) for other in paths[index + 1:]):
        parser.error("Cache, output and staging directories must be independent.")
    STAGING, STORE, DERIVED = paths
    if STAGING.drive.casefold() != STORE.drive.casefold():
        parser.error("Keep staging and assets on the same volume for atomic moves.")
    if args.plan:
        print(json.dumps({"staging": str(STAGING), "asset_store": str(STORE), "destination": str(DERIVED),
                          "zim": {"url": ZIM_URL, "bytes": ZIM_BYTES, "sha256": ZIM_SHA256},
                          "legacy_runtime": {"url": TOOLS_URL, "bytes": TOOLS_BYTES, "md5": TOOLS_MD5},
                          "aria2": {"url": ARIA2_URL, "bytes": ARIA2_BYTES, "sha256": ARIA2_SHA256}},
                         ensure_ascii=False, indent=2))
        return
    if os.name != "nt":
        parser.error("The locked aria2 and Kiwix binaries require Windows x64 and NTFS staging.")
    curl = shutil.which("curl.exe")
    if not curl:
        raise OSError("The production machine needs curl.exe.")
    STAGING.mkdir(parents=True, exist_ok=True)
    STORE.mkdir(parents=True, exist_ok=True)
    DERIVED.mkdir(parents=True, exist_ok=True)
    lock = STAGING / ".prepare-wiki.lock"
    with lock.open("x", encoding="ascii") as stream:
        stream.write(str(os.getpid()))
    try:
        started = time.monotonic()
        metadata, metalink = check_metadata(curl)
        aria2, aria2_record = prepare_aria2(curl)
        with ThreadPoolExecutor(max_workers=1) as executor:
            zim_download = executor.submit(prepare_zim, aria2, metalink)
            cached, kiwix = prepare_tools(curl)
            runtime = DERIVED / "runtimes" / "windows-x64-kiwix"
            prepare.extract_windows(cached, runtime, STAGING, kiwix)
            exe = runtime / "kiwix-serve.exe"
            if not exe.is_file():
                raise ValueError("The locked Kiwix ZIP did not contain the expected executable.")
            help_result = subprocess.run([str(exe), "--help"], cwd=runtime, capture_output=True,
                                         timeout=30, check=False)
            (DERIVED / "kiwix-serve-help.txt").write_bytes(help_result.stdout + help_result.stderr)
            if help_result.returncode:
                raise OSError(f"Kiwix --help failed with exit {help_result.returncode}.")
            record = {"schema": 1, "metadata": metadata, "aria2": aria2_record,
                      "kiwix": {**kiwix, "runtime": str(runtime)},
                      "zim": {"id": "wikipedia-zh-maxi", "name": ZIM_NAME, "source": ZIM_URL,
                              "download_source": "HTTPS mirrors in the verified official metalink",
                              "bytes": ZIM_BYTES, "sha256": ZIM_SHA256, "status": "pending",
                              "cache": str(STORE / (ZIM_SHA256 + ".asset")),
                              "license_scope": "Embedded article and media attribution must be retained."}}
            write_manifest(record)
            print(f"Kiwix ready {exe}", flush=True)
            zim_download.result()
            record["zim"]["status"] = "verified"
        license_source = STAGING / "licenses"
        if license_source.is_dir():
            copy_license_materials(license_source, DERIVED / "licenses")
        record["elapsed_seconds"] = round(time.monotonic() - started, 3)
        record["free_bytes_after"] = shutil.disk_usage(STORE).free
        write_manifest(record)
        print(f"Wiki preparation complete. ZIM {record['zim']['status']}", flush=True)
    finally:
        lock.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"Wiki preparation failed. {error}", file=sys.stderr)
        raise SystemExit(1)
