"""Small offline tests. Real content is verified separately in a prepared checkout."""

from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_static as kit
finally:
    sys.path.pop(0)


class StaticKitTests(unittest.TestCase):
    def setUp(self):
        lab = tempfile.TemporaryDirectory()
        self.addCleanup(lab.cleanup)
        self.base = Path(lab.name)
        self.old = self.base / "原文 甲"
        self.cache = self.base / "缓存"
        self.dest = self.base / "空白 资料.zip"
        self.files = self.old / "resources/manuals"
        self.files.mkdir(parents=True)
        self.cache.mkdir()
        (self.files / "index.html").write_bytes(b"approved original")
        for name in ("user", "logs", "work", "practice"):
            (self.old / name).mkdir()
            (self.old / name / "private.html").write_bytes(b"do not include")
        (self.cache / "personal.csv").write_bytes(b"do not include")
        self.rows = {}
        for key in kit.practice.TARGETS:
            payload = b"%PDF-1.4\nfixture " + key.encode()
            h = sha256(payload).hexdigest()
            self.rows[key] = dict(id=key, bytes=len(payload), sha256=h, pages=[1], kind="download",
                                  url=f"https://example.org/{key}.pdf", seed=f"pdf/{key}.pdf")
            (self.cache / (h + ".asset")).write_bytes(payload)

    def export(self, **kwargs):
        with patch.object(kit.reader.prep, "verify_manuals") as verify, \
                patch.object(kit.reader.prep, "search_bytes", return_value=b"search"), \
                patch.object(kit.practice, "references", return_value=self.rows):
            result = kit.build(self.old, self.cache, **kwargs)
            self.assertEqual(verify.call_count, 2)
            return result

    def test_optional_sections(self):
        for name, html in (("index.html", True), ("KE.txt", False)):
            data = (ROOT / "static-reader" / name).read_text(encoding="utf8")
            for state in (False, True):
                result = kit.section(data, state, html)
                self.assertNotIn(b"PRINTS", result)
                self.assertEqual(b"print/handbook.pdf" in result, state)
                self.assertEqual(b"print/zhejiang.pdf" in result, state)
                for link in (b"core/KE.txt", b"find.html", b"practice/index.html"):
                    self.assertIn(link, result)
            with self.assertRaises(ValueError):
                kit.section(data + data, True, html)
            with self.assertRaises(ValueError):
                kit.section(data + "\nprint/handbook.pdf", False, html)

    def test_matches_plan_and_keeps_old_work_private(self):
        plan = self.export()
        self.assertEqual(plan["status"], "distribution_blocked")
        self.assertFalse(self.dest.exists())
        result = self.export(output=self.dest, pin=plan["sha256"])
        self.assertEqual(plan, result)
        self.assertEqual(sha256(self.dest.read_bytes()).hexdigest(), plan["sha256"])
        with ZipFile(self.dest) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(len(z.namelist()), result["files"])
            files = {name: z.read(name) for name in z.namelist()}
            self.assertEqual(files.pop("SHA256SUMS"), kit.practice.checksums(files))
            self.assertNotIn(b"do not include", b"".join(files.values()))
            self.assertNotIn(b"print/", files["index.html"])
            self.assertIn(b"pdf/cards.pdf#page=1", files["practice/index.html"])
            self.assertFalse(any(k.endswith((".exe", ".py", ".cmd")) for k in files))
        with self.assertRaises(ValueError):
            self.export(output=self.dest, pin=plan["sha256"])

    def test_only_accepts_pinned_print_pair(self):
        prints = self.base / "纸稿"
        prints.mkdir()
        fixture = {}
        for key, (src, _, _) in kit.PRINTS.items():
            data = b"%PDF-1.4\n" + key.encode()
            fixture[key] = src, len(data), sha256(data).hexdigest()
            (prints / src).write_bytes(data)
        (prints / "private.txt").write_text("private", encoding="utf8")
        with self.assertRaises(ValueError):
            self.export(prints=prints)
        with patch.dict(kit.PRINTS, fixture, clear=True):
            plan = self.export(prints=prints)
            self.export(prints=prints, output=self.dest, pin=plan["sha256"])
            with ZipFile(self.dest) as z:
                self.assertEqual(sorted(k for k in z.namelist() if k.startswith("print/")),
                                 ["print/handbook.pdf", "print/zhejiang.pdf"])
            (prints / src).write_bytes(b"!" + data[1:])
            with self.assertRaises(ValueError):
                self.export(prints=prints)

    def test_integrity_and_space_fail_closed(self):
        with self.assertRaises(ValueError):
            self.export(output=self.dest, pin="a"*64)
        self.assertFalse(self.dest.exists())
        with patch.object(kit, "LIMIT", 30), self.assertRaises(ValueError):
            self.export()
        next(self.cache.glob("*.asset")).write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.dest.exists())

    def test_real_manual_verifier_rejects_fixture(self):
        with self.assertRaises(ValueError):
            kit.build(self.old, self.cache)

    def test_guard_source_cache_and_mandatory_digest(self):
        for target in (self.old / "out.zip", self.cache / "out.zip", self.base / "wrong.bin"):
            with self.assertRaises(ValueError):
                self.export(output=target, pin="0"*64)
            self.assertFalse(target.exists())
        with self.assertRaises(ValueError):
            self.export(output=self.dest)
        with self.assertRaises(ValueError):
            self.export(pin="0"*64)


if __name__ == "__main__":
    unittest.main()
