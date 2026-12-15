"""用已封存的 KE XOR 文件局部取回资料。Python 3.10+，离线使用。"""

import argparse
from bisect import bisect_right
from contextlib import closing
from hashlib import sha256
import importlib.util
from itertools import accumulate
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from typing import NamedTuple


def _sibling(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


p, s = _sibling("ke_parity"), _sibling("ke_salvage")
ke = p.ke


def _public(entry):
    if s.PRIVATE.intersection(ke._key(entry["path"]).split("/")):
        raise ValueError("拒绝读取私人或可变目录。")


def _select(manifest, pin, scope):
    entries, layout = p._load(manifest, pin)
    if scope == "core":
        selected = [i for i, e in enumerate(entries) if ke._key(e["path"]) in s.CORE]
        if len(selected) != len(s.CORE):
            raise ValueError("清单缺少 core/index.html 或 core/KE.txt。可改选一个文件。")
    elif scope.startswith("path:"):
        key = ke._key(scope[5:])
        selected = [i for i, e in enumerate(entries)
                    if (name := ke._key(e["path"])) == key or name.startswith(key + "/")]
        if not selected:
            raise ValueError("清单中没有匹配的文件或子目录。")
    else:
        raise ValueError("请使用 core 或 path:相对路径。")
    for i in selected:
        _public(entries[i])
    report = dict(scope=scope, selected_only=True, files=len(selected),
                  bytes=sum(entries[i]["bytes"] for i in selected), manifest_sha256=layout["manifest_sha256"],
                  parity_bytes=layout["parity_bytes"], block_bytes=layout["block_bytes"])
    return entries, layout, selected, report


def plan(manifest, pin, scope="core"):
    entries, _, selected, report = _select(ke._checked(manifest), pin, scope)
    return dict(report, action="plan", ok=True, output_verified=False, parity_verified=False,
                entries=[dict(path=entries[i]["path"], bytes=entries[i]["bytes"]) for i in selected])


class _Window(NamedTuple):
    first: int
    width: int
    count: int
    offset: int
    table_digest: bytes
    group_digests: bytes


class _DoubleDamage(ValueError):
    """An unreadable group may touch only a healthy edge of a damaged inventory chunk."""


class _Parity:
    """One sequential preflight. Retain one hash per table and parity group, not their data."""

    def __init__(self, stream, layout, pin):
        self.stream = stream
        self.size = layout["block_bytes"]
        self.total = layout["bytes"]
        self.read_bytes = 0
        self.starts, self.windows = [], []
        self.table_at, self.table = None, None
        pin = ke._hash(pin)
        self.stamp = self._stamp()
        if self.stamp[0] != layout["parity_bytes"]:
            raise ValueError("XOR 文件长度不符。")
        digest = sha256()

        def consume(length):
            data = self._read(length)
            digest.update(data)
            return sha256(data).digest()

        header = self._read(p.HEADER.size)
        if header != p._header(layout):
            raise ValueError("XOR 文件头与清单或格式不符。")
        digest.update(header)
        first = 0
        for width, count in p._windows(layout):
            offset = stream.tell()
            table = consume(32 * count)
            groups = b"".join(consume(self.size) for _ in range(width))
            self.starts.append(first)
            self.windows.append(_Window(first, width, count, offset, table, groups))
            first += count
        if stream.read(1) or digest.hexdigest() != pin:
            raise ValueError("XOR 文件 SHA-256 不符。")
        self.unchanged()

    def _stamp(self):
        st = os.fstat(self.stream.fileno())
        return st.st_size, st.st_mtime_ns, st.st_ctime_ns

    def unchanged(self):
        if self._stamp() != self.stamp:
            raise ValueError("操作期间 XOR 文件发生变化。")

    def _read(self, length):
        data = self.stream.read(length)
        self.read_bytes += len(data)
        if len(data) != length:
            raise ValueError("XOR 文件读取不完整。")
        return data

    def _again(self, offset, length, expected):
        self.stream.seek(offset)
        data = self._read(length)
        if sha256(data).digest() != expected:
            raise ValueError("重读的 XOR 数据与预检不符。")
        return data

    def _window(self, block):
        return self.windows[bisect_right(self.starts, block) - 1]

    def length(self, block):
        return min(self.size, self.total - block * self.size)

    def matches(self, block, data):
        w = self._window(block)
        if self.table_at != w.offset:
            self.table = self._again(w.offset, 32 * w.count, w.table_digest)
            self.table_at = w.offset
        pos = 32 * (block - w.first)
        return len(data) == self.length(block) and sha256(data).digest() == self.table[pos:pos + 32]

    def reconstruct(self, block, source):
        w = self._window(block)
        slot = (block - w.first) % w.width
        pos = w.offset + 32 * w.count + slot * self.size
        parity = self._again(pos, self.size, w.group_digests[32 * slot:32 * (slot + 1)])
        value = int.from_bytes(parity, "little")
        for peer in range(w.first + slot, w.first + w.count, w.width):
            if peer == block:
                continue
            data = source.read(peer * self.size, self.length(peer))
            if not self.matches(peer, data):
                raise _DoubleDamage(f"同组有多个受损或缺失的逻辑块 {block}、{peer}。")
            value ^= int.from_bytes(data, "little")
        data = value.to_bytes(self.size, "little")
        length = self.length(block)
        if any(data[length:]) or not self.matches(block, data[:length]):
            raise ValueError(f"重建的逻辑块 {block} 未通过补零或 SHA-256 检查。")
        return data[:length]


class _Source:
    """Read only requested virtual ranges, through one unbuffered, checked file at a time."""

    def __init__(self, root, entries, selected):
        self.root, self.entries = root, entries
        self.selected = set(selected)
        self.ends = list(accumulate(e["bytes"] for e in entries))
        self.current, self.stream = None, None
        self.read_bytes = self.unselected_bytes = 0

    def close(self):
        if self.stream is not None:
            self.stream.close()
        self.current, self.stream = None, None

    def file(self, i):
        if i != self.current:
            self.close()
            entry = self.entries[i]
            _public(entry)
            try:
                self.stream = ke._checked(self.root / entry["path"]).open("rb", buffering=0)
            except OSError:
                self.stream = None
            self.current = i
        return self.stream

    def start(self, i):
        return self.ends[i] - self.entries[i]["bytes"]

    def read(self, offset, length):
        if offset < 0 or offset + length > self.ends[-1]:
            raise ValueError("读取范围越过清单。")
        data = bytearray()
        while length:
            i = bisect_right(self.ends, offset)  # Skip zero-length entries at boundaries.
            count = min(length, self.ends[i] - offset)
            piece = p._damaged_read(self.file(i), offset - self.start(i), count)
            self.read_bytes += len(piece)
            if i not in self.selected:
                self.unselected_bytes += len(piece)
            data.extend(piece)
            if len(piece) != count:
                break
            offset += count
            length -= count
        return data


class _Repair:
    def __init__(self, source, parity):
        self.source, self.parity = source, parity
        self.cached, self.data = None, None
        self.blocks = self.patched = 0

    def _patch(self, chunk, block, start, stop):
        # A block may span consecutive selected files or chunks. Retain only the right edge.
        size = self.parity.size
        if block == self.cached:
            data = self.data
        else:
            data = self.parity.reconstruct(block, self.source)
            self.blocks += 1
            if block * size + len(data) > stop:
                self.cached, self.data = block, data
        left, right = max(start, block * size), min(stop, block * size + len(data))
        chunk[left - start:right - start] = data[left - block * size:right - block * size]
        self.patched += right - left

    def chunk(self, start, length, expected):
        data = self.source.read(start, length)
        got = len(data)
        if got == length and sha256(data).hexdigest() == expected:
            return data
        # A failed large read can mask healthy sectors. Retry only its missing slices.
        absent = self.source.stream is None
        data.extend(bytes(length - got))
        edges = []
        size, stop = self.parity.size, start + length
        for block in range(start // size, (stop - 1) // size + 1):
            base, count = block * size, self.parity.length(block)
            left, right = max(start, base), min(stop, base + count)
            lo, hi = left - start, right - start
            if block == self.cached:
                self._patch(data, block, start, stop)
                continue
            if hi > got:
                retry = b"" if absent else self.source.read(left, hi - lo)
                if len(retry) < hi - lo:
                    # Never pass a hole as known zero bytes, even if the final hash would match.
                    self._patch(data, block, start, stop)
                    continue
                data[lo:hi] = retry
            if hi - lo < count:
                edges.append(block)
            elif not self.parity.matches(block, memoryview(data)[lo:hi]):
                self._patch(data, block, start, stop)
        if sha256(data).hexdigest() == expected:
            return data
        # Only now can an edge need bytes beyond this chunk. A damaged neighbour
        # on one edge must not veto a successful repair on the other edge.
        failure = None
        for block in edges:
            base = block * size
            full = self.source.read(base, self.parity.length(block))
            if self.parity.matches(block, full):
                left, right = max(start, base), min(stop, base + len(full))
                data[left - start:right - start] = full[left - base:right - base]
            else:
                try:
                    self._patch(data, block, start, stop)
                except _DoubleDamage as error:
                    failure = error
                    continue
            if sha256(data).hexdigest() == expected:
                return data
        raise failure or ValueError(f"未能修复清单分块，逻辑起点为 {start}。")

    def write(self, stage, i):
        entry = self.source.entries[i]
        if not entry["bytes"] and not s._empty(self.source.file(i)):
            raise ValueError(f"未找到清单中的空文件 {entry['path']}")
        digest = sha256()
        start = self.source.start(i)
        with p._output(stage, entry["path"]) as output:
            for index, expected in enumerate(entry["chunks"]):
                offset = index * ke.CHUNK_BYTES
                length = min(ke.CHUNK_BYTES, entry["bytes"] - offset)
                data = self.chunk(start + offset, length, expected)
                p._write(output, data)
                digest.update(data)
                del data
            if digest.hexdigest() != entry["sha256"]:
                raise ValueError(f"整文件 SHA-256 不符 {entry['path']}")
            ke._write_sync(output)


def take(root, target, manifest, parity, pin, parity_pin, budget_bytes, scope="core"):
    manifest, parity = ke._checked(manifest), ke._checked(parity)
    root, target = ke._checked(root, directory=True), ke._checked(target, new=True)
    ke._separate(root, target, manifest, parity)
    entries, layout, selected, report = _select(manifest, pin, scope)
    if type(budget_bytes) is not int or budget_bytes < report["bytes"]:
        raise ValueError(f"请提供足够的整数预算，所选文件需要 {report['bytes']} 字节。")
    if shutil.disk_usage(target.parent).free < report["bytes"]:
        raise OSError("目标盘剩余空间不足。")
    with parity.open("rb", buffering=0) as stream:
        index = _Parity(stream, layout, parity_pin)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".ke-salvage-xor-") as temp:
            stage = Path(temp)
            with closing(_Source(root, entries, selected)) as source:
                repair = _Repair(source, index)
                for i in selected:
                    repair.write(stage, i)
            s._verify_stage(stage, [entries[i] for i in selected])
            index.unchanged()
            stage.rename(ke._checked(target, new=True))
    return dict(report, action="take", ok=True, output_verified=True, parity_verified=True,
                parity_sha256=parity_pin.lower(), parity_read_bytes=index.read_bytes,
                source_read_bytes=source.read_bytes, unselected_read_bytes=source.unselected_bytes,
                repaired_blocks=repair.blocks, reconstructed_bytes=repair.patched)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (("plan", "只读清单并列出空间需求。"), ("take", "先验完整 XOR，再局部取回。")):
        cmd = commands.add_parser(name, help=help_text, allow_abbrev=False)
        if name == "take":
            cmd.add_argument("root", help="受损 KE 根目录")
            cmd.add_argument("target", help="尚不存在的新目录")
        cmd.add_argument("manifest", help="原始分块清单")
        if name == "take":
            cmd.add_argument("parity", help="对应的 KE XOR 文件")
            cmd.add_argument("--parity-sha256", dest="parity_pin", required=True, help="独立保存的 XOR SHA-256")
            cmd.add_argument("--budget-bytes", required=True, type=int, help="允许写出的所选文件总字节数上限")
        cmd.add_argument("--sha256", dest="pin", required=True, help="独立保存的清单 SHA-256")
        cmd.add_argument("--scope", default="core", help="默认 core 只取两份小册，或指定 path:resources/manuals")
    args = vars(parser.parse_args(argv))
    action = args.pop("action")
    try:
        result = (plan if action == "plan" else take)(**args)
    except (OSError, ValueError, RecursionError) as error:
        print(json.dumps(dict(ok=False, error=str(error)), ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
