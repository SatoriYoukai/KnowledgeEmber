"""No internet or existing release is required for these tests."""

from hashlib import sha256
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_text_index as index
finally:
    sys.path.pop(0)


class TextIndexTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "新 资料"
        shutil.copytree(ROOT / "core", self.root / "core")
        self.out = self.base / "原件定位.txt"

    def test_core_and_private_data(self):
        (self.root / "private.txt").write_text("PRIVATE", encoding="utf8")
        index.write(self.root, self.out)
        raw = self.out.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        body = raw.decode("utf-8-sig")
        self.assertIn("[05] 停电纸笔课", body)
        self.assertIn("未装机构原文", body)
        for term in ("PRIVATE", str(self.root), "practice/", "http"):
            self.assertNotIn(term, body)
        with self.assertRaises(FileExistsError):
            index.write(self.root, self.out)
        self.assertEqual(raw, self.out.read_bytes())

    def test_invalid_target_or_broken_input(self):
        for name in (self.root / "new.txt", self.root / "core" / "new.txt", self.base / "index.html"):
            with self.assertRaises(ValueError):
                index.write(self.root, name)
            self.assertFalse(name.exists())
        (self.root / "core/KE.txt").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            index.write(self.root, self.out)
        self.assertFalse(self.out.exists())

    def test_only_available_approved_items_and_date_kind(self):
        (self.root / "resources/manuals").mkdir(parents=True)
        rows = [{"id": "nema-supplies", "title": "目录例题", "language": "简体中文", "issuer": "NEMA",
                 "date_kind": "retrieved", "scope": "新西兰情境", "date": "2026-11-10",
                 "href": "originals/nema-supplies.html", "status": "available"},
                {"id": "cdc-104068", "status": "reference_pending"},
                {"id": "user", "status": "available", "href": "user/private.txt"}]
        with patch.object(index.search, "_verified_catalog", return_value={"items": rows}):
            body = index.render(self.root)
        self.assertIn("新西兰 NEMA　获取于 2026-11-10", body)
        self.assertIn("resources/manuals/originals/nema-supplies.html", body)
        self.assertNotIn("private", body)
        self.assertNotIn("cdc-104068", body)
        with patch.object(index.search, "_verified_catalog", side_effect=ValueError("broken")):
            with self.assertRaisesRegex(ValueError, "broken"):
                index.write(self.root, self.out)
        self.assertFalse(self.out.exists())

    def test_practice_pages_come_from_locks(self):
        folder = self.root / "practice"
        (folder / "pdf").mkdir(parents=True)
        kit = index.static.pack.practice_contents()
        for name in ("KE.txt", "references.json"):
            (folder / name).write_bytes(kit[name])
        rows = index.static.practice.references(index.cat, kit)
        for key, row in rows.items():
            data = key.encode("ascii")
            row.update(bytes=len(data), sha256=sha256(data).hexdigest())
            (folder / row["seed"]).write_bytes(data)
        with patch.object(index.static.practice, "references", return_value=rows):
            body = index.render(self.root)
            self.assertIn("practice/pdf/classic.pdf　电子第 1、3、4 页", body)
            self.assertEqual(body.count("  practice/pdf/"), 6)
            (folder / "pdf/zj.pdf").write_bytes(b"zz")
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                index.write(self.root, self.out)
            self.assertFalse(self.out.exists())
            (folder / "references.json").write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "length mismatch"):
                index.write(self.root, self.out)


if __name__ == "__main__":
    unittest.main()
