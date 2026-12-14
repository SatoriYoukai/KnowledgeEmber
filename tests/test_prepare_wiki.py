import importlib.util
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prepare-wiki.py"
spec = importlib.util.spec_from_file_location("prepare_wiki", SCRIPT)
wiki = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wiki)
NS = {"m": "urn:ietf:params:xml:ns:metalink"}


class WikiMetadataTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="ke-wiki-test-")
        self.root = Path(self.temporary.name).resolve()
        self.addCleanup(self.temporary.cleanup)
        patch = mock.patch.object(wiki, "STAGING", self.root)
        patch.start()
        self.addCleanup(patch.stop)
        self.sha = self.root / "zim.sha256"
        self.sha.write_text(wiki.ZIM_SHA256 + "  " + wiki.ZIM_NAME, encoding="utf-8")
        self.md5 = self.root / "tools.md5"
        self.md5.write_text(wiki.TOOLS_MD5 + "  " + wiki.TOOLS_NAME, encoding="utf-8")
        self.meta = self.root / "original.meta4"

    def test_cli_plan_from_another_directory_leaves_disk_alone(self):
        root = self.root / "portable work"
        conf = ["--staging", str(root / "stage"), "--asset-store", str(root / "assets"),
                "--destination", str(root / "output"), "--plan"]
        for script, flags in [(SCRIPT, conf), (SCRIPT.parent / "prepare-kiwix-ucrt64.py", conf),
                              (SCRIPT.parent / "validate-kiwix-zim.py",
                               ["--runtime", str(root / "bin"), "--asset-store", str(root / "assets"),
                                "--reports", str(root / "reports"), "--plan"])]:
            with self.subTest(script=script):
                result = subprocess.run([sys.executable, "-B", str(script), *flags],
                                        cwd=self.root, capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                info = json.loads(result.stdout)
                self.assertTrue(Path(info.get("staging", info.get("runtime"))).is_relative_to(root))
                self.assertFalse(root.exists())

    def test_cli_blocks_overlap_without_preparing(self):
        root = self.root / "fresh"
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--staging", str(root),
                                 "--asset-store", str(root / "cache"), "--plan"],
                                cwd=self.root, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(root.exists())

    def test_linked_partial_rejected_before_tools_run(self):
        other = self.root / "other"
        other.write_bytes(b"unchanged")
        import os
        try:
            os.link(other, self.root / wiki.ZIM_NAME)
        except OSError as error:
            self.skipTest(f"Hardlinks unavailable on this test volume: {error}")
        with mock.patch.object(wiki, "STORE", self.root / "cache"), mock.patch.object(
                wiki.subprocess, "run", side_effect=AssertionError("Must not run fsutil")):
            with self.assertRaisesRegex(ValueError, "unshared"):
                wiki.prepare_zim("unused", "unused")
        self.assertEqual(other.read_bytes(), b"unchanged")

    def metadata(self, extra_file="", sha=None):
        self.meta.write_text(
            '<metalink xmlns="urn:ietf:params:xml:ns:metalink">'
            '<origin dynamic="true">https://publisher.example/refresh.meta4</origin>'
            f'<file name="{wiki.ZIM_NAME}"><size>{wiki.ZIM_BYTES}</size>'
            f'<hash type="sha-256">{sha or wiki.ZIM_SHA256}</hash>'
            '<pieces length="4194304" type="sha-1"><hash>abc</hash></pieces>'
            '<url>https://mirror.example/fixed.zim</url>'
            '<url>ftp://mirror.example/fixed.zim</url>'
            '<url>https://user:password@mirror.example/fixed.zim</url>'
            '<metaurl mediatype="torrent">https://publisher.example/file.torrent</metaurl>'
            '</file>' + extra_file + '</metalink>', encoding="utf-8")

    def check(self):
        with mock.patch.object(wiki, "fetch_metadata", side_effect=[self.sha, self.meta, self.md5]):
            return wiki.check_metadata("unused-curl")

    def test_filter_is_single_fixed_file_with_https_mirrors_only(self):
        self.metadata()
        _, filtered = self.check()
        root = ET.parse(filtered).getroot()
        self.assertEqual([child.tag for child in root], ["{urn:ietf:params:xml:ns:metalink}file"])
        entry = root.find("m:file", NS)
        self.assertEqual([url.text for url in entry.findall("m:url", NS)],
                         ["https://mirror.example/fixed.zim"])
        self.assertEqual(entry.findall("m:metaurl", NS), [])
        self.assertIsNotNone(entry.find("m:pieces", NS))

    def test_extra_files_are_rejected(self):
        self.metadata(extra_file='<file name="other.zim"><size>1</size></file>')
        with self.assertRaisesRegex(ValueError, "exactly the locked ZIM"):
            self.check()

    def test_mismatched_whole_file_sha_is_rejected(self):
        self.metadata(sha="0" * 64)
        with self.assertRaisesRegex(ValueError, "locked size or SHA-256"):
            self.check()

    def license_receipt(self, filename="COPYING", sha256=None):
        content = b"license text\n"
        (self.root / "COPYING").write_bytes(content)
        receipt = {"files": [{"file": filename, "bytes": len(content),
                               "sha256": sha256 or hashlib.sha256(content).hexdigest()}]}
        (self.root / "SOURCES.json").write_text(json.dumps(receipt), encoding="utf-8")

    def test_license_copy_uses_verified_whitelist(self):
        self.license_receipt()
        (self.root / "unlisted-private-work").write_text("exclude", encoding="utf-8")
        destination = self.root / "distribution"
        wiki.copy_license_materials(self.root, destination)
        self.assertEqual({entry.name for entry in destination.iterdir()}, {"COPYING", "SOURCES.json"})
        self.assertEqual((destination / "COPYING").read_bytes(), b"license text\n")

    def test_license_copy_rejects_hash_mismatch_before_writing(self):
        self.license_receipt(sha256="0" * 64)
        destination = self.root / "distribution"
        with self.assertRaisesRegex(ValueError, "differs from its source receipt"):
            wiki.copy_license_materials(self.root, destination)
        self.assertFalse(destination.exists())

    def test_license_copy_rejects_escaping_and_work_paths(self):
        for filename in ("../outside", "gnupg/pubring.kbx", "incomplete.tar.gz.partial"):
            with self.subTest(filename=filename):
                self.license_receipt(filename=filename)
                with self.assertRaisesRegex(ValueError, "Invalid license distribution path"):
                    wiki.copy_license_materials(self.root, self.root / "distribution")


if __name__ == "__main__":
    unittest.main()
