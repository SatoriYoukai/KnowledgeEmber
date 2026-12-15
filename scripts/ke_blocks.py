"""Offline single-file block exchange for a trusted KE inventory. Python 3.10+."""

import argparse
from contextlib import contextmanager, nullcontext
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile


SPEC = importlib.util.spec_from_file_location("ke_integrity", Path(__file__).with_name("ke_integrity.py"))
ke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ke)

CHUNK_BYTES = 8 * 1024 * 1024
FORMAT = "ke-block-request-v1"
MAX_REQUEST = 1024 * 1024  # Covers even the 460 GB ceiling with all indexes listed.
PRIVATE = ke.MUTABLE | {".git", "__pycache__"}


def _size(entry, index):
    return min(CHUNK_BYTES, entry["bytes"] - index * CHUNK_BYTES)


def _entry(manifest, pin, path):
    # Verify the *entire* pinned inventory. The selector never becomes a file path.
    if ke.CHUNK_BYTES != CHUNK_BYTES:
        raise ValueError("需求单 v1 仅支持 8 MiB 分块。")
    entries, _ = ke._load(manifest, pin)
    key = ke._key(path)
    if PRIVATE.intersection(key.split("/")):
        raise ValueError("拒绝选择个人、工作或缓存目录。")
    entry = next((e for e in entries if ke._key(e["path"]) == key), None)
    if entry is None:
        raise ValueError("请指定清单中一件文件的完整相对路径。")
    chunks = entry["chunks"]
    if len(chunks) == 1 and chunks[0] != entry["sha256"]:
        raise ValueError("清单中单块文件的整件摘要与块摘要不符。")
    if chunks and entry["bytes"] % CHUNK_BYTES and chunks[-1] in chunks[:-1]:
        raise ValueError("清单将相同块摘要用于不同长度。")
    return entry


def _identity(entry):
    return {"format": FORMAT, "file_sha256": entry["sha256"],
            "file_bytes": entry["bytes"], "chunk_bytes": CHUNK_BYTES}


def _read_request(manifest, pin, path, request, request_pin):
    manifest, request = ke._checked(manifest), ke._checked(request)
    ke._separate(manifest, request)
    entry = _entry(manifest, pin, path)
    size = request.stat().st_size
    if not 0 < size <= MAX_REQUEST:
        raise ValueError("需求单为空或超过 1 MiB。")
    with request.open("rb") as stream:
        data = stream.read(size + 1)
    if len(data) != size:
        raise ValueError("需求单在读取时发生变化。")
    digest = sha256(data).hexdigest()
    if request_pin is not None and ke._hash(request_pin) != digest:
        raise ValueError("需求单 SHA-256 不符。")
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=ke._unique)
    except (ValueError, RecursionError):
        raise ValueError("需求单必须是无重复键的 UTF-8 JSON。") from None
    identity = _identity(entry)
    if (not isinstance(value, dict) or set(value) != (set(identity) | {"indexes"}) or
            any(type(value[k]) is not type(v) or value[k] != v for k, v in identity.items())):
        raise ValueError("需求单格式、整件摘要、大小或块长不符。")
    indexes = value["indexes"]
    count = len(entry["chunks"])
    if not isinstance(indexes, list) or len(indexes) > count:
        raise ValueError("需求单块号列表无效。")
    previous = -1
    for i in indexes:
        if type(i) is not int or not previous < i < count:
            raise ValueError("块号必须从 0 起算、严格递增且不越界。")
        previous = i
    return entry, indexes, digest


def load_request(manifest, pin, path, request, request_pin=None):
    """Return (authenticated file record, validated ascending zero-based indexes).

    manifest and request are local paths. request_pin, if supplied, pins the same
    bytes that were parsed. No payload is opened.
    """
    entry, indexes, _ = _read_request(manifest, pin, path, request, request_pin)
    return entry, indexes


def _groups(entry, indexes):
    groups = {}
    for index in indexes:
        groups.setdefault(entry["chunks"][index], []).append(index)
    return groups


def _summary(entry, indexes, digest):
    groups = _groups(entry, indexes)
    return dict(file_sha256=entry["sha256"], file_bytes=entry["bytes"], chunk_bytes=CHUNK_BYTES,
                request_sha256=digest, requested_chunks=len(indexes), unique_blocks=len(groups),
                transport_bytes=sum(_size(entry, positions[0]) for positions in groups.values()))


def inspect(manifest, pin, path, request, request_pin=None):
    entry, indexes, digest = _read_request(manifest, pin, path, request, request_pin)
    return dict(_summary(entry, indexes, digest), ok=True, action="inspect", indexes=indexes)


