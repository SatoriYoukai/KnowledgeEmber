"""Offline regression checks for all capacity plans. No data cache or external tool required."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ke_plan as planner

EXPECTED = {
    8: ("rescue", 6, 1_796_846_068, 0),
    32: ("field", 72, 10_299_529_011, 395_830_486),
    64: ("balanced", 263, 41_149_248_277, 415_986_453),
    128: ("community", 269, 75_098_983_813, 415_986_453),
    256: ("archive", 271, 95_004_000_229, 415_986_453),
    512: ("archive", 271, 95_004_000_229, 415_986_453),
}


def commands(report):
    return [cmd for step in report["steps"] for cmd in step["commands"]]


class PlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reports = {n: planner.plan(n) for n in EXPECTED}

    def test_same_disk_frontier(self):
        frontier = planner.frontier
        for n in (64, 128, 256, 512):
            rows = frontier.same_disk(n)
            self.assertEqual(len(rows), 1 if n == 64 else 4)
            self.assertEqual(sum(row["default_choice"] for row in rows), 1)
            for item in rows:
                self.assertFalse(any(frontier.dominates(other, item) for other in rows))
                self.assertEqual(item["content_budget_bytes"] + item["estimated_base_bytes"],
                                 (item["ceiling_gb"] - item["recovery_reserve_gb"]) * 10**9)
                self.assertLessEqual(item["proposed_content_gb"] * 10**9, item["content_budget_bytes"])
                self.assertEqual(item["modules"], self.reports[128]["media"]["modules"])
            cheaper = dict(rows[0], model_and_runtime_download_bytes=0)
            self.assertTrue(frontier.dominates(cheaper, rows[0]))
            self.assertFalse(frontier.dominates(rows[0], cheaper))

    def test_same_disk_variants_get_independent_recipes(self):
        for key in ("balanced", "legacy", "community", "archive"):
            report = planner.plan(128, key)
            self.assertEqual(report["media"]["profile"], key)
            self.assertTrue(any(f"--profile {key} " in x for x in commands(report)))
            self.assertTrue(any(f".ke/release-128-{key}.json" in x for x in commands(report)))
            self.assertEqual(report["catalog_download_bytes"], self.reports[128]["catalog_download_bytes"])
        self.assertEqual(planner.plan(128, "archive")["media"]["proposed_content_gb"], 6)
        for n, key in [(32, "balanced"), (64, "community"), (128, "unknown")]:
            with self.assertRaises(ValueError):
                planner.plan(n, key)

    def test_six_options_match_both_source_locks(self):
        self.assertEqual(set(planner.CAPACITIES), set(EXPECTED))
        profiles = planner.read("config/profiles.json")
        assets = planner.read("assets.json")["assets"]
        modules = planner.catalog.read_catalog()
        frontier = {m["capacity_gb"]: m for m in planner.frontier.frontier()}
        for n, (profile, count, total, seed) in EXPECTED.items():
            with self.subTest(capacity=n):
                plan = self.reports[n]
                self.assertEqual(plan["media"], frontier[n])
                self.assertEqual(plan["media"]["profile"], profile)
                self.assertEqual(plan["download_count"], count)
                self.assertEqual(plan["download_bytes"], total)
                self.assertEqual(plan["staging"]["cache_bytes"], total)
                self.assertEqual(plan["staging"]["seed_copy_bytes"], seed)
                self.assertIsNone(plan["staging"]["peak_bytes"])
                direct = plan["downloads"]
                self.assertEqual(len({r["cache"] for r in direct}), count)
                self.assertEqual(sum(r["bytes"] for r in direct), total)
                selected = {k: modules[k] for k in plan["modules"]}
                self.assertEqual(plan["catalog_download_bytes"], planner.catalog.plan(selected)["download_bytes"])
                rows = [r for r in assets if r["id"] in profiles[profile]]
                rows.extend(r for mod in selected.values() for r in mod["inputs"] if r["kind"] == "download")
                actual = {(use["id"], use.get("url", r["url"]), r["bytes"], r["cache"])
                          for r in direct for use in r["uses"]}
                expected = {(r["id"], r["url"], r["bytes"], ".ke/assets/" + planner.catalog.cache_name(r))
                            for r in rows}
                self.assertEqual(actual, expected)
                for row in direct:
                    planner.catalog.check_record(row)
                    self.assertEqual(row["cache"], ".ke/assets/" + planner.catalog.cache_name(row))
                    self.assertTrue(row["url"].startswith("https://"))
                    self.assertNotIn(".pmtiles", row["url"])
                self.assertEqual(sum("sha512" in r for r in direct), int(n >= 32))

    def test_dependency_order_and_per_capacity_commands(self):
        for n, plan in self.reports.items():
            with self.subTest(capacity=n):
                names = list(plan["modules"])
                self.assertIn("manuals", names)
                for key, mod in plan["modules"].items():
                    for dep in mod["requires"]:
                        self.assertLess(names.index(dep), names.index(key))
                for key in ("maps", "map-ui", "glyphs", "ke-web", "ocr", "whisper"):
                    self.assertEqual(key in names, n >= 32)
                for key in ("wiki", "kiwix", "codex"):
                    self.assertEqual(key in names, n >= 64)
                media, cmds = plan["media"], commands(plan)
                release, = [s for s in cmds if "ke_release.py" in s]
                self.assertIn(f"--profile {media['profile']}", release)
                self.assertIn(f"--limit-gb {media['ceiling_gb']}", release)
                self.assertEqual("--modules" in release, bool(media["modules"]))
                if media["modules"]:
                    self.assertIn("--modules " + " ".join(media["modules"]), release)
                self.assertIn(f"fetch --budget-bytes {plan['catalog_download_bytes']} " + " ".join(names),
                              "\n".join(cmds))
                self.assertIn(f"--budget-bytes {media['model_and_runtime_download_bytes']}", "\n".join(cmds))
                self.assertNotIn("--init-budget", "\n".join(cmds))
                self.assertFalse(any(" seed " in s and "wiki" in s.split() for s in cmds))
                self.assertTrue(cmds[-6].endswith("--plan"))
                self.assertIn("$releasePin = Read-Host", cmds[-5])
                self.assertIn("throw", cmds[-4])
                self.assertTrue(cmds[-3].endswith("--expect-manifest $releasePin"))
                self.assertTrue(cmds[-2].endswith("--verify --manifest-sha256 $releasePin"))
                self.assertIn(f"create .ke/release-{n} .ke/integrity-{n}.json", cmds[-1])
                self.assertTrue(cmds[-1].endswith("--release-sha256 $releasePin"))

    def test_download_once_install_twice(self):
        report = self.reports[128]
        shared, = [d for d in report["downloads"] if len(d["uses"]) > 1]
        self.assertEqual({u["target"] for u in shared["uses"]},
                         {"runtimes/windows-x64-cuda", "runtimes/qwen4-windows-x64-cuda"})
        self.assertEqual(len({u.get("url", shared["url"]) for u in shared["uses"]}), 2)
        zim, = [u for r in report["downloads"] for u in r["uses"] if u["module"] == "wiki"]
        self.assertTrue(zim["target"].endswith(".zim"))
        self.assertNotIn("seed", zim)

    def test_non_download_inputs_and_historical_originals(self):
        for n, report in self.reports.items():
            with self.subTest(capacity=n):
                pdfs = [r for r in report["downloads"] if any(u["module"] == "manuals" for u in r["uses"])]
                self.assertEqual((len(pdfs), sum(r["bytes"] for r in pdfs)), (4, 3_239_125))
                history = report["optional_archive"]
                self.assertFalse(history["included"])
                self.assertEqual((len(history["originals"]), len(history["snapshots"])), (5, 16))
                self.assertEqual(len(report["range_only"]), int(n >= 32))
                excluded = report["repository_inputs"] + history["snapshots"] + report["range_only"]
                self.assertFalse({r.get("url") for r in excluded} & {r["url"] for r in report["downloads"]})
                if n >= 32:
                    info, = report["range_only"]
                    self.assertFalse(info["full_download_allowed"])
                    self.assertFalse(info["whole_hash_verified"])
                    self.assertIsNone(info["current_remaining_bytes"])
                    self.assertEqual(info["limit_bytes"], 2**30)
                    self.assertEqual(info["remaining_bytes_at_opening"], 985_462_812)
                    self.assertEqual(info["baseline_bytes"], 88_279_012)
                for item in report["repository_inputs"]:
                    planner.catalog.verify_file(ROOT / item["path"], item)

    def test_rejects_bad_pins_and_cycles(self):
        sample = dict(id="x", url="https://example.org/x", sha256="a" * 64, bytes=100)
        index = {}
        planner.add_download(index, sample, {})
        for change in (dict(bytes=101), dict(bytes=None), dict(sha256=""), dict(url="http://example.org/"),
                       dict(url="https://example.org/base.pmtiles"), dict(url="https://example.org/f?signed=x")):
            with self.assertRaises((TypeError, ValueError)):
                planner.add_download(index, dict(sample, **change), {})
        with self.assertRaisesRegex(ValueError, "cycle"):
            planner.select_modules([], {"manuals": {"runtime": ["manuals"]}})
        with patch.object(planner, "read", return_value={"rescue": []}), self.assertRaises(ValueError):
            planner.plan(8)
        modules = planner.catalog.read_catalog()
        ranged, = [r for r in modules["maps"]["inputs"] if r["kind"] == "range"]
        ranged["limit_bytes"] = 1
        with patch.object(planner.catalog, "read_catalog", return_value=modules), self.assertRaises(ValueError):
            planner.plan(32)

    def test_cli_fails_closed(self):
        out = io.StringIO()
        with redirect_stderr(io.StringIO()), redirect_stdout(out):
            for args in ([], ["--capacity", "9"], ["--capacity", "8", "--fetch"]):
                with self.assertRaises(SystemExit) as exc:
                    planner.main(args)
                self.assertNotEqual(exc.exception.code, 0)
            with patch.object(planner.catalog, "read_catalog", side_effect=FileNotFoundError("lock")):
                with self.assertRaises(SystemExit):
                    planner.main(["--capacity", "8", "--json"])
        self.assertEqual(out.getvalue(), "")

    def test_cli_is_read_only_and_deterministic(self):
        # Intercept possible writes without ever touching a real work directory.
        original = io.open

        def read_only(path, mode="r", *args, **kwargs):
            if set(mode) & set("awx+"):
                raise AssertionError("Unexpected write")
            return original(path, mode, *args, **kwargs)

        output = io.StringIO()
        with patch("io.open", read_only), patch("builtins.open", read_only), \
                patch("os.mkdir", side_effect=AssertionError), patch("socket.socket.connect", side_effect=AssertionError), \
                patch("subprocess.Popen", side_effect=AssertionError), redirect_stdout(output):
            planner.main(["--capacity", "128", "--json"])
        report = json.loads(output.getvalue())
        self.assertEqual(report, self.reports[128])
        text = "\n".join(planner.render(report))
        self.assertNotIn(str(ROOT), text)
        for row in report["downloads"]:
            self.assertIn(row["url"], text)
            self.assertIn(row[planner.catalog.digest(row)], text)


if __name__ == "__main__":
    unittest.main()
