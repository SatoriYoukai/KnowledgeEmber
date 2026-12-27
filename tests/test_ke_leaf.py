"""Test the printed text format with no renderer, phone or third-party decoder."""
from base64 import b64decode
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_leaf as leaf
    import ke_leaf_print as sheet
finally:
    sys.path.pop(0)


class LeafTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = (ROOT / "core/KE.txt").read_bytes()
        cls.frames = dict(enumerate(leaf.encode(cls.book), 1))

    def test_roundtrip_and_human_readable_text(self):
        self.assertEqual(9961, len(self.book))
        self.assertEqual(leaf.BOOK_SHA256, hashlib.sha256(self.book).hexdigest())
        self.assertEqual(12, len(self.frames))
        body = []
        for i in range(1, 12):
            head, text = self.frames[i].decode().split("\n", 1)
            self.assertEqual(f"KE2/{i:02}/44C817F7/{leaf.DIGESTS[i-1]}", head)
            self.assertTrue(text.endswith("\nEND KE2"))
            body.append(text.removesuffix("END KE2"))
        self.assertEqual(self.book, "".join(body).encode())
        self.assertTrue(self.frames[12].isascii())
        self.assertEqual(leaf.recover(self.frames)[0], self.book)

    def test_edited_or_private_copy_cannot_be_printed(self):
        for data in [self.book+b"x", self.book.replace(b"\n", b"\r\n"), self.book[:-1]]:
            with self.assertRaises(ValueError):
                leaf.encode(data)

    def test_any_one_missing_or_unreadable(self):
        for i, data in self.frames.items():
            for damaged in [None, data[2:], data[:-1], data[:41]+b"!"+data[42:],
                            data[:50]+b"\xff"+data[51:], b"0"*4097, self.frames[1+i % 12]]:
                with self.subTest(i=i, variant=damaged and damaged[:8]):
                    selected = self.frames.copy()
                    if damaged is None:
                        del selected[i]
                    else:
                        selected[i] = damaged
                    book, report = leaf.recover(selected)
                    self.assertEqual(book, self.book)
                    self.assertEqual(report["repaired"], i if i < 12 else None)
                    self.assertEqual(report["valid_frames"], 11)
                    self.assertEqual(report["unavailable"], [i])

    def test_each_pair_lost_or_swapped_is_rejected(self):
        for i in self.frames:
            for j in range(i+1, 13):
                items = self.frames.copy()
                items[i], items[j] = items[j], items[i]
                with self.assertRaisesRegex(ValueError, f"{i:02}, {j:02}"):
                    leaf.recover(items)
                del items[i], items[j]
                with self.assertRaisesRegex(ValueError, f"{i:02}, {j:02}"):
                    leaf.recover(items)

    def test_unknown_numbers_and_noncanonical_parity(self):
        for key in [0, 13, "12", False]:
            with self.assertRaises(ValueError):
                leaf.recover({**self.frames, key: b""})
        with self.assertRaises(ValueError):
            leaf._read_frame(12, self.frames[12]+b"=")
        with patch.object(leaf, "BOOK_SHA256", leaf.BOOK_SHA256[:8]+"0"*56):
            with self.assertRaisesRegex(ValueError, "Full handbook"):
                leaf.recover(self.frames)

    def test_exact_whitespace_after_bom_and_crlf(self):
        received = {i: b"\xef\xbb\xbf\r\n"+v.replace(b"\n", b"\r\n")+b"\r\n"
                    for i, v in self.frames.items()}
        raw, report = leaf.recover(received)
        self.assertEqual(report["valid_frames"], 12)
        self.assertEqual(raw, self.book)

    def test_display_text_equal_and_print_only_blank(self):
        with patch.object(sheet, "make_codes", return_value=["test"]*12):
            html = sheet.render(None)
        self.assertEqual(html.count("<article>"), 12)
        self.assertEqual(html.count("<pre><span>"), 11)
        self.assertNotIn("<script", html)
        self.assertNotIn("https:", html)
        self.assertIn(leaf.BOOK_SHA256.upper(), html)
        self.assertNotIn("@@", html)

    def test_reject_unverified_wheel_and_wrong_grid(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp)/sheet.WHEEL
            for n in (42, sheet.WHEEL_BYTES):
                f.write_bytes(bytes(n))
                with self.assertRaises(ValueError):
                    sheet.make_codes(f, [])
        with self.assertRaises(ValueError):
            sheet._image([[True]])
        png = b64decode(sheet._image([[False]*137]*137))
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")

    def _load(self, root):
        scans = root / "扫码 副本"
        scans.mkdir()
        for i, raw in self.frames.items():
            (scans/f"{i:02}.txt").write_bytes(raw)
        return scans

    def test_new_file_only_and_no_alias_or_directory_escapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = self._load(root)
            (src/"other.txt").write_bytes(b"unrelated file")
            self.assertFalse(leaf.from_folder(src)["written_and_verified"])
            dst = root/"KE.txt"
            self.assertTrue(leaf.from_folder(src, dst)["written_and_verified"])
            self.assertEqual(self.book, dst.read_bytes())
            for path in [dst, src/"new.txt", root/"x:stream.txt", root/"new.html", src/".."/"x.txt"]:
                with self.assertRaises(ValueError):
                    leaf.from_folder(src, path)
            self.assertFalse((root/"x.txt").exists())
            self.assertEqual(self.book, dst.read_bytes())
            self.assertEqual((src/"other.txt").read_bytes(), b"unrelated file")

    def test_hard_link_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = self._load(root)
            os.link(src/"01.txt", root/"also.txt")
            with self.assertRaises(ValueError):
                leaf.from_folder(src)

    def test_symlink_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = self._load(root)
            alias = root/"alias"
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(src), str(alias))
            else:
                alias.symlink_to(src, target_is_directory=True)
            with self.assertRaises(ValueError):
                leaf.from_folder(alias)

    def test_detached_cli_and_failure_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = self._load(root)
            shutil.copyfile(ROOT/"scripts/ke_leaf.py", root/"ke_leaf.py")
            def invoke(name):
                return subprocess.run([sys.executable, "-I", "-B", "ke_leaf.py", src.name, "--out", name],
                                      cwd=root, capture_output=True, check=False)
            (src/"05.txt").write_bytes(b"unreadable")
            r = invoke("new.txt")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["repaired"], 5)
            self.assertEqual((root/"new.txt").read_bytes(), self.book)
            (src/"12.txt").write_bytes(b"unreadable")
            r = invoke("failed.txt")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn(b"05, 12", r.stderr)
            self.assertFalse((root/"failed.txt").exists())


if __name__ == "__main__":
    unittest.main()
