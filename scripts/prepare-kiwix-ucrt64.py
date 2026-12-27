"""Build the locked KE kiwix-serve with native Windows MSYS2 UCRT64 packages."""

import argparse
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import shlex
import socket
import stat
import subprocess
import tempfile
import tarfile
import time
import zipfile
from urllib.parse import urlparse


MASTER_FINGERPRINTS = {
    "D55E7A6D7CE9BA1587C0ACACF40D263ECA25678A",
    "B91BCF3303284BF90CC043CA9F418C233E652008",
    "9DD0D4217D75A33B896159E6DA7EF2ABAEEA755C",
    "6E8FEAFF9644F54EED90EEA0790AE56A1D3CFDDC",
    "69985C5EB351011C78DF7F6D755B8182ACD22879",
}


def parse_keys(text):
    keys = []
    primary = None
    current = None
    uid = None
    for line in text.splitlines():
        fields = line.split(":")
        if fields[0] in {"pub", "sub"}:
            if len(fields) < 12:
                raise ValueError("Incomplete public-key record")
            current = {
                "validity": fields[1],
                "created": int(fields[5]),
                "expires": int(fields[6] or "0"),
                "capabilities": fields[11],
                "revocation_seen": False,
            }
            uid = None
            if fields[0] == "pub":
                primary = current
                primary.update({"uids": [], "subkeys": []})
                keys.append(primary)
            elif primary is None:
                raise ValueError("Subkey precedes primary key")
            else:
                primary["subkeys"].append(current)
        elif fields[0] == "fpr":
            if current is None or len(fields) < 10:
                raise ValueError("Fingerprint has no preceding key")
            fingerprint = fields[9].upper()
            if not re.fullmatch(r"(?:[A-F0-9]{40}|[A-F0-9]{64})", fingerprint):
                raise ValueError("Incomplete fingerprint")
            current["fingerprint"] = fingerprint
        elif fields[0] == "uid":
            if primary is None or len(fields) < 10:
                raise ValueError("UID has no preceding primary key")
            uid = {"validity": fields[1], "value": fields[9], "signatures": [], "revocation_seen": False}
            primary["uids"].append(uid)
        elif fields[0] == "sig" and uid is not None:
            uid["signatures"].append(fields)
        elif fields[0] == "rev":
            if uid is not None:
                uid["revocation_seen"] = True
            elif current is not None:
                current["revocation_seen"] = True
    fingerprints = [key.get("fingerprint") for key in keys]
    if None in fingerprints or len(set(fingerprints)) != len(fingerprints):
        raise ValueError("Missing or duplicate primary fingerprints")
    return {key["fingerprint"]: key for key in keys}


def require_live_key(key, now, revoked):
    fingerprint = key.get("fingerprint")
    if fingerprint is None or fingerprint in revoked:
        raise ValueError("Missing or explicitly revoked key")
    if key["validity"] in {"r", "e", "d", "i", "n"} or "D" in key["capabilities"] or key["revocation_seen"]:
        raise ValueError("Revoked, expired, or disabled key")
    if key["created"] > now or key["expires"] and now >= key["expires"]:
        raise ValueError("Key is outside its current validity interval")


def require_three_masters(check_output, developer_fingerprint, master_listing, revoked, now):
    developer = parse_keys(check_output).get(developer_fingerprint)
    if developer is None:
        raise ValueError("Expected developer fingerprint was not listed")
    require_live_key(developer, now, revoked)
    masters = parse_keys(master_listing)
    for uid in developer["uids"]:
        if uid["validity"] in {"r", "e", "d", "i", "n"} or uid["revocation_seen"]:
            continue
        certifiers = set()
        for fields in uid["signatures"]:
            if len(fields) < 13 or fields[1] != "!" or fields[10][:2] not in {"10", "11", "12", "13"}:
                continue
            # Column 13 contains the complete issuer fingerprint. No key-ID fallback.
            issuer = fields[12].upper()
            if issuer not in MASTER_FINGERPRINTS or issuer not in masters:
                continue
            master = masters[issuer]
            try:
                require_live_key(master, now, revoked)
            except ValueError:
                continue
            created = int(fields[5])
            expires = int(fields[6] or "0")
            if not max(developer["created"], master["created"]) <= created <= now:
                continue
            if expires and now >= expires:
                continue
            certifiers.add(issuer)
        if len(certifiers) >= 3:
            return {"developer": developer_fingerprint, "uid": uid["value"], "masters": sorted(certifiers)}
    raise ValueError("No usable single UID has three accepted master certifications")


def require_signing_key(check_output, primary_fingerprint, signing_fingerprint, signed_at, now, revoked):
    primary = parse_keys(check_output).get(primary_fingerprint)
    if primary is None:
        raise ValueError("Expected primary fingerprint was not listed")
    require_live_key(primary, now, revoked)
    candidates = [primary, *primary["subkeys"]]
    signing = next((key for key in candidates if key.get("fingerprint") == signing_fingerprint), None)
    if signing is None:
        raise ValueError("Signature key is not in the expected primary block")
    require_live_key(signing, now, revoked)
    if "s" not in signing["capabilities"].lower():
        raise ValueError("Key has no signing capability")
    if not max(primary["created"], signing["created"]) <= signed_at <= now:
        raise ValueError("Signature time is outside key creation and verification times")
    if primary["expires"] and signed_at >= primary["expires"]:
        raise ValueError("Signature was made after primary expiry")
    if signing["expires"] and signed_at >= signing["expires"]:
        raise ValueError("Signature was made after signing-key expiry")


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".ke"
INPUTS = ROOT / "config" / "kiwix-ucrt64-inputs.json"
STAGING_ROOT = WORK / "staging/kiwix-ucrt64"
RESOURCE_COPY_PATCH = ROOT / "patches" / "libkiwix-14.2.0-windows-resource-copy.patch"
RESOURCE_COPY_PATCH_SHA256 = "ebf282ee3ebd58a80a56e41264bd2519229393973a3ad64e433c233b124716d0"
PATH_COUNTER_PATCH = ROOT / "patches" / "libkiwix-14.2.0-unused-path-counter.patch"
PATH_COUNTER_PATCH_SHA256 = "da4b43307c83d25d709c883e92a998578f40caf24b9de935c7338e246f25355e"
NETWORK_COUNTER_PATCH = ROOT / "patches" / "libkiwix-14.2.0-unused-network-counter.patch"
NETWORK_COUNTER_PATCH_SHA256 = "6ab1df73d141bd6225945640c9ab77f859e2d66e554e802281b4f5627b50ca9c"
WINSOCK_LINK_PATCH = ROOT / "patches" / "libkiwix-14.2.0-windows-winsock-link.patch"
WINSOCK_LINK_PATCH_SHA256 = "411012b7056fd84be333b49116ce403de944f994ad8329cc53647adac9eb3b63"
SYSTEM_DLLS = {
    "wldap32.dll",
    "advapi32.dll", "bcrypt.dll", "cfgmgr32.dll", "crypt32.dll", "dbghelp.dll", "dnsapi.dll",
    "gdi32.dll", "imm32.dll", "iphlpapi.dll", "kernel32.dll", "kernelbase.dll", "mpr.dll",
    "msvcrt.dll", "ncrypt.dll", "netapi32.dll", "normaliz.dll", "ntdll.dll", "ole32.dll",
    "oleaut32.dll", "powrprof.dll", "psapi.dll", "rpcrt4.dll", "secur32.dll", "setupapi.dll",
    "shell32.dll", "shlwapi.dll", "ucrtbase.dll", "user32.dll", "userenv.dll", "usp10.dll",
    "version.dll", "winhttp.dll", "wininet.dll", "winmm.dll", "winspool.drv", "ws2_32.dll",
    "wtsapi32.dll",
}
LIBKIWIX_TEST_LINKS = {
    "test/data/corner_cases/c#": "c#.html",
    "test/data/corner_cases/c_sharp.html": "c#.html",
    "test/data/zimfile&other.zim": "zimfile.zim",
    "test/data/zimfile_raycharles.zim": "zimfile.zim",
    "test/data/zimfile_raycharles_uncategorized.zim": "zimfile.zim",
}


