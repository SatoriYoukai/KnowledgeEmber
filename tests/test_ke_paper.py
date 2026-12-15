"""Check the standalone paper path without network, browsers or third-party modules."""
import hashlib
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ke_paper.py"
SPEC = importlib.util.spec_from_file_location("ke_paper", SCRIPT)
paper = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(paper)


class PaperTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ke-paper-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "私人路径"
        self.source.mkdir()
        self.item = self.source / "private-name.txt"
        self.item.write_bytes(b"keep this private")
        self.index = self.root / "inventory.json"
        self.pin = paper.ke.create(self.source, self.index, standalone=True)["manifest_sha256"]
        self.row = ("口袋版", self.index, self.pin)
        self.date = "2026-12-15"
        self.tool = self.root / "KE-Verify.exe"
        self.tool.write_bytes(b"fake")
        self.digest = hashlib.sha256(self.tool.read_bytes()).hexdigest()

    def test_cli_never_reopens_sources_or_discloses_paths(self):
        self.item.unlink()
        self.source.rmdir()
        out = self.root / "验收卡.html"
        args = [sys.executable, "-I", "-B", SCRIPT, "--edition", self.date, "--inventory",
                *self.row, "--attach", self.tool, self.digest.upper(), "--out", out]
        result = subprocess.run(args, capture_output=True, check=True)
        self.assertEqual(result.stdout.strip().decode(), hashlib.sha256(out.read_bytes()).hexdigest())
        page = out.read_text(encoding="utf-8")
        for hidden in [str(self.root), "private-name", "私人路径", "keep this", "<svg", "<script", "http:"]:
            self.assertNotIn(hidden, page)
        for visible in ["口袋版", self.date, self.tool.name, self.index.name, "17 字节",
                        paper.halves(self.pin), paper.halves(self.digest), "default-src 'none'"]:
            self.assertIn(visible, page)
        out.write_bytes(b"never overwrite")
        self.assertNotEqual(subprocess.run(args, capture_output=True).returncode, 0)
        self.assertEqual(out.read_bytes(), b"never overwrite")

    def test_bad_inventory_pin_format_or_payload(self):
        for bad in ("a" * 64, self.pin[:-1], self.pin + " "):
            with self.assertRaises(ValueError):
                paper.render(self.date, [("KE", self.index, bad)])
        self.index.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            paper.render(self.date, [("KE", self.index, hashlib.sha256(b"{}").hexdigest())])

    def test_bad_attachments_or_helper(self):
        for other in ((self.tool, self.pin), (self.index, self.pin), (self.tool, "wrong")):
            with self.assertRaises(ValueError):
                paper.render(self.date, [self.row], [other])
        for length in (2, paper.WHEEL_BYTES):
            self.tool.write_bytes(b"x" * length)
            with self.assertRaises(ValueError):
                paper.render(self.date, [self.row], wheel=self.tool)

    def test_labels_and_file_names_are_unambiguous(self):
        for label in ("", " a", "A  B", "x" * 15, "KE<svg>", "目录/子目录", "KE\n"):
            with self.assertRaises(ValueError):
                paper.render(self.date, [(label, self.index, self.pin)])
        for name in ("a b.exe", "工具.exe", "x" * 45):
            f = self.root / name
            f.write_bytes(b"fake")
            with self.assertRaises(ValueError):
                paper.render(self.date, [self.row], [(f, self.digest)])
        copy = self.root / "second.json"
        copy.write_bytes(self.index.read_bytes())
        second = ("Two", copy, self.pin)
        for row in [("two", self.index, self.pin), ("One", copy, self.pin)]:
            with self.assertRaises(ValueError):
                paper.render(self.date, [second, row])

    def test_sheet_limits_and_dates(self):
        for date in ("2026-02-30", "20261215", "2026-12-15T12:00"):
            with self.assertRaises(ValueError):
                paper.render(date, [self.row])
        rows, attachments = [], []
        for i in range(7):
            copy = self.root / f"inv{i}.json"
            copy.write_bytes(self.index.read_bytes())
            rows.append((f"KE{i}", copy, self.pin))
            other = self.root / f"tool{i}.txt"
            other.write_bytes(b"fake")
            attachments.append((other, self.digest))
        page = paper.render(self.date, rows[:6], attachments[:3])
        self.assertEqual(page.count("<article>"), 6)
        self.assertEqual(page.count('class="tool"'), 3)
        for inventories, tools in [([], []), (rows, []), (rows[:1], attachments[:4])]:
            with self.assertRaises(ValueError):
                paper.render(self.date, inventories, tools)

    def test_failed_validation_never_publishes(self):
        for name, pin in (("bad.html", "f" * 64), ("bad.txt", self.pin)):
            out = self.root / name
            args = [sys.executable, "-I", "-B", SCRIPT, "--inventory", "KE", self.index, pin,
                    "--edition", self.date, "--out", out]
            self.assertNotEqual(subprocess.run(args, capture_output=True).returncode, 0)
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
