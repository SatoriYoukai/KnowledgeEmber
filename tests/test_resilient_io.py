"""Managed handoff and link boundary checks with real directories."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).absolute().parents[1] / "scripts"))
import resilient_io as rio


def junction(src, alias):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(src), str(alias))
    else:
        alias.symlink_to(src, target_is_directory=True)


class SyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src, self.dst = self.root / "src", self.root / "dst"
        for folder in (self.src, self.dst):
            folder.mkdir()
        (self.dst / "index.html").write_bytes(b"old")
        (self.src / "guide.html").write_bytes(b"new")
        self.manifest = self.root / "handoff.json"
        data = {"handoff_id": "wave2", "files": {"guide.html": hashlib.sha256(b"new").hexdigest()}}
        self.manifest.write_text(json.dumps(data), encoding="utf8")
        self.options = dict(managed_files=["index.html", "guide.html"], delete_stale=True,
                            handoff_id="wave2", source_manifest=self.manifest,
                            manifest_sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest())

    def test_unmanaged_overwrite_and_private_tree(self):
        (self.src / "index.html").write_bytes(b"bad")
        with self.assertRaises(ValueError):
            rio.sync_tree(self.src, self.dst)
        self.assertEqual((self.dst / "index.html").read_bytes(), b"old")
        (self.src / "index.html").unlink()
        for name in (".ke", "logs", "user", "work"):
            (self.src / name).mkdir()
            (self.src / name / "private").write_bytes(b"private")
        self.assertEqual(rio.sync_tree(self.src, self.dst)["copied"], 1)
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()), ["guide.html", "index.html"])

    def test_only_trusted_matching_handoff_can_replace_or_prune(self):
        (self.dst / "personal").write_bytes(b"retain")
        (self.dst / "guide.html").write_bytes(b"stale")
        for override in (dict(manifest_sha256=None), dict(handoff_id="other"), dict(manifest_sha256="0"*64),
                         dict(managed_files=["index.html"])):
            with self.assertRaises(ValueError):
                rio.sync_tree(self.src, self.dst, **(self.options | override))
            self.assertEqual((self.dst / "guide.html").read_bytes(), b"stale")
            self.assertTrue((self.dst / "index.html").exists())
        result = rio.sync_tree(self.src, self.dst, **self.options)
        self.assertEqual((result["copied"], result["removed"]), (1, 1))
        self.assertEqual((self.dst / "guide.html").read_bytes(), b"new")
        self.assertEqual((self.dst / "personal").read_bytes(), b"retain")

    def test_empty_corrupt_or_truncated_source_preserves_old_release(self):
        for name in ("only.tmp", "only.txt", "guide.html"):
            (self.src / "guide.html").unlink(missing_ok=True)
            (self.src / name).write_bytes(b"wrong")
            with self.assertRaises(ValueError):
                rio.sync_tree(self.src, self.dst, **self.options)
            self.assertEqual((self.dst / "index.html").read_bytes(), b"old")
            (self.src / name).unlink()

    def test_ancestor_links_are_refused_before_resolution(self):
        alias = self.root / "alias"
        junction(self.root, alias)
        for pair in ((alias / "src", self.dst), (self.src, alias / "dst")):
            with self.assertRaises(ValueError):
                rio.sync_tree(*pair, **self.options)
        with self.assertRaises(ValueError):
            rio.atomic_write_bytes(alias / "dst/index.html", b"bad")
        self.assertEqual((self.dst / "index.html").read_bytes(), b"old")
