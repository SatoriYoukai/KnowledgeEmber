"""The source checkout and the standalone recipient must see identical inputs."""

from contextlib import redirect_stdout, redirect_stderr
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_inputs
    import ke_pack
    import ke_plan
finally:
    sys.path.pop(0)

fetch = ke_inputs.ke_fetch
cat = ke_inputs.cat


class SourceRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kit = ke_pack.plan_index()

    def test_same_payloads_and_separate_budgets(self):
        with tempfile.TemporaryDirectory() as directory, patch("socket.socket.connect", side_effect=AssertionError):
            for n in (32, 64, 128, 256, 512):
                mirror = "kiwix" if n >= 64 else None
                a = ke_plan.plan(n)
                b = ke_plan.plan(n, map_text=True, wiki_mirror=mirror)
                profile, selection = fetch.select(self.kit, n, wiki_mirror=mirror, omit_map_pages=True)
                c = fetch.describe(cat, selection, Path(directory), n, profile)
                keys = lambda x: [(r["url"], r["cache"], r["bytes"], r[cat.digest(r)]) for r in x["downloads"]]
                self.assertEqual(keys(b), keys(c))
                self.assertEqual(a["range_only"], b["range_only"])
                self.assertEqual(a["download_count"] - b["download_count"], 4)
                for k in ("download_bytes", "catalog_download_bytes"):
                    self.assertEqual(a[k] - b[k], 139_037)
                self.assertEqual(a["staging"]["seed_copy_bytes"] - b["staging"]["seed_copy_bytes"], 139_037)
                self.assertEqual(b["map_text"]["budget_bytes"], 400_000)
                self.assertEqual(b["staging"]["map_text_bytes"], 37_602)
                self.assertEqual(len(b["map_text"]["sources"]), 4)
                self.assertFalse(b["map_text"]["html_snapshot_verified"])
                self.assertNotIn("map_text", a)
                steps = [s for step in b["steps"] for s in step["commands"]]
                self.assertIn("python -B scripts/prepare-zhejiang-map.py --verified-source-text .ke/map-text", steps)
                self.assertTrue(any("ke_inputs.py seed --map-text " in s and "maps" in s.split() for s in steps))
                self.assertNotIn("ke_catalog.py fetch", "\n".join(steps))
                self.assertIn("四份地图来源正文", "\n".join(ke_plan.render(b)))

    def test_only_selected_routes(self):
        original = cat.read_catalog()
        backup = copy.deepcopy(original)
        result = ke_inputs.select(original, True, "your")
        self.assertEqual(original, backup)
        self.assertEqual(cat.plan(result)["modules"]["maps"]["inputs"], 2)
        self.assertEqual(next(iter(cat.downloads({"wiki": result["wiki"]}).values()))["url"],
                         fetch.WIKI_MIRRORS["your"])
        for name in original.keys() - {"wiki", "maps"}:
            self.assertEqual(result[name], original[name])
        for n, text, mirror in [(8, True, None), (32, False, "kiwix"), (64, True, "bad")]:
            with self.assertRaises(ValueError):
                ke_plan.plan(n, map_text=text, wiki_mirror=mirror)
        raw = next(row for row in original["maps"]["inputs"] if row["id"] in fetch.MAP_HTML)
        raw["url"] += "/moved"
        with self.assertRaisesRegex(ValueError, "source pages"):
            ke_inputs.select(original, True)

    def test_seed_and_network_require_preverified_text(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cat, "seed") as seed, \
                patch.object(cat, "fetch") as get, patch.object(cat, "verify_cache") as verify:
            for cmd, more in (("verify", []), ("seed", []), ("fetch", ["--budget-bytes", "20000000"])):
                args = [cmd, "--map-text", "--work", tmp, *more, "maps"]
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as verdict:
                    ke_inputs.main(args)
                self.assertNotEqual(verdict.exception.code, 0)
            seed.assert_not_called()
            get.assert_not_called()
            verify.assert_not_called()
            self.assertFalse(list(Path(tmp).iterdir()))

    def test_cli_plan_requires_no_cache(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as stdout:
            ke_inputs.main(["plan", "--map-text", "--wiki-mirror", "kiwix", "--work", tmp, "maps", "wiki"])
            plan = json.loads(stdout.getvalue())
            self.assertEqual(plan["download_bytes"], 26_601_056_121 + 17_843_767)
            self.assertEqual(plan["wiki_url"], fetch.WIKI_MIRRORS["kiwix"])
            self.assertFalse(list(Path(tmp).iterdir()))


if __name__ == "__main__":
    unittest.main()
