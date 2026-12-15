"""A separated, pinned attachment list is independent of every sealed edition."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_pins as pins
finally:
    sys.path.pop(0)


def row(name, data=b"KE"):
    return f"{sha256(data).hexdigest()}  {len(data):>13}  {name}"


TITLE = "智识火种 v0.2　校验附表　2026-12-15\r\n说明\r\n\r\n"


class Pins(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name).resolve()
        self.folder = self.base / "单独核对"
        self.folder.mkdir()
        (self.folder / "工具").mkdir()
        self.one = self.folder / "工具/验盘 工具.txt"
        self.one.write_bytes(b"KE")
        self.two = self.folder / "empty"
        self.two.touch()
        self.table = self.base / "KE-PINS.txt"
        self.first = "工具/验盘 工具.txt"
        self.store([row(self.first), row("empty", b""), row("[独立纠错]/empty", b"Q"),
                    row("[另存构建件]/a.zip"), row("[外置社区版]/release-manifest.json")])

    def store(self, rows, title=TITLE):
        raw = (title + "\r\n".join(rows) + "\r\n").encode("utf-8-sig")
        self.table.write_bytes(raw)
        self.pin = sha256(raw).hexdigest()

    def run_check(self, **options):
        return pins.check(self.folder, self.table, self.pin.upper(), **options)

    def test_multiple_roots_selected_one_at_a_time(self):
        result = self.run_check(exact=True)
        self.assertEqual((result["listed"], result["checked"], result["checked_bytes"]), (2, 2, 2))
        self.assertTrue(result["exact_tree"])
        self.two.write_bytes(b"Q")
        self.assertEqual(self.run_check(group="recovery")["checked"], 1)
        self.assertRaises(ValueError, self.run_check)
        self.assertEqual(self.run_check(files=[self.first])["checked"], 1)

    def test_untrusted_table_rejected_before_selection_or_payload(self):
        self.table.write_bytes(self.table.read_bytes().replace(b"\r\n", b"\n"))
        with mock.patch.object(pins, "closed_tree", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "list SHA-256"):
                self.run_check(exact=True)

    def test_same_size_corruption_missing_and_growth(self):
        self.one.write_bytes(b"EK")
        self.assertRaisesRegex(ValueError, "SHA-256", self.run_check)
        self.one.write_bytes(b"KE ")
        self.assertRaisesRegex(ValueError, "length", self.run_check)
        self.one.unlink()
        self.assertRaises(OSError, self.run_check)
        self.assertRaises(ValueError, self.run_check, exact=True)

    def test_closed_subset_rejects_extras_without_listing_them(self):
        extra = self.folder / "private-name"
        for is_dir in (True, False):
            if is_dir:
                extra.mkdir()
            else:
                extra.write_bytes(b"private")
            self.run_check()
            with self.assertRaises(ValueError) as err:
                self.run_check(exact=True)
            self.assertNotIn(extra.name, str(err.exception))
            if is_dir:
                extra.rmdir()
            else:
                extra.unlink()
        self.assertRaises(ValueError, self.run_check, exact=True, files=["empty"])

    def test_compact_table_must_be_kept_away_from_an_exact_folder(self):
        self.store([row(self.first)], title="")
        self.two.unlink()
        self.assertTrue(self.run_check(exact=True)["ok"])
        self.assertRaises(ValueError, self.run_check, group="recovery")
        self.table = self.table.rename(self.folder / "list.txt")
        self.run_check()
        self.assertRaises(ValueError, self.run_check, exact=True)

    def test_format_errors_and_aliases_rejected_even_outside_selection(self):
        for problem in ([""], ["no"], [row("empty"), row("EMPTY")], [row("a"), row("a/b")],
                        [row("a/./b")], [row("[unknown]/test")], [row("[独立纠错]/../x")],
                        [row("a/link:stream")], [row(".git/x")], [row("a/user/x")], [row("a/NUL.txt")],
                        [row("a/é"), row("a/e\u0301")], [row("a/def\u202e.txt")],
                        [row("a/ y")], [row("a\\y")], [row("a\x00k")]):
            with self.subTest(problem=problem):
                self.store([row(self.first), *problem])
                self.assertRaises(ValueError, self.run_check, files=[self.first])
        self.store([row(self.first)], TITLE.replace("说明", row("hidden")))
        self.assertRaises(ValueError, self.run_check)

    def test_explicit_selection_must_be_nonempty_unique_and_spelled_exactly(self):
        for files in ([], ["empty", "empty"], ["Empty"], ["工具"], ["../empty"], ["*"]):
            self.assertRaises(ValueError, self.run_check, files=files)

    def test_linked_attachments_blocked(self):
        try:
            os.link(self.one, self.base / "linked")
        except OSError:
            self.skipTest("Cannot create a hard link on this volume")
        self.assertRaises(ValueError, self.run_check, exact=True)
        self.assertRaises(ValueError, self.run_check)

    def test_isolated_cli_and_larger_than_one_buffer(self):
        raw = b"123456" * 120000
        self.one.write_bytes(raw)
        self.store([row(self.first, raw), row("empty", b"")], title="")
        command = [sys.executable, "-I", "-B", str(ROOT / "scripts/ke_pins.py"), "--list", str(self.table),
                   "--root", ".", "--sha256", self.pin, "--exact"]
        success = subprocess.run(command, cwd=self.folder, capture_output=True, check=True)
        self.assertEqual(json.loads(success.stdout)["checked_bytes"], len(raw))
        self.assertEqual(subprocess.run(command + ["--file", "empty"], cwd=self.folder, capture_output=True).returncode, 2)


if __name__ == "__main__":
    unittest.main()
