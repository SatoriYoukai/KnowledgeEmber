"""Isolated reader packaging, separate from release, receipt and HTTP tests."""

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ke_reader", ROOT / "scripts/ke_reader.py")
reader = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(reader)


class ReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="reader-test-")
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name) / "制作"
        self.work.mkdir()
        self.source = Path(tmp.name) / "已有资料"
        self.manuals = self.source / "resources/manuals"
        self.manuals.mkdir(parents=True)
        (self.manuals / "catalog.json").write_bytes(b"{}")
        (self.source / "user").mkdir()
        (self.source / "user/notes.txt").write_bytes(b"PRIVATE")
        (self.source / "resources/personal.txt").write_bytes(b"PRIVATE")
        self.dest = Path(tmp.name) / "读本 空格"
        item = self.work / "checked.bin"
        item.write_bytes(b"runtime fixture")
        # Replace only the external receipts for these offline packaging tests.
        self.fixture = [dict(id="ke-web", source=str(item), target="runtimes/test/file.bin",
                             kind="file", sha256=hashlib.sha256(item.read_bytes()).hexdigest(),
                             bytes=item.stat().st_size)]
        stub = patch.object(reader.release, "inputs", return_value=self.fixture)
        self.inputs = stub.start()
        self.addCleanup(stub.stop)

    def plan(self, **kwargs):
        return reader.reader(self.work, self.source, self.dest, **kwargs)

    def test_reject_unverified_manuals(self):
        with self.assertRaises(ValueError):
            self.plan()
        self.assertFalse(self.dest.exists())

    def test_missing_inputs(self):
        with self.assertRaises(ValueError):
            reader.reader(self.work, self.work, self.dest)
        self.inputs.assert_called_with(self.work.resolve(), ("web", "maps", "ocr"))

    def test_separate_destination(self):
        for out in (self.source, self.source / "inside", self.work / "assets" / "reader",
                    self.work / "staging", self.work / "assets-derived" / "reader"):
            with self.assertRaises(ValueError):
                reader.reader(self.work, self.source, out)
        self.inputs.assert_not_called()

    def test_repeatable_plan_and_build(self):
        with (patch.object(reader.prep, "verify_manuals"),
              patch.object(reader.prep, "search_bytes", return_value=b"reader search")):
            plan = self.plan()
            self.assertTrue(plan["ready"])
            self.assertEqual(plan["limit_bytes"], 500_000_000)
            self.assertFalse(self.dest.exists())
            digest = plan["expected_manifest_sha256"]
            self.assertEqual(self.plan()["expected_manifest_sha256"], digest)
            with self.assertRaises(ValueError):
                self.plan(build=True, pin="0" * 64)
            self.assertFalse(self.dest.exists())
            result = self.plan(build=True, pin=digest)
            self.assertTrue(result["verification"]["ok"])
            with self.assertRaises(ValueError):
                self.plan(build=True, pin=digest)
        actual = {p.relative_to(self.dest).as_posix() for p in self.dest.rglob("*") if p.is_file()}
        self.assertEqual(actual, {*reader.SOURCES, "release-manifest.json", "find.html",
                                  "resources/manuals/catalog.json", "runtimes/test/file.bin"})
        self.assertEqual((self.dest / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())
        self.assertEqual((self.dest / "find.html").read_bytes(), b"reader search")
        self.assertIn(b"--open-reader", (self.dest / "Read-KE.cmd").read_bytes())
        self.assertFalse(any("coding" in name or name.endswith(".gguf") for name in actual))
        manifest = json.loads((self.dest / "release-manifest.json").read_bytes())
        self.assertEqual(manifest["distribution_status"], "distribution_blocked")
        self.assertEqual(manifest["mutable_roots"], [])
        self.assertTrue(all(r["managed"] for r in manifest["files"]))

    def test_bad_receipt_fails_instead_of_accepting_new_output(self):
        with (patch.object(reader.prep, "verify_manuals"),
              patch.object(reader.prep, "search_bytes", return_value=b"search")):
            pin = self.plan()["expected_manifest_sha256"]
            Path(self.fixture[0]["source"]).write_bytes(b"runtime FiXture")
            with self.assertRaises(ValueError):
                self.plan(build=True, pin=pin)
        self.assertFalse((self.dest / "release-manifest.json").exists())


if __name__ == "__main__":
    unittest.main()