def _budget(target, amount, budget_bytes):
    if type(budget_bytes) is not int or budget_bytes < amount:
        raise ValueError(f"本次输出需要至少 {amount} 字节的整数预算。")
    if shutil.disk_usage(target.parent).free < amount:
        raise OSError(f"目标可用空间不足 {amount} 字节。")


def _write(stream, data):
    if stream.write(data) != len(data):
        raise OSError("写入不完整。")


@contextmanager
def _source(root, entry):
    # A missing file can be reconstructed from all blocks. Do not treat unsafe
    # paths, directories, or permission failures as missing payloads.
    try:
        source = ke._checked(root / entry["path"])
        stream = source.open("rb", buffering=0)
    except FileNotFoundError:
        yield None
        return
    with stream:
        yield stream


def _publish_request(target, data):
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".ke-request-") as temp:
        pending = Path(temp) / "request"
        with pending.open("xb") as stream:
            _write(stream, data)
            ke._write_sync(stream)
        with ke._checked(pending).open("rb") as stream:
            if stream.read(len(data) + 1) != data:
                raise ValueError("需求单写后复验失败。")
        output = ke._checked(target, new=True)
        if os.name == "nt":
            pending.rename(output)
        else:
            os.link(pending, output)


def scan(root, manifest, pin, path, request):
    root = ke._checked(root, directory=True)
    manifest, request = ke._checked(manifest), ke._checked(request, new=True)
    ke._separate(root, manifest, request)
    entry = _entry(manifest, pin, path)
    missing = []
    whole = sha256()
    with _source(root, entry) as stream:
        before = os.fstat(stream.fileno()) if stream is not None else None
        for i in range(len(entry["chunks"])):
            data = ke._try_block(stream, entry, i)
            if data is None:
                missing.append(i)
            elif not missing:
                whole.update(data)
            del data
        if before is not None:
            after = os.fstat(stream.fileno())
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError("源文件在扫描时发生变化，请停止写入后重试。")
    if not missing and whole.hexdigest() != entry["sha256"]:
        raise ValueError("逐块一致，但整件 SHA-256 不符。请复核清单。")
    payload = dict(_identity(entry), indexes=missing)
    raw = (json.dumps(payload, separators=(",", ":")) + "\n").encode("ascii")
    _budget(request, len(raw), MAX_REQUEST)
    _publish_request(request, raw)
    return dict(_summary(entry, missing, sha256(raw).hexdigest()), action="scan", ok=True,
                source_verified=before is not None and before.st_size == entry["bytes"] and not missing,
                request_bytes=len(raw))


def _folder_contents(folder, allowed):
    """Inspect a flat block directory without reading unrelated entries."""
    present = set()
    for item in ke._checked(folder, directory=True).iterdir():
        if item.name not in allowed or item.name in present:
            raise ValueError("块目录含多余文件、子目录或不规范的名称。")
        if ke._checked(item).stat().st_size != allowed[item.name]:
            raise ValueError("运输块长度不符。")
        present.add(item.name)
    return present


def _read_block(folder, name, size):
    with ke._checked(folder / name).open("rb") as stream:
        data = stream.read(size + 1)
    if len(data) != size or sha256(data).hexdigest() + ".block" != name:
        raise ValueError("运输块长度或 SHA-256 不符。")
    return data


def _send_blocks(stream, stage, entry, groups):
    expected = {}
    for digest, positions in groups.items():
        # If the same requested hash occurs twice, either requested copy is
        # sufficient. Never probe positions outside the approved request.
        for index in positions:
            data = ke._try_block(stream, entry, index)
            if data is not None:
                break
        else:
            raise ValueError(f"发送端无法提供所需的有效块，首个对应块号为 {positions[0]}。")
        name = digest + ".block"
        with ke._checked(stage / name, new=True).open("xb") as output:
            _write(output, data)
            ke._write_sync(output)
        expected[name] = _size(entry, positions[0])
        del data
    for name, length in expected.items():
        _read_block(stage, name, length)
    if _folder_contents(stage, expected) != set(expected):
        raise ValueError("暂存的运输块不完整。")


def send(root, manifest, request, target, pin, path, budget_bytes, request_pin=None):
    root = ke._checked(root, directory=True)
    manifest, request, target = ke._checked(manifest), ke._checked(request), ke._checked(target, new=True)
    ke._separate(root, manifest, request, target)
    entry, indexes, digest = _read_request(manifest, pin, path, request, request_pin)
    report = _summary(entry, indexes, digest)
    _budget(target, report["transport_bytes"], budget_bytes)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".ke-send-") as temp:
        stage = Path(temp)
        with (_source(root, entry) if indexes else nullcontext()) as stream:
            _send_blocks(stream, stage, entry, _groups(entry, indexes))
        stage.rename(ke._checked(target, new=True))
    return dict(report, action="send", ok=True, output_kind="blocks", output_verified=True)


