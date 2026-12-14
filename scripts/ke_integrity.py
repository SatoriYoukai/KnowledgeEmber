"""Offline KE inventory, verification and two-copy recovery. Python 3.9+, stdlib only."""

import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import unicodedata


CHUNK_BYTES = 8 * 1024 * 1024
MAX_BYTES = 460_000_000_000
MAX_MANIFEST = 64 * 1024 * 1024
RELEASE = "release-manifest.json"
FORMAT = "ke-integrity-v1"
MUTABLE = {"user", "logs", "work", "user-data", "log", ".staging"}
RESERVED = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]", re.I)


def _part(name):
    if (not name or name.endswith((".", " ")) or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name)
            or RESERVED.fullmatch(name.split(".", 1)[0].rstrip(" "))):
        raise ValueError(f"Unsafe path component: {name!r}")
    name.encode("utf-8")  # Reject lone surrogate escapes in JSON paths.


def _key(name):
    if not isinstance(name, str):
        raise ValueError("Expected a relative path.")
    for part in name.split("/"):
        _part(part)
    return unicodedata.normalize("NFC", name).casefold()


def _inspect(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"Symlink or reparse point: {path}")
    if stat.S_ISREG(info.st_mode):
        if info.st_nlink > 1:
            raise ValueError(f"Hard-linked file: {path}")
    elif not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"Unsupported filesystem object: {path}")
    return info


def _checked(path, *, directory=False, new=False):
    """Check ancestors before resolving. Do not normalize away '..' or follow links."""
    path = Path(path)
    if path.drive and (not path.root or path.drive.startswith("\\")):
        raise ValueError("Use a local path, without a UNC or device prefix.")
    if not path.is_absolute():
        path = Path.cwd() / path
    here = Path(path.anchor)
    if path == here:
        raise ValueError("Use a dedicated directory, not the filesystem root.")
    for part in path.parts[1:]:
        _part(part)
        here = here / part
        try:
            info = _inspect(here)
        except FileNotFoundError:
            if new and here == path:
                return here.parent.resolve(strict=True) / part
            raise
        if here != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Expected a directory: {here}")
    if new:
        raise FileExistsError(f"Will not overwrite: {path}")
    if directory != stat.S_ISDIR(info.st_mode):
        raise ValueError(f"Unexpected file type: {path}")
    resolved = path.resolve(strict=True)
    if resolved != path:
        raise ValueError(f"Aliased path: {path}")
    return resolved


def _separate(*paths):
    for i, path in enumerate(paths):
        for other in paths[:i]:
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise ValueError(f"Paths must be independent: {path}, {other}")


def _hash(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-fA-F]{64}", value):
        raise ValueError("Invalid SHA-256.")
    return value.lower()


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Repeated JSON key: {key}")
        result[key] = value
    return result


def _read_json(path, pin):
    size = path.stat().st_size
    if size > MAX_MANIFEST:
        raise ValueError("Manifest exceeds the metadata limit.")
    with path.open("rb") as stream:
        data = stream.read(size + 1)
    if len(data) != size:
        raise ValueError("Manifest size changed during reading.")
    digest = sha256(data).hexdigest()
    if pin is not None and digest != _hash(pin):
        raise ValueError(f"Manifest SHA-256 mismatch: {path}")
    value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object.")
    return value, digest


def _records(records, *, release=False, mutable=()):
    if not isinstance(records, list) or not records:
        raise ValueError("No inventory files.")
    keys = set()
    total = 0
    for entry in records:
        if not isinstance(entry, dict):
            raise ValueError("Invalid file entry.")
        key = _key(entry.get("path"))
        if (key in keys or key.split("/")[0] in MUTABLE
                or any(key == m or key.startswith(m + "/") for m in mutable)):
            raise ValueError(f"Duplicate or mutable path: {key}")
        keys.add(key)
        size = entry.get("bytes")
        if type(size) is not int or size < 0 or total + size > MAX_BYTES:
            raise ValueError(f"Invalid size or payload over limit: {key}")
        total += size
        entry["sha256"] = _hash(entry.get("sha256"))
        if release:
            if entry.get("managed") is not True or key.split("/")[0] == RELEASE:
                raise ValueError(f"Not a managed payload: {key}")
        else:
            chunks = entry.get("chunks")
            if not isinstance(chunks, list) or len(chunks) != (size + CHUNK_BYTES - 1) // CHUNK_BYTES:
                raise ValueError(f"Invalid chunk count: {key}")
            entry["chunks"] = [_hash(h) for h in chunks]
            if size == 0 and entry["sha256"] != sha256(b"").hexdigest():
                raise ValueError(f"Invalid empty file: {key}")
    for key in keys:
        parent = key
        while "/" in parent:
            parent = parent.rsplit("/", 1)[0]
            if parent in keys:
                raise ValueError(f"File used as a directory: {parent}")
    return total


