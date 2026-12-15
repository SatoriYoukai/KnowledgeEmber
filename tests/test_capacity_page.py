"""Offline capacity page, including the fixed 128 GB fallback, must match the planner."""
from pathlib import Path
import json
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ke_plan as planner
import ke_catalog
import ke_pack

HTML = (ROOT / "examples/capacity/index.html").read_text(encoding="utf8")
GB = planner.frontier.GB


def data(name):
    value, = re.findall(r'<script id="' + name + r'" type="application/json">\s*(.*?)</script>', HTML, re.S)
    return json.loads(value)


class CapacityPage(unittest.TestCase):
    def test_take_and_source_commands_choose_identical_direct_inputs(self):
        doc = ke_pack.plan_index()
        self.assertIn('<code id="take">python -I -B take/ke_fetch.py plan --capacity 128 '
                      '--profile community --omit-map-pages --wiki-mirror kiwix --json</code>', HTML)
        self.assertIn('<code id="command">python -B scripts/ke_plan.py --capacity 128 '
                      '--profile community --map-text --wiki-mirror kiwix --json</code>', HTML)
        self.assertIn('python -I -B take/ke_map_text.py plan', HTML)
        self.assertIn('const kitSize=samePlan?size:128;', HTML)
        def identities(rows):
            return {(r["url"], r["bytes"], r["cache"], r.get("sha256"), r.get("sha512")) for r in rows}
        for capacity, _, _, preferred in data("disks"):
            for opt in planner.frontier.same_disk(capacity):
                key = opt["profile"]
                kit_size = capacity if key == preferred or capacity == 128 else 128
                plan = planner.plan(capacity, key, map_text=True, wiki_mirror="kiwix")
                profile, selection = ke_pack.ke_fetch.select(
                    doc, kit_size, key, wiki_mirror="kiwix", omit_map_pages=True)
                rows = ke_catalog.downloads(selection)
                self.assertEqual(profile, key)
                self.assertEqual(len(rows), plan["download_count"])
                self.assertEqual(identities(rows.values()), identities(plan["downloads"]))

    def test_fixed_scope_and_public_numbers(self):
        rows = data("models")
        self.assertEqual([row[0] for row in rows], list(planner.frontier.FULL_PROFILES))
        disks = data("disks")
        self.assertEqual(disks, [[capacity, limit, reserve, default]
                                 for capacity, limit, default, modules, _, reserve in planner.frontier.OPTIONS
                                 if modules == planner.frontier.ALL])
        for capacity, limit, reserve, default in disks:
            fits = {key for key, base, transfer in rows if base <= (limit - reserve) * GB}
            self.assertIn(default, fits)
            self.assertEqual(fits, {r["profile"] for r in planner.frontier.same_disk(capacity)})
        for key, base, transfer in rows:
            bundle = planner.plan(128, key)
            self.assertEqual(base, bundle["media"]["estimated_base_bytes"])
            self.assertEqual(transfer, bundle["download_bytes"])

    def test_six_standard_plans(self):
        actual = re.findall(r"<tr>((?:<td>[^<]+</td>)+)</tr>", HTML)
        self.assertEqual(len(actual), len(planner.CAPACITIES))
        for cap, row in zip(planner.CAPACITIES, actual):
            plan = planner.plan(cap)
            media = plan["media"]
            self.assertEqual(re.findall(r"<td>([^<]+)</td>", row), [
                f"{cap} GB", f'{media["estimated_base_bytes"]/GB:.2f}', str(media["proposed_content_gb"]),
                str(media["recovery_reserve_gb"]), str(media["ceiling_gb"]), str(plan["download_count"])])

    def test_static_comparison_and_offline_access(self):
        rows = re.findall(r'<div class="row"[^>]*>(.*?)</div>', HTML)[1:]
        self.assertEqual(len(rows), 4)
        for html, (key, base, transfer) in zip(rows, data("models")):
            room = 103 - base / GB
            self.assertIn(f"<small>{key}</small>", html)
            self.assertIn(f"<span>{transfer/GB:.2f}</span><span>{base/GB:.2f}</span>", html)
            self.assertIn(f"<b>{room:.2f}</b>", html)
            self.assertIn(("余 " if room >= 25 else "差 ") + f"{abs(room-25):.2f}", html)
        self.assertIn("default-src 'none'", HTML)
        self.assertNotRegex(HTML, r'(?i)\b(?:src|href|action)=|https?://|fetch\(|localStorage|XMLHttpRequest')


if __name__ == "__main__":
    unittest.main()
