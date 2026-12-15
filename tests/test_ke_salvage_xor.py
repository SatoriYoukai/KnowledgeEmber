"""Offline tests. All payloads, pins and damaged copies are synthetic."""

from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ke_salvage_xor.py"
SPEC = importlib.util.spec_from_file_location("ke_salvage_xor", SCRIPT)
x = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(x)
p, ke = x.p, x.ke


def flip(path, *offsets):
    with path.open("r+b") as stream:
        for offset in offsets:
            stream.seek(offset)
            value = stream.read(1)[0]
            stream.seek(offset)
            stream.write(bytes([value ^ 0x55]))


def pattern(length):
    return (bytes(range(251)) * (length // 251 + 1))[:length]


class SalvageXorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ke-sx-test-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root, self.target = self.base / "受损 副本", self.base / "新目录"
        self.root.mkdir()
        self.manifest, self.parity = self.base / "原清单.json", self.base / "原校验.xor"
        self.core = {"core/index.html": b"index", "core/KE.txt": b"text"}

    def put(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def seal(self, files):
        for name, data in files.items():
            self.put(name, data)
        self.pin = ke.create(self.root, self.manifest, standalone=True)["manifest_sha256"]
        self.layout = p.create(self.root, self.manifest, self.parity, self.pin)
        self.xpin = self.layout["parity_sha256"]
        self.size = self.layout["block_bytes"]

    def small_core(self, total=262144):
        # Both selected files lie inside logical block 3, sharing it with two neighbours.
        self.prefix = 3 * 4096 + 211
        self.large = self.root / "models/large.bin"
        self.seal({"a.bin": pattern(self.prefix), **self.core,
                   "models/large.bin": pattern(total - self.prefix - 9)})
        self.assertEqual(self.layout["min_window_groups"], 4)
        self.assertEqual(self.prefix // self.size, 3)

    def drop_core(self):
        for name in self.core:
            (self.root / name).unlink()

    def take(self, scope="core", budget=9, target=None):
        return x.take(self.root, target or self.target, self.manifest, self.parity,
                      self.pin, self.xpin, budget, scope)

    def output(self):
        return {path.relative_to(self.target).as_posix(): path.read_bytes()
                for path in self.target.rglob("*") if path.is_file()}

    def unpublished(self):
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.base.glob(".ke-salvage-xor-*")))

    def repin(self, meta):
        # Artificially trusted malformed input to exercise checks beyond external digests.
        raw = json.dumps(meta).encode()
        self.manifest.write_bytes(raw)
        self.pin = sha256(raw).hexdigest()
        with self.parity.open("r+b") as file:
            file.seek(8)
            file.write(bytes.fromhex(self.pin))
        self.xpin = sha256(self.parity.read_bytes()).hexdigest()

    def test_plan_only_needs_metadata_even_for_very_large_unselected_item(self):
        self.seal(self.core)
        doc = json.loads(self.manifest.read_bytes())
        n = 76_880_000_000
        doc["files"].append(dict(path="large", bytes=n, sha256="0" * 64,
                                 chunks=["0" * 64] * ((n + ke.CHUNK_BYTES - 1) // ke.CHUNK_BYTES)))
        self.repin(doc)
        self.parity.unlink()
        self.drop_core()
        plan = x.plan(self.manifest, self.pin)
        self.assertEqual((plan["files"], plan["bytes"]), (2, 9))
        self.assertEqual(plan["parity_bytes"], p._layout(n + 9)["parity_bytes"])
        self.assertFalse(plan["output_verified"] or plan["parity_verified"])
        self.assertEqual(plan["entries"], x.s.plan(self.manifest, self.pin)["entries"])
        self.unpublished()

    def test_healthy_reads_only_selected_files_even_with_unreadable_neighbours(self):
        self.small_core()
        (self.root / "a.bin").unlink()
        os.link(self.large, self.base / "unrelated-hardlink")
        self.put("core/KE.txt", b"text-unlisted-junk")
        self.put("core/private", b"personal")
        with patch.object(x._Parity, "_again", side_effect=AssertionError("No XOR lookup needed")):
            result = self.take()
        self.assertTrue(result["output_verified"] and result["selected_only"] and result["parity_verified"])
        self.assertEqual((result["source_read_bytes"], result["unselected_read_bytes"]), (9, 0))
        self.assertEqual(result["parity_read_bytes"], self.layout["parity_bytes"])
        self.assertEqual(result["repaired_blocks"], 0)
        self.assertEqual(self.output(), self.core)

    def test_shared_missing_core_reads_exactly_fifteen_peer_slices_and_writes_nine_bytes(self):
        self.small_core()
        self.drop_core()
        (self.root / "a.bin").unlink()
        for name in ("core/private", "user/diary", "logs/log", "work/draft", "models/unlisted"):
            self.put(name, b"secret")
        before = self.large.read_bytes()
        read, write = p._damaged_read, p._write
        spans, writes = [], []

        def allowed(stream, offset, count):
            if stream is not None:
                self.assertEqual(Path(stream.name), self.large)
                spans.append((offset, count))
            return read(stream, offset, count)

        def emit(stream, data):
            writes.append(len(data))
            return write(stream, data)

        with patch.object(p, "_damaged_read", side_effect=allowed), patch.object(p, "_write", side_effect=emit), \
                patch.object(x.shutil, "disk_usage") as space:
            space.return_value.free = 9
            result = self.take()
        self.assertEqual(spans, [(b * self.size - self.prefix - 9, self.size) for b in range(7, 64, 4)])
        self.assertEqual(sum(writes), 9)
        self.assertEqual(result["source_read_bytes"], 15 * self.size)
        self.assertEqual(result["unselected_read_bytes"], 15 * self.size)
        self.assertEqual((result["repaired_blocks"], result["reconstructed_bytes"]), (1, 9))
        self.assertEqual(self.output(), self.core)
        self.assertEqual(before, self.large.read_bytes())
        self.assertFalse((self.root / "core/index.html").exists())

    def test_cross_file_peer_skips_empty_subtree_boundary_and_bad_unrelated_group(self):
        length = 262144
        files = {"docs/item": b"abc", "docs/more/原文": b"def", "docs-old/extra": b"z" * 37,
                 "m/1": pattern(4 * 4096 + 12 - 43), "m/2": b"", "m/3": pattern(length - 4 * 4096 - 12)}
        self.seal(files)
        for name in ("docs/item", "docs/more/原文", "docs-old/extra", "m/2"):
            (self.root / name).unlink()
        flip(self.root / "m/1", self.size - 43, 2 * self.size - 43)
        flip(self.root / "m/3", self.size - 12)  # Another damaged block in group 1.
        result = self.take("path:DOCS", 6)
        self.assertEqual((result["files"], result["bytes"], result["repaired_blocks"]), (2, 6, 1))
        self.assertEqual(result["source_read_bytes"], self.size * 15)
        self.assertEqual(self.output(), {name: data for name, data in files.items() if name.startswith("docs/")})

    def test_last_short_block_as_peer(self):
        total = 262267
        self.small_core(total)
        self.drop_core()
        tail = total - self.size * 63
        self.assertTrue(0 < tail < self.size)
        result = self.take()
        self.assertEqual(result["source_read_bytes"], 14 * self.size + tail)
        self.assertEqual(self.output(), self.core)

    def test_short_target_tail_and_invalid_parity_padding(self):
        total = 262267
        self.seal({"first": pattern(total - 7), "last": b"endfile"})
        (self.root / "last").unlink()
        self.assertNotEqual(total % self.size, 0)
        result = self.take("path:last", 7, self.base / "valid")
        self.assertEqual(result["reconstructed_bytes"], 7)
        self.assertEqual((self.base / "valid/last").read_bytes(), b"endfile")
        flip(self.parity, self.parity.stat().st_size - 1)
        self.xpin = sha256(self.parity.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "补零"):
            self.take("path:last", 7)
        self.unpublished()

    def test_double_damage_stops_but_healthy_individual_item_can_be_taken(self):
        self.small_core()
        (self.root / "core/index.html").unlink()
        flip(self.large, 7 * self.size - self.prefix - 9)
        with self.assertRaisesRegex(ValueError, "同组.*3.*7"):
            self.take()
        self.unpublished()
        self.assertEqual(self.take("path:core/ke.txt", 4)["repaired_blocks"], 0)
        self.assertEqual(self.output(), {"core/KE.txt": b"text"})

    def test_unusable_neighbour_on_left_edge_does_not_prevent_repair_of_right_edge(self):
        files = {"a": b"p" * 100, "b": pattern(8192), "c": pattern(262144 - 8292)}
        self.seal(files)
        flip(self.root / "a", 0)
        flip(self.root / "c", 4 * self.size - 8292)  # Double damage, outside selected bytes.
        flip(self.root / "b", 8191)  # Only the right edge of b requires correction.
        self.assertEqual(self.take("path:b", 8192)["repaired_blocks"], 1)
        self.assertEqual(self.output(), {"b": files["b"]})

    def test_zero_holes_never_pass_by_accident_and_io_failure_retries_smaller_reads(self):
        self.seal({"zeros": bytes(262144)})
        with patch.object(p, "_damaged_read", return_value=b""), self.assertRaises(x._DoubleDamage):
            self.take("path:zeros", 262144)
        self.unpublished()
        read = p._damaged_read

        def fault(stream, offset, count):
            if count > self.size or offset == 2 * self.size:
                return b""
            return read(stream, offset, count)

        with patch.object(p, "_damaged_read", side_effect=fault):
            result = self.take("path:zeros", 262144)
        self.assertEqual(result["repaired_blocks"], 1)
        self.assertEqual(self.output(), {"zeros": bytes(262144)})

    def test_variable_width_windows_and_file_chunk_boundaries(self):
        with patch.object(p, "MAX_GROUPS", 3), patch.object(p, "MAX_BLOCK", 256), \
                patch.object(ke, "CHUNK_BYTES", 947), patch.object(x.s.ke, "CHUNK_BYTES", 947):
            data = pattern(40989)
            self.seal({"file": data})
            windows = list(p._windows(self.layout))
            self.assertGreater(len(windows), 2)
            self.assertGreater(len({width for width, _ in windows}), 1)
            cut = windows[0][1] * self.size
            flip(self.root / "file", cut - 1, cut, len(data) - 1)
            result = self.take("path:file", len(data))
            self.assertEqual(result["repaired_blocks"], 3)
            self.assertEqual(self.output(), {"file": data})

    def test_real_eight_mib_boundary_reuses_one_repaired_logical_block(self):
        path = self.root / "large"
        with path.open("wb") as stream:
            for _ in range(128):
                stream.write(pattern(65536))
            stream.write(pattern(2048))
        self.seal({})
        cut = ke.CHUNK_BYTES
        self.assertNotEqual(cut % self.size, 0)
        flip(path, cut - 1, cut + 1)
        result = self.take("path:large", cut + 2048)
        self.assertEqual(result["repaired_blocks"], 1)
        self.assertTrue(ke.verify(self.target, self.manifest, self.pin)["ok"])

    def test_empty_item_requires_an_empty_source(self):
        self.seal({"empty": b""})
        self.assertEqual(self.take("path:empty", 0, self.base / "empty-ok")["source_read_bytes"], 0)
        (self.root / "empty").unlink()
        with self.assertRaises(ValueError):
            self.take("path:empty", 0)
        self.unpublished()

    def test_pin_header_size_and_full_digest_before_any_source_access(self):
        self.small_core()
        pin, xpin = self.pin, self.xpin
        with patch.object(x, "_Source", side_effect=AssertionError("Payload opened before verification")):
            for self.pin, self.xpin in (("0" * 64, xpin), (pin, "0" * 64), (pin, "123"), ("", xpin)):
                with self.assertRaises(ValueError):
                    self.take()
            self.pin, self.xpin = pin, xpin
            raw = self.parity.read_bytes()
            # Corrupt an otherwise unused group. Even a healthy selection needs the entire pinned XOR.
            flip(self.parity, len(raw) - 1)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                self.take()
            self.parity.write_bytes(raw[:-1])
            with self.assertRaisesRegex(ValueError, "长度"):
                self.take()
            self.parity.write_bytes(raw)
            flip(self.parity, 8)
            self.xpin = sha256(self.parity.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError, "文件头"):
                self.take()
            self.parity.write_bytes(raw)
            os.link(self.parity, self.base / "linked.xor")
            with self.assertRaisesRegex(ValueError, "Hard-linked"):
                self.take()
        self.unpublished()

    def test_changed_table_or_group_between_preflight_and_lookup_never_used(self):
        self.small_core()
        self.drop_core()
        again = x._Parity._again
        for where in (p.HEADER.size, self.layout["parity_bytes"] - self.size):
            def tamper(reader, offset, count, expected):
                if offset == where:
                    flip(self.parity, offset)
                return again(reader, offset, count, expected)

            with self.subTest(where=where), patch.object(x._Parity, "_again", tamper):
                with self.assertRaisesRegex(ValueError, "重读"):
                    self.take()
                self.unpublished()
                flip(self.parity, where)
        self.assertEqual(sha256(self.parity.read_bytes()).hexdigest(), self.xpin)

    def test_wrong_whole_or_block_hash_and_unrelated_malformed_metadata(self):
        self.small_core()
        doc = json.loads(self.manifest.read_bytes())
        target = next(e for e in doc["files"] if e["path"] == "core/KE.txt")
        whole, chunk = target["sha256"], target["chunks"][0]
        target["sha256"] = "0" * 64
        self.repin(doc)
        with self.assertRaisesRegex(ValueError, "整文件"):
            self.take()
        target["sha256"], target["chunks"][0] = whole, "0" * 64
        self.repin(doc)
        with self.assertRaises(ValueError):
            self.take()
        target["chunks"][0] = chunk
        doc["files"][-1]["chunks"] = []
        self.repin(doc)
        with self.assertRaisesRegex(ValueError, "chunk count"):
            self.take()
        self.unpublished()

    def test_bad_scope_and_private_paths_even_if_metadata_is_repinned(self):
        self.small_core()
        self.put("core/extra", b"private")
        for scope in ("", "all", "path:", "path:..", "path:/core", "path:C:/core", "path:core/",
                      "path:core\\KE.txt", "path:core/../a.bin", "path:core/*", "path:core/extra",
                      "path:core//index.html", "path:core/KE", "path:work", "path:CON"):
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                x.plan(self.manifest, self.pin, scope)
        doc = json.loads(self.manifest.read_bytes())
        self.drop_core()
        for name in ("user/private", "Logs/a", "work/a", "../a", "core/index.html",
                     "nested/.git/key", "nested/User/key", "nested/logs/secret", "nested/work/secret"):
            doc["files"][-1]["path"] = name
            self.repin(doc)
            if name.startswith("nested/"):
                self.put(name, self.large.read_bytes())
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "私人"):
                    self.take()
            else:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    self.take()
            with self.assertRaises(ValueError):
                x.plan(self.manifest, self.pin, "path:" + name)
        self.unpublished()

    def test_source_and_peer_links_never_become_erasures_or_input(self):
        self.small_core()
        os.link(self.root / "core/KE.txt", self.base / "hard")
        with self.assertRaisesRegex(ValueError, "Hard-linked"):
            self.take()
        self.drop_core()
        os.link(self.large, self.base / "peer-hard")
        with self.assertRaisesRegex(ValueError, "Hard-linked"):
            self.take()
        original, moved = self.root / "models", self.base / "outside"
        original.rename(moved)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(moved), str(original))
        else:
            original.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "reparse"):
            self.take()
        with self.assertRaisesRegex(ValueError, "reparse"):
            self.take(target=original / "output")
        self.assertFalse((moved / "output").exists())
        self.unpublished()

    def test_budget_space_overlap_and_existing_output_refused_before_scan(self):
        self.small_core()
        with patch.object(x, "_Parity", side_effect=AssertionError("Unnecessary scan")):
            for amount in (-1, 8, None, 9.1, True):
                with self.subTest(amount=amount), self.assertRaises(ValueError):
                    self.take(budget=amount)
            with patch.object(x.shutil, "disk_usage") as space, self.assertRaises(OSError):
                space.return_value.free = 8
                self.take()
            for target in (self.root, self.parity, self.manifest, self.root / "sub", self.base / ".." / "new"):
                with self.subTest(target=target), self.assertRaises((ValueError, OSError)):
                    self.take(target=target)
            internal = self.root / "internal.xor"
            shutil.copyfile(self.parity, internal)
            with self.assertRaises(ValueError):
                x.take(self.root, self.target, self.manifest, internal, self.pin, self.xpin, 9)
        self.unpublished()

    def test_final_readback_extra_output_and_late_collision(self):
        self.small_core()
        verify = x.s._verify_stage
        for name in ("core/KE.txt", "core/private"):
            def dirty(stage, entries):
                (stage / name).write_bytes(b"oops")
                verify(stage, entries)

            with patch.object(x.s, "_verify_stage", side_effect=dirty), self.assertRaises(ValueError):
                self.take()
            self.unpublished()

        def collide(stage, entries):
            verify(stage, entries)
            self.target.mkdir()
            (self.target / "preserve").write_bytes(b"existing")

        with patch.object(x.s, "_verify_stage", side_effect=collide), self.assertRaises(FileExistsError):
            self.take()
        self.assertEqual(self.output(), {"preserve": b"existing"})
        self.assertFalse(list(self.base.glob(".ke-salvage-xor-*")))

    def test_isolated_four_script_cli_requires_both_pins_and_budget(self):
        self.small_core()
        self.drop_core()
        folder = self.base / "tools"
        folder.mkdir()
        for name in ("ke_integrity.py", "ke_parity.py", "ke_salvage.py", SCRIPT.name):
            shutil.copyfile(SCRIPT.with_name(name), folder / name)

        def cli(*args):
            return subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", folder / SCRIPT.name, *args],
                                  capture_output=True, cwd=self.base, timeout=20)

        pin = ["--sha256", self.pin]
        xpin = ["--parity-sha256", self.xpin]
        budget = ["--budget-bytes", "9"]
        result = cli("plan", self.manifest, *pin)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["bytes"], 9)
        take = ["take", self.root, self.target, self.manifest, self.parity]
        for options in (pin + xpin, pin + budget, xpin + budget):
            self.assertEqual(cli(*take, *options).returncode, 2)
        refused = cli(*take, *pin, *xpin, "--budget-bytes", "8")
        self.assertEqual(refused.returncode, 2)
        self.assertFalse(json.loads(refused.stderr)["ok"])
        self.unpublished()
        result = cli(*take, *pin, *xpin, *budget, "--scope", "path:core")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["repaired_blocks"], 1)
        self.assertEqual(self.output(), self.core)
        self.assertEqual(len(list(folder.iterdir())), 4)


if __name__ == "__main__":
    unittest.main()
