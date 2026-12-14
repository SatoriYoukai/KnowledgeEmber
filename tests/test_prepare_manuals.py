"""Manuals tests use private temporary trees, synthetic pins and no network."""

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ke_manuals", ROOT / "scripts" / "prepare-manuals.py")
MANUALS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MANUALS)


def synthetic_input(entry):
    key = entry["id"]
    if entry["href"].endswith(".pdf"):
        return b"%PDF-1.7\n" + key.encode("ascii") + b"\n%%EOF"
    if key == "government-flood-plan-response":
        return '<div class="TRS_Editor"><p>国办函〔2022〕48号</p></div>'.encode("utf-8")
    if key == "prc-emergency-response-law-2024-response":
        return '<div class="TRS_UEDITOR"><p>中华人民共和国突发事件应对法</p></div>'.encode("utf-8")
    if key == "moenv-14042-body":
        return "繁體中文\n⚠ 保留原文\n⚠ 另一行".encode("utf-8")
    if key.startswith("nema-") and key.endswith("-body"):
        return f'<p><a href="/prepared/household/supplies">{key}</a></p>'.encode("utf-8")
    return ("Public Domain " + key).encode("utf-8")


class ManualsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "原始介质"
        self.destination = self.root / "新建 目录"
        for attr in ("PDFS", "EVIDENCE"):
            records = []
            for item in getattr(MANUALS, attr):
                payload = synthetic_input(item)
                path = self.source / item["href"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
                records.append({**item, "sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)})
            mock = patch.object(MANUALS, attr, records)
            mock.start()
            self.addCleanup(mock.stop)

    def build(self, pdf_only=False):
        return MANUALS.build(self.destination, source=self.source, pdf_only=pdf_only)

    def test_originals_only_and_no_legacy_index_reuse(self):
        for old in ("handbook/quick-cards.html", "trial-references/index.html", "manuals-ui.js",
                    "index.html", "catalog.json", "evidence/manifest.json",
                    "originals/prc-emergency-response-law-2024.html"):
            path = self.source / old
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("stale-placeholder", encoding="utf-8")
        catalog = self.build()
        self.assertEqual(catalog, MANUALS.verify_existing(self.destination))
        self.assertEqual(sum(i["status"] == "available" for i in catalog["items"]), 9)
        self.assertNotIn("handbook", catalog)
        self.assertFalse((self.destination / "trial-references").exists())
        self.assertFalse((self.destination / "handbook").exists())
        for path in self.destination.rglob("*"):
            if not path.is_file():
                continue
            data = path.read_bytes()
            for forbidden in (b"stale-placeholder", b"handbook/", b"trial-references/", b"quick-cards"):
                self.assertNotIn(forbidden, data)
        self.assertEqual((self.source / "manuals-ui.js").read_bytes(), b"stale-placeholder")

    def test_pending_metadata_is_absent_from_search_and_public_index(self):
        catalog = self.build()
        content = (self.destination / "manuals-ui.js").read_text(encoding="utf-8")
        content += (self.destination / "index.html").read_text(encoding="utf-8")
        pending = [i for i in catalog["items"] if i["status"] != "available"]
        self.assertEqual({i["id"] for i in pending}, {"taipei-cpr", "taipei-choking"})
        for item in pending:
            self.assertNotIn("href", item)
            self.assertNotIn(item["title"], content)
            self.assertNotIn(item["source_url"], content)

    def test_archive_dates_and_local_scopes(self):
        catalog = self.build()
        items = {i["id"]: i for i in catalog["items"]}
        self.assertIn("2026-09-29 22:58", MANUALS.date_description(items["taipei-choking"]))
        self.assertIn("2026-10-28 14:49", MANUALS.date_description(items["taipei-choking"]))
        for key in ("nema-evacuate", "nema-supplies"):
            self.assertEqual(items[key]["date_kind"], "retrieved")
            self.assertIsNone(items[key]["published_date"])
        item = items["moenv-14042"]
        self.assertEqual(item["category"], "臺灣颱風豪雨前備水與災後自來水復供")
        self.assertEqual(item["published_date"], "2026-09-02")
        self.assertEqual(item["region"], "台湾")
        self.assertIsNone(item["updated_date"])
        markup = (self.destination / item["href"]).read_text(encoding="utf-8")
        body = markup.split('<article id="official-original">', 1)[1].split("</article>", 1)[0]
        text = (self.destination / item["body_snapshot"]).read_text(encoding="utf-8")
        self.assertEqual(MANUALS.text_only(body), text)
        self.assertEqual(text.count("⚠"), 2)
        self.assertNotIn("editor_note", item)

    def test_pdf_only_explicit_and_requires_no_snapshots(self):
        for item in MANUALS.EVIDENCE:
            (self.source / item["href"]).unlink()
        with self.assertRaises(FileNotFoundError):
            self.build()
        self.assertFalse(self.destination.exists())
        catalog = self.build(pdf_only=True)
        self.assertEqual(catalog["profile"], "pdf-only")
        self.assertEqual(sum(i["status"] == "available" for i in catalog["items"]), 4)
        self.assertFalse((self.destination / "evidence").exists())
        self.assertEqual(catalog, MANUALS.verify_existing(self.destination))

    def test_cached_pdf_build_without_curl_or_network(self):
        cache = self.root / "cache"
        cache.mkdir()
        for item in MANUALS.PDFS:
            (cache / (item["sha256"] + ".asset")).write_bytes(synthetic_input(item))
        with patch.object(MANUALS.shutil, "which", return_value=None):
            result = MANUALS.build(self.destination, pdf_only=True, cache=cache, staging=self.root / "staging")
        self.assertEqual(result["profile"], "pdf-only")
        self.assertEqual(result, MANUALS.verify_existing(self.destination))

    def test_imported_index_hash_does_not_override_pins(self):
        pdf = MANUALS.PDFS[0]
        original = self.source / pdf["href"]
        data = original.read_bytes()
        tampered = data[:-1] + b"X"
        original.write_bytes(tampered)
        forged = {**pdf, "sha256": hashlib.sha256(tampered).hexdigest()}
        (self.source / "catalog.json").write_text(json.dumps({"items": [forged]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "source hash"):
            self.build()
        self.assertFalse(self.destination.exists())
        self.assertEqual(original.read_bytes(), tampered)

    def test_refuse_verify_legacy_or_unexpected_files(self):
        self.build()
        for path in ("handbook", "originals/quick-cards.html", "evidence/unknown.source.txt"):
            extra = self.destination / path
            extra.write_bytes(b"stale")
            with self.assertRaises(ValueError):
                MANUALS.verify_existing(self.destination)
            extra.unlink()
        (self.destination / "handbook").mkdir()
        with self.assertRaises(ValueError):
            MANUALS.verify_existing(self.destination)

    def test_refuse_modified_index_even_with_forged_catalog(self):
        self.build()
        path = self.destination / "manuals-ui.js"
        path.write_bytes(path.read_bytes() + b"// stale\n")
        catalog_path = self.destination / "catalog.json"
        catalog = json.loads(catalog_path.read_bytes())
        catalog["ui_script"].update({"bytes": path.stat().st_size,
                                     "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        catalog_path.write_bytes(MANUALS.encode_json(catalog))
        with self.assertRaises(ValueError):
            MANUALS.verify_existing(self.destination)

    def test_no_merge_or_nested_output(self):
        self.destination.mkdir()
        marker = self.destination / "precious.txt"
        marker.write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.build()
        self.assertEqual(marker.read_bytes(), b"keep")
        with self.assertRaises(ValueError):
            MANUALS.build(self.source / "nested", source=self.source)
        self.assertFalse((self.source / "nested").exists())

    def test_unreadable_or_missing_tree_raises_value_error(self):
        with self.assertRaises(ValueError):
            MANUALS.verify_existing(self.destination)
        self.build()
        (self.destination / MANUALS.PDFS[0]["href"]).unlink()
        with self.assertRaises(ValueError):
            MANUALS.verify_existing(self.destination)

    def test_checks_inactive_html_and_portable_navigation(self):
        for tag in ('<img src="https://example.invalid/x">', '<a href="../private.html">home</a>',
                    '<a href="missing.html">missing</a>', '<p onclick="alert(1)">x</p>'):
            with self.assertRaises(ValueError):
                MANUALS.audit_links(self.destination, {"index.html": tag.encode("ascii")})

    def test_repeated_builds_are_byte_equal(self):
        self.build()
        other = self.root / "second"
        MANUALS.build(other, source=self.destination)
        for path in self.destination.rglob("*"):
            if path.is_file():
                self.assertEqual(path.read_bytes(), (other / path.relative_to(self.destination)).read_bytes())


if __name__ == "__main__":
    unittest.main()