def _restore_file(stream, entry, blocks, stage, available):
    target = stage
    for part in entry["path"].split("/")[:-1]:
        target = target / part
        target.mkdir()
    used = set()
    count = copied = 0
    whole = sha256()
    name = entry["path"]
    with ke._checked(stage / name, new=True).open("xb") as output:
        for i, digest in enumerate(entry["chunks"]):
            data = ke._try_block(stream, entry, i)
            if data is None:
                block = digest + ".block"
                if block not in available:
                    raise ValueError(f"运输目录缺少有效块，块号 {i}。")
                data = _read_block(blocks, block, _size(entry, i))
                used.add(block)
                copied += len(data)
                count += 1
            _write(output, data)
            whole.update(data)
            del data
        if used != available:
            raise ValueError("运输目录含本次不需要的块。请重新核对需求。")
        if whole.hexdigest() != entry["sha256"]:
            raise ValueError("重建内容的整件 SHA-256 不符。")
        ke._write_sync(output)
    # Reopen the actual output. Confirm its size, each block and the whole digest.
    if ke._check_file(stage, entry):
        raise ValueError("新文件的长度、分块或整件摘要复验失败。")
    parent = stage
    for part in name.split("/"):
        if [p.name for p in ke._checked(parent, directory=True).iterdir()] != [part]:
            raise ValueError("暂存目录包含所选文件以外的内容。")
        parent = parent / part
    return count, copied


def restore(root, manifest, blocks, target, pin, path, budget_bytes):
    root, blocks = ke._checked(root, directory=True), ke._checked(blocks, directory=True)
    manifest, target = ke._checked(manifest), ke._checked(target, new=True)
    ke._separate(root, manifest, blocks, target)
    entry = _entry(manifest, pin, path)
    _budget(target, entry["bytes"], budget_bytes)
    allowed = {h + ".block": _size(entry, i) for i, h in enumerate(entry["chunks"])}
    available = _folder_contents(blocks, allowed)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".ke-restore-") as temp:
        stage = Path(temp)
        with _source(root, entry) as stream:
            count, copied = _restore_file(stream, entry, blocks, stage, available)
        if _folder_contents(blocks, allowed) != available:
            raise ValueError("运输目录在恢复期间发生变化。")
        stage.rename(ke._checked(target, new=True))
    return dict(action="restore", ok=True, output_kind="single-file", output_verified=True,
                file_sha256=entry["sha256"],
                file_bytes=entry["bytes"], chunks_from_transport=count, bytes_from_transport=copied,
                unique_blocks=len(available), transport_bytes=sum(allowed[name] for name in available))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    actions = {"scan": scan, "inspect": inspect, "send": send, "restore": restore}
    for action, description in (("scan", "检查一件文件，生成不含路径的需求单。"),
                                ("inspect", "只核对清单和需求单，查看块号、摘要和发送字节数。"),
                                ("send", "只输出已核验的所需块，每个摘要一份。"),
                                ("restore", "在全新目录中重建所选文件，复读核对。")):
        cmd = commands.add_parser(action, help=description, allow_abbrev=False)
        if action != "inspect":
            cmd.add_argument("root", help="本地 KE 根目录")
        cmd.add_argument("manifest", help="独立保管的 ke-integrity-v1 分块清单")
        if action in {"send", "inspect"}:
            cmd.add_argument("request", help="待核对的需求单")
            cmd.add_argument("--request-sha256", dest="request_pin", help="已独立确认的需求单 SHA-256")
        if action == "restore":
            cmd.add_argument("blocks", help="只含所需原始块的运输目录")
        if action in {"send", "restore"}:
            cmd.add_argument("target", help="尚不存在的目标目录")
            cmd.add_argument("--budget-bytes", type=int, required=True, help="允许输出的最大字节数")
        if action == "scan":
            cmd.add_argument("--request", required=True, help="尚不存在的需求单文件")
        cmd.add_argument("--sha256", required=True, dest="pin", help="独立记录的分块清单 SHA-256")
        cmd.add_argument("--path", required=True, help="指定清单中单件文件的完整相对路径，使用 / 分隔")
    args = vars(parser.parse_args(argv))
    handler = actions[args.pop("action")]
    try:
        result = handler(**args)
    except (OSError, ValueError, RecursionError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=True), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