def builder_module():
    spec = importlib.util.spec_from_file_location("ke_prepare_kiwix", ROOT / "prepare-ke.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".kiwix-record-", delete=False) as output:
        pending = Path(output.name)
        try:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
        except BaseException:
            output.close()
            pending.unlink(missing_ok=True)
            raise
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def run(command, log, environment=None, cwd=None, input_bytes=None):
    options = {"cwd": cwd, "env": environment, "capture_output": True, "input": input_bytes}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    result = subprocess.run([str(value) for value in command], **options)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_bytes(result.stdout + result.stderr)
    if result.returncode:
        raise RuntimeError(f"Command failed with exit {result.returncode}. See {log}")
    return result.stdout


def validated_inputs(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("schema") != 1 or value.get("status") != "metadata-plan":
        raise ValueError("The fixed UCRT64 input plan is unrecognized.")
    names = [item["name"] for item in value["packages"]]
    if len(names) != len(set(names)):
        raise ValueError("The package plan contains duplicate names.")
    if (value["historical_xapian"]["version"] != "1~1.4.29-2"
            or value["historical_xapian"]["name"] != "mingw-w64-ucrt-x86_64-xapian-core"):
        raise ValueError("The approved Xapian 1.4 package changed.")
    if value["historical_xapian"]["name"] in names:
        raise ValueError("The current and historical Xapian packages cannot both enter the prefix.")
    for item in value["packages"]:
        if not re.fullmatch(r"mingw-w64-ucrt-x86_64-[A-Za-z0-9+_.-]+", item["name"]):
            raise ValueError("Every native package must belong to UCRT64.")
    for item in [*value["packages"], *value["upstream_sources"]]:
        if (not re.fullmatch(r"[a-f0-9]{64}", item["sha256"])
                or type(item["bytes"]) is not int or item["bytes"] <= 0):
            raise ValueError("An input has no fixed size and SHA-256.")
        if urlparse(item["url"]).scheme != "https":
            raise ValueError("The fixed input plan requires HTTPS.")
    for item in value["upstream_sources"]:
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]+", item["id"]):
            raise ValueError("An upstream source has an unsafe identifier.")
    return value


def signature_details(status):
    values = [line.split()[2:] for line in status.splitlines() if line.startswith("[GNUPG:] VALIDSIG ")]
    if len(values) != 1 or len(values[0]) != 10:
        raise ValueError("Expected exactly one complete GnuPG VALIDSIG record.")
    record = values[0]
    if not all(re.fullmatch(r"(?:[A-Fa-f0-9]{40}|[A-Fa-f0-9]{64})", record[index]) for index in [0, 9]):
        raise ValueError("The signature record has no complete fingerprints.")
    if int(record[7]) not in {8, 9, 10, 11}:
        raise ValueError("The signature digest algorithm is outside the approved SHA-2 set.")
    expires = int(record[3])
    now = int(time.time())
    if expires and now >= expires:
        raise ValueError("The artifact signature has expired.")
    return {"signing_fingerprint": record[0].upper(), "primary_fingerprint": record[9].upper(),
            "signed_at": int(record[2]), "signature_expires": expires, "hash_algorithm": int(record[7])}


class SignatureVerifier:
    def __init__(self, directory, gpg, keyring, revoked):
        self.directory = directory
        self.gpg, self.gpgv = validate_gpg_tools(gpg)
        gpg = self.gpg
        self.revoked = {value.upper() for value in re.findall(r"\b[A-Fa-f0-9]{40,64}\b", revoked.read_text(encoding="utf-8"))}
        self.checked = {}
        self.directory.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(keyring, directory / "msys2.gpg")
        run([gpg, "--no-options", "--homedir", ".", "--batch", "--no-tty", "--import", "./msys2.gpg"],
            directory / "key-import.log", cwd=directory)
        run([gpg, "--no-options", "--homedir", ".", "--batch", "--yes", "--output",
             "./msys2-public-binary.gpg", "--dearmor", "./msys2.gpg"], directory / "key-dearmor.log", cwd=directory)
        self.listing = run([gpg, "--no-options", "--homedir", ".", "--batch", "--no-tty",
                            "--no-auto-key-retrieve", "--with-colons", "--list-options",
                            "show-unusable-uids,show-unusable-subkeys", "--list-keys"],
                           directory / "key-listing.log", cwd=directory).decode("utf-8")

    def verify(self, payload, signature, label):
        if not re.fullmatch(r"[A-Za-z0-9+_.~-]+", label) or label in {".", ".."}:
            raise ValueError("Signature labels must be single safe filenames.")
        local_signature = self.directory / (label + ".sig")
        # Relative names keep Git's MSYS-based gpgv away from drive-letter parsing.
        shutil.copyfile(signature, local_signature)
        relative_payload = os.path.relpath(payload, self.directory).replace("\\", "/")
        if Path(relative_payload).is_absolute():
            raise ValueError("Signature verification requires same-volume relative paths.")
        status = run([self.gpgv, "--homedir", ".", "--keyring", "./msys2-public-binary.gpg",
                      "--status-fd", "1", "./" + local_signature.name, relative_payload],
                     self.directory / (label + "-signature.log"), cwd=self.directory).decode("utf-8")
        details = signature_details(status)
        primary = details["primary_fingerprint"]
        if primary not in self.checked:
            checked = run([self.gpg, "--no-options", "--homedir", ".", "--batch", "--no-tty",
                           "--no-auto-key-retrieve", "--with-colons", "--list-options",
                           "show-unusable-uids,show-unusable-subkeys", "--check-sigs", primary],
                          self.directory / (primary + "-certifications.log"), cwd=self.directory).decode("utf-8")
            proof = require_three_masters(checked, primary, self.listing, self.revoked, int(time.time()))
            self.checked[primary] = (checked, proof)
        checked, proof = self.checked[primary]
        require_signing_key(checked, primary, details["signing_fingerprint"], details["signed_at"],
                            int(time.time()), self.revoked)
        return {**details, "master_certification": proof, "gpg_status": status}


def fetch_small(curl, url, output, maximum=16384):
    if output.is_file():
        if not 0 < output.stat().st_size <= maximum:
            raise ValueError(f"Existing metadata has an invalid length: {output}")
        return output
    output.parent.mkdir(parents=True, exist_ok=True)
    pending = output.with_suffix(output.suffix + ".part")
    command = [curl, "--disable", "--fail", "--location", "--silent", "--show-error", "--proto", "=https",
               "--proto-redir", "=https", "--max-time", "60", "--max-filesize", str(maximum),
               "--output", pending, url]
    subprocess.run([str(value) for value in command], check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if not 0 < pending.stat().st_size <= maximum:
        raise ValueError(f"Metadata exceeded its limit: {url}")
    pending.replace(output)
    return output


def fetch_source(builder, curl, item, asset_store, staging, verifier, resolved):
    label = item["base"] + "-" + item["version"]
    builder.safe_path(label)
    signature = fetch_small(curl, item["source_url"] + ".sig", staging / "downloads" / (label + ".sig"))
    existing = resolved.get(item["source_url"])
    if existing:
        if (existing.get("bytes") != item["bytes"]
                or not re.fullmatch(r"[a-f0-9]{64}", existing.get("sha256", ""))):
            raise ValueError("The source cache lock contains an invalid record.")
        cached = asset_store / (existing["sha256"] + ".asset")
        if not builder.verify(cached, existing["sha256"], item["bytes"]):
            raise ValueError(f"An acquired source cache changed: {cached}")
    else:
        partial = staging / "downloads" / (label + ".part")
        if partial.exists() and partial.stat().st_size > item["bytes"]:
            raise ValueError(f"Source partial exceeds its fixed size: {partial}")
        if not partial.exists() or partial.stat().st_size < item["bytes"]:
            subprocess.run([str(value) for value in [curl, "--disable", "--fail", "--location", "--show-error",
                            "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "30",
                            "--max-filesize", item["bytes"], "--continue-at", "-", "--output", partial,
                            item["source_url"]]], check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if partial.stat().st_size != item["bytes"]:
            raise ValueError(f"Source archive has the wrong length: {partial}")
        verifier.verify(partial, signature, label)
        sha256 = builder.digest(partial)
        cached = asset_store / (sha256 + ".asset")
        if not builder.existing_matches(cached, sha256, item["bytes"]):
            partial.replace(cached)
        resolved[item["source_url"]] = {"bytes": item["bytes"], "sha256": sha256}
        write_json(staging / "source-cache-lock.json", resolved)
    proof = verifier.verify(cached, signature, label)
    return {**item, "cache_path": str(cached), "sha256": builder.digest(cached), "signature": proof,
            "signature_file": str(signature), "corresponding_source_review": "awaiting_archive_inspection"}


def acquire(builder, plan, asset_store, staging, curl, gpg, inputs_directory):
    key = plan["keyring"]
    keyring = builder.cached_asset({"id": "msys2-keyring-20260814", **{k: key[k] for k in ["url", "bytes", "sha256"]}},
                                    asset_store, staging, curl)
    revoked = builder.cached_asset({"id": "msys2-keyring-revoked", "url": key["revoked_url"],
                                    "bytes": key["revoked_bytes"], "sha256": key["revoked_sha256"]},
                                   asset_store, staging, curl)
    verifier = SignatureVerifier(staging / "signature-verification", gpg, keyring, revoked)
    repository = plan["repository"]
    snapshot = inputs_directory / repository["snapshot_file"]
    snapshot_signature = inputs_directory / repository["signature_file"]
    for source, output, size, sha256 in [
            (snapshot, asset_store / (repository["database_sha256"] + ".asset"),
             repository["database_bytes"], repository["database_sha256"]),
            (snapshot_signature, staging / "downloads" / "ucrt64.db.sig",
             repository["signature_bytes"], repository["signature_sha256"])]:
        if not builder.verify(source, sha256, size):
            raise ValueError(f"The signed repository snapshot changed: {source}")
        builder.atomic_copy(source, output, sha256, size)
    database = builder.cached_asset({"id": "msys2-ucrt64-database", "url": repository["database_url"],
                                    "bytes": repository["database_bytes"], "sha256": repository["database_sha256"]},
                                   asset_store, staging, curl)
    signature = fetch_small(curl, repository["database_url"] + ".sig", staging / "downloads" / "ucrt64.db.sig")
    database_proof = verifier.verify(database, signature, "repository")
    packages = []
    old = plan["historical_xapian"]
    historical = {"name": old["name"], "base": "mingw-w64-xapian-core", "version": old["version"],
                  "url": old["url"], "bytes": old["bytes"], "sha256": old["published_sha256"],
                  "role": "runtime_candidate"}
    for item in [*plan["packages"], historical]:
        artifact = {"id": item["name"], **{key: item[key] for key in ["url", "bytes", "sha256"]}}
        cached = builder.cached_asset(artifact, asset_store, staging, curl)
        signature = fetch_small(curl, item["url"] + ".sig", staging / "downloads" / (item["name"] + ".sig"))
        proof = verifier.verify(cached, signature, item["name"])
        packages.append({**item, "cache_path": str(cached), "signature": proof, "signature_file": str(signature)})
        print("Verified native package " + item["name"], flush=True)
    lock = staging / "source-cache-lock.json"
    resolved = json.loads(lock.read_text(encoding="utf-8")) if lock.exists() else {}
    sources = [fetch_source(builder, curl, item, asset_store, staging, verifier, resolved)
               for item in plan["runtime_sources"]]
    upstream = []
    for item in plan["upstream_sources"]:
        cached = builder.cached_asset(item, asset_store, staging, curl)
        upstream.append({**item, "cache_path": str(cached)})
    value = {"schema": 1, "packages": packages, "runtime_sources": sources,
             "upstream_sources": upstream, "repository_signature": database_proof}
    write_json(staging / "acquired-inputs.json", value)
    return value


def archive_members(tar, archive, builder, log):
    names = run([tar, "-tf", archive], log).decode("utf-8", errors="strict").splitlines()
    if not names:
        raise ValueError(f"The archive is empty: {archive}")
    for name in names:
        builder.safe_path(name.rstrip("/"))
    return names


def archive_metadata(tar, archive, member, log):
    value = run([tar, "-xOf", archive, "--", member], log)
    if len(value) > 1024 * 1024:
        raise ValueError(f"Archive metadata exceeded 1 MiB: {member}")
    log.with_suffix(".raw").write_bytes(value)
    return value


def fields_from_metadata(text):
    fields = {}
    for line in text.splitlines():
        if line and not line.lstrip().startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            if key.strip():
                fields.setdefault(key.strip(), []).append(value.strip())
    return fields


def verify_repository_packages(tar, database, plan, staging):
    content = run([tar, "-xOf", database, "--include", "*/desc"], staging / "repository-contents.log").decode("utf-8")
    records = {}
    for entry in content.split("%FILENAME%\n")[1:]:
        fields = {}
        for block in ("%FILENAME%\n" + entry).strip().split("\n\n"):
            lines = block.splitlines()
            if lines and lines[0].startswith("%"):
                fields[lines[0].strip("%")] = lines[1:]
        if "NAME" in fields:
            records[fields["NAME"][0]] = fields
    for package in plan["packages"]:
        actual = records.get(package["name"])
        expected = {"VERSION": package["version"], "SHA256SUM": package["sha256"],
                    "CSIZE": str(package["bytes"]), "FILENAME": urlparse(package["url"]).path.rsplit("/", 1)[-1]}
        if actual is None or any(actual.get(key) != [value] for key, value in expected.items()):
            raise ValueError(f"The fixed package differs from the signed repository: {package['name']}")


def tree_record(path, builder):
    records = []
    for source in sorted(path.rglob("*")):
        attributes = source.lstat()
        if stat.S_ISLNK(attributes.st_mode) or getattr(attributes, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"The extracted tree contains a reparse point: {source}")
        if source.is_file():
            records.append({"path": source.relative_to(path).as_posix(), "bytes": attributes.st_size,
                            "sha256": builder.digest(source)})
    if not records:
        raise ValueError(f"The extracted tree is empty: {path}")
    return records


def existing_tree(target, receipt, identity, builder):
    pending = receipt.with_suffix(receipt.suffix + ".pending")
    if target.is_dir() and not receipt.exists() and pending.is_file():
        value = json.loads(pending.read_text(encoding="utf-8"))
        if value.get("identity") != identity or tree_record(target, builder) != value.get("files"):
            raise ValueError(f"An interrupted extraction differs from its pending receipt: {target}")
        pending.replace(receipt)
    if receipt.exists():
        value = json.loads(receipt.read_text(encoding="utf-8"))
        if value.get("identity") != identity or not target.is_dir():
            raise ValueError(f"The prior extraction has another input identity: {target}")
        actual = tree_record(target, builder)
        if actual != value["files"]:
            raise ValueError(f"The previously extracted tree changed: {target}")
        return value
    if target.exists():
        raise ValueError(f"An unrecorded extraction was preserved: {target}")
    return None


def publish_extraction(candidate, target, receipt, identity, builder, extra=None):
    boundary = receipt.parent.resolve()
    if (candidate.resolve().parent != boundary or not target.resolve().is_relative_to(boundary)
            or candidate.resolve() == target.resolve()):
        raise ValueError("Extraction publication paths leave the dedicated staging directory.")
    records = tree_record(candidate, builder)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or receipt.exists():
        raise ValueError(f"Extraction output appeared concurrently: {target}")
    value = {"identity": identity, "files": records, **(extra or {})}
    pending = receipt.with_suffix(receipt.suffix + ".pending")
    write_json(pending, value)
    candidate.replace(target)
    pending.replace(receipt)
    return value


def prepare_prefix(tar, acquired, staging, builder, identity):
    target = staging / "toolchain"
    receipt = staging / "toolchain-receipt.json"
    previous = existing_tree(target, receipt, identity, builder)
    if previous:
        return target / "ucrt64", previous["owners"], previous["package_metadata"]
    candidate = Path(tempfile.mkdtemp(dir=staging, prefix="ucrt64-extract-"))
    owners = {}
    metadata = {}
    for package in acquired["packages"]:
        archive = Path(package["cache_path"])
        label = package["name"]
        names = archive_members(tar, archive, builder, staging / (label + "-members.log"))
        info = archive_metadata(tar, archive, ".PKGINFO", staging / (label + "-pkginfo.log"))
        fields = fields_from_metadata(info.decode("utf-8"))
        versions = fields.get("pkgver", [])
        if (fields.get("pkgname") != [label] or len(versions) != 1
                or versions[0].replace(":", "~") != package["version"].replace(":", "~")):
            raise ValueError(f"Package metadata differs from its fixed name/version: {label}")
        buildinfo = fields_from_metadata(archive_metadata(tar, archive, ".BUILDINFO",
                                        staging / (label + "-buildinfo.log")).decode("utf-8"))
        metadata[label] = {"pkginfo": fields, "buildinfo": buildinfo}
        files = package_payload(package, names)
        for name in files:
            output = candidate / builder.safe_path(name)
            if output.is_file():
                original = archive_metadata(tar, archive, name, staging / "overlapping-member.log")
                if output.read_bytes() != original:
                    raise ValueError(f"Native packages contain different bytes for one path: {name}")
            owners.setdefault(name, []).append(label)
        if files:
            run([tar, "-xf", archive, "-C", candidate, "ucrt64"], staging / (label + "-extract.log"))
        print("Extracted native package " + label, flush=True)
    value = publish_extraction(candidate, target, receipt, identity, builder,
                               {"owners": owners, "package_metadata": metadata})
    return target / "ucrt64", value["owners"], metadata


def package_payload(package, names):
    metadata = {".PKGINFO", ".BUILDINFO", ".MTREE", ".INSTALL"}
    unexpected = [name for name in names if not name.startswith("ucrt64/") and name not in metadata]
    if unexpected:
        raise ValueError(f"The native package contains an unexpected payload path: {unexpected[0]}")
    files = [name for name in names if name.startswith("ucrt64/") and not name.endswith("/")]
    if not files:
        if (package["name"] != "mingw-w64-ucrt-x86_64-cc-libs" or package.get("installed_bytes") != 0
                or ".INSTALL" in names):
            raise ValueError("Only the fixed zero-byte cc-libs metadata package may omit a native payload.")
    return files


def prepare_source(tar, item, staging, builder):
    target = staging / "sources" / item["id"]
    receipt = staging / (item["id"] + "-extraction.json")
    exclusions = source_link_exclusions(item)
    identity = item["sha256"]
    if exclusions:
        identity = hashlib.sha256((identity + json.dumps(exclusions, sort_keys=True)).encode("utf-8")).hexdigest()
    if existing_tree(target, receipt, identity, builder):
        return target
    candidate = Path(tempfile.mkdtemp(dir=staging, prefix=item["id"] + "-"))
    names = archive_members(tar, item["cache_path"], builder, staging / (item["id"] + "-members.log"))
    roots = {name.rstrip("/").split("/")[0] for name in names}
    strip = 1 if len(roots) == 1 and all("/" in name.rstrip("/") for name in names if not name.endswith("/")) else 0
    command = [tar, "-xf", item["cache_path"], "-C", candidate, "--strip-components", str(strip)]
    for entry in exclusions:
        command.extend(["--exclude", entry["archive_path"]])
    run(command, staging / (item["id"] + "-extract.log"))
    publish_extraction(candidate, target, receipt, identity, builder,
                       {"archive_sha256": item["sha256"], "excluded_test_links": exclusions})
    return target


def checked_source_links(item, links):
    known_archive = (item.get("id") == "libkiwix-14.2.0"
                     and item.get("sha256") == "f281b613e869d5c9ca8fa165a456d4ad3c92bce8478505888471a3552c50bac9")
    if not links:
        if known_archive:
            raise ValueError("The fixed test-fixture link set is missing.")
        return []
    root = "libkiwix-30adab733771835f25697e4f2ea18dc2eec4e92d"
    if (item["id"] != "libkiwix-14.2.0"
            or item["sha256"] != "f281b613e869d5c9ca8fa165a456d4ad3c92bce8478505888471a3552c50bac9"):
        raise ValueError("Source links require a reviewed fixed-archive allowlist.")
    observed = {}
    exclusions = []
    for entry in links:
        path = PurePosixPath(entry["path"])
        target = entry["target"]
        resolved = posixpath.normpath(str(path.parent / target))
        if (not path.parts or path.is_absolute() or path.parts[0] != root or PurePosixPath(target).is_absolute()
                or "\\" in target or not resolved.startswith(root + "/")):
            raise ValueError("A source link leaves its archive tree.")
        relative = path.relative_to(root).as_posix()
        if entry["type"] != "2" or LIBKIWIX_TEST_LINKS.get(relative) != target or relative in observed:
            raise ValueError("An unexpected source link was preserved for review.")
        observed[relative] = target
        exclusions.append({"archive_path": entry["path"], "link_target": target,
                           "reason": "unbuilt test fixture; optional gtest unavailable under nofallback"})
    if observed != LIBKIWIX_TEST_LINKS:
        raise ValueError("The fixed test-fixture link set changed.")
    return exclusions


def source_link_exclusions(item):
    links = []
    try:
        with tarfile.open(item["cache_path"], "r:*") as source:
            for entry in source:
                if entry.issym() or entry.islnk():
                    links.append({"path": entry.name, "target": entry.linkname, "type": entry.type.decode("ascii")})
                elif not entry.isfile() and not entry.isdir():
                    raise ValueError("The source archive contains an unsupported special file.")
    except tarfile.ReadError:
        with zipfile.ZipFile(item["cache_path"]) as source:
            if any(stat.S_ISLNK(entry.external_attr >> 16) for entry in source.infolist()):
                raise ValueError("The source ZIP contains an unreviewed symbolic link.")
    return checked_source_links(item, links)


def inspect_corresponding_sources(tar, acquired, package_metadata, staging, builder):
    records = []
    for source in acquired["runtime_sources"]:
        label = source["base"]
        archive = Path(source["cache_path"])
        members = archive_members(tar, archive, builder, staging / (label + "-source-members.log"))
        recipes = [name for name in members if Path(name).name == "PKGBUILD"]
        if len(recipes) != 1:
            raise ValueError(f"The source archive has no unique PKGBUILD: {label}")
        recipe = archive_metadata(tar, archive, recipes[0], staging / (label + "-PKGBUILD.log"))
        recipe_sha256 = hashlib.sha256(recipe).hexdigest()
        source_info_names = [name for name in members if Path(name).name == ".SRCINFO"]
        source_info = None
        if len(source_info_names) == 1:
            source_info = fields_from_metadata(archive_metadata(tar, archive, source_info_names[0],
                                               staging / (label + "-SRCINFO.log")).decode("utf-8"))
        links = []
        for package in source["packages"]:
            if package in package_metadata:
                expected = package_metadata[package]["buildinfo"].get("pkgbuild_sha256sum")
                if expected and expected != [recipe_sha256]:
                    raise ValueError(f"The binary and source package recipes differ: {package}")
                links.append({"package": package, "pkgbuild_sha256sum": expected,
                              "recipe_hash_matched": expected == [recipe_sha256]})
        records.append({"base": label, "version": source["version"], "archive_sha256": source["sha256"],
                        "members": members, "pkgbuild_sha256": recipe_sha256, "binary_recipe_links": links,
                        "source_info": source_info,
                        "upstream_body_review": "pending_explicit_source_inventory_review"})
    write_json(staging / "corresponding-source-inspection.json", records)
    return records


def build_environment(prefix, install, staging):
    environment = os.environ.copy()
    for key in ["CC", "CXX", "CFLAGS", "CXXFLAGS", "CPPFLAGS", "LDFLAGS", "CPATH", "LIBRARY_PATH",
                "INCLUDE", "LIB", "PKG_CONFIG_PATH", "PKG_CONFIG_LIBDIR", "PYTHONPATH", "PYTHONHOME",
                "CMAKE_GENERATOR", "CMAKE_TOOLCHAIN_FILE", "MAKEFLAGS"]:
        environment.pop(key, None)
    system_root = Path(os.environ["SystemRoot"])
    environment["PATH"] = os.pathsep.join(str(path) for path in
                                         [install / "bin", install / "lib", prefix / "bin", system_root / "System32", system_root])
    temporary = staging / "tmp"
    temporary.mkdir(exist_ok=True)
    environment.update({"CC": str(prefix / "bin" / "gcc.exe"), "CXX": str(prefix / "bin" / "g++.exe"),
                        "CFLAGS": "-march=x86-64 -mtune=generic",
                        "CXXFLAGS": subprocess.list2cmdline(["-march=x86-64", "-mtune=generic", "-I" + str(install / "include")]),
                        "PKG_CONFIG": str(prefix / "bin" / "pkgconf.exe"),
                        "PKG_CONFIG_LIBDIR": os.pathsep.join(str(path) for path in
                                [install / "lib" / "pkgconfig", prefix / "lib" / "pkgconfig", prefix / "share" / "pkgconfig"]),
                        "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
                        "TEMP": str(temporary), "TMP": str(temporary), "TMPDIR": str(temporary),
                        "MAKEFLAGS": "-j1", "CMAKE_BUILD_PARALLEL_LEVEL": "1"})
    return environment


def verify_native_tools(prefix, environment, staging, builder):
    commands = {"gcc": ([prefix / "bin" / "gcc.exe", "--version"], r"\b16\.2\.0\b"),
                "g++": ([prefix / "bin" / "g++.exe", "--version"], r"\b16\.2\.0\b"),
                "ninja": ([prefix / "bin" / "ninja.exe", "--version"], r"^1\.13\.2$"),
                "pkgconf": ([prefix / "bin" / "pkgconf.exe", "--version"], r"^3\.0\.10$"),
                "python": ([prefix / "bin" / "python.exe", "--version"], r"\b3\.14\.10\b"),
                "meson": ([prefix / "bin" / "python.exe", "-B", "-m", "mesonbuild.mesonmain", "--version"], r"^1\.12\.1$")}
    values = {}
    for name, (command, pattern) in commands.items():
        output = run(command, staging / ("version-" + name + ".log"), environment).decode("utf-8").strip()
        if not re.search(pattern, output.splitlines()[0]):
            raise ValueError(f"The native tool version differs from its locked package: {name}: {output}")
        values[name] = {"output": output, "executable_sha256": builder.digest(command[0]), "command": [str(x) for x in command]}
    defaults = run([prefix / "bin" / "g++.exe", "-dM", "-E", "-x", "c++", "-"],
                   staging / "cxx-default-macros.log", environment, input_bytes=b"\n").decode("utf-8")
    values["g++"]["default_cplusplus"] = default_cpp_standard(defaults)
    pkgconf = prefix / "bin" / "pkgconf.exe"
    dependencies = {}
    for name in ["xapian-core", "icu-i18n", "icu-uc", "liblzma", "libzstd", "libmicrohttpd", "libcurl", "pugixml"]:
        version = run([pkgconf, "--modversion", name], staging / (name + "-version.log"), environment).decode("utf-8").strip()
        flags = run([pkgconf, "--cflags", "--libs", name], staging / (name + "-flags.log"), environment).decode("utf-8").strip()
        if name == "xapian-core" and version != "1.4.29":
            raise ValueError("The native prefix did not supply the approved Xapian 1.4.29.")
        dependencies[name] = {"version": version, "flags": flags}
    return values, dependencies


def default_cpp_standard(macros):
    match = re.search(r"^#define __cplusplus (\d+)L\r?$", macros, re.MULTILINE)
    if match is None:
        raise ValueError("The locked compiler did not report its default C++ standard.")
    return int(match.group(1))


def run_build(command, log, environment, cwd=None):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as output:
        result = subprocess.run([str(value) for value in command], stdout=output, stderr=subprocess.STDOUT,
                                env=environment, cwd=cwd,
                                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    if result.returncode:
        raise RuntimeError(f"Build command failed with exit {result.returncode}. See {log}")


def prepare_docopt(tar, sources, staging, builder, git):
    source = prepare_source(tar, sources["docopt-0.6.3"], staging, builder)
    overlay = prepare_source(tar, sources["docopt-meson-overlay"], staging, builder)
    patch = Path(sources["docopt-install-patch"]["cache_path"])
    identity = hashlib.sha256("".join(sources[key]["sha256"] for key in
                                       ["docopt-0.6.3", "docopt-meson-overlay", "docopt-install-patch"]).encode()).hexdigest()
    target = staging / "sources" / "docopt-prepared"
    receipt = staging / "docopt-prepared-extraction.json"
    if existing_tree(target, receipt, identity, builder):
        return target
    candidate = Path(tempfile.mkdtemp(dir=staging, prefix="docopt-prepared-"))
    shutil.copytree(source, candidate, dirs_exist_ok=True)
    shutil.copytree(overlay, candidate, dirs_exist_ok=True)
    run([git, "-C", candidate, "apply", "--check", patch], staging / "docopt-patch-check.log")
    run([git, "-C", candidate, "apply", patch], staging / "docopt-patch-apply.log")
    publish_extraction(candidate, target, receipt, identity, builder)
    return target


def prepare_libkiwix(tar, item, staging, builder, git):
    original = prepare_source(tar, item, staging, builder)
    if builder.digest(RESOURCE_COPY_PATCH) != RESOURCE_COPY_PATCH_SHA256:
        raise ValueError("The approved Windows resource-copy patch changed.")
    original_script = original / "scripts" / "kiwix-resources"
    before = builder.digest(original_script)
    if before != "ecd2faf60c67f558b8a4eaffc1720c4887269e2b3ae444044d64d7d8188a79db":
        raise ValueError("The resource generator differs from the reviewed fixed source.")
    if builder.digest(PATH_COUNTER_PATCH) != PATH_COUNTER_PATCH_SHA256:
        raise ValueError("The approved unused path-counter patch changed.")
    if builder.digest(NETWORK_COUNTER_PATCH) != NETWORK_COUNTER_PATCH_SHA256:
        raise ValueError("The approved unused network-counter patch changed.")
    if builder.digest(WINSOCK_LINK_PATCH) != WINSOCK_LINK_PATCH_SHA256:
        raise ValueError("The approved Windows Winsock link patch changed.")
    resource_identity = hashlib.sha256((item["sha256"] + RESOURCE_COPY_PATCH_SHA256).encode()).hexdigest()
    counter_identity = hashlib.sha256((item["sha256"] + RESOURCE_COPY_PATCH_SHA256 + PATH_COUNTER_PATCH_SHA256).encode()).hexdigest()
    network_identity = hashlib.sha256((item["sha256"] + RESOURCE_COPY_PATCH_SHA256 + PATH_COUNTER_PATCH_SHA256
                                       + NETWORK_COUNTER_PATCH_SHA256).encode()).hexdigest()
    identity = hashlib.sha256((item["sha256"] + RESOURCE_COPY_PATCH_SHA256 + PATH_COUNTER_PATCH_SHA256
                               + NETWORK_COUNTER_PATCH_SHA256 + WINSOCK_LINK_PATCH_SHA256).encode()).hexdigest()
    target = staging / "sources" / "libkiwix-windows"
    receipt = staging / "libkiwix-windows-source.json"
    upgrading = False
    pending = receipt.with_suffix(receipt.suffix + ".counter-pending")
    if receipt.exists():
        previous = json.loads(receipt.read_text(encoding="utf-8"))
        if previous["identity"] in {resource_identity, counter_identity, network_identity}:
            if pending.exists():
                candidate_receipt = json.loads(pending.read_text(encoding="utf-8"))
                if candidate_receipt.get("identity") != identity:
                    raise ValueError("The pending approved source-patch identity changed.")
                actual = tree_record(target, builder)
                if actual == candidate_receipt["files"]:
                    pending.replace(receipt)
                    return target
                old_files = {item["path"]: item for item in previous["files"]}
                new_files = {item["path"]: item for item in candidate_receipt["files"]}
                if (set(old_files) != set(new_files) or {item["path"] for item in actual} != set(old_files)
                        or any(item not in (old_files[item["path"]], new_files[item["path"]]) for item in actual)):
                    raise ValueError("An interrupted source patch has an unapproved intermediate file.")
            else:
                existing_tree(target, receipt, previous["identity"], builder)
            upgrading = True
        elif existing_tree(target, receipt, identity, builder):
            return target
    candidate = Path(tempfile.mkdtemp(dir=staging, prefix="libkiwix-windows-"))
    shutil.copytree(original, candidate, dirs_exist_ok=True)
    run([git, "-C", candidate, "apply", "--check", RESOURCE_COPY_PATCH], staging / "resource-copy-patch-check.log")
    run([git, "-C", candidate, "apply", RESOURCE_COPY_PATCH], staging / "resource-copy-patch-apply.log")
    cpp = candidate / "src" / "tools" / "pathTools.cpp"
    cpp_before = builder.digest(cpp)
    if cpp_before != "e37bb33214ce6a5ace93e4e751eb2649ec02c3d3cb70ae174dfe883e1cfd1fba":
        raise ValueError("The path normalization source differs from the approved fixed source.")
    run([git, "-C", candidate, "apply", "--check", PATH_COUNTER_PATCH], staging / "path-counter-patch-check.log")
    run([git, "-C", candidate, "apply", PATH_COUNTER_PATCH], staging / "path-counter-patch-apply.log")
    network = candidate / "src" / "tools" / "networkTools.cpp"
    network_before = builder.digest(network)
    if network_before != "18d04afd052e59224cdcb47d0823ac4ef3dbe4250857724ce36328b2e393c96e":
        raise ValueError("The Windows network source differs from the approved fixed source.")
    run([git, "-C", candidate, "apply", "--check", NETWORK_COUNTER_PATCH], staging / "network-counter-patch-check.log")
    run([git, "-C", candidate, "apply", NETWORK_COUNTER_PATCH], staging / "network-counter-patch-apply.log")
    meson_file = candidate / "meson.build"
    meson_before = builder.digest(meson_file)
    if meson_before != "3c50e6e81d01d9a72dd436132d1a157eef4fddc8e3f223859478313df9ccc109":
        raise ValueError("The Windows Meson library list differs from the approved fixed source.")
    run([git, "-C", candidate, "apply", "--check", WINSOCK_LINK_PATCH], staging / "winsock-link-patch-check.log")
    run([git, "-C", candidate, "apply", WINSOCK_LINK_PATCH], staging / "winsock-link-patch-apply.log")
    extra = {"original_commit": "30adab733771835f25697e4f2ea18dc2eec4e92d",
                        "original_archive_sha256": item["sha256"], "patch": RESOURCE_COPY_PATCH.name,
                        "patch_sha256": RESOURCE_COPY_PATCH_SHA256, "original_script_sha256": before,
                        "applied_script_sha256": builder.digest(candidate / "scripts" / "kiwix-resources"),
                        "patch_order": [RESOURCE_COPY_PATCH.name, PATH_COUNTER_PATCH.name, NETWORK_COUNTER_PATCH.name,
                                        WINSOCK_LINK_PATCH.name],
                        "counter_patch": {"patch": PATH_COUNTER_PATCH.name, "sha256": PATH_COUNTER_PATCH_SHA256,
                                          "applied_date": "2026-11-10", "source_before_sha256": cpp_before,
                                          "source_after_sha256": builder.digest(cpp)},
                        "network_counter_patch": {"patch": NETWORK_COUNTER_PATCH.name,
                                                  "sha256": NETWORK_COUNTER_PATCH_SHA256, "applied_date": "2026-11-10",
                                                  "source_before_sha256": network_before,
                                                  "source_after_sha256": builder.digest(network)},
                        "winsock_link_patch": {"patch": WINSOCK_LINK_PATCH.name, "sha256": WINSOCK_LINK_PATCH_SHA256,
                                               "applied_date": "2026-11-10", "source_before_sha256": meson_before,
                                               "source_after_sha256": builder.digest(meson_file)}}
    if upgrading:
        previous_bytes = receipt.read_bytes()
        history_names = {resource_identity: "libkiwix-resourcecopy-only-source.json",
                         counter_identity: "libkiwix-resourcecopy-and-path-counter-source.json",
                         network_identity: "libkiwix-before-winsock-link-source.json"}
        preserved = staging / history_names[previous["identity"]]
        if preserved.exists() and preserved.read_bytes() != previous_bytes:
            raise ValueError("The preserved resource-copy-only source receipt changed.")
        preserved.write_bytes(previous_bytes)
        value = {"identity": identity, "files": tree_record(candidate, builder), **extra}
        write_json(pending, value)
        for patched, original_sha in [(cpp, cpp_before), (network, network_before), (meson_file, meson_before)]:
            destination = target / patched.relative_to(candidate)
            after_sha = builder.digest(patched)
            if builder.digest(destination) == after_sha:
                continue
            replacement = staging / (patched.name + ".approved-patch.pending")
            builder.atomic_copy(patched, replacement, after_sha, patched.stat().st_size)
            if builder.digest(destination) != original_sha:
                raise ValueError("A source changed before its approved atomic replacement.")
            replacement.replace(destination)
        if tree_record(target, builder) != value["files"]:
            raise ValueError("The source preparation changed beyond the approved counter patches.")
        pending.replace(receipt)
    else:
        publish_extraction(candidate, target, receipt, identity, builder, extra)
    return target


def verify_resource_copies(source, build, staging, builder):
    records = []
    transformed = []
    for name in (source / "static" / "resources_list.txt").read_text(encoding="utf-8").splitlines():
        name = name.strip()
        original = source / "static" / builder.safe_path(name)
        payload = original.read_bytes()
        try:
            requires_preprocessing = "KIWIXCACHEID" in payload.decode("utf-8")
        except UnicodeDecodeError:
            requires_preprocessing = False
        if requires_preprocessing:
            transformed.append(name)
            continue
        output = build / "static" / builder.safe_path(name)
        sha256 = hashlib.sha256(payload).hexdigest()
        if not builder.verify(output, sha256, len(payload)):
            raise ValueError(f"A Windows copied resource differs from its source: {name}")
        records.append({"path": name, "bytes": len(payload), "sha256": sha256})
    record = {"validation": "passed", "copied_resources": records,
              "text_preprocessing_resources": transformed, "copy_branch": "shutil.copyfile"}
    write_json(staging / "resource-copy-byte-verification.json", record)
    return record


def audit_subprojects(source_roots, plan, staging, builder):
    audit = plan["meson_subproject_audit"]
    files = [path for root in source_roots.values() for path in root.rglob("meson.build")]
    calls = [str(path) for path in files if re.search(r"\bsubproject\s*\(", path.read_text(encoding="utf-8"))]
    if len(files) != audit["meson_build_files"] or calls:
        raise ValueError("The source Meson subproject audit differs from the reviewed fixed inputs.")
    for item in audit["wraps"]:
        path = source_roots[item["project"]] / builder.safe_path(item["file"])
        if not builder.verify(path, item["sha256"], item["bytes"]):
            raise ValueError(f"An upstream wrap differs from the reviewed input: {path}")
    write_json(staging / "meson-subproject-audit.json", audit)


def meson_build(source, name, target, options, prefix, install, staging, environment, configure_only=False):
    build = staging / "build" / name
    link_map = staging / "linkmaps" / (name + ".map")
    link_map.parent.mkdir(exist_ok=True)
    link_flags = [argument.strip('"') for argument in shlex.split(environment["CXXFLAGS"], posix=False)]
    map_only_option = "-Dcpp_link_args=-Wl,-Map=" + link_map.as_posix()
    map_option = "-Dcpp_link_args=" + json.dumps([*link_flags, "-Wl,-Map=" + link_map.as_posix()])
    python = prefix / "bin" / "python.exe"
    meson = [python, "-B", "-m", "mesonbuild.mesonmain"]
    command = [*meson, "setup", build, source, "--buildtype=release", "--wrap-mode=nofallback",
               "--prefix=" + str(install), "--libdir=lib", "-Ddefault_library=shared", map_option, *options]
    recorded_environment = {key: environment[key] for key in
                            ["CC", "CXX", "CFLAGS", "CXXFLAGS", "PKG_CONFIG", "PKG_CONFIG_LIBDIR", "PATH",
                             "MAKEFLAGS", "CMAKE_BUILD_PARALLEL_LEVEL", "PYTHONNOUSERSITE",
                             "PYTHONDONTWRITEBYTECODE", "PYTHONUTF8"]}
    identity = {"command": [str(value) for value in command], "target": target, "environment": recorded_environment}
    marker = staging / (name + "-build-command.json")
    if marker.exists():
        previous = json.loads(marker.read_text(encoding="utf-8"))
        legacy = dict(identity, command=[str(value) for value in command if value != map_option])
        map_only_legacy = dict(identity, command=[map_only_option if value == map_option else str(value) for value in command])
        if previous != identity:
            if previous not in (legacy, map_only_legacy):
                raise ValueError(f"The existing build command changed. Preserve it and choose fresh staging: {build}")
            original = marker.read_bytes()
            history = marker.with_name(name + "-before-linkmap-" + hashlib.sha256(original).hexdigest()[:16] + ".json")
            if history.exists() and history.read_bytes() != original:
                raise ValueError("The preserved original build command changed.")
            history.write_bytes(original)
            log = staging / (name + "-linkmap-reconfigure.log")
            if log.exists():
                preserved_log = log.with_name(name + "-before-reconfigure-" + hashlib.sha256(original).hexdigest()[:16] + ".log")
                if preserved_log.exists() and preserved_log.read_bytes() != log.read_bytes():
                    raise ValueError("The preserved linker-map configure log changed.")
                shutil.copyfile(log, preserved_log)
            run_build([*command, "--reconfigure"], staging / (name + "-linkmap-reconfigure.log"), environment)
    write_json(marker, identity)
    if not (build / "meson-private" / "coredata.dat").exists():
        run_build(command, staging / (name + "-configure.log"), environment)
    compiler_entries = json.loads((build / "compile_commands.json").read_text(encoding="utf-8"))
    language_options = compiler_standards(compiler_entries)
    write_json(staging / (name + "-compiler-options.json"),
               {"compile_commands_sha256": hashlib.sha256((build / "compile_commands.json").read_bytes()).hexdigest(),
                "explicit_standards": language_options, "commands": compiler_entries})
    if configure_only:
        return {"source": str(source), "build": str(build), "configured": True}
    if name == "libkiwix-windows":
        run_build([*meson, "compile", "-C", build, "--jobs", "1", "preprocessed_resource_files"],
                  staging / "resource-copy-preprocess.log", environment)
        verify_resource_copies(source, build, staging, builder_module())
    run_build([*meson, "compile", "-C", build, "--jobs", "1", target], staging / (name + "-build.log"), environment)
    if not link_map.is_file() or not link_map.stat().st_size:
        raise ValueError(f"The requested native target produced no linker map: {target}")
    targets = json.loads(run([*meson, "introspect", "--targets", build], staging / (name + "-targets.log"), environment))
    matches = [item for item in targets if item["name"] == target]
    if len(matches) != 1:
        raise ValueError(f"Meson did not describe exactly one requested target: {target}")
    files = [Path(value) for value in matches[0]["filename"] if Path(value).suffix.lower() in {".dll", ".exe"}]
    if len(files) != 1 or not files[0].is_file():
        raise ValueError(f"Meson produced an unexpected target layout: {target}")
    if target != "kiwix-serve":
        run_build([*meson, "install", "-C", build, "--no-rebuild"], staging / (name + "-install.log"), environment)
    return {"source": str(source), "build": str(build), "target": target, "file": str(files[0]),
            "link_map": str(link_map),
            "configure_command": identity["command"], "build_environment": recorded_environment}


def compiler_standards(entries):
    standards = set()
    for entry in entries:
        arguments = entry.get("arguments") or shlex.split(entry["command"], posix=False)
        for argument in arguments:
            flag = argument.strip('"')
            if flag.startswith("-std="):
                standards.add(flag.removeprefix("-std="))
    return sorted(standards)


def recursive_imports(executable, prefix, install, staging, environment, builder):
    pending = [executable]
    files = {}
    graph = {}
    directories = [install / "bin", install / "lib", prefix / "bin"]
    available = {}
    for directory in directories:
        for path in directory.glob("*.dll"):
            name = path.name.casefold()
            if name in available and builder.digest(path) != builder.digest(available[name]):
                raise ValueError(f"Different native DLLs share one filename: {name}")
            available[name] = path
    while pending:
        path = Path(pending.pop())
        name = path.name.casefold()
        if name in files:
            continue
        output = run([prefix / "bin" / "objdump.exe", "-p", path], staging / (name + "-pe-imports.log"), environment).decode("utf-8")
        if "pei-x86-64" not in output:
            raise ValueError(f"The produced native file is not a Windows x64 PE: {path}")
        imports = sorted(set(re.findall(r"DLL Name:\s+(\S+)", output)))
        files[name] = path
        graph[name] = imports
        for dependency in imports:
            lowered = dependency.casefold()
            if lowered in SYSTEM_DLLS or lowered.startswith(("api-ms-win-", "ext-ms-win-")):
                continue
            if lowered not in available:
                raise ValueError(f"A non-system DLL is missing from the native prefix: {dependency}")
            pending.append(available[lowered])
    write_json(staging / "recursive-pe-imports.json", graph)
    return files, graph


def linker_input_packages(projects, prefix, install, owners, staging, builder):
    package_names = set()
    records = []
    owner_lookup = {name.casefold(): names for name, names in owners.items()}
    prefix = prefix.resolve()
    install = install.resolve()
    for project in projects:
        build = Path(project["build"]).resolve()
        link_map = Path(project["link_map"])
        inputs = []
        generated = []
        pe_name = re.sub(r"[^A-Za-z0-9_]", "_", Path(project["file"]).name)
        for value in sorted(set(re.findall(r"^LOAD (.+)$", link_map.read_text(encoding="utf-8"), re.MULTILINE))):
            value = value.strip()
            if value == "dll stuff" or re.fullmatch(re.escape(pe_name) + r"_(?:e?rtr)[0-9]{6}\.o", value):
                generated.append(value)
                continue
            path = Path(value)
            if not path.is_absolute():
                path = build / path
            path = path.resolve()
            if not path.is_file():
                raise ValueError(f"A recorded linker input is unavailable: {path}")
            names = []
            if path.is_relative_to(prefix):
                relative = "ucrt64/" + path.relative_to(prefix).as_posix()
                names = owner_lookup.get(relative.casefold(), [])
                if not names:
                    raise ValueError(f"A native linker input has no locked package owner: {relative}")
                package_names.update(names)
            elif not path.is_relative_to(build) and not path.is_relative_to(install):
                raise ValueError(f"A linker input is outside the private build prefixes: {path}")
            inputs.append({"path": str(path), "packages": names, "sha256": builder.digest(path),
                           "bytes": path.stat().st_size})
        if not inputs:
            raise ValueError(f"A linker map describes no loaded inputs: {link_map}")
        records.append({"project": project["target"], "link_map": str(link_map),
                        "link_map_sha256": builder.digest(link_map), "inputs": inputs,
                        "GNU_PE_linker_generated_inputs": generated})
    write_json(staging / "linker-input-packages.json", records)
    return package_names, records


def compiler_input_packages(projects, prefix, owners, staging, environment):
    package_names = set()
    records = []
    prefix = prefix.resolve()
    owner_lookup = {name.casefold(): names for name, names in owners.items()}
    for project in projects:
        build = Path(project["build"]).resolve()
        log = staging / (build.name + "-actual-header-dependencies.log")
        output = run([prefix / "bin" / "ninja.exe", "-C", build, "-t", "deps"], log, environment).decode("utf-8")
        inputs = []
        for value in sorted(set(re.findall(r"^    (.+)$", output, re.MULTILINE))):
            path = Path(value.strip())
            if not path.is_absolute():
                path = build / path
            path = path.resolve()
            if path.is_relative_to(prefix):
                relative = "ucrt64/" + path.relative_to(prefix).as_posix()
                names = owner_lookup.get(relative.casefold(), [])
                if not names:
                    raise ValueError(f"An actual compiler dependency has no locked package owner: {relative}")
                package_names.update(names)
                inputs.append({"path": relative, "packages": names})
        if not inputs:
            raise ValueError(f"The built project describes no native header inputs: {build}")
        records.append({"project": project["target"], "dependency_log": log.name, "inputs": inputs})
    write_json(staging / "compiler-input-packages.json", records)
    return package_names, records


BUNDLED_CRT = ROOT / "config" / "kiwix-crt-headers-closure"
BUNDLED_WHITELIST = "76929559c8b148f6213910f7aca89f787e6f155312b665ed2322528dab8103e1"
STAGED_WHITELIST = "477b8716dd389d86353144567f4045dfd94bdcfbc60ff6b2a0fff1f963e31958"


def crt_headers_source_closure(packages, staging, builder):
    selected = [item for item in packages if item["base"] in {"mingw-w64-crt", "mingw-w64-headers"}]
    if not selected:
        return None, [], set()
    directory = STAGING_ROOT / "source-review" / "crt-headers-closure"
    expected_whitelist = STAGED_WHITELIST
    # Only a wholly absent legacy directory may use the separately hashed source kit.
    if not directory.exists() and not directory.is_symlink():
        directory = BUNDLED_CRT
        expected_whitelist = BUNDLED_WHITELIST
    if directory.resolve() != directory:
        raise ValueError("The CRT input directory contains a link.")
    mapping_file = directory / "mapping.json"
    whitelist_file = directory / "publication-whitelist.json"
    if (builder.digest(mapping_file) != "74f0f3f042c6886044084e97b112765ac4e53521ac1317067343ba2b73b0151c"
            or builder.digest(whitelist_file) != expected_whitelist):
        raise ValueError("The approved CRT/headers corresponding-source closure changed.")
    mapping = json.loads(mapping_file.read_text(encoding="utf-8"))
    records = {item["name"]: item for item in mapping["packages"]}
    for package in selected:
        record = records.get(package["name"])
        if (record is None or record["base"] != package["base"] or record["version"] != package["version"]
                or record["original_binary"]["sha256"] != package["sha256"]
                or not record["recipe_matches_signed_binary_BUILDINFO"]):
            raise ValueError("An actual CRT/headers package differs from the approved source closure.")
        buildinfo = staging / (package["name"] + "-buildinfo.raw")
        if builder.digest(buildinfo) != record["build_info"]["sha256"]:
            raise ValueError("The shared source recipe is bound to another package BUILDINFO.")
    files = []
    for item in json.loads(whitelist_file.read_text(encoding="utf-8"))["files"]:
        source = builder.output_path(directory, item["file"])
        target = builder.safe_path(item["target"]).as_posix()
        if not target.startswith("sources/msys2/crt-headers-closure/") or not builder.verify(source, item["sha256"], item["bytes"]):
            raise ValueError("An approved CRT/headers publication file changed.")
        files.append((source, target))
    return mapping, files, {(item["base"], item["version"]) for item in selected}


def publication_bindings(projects, packages, files, owners, prefix, upstream_sources, source_archives,
                         shared_sources, imports, linker_inputs, compiler_inputs, builder):
    published_sources = {item["id"]: {"path": item["published_path"], "sha256": item["sha256"]}
                         for item in upstream_sources}
    source_ids = {(item["base"], item["version"]): "msys2/" + item["base"] + "/" + item["version"]
                  for item in source_archives}
    for item in source_archives:
        published_sources[source_ids[(item["base"], item["version"])]] = {
            "path": item["published_path"], "signature_path": item["published_signature_path"], "sha256": item["sha256"]}
    for patch in [RESOURCE_COPY_PATCH, PATH_COUNTER_PATCH, NETWORK_COUNTER_PATCH, WINSOCK_LINK_PATCH]:
        published_sources[patch.name] = {"path": "build-scripts/patches/" + patch.name, "sha256": builder.digest(patch)}
    shared_recipes = {item["name"]: item for item in shared_sources["packages"]} if shared_sources else {}
    package_sources = {}
    for package in packages:
        key = (package["base"], package["version"])
        proof = []
        if package["name"] in shared_recipes:
            key = ("mingw-w64-winpthreads", "14.0.0.r598.ge3d18511f-1")
            proof.append("sources/msys2/crt-headers-closure/mapping.json")
        package["source_ids"] = [source_ids[key]]
        package["evidence_paths"] = ["build-records/msys2/" + package["name"] + "/" + name
                                     for name in [".PKGINFO", ".BUILDINFO"]] + proof
        package_sources[package["name"]] = package["source_ids"]
    project_inputs = {
        "docopt": ["docopt-0.6.3", "docopt-meson-overlay", "docopt-install-patch"],
        "zim": ["libzim-9.5.0"],
        "kiwix": ["libkiwix-14.2.0", "mustache-4.1", RESOURCE_COPY_PATCH.name,
                  PATH_COUNTER_PATCH.name, NETWORK_COUNTER_PATCH.name, WINSOCK_LINK_PATCH.name],
        "kiwix-serve": ["kiwix-tools-3.8.2"],
    }
    for project in projects:
        package_names = {name for record in [*linker_inputs, *compiler_inputs]
                         if record["project"] == project["target"] for item in record["inputs"] for name in item["packages"]}
        project["id"] = project["target"]
        project["native_package_names"] = sorted(package_names)
        project["source_ids"] = sorted(set(project_inputs[project["target"]]
                                             + [source for name in package_names for source in package_sources[name]]))
        name = Path(project["build"]).name
        project["evidence_paths"] = ["build-records/projects/" + name + suffix
                                     for suffix in ["-build-command.json", "-compiler-options.json", "-actual-header-dependencies.log"]]
        project["evidence_paths"].append("build-records/linkmaps/" + name + ".map")
    owner_lookup = {name.casefold(): names for name, names in owners.items()}
    bindings = []
    for name, path in files.items():
        sha256 = builder.digest(path)
        if path.is_relative_to(prefix):
            package_names = owner_lookup.get("ucrt64/" + path.relative_to(prefix).as_posix().casefold(), [])
            if not package_names:
                raise ValueError(f"A published native dependency has no package source owner: {path}")
            origin = {"kind": "package", "names": package_names}
            origins = sorted({source for package in package_names for source in package_sources[package]})
        else:
            matches = [project for project in projects
                       if Path(project["file"]).name.casefold() == path.name.casefold() and builder.digest(Path(project["file"])) == sha256]
            if len(matches) != 1:
                raise ValueError(f"A built runtime file has no unique actual project binding: {path}")
            origin = {"kind": "project", "id": matches[0]["id"]}
            origins = matches[0]["source_ids"]
        if any(source not in published_sources for source in origins):
            raise ValueError("A native runtime binding refers to an unpublished source.")
        bindings.append({"path": "runtimes/windows-x64-kiwix/" + path.name, "sha256": sha256,
                         "origin": origin, "source_ids": origins,
                         "dependency_files": ["runtimes/windows-x64-kiwix/" + files[item.casefold()].name
                                              for item in imports[name] if item.casefold() in files]})
    return published_sources, bindings


def resource_probe_expectations(cacheids, build, builder):
    expectations = {}
    for url, cacheid in cacheids.items():
        relative = url.split("?", 1)[0].removeprefix("/")
        path = build / "static" / builder.safe_path(relative)
        original = path.read_bytes()
        raw_sha1 = hashlib.sha1(original).hexdigest()
        if raw_sha1[:8] != cacheid:
            raise ValueError(f"A home cacheid differs from its actual preprocessed resource: {url}")
        embedded = original if path.suffix in {".ico", ".png", ".ttf"} else original.replace(b"\r\n", b"\n")
        expectations[url] = {"preprocessed_sha1": raw_sha1, "cacheid": cacheid,
                             "embedded_sha256": hashlib.sha256(embedded).hexdigest(), "embedded_bytes": len(embedded)}
    return expectations


def probe_http(runtime, staging, environment):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    library = staging / "probe-empty-library.xml"
    library.write_text('<?xml version="1.0" encoding="UTF-8"?><library version="20110515"></library>', encoding="utf-8")
    command = [runtime / "kiwix-serve.exe", "--address=127.0.0.1", "--port=" + str(port),
               "--threads=1", "--blockexternal", "--library", str(library)]
    with (staging / "published-http.log").open("wb") as log:
        process = subprocess.Popen([str(value) for value in command], stdout=log, stderr=subprocess.STDOUT,
                                   env=environment, cwd=runtime, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline = time.monotonic() + 120
            while True:
                if process.poll() is not None:
                    raise RuntimeError("The native server exited during HTTP readiness. See published-http.log")
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    connection.request("GET", "/", headers={"Accept-Encoding": "identity"})
                    response = connection.getresponse()
                    home = response.read(1024 * 1024)
                    if response.status == 200:
                        break
                except OSError:
                    pass
                finally:
                    connection.close()
                if time.monotonic() >= deadline:
                    raise TimeoutError("The native server did not become ready within 120 seconds.")
                time.sleep(0.1)
            cacheids = {"/" + path.removeprefix("./").lstrip("/"): revision
                        for path, revision in re.findall(
                            r'''(?:src|href)=["']((?:\./|/)?skin/[^"'?<>]+\?cacheid=([0-9a-f]{8}))["']''',
                            home.decode("utf-8"))}
            for expected_prefix in ["/skin/index.css?", "/skin/index.js?", "/skin/favicon/favicon-32x32.png?"]:
                if not any(path.startswith(expected_prefix) for path in cacheids):
                    raise ValueError(f"The native home has no expected cacheid resource: {expected_prefix}")
            resource_expectations = resource_probe_expectations(cacheids, staging / "build" / "libkiwix-windows", builder_module())
            powershell = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            command_text = ("Get-NetTCPConnection -State Listen -OwningProcess " + str(process.pid) +
                            " | Select-Object LocalAddress,LocalPort,OwningProcess | ConvertTo-Json -Compress")
            listeners = json.loads(run([powershell, "-NoProfile", "-Command", command_text],
                                      staging / "native-listeners.json", environment).decode("utf-8-sig"))
            if isinstance(listeners, dict):
                listeners = [listeners]
            if (not listeners or any(item["LocalAddress"] not in {"127.0.0.1", "::1"}
                                     or item["LocalPort"] != port for item in listeners)):
                raise ValueError("The native server opened an unexpected listening address.")
            module_command = ("@((Get-Process -Id " + str(process.pid) +
                              ").Modules | Select-Object ModuleName,FileName) | ConvertTo-Json -Compress")
            modules = json.loads(run([powershell, "-NoProfile", "-Command", module_command],
                                    staging / "native-modules.json", environment).decode("utf-8-sig"))
            if isinstance(modules, dict):
                modules = [modules]
            system_root = Path(os.environ["SystemRoot"]).resolve()
            for item in modules:
                path = Path(item["FileName"]).resolve()
                item["location"] = ("runtime" if path.is_relative_to(runtime.resolve()) else
                                    "windows" if path.is_relative_to(system_root) else "observed-external")
            requests = []
            expected_requests = [("/catalog/v2/entries?count=1", 200), ("/skin/index.css", 200),
                                 ("/skin/index.js", 200), ("/skin/favicon/favicon-32x32.png", 200),
                                 ("/skin/fonts/DMSans-Regular.ttf", 200), ("/%", 400), ("/%GG", 400)]
            expected_requests.extend((path, 200) for path in sorted(cacheids))
            for path, expected in expected_requests:
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                try:
                    connection.request("GET", path, headers={"Accept-Encoding": "identity"})
                    response = connection.getresponse()
                    body = response.read(1024 * 1024)
                    requests.append({"path": path, "status": response.status, "body_bytes": len(body),
                                     "content_type": response.getheader("Content-Type"),
                                     "sha256": hashlib.sha256(body).hexdigest()})
                    if response.status != expected:
                        raise ValueError(f"The native server returned {response.status} for {path}, expected {expected}.")
                    if path in resource_expectations and hashlib.sha256(body).hexdigest() != resource_expectations[path]["embedded_sha256"]:
                        raise ValueError(f"The native resource bytes differ from the actual embedded resource: {path}")
                finally:
                    connection.close()
            result = {"address": "127.0.0.1", "listeners": listeners, "modules": modules, "requests": requests,
                      "custom_resource_map": environment.get("KIWIX_SERVE_CUSTOMIZED_RESOURCES"),
                      "resource_path_overrides": [key for key in environment
                                                   if key.upper().startswith("RES_") and key.upper().endswith("_PATH")],
                      "home_sha256": hashlib.sha256(home).hexdigest(), "cacheid_resources": cacheids,
                      "request_accept_encoding": "identity",
                      "resource_generation_expectations": resource_expectations,
                      "empty_library_home": "passed", "ordinary_user_actual_zim": "pending_root_acceptance"}
            write_json(staging / "native-http-probe.json", result)
            return result
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def publish_candidate(acquired, projects, files, imports, owners, source_inspection,
                      prefix, destination, staging, tools, dependencies, builder):
    output_files = []
    package_names, linker_inputs = linker_input_packages(projects, prefix, staging / "install-prefix",
                                                        owners, staging, builder)
    header_packages, compiler_inputs = compiler_input_packages(projects, prefix, owners, staging,
                                                               build_environment(prefix, staging / "install-prefix", staging))
    package_names.update(header_packages)
    owner_lookup = {name.casefold(): names for name, names in owners.items()}

    def copy(source, relative, producer):
        source = Path(source)
        output = builder.output_path(destination, relative)
        sha256 = builder.digest(source)
        builder.atomic_copy(source, output, sha256, source.stat().st_size)
        output_files.append({"path": relative, "bytes": source.stat().st_size,
                             "sha256": sha256, "producer": producer})

    native_receipt = json.loads((staging / "toolchain-receipt.json").read_text(encoding="utf-8"))
    native_files = {item["path"].casefold(): item for item in native_receipt["files"]}
    for path in files.values():
        if path.is_relative_to(prefix):
            original = native_files.get("ucrt64/" + path.relative_to(prefix).as_posix().casefold())
            if original is None or not builder.verify(path, original["sha256"], original["bytes"]):
                raise ValueError("A published runtime DLL differs from its verified native package extraction.")
        copy(path, "runtimes/windows-x64-kiwix/" + path.name, "native-build-or-verified-ucrt64-package")
        if path.is_relative_to(prefix):
            names = owner_lookup.get("ucrt64/" + path.relative_to(prefix).as_posix().casefold(), [])
            if not names:
                raise ValueError(f"An actual native runtime DLL has no locked package owner: {path}")
            package_names.update(names)
    packages = [dict(item) for item in acquired["packages"] if item["name"] in package_names]
    required_sources = {(item["base"], item["version"]) for item in packages}
    shared_sources, shared_files, shared_keys = crt_headers_source_closure(packages, staging, builder)
    inspected = {(item["base"], item["version"]): item for item in source_inspection}
    for package in packages:
        key = (package["base"], package["version"])
        if key in shared_keys:
            continue
        recipe = inspected.get(key)
        metadata = fields_from_metadata((staging / (package["name"] + "-buildinfo.raw")).read_text(encoding="utf-8"))
        if recipe is None or metadata.get("pkgbuild_sha256sum") != [recipe["pkgbuild_sha256"]]:
            raise ValueError("An actual native linker/header/runtime package has another corresponding-source recipe.")
        package["pkgbuild_sha256"] = recipe["pkgbuild_sha256"]
    archive_sources = required_sources - shared_keys
    if shared_keys:
        archive_sources.add(("mingw-w64-winpthreads", "14.0.0.r598.ge3d18511f-1"))
    source_archives = [dict(item) for item in acquired["runtime_sources"]
                       if (item["base"], item["version"]) in archive_sources]
    if {(item["base"], item["version"]) for item in source_archives} != archive_sources:
        raise ValueError("An actual native dependency has no fixed corresponding-source candidate.")
    for source, target in shared_files:
        copy(source, target, "approved-independent-CRT-and-headers-recipes-with-shared-source")
    for item in source_archives:
        if not builder.verify(Path(item["cache_path"]), item["sha256"], item["bytes"]):
            raise ValueError("An acquired corresponding-source archive changed before publication.")
        filename = urlparse(item["source_url"]).path.rsplit("/", 1)[-1]
        item["published_path"] = "sources/msys2/" + filename
        item["published_signature_path"] = item["published_path"] + ".sig"
        copy(item["cache_path"], item["published_path"], item["source_url"])
        copy(item["signature_file"], item["published_signature_path"], "upstream-detached-signature")
    upstream_sources = []
    for item in acquired["upstream_sources"]:
        if not builder.verify(Path(item["cache_path"]), item["sha256"], item["bytes"]):
            raise ValueError("An acquired upstream build input changed before publication.")
        extension = ".patch" if item["id"].endswith("patch") else ".tar.gz"
        if item["id"] == "docopt-meson-overlay":
            extension = ".zip"
        relative = "sources/upstream/" + item["id"] + extension
        if item.get("role") == "build-recipe-license":
            relative = "licenses/build-recipes/" + item["file_name"]
        copy(item["cache_path"], relative, item["url"])
        upstream_sources.append({**item, "published_path": relative})
    print("Corresponding-source archive and upstream-input copying completed.", flush=True)
    for package in packages:
        for label, name in [("pkginfo", ".PKGINFO"), ("buildinfo", ".BUILDINFO")]:
            copy(staging / (package["name"] + "-" + label + ".raw"),
                 "build-records/msys2/" + package["name"] + "/" + name, "original-package-metadata")
    for name, names in owners.items():
        if name.startswith("ucrt64/share/licenses/") and package_names.intersection(names):
            source = staging / "toolchain" / builder.safe_path(name)
            if source.is_file():
                copy(source, "licenses/msys2/" + name.removeprefix("ucrt64/share/licenses/"), ",".join(names))
    source_roots = [Path(project["source"]) for project in projects]
    source_roots.append(staging / "sources" / "mustache-4.1")
    for source_root in source_roots:
        for source in sorted(source_root.iterdir()):
            if source.is_file() and source.name.upper().startswith(("COPYING", "LICENSE", "AUTHORS", "NOTICE")):
                copy(source, "licenses/upstream/" + source_root.name + "/" + source.name, "upstream-original")
    recipe = staging / "build-source"
    for source in sorted(recipe.rglob("*")):
        if source.is_file():
            copy(source, "build-scripts/" + source.relative_to(recipe).as_posix(), "KE-fixed-build-input")
    for source in [staging / "acquired-inputs.json", staging / "recursive-pe-imports.json", staging / "linker-input-packages.json",
                   staging / "compiler-input-packages.json",
                   staging / "corresponding-source-inspection.json", staging / "build-source-files.json"]:
        copy(source, "build-records/" + source.name, "KE-observed-build-record")
    verification = staging / "signature-verification"
    keyring = verification / "msys2.gpg"
    if not builder.verify(keyring, "1257d4ccc536c53333445a618039af4c3ea3f56b96601de9af89151ea529c19a", 54878):
        raise ValueError("The publication verification keyring differs from the admitted fixed keyring.")
    copy(keyring, "build-records/signatures/msys2.gpg", "official-fixed-public-keyring")
    asset_store = Path(acquired["packages"][0]["cache_path"]).parent
    revoked = asset_store / "62b67ba0217745c7df189092a70d6b7a5781577f6428a5391dccd897edb5756a.asset"
    if not builder.verify(revoked, "62b67ba0217745c7df189092a70d6b7a5781577f6428a5391dccd897edb5756a", 164):
        raise ValueError("The publication key revocation list differs from the admitted fixed input.")
    copy(revoked, "build-records/signatures/revoked.txt", "official-fixed-keyring-revocations")
    for source in [verification / "key-listing.log", verification / "repository-signature.log",
                   *verification.glob("*-certifications.log")]:
        copy(source, "build-records/signatures/" + source.name, "actual-GnuPG-key-and-signature-evidence")
    for package in packages:
        copy(package["signature_file"], "build-records/msys2/" + package["name"] + "/package.sig",
             "original-package-detached-signature")
    for source in [staging / "libkiwix-windows-source.json", staging / "resource-copy-byte-verification.json"]:
        if source.is_file():
            copy(source, "build-records/" + source.name, "approved-source-patch-and-byte-verification")
    for name in ["actual-native-tools.json", "windows-system-wldap32-proof.json", "windows-default-manifest-source-signature.json"]:
        source = staging / name
        if source.is_file():
            copy(source, "build-records/" + name, "actual-native-tool-or-Windows-system-component-evidence")
    native_recipe = staging / "build-source-native-link-snapshot"
    if native_recipe.is_dir():
        for source in sorted(native_recipe.rglob("*")):
            if source.is_file():
                copy(source, "build-records/native-maker/" + source.relative_to(native_recipe).as_posix(),
                     "exact-maker-snapshot-executed-for-native-build")
        copy(staging / "build-source-files-native-link-snapshot.json", "build-records/native-maker/source-files.json",
             "exact-native-maker-file-hashes")
    for project in projects:
        name = Path(project["build"]).name
        copy(project["link_map"], "build-records/linkmaps/" + name + ".map", "actual-GNU-ld-link-map")
        for suffix in ["configure.log", "build.log", "install.log", "compiler-options.json", "build-command.json",
                       "actual-header-dependencies.log"]:
            source = staging / (name + "-" + suffix)
            if source.is_file():
                copy(source, "build-records/projects/" + source.name, "actual-build-command-and-output")
    published_sources, binary_bindings = publication_bindings(
        projects, packages, files, owners, prefix, upstream_sources, source_archives, shared_sources, imports,
        linker_inputs, compiler_inputs, builder)
    published_paths = {item["path"] for item in output_files}
    if any(item["path"] not in published_paths for item in published_sources.values()):
        raise ValueError("The offline source index refers to an unpublished file.")
    source_review = None
    inventory_status = "pending_body_and_generated_input_review"
    review_root = STAGING_ROOT / "source-review"
    review_file = review_root / "source-body-manifest-summary.json"
    if review_file.exists():
        source_review = json.loads(review_file.read_text(encoding="utf-8"))
        reviewed = {(item["base"], item["version"]): item for item in source_review["candidate_sources"]}
        for item in source_archives:
            record = reviewed.get((item["base"], item["version"]))
            if record is None or record["archive_sha256"] != item["sha256"] or record["declared_input_inventory"] != "passed":
                raise ValueError("An actual published source archive has no matching fixed-input inventory review.")
        for relative in ["source-body-manifest-summary.json", "source-specific-review.json",
                         "winpthreads-vcs-20261110/verification.json", "verify-winpthreads-vcs.py"]:
            copy(review_root / relative, "build-records/source-review/" + relative, "actual-fixed-source-body-review")
        source = review_root / "windows-default-manifest" / "source-input-review.json"
        if source.exists():
            copy(source, "build-records/source-input-review/windows-default-manifest.json", "actual-embedded-manifest-generator-input-review")
        inventory_status = "declared_input_inventory_checked_final_license_coverage_pending"
    source_inspection = [dict(item, upstream_body_review=inventory_status) for item in source_inspection
                         if (item["base"], item["version"]) in archive_sources]
    runtime = destination / "runtimes" / "windows-x64-kiwix"
    smoke = os.environ.copy()
    system_root = Path(os.environ["SystemRoot"])
    smoke["PATH"] = os.pathsep.join(str(path) for path in [system_root / "System32", system_root])
    smoke.pop("MSYSTEM", None)
    for key in list(smoke):
        if key.upper() == "KIWIX_SERVE_CUSTOMIZED_RESOURCES" or (key.upper().startswith("RES_") and key.upper().endswith("_PATH")):
            smoke.pop(key)
    help_output = run([runtime / "kiwix-serve.exe", "--help"], staging / "published-help.log", smoke, runtime)
    version_output = run([runtime / "kiwix-serve.exe", "--version"], staging / "published-version.log", smoke, runtime)
    if b"--address" not in help_output or b"3.8.2" not in version_output:
        raise ValueError("The published server did not expose its expected version and address interface.")
    http_probe = probe_http(runtime, staging, smoke)
    value = {"schema": 1, "module": "kiwix-windows-x64-ucrt64", "version": "3.8.2", "status": "internal-candidate",
             "tools": tools, "native_dependencies": dependencies, "projects": projects,
             "actual_native_packages": packages, "recursive_imports": imports,
             "linker_inputs": linker_inputs,
             "compiler_inputs": compiler_inputs,
             "shared_crt_headers_sources": shared_sources, "upstream_source_archives": upstream_sources,
             "published_sources": published_sources, "binary_bindings": binary_bindings,
             "source_body_review": source_review,
             "source_archives": source_archives, "source_inspection": source_inspection, "http_probe": http_probe,
             "validation": {"restricted_path_help": "passed", "restricted_path_version": "passed",
                            "corresponding_source_inventory": inventory_status,
                            "actual_chinese_zim_http_and_search": "pending_root_integration",
                            "malformed_percent_http_400": "passed",
                            "ordinary_user_offline": "pending_root_acceptance"},
             "files": output_files}
    write_json(destination / "manifest.json", value)
    print("Prepared internal Kiwix candidate " + str(destination / "manifest.json"), flush=True)
    return value


def workspace_budget(plan, staging, destination):
    existing = 0
    workspace_root = STAGING_ROOT if staging.is_relative_to(STAGING_ROOT) else staging
    for root in [workspace_root, destination]:
        for path in root.rglob("*"):
            information = path.lstat()
            if stat.S_ISLNK(information.st_mode) or getattr(information, "st_file_attributes", 0) & 0x400:
                raise ValueError(f"The maker workspace contains a reparse point: {path}")
            if path.is_file():
                existing += information.st_size
    installed = sum(item["installed_bytes"] for item in plan["packages"])
    source_archives = sum(item["bytes"] for item in plan["runtime_sources"])
    forecast = existing + plan["declared_download_bytes"] + 2 * installed + source_archives + 2 * 1024 ** 3
    record = {"workspace_root": str(workspace_root), "existing_workspace_bytes": existing,
              "locked_input_bytes": plan["declared_download_bytes"],
              "native_prefix_and_partial_allowance": 2 * installed, "source_publication_allowance": source_archives,
              "build_allowance_bytes": 2 * 1024 ** 3, "forecast_peak_bytes": forecast, "limit_bytes": 8 * 1024 ** 3}
    write_json(staging / "workspace-budget.json", record)
    if forecast > record["limit_bytes"]:
        raise ValueError("The next job would exceed the approved 8 GiB maker budget. See workspace-budget.json")
    return record


def snapshot_recipe(inputs_path, plan, staging, builder):
    files = [
        (Path(__file__), "scripts/prepare-kiwix-ucrt64.py"),
        (ROOT / "prepare-ke.py", "prepare-ke.py"),
        (RESOURCE_COPY_PATCH, "patches/" + RESOURCE_COPY_PATCH.name),
        (PATH_COUNTER_PATCH, "patches/" + PATH_COUNTER_PATCH.name),
        (NETWORK_COUNTER_PATCH, "patches/" + NETWORK_COUNTER_PATCH.name),
        (WINSOCK_LINK_PATCH, "patches/" + WINSOCK_LINK_PATCH.name),
        (inputs_path, "config/kiwix-ucrt64-inputs.json"),
        (ROOT / "config" / "kiwix-ucrt64-key-admission.json", "config/kiwix-ucrt64-key-admission.json"),
        (ROOT / "docs" / "KIWIX_UCRT64_BUILD.md", "docs/KIWIX_UCRT64_BUILD.md"),
        (inputs_path.parent / plan["repository"]["snapshot_file"], "config/kiwix-ucrt64-repository.db"),
        (inputs_path.parent / plan["repository"]["signature_file"], "config/kiwix-ucrt64-repository.db.sig"),
    ]
    # Carry exact recipe inputs in the source kit, even on a machine with no old staging area.
    whitelist = BUNDLED_CRT / "publication-whitelist.json"
    if builder.digest(whitelist) != BUNDLED_WHITELIST:
        raise ValueError("Bundled CRT source whitelist changed.")
    relative_root = "config/kiwix-crt-headers-closure/"
    files.append((whitelist, relative_root + whitelist.name))
    license_file = BUNDLED_CRT / "MSYS2-MINGW-PACKAGES-LICENSE.txt"
    if not builder.verify(license_file, "e08ac31ef517ea449b7f402ab7940c750127c1de0566458d8e80635be9fa4055", 1490):
        raise ValueError("The bundled MinGW recipe license changed.")
    files.append((license_file, relative_root + license_file.name))
    for item in json.loads(whitelist.read_text(encoding="utf-8"))["files"]:
        source = builder.output_path(BUNDLED_CRT, item["file"])
        if not builder.verify(source, item["sha256"], item["bytes"]):
            raise ValueError("Bundled CRT source item changed.")
        files.append((source, relative_root + item["file"]))
    records = []
    for source, relative in files:
        sha256 = builder.digest(source)
        builder.atomic_copy(source, builder.output_path(staging / "build-source", relative), sha256, source.stat().st_size)
        records.append({"path": relative, "bytes": source.stat().st_size, "sha256": sha256})
    write_json(staging / "build-source-files.json", records)


def default_gpg_path():
    """Locate gpg.exe (with sibling gpgv.exe preferred) without hardcoding a drive letter or install prefix."""
    env_gpg = os.environ.get("KE_GPG", "").strip()
    if env_gpg:
        return Path(env_gpg)
    candidates = []
    for name in ("gpg.exe", "gpg"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    git_bin = shutil.which("git.exe") or shutil.which("git")
    if git_bin:
        git_path = Path(git_bin).resolve()
        for parent in git_path.parents:
            candidate = parent / "usr" / "bin" / "gpg.exe"
            if candidate.is_file():
                candidates.append(candidate)
    for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env_key, "").strip()
        if base:
            candidate = Path(base) / "Git" / "usr" / "bin" / "gpg.exe"
            if candidate.is_file():
                candidates.append(candidate)
    for cand in candidates:
        if cand.is_file() and cand.with_name("gpgv.exe" if cand.suffix.lower() == ".exe" else "gpgv").is_file():
            return cand
    if candidates:
        return candidates[0]
    return Path("gpg.exe")


def validate_gpg_tools(gpg_path):
    """Verify both gpg and its sibling gpgv binary exist before starting signature verification."""
    gpg_path = Path(gpg_path).absolute()
    gpgv_path = gpg_path.with_name("gpgv.exe" if gpg_path.suffix.lower() == ".exe" else "gpgv")
    if not gpg_path.is_file():
        raise RuntimeError(f"The maker needs GnuPG gpg executable (not found: {gpg_path}).")
    if not gpgv_path.is_file():
        raise RuntimeError(
            f"The maker needs sibling GnuPG verifier gpgv next to gpg (not found: {gpgv_path})."
        )
    return gpg_path, gpgv_path


def main():
    global STAGING_ROOT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, default=INPUTS)
    parser.add_argument("--destination", type=Path, default=WORK / "assets-derived/kiwix-ucrt64")
    parser.add_argument("--asset-store", type=Path, default=WORK / "assets")
    parser.add_argument("--staging", type=Path, default=STAGING_ROOT)
    parser.add_argument("--gpg", type=Path, default=default_gpg_path())
    parser.add_argument("--phase", choices=["acquire", "configure", "build"], default="build")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    plan = validated_inputs(args.inputs)
    summary = {"destination": str(args.destination), "staging": str(args.staging), "phase": args.phase,
               "native_packages": len(plan["packages"]) + 1, "runtime_source_candidates": len(plan["runtime_sources"]),
               "known_download_bytes": plan["declared_download_bytes"], "small_signatures_additional": True,
               "additional_workspace_budget_bytes": 8 * 1024 ** 3, "parallel_jobs": 1}
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    if args.plan:
        return
    if os.name != "nt":
        parser.error("The approved toolchain requires native Windows x64.")
    paths = [args.destination, args.asset_store, args.staging]
    if any(not path.is_absolute() or path == Path(path.anchor) or path.resolve() != path for path in paths):
        parser.error("Use dedicated absolute directories without links for binary inputs, staging, and output.")
    destination, asset_store, staging = [path.resolve() for path in paths]
    if any(path.is_relative_to(other) or other.is_relative_to(path)
           for index, path in enumerate([destination, asset_store, staging])
           for other in [destination, asset_store, staging][index + 1:]):
        parser.error("Cache, output, and staging directories must be independent.")
    if staging.drive.casefold() != asset_store.drive.casefold():
        parser.error("Keep staging and assets on the same volume for atomic source-cache moves.")
    if not staging.is_relative_to(STAGING_ROOT):
        STAGING_ROOT = staging
    builder = builder_module()
    for path in [destination, asset_store, staging]:
        builder.check_space(path, 8 * 1024 ** 3)
        path.mkdir(parents=True, exist_ok=True)
    tar = Path(os.environ["SystemRoot"]) / "System32" / "tar.exe"
    curl = shutil.which("curl.exe")
    git = shutil.which("git.exe")
    if not curl or not git or not tar.is_file():
        raise RuntimeError("The maker needs Windows bsdtar, curl, and the existing Git/GnuPG tools.")
    validate_gpg_tools(args.gpg)
    identity = hashlib.sha256(args.inputs.read_bytes()).hexdigest()
    with builder.prepare_locks(destination, asset_store, staging):
        marker = staging / "input-plan.json"
        if marker.exists() and json.loads(marker.read_text(encoding="utf-8")).get("sha256") != identity:
            raise ValueError("The staging input plan changed. Preserve it and select a fresh staging directory.")
        write_json(marker, {"sha256": identity, "inputs": plan})
        try:
            workspace_budget(plan, staging, destination)
            snapshot_recipe(args.inputs, plan, staging, builder)
            acquired = acquire(builder, plan, asset_store, staging, curl, args.gpg, args.inputs.parent)
            database = asset_store / (plan["repository"]["database_sha256"] + ".asset")
            verify_repository_packages(tar, database, plan, staging)
            if args.phase == "acquire":
                return
            prefix, owners, package_metadata = prepare_prefix(tar, acquired, staging, builder, identity)
            source_inspection = inspect_corresponding_sources(tar, acquired, package_metadata, staging, builder)
            install = staging / "install-prefix"
            install.mkdir(exist_ok=True)
            environment = build_environment(prefix, install, staging)
            tools, dependencies = verify_native_tools(prefix, environment, staging, builder)
            sources = {item["id"]: item for item in acquired["upstream_sources"]}
            docopt = prepare_docopt(tar, sources, staging, builder, git)
            mustache = prepare_source(tar, sources["mustache-4.1"], staging, builder)
            (install / "include").mkdir(exist_ok=True)
            shutil.copyfile(mustache / "mustache.hpp", install / "include" / "mustache.hpp")
            projects = []
            project_definitions = [
                ("docopt", docopt, "docopt", []),
                ("libzim", prepare_source(tar, sources["libzim-9.5.0"], staging, builder), "zim",
                 ["-Dstatic-linkage=false", "-Dwith_xapian=true", "-Dtests=false", "-Dexamples=false",
                  "-Dtest_data_dir=none", "-Ddoc=false", "-Dwerror=false"]),
                ("libkiwix-windows", prepare_libkiwix(tar, sources["libkiwix-14.2.0"], staging, builder, git), "kiwix",
                 ["-Dstatic-linkage=false", "-Ddoc=false"]),
                ("kiwix-tools", prepare_source(tar, sources["kiwix-tools-3.8.2"], staging, builder), "kiwix-serve",
                 ["-Dstatic-linkage=false", "-Ddoc=false"]),
            ]
            audit_subprojects({"libzim-9.5.0": project_definitions[1][1],
                               "libkiwix-14.2.0": project_definitions[2][1],
                               "kiwix-tools-3.8.2": project_definitions[3][1]}, plan, staging, builder)
            for name, source, target, options in project_definitions:
                projects.append(meson_build(source, name, target, options, prefix, install, staging, environment,
                                             configure_only=args.phase == "configure"))
                if args.phase == "configure":
                    print("Configured first project; dependent configuration follows its required library build.", flush=True)
                    return
            files, imports = recursive_imports(Path(projects[-1]["file"]), prefix, install, staging, environment, builder)
            publish_candidate(acquired, projects, files, imports, owners, source_inspection,
                              prefix, destination, staging, tools, dependencies, builder)
        except BaseException as error:
            record = staging / "first-error.json"
            if not record.exists():
                write_json(record, {"error_type": type(error).__name__, "message": str(error), "phase": args.phase,
                                    "input_plan_sha256": identity, "timestamp_epoch": int(time.time())})
            raise


if __name__ == "__main__":
    main()