def _standalone(root, folder):
    for path in folder.iterdir():
        if folder == root and path.name.casefold() == RELEASE:
            raise ValueError("Standalone mode cannot bypass a KE release manifest.")
        if path.name.casefold() in MUTABLE | {".git", "__pycache__"}:
            continue
        _part(path.name)
        if stat.S_ISDIR(_inspect(path).st_mode):
            yield from _standalone(root, path)
        else:
            yield path.relative_to(root).as_posix()


def _inventory(root, standalone, release_pin):
    receipt = root / RELEASE
    if standalone:
        if release_pin is not None:
            raise ValueError("Standalone mode does not use a release SHA-256.")
        return {name: None for name in _standalone(root, root)}
    value, digest = _read_json(_checked(receipt), release_pin)
    if (type(value.get("schema")) is not int or value["schema"] != 1
            or value.get("generator") != "KE assemble-release"):
        raise ValueError("Unrecognized KE release manifest.")
    mutable = value.get("mutable_roots", [])
    if not isinstance(mutable, list):
        raise ValueError("Invalid mutable roots.")
    total = _records(value.get("files"), release=True, mutable={_key(m) for m in mutable})
    if type(value.get("payload_bytes")) is not int or total != value["payload_bytes"]:
        raise ValueError("Inconsistent KE payload size.")
    records = {r["path"]: (r["bytes"], r["sha256"]) for r in value["files"]}
    records[RELEASE] = (receipt.stat().st_size, digest)
    return records


def _write_sync(stream):
    stream.flush()
    os.fsync(stream.fileno())


def create(root, manifest, *, standalone=False, release_sha256=None):
    root = _checked(root, directory=True)
    manifest = _checked(manifest, new=True)
    _separate(root, manifest)
    expected = _inventory(root, standalone, release_sha256)
    files = []
    total = 0
    for name in sorted(expected, key=str.casefold):
        _key(name)
        path = _checked(root / name)
        size = path.stat().st_size
        total += size
        if total > MAX_BYTES:
            raise ValueError("Payload exceeds the KE size limit.")
        digest = sha256()
        chunks = []
        with path.open("rb") as stream:
            for data in iter(lambda: stream.read(CHUNK_BYTES), b""):
                digest.update(data)
                chunks.append(sha256(data).hexdigest())
            if stream.tell() != size:
                raise ValueError(f"File size changed while reading: {name}")
        if expected[name] is not None and (size, digest.hexdigest()) != expected[name]:
            raise ValueError(f"Release file failed verification: {name}")
        files.append({"path": name, "bytes": size, "sha256": digest.hexdigest(), "chunks": chunks})
    _records(files)
    value = {"format": FORMAT, "chunk_bytes": CHUNK_BYTES, "files": files}
    data = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(data) > MAX_MANIFEST:
        raise ValueError("Manifest exceeds the metadata limit.")
    with manifest.open("xb") as stream:
        stream.write(data)
        _write_sync(stream)
    pin = sha256(data).hexdigest()
    _read_json(_checked(manifest), pin)
    return {"ok": True, "files": len(files), "bytes": total, "manifest_sha256": pin}


def _load(manifest, pin):
    value, digest = _read_json(manifest, _hash(pin))
    if (value.get("format") != FORMAT or type(value.get("chunk_bytes")) is not int
            or value["chunk_bytes"] != CHUNK_BYTES):
        raise ValueError("Unsupported inventory format or chunk size.")
    total = _records(value.get("files"))
    return value["files"], {"files": len(value["files"]), "bytes": total, "manifest_sha256": digest}


def _block(stream, entry, index):
    offset = index * CHUNK_BYTES
    count = min(CHUNK_BYTES, entry["bytes"] - offset)
    stream.seek(offset)
    data = stream.read(count)
    if len(data) == count and sha256(data).hexdigest() == entry["chunks"][index]:
        return data
    return None


