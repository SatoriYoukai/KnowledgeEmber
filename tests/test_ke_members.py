"""Synthetic local archives only. No runtime downloads or extraction."""

import gzip
from hashlib import sha256
import io
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    import ke_members as ke
finally:
    sys.path.pop(0)


def digest(data):
    return sha256(data).hexdigest()


class MemberTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="ke-members-")
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name).resolve() / "合成 包.bin"

    def build(self, kind, rows):
        if kind == "zip":
            with zipfile.ZipFile(self.path, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, data in rows:
                    if isinstance(data, int):
                        item = zipfile.ZipInfo(name)
                        item.external_attr = data
                        archive.writestr(item, b"")
                    else:
                        archive.writestr(name, data)
        else:
            with tarfile.open(self.path, "w:gz") as archive:
                for name, data in rows:
                    item = tarfile.TarInfo(name)
                    if isinstance(data, tuple):
                        item.type, item.linkname = data
                        archive.addfile(item)
                    else:
                        item.size = len(data)
                        archive.addfile(item, io.BytesIO(data))
        return self.pin(kind)

    def pin(self, kind):
        raw = self.path.read_bytes()
        return self.path, digest(raw), len(raw), kind

    def test_first_hit_preserves_names_and_only_emits_matches(self):
        data = bytes(range(256)) * 80
        name = "./package/资料/" + "a" * 120
        wanted = {digest(data): len(data), digest(b""): 0, digest(b"miss"): 4,
                  digest(b"other"): 4, digest(b"model"): ke.MAX_MEMBER + 1}
        for kind in ("zip", "tgz"):
            with self.subTest(kind=kind):
                directory = b"" if kind == "zip" else (tarfile.DIRTYPE, "")
                args = self.build(kind, [("package/", directory), ("wrong", b"same"),
                                         (name, data), ("copy", data), ("empty", b""), ("other", b"other")])
                expected = {digest(data): name, digest(b""): "empty"}
                self.assertEqual(ke.scan(*args, wanted), expected)
                events = []

                def emit(key, stream):
                    events.append((key, b"".join(iter(lambda: stream.read(991), b""))))

                with patch.object(ke, "CHUNK", 997):
                    self.assertEqual(ke.scan(*args, wanted, emit), expected)
                self.assertEqual(events, [(digest(data), data), (digest(b""), b"")])
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_archive_pin_before_parser_and_no_fallback(self):
        args = self.build("zip", [("a", b"A")])
        path, pin, size, _ = args
        with patch.object(ke, "_walk", side_effect=AssertionError("premature parse")):
            for bad in [(path, "0" * 64, size, "zip"), (path, pin, size + 1, "zip"),
                        (path, pin, False, "zip"), (path, pin, size, "tar")]:
                with self.assertRaises(ValueError):
                    ke.scan(*bad, {})
            for bad in [{pin.upper(): 1}, {"x": 1}, {pin: -1}, {pin: True}, []]:
                with self.assertRaises(ValueError):
                    ke.scan(*args, bad)
        with self.assertRaises(ValueError):
            ke.scan(path, pin, size, "tgz", {})

    def test_windows_stored_zip_and_reused_header(self):
        with zipfile.ZipFile(self.path, "w", zipfile.ZIP_STORED) as archive:
            for name in ("one", "two"):
                info = zipfile.ZipInfo("bin/" + name)
                info.create_system, info.external_attr = 0, 0x20
                archive.writestr(info, name.encode())
        received = []
        self.assertEqual(ke.scan(*self.pin("zip"), {digest(b"two"): 3},
                                 lambda _, reader: received.append(reader.read())),
                         {digest(b"two"): "bin/two"})
        self.assertEqual(received, [b"two"])
        raw = bytearray(self.path.read_bytes())
        offset = raw.rindex(b"PK\x01\x02") + 42
        raw[offset:offset + 4] = bytes(4)
        self.path.write_bytes(raw)
        with self.assertRaises(ValueError):
            ke.scan(*self.pin("zip"), {})

    def test_archive_hard_link_rejected(self):
        args = self.build("tgz", [("a", b"A")])
        try:
            os.link(self.path, self.path.with_suffix(".alias"))
        except OSError as error:
            self.skipTest(str(error))
        with self.assertRaises(ValueError):
            ke.scan(*args, {})

    def test_no_callback_if_later_entry_invalid(self):
        for kind, bad in (("zip", stat.S_IFLNK << 16), ("zip", 0x400),
                          ("zip", stat.S_IFIFO << 16), ("tgz", (tarfile.SYMTYPE, "a")),
                          ("tgz", (tarfile.LNKTYPE, "a")), ("tgz", (tarfile.FIFOTYPE, ""))):
            with self.subTest(kind=kind, entry=bad):
                args = self.build(kind, [("a", b"A"), ("b", bad)])
                emit = Mock()
                with self.assertRaises(ValueError):
                    ke.scan(*args, {digest(b"A"): 1}, emit)
                emit.assert_not_called()

    def test_name_aliases_rejected_but_name_never_becomes_a_path(self):
        for kind in ("zip", "tgz"):
            with self.subTest(kind=kind):
                args = self.build(kind, [("a/é", b"A"), ("./A/e\u0301", b"B")])
                with self.assertRaises(ValueError):
                    ke.scan(*args, {})
                args = self.build(kind, [("app/file", b"B"), ("app", b"A")])
                with self.assertRaises(ValueError):
                    ke.scan(*args, {})
                args = self.build(kind, [("../opaque", b"A")])
                self.assertEqual(ke.scan(*args, {digest(b"A"): 1}), {digest(b"A"): "../opaque"})
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_budget_checks_include_unwanted_files(self):
        for kind in ("zip", "tgz"):
            args = self.build(kind, [("a", b"ab"), ("b", b"xyz")])
            for limit, value in (("MAX_ARCHIVE", 1), ("MAX_MEMBER", 2), ("MAX_TOTAL", 4),
                                 ("MAX_MEMBERS", 1), ("MAX_DIRECTORY" if kind == "zip" else "MAX_TAR_METADATA", 1)):
                with self.subTest(kind=kind, limit=limit), patch.object(ke, limit, value):
                    with self.assertRaises(ValueError):
                        ke.scan(*args, {})

    def test_emit_must_finish_reading_and_exceptions_propagate(self):
        for kind in ("zip", "tgz"):
            args = self.build(kind, [("obj", b"data")])
            with self.assertRaises(ValueError):
                ke.scan(*args, {digest(b"data"): 4}, lambda _, stream: stream.read(1))
            with self.assertRaisesRegex(RuntimeError, "stop"):
                ke.scan(*args, {digest(b"data"): 4}, Mock(side_effect=RuntimeError("stop")))

    def test_same_length_replay_change_cannot_reach_consumer(self):
        args = self.build("zip", [("obj", b"good")])
        received = []

        def consume(_, reader):
            received.append(reader.read(1))

        # Simulate different bytes returned by the decompressor on pass two.
        with patch.object(zipfile.ZipFile, "open", side_effect=[io.BytesIO(b"good"), io.BytesIO(b"evil")]):
            with self.assertRaisesRegex(ValueError, "changed during replay"):
                ke.scan(*args, {digest(b"good"): 4}, consume)
        self.assertEqual(received, [])

    def test_tar_metadata_limits_and_sparse(self):
        for headers in ({"comment": "a" * 16384}, {"GNU.sparse.major": "1", "GNU.sparse.minor": "0"}):
            with tarfile.open(self.path, "w:gz") as archive:
                item = tarfile.TarInfo("obj")
                item.pax_headers = headers
                archive.addfile(item)
            with self.assertRaises(ValueError):
                ke.scan(*self.pin("tgz"), {})
        extension = tarfile.TarInfo("long")
        extension.type = tarfile.GNUTYPE_LONGNAME
        extension.size = 2
        self.path.write_bytes(gzip.compress((extension.tobuf() + b"x".ljust(512, b"\0")) * 5 + bytes(1024)))
        with self.assertRaisesRegex(ValueError, "Nested"):
            ke.scan(*self.pin("tgz"), {})

    def test_corrupt_member_or_container_cannot_emit(self):
        for kind in ("zip", "tgz"):
            self.build(kind, [("a", b"abc")])
            data = bytearray(self.path.read_bytes())
            if kind == "tgz":
                data[-8] ^= 1  # gzip CRC
            else:
                data[data.index(b"PK\x01\x02") + 16] ^= 1  # ZIP central directory CRC
            self.path.write_bytes(data)
            emit = Mock()
            with self.assertRaises(ValueError):
                ke.scan(*self.pin(kind), {digest(b"abc"): 3}, emit)
            emit.assert_not_called()

    def test_hidden_tar_payload_or_damaged_later_header_cannot_emit(self):
        self.build("tgz", [("a", b"abc"), ("b", b"def")])
        data = gzip.decompress(self.path.read_bytes())
        for offset in (1024, len(data) - 1):
            damaged = bytearray(data)
            damaged[offset] ^= 1
            self.path.write_bytes(gzip.compress(damaged))
            emit = Mock()
            with self.assertRaises(ValueError):
                ke.scan(*self.pin("tgz"), {digest(b"abc"): 3}, emit)
            emit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
