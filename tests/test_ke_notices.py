"""A missing reference and an intentionally unlisted attachment have different outcomes."""
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_notices as notices
finally:
    sys.path.pop(0)

HASH = lambda data: sha256(data).hexdigest()
DUPLICATE = "licenses/cuda-12.4/EULA.html"
ACTIVE = "build-scripts/scripts/prepare-kiwix-ucrt64.py"
TEXT = "resources/ocr/licenses/UPSTREAM_INPUTS.json"


class Navigation(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.tags = set()

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        if tag == "a":
            self.links.append(unquote(dict(attrs)["href"]))


class NoticesTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.temp = Path(t.name).resolve()
        self.root = self.temp / "测试 副本 # 1"
        self.root.mkdir()
        self.path = self.temp / "manifest.json"
        self.out = self.temp / "本版附件.html"
        shutil.copyfile(ROOT / notices.INDEX, self.root / notices.INDEX)
        for item in (DUPLICATE, ACTIVE, TEXT):
            p = self.root / item
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"not a script\n")
        self.inventory()

    def inventory(self):
        entries = []
        for item in self.root.rglob("*"):
            if not item.is_file():
                continue
            data = item.read_bytes()
            entries.append(dict(path=item.relative_to(self.root).as_posix(), bytes=len(data),
                                sha256=HASH(data), chunks=[HASH(data)]))
        self.path.write_text(json.dumps(dict(format=notices.fs.FORMAT, chunk_bytes=notices.fs.CHUNK_BYTES,
                                             files=entries)), encoding="utf8")
        self.pin = HASH(self.path.read_bytes())

    def test_only_the_verified_paths_are_offered(self):
        shadow = self.root / "assets.json"
        shadow.write_text("private record", encoding="ascii")
        result = notices.run(self.root, self.path, self.pin, self.out)
        self.assertEqual((result["checked_links"], result["checked_attachments"], result["not_listed"]), (4, 3, 94))
        self.assertEqual(result["total_links"], 98)
        self.assertNotIn(str(self.temp), json.dumps(result))
        self.assertEqual(HASH(self.out.read_bytes()), result["html_sha256"])
        text = self.out.read_text(encoding="utf8")
        p = Navigation()
        p.feed(text)
        self.assertEqual(p.links, [self.root.name + "/" + s for s in (notices.INDEX, TEXT)])
        for link in p.links:
            self.assertTrue((self.temp / link).is_file())
        self.assertFalse(p.tags & {"img", "iframe", "script", "form", "object"})
        self.assertNotIn("private record", text)
        self.assertEqual(text.count(DUPLICATE), 1)
        self.assertEqual(text.count(ACTIVE), 1)
        self.assertIn("default-src 'none'", text)
        with self.assertRaises(FileExistsError):
            notices.run(self.root, self.path, self.pin, self.out)

    def test_missing_listed_file_is_an_error(self):
        (self.root / TEXT).rename(self.temp / "held")
        with self.assertRaisesRegex(ValueError, "attachment failed"):
            notices.run(self.root, self.path, self.pin, self.out)
        self.assertFalse(self.out.exists())

    def test_corruption_and_bad_pin_fail_closed(self):
        p = self.root / ACTIVE
        p.write_bytes(b"bad" + p.read_bytes()[3:])
        for pin in ("0" * 64, self.pin):
            with self.assertRaises(ValueError):
                notices.run(self.root, self.path, pin, self.out)
        self.assertFalse(self.out.exists())

    def test_changed_index_is_not_parsed_even_if_reinventoried(self):
        (self.root / notices.INDEX).write_bytes(b"[a](../../other)")
        self.inventory()
        with self.assertRaisesRegex(ValueError, "matching notices"):
            notices.run(self.root, self.path, self.pin, self.out)
        self.assertFalse(self.out.exists())

    def test_output_beside_copy_only(self):
        for name in [self.root / "self.html", self.temp / "bad.zip"]:
            with self.assertRaises(ValueError):
                notices.run(self.root, self.path, self.pin, name)
            self.assertFalse(name.exists())

    def test_alias_of_a_listed_file_is_refused(self):
        try:
            os.link(self.root / TEXT, self.temp / "alias")
        except OSError as ex:
            self.skipTest(str(ex))
        with self.assertRaises(ValueError):
            notices.run(self.root, self.path, self.pin, self.out)
        self.assertFalse(self.out.exists())

    def test_partial_weight_set_cannot_count_as_present(self):
        rows = list(notices.MARKERS["35B 三片权重"])
        self.assertIn("35B 三片权重", notices.declared(rows[:-1])["some_listed"])
        self.assertIn("35B 三片权重", notices.declared(rows)["all_listed"])
        self.assertIn("35B 三片权重", notices.declared(["licenses/qwen4-35b-a3b/LICENSE"])["none_listed"])
        self.assertIn("27B 权重", notices.declared(["models/qwen-27b-mmproj.gguf"])["none_listed"])

    def test_isolated_cli_has_no_write_by_default(self):
        call = [sys.executable, "-I", "-B", ROOT / "scripts/ke_notices.py", "--root", self.root,
                "--manifest", self.path, "--sha256", self.pin]
        p = subprocess.run(call, cwd=self.temp, capture_output=True, timeout=15)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), notices.audit(self.root, self.path, self.pin))
        self.assertEqual(set(self.temp.iterdir()), {self.root, self.path})
        p = subprocess.run(call[:-1] + ["f" * 64], cwd=self.temp, capture_output=True, timeout=15)
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(p.stdout)


if __name__ == "__main__":
    unittest.main()
