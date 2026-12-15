"""Optional offline XOR repair for a trusted ke-integrity-v1 inventory. Python 3.9+."""

import argparse
from bisect import bisect_right
from contextlib import ExitStack, closing
from hashlib import sha256
import importlib.util
from itertools import accumulate
import json
import os
from pathlib import Path
import struct
import sys
import tempfile


SPEC = importlib.util.spec_from_file_location("ke_integrity", Path(__file__).with_name("ke_integrity.py"))
ke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ke)

# Format v1. Each window contains its data block hashes, then one XOR block per group.
HEADER = struct.Struct("<8s32sQIII")
MAGIC = b"KEXOR1\r\n"
FAN_IN = 16
MAX_BLOCK = 256 * 1024
MAX_GROUPS = 40


def _ceil(a, b):
    return (a + b - 1) // b


def _layout(total):
    # Size blocks across the entire stream. Thousands of small files share the same blocks.
    # Give small sets a few independent groups once each block can cover at least 4 KiB.
    small_groups = min(4, total // (FAN_IN * 4096))
    slots = FAN_IN * max(1, small_groups, _ceil(total, FAN_IN * MAX_BLOCK))
    size = max(1, _ceil(total, slots))
    blocks = _ceil(total, size)
    groups = _ceil(blocks, FAN_IN)
    windows = _ceil(groups, MAX_GROUPS)
    minimum = groups // windows if windows else 0
    maximum = _ceil(groups, windows) if windows else 0
    index = HEADER.size + 32 * blocks
    return dict(format="ke-xor-v1", block_bytes=size, data_blocks=blocks, groups=groups,
                max_data_blocks_per_group=FAN_IN, windows=windows, min_window_groups=minimum,
                max_window_groups=maximum, index_bytes=index, xor_bytes=groups * size,
                parity_bytes=index + groups * size, recovery_output_bytes=total,
                guaranteed_run_bytes=(minimum - 1) * size + 1 if total else 0)


def _load(manifest, pin):
    entries, report = ke._load(manifest, pin)
    report.update(_layout(report["bytes"]))
    return entries, report


def plan(manifest, pin):
    _, report = _load(ke._checked(manifest), pin)
    return dict(report, ok=True)


def _windows(report):
    # Balance widths so the last window does not degenerate to a single group.
    remaining = report["data_blocks"]
    for i in range(report["windows"]):
        width = report["min_window_groups"] + (i < report["groups"] % report["windows"])
        count = min(remaining, width * FAN_IN)
        yield width, count
        remaining -= count


def _header(report):
    return HEADER.pack(MAGIC, bytes.fromhex(report["manifest_sha256"]), report["bytes"],
                       report["block_bytes"], FAN_IN, MAX_GROUPS)


def _check_parity(stream, report, parity_pin):
    digest = sha256()
    parity_pin = ke._hash(parity_pin)
    if os.fstat(stream.fileno()).st_size != report["parity_bytes"]:
        raise ValueError("Wrong parity file length.")
    header = stream.read(HEADER.size)
    if header != _header(report):
        raise ValueError("Parity header does not match this inventory and format.")
    digest.update(header)
    for data in iter(lambda: stream.read(MAX_BLOCK), b""):
        digest.update(data)
    if digest.hexdigest() != parity_pin:
        raise ValueError("Parity SHA-256 mismatch.")


def verify(manifest, parity, pin, parity_pin):
    manifest, parity = ke._checked(manifest), ke._checked(parity)
    ke._separate(manifest, parity)
    _, report = _load(manifest, pin)
    with parity.open("rb") as stream:
        _check_parity(stream, report, parity_pin)
    return dict(report, ok=True, scope="inventory-and-parity", parity_sha256=parity_pin.lower())


def _write(stream, data):
    if stream.write(data) != len(data):
        raise OSError("Incomplete write.")


def _output(stage, name):
    parent = stage
    for part in name.split("/")[:-1]:
        parent = parent / part
        try:
            parent.mkdir()
        except FileExistsError:
            ke._checked(parent, directory=True)
    # Patches may use a second handle while a large file is still being streamed.
    return ke._checked(stage / name, new=True).open("xb", buffering=0)


def _damaged_read(source, offset, size):
    if source is None:
        return b""
    try:
        if source.tell() != offset:
            source.seek(offset)
        return source.read(size)
    except OSError:
        return b""


def _blocks(root, entries, size, stage=None):
    """Stream in manifest order. Strict for sealing/readback, erasures only in recovery."""
    pending = bytearray()
    complete = True
    for entry in entries:
        name = entry["path"]
        with ExitStack() as stack:
            if stage is None:
                source = stack.enter_context(ke._checked(root / name).open("rb"))
                if os.fstat(source.fileno()).st_size != entry["bytes"]:
                    raise ValueError(f"File length mismatch: {name}")
                whole = sha256()
            else:
                source = ke._source(stack, root, entry)
                output = stack.enter_context(_output(stage, name))
            offset = 0
            for index, expected in enumerate(entry["chunks"]):
                end = min(offset + ke.CHUNK_BYTES, entry["bytes"])
                chunk = sha256()
                while offset < end:
                    count = min(size - len(pending), end - offset)
                    if stage is None:
                        data = source.read(count)
                        if len(data) != count:
                            raise ValueError(f"Short read: {name}")
                        chunk.update(data)
                        whole.update(data)
                    else:
                        data = _damaged_read(source, offset, count)
                        if len(data) != count:
                            complete = False
                            data = data.ljust(count, b"\0")
                        _write(output, data)
                    offset += count
                    pending.extend(data)
                    if len(pending) == size:
                        yield pending, complete
                        pending = bytearray()
                        complete = True
                if stage is None and chunk.hexdigest() != expected:
                    raise ValueError(f"Inventory chunk mismatch: {name}, chunk {index}")
            if stage is None:
                if source.read(1) or whole.hexdigest() != entry["sha256"]:
                    raise ValueError(f"Whole file SHA-256 mismatch: {name}")
            else:
                ke._write_sync(output)
    if pending:
        yield pending, complete


def _seal(output, root, entries, report):
    size = report["block_bytes"]
    digest = sha256()

    def emit(data):
        _write(output, data)
        digest.update(data)

    emit(_header(report))
    with closing(_blocks(root, entries, size)) as source:
        for width, count in _windows(report):
            groups = [0] * width
            for i in range(count):
                data, _ = next(source)
                emit(sha256(data).digest())
                # Little-endian conversion pads the final short block with zeros on the right.
                groups[i % width] ^= int.from_bytes(data, "little")
            for value in groups:
                emit(value.to_bytes(size, "little"))
        # Drain final file checks, including trailing empty files.
        if next(source, None) is not None:
            raise ValueError("Unexpected extra data block.")
    ke._write_sync(output)
    return digest.hexdigest()


def create(root, manifest, parity, pin):
    root = ke._checked(root, directory=True)
    manifest, parity = ke._checked(manifest), ke._checked(parity, new=True)
    ke._separate(root, manifest, parity)
    entries, report = _load(manifest, pin)
    with tempfile.TemporaryDirectory(dir=parity.parent, prefix=".ke-xor-seal-") as temp:
        pending = Path(temp) / "parity"
        with pending.open("xb") as output:
            parity_pin = _seal(output, root, entries, report)
        with ke._checked(pending).open("rb") as stream:
            _check_parity(stream, report, parity_pin)
        target = ke._checked(parity, new=True)
        if os.name == "nt":
            pending.rename(target)  # Windows rename fails if the target exists.
        else:
            os.link(pending, target)  # Publish without replacing an existing file.
    return dict(report, ok=True, parity_sha256=parity_pin)


def _patch(stage, entries, ends, offset, data):
    """One virtual block may cover parts of multiple files or skip empty files."""
    view = memoryview(data)
    while view:
        index = bisect_right(ends, offset)
        entry = entries[index]
        count = min(len(view), ends[index] - offset)
        with ke._checked(stage / entry["path"]).open("r+b") as stream:
            stream.seek(offset - (ends[index] - entry["bytes"]))
            _write(stream, view[:count])
            ke._write_sync(stream)
        offset += count
        view = view[count:]


def _repair(stream, root, entries, report, stage, parity_pin):
    # Bind the exact bytes consumed by recovery, even if the medium changes after preflight.
    digest = sha256()

    def read(count):
        data = stream.read(count)
        if len(data) != count:
            raise ValueError("Short parity read.")
        digest.update(data)
        return data

    stream.seek(0)
    if read(HEADER.size) != _header(report):
        raise ValueError("Parity header changed during recovery.")
    size = report["block_bytes"]
    ends = list(accumulate(entry["bytes"] for entry in entries))
    block = group = repaired = patched = 0
    with closing(_blocks(root, entries, size, stage)) as source:
        for width, count in _windows(report):
            groups = [0] * width
            bad = {}
            for i in range(count):
                data, complete = next(source)
                expected = read(32)
                slot = i % width
                if complete and sha256(data).digest() == expected:
                    groups[slot] ^= int.from_bytes(data, "little")
                elif slot in bad:
                    raise ValueError(f"Multiple damaged blocks in XOR group {group + slot}: "
                                     f"{bad[slot][0]} and {block}")
                else:
                    bad[slot] = (block, expected, len(data))
                block += 1
            for slot, value in enumerate(groups):
                parity = read(size)
                result = value ^ int.from_bytes(parity, "little")
                if slot in bad:
                    index, expected, length = bad[slot]
                    recovered = result.to_bytes(size, "little")
                    if any(recovered[length:]) or sha256(recovered[:length]).digest() != expected:
                        raise ValueError(f"Reconstructed block failed SHA-256: {index}")
                    _patch(stage, entries, ends, index * size, recovered[:length])
                    repaired += 1
                    patched += length
                elif result:
                    raise ValueError(f"Parity equation failed in XOR group {group + slot}")
            group += width
        if next(source, None) is not None or stream.read(1):
            raise ValueError("Unexpected trailing data.")
    if digest.hexdigest() != parity_pin.lower():
        raise ValueError("Parity SHA-256 changed during recovery.")
    report.update(repaired_blocks=repaired, reconstructed_bytes=patched)


def recover(root, manifest, parity, target, pin, parity_pin):
    root = ke._checked(root, directory=True)
    manifest, parity = ke._checked(manifest), ke._checked(parity)
    target = ke._checked(target, new=True)
    ke._separate(root, manifest, parity, target)
    entries, report = _load(manifest, pin)
    with parity.open("rb") as stream:
        _check_parity(stream, report, parity_pin)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".ke-xor-restore-") as temp:
            stage = Path(temp)
            _repair(stream, root, entries, report, stage, parity_pin)
            # Re-read every output, checking original 8 MiB and whole-file hashes, not just XOR.
            for _ in _blocks(stage, entries, report["block_bytes"]):
                pass
            stage.rename(ke._checked(target, new=True))
    return dict(report, ok=True, parity_sha256=parity_pin.lower())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
            ("plan", "Calculate space from the trusted inventory alone."),
            ("create", "Verify the release and write a new XOR file."),
            ("verify", "Verify the external inventory and XOR file only."),
            ("recover", "Rebuild into a new, independent directory.")):
        action = commands.add_parser(name, help=help_text)
        if name in ("create", "recover"):
            action.add_argument("root")
        action.add_argument("manifest")
        if name != "plan":
            action.add_argument("parity")
        if name == "recover":
            action.add_argument("target")
        action.add_argument("--sha256", dest="pin", required=True, help="Trusted inventory SHA-256.")
        if name in ("verify", "recover"):
            action.add_argument("--parity-sha256", dest="parity_pin", required=True,
                                help="Trusted SHA-256 of the complete XOR file.")
    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    try:
        result = {"plan": plan, "create": create, "verify": verify, "recover": recover}[command](**args)
    except (OSError, ValueError, RecursionError) as error:
        print(json.dumps({"ok": False, "error": str(error)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
