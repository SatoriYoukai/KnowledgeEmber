"""Offline tests for deterministic export and isolated operation of a KE fetch kit."""

from contextlib import redirect_stderr, redirect_stdout
import base64
import copy
import hashlib
from html.parser import HTMLParser
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_fetch
    import ke_pack
finally:
    sys.path.pop(0)


class Response(io.BytesIO):
    def __init__(self, url, body, start):
        super().__init__(body[start:])
        self.url = url
        self.status = 206 if start else 200
        self.headers = {"Content-Length": str(len(body) - start),
                        "Content-Range": f"bytes {start}-{len(body) - 1}/{len(body)}"}

    def geturl(self):
        return self.url


class PocketTests(unittest.TestCase):
    def test_pocket_works_without_the_network_or_model_catalogue(self):
        with patch("socket.socket.connect", side_effect=AssertionError), patch.object(
                ke_pack.ke_plan, "plan", side_effect=AssertionError):
            data = ke_pack.archive(pocket=True)
            self.assertEqual(data, ke_pack.archive(pocket=True))
        with ZipFile(io.BytesIO(data)) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(sorted(z.namelist()), sorted(["先读我.txt", "core/KE.txt", "core/index.html",
                                                         "stockbook/index.html", "stockbook/交接练习.txt",
                                                         "SHA256SUMS"]))
            rows = z.read("SHA256SUMS").decode("utf-8").splitlines()
            self.assertEqual(len(rows), 5)
            pins = {name: digest for digest, name in (line.split("  ", 1) for line in rows)}
            self.assertEqual(pins, {n: hashlib.sha256(z.read(n)).hexdigest()
                                    for n in z.namelist() if n != "SHA256SUMS"})
            for target, relative in ke_pack.POCKET.items():
                expected = (ROOT / relative).read_bytes().replace(b"\r\n", b"\n")
                if target == "core/index.html":
                    expected = ke_pack.pocket_booklet(expected)
                self.assertEqual(z.read(target), expected)
            booklet_html = z.read("core/index.html").decode("utf-8")
            self.assertIn("KE v0.3", booklet_html)
            self.assertNotIn("KE v0.2", booklet_html)
            for missing_companion in ("locale-cn-card.html", "offgrid-power", "powercalc", "find.html"):
                self.assertNotIn(missing_companion, booklet_html)
            # Verify 0 broken links across all HTML members in pocket ZIP and intact CSP SHA-256.
            members = set(z.namelist())
            for html_name in (n for n in members if n.endswith(".html")):
                doc = z.read(html_name).decode("utf-8")
                parser = ke_pack._HrefCollector()
                parser.feed(doc)
                parser.close()
                base = PurePosixPath(html_name).parent
                for href in parser.hrefs:
                    if href.startswith("#"):
                        self.assertIn(href[1:], parser.ids, (html_name, href))
                    else:
                        parts = []
                        for part in (base / href.split("#", 1)[0]).parts:
                            if part in ("", "."):
                                continue
                            if part == "..":
                                self.assertTrue(parts, (html_name, href))
                                parts.pop()
                            else:
                                parts.append(part)
                        self.assertIn("/".join(parts), members, (html_name, href))
            script = re.findall(r"<script>(.*?)</script>", booklet_html, re.S)
            self.assertEqual(len(script), 1)
            csp_digest = base64.b64encode(hashlib.sha256(script[0].encode("utf-8")).digest()).decode("ascii")
            self.assertIn(f"script-src 'sha256-{csp_digest}'", booklet_html)
            self.assertIn("不自动存档", z.read("先读我.txt").decode("utf-8"))

    def test_only_named_sources_are_included_and_existing_outputs_stay_untouched(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            for rel in ke_pack.POCKET.values():
                source = base / rel
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_bytes(b"example\r\n")
            secret = base / "examples/stockbook/filled.json"
            secret.write_bytes(b"private-sentinel")
            with patch.object(ke_pack, "HERE", base / "scripts"):
                output = base / "pocket.zip"
                meta = ke_pack.export(output, pocket=True)
                self.assertNotIn(b"private-sentinel", output.read_bytes())
                self.assertEqual(meta["sha256"], hashlib.sha256(output.read_bytes()).hexdigest())
                with self.assertRaises(ValueError):
                    ke_pack.export(output, pocket=True)
                (base / "core/KE.txt").unlink()
                with self.assertRaises(ValueError):
                    ke_pack.export(base / "missing.zip", pocket=True)
                self.assertFalse((base / "missing.zip").exists())


class FetchKitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)
        cls.zip = cls.tmp / "one.zip"
        cls.kit = cls.tmp / "independent"
        with patch("socket.socket.connect", side_effect=AssertionError):
            cls.meta = ke_pack.export(cls.zip)
        with ZipFile(cls.zip) as z:
            z.extractall(cls.kit)
        cls.catalog, cls.doc = ke_fetch.read_kit(cls.kit)

    def cli(self, *args, ok=True, kit=None):
        result = subprocess.run([sys.executable, "-I", "-B", str((kit or self.kit) / "ke_fetch.py"), *args],
                                cwd=self.tmp, capture_output=True, timeout=20, encoding="utf-8")
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        if not ok:
            self.assertEqual(result.stdout, "")
        return result

    def test_identical_export_and_minimal_content(self):
        other = self.tmp / "different-path" / "two.zip"
        self.assertEqual(ke_pack.export(other), self.meta)
        self.assertEqual(self.zip.read_bytes(), other.read_bytes())
        with self.assertRaises(ValueError):
            ke_pack.export(other)
        self.assertEqual(hashlib.sha256(other.read_bytes()).hexdigest(), self.meta["sha256"])
        with ZipFile(other) as z:
            self.assertEqual(z.namelist(), sorted(["AGENTS.md", "LICENSE-MIT.txt", "SHA256SUMS", "plans.json",
                                                   "ke_fetch.py", "ke_catalog.py", "ke_map_text.py"]))
            self.assertIsNone(z.testzip())
            for name in z.namelist():
                self.assertEqual(z.getinfo(name).date_time, (1980, 1, 1, 0, 0, 0))
                self.assertNotIn(str(ROOT).encode(), z.read(name))
                self.assertNotIn(str(Path.home()).encode(), z.read(name))
            self.assertIn("取件", z.read("AGENTS.md").decode("utf-8"))
            for field in (b'"steps"', b'"seed"', b'"target"', b'"range_only"', b'"optional_archive"',
                          b'"repository_inputs"', b".pmtiles", b"prepare-ke.py"):
                self.assertNotIn(field, z.read("plans.json"))

    def test_all_choices_have_only_direct_inputs(self):
        expected = {(8, "rescue"): (6, 1_796_846_068), (32, "field"): (72, 10_299_529_011),
                    (64, "balanced"): (263, 41_149_248_277), (128, "balanced"): (263, 41_149_248_277),
                    (128, "legacy"): (265, 61_054_264_693), (128, "community"): (269, 75_098_983_813),
                    (128, "archive"): (271, 95_004_000_229), (256, "archive"): (271, 95_004_000_229),
                    (512, "archive"): (271, 95_004_000_229)}
        self.assertEqual({(r["capacity_gb"], r["profile"]) for r in self.doc["plans"]}, set(expected))
        self.assertEqual({r["capacity_gb"] for r in self.doc["plans"] if r["default"]},
                         {8, 32, 64, 128, 256, 512})
        for (capacity, profile), counts in expected.items():
            with self.subTest(capacity=capacity, profile=profile):
                chosen, inputs = ke_fetch.select(self.doc, capacity, profile)
                self.assertEqual(chosen, profile)
                data = self.catalog.downloads(inputs)
                self.assertEqual((len(data), sum(d["bytes"] for d in data.values())), counts)
        allowed = ke_pack.catalog.read_catalog()
        excluded = {a["url"] for mod in allowed.values() for a in mod["inputs"] if a["kind"] != "download"}
        self.assertFalse(excluded & {a["url"] for a in self.doc["assets"].values()})

    def test_isolated_cli_and_filters(self):
        args = ("--capacity", "128", "--profile", "legacy", "--module", "manuals", "--json")
        result = json.loads(self.cli("plan", *args).stdout)
        self.assertEqual(result["profile"], "legacy")
        self.assertEqual((result["download_count"], result["remaining_bytes"]), (4, 3_239_125))
        self.assertFalse((self.kit / ".ke").exists())
        selected = json.loads(self.cli("plan", "--capacity", "128", "--id",
                                       "qwen4-cudart-windows-x64", "--json").stdout)
        self.assertEqual(selected["download_count"], 1)
        self.assertIn("/b13267/", selected["downloads"][0]["url"])
        self.cli("verify", *args, ok=False)
        self.cli("fetch", *args, ok=False)
        self.cli("fetch", *args, "--budget-bytes", "0", "--cache", str(self.tmp / "zero"), ok=False)
        for bad in (("--module", "wiki"), ("--profile", "archive"), ("--id", "cdc-132189", "missing"),
                    ("--module", "manuals", "--id", "cdc-132189")):
            self.cli("plan", "--capacity", "8", *bad, ok=False)

    def test_explicit_omission_only_filters_the_four_html_pages(self):
        args = ("--capacity", "128", "--json")
        raw = json.loads(self.cli("plan", *args).stdout)
        text = json.loads(self.cli("plan", *args, "--omit-map-pages").stdout)
        self.assertEqual(set(text["omitted_map_pages"]), ke_fetch.MAP_HTML)
        self.assertFalse(text["map_text_verified"])
        expected = [r for r in raw["downloads"] if r["uses"][0]["id"] not in ke_fetch.MAP_HTML]
        self.assertEqual(text["downloads"], expected)
        self.assertEqual(text["download_count"], 265)
        self.assertEqual(text["download_bytes"], sum(r["bytes"] for r in expected))
        combined = json.loads(self.cli("plan", *args, "--omit-map-pages", "--wiki-mirror", "kiwix").stdout)
        self.assertEqual(text["download_bytes"], combined["download_bytes"])
        self.cli("plan", *args, "--module", "manuals", "--omit-map-pages", ok=False)
        self.cli("plan", *args, "--id", "go-pmtiles-1.31.2", "--omit-map-pages", ok=False)

    def test_wiki_mirrors_use_the_same_locked_input(self):
        args = ("--capacity", "128", "--module", "wiki", "--json")
        base = json.loads(self.cli("plan", *args).stdout)
        for mirror, link in ke_fetch.WIKI_MIRRORS.items():
            other = json.loads(self.cli("plan", *args, "--wiki-mirror", mirror).stdout)
            self.assertEqual(other["downloads"][0]["url"], link)
            other["downloads"][0]["url"] = ke_fetch.WIKI_ORIGIN
            self.assertEqual(other, base)
        self.assertEqual(base["downloads"][0]["sha256"], ke_fetch.WIKI_SHA)
        self.cli("plan", *args, "--wiki-mirror", "https://example.org", ok=False)
        self.cli("plan", "--capacity", "8", "--wiki-mirror", "kiwix", ok=False)
        before = copy.deepcopy(self.doc)
        _, selected = ke_fetch.select(self.doc, 128, wiki_mirror="kiwix")
        self.assertEqual(self.doc, before)
        _, default = ke_fetch.select(self.doc, 128)
        changed = [(a, b) for a, b in zip(default["selected"]["inputs"], selected["selected"]["inputs"]) if a != b]
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0][1], dict(changed[0][0], url=ke_fetch.WIKI_MIRRORS["kiwix"]))

    def test_switch_requires_exact_wiki_source_and_hash(self):
        for change in (dict(bytes=1), dict(sha256="0" * 64), dict(cache=".ke/assets/wrong.asset"),
                       dict(url="https://download.kiwix.org/zim/wikipedia/next.zim")):
            doc = copy.deepcopy(self.doc)
            doc["assets"]["wikipedia-zh-maxi"].update(change)
            with self.assertRaises(ValueError):
                ke_fetch.select(doc, 128, wiki_mirror="your")

    def test_modified_kit_rejected_before_import_or_fetch(self):
        altered = self.tmp / "tampered"
        with ZipFile(self.zip) as z:
            z.extractall(altered)
        (altered / "ke_catalog.py").write_bytes(b"raise RuntimeError('should not run')\n")
        result = self.cli("fetch", "--capacity", "8", "--budget-bytes", "0", kit=altered, ok=False)
        self.assertIn("checksum mismatch", result.stderr)
        self.assertFalse((altered / ".ke").exists())

    def test_rejects_unapproved_sources_and_noncanonical_names(self):
        for change in (dict(url="https://example.org/a.pdf"), dict(url="http://stacks.cdc.gov/source"),
                       dict(url="https://stacks.cdc.gov/a.pdf?secret=x"), dict(url="https://stacks.cdc.gov/a.pmtiles"),
                       dict(url="https://stacks.cdc.gov/view/cdc/132189"),
                       dict(cache=".ke/assets/../x.asset"), dict(cache=".ke/assets/" + "0" * 64 + ".asset"),
                       dict(bytes=0), dict(sha256=""), dict(command="run")):
            with self.subTest(change=change):
                document = copy.deepcopy(self.doc)
                document["assets"]["cdc-132189"].update(change)
                with self.assertRaises(ValueError):
                    ke_fetch.validate(self.catalog, document)

    def test_simulated_resumption_cache_and_budget(self):
        name, payload = "cdc-132189", b"local fixture only"
        cache = self.tmp / "test-cache"
        cache.mkdir()
        cat = self.catalog
        row = dict(self.doc["assets"][name], bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest())
        row["cache"] = ".ke/assets/" + cat.cache_name(row)
        plan = dict(capacity_gb=8, profile="rescue", default=True, downloads=[name],
                    download_count=1, download_bytes=len(payload))
        document = dict(schema=1, assets={name: row}, plans=[plan])
        ke_fetch.validate(cat, document)
        target = cache / cat.cache_name(row)
        part = target.with_suffix(".part")
        part.write_bytes(payload[:5])
        need = len(payload) - 5

        def run(action, *args):
            text = io.StringIO()
            with redirect_stdout(text), redirect_stderr(io.StringIO()):
                ke_fetch.main([action, "--capacity", "8", "--id", name, "--cache", str(cache), "--json", *args])
            return json.loads(text.getvalue())

        with patch.object(ke_fetch, "read_kit", return_value=(cat, document)), \
                patch.object(cat, "build_opener") as factory, patch("socket.socket.connect", side_effect=AssertionError):
            self.assertEqual(run("plan")["remaining_bytes"], need)
            with self.assertRaises(SystemExit):
                run("fetch", "--budget-bytes", str(need - 1))
            factory.assert_not_called()
            factory.return_value.open.return_value = Response(row["url"], payload, 5)
            self.assertEqual(run("fetch", "--budget-bytes", str(need))["fetched_bytes"], need)
            request = factory.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header("Range"), "bytes=5-")
            self.assertEqual(target.read_bytes(), payload)
            self.assertFalse(part.exists())
            self.assertEqual(run("verify")["verified_count"], 1)
            self.assertEqual(run("fetch", "--budget-bytes", "0")["fetched_bytes"], 0)
            target.write_bytes(b"x" * len(payload))
            for action in ("plan", "verify", "fetch"):
                with self.assertRaises(SystemExit):
                    run(action, *(["--budget-bytes", str(len(payload))] if action == "fetch" else []))
            self.assertEqual(target.read_bytes(), b"x" * len(payload))
            factory.assert_called_once()


