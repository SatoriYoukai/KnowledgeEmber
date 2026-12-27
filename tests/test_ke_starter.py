"""Exercise the offline receiver, untrusted paths and all six read-only plans."""
from hashlib import sha256
from html.parser import HTMLParser
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_inputs
    import ke_starter as delivery
finally:
    sys.path.pop(0)
spec = importlib.util.spec_from_file_location("standalone_starter_check", ROOT / "starter/check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class Anchors(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []
        self.tags = set()

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        if tag == "a":
            self.urls.append(dict(attrs)["href"])


class StarterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch("socket.socket.connect", side_effect=AssertionError("network attempted")):
            cls.raw, cls.report = delivery.build()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "接手 01"
        with ZipFile(BytesIO(self.raw)) as z:
            z.extractall(self.root)

    def test_strict_decimal_limit_and_mit_notice(self):
        # ZIP_STORED keeps the exact padding length. Rebuild the fixed-width checksum table.
        tree = delivery.contents()
        for size in (999_999, 1_000_000, 1_000_001):
            data = tree.copy()
            del data["SHA256SUMS"]
            data["paper.txt"] += b" " * (size - len(self.raw))
            data["SHA256SUMS"] = delivery.sums(data)
            with self.subTest(size=size), patch.object(delivery, "contents", return_value=data):
                if size < 1_000_000:
                    self.assertEqual(len(delivery.build()[0]), size)
                else:
                    with self.assertRaisesRegex(ValueError, "one decimal MB"):
                        delivery.build()
        notice = delivery.pack.mit_notice()
        self.assertEqual(len(notice), 1491)
        self.assertEqual(sha256(notice).hexdigest(), "b87eb149349738efb3350ec8c846e0c85eadf7d2bc86c0c30744fcbe6d98ed2f")
        for prefix in ("", "take/", "seed/", "practice/", "readings/", "repair/"):
            self.assertEqual(tree[prefix + "LICENSE-MIT.txt"], notice)
        guide = tree["seed/AGENTS.md"].decode()
        self.assertIn(f"{delivery.seed.sow.TARGET_SIZE:,}", guide)
        self.assertIn(delivery.seed.sow.TARGET_SHA, guide)

    def test_repeatable_and_small(self):
        self.assertEqual(self.raw, delivery.build()[0])
        self.assertLess(len(self.raw), 995_000)  # Keep room below the decimal MB format limit.
        self.assertFalse(self.report["downloads"])
        self.assertFalse(self.report["originals_verified"])
        with ZipFile(BytesIO(self.raw)) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.namelist(), sorted(z.namelist()))
            self.assertEqual(len(set(z.namelist())), 88)
            self.assertFalse(any(s.lower().endswith((".pdf", ".gguf", ".zim", ".exe", ".zip")) for s in z.namelist()))
            self.assertEqual(z.read("pocket/core/KE.txt"), (ROOT/"core/KE.txt").read_bytes())

    def test_no_source_bound_data_in_plan(self):
        manifest = json.loads((self.root/"routes.json").read_bytes())
        self.assertFalse(manifest["includes_downloaded_assets"])
        self.assertEqual([i["key"] for i in manifest["routes"]], list(delivery.KITS))
        for row in manifest["routes"]:
            self.assertTrue((self.root/row["entry"]).is_file() and (self.root/row["instructions"]).is_file())
            raw = (self.root/row["folder"]/"SHA256SUMS").read_bytes()
            self.assertEqual(sha256(raw).hexdigest(), row["sha256sums"])
        a = Anchors()
        a.feed((self.root/"index.html").read_text(encoding="utf8"))
        self.assertFalse(a.tags & {"script", "iframe", "form", "img"})
        self.assertTrue(len(a.urls) >= 12)
        for target in a.urls:
            self.assertTrue((self.root/target).is_file())
            self.assertTrue((self.root/target).resolve().is_relative_to(self.root))

    def test_receipt_instructions_match_the_actual_bundle(self):
        doc = (ROOT/"docs/STARTER.md").read_text(encoding="utf8")
        manifest = json.loads((self.root/"routes.json").read_bytes())
        for key in ("sha256", "sha256sums"):
            self.assertIn(self.report[key], doc)
        for key in ("bytes", "unpacked_bytes"):
            self.assertIn(format(self.report[key], ","), doc)
        for row in manifest["routes"]:
            if row["cold_payload_bytes"]:
                self.assertIn(format(row["cold_payload_bytes"], ","), doc)
            for argv in row["plan_argv"]:
                self.assertIn(" ".join(argv), doc)
        self.assertIn(" ".join(manifest["offline_check_argv"]), doc)
        self.assertIn(" ".join(manifest["reader"]["plan_argv"]), doc)
        self.assertIn(format(manifest["reader"]["cold_payload_bytes"], ","), doc)
        reader_doc = (ROOT/"docs/READER.md").read_text(encoding="utf8")
        self.assertIn(" ".join(manifest["reader"]["plan_argv"]), reader_doc)
        self.assertIn(format(manifest["reader"]["cold_payload_bytes"], ","), reader_doc)
        self.assertIn("--verified-source-text .ke/map-text", reader_doc)

    def test_reader_inputs_match_all_six_source_modules(self):
        meta = json.loads((self.root/"routes.json").read_bytes())["reader"]
        args = meta["plan_argv"]
        names = args[args.index("--module")+1:args.index("--omit-map-pages")]
        self.assertEqual(names, ["ke-web", "ocr", "maps", "map-ui", "glyphs", "manuals"])
        catalog = ke_inputs.cat.read_catalog()
        source = ke_inputs.select({k: catalog[k] for k in names}, map_text=True)
        doc = json.loads((self.root/"take/plans.json").read_bytes())
        _, kit = ke_inputs.ke_fetch.select(doc, int(args[args.index("--capacity")+1]),
                                           modules=names, omit_map_pages=True)
        def inputs(selected):
            return {key: (item["bytes"], item["url"])
                    for key, item in ke_inputs.cat.downloads(selected).items()}
        self.assertEqual(inputs(kit), inputs(source))
        self.assertEqual(len(inputs(source)), meta["direct_count"])
        self.assertEqual(sum(n for n, _ in inputs(source).values()), meta["cold_payload_bytes"])

    def test_reject_modified_or_unsafe_zip(self):
        data = delivery.pack.archive(pocket=True)
        self.assertEqual(len(delivery.frozen("pocket", data)), 6)
        for key, value in [("../other", b"x"), ("index.html", b"fake"), ("a.pdf", b"bad")]:
            with ZipFile(BytesIO(data)) as z:
                files = {k: z.read(k) for k in z.namelist() if k != "core/index.html"}
            files[key] = value
            rewritten = BytesIO()
            with ZipFile(rewritten, "w") as out:
                for name, content in files.items():
                    info = ZipInfo(name)
                    info.external_attr = 0o100644 << 16
                    out.writestr(info, content)
            with self.assertRaises(ValueError):
                delivery.frozen("pocket", rewritten.getvalue())

    def test_read_only_commands_work_detached(self):
        def run(cmd):
            allowed = {"check.py", "practice/ke_practice.py", "readings/ke_readings.py",
                       "take/ke_fetch.py", "take/ke_map_text.py", "seed/ke_sow.py"}
            self.assertEqual(cmd[:3], ["python", "-I", "-B"])
            self.assertIn(cmd[3], allowed)
            if cmd[3] != "check.py":
                self.assertEqual(cmd[4], "plan")
                self.assertNotIn("fetch", cmd)
            got = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", *cmd[3:]],
                                 capture_output=True, timeout=20, cwd=self.root)
            self.assertEqual(got.returncode, 0, got.stderr)
            return json.loads(got.stdout)
        manifest = json.loads((self.root/"routes.json").read_bytes())
        checks = manifest["offline_check_argv"]
        start = run(checks + ["--sha256", self.report["sha256sums"]])
        self.assertTrue(start["external_pin_checked"] and start["ok"])
        n = 0
        for r in manifest["routes"]:
            for cmd in r["plan_argv"]:
                result = run(cmd)
                if cmd[3] == "take/ke_map_text.py":
                    self.assertEqual(result["text_bytes"], 37602)
                else:
                    self.assertEqual(result["remaining_bytes"], r["cold_payload_bytes"])
                n += 1
        self.assertEqual(n, 5)
        reader = manifest["reader"]
        self.assertTrue(reader["source_required_for_build"])
        self.assertFalse(reader["includes_regional_map"])
        self.assertEqual(reader["text_plan_argv"], next(
            r["plan_argv"][1] for r in manifest["routes"] if r["key"] == "take"))
        result = run(reader["plan_argv"])
        self.assertEqual(result["remaining_bytes"], reader["cold_payload_bytes"])
        self.assertEqual(result["download_count"], reader["direct_count"])
        self.assertEqual(start, run(checks + ["--sha256", self.report["sha256sums"]]))

    def test_check_updated_pages_and_unknown_files(self):
        self.assertEqual(check.inspect(self.root)["files"], 88)
        with self.assertRaisesRegex(ValueError, "External pin"):
            check.inspect(self.root, "0"*64)
        extra = self.root/"未填写"
        extra.mkdir()
        with self.assertRaises(ValueError):
            check.inspect(self.root)
        extra.rename(self.home/"extra")
        data = self.root/"private.txt"
        data.write_text("example", encoding="ascii")
        with self.assertRaises(ValueError):
            check.inspect(self.root)
        data.rename(self.home/"outside.txt")
        (self.root/"pocket/core/KE.txt").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Changed file"):
            check.inspect(self.root)

    def test_alias_refused(self):
        os.link(self.root/"AGENTS.md", self.home/"other.md")
        with self.assertRaises(ValueError):
            check.inspect(self.root)

    def test_missing_member_and_path_traversal(self):
        (self.root/"check.py").rename(self.home/"check.py")
        with self.assertRaisesRegex(ValueError, "Missing file"):
            check.inspect(self.root)
        sums = self.root/"SHA256SUMS"
        sums.write_bytes(sums.read_bytes().replace(b"  check.py", b"  ../check.py"))
        with self.assertRaises(ValueError):
            check.inspect(self.root)

    def test_only_new_destination_and_trusted_digest(self):
        out = self.home/"kit.zip"
        with self.assertRaises(ValueError):
            delivery.make(out, "0"*64)
        self.assertFalse(out.exists())
        self.assertEqual(self.report, delivery.make(out, self.report["sha256"]))
        with self.assertRaises(FileExistsError):
            delivery.make(out, self.report["sha256"])
        self.assertEqual(self.raw, out.read_bytes())


if __name__ == "__main__":
    unittest.main()
