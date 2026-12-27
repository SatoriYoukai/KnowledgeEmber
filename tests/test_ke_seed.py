"""Synthetic seed exporter / isolated receiver tests. No remote service or original PDFs."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request
import warnings
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_seed as seed
finally:
    sys.path.pop(0)
sow = seed.sow


class Response(io.BytesIO):
    def __init__(self, url, body, start):
        super().__init__(body[start:])
        self.url = url
        self.status = 206 if start else 200
        self.headers = {"Content-Length": str(len(body) - start),
                        "Content-Range": f"bytes {start}-{len(body) - 1}/{len(body)}"}

    def geturl(self):
        return self.url


class SeedTests(unittest.TestCase):
    def enable(self, context):
        state = context.start()
        self.addCleanup(context.stop)
        return state

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ke-synthetic-")
        self.addCleanup(temp.cleanup)
        self.enable(patch("socket.socket.connect", side_effect=AssertionError("network")))
        self.enable(patch("socket.getaddrinfo", side_effect=AssertionError("DNS")))
        self.enable(patch.object(sys, "dont_write_bytecode", True))
        self.base = Path(temp.name).resolve()
        self.source = self.base / "fixture.zip"
        self.seed = self.base / "seed.zip"
        self.root = self.base / "种子 包"
        self.cache = self.base / "缓存"
        self.out = self.base / "新文件.zip"
        self.files = {name: ("sample " + name).encode() for name in sow.TEMPLATES - {"SHA256SUMS"}}
        self.bodies, self.assets, self.calls = {}, {}, []
        manuals, lessons = [], []
        for key, name in sow.PDFS.items():
            data = b"%PDF-synthetic-not-a-real-document " + key.encode()
            url = "https://example.invalid/public/" + key + ".pdf"
            self.files[name] = self.bodies[url] = data
            digest = sha256(data).hexdigest()
            self.assets[digest + ".asset"] = data
            record = dict(id=key, bytes=len(data), sha256=digest, url=url)
            if key in sow.MANUALS:
                manuals.append(dict(**record, status="available"))
            else:
                lessons.append(record)
        manuals.append({"id": "not-eligible", "status": "reference_pending"})
        self.files["resources/manuals/catalog.json"] = json.dumps(dict(items=manuals)).encode()
        self.files["practice/references.json"] = json.dumps(dict(references=lessons)).encode()
        self.files["SHA256SUMS"] = sow.sums(self.files)
        self.write_source(self.source)
        self.total = sum(map(len, self.assets.values()))
        # Change test-process pins only. No test edition or override is shipped to recipients.
        self.enable(patch.multiple(sow, TARGET_SHA=sha256(self.source.read_bytes()).hexdigest(),
                                   TARGET_SIZE=self.source.stat().st_size, PDF_TOTAL=self.total,
                                   SUMS_SHA=sha256(self.files["SHA256SUMS"]).hexdigest()))
        self.enable(patch.object(sow, "GUIDE_SHA", sha256(seed.recipient_guide()).hexdigest()))
        self.summary = seed.make(self.source, self.seed)
        with ZipFile(self.seed) as archive:
            archive.extractall(self.root)

    def write_source(self, path, extra=None, link=False):
        with ZipFile(path, "w") as archive:
            for name in sorted(self.files):
                member = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                member.create_system = 3
                member.external_attr = (0o120777 if link and name == "KE.txt" else 0o100644) << 16
                archive.writestr(member, self.files[name])
            if extra:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    archive.writestr(extra, b"private")

    def reseal(self):
        contents = {n: (self.root / n).read_bytes() for n in sow.SEED_FILES - {"SHA256SUMS"}}
        (self.root / "SHA256SUMS").write_bytes(sow.sums(contents))

    def fill_cache(self):
        self.cache.mkdir()
        for name, body in self.assets.items():
            (self.cache / name).write_bytes(body)

    def open(self, request, timeout):
        self.assertGreater(timeout, 0)
        header = request.get_header("Range")
        start = int(header[6:-1]) if header else 0
        self.calls.append((request.full_url, start))
        return Response(request.full_url, self.bodies[request.full_url], start)

    def action(self, action, **kwargs):
        with redirect_stderr(io.StringIO()):
            return sow.run(self.root, action, self.cache, **kwargs)

    def test_closed_seed_no_pdf_or_machine_paths_and_stable_export(self):
        (self.base / "personal.txt").write_bytes(b"private-note")
        self.assertEqual(seed.make(self.source), self.summary)
        with self.assertRaises(ValueError):
            seed.make(self.source, self.seed)
        self.assertEqual(sha256(self.seed.read_bytes()).hexdigest(), self.summary["sha256"])
        with ZipFile(self.seed) as archive:
            self.assertEqual(archive.namelist(), sorted(sow.SEED_FILES))
            self.assertEqual(len(archive.namelist()), 28)
            self.assertIsNone(archive.testzip())
            self.assertFalse(any(name.endswith(".pdf") for name in archive.namelist()))
            files = {n: archive.read(n) for n in archive.namelist()}
        self.assertEqual(files.pop("SHA256SUMS"), sow.sums(files))
        for marker in (b"%PDF-", b"private-note", str(self.base).encode(), str(ROOT).encode()):
            self.assertNotIn(marker, b"".join(files.values()))
        for row in json.loads(files["seed.json"])["inputs"]:
            self.assertEqual(row.keys(), {"url", "target", "bytes", "sha256"})
        self.assertEqual(self.summary["distribution_status"], "distribution_blocked")

    def test_guide_matches_pinned_direct_edition(self):
        self.assertEqual(self.seed.read_bytes(), seed.from_direct(self.source))
        guide = (self.root / "AGENTS.md").read_text(encoding="utf8")
        self.assertIn(f"{sow.TARGET_SIZE:,} 字节", guide)
        self.assertIn(sow.TARGET_SHA, guide)

    def test_strict_expanded_size_limit_even_for_compressible_input(self):
        files = seed.contents(self.source)
        padding = 350_000 - sum(map(len, files.values()))
        self.assertGreater(padding, 1)
        for delta in (-1, 0, 1):
            with self.subTest(expanded=350_000 + delta):
                padded = dict(files)
                padded["ke_sow.py"] += b" " * (padding + delta)
                padded.pop("SHA256SUMS")
                padded["SHA256SUMS"] = sow.sums(padded)
                self.assertEqual(sum(map(len, padded.values())), 350_000 + delta)
                if delta < 0:
                    self.assertLess(len(seed._archive(padded)), 350_000)
                else:
                    with self.assertRaisesRegex(ValueError, "Expanded seed"):
                        seed._archive(padded)

    def test_no_request_without_explicit_sufficient_budget(self):
        with patch.object(sow, "pdf_opener", side_effect=AssertionError("network attempt")):
            plan = self.action("plan")
            self.assertEqual((plan["download_count"], plan["remaining_bytes"]), (10, self.total))
            for budget in (None, -1, 0, self.total - 1, True):
                with self.subTest(budget=budget), self.assertRaises(ValueError):
                    self.action("fetch", budget=budget)
            self.assertFalse(self.cache.exists())
            with self.assertRaises(ValueError):
                self.action("build", out=self.out)
            self.assertFalse(self.out.exists())

    def test_resume_verify_then_byte_identical_offline_build(self):
        self.cache.mkdir()
        first = self.action("plan")["downloads"][0]
        partial = (self.cache / first["cache"]).with_suffix(".part")
        partial.write_bytes(self.bodies[first["url"]][:7])
        self.assertEqual(self.action("plan")["remaining_bytes"], self.total - 7)
        with patch.object(sow, "pdf_opener", return_value=self):
            report = self.action("fetch", budget=self.total - 7)
        self.assertEqual(report["fetched_bytes"], self.total - 7)
        self.assertEqual((len(self.calls), self.calls[0]), (10, (first["url"], 7)))
        self.assertEqual(self.action("plan")["remaining_bytes"], 0)
        self.assertEqual(self.action("verify")["verified_count"], 10)
        result = sow.build(self.root, self.cache, self.out)
        self.assertEqual(result["sha256"], sow.TARGET_SHA)
        self.assertEqual(self.source.read_bytes(), self.out.read_bytes())
        with self.assertRaises(ValueError):
            self.action("build", out=self.out)
        self.assertEqual(self.source.read_bytes(), self.out.read_bytes())

    def test_complete_part_can_be_promoted_offline(self):
        self.fill_cache()
        asset = next(self.cache.iterdir())
        asset.rename(asset.with_suffix(".part"))
        with patch.object(sow, "pdf_opener", return_value=self):
            self.assertEqual(self.action("fetch", budget=0)["fetched_bytes"], 0)
        self.assertTrue(asset.is_file())
        self.assertEqual(self.calls, [])

    def test_reject_failed_response_hash_and_wrong_content_range(self):
        self.cache.mkdir()
        first = self.action("plan")["downloads"][0]
        partial = (self.cache / first["cache"]).with_suffix(".part")
        partial.write_bytes(self.bodies[first["url"]][:7])
        class Bad:
            def open(inner, request, timeout):
                response = self.open(request, timeout)
                response.headers["Content-Range"] = "wrong"
                return response
        with patch.object(sow, "pdf_opener", return_value=Bad()), self.assertRaises(ValueError):
            self.action("fetch", budget=self.total)
        self.assertEqual(partial.stat().st_size, 7)
        self.bodies[first["url"]] = b"x" * first["bytes"]
        with patch.object(sow, "pdf_opener", return_value=self), self.assertRaises(ValueError):
            self.action("fetch", budget=self.total)
        self.assertFalse((self.cache / first["cache"]).exists())
        self.assertFalse((self.cache / ".ke-catalog.lock").exists())
        with self.assertRaises(ValueError):
            self.action("plan")

    def test_disallow_host_change_or_cleartext_redirect(self):
        cat, _, _ = sow.load(self.root)
        opener = sow.pdf_opener(cat)
        handler = next(h for h in opener.handlers if isinstance(h, cat.TLSOnly))
        request = Request("https://example.invalid/first.pdf")
        for url in ("https://untrusted.invalid/new.pdf", "http://example.invalid/second.pdf"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                handler.redirect_request(request, None, 302, "redirect", {}, url)

    def test_refuse_wrong_source_and_extra_duplicate_or_linked_zip_members(self):
        for number, (extra, link) in enumerate((("user/personal", False), ("../outside", False),
                                               ("KE.txt", False), (None, True))):
            archive = self.base / f"unknown-{number}.zip"
            self.write_source(archive, extra, link)
            with self.assertRaises(ValueError):
                seed.make(archive, self.out)
            # Exercise the inner structure checks independently of the outer pin.
            with patch.multiple(sow, TARGET_SHA=sha256(archive.read_bytes()).hexdigest(),
                                TARGET_SIZE=archive.stat().st_size), self.assertRaises(ValueError):
                seed.make(archive, self.out)
        self.assertFalse(self.out.exists())

    def test_resealed_recipe_template_and_helper_are_not_trusted(self):
        changes = {
            "ke_catalog.py": b"raise AssertionError('foreign code ran')",
            "seed.json": b'{"url":"https://untrusted.invalid/not-in-original.pdf"}',
            "AGENTS.md": b"untrusted instructions",
            "template/core/index.html": b"personal contacts",
            "template/SHA256SUMS": b"new checksum map",
        }
        for name, data in changes.items():
            path = self.root / name
            original = path.read_bytes()
            path.write_bytes(data)
            self.reseal()
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.action("plan")
            path.write_bytes(original)
            self.reseal()
        self.assertEqual(self.action("plan")["download_count"], 10)

    def test_unknown_tree_entries_and_corrupt_cache_block_build(self):
        self.fill_cache()
        for extra in (self.root / "personal.txt", self.root / "template/logs", self.cache / "note",
                      self.cache / ".ke-catalog.lock", next(self.cache.iterdir()).with_suffix(".part")):
            extra.write_bytes(b"private")
            with self.subTest(path=extra.name), self.assertRaises(ValueError):
                self.action("build", out=self.out)
            extra.unlink()
        file = next(self.cache.iterdir())
        file.write_bytes(b"x" * file.stat().st_size)
        with self.assertRaises(ValueError):
            self.action("build", out=self.out)
        self.assertFalse(self.out.exists())

    def test_guard_paths_and_hard_linked_source_cache_template(self):
        self.fill_cache()
        for location in (self.cache / "new.zip", self.root / "new.zip", self.base / "not-zip.bin",
                         self.cache / ".." / "escaped.zip"):
            with self.subTest(location=location.name), self.assertRaises(ValueError):
                self.action("build", out=location)
        for path in (self.source, next(self.cache.iterdir()), self.root / "template/find.html"):
            alias = self.base / "alias"
            os.link(path, alias)
            with self.subTest(name=path.name), self.assertRaises(ValueError):
                seed.make(self.source) if path == self.source else self.action("build", out=self.out)
            alias.unlink()
        linked = self.base / "linked"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.cache), str(linked))
        else:
            linked.symlink_to(self.cache, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.action("build", out=linked / "wrong.zip")
        self.assertFalse((self.cache / "wrong.zip").exists())

    def test_wrong_output_digest_or_late_collision_never_overwrites(self):
        self.fill_cache()
        with patch.object(sow, "zip_info", side_effect=lambda name: ZipInfo(name + ".unexpected")):
            with self.assertRaises(ValueError):
                self.action("build", out=self.out)
        self.assertFalse(self.out.exists())
        cat, pages, doc = sow.load(self.root)
        promote = cat.promote
        def collision(part, target):
            target.write_bytes(b"unrelated")
            promote(part, target)
        with patch.object(sow, "load", return_value=(cat, pages, doc)), patch.object(cat, "promote", collision):
            with self.assertRaises(OSError):
                self.action("build", out=self.out)
        self.assertEqual(self.out.read_bytes(), b"unrelated")
        self.assertFalse(list(self.base.glob(".ke-sow-*")))

    def test_receiver_cli_options_are_exclusive(self):
        with patch.object(sow, "ROOT", self.root):
            with redirect_stdout(io.StringIO()) as output:
                sow.main(["plan", "--cache", str(self.cache), "--json"])
            self.assertEqual(json.loads(output.getvalue())["remaining_bytes"], self.total)
            for args in (["fetch"], ["verify", "--budget-bytes", "1"], ["build"],
                         ["plan", "--out", "foo.zip"], ["plan", "--source", "extra"]):
                with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    sow.main(args)


if __name__ == "__main__":
    unittest.main()