class RepairKitTests(unittest.TestCase):
    def test_repair_kit_is_allowlisted_and_reproducible(self):
        raw = ke_pack.archive(repair=True)
        self.assertEqual(raw, ke_pack.archive(repair=True))
        self.assertLess(len(raw), 500000)
        with ZipFile(io.BytesIO(raw)) as kit:
            expected = {"AGENTS.md", "assets.json", "config/wiki-content-windows-x64.json", "SHA256SUMS",
                        "LICENSE-MIT.txt"}
            self.assertEqual(kit.read("LICENSE-MIT.txt"), ke_pack.mit_notice())
            expected.update("check/" + n + ".md" for n in
                            ("BLOCKS", "RANGES", "INTEGRITY", "RECOVER", "SALVAGE", "SALVAGE-XOR", "PARITY"))
            expected.update("check/ke_" + n + ".py" for n in
                            ("blocks", "ranges", "integrity", "parity", "salvage", "salvage_xor"))
            self.assertEqual(sorted(expected), kit.namelist())
            sums = kit.read("SHA256SUMS").decode("ascii").splitlines()
            self.assertEqual(sums, [f"{hashlib.sha256(kit.read(n)).hexdigest()}  {n}"
                                    for n in sorted(expected - {"SHA256SUMS"})])
            self.assertNotIn(str(ROOT).encode(), raw)
        for flag in ("pocket", "practice"):
            with self.assertRaises(ValueError):
                ke_pack.archive(repair=True, **{flag: True})

    def test_repair_kit_without_checkout_runs_each_cli_and_finds_locked_gguf(self):
        with tempfile.TemporaryDirectory(prefix="ke-extracted-") as temp:
            folder = Path(temp).resolve()
            with ZipFile(io.BytesIO(ke_pack.archive(repair=True))) as kit:
                kit.extractall(folder)
            def call(name, *args):
                return subprocess.run([sys.executable, "-I", "-B", str(folder / "check" / name), *args],
                                      cwd=folder, timeout=25, capture_output=True)
            for file in sorted((folder / "check").glob("*.py")):
                res = call(file.name, "--help")
                self.assertEqual(res.returncode, 0, res.stderr)
            model = next(x for x in json.loads((folder/"assets.json").read_bytes())["assets"]
                         if x["id"] == "qwen4-35b-a3b-q4_k_m-00001")
            # Plan only. No GGUF is present or requested. The two chunk digests are synthetic.
            entry = dict(path=model["target"], bytes=model["bytes"], sha256=model["sha256"],
                         chunks=["a" * 64, "b" * 64])
            inv = folder / "inventory.test.json"
            inv.write_bytes(json.dumps(dict(format="ke-integrity-v1", chunk_bytes=8388608, files=[entry])).encode())
            opts = ["--sha256", hashlib.sha256(inv.read_bytes()).hexdigest(), "--path", model["target"]]
            empty = folder / "missing"
            empty.mkdir()
            req = folder / "request.json"
            scan = call("ke_blocks.py", "scan", empty, inv, *opts, "--request", req)
            self.assertEqual(scan.returncode, 0, scan.stderr)
            plan = call("ke_ranges.py", "plan", inv, req, folder/"blocks", *opts)
            self.assertEqual(plan.returncode, 0, plan.stderr)
            info = json.loads(plan.stdout)
            self.assertEqual(info["source"], model["url"])
            self.assertEqual(info["remaining_bytes"], model["bytes"])
            self.assertFalse((folder/"blocks").exists())
            with (folder / "assets.json").open("ab") as stream:
                stream.write(b"\n")
            altered = call("ke_ranges.py", "plan", inv, req, folder/"blocks", *opts)
            self.assertEqual(altered.returncode, 2)
            self.assertFalse((folder/"blocks").exists())


if __name__ == "__main__":
    unittest.main()
