"""Verify optional readings offline, including the separate copyright notice."""
from contextlib import redirect_stdout
import copy
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_readings as reads
finally:
    sys.path.pop(0)


class ReadingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.source = reads.read_list()
        self.cache = self.home / "cache"
        self.dest = self.home / "补充 阅读"

    def _samples(self):
        self.cache.mkdir()
        rows = copy.deepcopy(self.source)
        for r in rows:
            for entry in ([r["notice"]] if "notice" in r else []) + [r]:
                data = (b"%PDF-1.4\n" if entry is r else b"<!doctype html>") + entry["id"].encode()
                entry.update(bytes=len(data), sha256=sha256(data).hexdigest())
                (self.cache / reads.catalog.cache_name(entry)).write_bytes(data)
        return rows

    def test_stable_pins_cost_and_pages(self):
        items = tuple(reads.payloads(self.source))
        self.assertEqual(["box", "cup-notice", "cup", "bike"], [r["id"] for r in items])
        self.assertEqual(6947850, sum(r["bytes"] for r in items))
        self.assertEqual(4492623, sum(r["bytes"] for r in items[1:3]))
        self.assertEqual(16, sum(len(r["index"]) for r in self.source))
        for r in self.source:
            self.assertIn("#page=", reads.render([r])[1])

    def test_cannot_change_manifest(self):
        data = (ROOT / "catalog" / "readings.json").read_bytes().replace(b"\r\n", b"\n")
        with self.assertRaisesRegex(ValueError, "Unknown reading list"):
            reads.parse(data+b"\n")
        obj = json.loads(data)
        for name in ("remove-notice", "path", "page", "shadows-host", "negative"):
            with self.subTest(name=name):
                result = copy.deepcopy(obj)
                r = result["sources"][1]
                if name == "remove-notice":
                    r.pop("notice")
                elif name == "path":
                    r["url"] = r["url"].replace("/kla/", "/../")
                elif name == "page":
                    r["index"][0][0] = r["pages"]+1
                elif name == "shadows-host":
                    r["url"] = r["url"].replace("gov.hk/", "gov.hk.example/")
                else:
                    r["notice"]["bytes"] = -1
                raw = json.dumps(result).encode()
                with patch.object(reads, "PIN", sha256(raw).hexdigest()), self.assertRaises(ValueError):
                    reads.parse(raw)

    def test_render_keeps_only_local_references(self):
        rows = copy.deepcopy(self.source)
        rows[2]["title"] = "<script>bad()</script>"
        txt, markup = reads.render(rows)
        self.assertIn("750 毫升", txt)
        self.assertIn("243 立方厘米", txt)
        self.assertNotIn("<script", markup)
        self.assertNotIn("http", markup.replace("http-equiv", ""))
        self.assertEqual(16, markup.count(".pdf#page="))
        self.assertIn("cup-notice.html.txt", markup)
        self.assertEqual(3, markup.count('type="checkbox"'))

    def test_budget_and_plan_no_requests(self):
        with patch.object(reads, "pdf_opener") as build:
            output = io.StringIO()
            with redirect_stdout(output):
                reads.main(["plan", "--cache", str(self.cache), "--id", "cup"])
            self.assertEqual(json.loads(output.getvalue())["remaining_bytes"], 4492623)
            self.assertFalse(self.cache.exists())
            with self.assertRaises(ValueError):
                reads.catalog.fetch(reads.selection(self.source), self.cache, 6947849, build())
            build.return_value.open.assert_not_called()
            self.assertFalse(any(self.cache.iterdir()))

    def test_all_new_verified_and_cache_untouched(self):
        rows = self._samples()
        with patch.object(reads.catalog, "fetch", side_effect=AssertionError("network access")):
            result = reads.assemble(rows, self.cache, self.dest)
            self.assertEqual(reads.inspect(rows, self.dest), result)
            self.assertEqual(result["files"], 8)
            self.assertEqual(result["sha256sums"], sha256((self.dest/"SHA256SUMS").read_bytes()).hexdigest())
            self.assertTrue((self.dest/"cup-notice.html.txt").read_bytes().startswith(b"<!doctype"))
            with self.assertRaises(FileExistsError):
                reads.assemble(rows, self.cache, self.dest)
        for r in reads.payloads(rows):
            self.assertEqual((self.cache / reads.catalog.cache_name(r)).read_bytes(),
                             (self.dest / r["seed"]).read_bytes())

    def test_absent_or_altered_notice_fails_before_writes(self):
        rows = self._samples()
        original = self.cache / reads.catalog.cache_name(rows[1]["notice"])
        original.rename(self.cache/"other.txt")
        with self.assertRaises((ValueError, OSError)):
            reads.assemble(rows, self.cache, self.dest)
        original.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            reads.assemble(rows, self.cache, self.dest)
        self.assertFalse(self.dest.exists())
        # Other PDFs don't require this notice.
        self.assertEqual(5, reads.assemble(rows[:1], self.cache, self.dest)["files"])
        self.assertNotIn("cup.pdf", (self.dest/"index.html").read_text(encoding="utf8"))

    def test_added_personal_file_and_changed_pdf_fail_verification(self):
        rows = self._samples()
        reads.assemble(rows, self.cache, self.dest)
        private = self.dest / "name.txt"
        private.write_bytes(b"example")
        with self.assertRaises(ValueError):
            reads.inspect(rows, self.dest)
        private.rename(self.home / "different.txt")
        (self.dest/"bike.pdf").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            reads.inspect(rows, self.dest)

    def test_unsafe_location_and_hard_links(self):
        rows = self._samples()
        with self.assertRaises(ValueError):
            reads.assemble(rows, self.cache, self.cache/"copy")
        self.assertFalse((self.cache/"copy").exists())
        os.link(self.cache / reads.catalog.cache_name(rows[0]), self.home/"alias")
        with self.assertRaises(ValueError):
            reads.assemble(rows, self.cache, self.dest)
        self.assertFalse(self.dest.exists())

    def test_deterministic_kit_no_originals_and_detached_cli(self):
        data = reads.packaging()
        self.assertEqual(data, reads.packaging())
        dest = self.home / "独立副本"
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(set(z.namelist()), {*reads.SCRIPT_NAMES, "AGENTS.md", reads.LOCK,
                                                 "LICENSE-MIT.txt", "SHA256SUMS"})
            self.assertEqual(z.read("LICENSE-MIT.txt"), reads.mit_notice())
            self.assertIsNone(z.testzip())
            z.extractall(dest)
        def call():
            return subprocess.run([sys.executable, "-I", "-B", "ke_readings.py", "plan", "--id", "bike"],
                                  cwd=dest, capture_output=True)
        first = call()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["remaining_bytes"], 2168694)
        for name in ("AGENTS.md", "LICENSE-MIT.txt"):
            with self.subTest(name=name):
                original = (dest/name).read_bytes()
                (dest/name).write_bytes(b"changed")
                self.assertNotEqual(call().returncode, 0)
                (dest/name).write_bytes(original)
        self.assertFalse((dest/"reading-cache").exists())


if __name__ == "__main__":
    unittest.main()