def _check_file(root, entry):
    name = entry["path"]
    problem = {"path": name}
    try:
        path = _checked(root / name)
        digest = sha256()
        with path.open("rb") as stream:
            actual = os.fstat(stream.fileno()).st_size
            if actual != entry["bytes"]:
                problem["actual_bytes"] = actual
            for i in range(len(entry["chunks"])):
                try:
                    data = _block(stream, entry, i)
                except OSError:
                    problem.setdefault("unreadable_chunks", []).append(i)
                    continue
                if data is None:
                    problem.setdefault("bad_chunks", []).append(i)
                else:
                    digest.update(data)
            if len(problem) == 1 and digest.hexdigest() != entry["sha256"]:
                problem["whole_hash_mismatch"] = True
    except FileNotFoundError:
        problem["missing"] = True
    except OSError as exc:
        problem["read_error"] = str(exc)
    return problem if len(problem) > 1 else None


def verify(root, manifest, pin):
    root, manifest = _checked(root, directory=True), _checked(manifest)
    _separate(root, manifest)
    files, report = _load(manifest, pin)
    errors = [issue for entry in files if (issue := _check_file(root, entry))]
    return dict(report, ok=not errors, errors=errors)


def _source(stack, root, entry):
    try:
        return stack.enter_context(_checked(root / entry["path"]).open("rb"))
    except OSError:
        return None


def _try_block(stream, entry, index):
    try:
        return _block(stream, entry, index) if stream is not None else None
    except OSError:
        return None


def _restore_file(root, second, stage, entry, report):
    name = entry["path"]
    target = stage / name
    parent = stage
    for part in name.split("/")[:-1]:
        parent = parent / part
        try:
            parent.mkdir()
        except FileExistsError:
            _checked(parent, directory=True)
    with ExitStack() as stack:
        first = _source(stack, root, entry)
        donor = None
        output = stack.enter_context(_checked(target, new=True).open("xb"))
        for i in range(len(entry["chunks"])):
            data = _try_block(first, entry, i)
            if data is None:
                if donor is None:
                    donor = _source(stack, second, entry)
                data = _try_block(donor, entry, i)
                if data is None:
                    raise ValueError(f"Neither copy has a valid block: {name}, chunk {i}")
                report["chunks_from_second"] += 1
                report["bytes_from_second"] += len(data)
            output.write(data)
        _write_sync(output)
    issue = _check_file(stage, entry)
    if issue:
        raise ValueError(f"Recovered file failed verification: {issue}")


def recover(root, second, target, manifest, pin):
    root = _checked(root, directory=True)
    second = _checked(second, directory=True)
    target = _checked(target, new=True)
    manifest = _checked(manifest)
    _separate(root, second, target, manifest)
    files, report = _load(manifest, pin)
    report.update(chunks_from_second=0, bytes_from_second=0)
    # Keep an incomplete tree away from the requested name, on the target filesystem.
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".ke-recovery-") as temporary:
        stage = Path(temporary)
        for entry in files:
            _restore_file(root, second, stage, entry, report)
        stage.rename(_checked(target, new=True))
    return dict(report, ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("create", help="Inventory a verified KE release.")
    build.add_argument("root")
    build.add_argument("manifest")
    options = build.add_mutually_exclusive_group()
    options.add_argument("--release-sha256", help="Known SHA-256 of release-manifest.json.")
    options.add_argument("--standalone", action="store_true", help="Explicitly index a curated non-release folder.")
    for name, description in (("verify", "Check inventoried files."), ("recover", "Recover to a fresh directory.")):
        command = commands.add_parser(name, help=description)
        command.add_argument("root")
        if name == "recover":
            command.add_argument("second")
            command.add_argument("target")
        command.add_argument("manifest")
        command.add_argument("--sha256", required=True, help="Trusted external SHA-256 of the integrity inventory.")
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            report = create(args.root, args.manifest, standalone=args.standalone, release_sha256=args.release_sha256)
        elif args.command == "verify":
            report = verify(args.root, args.manifest, args.sha256)
        else:
            report = recover(args.root, args.second, args.target, args.manifest, args.sha256)
    except (ValueError, OSError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
