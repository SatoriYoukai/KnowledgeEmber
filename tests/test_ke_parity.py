"""Offline XOR checks with synthetic data and temporary local directories only."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import tracemalloc
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ke_parity.py"
SPEC = importlib.util.spec_from_file_location("ke_parity", SCRIPT)
p = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(p)
ke = p.ke


def flip(path, *offsets):
    with path.open("r+b") as file:
        for offset in offsets:
            file.seek(offset)
            value = file.read(1)[0]
            file.seek(offset)
            file.write(bytes([value ^ 0x5A]))


class ParityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ke-xor-test-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "资料 中文"
        self.root.mkdir()
        self.manifest = self.base / "blocks.json"
        self.parity = self.base / "offline.xor"
        self.target = self.base / "新副本"
        self.file = self.root / "内容.bin"

    def inventory(self):
        self.pin = ke.create(self.root, self.manifest, standalone=True)["manifest_sha256"]

    def seal(self, data=None):
        if data is not None:
            self.file.write_bytes(data)
        self.inventory()
        result = p.create(self.root, self.manifest, self.parity, self.pin)
        self.xpin = result["parity_sha256"]
        self.assertEqual(self.parity.stat().st_size, result["parity_bytes"])
        self.assertTrue(p.verify(self.manifest, self.parity, self.pin, self.xpin)["ok"])
        return result

    def recover(self, target=None):
        return p.recover(self.root, self.manifest, self.parity, target or self.target, self.pin, self.xpin)

    def assert_clean(self):
        self.assertTrue(ke.verify(self.target, self.manifest, self.pin)["ok"])
        self.assertFalse(list(self.base.glob(".ke-xor-*")))

    def test_plan_and_capacity_without_allocating_large_assets(self):
        for size in (0, 1, 17, 35000, 131071, 131072, 2**22, 2**22 + 1, 1_932_968_093,
                     76_976_557_017, 460_000_000_000):
            with self.subTest(size=size):
                report = p._layout(size)
                windows = list(p._windows(report))
                self.assertEqual(sum(w for w, _ in windows), report["groups"])
                self.assertEqual(sum(n for _, n in windows), report["data_blocks"])
                self.assertTrue(all(1 <= w <= 40 and 1 <= n <= w * 16 for w, n in windows))
                self.assertEqual(report["parity_bytes"], report["xor_bytes"] + 60 + 32 * report["data_blocks"])
                self.assertGreaterEqual(report["xor_bytes"] * 16, size)
                self.assertLessEqual(report["xor_bytes"] * 16, size + 16 * report["groups"])
                self.assertLessEqual(report["max_window_groups"] * report["block_bytes"], 10 * 1024**2)
                if size >= 131072:
                    self.assertGreaterEqual(report["guaranteed_run_bytes"], 4096)
                if size >= 1_000_000_000:
                    self.assertLess(report["parity_bytes"], size * 0.0627)
                    self.assertGreaterEqual(report["guaranteed_run_bytes"], ke.CHUNK_BYTES)
        self.file.write_bytes(b"data")
        self.inventory()
        self.file.unlink()
        self.assertEqual(p.plan(self.manifest, self.pin)["bytes"], 4)
        self.assertFalse(self.parity.exists())

    def test_packing_many_small_files_matches_one_continuous_stream(self):
        piece = bytes(range(256)) * 2 + b"!"
        for i in range(128):
            (self.root / f"{i:03}.txt").write_bytes(piece)
        result = self.seal()
        self.assertLess(result["parity_bytes"], result["bytes"] * 0.08)
        other = self.base / "single"
        other.mkdir()
        (other / "single.bin").write_bytes(piece * 128)
        manifest, parity = self.base / "single.json", self.base / "single.xor"
        pin = ke.create(other, manifest, standalone=True)["manifest_sha256"]
        single = p.create(other, manifest, parity, pin)
        self.assertEqual(single["parity_bytes"], result["parity_bytes"])
        self.assertEqual(parity.read_bytes()[p.HEADER.size:], self.parity.read_bytes()[p.HEADER.size:])
        with self.assertRaisesRegex(ValueError, "header"):
            p.verify(manifest, self.parity, pin, self.xpin)

    def test_known_xor_bytes_and_determinism(self):
        data = bytes(range(1, 33))
        result = self.seal(data)
        self.assertEqual(result["block_bytes"], 2)
        expected = bytearray(2)
        for i, byte in enumerate(data):
            expected[i % 2] ^= byte
        raw = self.parity.read_bytes()
        self.assertEqual(raw[:8], b"KEXOR1\r\n")
        self.assertEqual(raw[8:40], bytes.fromhex(self.pin))
        self.assertEqual(raw[60:92], sha256(data[:2]).digest())
        self.assertEqual(raw[-2:], expected)
        self.assertEqual(self.xpin, sha256(raw).hexdigest())
        another = p.create(self.root, self.manifest, self.base / "copy.xor", self.pin)
        self.assertEqual(another["parity_sha256"], self.xpin)

    def test_missing_files_and_damage_in_one_block_crossing_empty_file(self):
        for name, data in (("a", b"abc"), ("b", b""), ("c", b"defg"), ("d", b"X" * 1001), ("z", b"")):
            (self.root / name).write_bytes(data)
        for personal in ("logs", "work", "user"):
            folder = self.root / personal
            folder.mkdir()
            (folder / "private").write_bytes(b"private")
        result = self.seal()
        for name in ("a", "b", "c", "z"):
            (self.root / name).unlink()
        flip(self.root / "d", 0)
        (self.root / "untracked").write_bytes(b"private")
        report = self.recover()
        self.assertEqual(report["repaired_blocks"], 1)
        self.assertEqual(report["reconstructed_bytes"], result["block_bytes"])
        self.assertFalse((self.root / "a").exists())
        self.assertEqual({f.name for f in self.target.iterdir()}, set("abcdz"))
        self.assert_clean()

    def test_empty_only_inventory_and_trailing_junk(self):
        result = self.seal(b"")
        self.assertEqual(result["parity_bytes"], p.HEADER.size)
        self.file.write_bytes(b"unexpected extra bytes")
        self.assertEqual(self.recover()["repaired_blocks"], 0)
        self.assertEqual(self.file.read_bytes(), b"unexpected extra bytes")
        self.assert_clean()

    def test_truncated_short_tail(self):
        data = bytes(range(251)) * 81
        layout = self.seal(data)
        tail = len(data) % layout["block_bytes"]
        self.assertGreater(tail, 3)
        self.file.write_bytes(data[:-3])
        self.assertEqual(self.recover()["reconstructed_bytes"], tail)
        self.assertEqual(self.file.read_bytes(), data[:-3])
        self.assert_clean()

    def test_separate_groups_recover_but_same_group_fails(self):
        layout = self.seal(bytes(range(256)) * 1024)
        width, size = layout["min_window_groups"], layout["block_bytes"]
        self.assertGreater(width, 1)
        flip(self.file, 0, size - 1, size)
        self.assertEqual(self.recover()["repaired_blocks"], 2)
        self.assert_clean()
        flip(self.file, width * size)
        another = self.base / "cannot-recover"
        with self.assertRaisesRegex(ValueError, "Multiple damaged blocks in XOR group 0"):
            self.recover(another)
        self.assertFalse(another.exists())
        self.assertFalse(list(self.base.glob(".ke-xor-*")))

    def test_read_error_counts_as_erasure_even_for_zero_bytes(self):
        layout = self.seal(bytes(256 * 1024))
        size = layout["block_bytes"]
        with patch.object(p, "_damaged_read", return_value=b""):
            with self.assertRaisesRegex(ValueError, "Multiple damaged"):
                self.recover()
        self.assertFalse(self.target.exists())
        read = p._damaged_read

        def short(source, offset, count):
            return b"" if offset == size else read(source, offset, count)

        with patch.object(p, "_damaged_read", side_effect=short):
            self.assertEqual(self.recover()["repaired_blocks"], 1)
        self.assert_clean()

    def test_window_boundaries_patch_an_open_file_without_clobbering_later_data(self):
        with patch.object(p, "MAX_GROUPS", 3), patch.object(p, "MAX_BLOCK", 256):
            result = self.seal(bytes(range(256)) * 121)
            windows = list(p._windows(result))
            self.assertGreater(len(windows), 2)
            start = 0
            for width, count in windows:
                flip(self.file, start)
                start += count * result["block_bytes"]
            self.assertEqual(self.recover()["repaired_blocks"], len(windows))
            self.assert_clean()

    def test_actual_eight_mib_boundary_and_bounded_working_memory(self):
        piece = bytes(range(256)) * 256
        with self.file.open("wb") as out:
            for i in range(130):
                out.write(piece)
            out.write(b"tail")
        self.inventory()
        tracemalloc.start()
        try:
            result = p.create(self.root, self.manifest, self.parity, self.pin)
            self.xpin = result["parity_sha256"]
            flip(self.file, ke.CHUNK_BYTES - 1, ke.CHUNK_BYTES)
            report = self.recover()
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 6 * 1024**2)
        self.assertGreaterEqual(report["repaired_blocks"], 1)
        self.assert_clean()

    def test_untrusted_inventory_or_parity_aborts_before_copying(self):
        self.seal(b"known content")
        raw = self.parity.read_bytes()
        with patch.object(p, "_blocks", side_effect=AssertionError("payload access")):
            with self.assertRaisesRegex(ValueError, "Manifest SHA-256"):
                p.recover(self.root, self.manifest, self.parity, self.target, "a" * 64, self.xpin)
            with self.assertRaisesRegex(ValueError, "Parity SHA-256"):
                p.recover(self.root, self.manifest, self.parity, self.target, self.pin, "a" * 64)
            for damaged in (raw[:-1], raw + b"x", b"X" + raw[1:], raw[:-1] + bytes([raw[-1] ^ 1])):
                with self.subTest(length=len(damaged)), self.assertRaises(ValueError):
                    self.parity.write_bytes(damaged)
                    self.recover()
        self.assertFalse(self.target.exists())

    def test_even_a_rehashed_broken_parity_equation_fails(self):
        self.seal(b"1234567890" * 200)
        flip(self.parity, self.parity.stat().st_size - 1)
        self.xpin = sha256(self.parity.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "equation"):
            self.recover()
        flip(self.file, 0)
        with self.assertRaisesRegex(ValueError, "Reconstructed block"):
            self.recover()
        self.assertFalse(self.target.exists())

    def test_recheck_the_bytes_used_after_preflight(self):
        self.seal(bytes(range(256)) * 128)
        check = p._check_parity

        def replace_header(stream, report, pin):
            check(stream, report, pin)
            flip(self.parity, 0)

        with patch.object(p, "_check_parity", side_effect=replace_header):
            with self.assertRaisesRegex(ValueError, "changed during recovery"):
                self.recover()
        self.assertFalse(self.target.exists())

    def test_strict_readback_rejects_bad_patch_and_corrupt_source_at_sealing(self):
        self.seal(b"0123456789" * 100)
        flip(self.file, 0)
        with patch.object(p, "_patch", return_value=None):
            with self.assertRaisesRegex(ValueError, "chunk mismatch"):
                self.recover()
        self.assertFalse(self.target.exists())
        second = self.base / "second.xor"
        with self.assertRaisesRegex(ValueError, "chunk mismatch"):
            p.create(self.root, self.manifest, second, self.pin)
        flip(self.file, 0)
        doc = json.loads(self.manifest.read_bytes())
        doc["files"][0]["sha256"] = "0" * 64
        raw = json.dumps(doc).encode()
        self.manifest.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "Whole file"):
            p.create(self.root, self.manifest, second, sha256(raw).hexdigest())
        self.assertFalse(second.exists())
        self.assertFalse(list(self.base.glob(".ke-xor-*")))

    def test_existing_and_overlapping_outputs_are_never_replaced(self):
        self.seal(b"keep")
        with self.assertRaises(FileExistsError):
            p.create(self.root, self.manifest, self.parity, self.pin)
        self.target.mkdir()
        with self.assertRaises(FileExistsError):
            self.recover()
        with self.assertRaises(ValueError):
            self.recover(self.root / "nested")
        with self.assertRaises(ValueError):
            p.create(self.root, self.manifest, self.root / "new", self.pin)
        self.assertEqual(self.file.read_bytes(), b"keep")
        self.assertEqual(sha256(self.parity.read_bytes()).hexdigest(), self.xpin)

    def test_late_collision_preserves_the_other_output(self):
        self.seal(b"handbook")
        operation = p._repair

        def create_other(*args):
            operation(*args)
            self.target.mkdir()
            (self.target / "owner").write_bytes(b"other")

        with patch.object(p, "_repair", side_effect=create_other):
            with self.assertRaises(FileExistsError):
                self.recover()
        self.assertEqual((self.target / "owner").read_bytes(), b"other")
        self.assertFalse(list(self.base.glob(".ke-xor-*")))

    def test_refuse_links_in_sources_metadata_and_destination_ancestors(self):
        self.seal(b"data")
        alias = self.base / "alias"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.root), str(alias))
        else:
            alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "reparse"):
            self.recover(alias / "out")
        with self.assertRaisesRegex(ValueError, "reparse"):
            p.create(alias, self.manifest, self.base / "other.xor", self.pin)
        os.link(self.file, self.base / "linked")
        with self.assertRaisesRegex(ValueError, "Hard-linked"):
            self.recover()
        os.link(self.parity, self.base / "linked-parity")
        with self.assertRaisesRegex(ValueError, "Hard-linked"):
            self.recover()
        self.assertFalse(self.target.exists())

    def test_path_traversal_and_mutable_inventory_rejected(self):
        self.file.write_bytes(b"data")
        self.inventory()
        value = json.loads(self.manifest.read_bytes())
        for path in ("../unrelated", "user/private", "LogS/file", "work/memo", "/absolute", "CON"):
            value["files"][0]["path"] = path
            raw = json.dumps(value).encode()
            self.manifest.write_bytes(raw)
            with self.subTest(path=path), self.assertRaises(ValueError):
                p.create(self.root, self.manifest, self.parity, sha256(raw).hexdigest())
        self.assertFalse(self.parity.exists())

    def test_cli_order_and_exit_codes(self):
        def run(code, *args):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                status = p.main(list(map(str, args)))
            self.assertEqual(status, code, err.getvalue())
            return json.loads(out.getvalue() if code == 0 else err.getvalue())

        self.file.write_bytes(b"manual" * 128)
        self.inventory()
        pin = ["--sha256", self.pin]
        result = run(0, "plan", self.manifest, *pin)
        created = run(0, "create", self.root, self.manifest, self.parity, *pin)
        self.assertEqual(result["parity_bytes"], created["parity_bytes"])
        pins = [*pin, "--parity-sha256", created["parity_sha256"]]
        self.assertEqual(run(0, "verify", self.manifest, self.parity, *pins)["scope"], "inventory-and-parity")
        flip(self.file, 0)
        run(0, "recover", self.root, self.manifest, self.parity, self.target, *pins)
        self.assertFalse(run(2, "recover", self.root, self.manifest, self.parity, self.target, *pins)["ok"])
        self.assert_clean()


if __name__ == "__main__":
    unittest.main()
