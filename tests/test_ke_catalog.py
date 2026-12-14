"""Offline tests for direct downloads, partial recovery, build inputs and scope."""

import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ke_catalog", ROOT / "scripts/ke_catalog.py")
catalog = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(catalog)


class Remote:
    def __init__(self, data, status=200, headers=None, url="https://mirror.example/payload"):
        self.data, self.status, self.url = data, status, url
        self.headers = headers if headers is not None else {"Content-Length": str(len(data))}
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        body = io.BytesIO(self.data)
        body.geturl = lambda: self.url
        body.headers, body.status = self.headers, self.status
        return body


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache, self.work = self.root / "cache", self.root / "work"
        self.cache.mkdir()
        self.body = b"0123456789"
        self.row = {
            "kind": "download", "id": "sample", "url": "https://mirror.example/test",
            "bytes": len(self.body), "sha256": hashlib.sha256(self.body).hexdigest(),
            "seed": "staging/example/one.zip",
        }
        self.selection = {"example": {"inputs": [self.row]}}
        self.target = self.cache / catalog.cache_name(self.row)
        self.partial = self.target.with_suffix(".part")

    def test_catalog_matches_release_and_source_locks(self):
        modules = catalog.read_catalog()
        self.assertEqual(set(modules), {"wiki", "kiwix", "maps", "glyphs", "map-ui",
                                         "ocr", "manuals", "whisper", "codex", "ke-web"})
        self.assertEqual(len(catalog.downloads(modules)), 256)
        self.assertEqual(catalog.plan(modules)["download_bytes"], 28_533_149_365)
        wiki = json.loads((ROOT / "config/wiki-content-windows-x64.json").read_bytes())
        archive = modules["wiki"]["inputs"][0]
        self.assertEqual(archive["url"], wiki["source"])
        self.assertEqual(archive["sha256"], wiki["sha256"])
        self.assertEqual(archive["bytes"], wiki["bytes"])
        msys = json.loads((ROOT / "config/kiwix-ucrt64-inputs.json").read_bytes())
        inputs = {s["url"]: s for s in modules["kiwix"]["inputs"]}
        for row in [*msys["packages"], *msys["upstream_sources"]]:
            self.assertEqual(inputs[row["url"]]["sha256"], row["sha256"])
        for row in msys["runtime_sources"]:
            self.assertTrue(inputs[row["source_url"]]["kiwix_source"])
        for address in [r["url"] for r in msys["packages"]] + [r["source_url"] for r in msys["runtime_sources"]]:
            self.assertIn(address + ".sig", inputs)

    def test_closure_preserves_original_build_records(self):
        base = ROOT / "config/kiwix-crt-headers-closure"
        manifest = json.loads((base / "publication-whitelist.json").read_bytes())
        self.assertEqual(len(manifest["files"]), 15)
        for record in manifest["files"]:
            self.assertEqual(record["target"], "sources/msys2/crt-headers-closure/" + record["file"])
            catalog.verify_file(base / record["file"], record)
        for package in json.loads((base / "mapping.json").read_bytes())["packages"]:
            recipe = package["recipe"]
            catalog.verify_file(base / recipe["path"], recipe)
            info = (base / package["build_info"]["path"]).read_text(encoding="utf8").splitlines()
            self.assertIn("pkgbuild_sha256sum = " + recipe["sha256"], info)

    def test_bulk_map_and_manual_snapshots_are_excluded(self):
        modules = catalog.read_catalog()
        files = catalog.downloads(modules)
        self.assertFalse(any(row["url"].endswith(".pmtiles") for row in files.values()))
        self.assertEqual(len(catalog.downloads({"manuals": modules["manuals"]})), 4)
        self.assertEqual(sum(row["kind"] == "archive" for row in modules["manuals"]["inputs"]), 16)
        self.selection["example"]["inputs"].append({"kind": "range"})
        self.assertEqual(catalog.downloads(self.selection), {self.target.name: self.row})

    def test_plan_rejects_unsafe_parameters(self):
        for name in ("", "x../one", "a/b/", "../secret", "a/CON.txt", "a/../b", "/test",
                     "foo\\bar", "x/AUX", "C:/test", "x:stream"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                catalog.relative(name)
        for url in ("http://example.org", "file:///tmp", "https://a:p@example.org",
                    "https://example.org:8080", "https://example.org/#x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                catalog.https(url)
        with self.assertRaises(ValueError):
            catalog.pairs([("a", 1), ("a", 2)])

    def test_budget_before_network(self):
        remote = Remote(self.body)
        with self.assertRaisesRegex(ValueError, "budget"):
            catalog.fetch(self.selection, self.cache, 9, remote)
        self.assertEqual(remote.requests, [])
        self.assertFalse(any(self.cache.iterdir()))

    def test_verified_reuse_and_seed_preserves_changes(self):
        remote = Remote(self.body)
        self.assertEqual(catalog.fetch(self.selection, self.cache, 10, remote), 10)
        self.assertEqual(catalog.fetch(self.selection, self.cache, 0, remote), 0)
        self.assertEqual(len(remote.requests), 1)
        self.assertEqual(self.target.read_bytes(), self.body)
        catalog.seed(self.selection, self.cache, self.work)
        catalog.seed(self.selection, self.cache, self.work)
        seeded = self.work / self.row["seed"]
        self.assertEqual(seeded.read_bytes(), self.body)
        seeded.write_bytes(b"x" * 10)
        with self.assertRaisesRegex(ValueError, "hash"):
            catalog.seed(self.selection, self.cache, self.work)
        self.assertEqual(seeded.read_bytes(), b"x" * 10)

    def test_exact_resume_and_completed_partial(self):
        self.partial.write_bytes(self.body[:4])
        remote = Remote(self.body[4:], 206, {"Content-Range": "bytes 4-9/10", "Content-Length": "6"})
        self.assertEqual(catalog.fetch(self.selection, self.cache, 6, remote), 6)
        self.assertEqual(remote.requests[0].get_header("Range"), "bytes=4-")
        self.assertEqual(self.target.read_bytes(), self.body)
        self.target.rename(self.partial)
        self.assertEqual(catalog.fetch(self.selection, self.cache, 0, remote), 0)
        self.assertEqual(len(remote.requests), 1)

    def test_refuses_ignored_range_and_downgrade(self):
        self.partial.write_bytes(self.body[:3])
        for remote in (Remote(self.body), Remote(b"3456789", 206, {"Content-Range": "bytes 0-6/10"}),
                       Remote(b"3456789", 206, url="http://bad.example")):
            with self.assertRaises(ValueError):
                catalog.fetch(self.selection, self.cache, 7, remote)
            self.assertEqual(self.partial.read_bytes(), self.body[:3])
            self.assertFalse(self.target.exists())

    def test_wrong_hash_never_published_and_existing_file_untouched(self):
        with self.assertRaisesRegex(ValueError, "hash"):
            catalog.fetch(self.selection, self.cache, 10, Remote(b"A" * 10))
        self.assertFalse(self.target.exists())
        self.target.write_bytes(b"X" * 10)
        with self.assertRaisesRegex(ValueError, "hash"):
            catalog.fetch(self.selection, self.cache, 10, Remote(self.body))
        self.assertEqual(self.target.read_bytes(), b"X" * 10)

    def test_sha512_and_dedup(self):
        self.row.pop("sha256")
        self.row["sha512"] = hashlib.sha512(self.body).hexdigest()
        self.selection["second"] = {"inputs": [dict(self.row, id="alternate")]}
        self.assertEqual(len(catalog.downloads(self.selection)), 1)
        catalog.fetch(self.selection, self.cache, 10, Remote(self.body))
        catalog.verify_cache(self.selection, self.cache)
        self.assertTrue(catalog.cache_name(self.row).startswith("sha512-"))

    def test_resume_rejects_hardlink(self):
        original = self.root / "keep"
        original.write_bytes(b"0123")
        try:
            self.partial.hardlink_to(original)
        except (AttributeError, OSError):
            self.skipTest("hard links unavailable")
        with self.assertRaises(ValueError):
            catalog.fetch(self.selection, self.cache, 10, Remote(self.body))
        self.assertEqual(original.read_bytes(), b"0123")


if __name__ == "__main__":
    unittest.main()
