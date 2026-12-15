"""Small synthetic inputs only. No KE deployment or network required."""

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


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ke_salvage.py"
SPEC = importlib.util.spec_from_file_location("ke_salvage", SCRIPT)
s = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(s)
ke = s.ke


class SalvageTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="ke-salvage-test-")
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name).resolve()
        self.root, self.second = self.base / "受损 副本", self.base / "另一份"
        self.target, self.manifest = self.base / "新目录", self.base / "分块.json"
        self.manual = "resources/manuals/原件/单份.pdf"
        self.files = {"core/KE.txt": b"text", "core/index.html": b"index", "core/other.txt": b"other",
                      self.manual: b"abcdefghij", "resources/manuals/list": b"titles",
                      "resources/manuals-old/note": b"stale", "data/empty": b""}
        for name, data in self.files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.seal()
        shutil.copytree(self.root, self.second)

    def seal(self):
        self.manifest.unlink(missing_ok=True)
        self.pin = ke.create(self.root, self.manifest, standalone=True)["manifest_sha256"]
        self.meta = json.loads(self.manifest.read_bytes())

    def reseal(self):
        raw = json.dumps(self.meta).encode("utf-8")
        self.manifest.write_bytes(raw)
        self.pin = sha256(raw).hexdigest()

    def take(self, **kwargs):
        return s.take(self.root, self.target, self.manifest, self.pin, kwargs.pop("budget_bytes", 99), **kwargs)

    def output(self):
        return {p.relative_to(self.target).as_posix(): p.read_bytes()
                for p in self.target.rglob("*") if p.is_file()}

    def unpublished(self):
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.base.glob(".ke-salvage-*")))

    def test_plan_validates_entire_inventory_without_opening_any_source(self):
        n = 76_000_000_000
        digest = "0" * 64
        self.meta["files"].append(dict(path="large/bad", bytes=n, sha256=digest,
                                       chunks=[digest] * ((n + ke.CHUNK_BYTES - 1) // ke.CHUNK_BYTES)))
        self.reseal()
        with patch.object(ke, "_source", side_effect=AssertionError):
            plan = s.plan(self.manifest, self.pin)
            self.assertEqual((plan["files"], plan["bytes"], plan["output_verified"]), (2, 9, False))
            self.assertEqual({e["path"] for e in plan["entries"]}, {"core/KE.txt", "core/index.html"})
            with self.assertRaisesRegex(ValueError, "mismatch"):
                s.plan(self.manifest, "f" * 64)
            self.meta["files"][-1]["chunks"].pop()
            self.reseal()
            with self.assertRaisesRegex(ValueError, "chunk count"):
                self.take()
        self.unpublished()

    def test_only_selected_entries_read_never_enumerate_source_or_read_healthy_donor(self):
        (self.root / self.manual).unlink()
        (self.root / "core/other.txt").write_bytes(b"corrupt")
        for name in ("user/private.txt", "work/temp", "logs/log", "core/personal.pdf"):
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"private")
        read, iterdir = ke._source, Path.iterdir

        def safe_read(stack, root, entry):
            self.assertEqual(root, self.root)
            self.assertIn(entry["path"], ("core/KE.txt", "core/index.html"))
            return read(stack, root, entry)

        def safe_list(path):
            self.assertFalse(path.is_relative_to(self.root) or path.is_relative_to(self.second))
            return iterdir(path)

        with patch.object(ke, "_source", side_effect=safe_read), patch.object(Path, "iterdir", safe_list):
            report = self.take(second=self.second, budget_bytes=9)
        self.assertTrue(report["selected_only"] and report["output_verified"])
        self.assertEqual(report["chunks_from_second"], 0)
        self.assertEqual(self.output(), {"core/KE.txt": b"text", "core/index.html": b"index"})

    def test_subtree_component_boundary_and_trailing_junk_excluded(self):
        (self.root / "resources/manuals/private").write_bytes(b"private")
        (self.root / self.manual).write_bytes(self.files[self.manual] + b"private")
        report = self.take(scope="path:Resources/MANUALS")
        self.assertEqual((report["files"], report["bytes"]), (2, 16))
        self.assertEqual(self.output(), {self.manual: self.files[self.manual], "resources/manuals/list": b"titles"})

    def test_bad_scope_unlisted_path_and_partial_core(self):
        (self.root / "secret").touch()
        for name in ("", "all", "path:", "path:.", "path:..", "path:/core", "path:C:/core",
                     "path:core/", "path:core//KE.txt", "path:core\\KE.txt", "path:core/../a", "path:core/*",
                     "path:CON", "path:secret", "path:resources/man", "path:user", "path:logs", "path:work"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.take(scope=name)
        self.meta["files"] = [row for row in self.meta["files"] if row["path"] != "core/index.html"]
        self.reseal()
        with self.assertRaises(ValueError):
            self.take()
        self.unpublished()
        self.take(scope="path:core/ke.txt")
        self.assertEqual(self.output(), {"core/KE.txt": b"text"})

    def test_private_or_unsafe_entries_rejected_even_if_repinned(self):
        for name in ("USER/a", "logs/a", "work/a", "core/work/a", "core/.git/a", "../x", "core/KE.TXT"):
            self.meta["files"][-1]["path"] = name
            self.reseal()
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.take(scope="path:core")
        self.unpublished()

    def test_insufficient_budget_and_space_stop_before_payload(self):
        with patch.object(ke, "_source", side_effect=AssertionError):
            for limit in (8, -1, True, 9.0, None):
                with self.subTest(limit=limit), self.assertRaises(ValueError):
                    self.take(budget_bytes=limit)
            with patch.object(s.shutil, "disk_usage") as usage, self.assertRaises(OSError):
                usage.return_value.free = 8
                self.take()
        self.unpublished()

    def test_missing_or_bad_block_aborts_can_retry_only_healthy_item(self):
        (self.root / "core/index.html").write_bytes(b"inXXX")
        (self.second / "core/index.html").unlink()
        for donor in (None, self.second):
            with self.assertRaisesRegex(ValueError, "index.html.*0"):
                self.take(second=donor)
            self.unpublished()
        self.take(scope="path:core/KE.txt")
        self.assertEqual(self.output(), {"core/KE.txt": b"text"})
        self.assertEqual((self.root / "core/index.html").read_bytes(), b"inXXX")

    def test_complementary_damage_and_tail_use_donor_only_for_bad_chunks(self):
        # Tiny test blocks exercise the same protocol without large fixture files.
        with patch.object(ke, "CHUNK_BYTES", 4):
            self.seal()
            (self.root / self.manual).write_bytes(b"abcd!!!!i")
            (self.second / self.manual).write_bytes(b"!!!!efghij")
            result = self.take(scope="path:" + self.manual, second=self.second)
        self.assertEqual((result["chunks_from_second"], result["bytes_from_second"]), (2, 6))
        self.assertEqual(self.output(), {self.manual: b"abcdefghij"})
        self.assertEqual((self.root / self.manual).read_bytes(), b"abcd!!!!i")
        self.assertEqual((self.second / self.manual).read_bytes(), b"!!!!efghij")

    def test_io_failure_and_missing_file_can_use_donor(self):
        block = ke._block

        def fault(stream, entry, index):
            if Path(stream.name).is_relative_to(self.root):
                raise OSError("simulated I/O fault")
            return block(stream, entry, index)

        (self.root / "core/index.html").unlink()
        with patch.object(ke, "_block", side_effect=fault):
            with self.assertRaises(ValueError):
                self.take()
            self.unpublished()
            self.assertEqual(self.take(second=self.second)["bytes_from_second"], 9)

    def test_zero_bytes_requires_real_empty_input(self):
        (self.root / "data/empty").unlink()
        with self.assertRaises(ValueError):
            self.take(scope="path:data/empty", budget_bytes=0)
        self.unpublished()
        self.take(scope="path:data/empty", second=self.second, budget_bytes=0)
        self.assertEqual(self.output(), {"data/empty": b""})

    def test_overlaps_existing_output_and_late_collision_refused(self):
        for target, donor in ((self.root / "sub", None), (self.target, self.root),
                              (self.target, self.root / "core"), (self.second / "new", self.second),
                              (self.second, None), (self.manifest, None), (self.base / ".." / "x", None)):
            with self.subTest(target=target, donor=donor), self.assertRaises((OSError, ValueError)):
                s.take(self.root, target, self.manifest, self.pin, 9, second=donor)
        internal = self.root / "blocks.json"
        shutil.copyfile(self.manifest, internal)
        with patch.object(ke, "_load", side_effect=AssertionError), self.assertRaises(ValueError):
            s.take(self.root, self.target, internal, self.pin, 9)
        self.unpublished()
        verify = s._verify_stage

        def collide(stage, chosen):
            verify(stage, chosen)
            self.target.mkdir()
            (self.target / "keep").write_bytes(b"existing")

        with patch.object(s, "_verify_stage", side_effect=collide), self.assertRaises(FileExistsError):
            self.take()
        self.assertEqual(self.output(), {"keep": b"existing"})

    def test_hardlinks_on_either_source_and_linked_target_parent_refused(self):
        first, donor = self.root / "core/KE.txt", self.second / "core/KE.txt"
        os.link(first, self.base / "hard")
        with self.assertRaises(ValueError):
            self.take(second=self.second)
        first.unlink()
        os.link(donor, self.base / "second-hard")
        with self.assertRaises(ValueError):
            self.take(second=self.second)
        linked = self.base / "junction"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.second), str(linked))
        else:
            linked.symlink_to(self.second, target_is_directory=True)
        with self.assertRaises(ValueError):
            s.take(self.root, linked / "new", self.manifest, self.pin, 99)
        with self.assertRaises(ValueError):
            self.take(second=linked)
        self.assertFalse((self.second / "new").exists())
        self.unpublished()

    def test_wrong_whole_hash_or_damaged_or_dirty_stage_cannot_publish(self):
        verify = s._verify_stage
        for name in ("core/KE.txt", "core/private"):
            def tamper(stage, chosen):
                (stage / name).write_bytes(b"oops")
                verify(stage, chosen)

            with patch.object(s, "_verify_stage", side_effect=tamper), self.assertRaises(ValueError):
                self.take()
            self.unpublished()
        next(e for e in self.meta["files"] if e["path"] == "core/KE.txt")["sha256"] = "0" * 64
        self.reseal()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.take()
        self.unpublished()

    def test_two_scripts_alone_isolated_cli_and_mandatory_budget(self):
        folder = self.base / "tools"
        folder.mkdir()
        for name in ("ke_integrity.py", "ke_salvage.py"):
            shutil.copyfile(SCRIPT.with_name(name), folder / name)

        def cli(*args):
            return subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", folder / SCRIPT.name,
                                   *args, self.manifest, "--sha256", self.pin], cwd=self.base,
                                  capture_output=True, timeout=15)

        self.assertEqual(json.loads(cli("plan").stdout)["bytes"], 9)
        self.assertEqual(cli("take", self.root, self.target).returncode, 2)
        self.unpublished()
        result = cli("take", self.root, self.target, "--scope", "path:" + self.manual, "--budget-bytes", "10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["output_verified"])
        self.assertEqual(self.output(), {self.manual: self.files[self.manual]})
        (self.root / "core/index.html").write_bytes(b"error")
        retry = cli("take", self.root, self.base / "retry", "--second", self.second, "--budget-bytes", "9")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(json.loads(retry.stdout)["bytes_from_second"], 5)
        self.assertEqual(len(list(folder.iterdir())), 2)


if __name__ == "__main__":
    unittest.main()
