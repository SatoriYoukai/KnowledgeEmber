"""Comprehensive offline tests for KE v0.3 adaptive builder, mirror failover, .meta4, legal evidence audit,
release assembly, resilient_io safety, 5 path fixes, and standalone seed kit.
"""

from __future__ import annotations

from contextlib import contextmanager
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_builder
    import ke_mirrors
finally:
    sys.path.pop(0)


def make_meta4_xml(
    filename: str,
    payload: bytes,
    mirrors: list[tuple[int, str, str]],
    *,
    piece_size: int | None = None,
) -> bytes:
    sha256 = hashlib.sha256(payload).hexdigest()
    pieces_xml = ""
    if piece_size:
        ph = []
        for i in range(0, len(payload), piece_size):
            ph.append(f"      <hash>{hashlib.sha256(payload[i:i + piece_size]).hexdigest()}</hash>")
        pieces_xml = f'    <pieces length="{piece_size}" type="sha-256">\n' + "\n".join(ph) + "\n    </pieces>\n"
    urls_xml = "\n".join(
        f'    <url location="{loc}" priority="{prio}">{url}</url>' for prio, loc, url in mirrors
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<metalink xmlns="urn:ietf:params:xml:ns:metalink">\n'
        f'  <file name="{filename}">\n'
        f"    <size>{len(payload)}</size>\n"
        f'    <hash type="sha-256">{sha256}</hash>\n'
        f"{pieces_xml}"
        f"{urls_xml}\n"
        "  </file>\n"
        "</metalink>\n"
    ).encode("utf-8")


class ManifestAndPlanningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = ke_builder.load_manifest()

    def test_manifest_schema_and_runtime_profile_fields(self):
        self.assertEqual(self.manifest["schema"], 2)
        self.assertEqual(len(self.manifest["assets"]), 84)
        self.assertIn("legacy_profile_mapping", self.manifest)
        profiles = self.manifest["profiles"]
        for key in ("v03-pocket", "v03-rescue", "v03-field", "v03-balanced", "v03-community", "v03-archive", "addon-35b"):
            self.assertIn(key, profiles)
            self.assertGreaterEqual(profiles[key]["default_ctx_size"], 4096)
            self.assertIn(profiles[key]["kv_cache_quant"], ("q8_0", "q4_0"))
            self.assertEqual(profiles[key]["unified_llama_cpp_release"], "b13267")

        # Every model must provide ModelScope + HuggingFace + hf-mirror mirrors
        models = [a for a in self.manifest["assets"] if a["category"] == "model"]
        self.assertGreaterEqual(len(models), 11)
        for m in models:
            names = {x["name"] for x in m["mirrors"]}
            self.assertTrue({"modelscope", "huggingface", "hf_mirror"} <= names, f"{m['id']} missing mirrors")
            self.assertRegex(m["sha256"], r"^[0-9a-f]{64}$")

        # Schema 1 and schema 2 profile names must remain disjoint.
        legacy_profiles = json.loads((ROOT / "config" / "profiles.json").read_text(encoding="utf-8"))
        self.assertEqual(set(legacy_profiles),
                         {"rescue", "field", "balanced", "qwen4", "community", "archive", "legacy"})
        self.assertTrue(set(legacy_profiles).isdisjoint(profiles))

    def test_84_asset_legal_refactoring_matches_audit_appendix_b(self):
        by_id = {a["id"]: a for a in self.manifest["assets"]}

        # Every single one of the 84 assets must have non-empty HTTPS license_evidence_url & license_review_note
        for aid, asset in by_id.items():
            self.assertTrue(asset["license_evidence_url"].startswith("https://"), f"{aid} missing evidence URL")
            self.assertGreaterEqual(len(asset["license_review_note"].strip()), 12, f"{aid} review note too short")

        # B-07 & B-08 frozen assets must be Tier B with corrected license_spdx
        self.assertEqual(by_id["phet-zh-cn-all"]["redistribution_tier"], "tier_b_manifest_only")
        self.assertEqual(by_id["phet-zh-cn-all"]["license_spdx"], "CC-BY-NC-4.0")
        self.assertEqual(by_id["borden-field-medicine"]["redistribution_tier"], "tier_b_manifest_only")
        self.assertEqual(by_id["borden-field-medicine"]["license_spdx"], "PD-USGov-With-Third-Party-Photos")
        self.assertEqual(by_id["gutenberg-zh-all"]["redistribution_tier"], "tier_b_manifest_only")
        self.assertEqual(by_id["gutenberg-zh-all"]["license_spdx"], "US-Public-Domain-And-Gutenberg-Trademark")

        # All Appendix B demoted/pending items must be Tier B
        must_be_tier_b = [
            "wikipedia-zh-all-maxi", "wikipedia-en-top-maxi",
            "wikipedia-zh-medicine-maxi", "wikipedia-en-medicine-maxi",
            "appropedia-en-maxi", "wikibooks-zh-maxi", "wikiversity-zh-maxi",
            "wikisource-zh-nopic", "wikivoyage-zh-maxi",
            "devdocs-c", "devdocs-cpp", "devdocs-javascript", "devdocs-git",
            "devdocs-sqlite", "devdocs-html", "devdocs-css", "devdocs-http",
            "archwiki-en-maxi", "mankier-en-all", "mdn-en-all",
            "ready-gov-en", "beready-uk-en", "maps-comaps-offline-nav",
            "us-army-fm-21-76", "us-army-fm-4-25-11",
            "us-navy-neets-mod01", "us-navy-neets-mod02",
            "doe-hdbk-1011-electrical-science", "maps-osm-fr-china-province-template",
        ]
        for aid in must_be_tier_b:
            self.assertEqual(by_id[aid]["redistribution_tier"], "tier_b_manifest_only", f"{aid} must be Tier B")

        # 4 military Archive.org PDFs must label mirror as archive_org (not official)
        for mid in ("us-army-fm-21-76", "us-army-fm-4-25-11", "us-navy-neets-mod01", "us-navy-neets-mod02"):
            self.assertEqual(by_id[mid]["mirrors"][0]["name"], "archive_org", f"{mid} mirror name should be archive_org")
            self.assertEqual(by_id[mid]["verification"]["type"], "manual_portal_only")
            note = by_id[mid]["license_review_note"]
            self.assertIn("historical SHA-1 and MD5", note)
            self.assertIn("No SHA-256 or SHA-512", note)

        # StackExchange 7 sites reflect exact multi-era CC-BY-SA-2.5-3.0-4.0
        for seid in ("se-engineering", "se-electronics", "se-diy", "se-gardening", "se-ham-radio", "se-outdoors", "se-unix"):
            self.assertEqual(by_id[seid]["redistribution_tier"], "tier_a_redistributable")
            self.assertEqual(by_id[seid]["license_spdx"], "CC-BY-SA-2.5-3.0-4.0")

        # N-07: Gemma 4 E4B clearly notes text-only / no vision projector bundled
        self.assertIn("mmproj", by_id["gemma4-e4b-it-q4km"]["notes"].lower())
        self.assertIn("text-only", by_id["gemma4-e4b-it-q4km"]["notes"].lower())

        # M-13: OSM.fr provincial checksum uses {province_slug}.osm.pbf.md5 and distinct province sizes
        osm_tpl = by_id["maps-osm-fr-china-province-template"]
        self.assertEqual(
            osm_tpl["verification"]["checksum_url_template"],
            "https://download.openstreetmap.fr/extracts/asia/china/{province_slug}.osm.pbf.md5",
        )
        est = osm_tpl["province_estimated_bytes"]
        self.assertEqual(est["guangdong"], 198 * ke_builder.MIB)
        self.assertEqual(est["sichuan"], 115 * ke_builder.MIB)
        self.assertEqual(est["zhejiang"], 96 * ke_builder.MIB)
        self.assertNotEqual(est["guangdong"], est["zhejiang"])

    def test_small_disks_use_separate_budgets_and_licensed_categories(self):
        profiles = self.manifest["profiles"]
        for profile in profiles.values():
            self.assertLessEqual(set(profile["optional_addons"]), {"addon-35b", "national-osm"})
        for disk, ceiling in ((1, 0), (4, 50), (8, 35), (16, 35)):
            for tier in ("tier_a_only", "include_tier_b"):
                with self.subTest(disk=disk, tier=tier):
                    plan = ke_builder.build_plan(disk_gb=disk, ram_gb=4, tier=tier)
                    cap = plan["capacity"]
                    self.assertEqual(cap["max_model_ratio_limit_pct"], ceiling)
                    self.assertLessEqual(100 * cap["model_and_runtime_bytes"], ceiling * cap["usable_bytes"])
                    self.assertGreaterEqual(cap["free_headroom_bytes"], 0)
                    if disk == 1:
                        self.assertFalse(plan["assets"])
                        self.assertEqual(plan["maker_storage"]["pool_download_bytes"], 0)
                        continue
                    ids = {a["id"] for a in plan["assets"]}
                    self.assertLessEqual({ke_builder.CPU_RUNTIME, "spark-x26-1.7b-q4km"}, ids)
                    categories = {a["category"] for a in plan["assets"]}
                    self.assertEqual("knowledge_medical" in categories, tier == "include_tier_b")
                    self.assertEqual("knowledge_stem" in categories, tier == "include_tier_b" and disk >= 8)

    def test_archive_description_tracks_tier_and_manual_acquisition(self):
        description = self.manifest["profiles"]["v03-archive"]["description"]
        for phrase in ("Tier A", "Tier A+B", "medical", "manual portal"):
            self.assertIn(phrase.lower(), description.lower())
        for tier in ("tier_a_only", "include_tier_b"):
            plan = ke_builder.build_plan(disk_gb=256, ram_gb=32, vram_gb=16, tier=tier)
            assets = plan["assets"]
            self.assertEqual(any(a["category"] == "knowledge_medical" for a in assets), tier == "include_tier_b")
            self.assertEqual(any(a["acquisition_mode"] == "manual_portal_only" for a in assets), tier == "include_tier_b")

    def test_multi_capacity_adaptive_plans_fit_real_binary_usable_space(self):
        for disk_gb, ram_gb, vram_gb in [(4, 4, 0), (32, 8, 4), (64, 16, 8), (128, 16, 8), (256, 32, 16)]:
            with self.subTest(disk_gb=disk_gb):
                plan = ke_builder.build_plan(
                    disk_gb=disk_gb,
                    ram_gb=ram_gb,
                    vram_gb=vram_gb,
                    region="杭州",
                    mirror_preset="cn",
                    tier="tier_a_only",
                )
                cap = plan["capacity"]
                self.assertEqual(plan["inputs"]["region"]["province_slug"], "zhejiang")
                self.assertLess(cap["usable_gib"], disk_gb)
                self.assertLessEqual(
                    cap["total_installed_bytes"] + cap["parity_reserve_bytes"],
                    cap["usable_bytes"],
                )
                self.assertGreaterEqual(cap["free_headroom_bytes"], 0)
                mk = plan["maker_storage"]
                self.assertLess(mk["maker_peak_hardlink_bytes"], mk["maker_peak_copy_bytes"])
                self.assertGreater(mk["hardlink_saved_bytes"], 0)
                # M-17: archive_unpacked_bytes accounts for full unpacked archive size alongside pool zip
                self.assertGreater(mk["archive_unpacked_bytes"], 0)
                self.assertIn("read-only", mk["hardlink_assumptions"])
                runtime_ids = [a["id"] for a in plan["assets"] if a["category"] == "runtime"]
                self.assertTrue(all("b13267" in rid or "cudart" in rid for rid in runtime_ids))
                # Step 5 must be an executable `ke_builder.py assemble` command (B-09)
                self.assertIn("assemble --plan ", plan["steps"][-1]["command"])
                self.assertIn("--verify", plan["steps"][-1]["command"])

    def test_published_capacity_rows_match_plans(self):
        detail = (ROOT / "docs/CAPACITY.md").read_text(encoding="utf-8")
        summary = (ROOT / "README.md").read_text(encoding="utf-8")
        fetch = (ROOT / "docs/FETCH.md").read_text(encoding="utf-8")
        rows = [line for line in detail.splitlines() if line.startswith("| ") and "| Tier A" in line
                and "v03-" in line]
        self.assertEqual(len(rows), 10)
        compact = []
        for line in rows:
            with self.subTest(row=line):
                disk, _, name, memory, track, *_ = [s.strip() for s in line.strip("|").split("|")]
                ram, vram = map(int, memory.removesuffix(" GB").split(" / "))
                addon = "+addon-35b" in name
                plan = ke_builder.build_plan(
                    disk_gb=int(disk), ram_gb=ram, vram_gb=vram, include_addon_35b=addon,
                    region="浙江", tier={"Tier A": "tier_a_only", "Tier A+B": "include_tier_b"}[track])
                cap, mk = plan["capacity"], plan["maker_storage"]
                assets = plan["assets"]
                direct = [a for a in assets if a["acquisition_mode"] == "direct_download"]
                model = cap["model_and_runtime_bytes"]
                knowledge = cap["knowledge_and_maps_bytes"]
                payload = model + knowledge
                ratio = f"{model / cap['usable_bytes']:.1%} / {model / payload:.1%}"
                cells = [disk, f"{cap['usable_bytes'] / 2**30:.2f}", f"`{plan['profile']}`", memory, track,
                         f"{model / 2**30:.2f}", ratio, f"{knowledge / 2**30:.2f}", f"{knowledge / payload:.1%}",
                         f"{mk['same_volume_peak_bytes'] / 2**30:.2f}", f"{mk['copy_peak_bytes'] / 2**30:.2f}",
                         f"{cap['planned_total_bytes'] / 2**30:.2f}", f"{len(assets)} / {len(direct)}"]
                self.assertEqual(line, "| " + " | ".join(cells) + " |")
                if not (disk == "128" and addon):
                    for idx in (1, 5, 7, 11):
                        cells[idx] += " GiB"
                    cells[0] += " GB"
                    compact.append("| " + " | ".join(cells[:9] + cells[11:]) + " |")
                if disk == "128" and not addon:
                    self.assertIn(f"{48_334_350_708 - model:,} B", detail)
                    for key in ("pool_download_bytes", "fetch_budget_bytes"):
                        for doc in (detail, fetch):
                            self.assertIn(f"{mk[key]:,} B", doc)
        self.assertEqual(len(compact), 9)
        self.assertEqual([line for line in summary.splitlines() if line.startswith("| ") and "v03-" in line],
                         compact)

    def test_full_2700_grid_zero_25pct_usable_and_payload_violations(self):
        """M-14: Verify ALL 2,700 combinations (32..256 GB x {4,8,16} RAM x {0,4} VRAM x {Tier A, A+B}) have 0 violations."""
        checked = 0
        for disk_gb in range(32, 257):
            for ram_gb in (4, 8, 16):
                for vram_gb in (0, 4):
                    for tier in ("tier_a_only", "include_tier_b"):
                        checked += 1
                        plan = ke_builder.build_plan(
                            disk_gb=disk_gb,
                            ram_gb=ram_gb,
                            vram_gb=vram_gb,
                            region="浙江",
                            tier=tier,
                            include_addon_35b=False,
                        )
                        cap = plan["capacity"]
                        direct = sum(a["installed_bytes"] for a in plan["assets"]
                                     if a["acquisition_mode"] == "direct_download")
                        models = sum(a["installed_bytes"] for a in plan["assets"]
                                     if a["category"] in ("runtime", "model"))
                        self.assertLessEqual(models * 4, min(direct, cap["usable_bytes"]))
                        self.assertLessEqual(models * 4, sum(a["installed_bytes"] for a in plan["assets"]))
                        self.assertLessEqual(
                            cap["model_share_of_usable_pct"],
                            25.0,
                            f"usable >25% at disk={disk_gb}, ram={ram_gb}, vram={vram_gb}, tier={tier}",
                        )
                        self.assertLessEqual(
                            cap["model_share_of_payload_pct"],
                            25.0,
                            f"payload >25% at disk={disk_gb}, ram={ram_gb}, vram={vram_gb}, tier={tier}",
                        )
                        self.assertGreaterEqual(cap["free_headroom_bytes"], 0)
        self.assertEqual(checked, 2700)

    def test_profile_thresholds_hardware_guards_and_negative_input_rejection(self):
        self.assertEqual(ke_builder.build_plan(disk_gb=1)["profile"], "below-minimum")
        with self.assertRaises(ValueError):
            ke_builder.build_plan(disk_gb=32, region="")
        with self.assertRaises(ValueError):
            ke_builder.build_plan(disk_gb=32, bbox="115,20,116,21")
        weak = ke_builder.build_plan(disk_gb=128, ram_gb=4, vram_gb=48, include_addon_35b=True)
        self.assertEqual(weak["inputs"]["addon_35b_status"], "carry_only_unverified_on_host")
        self.assertEqual(weak["runtime_config"]["per_model"]["spark-x26-1.7b-q4km"]["kv_cache_quant"], "q8_0")
        # M-14: Profile labels come strictly from manifest min_disk_gb thresholds
        self.assertEqual(ke_builder.build_plan(disk_gb=4, ram_gb=4)["profile"], "v03-pocket")
        self.assertEqual(ke_builder.build_plan(disk_gb=24, ram_gb=16)["profile"], "v03-rescue")
        self.assertEqual(ke_builder.build_plan(disk_gb=48, ram_gb=16)["profile"], "v03-field")
        self.assertEqual(ke_builder.build_plan(disk_gb=96, ram_gb=16)["profile"], "v03-balanced")
        self.assertEqual(ke_builder.build_plan(disk_gb=128, ram_gb=16)["profile"], "v03-community")
        self.assertEqual(ke_builder.build_plan(disk_gb=256, ram_gb=16)["profile"], "v03-archive")

        # M-15: 16 GB / 4 GB RAM / 4 GB VRAM must NOT select CUDA runner requiring min_ram_gb=8
        low_ram_gpu = ke_builder.build_plan(disk_gb=16, ram_gb=4, vram_gb=4, tier="include_tier_b")
        ids = {a["id"] for a in low_ram_gpu["assets"]}
        self.assertNotIn("llama-cpp-b13267-win-cuda-x64", ids)
        self.assertNotIn("cudart-12.4-win-x64", ids)

        # Negative RAM / VRAM / disk inputs must raise ValueError
        for bad_kwargs in (
            {"disk_gb": 0},
            {"disk_gb": -16},
            {"disk_gb": 64, "ram_gb": -4},
            {"disk_gb": 64, "vram_gb": -1},
            {"disk_gb": True},
        ):
            with self.subTest(bad_kwargs=bad_kwargs), self.assertRaises(ValueError):
                ke_builder.build_plan(**bad_kwargs)

    def test_128gb_default_model_ratio_at_most_25_percent(self):
        for tier in ("tier_a_only", "include_tier_b"):
            with self.subTest(tier=tier):
                plan = ke_builder.build_plan(
                    disk_gb=128,
                    ram_gb=16,
                    vram_gb=8,
                    region="浙江",
                    mirror_preset="cn",
                    tier=tier,
                    include_addon_35b=False,
                )
                cap = plan["capacity"]
                self.assertAlmostEqual(cap["usable_gib"], 115.04, delta=0.5)
                self.assertLessEqual(cap["model_share_of_usable_pct"], 25.0)
                self.assertLessEqual(cap["model_share_of_payload_pct"], 25.0)
                self.assertGreaterEqual(cap["knowledge_share_of_payload_pct"], 75.0)
                self.assertGreaterEqual(cap["knowledge_and_maps_gib"], 70.0)
                ids = {a["id"] for a in plan["assets"]}
                self.assertIn("qwen35-9b-q4km", ids)
                self.assertIn("spark-x26-4b-q4km", ids)
                self.assertIn("qwen35-4b-q4km", ids)
                self.assertFalse(any("35b" in aid for aid in ids))

    def test_addon_35b_strict_guards_no_silent_swap_and_carry_only_flag(self):
        # Even on 256 GB + 64 GB RAM, 35B is NOT selected unless --include-addon-35b is passed
        base_256 = ke_builder.build_plan(disk_gb=256, ram_gb=64, vram_gb=24, tier="include_tier_b", include_addon_35b=False)
        self.assertFalse(any("35b" in a["id"] for a in base_256["assets"]))

        # M-15: Under 128 GB (e.g. 64 GB, 72 GB, 108 GB), MUST skip 35B, NEVER silently swap Qwen3.5, NEVER switch KV to q4_0!
        for small_disk in (64, 72, 108):
            with self.subTest(disk_gb=small_disk):
                p = ke_builder.build_plan(disk_gb=small_disk, ram_gb=32, vram_gb=0, tier="include_tier_b", include_addon_35b=True)
                ids = {a["id"] for a in p["assets"]}
                self.assertFalse(any("35b" in aid for aid in ids), f"35B leaked on {small_disk} GB")
                self.assertNotIn("qwen35-35b-a3b-ud-iq4xs", ids)
                self.assertFalse(p["inputs"]["addon_35b_selected"])
                self.assertNotIn("+addon-35b", p["profile"])
                self.assertEqual(p["runtime_config"]["kv_cache_quant"], "q8_0")

        # 128 GB + RAM 32 GB (< 48 GB): selects Qwen4-35B within <=45% usable and marks carry_only_unverified_on_host
        with_35b = ke_builder.build_plan(disk_gb=128, ram_gb=32, vram_gb=16, tier="include_tier_b", include_addon_35b=True)
        ids = {a["id"] for a in with_35b["assets"]}
        self.assertIn("qwen4-35b-a3b-ud-q4km-00001", ids)
        self.assertIn("qwen4-35b-a3b-ud-q4km-00002", ids)
        self.assertIn("qwen4-35b-a3b-mmproj-f16", ids)
        self.assertNotIn("qwen35-35b-a3b-ud-iq4xs", ids)
        self.assertLessEqual(with_35b["capacity"]["model_share_of_usable_pct"], 45.0)
        self.assertEqual(with_35b["inputs"]["addon_35b_status"], "carry_only_unverified_on_host")
        self.assertTrue(any("carry_only_unverified_on_host" in w for w in with_35b["warnings"]))
        self.assertEqual(with_35b["runtime_config"]["kv_cache_quant"], "q4_0")
        runtimes = [a["id"] for a in with_35b["assets"] if a["category"] == "runtime"]
        self.assertEqual(len([r for r in runtimes if "llama-cpp" in r and "cuda" in r]), 1)

        # 128 GB + RAM 48 GB: host_capable
        host_ok = ke_builder.build_plan(disk_gb=128, ram_gb=48, vram_gb=16, tier="include_tier_b", include_addon_35b=True)
        self.assertEqual(host_ok["inputs"]["addon_35b_status"], "host_capable")

        cfg = self.manifest["profiles"]["addon-35b"]
        self.assertEqual((cfg["min_ram_gb"], cfg["gpu_min_ram_gb"], cfg["gpu_min_vram_gb"]), (48, 8, 48))
        addon = [a for a in self.manifest["assets"] if a["addon_group"] == "addon-35b"]
        self.assertEqual([a["min_ram_gb"] for a in addon], [48] * 3)
        for tier, vram, ready in (("include_tier_b", 48, True), ("include_tier_b", 47, False),
                                  ("tier_a_only", 48, False)):  # CUDA without bundled cudart
            plan = ke_builder.build_plan(disk_gb=128, ram_gb=8, vram_gb=vram, tier=tier, include_addon_35b=True)
            status = "host_capable" if ready else "carry_only_unverified_on_host"
            self.assertEqual(plan["inputs"]["addon_35b_status"], status)
            self.assertEqual([a["host_compatibility"] for a in plan["assets"] if a["id"] in ke_builder.ADDON_35B],
                             [status] * 3)

    def test_region_resolution_single_source_and_never_falls_back_to_zhejiang(self):
        # Known presets from config/maps/regions.json resolve cleanly with <=1 GiB recommended_maxzoom
        _, catalog_regions = ke_builder.load_regions_catalog()
        known_ids = {r["id"].lower() for r in catalog_regions}
        for inp, expected_slug in [("浙江", "zhejiang"), ("浙江省", "zhejiang"), ("杭州", "zhejiang"), ("上海市", "shanghai"), ("四川", "sichuan"), ("广东", "guangdong")]:
            info = ke_builder.resolve_region(inp)
            self.assertEqual(info["province_slug"], expected_slug)
            self.assertLessEqual(info["estimated_map_range_bytes"], ke_builder.RANGE_BUDGET_LIMIT_BYTES)

        # Unlisted regions (e.g. 广西壮族自治区/新疆维吾尔自治区/宁夏回族自治区/福建/火星 if not in regions.json)
        # MUST NEVER silently resolve to zhejiang!
        for region_query, expected_slug in [
            ("广西壮族自治区", "guangxi"),
            ("新疆维吾尔自治区", "xinjiang"),
            ("宁夏回族自治区", "ningxia"),
            ("福建", "fujian"),
        ]:
            if expected_slug in known_ids:
                info = ke_builder.resolve_region(region_query)
                self.assertEqual(info["province_slug"], expected_slug)
                self.assertNotEqual(info["province_slug"], "zhejiang")
            else:
                with self.assertRaisesRegex(ValueError, "--bbox"):
                    ke_builder.resolve_region(region_query)

        # Guaranteed unknown region name ALWAYS raises ValueError asking for --bbox
        with self.assertRaisesRegex(ValueError, "--bbox"):
            ke_builder.resolve_region("不存在省自治区")

        # Explicit --bbox allows non-preset regions cleanly without falling back to zhejiang
        custom_plan = ke_builder.build_plan(
            disk_gb=128, ram_gb=16, region="福建", bbox="115.85,23.55,120.72,28.32", tier="include_tier_b"
        )
        self.assertEqual(custom_plan["inputs"]["region"]["province_slug"], "fujian")
        self.assertTrue(custom_plan["inputs"]["region"]["custom_bbox"])
        self.assertIn("福建", custom_plan["runtime_entrypoints"]["region_map_argv"])
        self.assertLessEqual(custom_plan["inputs"]["region"]["estimated_map_range_bytes"], ke_builder.RANGE_BUDGET_LIMIT_BYTES)
        osm_asset = next(a for a in custom_plan["assets"] if a["id"] == "maps-osm-fr-fujian")
        self.assertEqual(osm_asset["size_bytes"], 84 * ke_builder.MIB)
        self.assertTrue(osm_asset["verification"]["checksum_url"].endswith("/fujian.osm.pbf.md5"))

    def test_national_osm_needs_explicit_plan_and_fetch_permission(self):
        national = "maps-geofabrik-china-osm"
        _, regions = ke_builder.load_regions_catalog()
        self.assertEqual(len(regions), 9)
        for row in regions:
            for tier in ("tier_a_only", "include_tier_b"):
                args = dict(disk_gb=32, ram_gb=8, vram_gb=4, tier=tier, region=row["id"])
                preset = ke_builder.build_plan(**args)
                explicit = ke_builder.build_plan(**args, bbox=",".join(map(str, row["bbox"])))
                with self.subTest(region=row["id"], tier=tier):
                    self.assertEqual(preset["assets"], explicit["assets"])
                    self.assertEqual(preset["maker_storage"], explicit["maker_storage"])
                    self.assertFalse(preset["inputs"]["region"]["china_osm_selected"])
                    self.assertNotIn(national, {a["id"] for a in preset["assets"]})
                    self.assertNotIn("--include-national-osm", str(preset["steps"]))
                    national_plan = ke_builder.build_plan(**args, include_national_osm=True)
                    self.assertTrue(national_plan["inputs"]["region"]["china_osm_selected"])
                    self.assertEqual(sum(a["id"] == national for a in national_plan["assets"]), 1)
                    self.assertEqual(ke_builder._canonical_plan(national_plan["inputs"]), national_plan)

        with tempfile.TemporaryDirectory() as tmp:
            plan, pool = Path(tmp) / "plan", Path(tmp) / "pool"
            cli = ["plan", "--name", "Guangdong", "--disk-gb", "32", "--ram-gb", "8",
                   "--vram-gb", "4", "--json", "--out", str(plan)]
            self.assertEqual(ke_builder.main(cli), 0)
            default = json.loads(plan.read_bytes())
            self.assertEqual(default["license_summary"]["direct_download_count"], 12)
            self.assertEqual(default["maker_storage"]["fetch_budget_bytes"], 17_984_725_676)
            fetch = dict(plan_path=plan, pool_dir=pool, only_ids=[national], max_bytes=42)
            with MirrorWireTests.transport(), self.assertRaisesRegex(ValueError, "not present"):
                ke_builder.run_fetch(**fetch, include_national_osm=True)
            for args in (cli, ["fetch", "--plan", str(plan), "--pool", str(pool), "--max-bytes", "42"]):
                with patch.object(sys, "stderr", io.StringIO()), self.assertRaises(SystemExit) as error:
                    ke_builder.main([*args, "--include-national"])
                self.assertEqual(error.exception.code, 2)
            self.assertEqual(ke_builder.main([*cli, "--include-national-osm"]), 0)
            approved = json.loads(plan.read_bytes())
            self.assertEqual(approved["license_summary"]["direct_download_count"], 13)
            self.assertEqual(approved["maker_storage"]["fetch_budget_bytes"], 19_660_911_058)
            for step in approved["steps"][1:3]:
                self.assertIn("--include-national-osm", step["argv"])
            with MirrorWireTests.transport(), self.assertRaisesRegex(ValueError, "--include-national-osm"):
                ke_builder.run_fetch(**fetch)
            self.assertFalse(pool.exists())
            for bad in (1, "false", None):
                with self.assertRaises(ValueError):
                    ke_builder.build_plan(disk_gb=32, include_national_osm=bad)
            with self.assertRaisesRegex(ValueError, "--include-national-osm"):
                ke_builder.build_plan(disk_gb=4, include_national_osm=True)

    def test_default_model_and_wikipedia_choices_match_profile_notes(self):
        for disk, ram, vram in ((32, 8, 4), (64, 16, 8), (128, 16, 8)):
            for tier in ("tier_a_only", "include_tier_b"):
                plan = ke_builder.build_plan(disk_gb=disk, ram_gb=ram, vram_gb=vram, tier=tier)
                ids = {a["id"] for a in plan["assets"]}
                models = {a["id"] for a in plan["assets"] if a["category"] == "model"}
                expected = {"spark-x26-1.7b-q4km"}
                illustrated = disk >= 64 and tier == "include_tier_b"
                self.assertIn("wikipedia-zh-all-maxi" if illustrated else "wikipedia-zh-all-nopic", ids)
                if illustrated or disk == 128:
                    expected.update(("qwen35-4b-q4km", "qwen35-4b-mmproj-f16",
                                     "qwen35-9b-q4km", "qwen35-9b-mmproj-f16"))
                if disk == 128:
                    expected.add("spark-x26-4b-q4km")
                    savings = 48_334_350_708 - plan["capacity"]["model_and_runtime_bytes"]
                    self.assertEqual(savings, 31_415_322_266 if illustrated else 31_989_461_146)
                    self.assertIn(f"{savings:,}", self.manifest["profiles"][plan["profile"]]["description"])
                self.assertEqual(models, expected)

    def test_empty_direct_pool_has_no_fetch_command(self):
        for disk, ram in ((1, 4), (32, 1)):
            for tier in ("tier_a_only", "include_tier_b"):
                plan = ke_builder.build_plan(disk_gb=disk, ram_gb=ram, tier=tier)
                self.assertEqual(plan["maker_storage"]["fetch_budget_bytes"], 0)
                self.assertEqual(plan["license_summary"]["direct_download_count"], 0)
                self.assertTrue(all("fetch" not in row["argv"] for row in plan["steps"]))
                self.assertNotIn("--pool-index-sha256", plan["runtime_entrypoints"]["assemble_command"])

    def test_profile_mutations_fail_before_plan_fetch_assembly_and_verify(self):
        lock = json.loads((ROOT / "config/v03-license-lock.json").read_bytes())
        self.assertEqual(lock["profiles"], self.manifest["profiles"])
        self.assertEqual(ke_builder.identity(lock["profiles"]), lock["profiles_sha256"])
        self.assertEqual(ke_builder.identity(lock), ke_builder.LICENSE_LOCK)
        self.assertEqual(lock["profiles_sha256"], ke_builder.PROFILE_POLICY_SHA256)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan, pool, manifest = root / "plan", root / "pool", root / "manifest"
            cfg = dict(disk_gb=128, ram_gb=48, include_addon_35b=True)
            plan.write_text(json.dumps(ke_builder.build_plan(**cfg)), encoding="utf8")
            out = root / "out"
            ke_builder.assemble_release(plan_path=plan, pool_dir=pool, out_dir=out, allow_partial=True)
            self.assertTrue(ke_builder.verify_assembled_release(out)["ok"])
            members = self.manifest["profiles"]["addon-35b"]["default_models"]
            mutations = [("v03-pocket", "max_model_ratio", 0.55),
                         ("v03-balanced", "max_model_ratio", 0.35), ("v03-field", "max_model_ratio", 0.35),
                         ("v03-pocket", "flash_attn", 1), ("addon-35b", "unified_llama_cpp_release", "b12211"),
                         ("v03-community", "default_ctx_size", 4096)]
            mutations.extend(("addon-35b", "default_models", [m for m in members if m != removed])
                             for removed in members)
            for profile, key, value in mutations:
                with self.subTest(profile=profile, key=key, value=value):
                    altered = copy.deepcopy(self.manifest)
                    altered["profiles"][profile][key] = value
                    manifest.write_text(json.dumps(altered), encoding="utf8")
                    self.assertFalse(ke_builder.audit_license(ROOT, manifest)["ok"])
                    with self.assertRaises(ValueError):
                        ke_builder.build_plan(**cfg, manifest_path=manifest)
                    with patch.object(ke_builder, "_load_manifest_cached", return_value=altered):
                        with self.assertRaises(ValueError):
                            ke_builder.build_plan(**cfg)
                        with MirrorWireTests.transport(), self.assertRaises(ValueError):
                            ke_builder.run_fetch(plan_path=plan, pool_dir=pool, max_bytes=42)
                        with self.assertRaises(ValueError):
                            ke_builder.assemble_release(plan_path=plan, pool_dir=pool, out_dir=root / "new",
                                                        allow_partial=True)
                        with self.assertRaises(ke_mirrors.IntegrityError):
                            ke_builder.verify_assembled_release(out)
            for removed in (ke_builder.CPU_RUNTIME, *ke_builder.CUDA_PAIR, *members):
                altered = copy.deepcopy(self.manifest)
                altered["assets"] = [a for a in altered["assets"] if a["id"] != removed]
                with patch.object(ke_builder, "_load_manifest_cached", return_value=altered):
                    with self.assertRaises(ValueError):
                        ke_builder.build_plan(**cfg)

    def test_dual_track_license_isolation(self):
        plan_a = ke_builder.build_plan(disk_gb=128, ram_gb=16, vram_gb=8, tier="tier_a_only")
        plan_ab = ke_builder.build_plan(disk_gb=128, ram_gb=16, vram_gb=8, tier="include_tier_b")

        self.assertEqual(plan_a["license_summary"]["tier_b_count"], 0)
        self.assertTrue(all(a["redistribution_tier"] == "tier_a_redistributable" for a in plan_a["assets"]))
        plan_a_ids = {a["id"] for a in plan_a["assets"]}
        for tier_b_id in (
            "phet-zh-cn-all", "borden-field-medicine", "gutenberg-zh-all",
            "ifixit-zh-all", "libretexts-eng", "hesperian-wtind-zh",
            "zimgit-medicine", "cd3wd-en-all", "open-textbook-library-zh",
        ):
            self.assertNotIn(tier_b_id, plan_a_ids)

        self.assertGreater(plan_ab["license_summary"]["tier_b_count"], 0)
        ab_ids = {a["id"] for a in plan_ab["assets"]}
        self.assertIn("ifixit-zh-all", ab_ids)
        self.assertIn("zimgit-medicine", ab_ids)
        self.assertIn("cd3wd-en-all", ab_ids)

    def test_mirror_preset_ordering_cn_vs_global(self):
        plan_cn = ke_builder.build_plan(disk_gb=128, ram_gb=16, mirror_preset="cn")
        plan_gl = ke_builder.build_plan(disk_gb=128, ram_gb=16, mirror_preset="global")
        q9_cn = next(a for a in plan_cn["assets"] if a["id"] == "qwen35-9b-q4km")
        q9_gl = next(a for a in plan_gl["assets"] if a["id"] == "qwen35-9b-q4km")
        self.assertEqual(q9_cn["mirrors"][0]["name"], "modelscope")
        self.assertEqual(q9_cn["mirrors"][1]["name"], "hf_mirror")
        self.assertEqual(q9_gl["mirrors"][0]["name"], "huggingface")


class MirrorAndMeta4Tests(unittest.TestCase):
    def test_blocked_sources_are_hard_rejected(self):
        blocked_urls = [
            "https://lb.download.kiwix.org/zim/wikihow/wikihow_en_maxi_2024-01.zim",
            "https://mirrors.tuna.tsinghua.edu.cn/kiwix/zim/wikipedia/wikipedia_zh_all_maxi.zim",
            "https://mirrors.ustc.edu.cn/kiwix/zim/wikipedia/wikipedia_zh_all_maxi.zim",
            "https://mirrors.bfsu.edu.cn/kiwix/zim/wikipedia/wikipedia_zh_all_maxi.zim",
        ]
        for bad in blocked_urls:
            with self.subTest(url=bad), self.assertRaises(ke_mirrors.BlockedSourceError):
                ke_mirrors.validate_url(bad)

        with self.assertRaises(ke_mirrors.SecurityPolicyError):
            ke_mirrors.validate_url("http://dumps.wikimedia.org/kiwix/zim/test.zim")

        manifest = copy.deepcopy(ke_builder.load_manifest())
        manifest["assets"][0]["mirrors"].append(
            {"name": "bad", "region": "cn", "url": "https://mirrors.tuna.tsinghua.edu.cn/kiwix/zim/test.zim"}
        )
        with self.assertRaises(ke_mirrors.BlockedSourceError):
            ke_builder.validate_manifest(manifest)

    def test_meta4_parsing_filters_blocked_and_verifies_pieces(self):
        payload = b"Knowledge Ember v0.3 meta4 piece test payload!" * 20
        xml_bytes = make_meta4_xml(
            "sample_test_2026-12.zim",
            payload,
            [
                (1, "cn", "https://mirrors.tuna.tsinghua.edu.cn/kiwix/zim/sample_test_2026-12.zim"),
                (2, "us", "http://insecure.example.org/sample_test_2026-12.zim"),
                (20, "de", "https://ftp.fau.de/kiwix/zim/other/sample_test_2026-12.zim"),
                (10, "us", "https://dumps.wikimedia.org/kiwix/zim/other/sample_test_2026-12.zim"),
            ],
            piece_size=128,
        )
        rec = ke_mirrors.parse_meta4(xml_bytes)
        self.assertEqual(rec.filename, "sample_test_2026-12.zim")
        self.assertEqual(rec.size_bytes, len(payload))
        self.assertEqual(rec.sha256, hashlib.sha256(payload).hexdigest())
        self.assertEqual(
            [m.url for m in rec.mirrors],
            [
                "https://dumps.wikimedia.org/kiwix/zim/other/sample_test_2026-12.zim",
                "https://ftp.fau.de/kiwix/zim/other/sample_test_2026-12.zim",
            ],
        )

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.zim"
            p.write_bytes(payload)
            spec = ke_mirrors.VerificationSpec(
                algorithm="sha256",
                digest=rec.sha256,
                size_bytes=rec.size_bytes,
                source="meta4_sha256",
                piece_type=rec.piece_type,
                piece_length=rec.piece_length,
                piece_hashes=rec.piece_hashes,
            )
            ke_mirrors.verify_file_integrity(p, spec)
            bad = bytearray(payload)
            bad[200] ^= 0xFF
            p.write_bytes(bytes(bad))
            with self.assertRaises(ke_mirrors.IntegrityError):
                ke_mirrors.verify_file_integrity(p, spec)

    def test_mirror_failover_resume_and_hash_mismatch_rejection(self):
        payload = b"0123456789ABCDEF" * 64
        good_sha = hashlib.sha256(payload).hexdigest()
        tampered = b"X" * len(payload)

        asset = {
            "id": "unit-test-model",
            "size_bytes": len(payload),
            "sha256": good_sha,
            "verification": {"type": "sha256"},
            "target_path": "models/unit-test.gguf",
            "mirrors": [
                {"name": "modelscope", "region": "cn", "url": "https://modelscope.cn/models/a/b/resolve/master/u.gguf"},
                {"name": "hf_mirror", "region": "cn", "url": "https://hf-mirror.com/a/b/resolve/main/u.gguf"},
                {"name": "huggingface", "region": "global", "url": "https://huggingface.co/a/b/resolve/main/u.gguf"},
            ],
        }

        with tempfile.TemporaryDirectory() as tmp:
            pool = Path(tmp) / "pool"

            wires = (_MemoryHTTP(403, b""), _MemoryHTTP(200, tampered), _MemoryHTTP(200, payload))
            with MirrorWireTests.transport(*wires):
                res = ke_mirrors.fetch_asset(asset, pool, max_bytes=4096, mirror_preset="cn")
            for wire, host in zip(wires, (b"modelscope.cn", b"hf-mirror.com", b"huggingface.co")):
                self.assertIn(b"Host: " + host, wire.request)
            self.assertFalse(res.cache_hit)
            self.assertEqual(res.mirror_used, "huggingface")
            self.assertEqual(res.pool_path.read_bytes(), payload)
            self.assertEqual([a.status for a in res.attempts], ["failed", "integrity_error", "ok"])
            self.assertEqual(len(list((pool / ".staging").glob("*.bad-*.part"))), 1)

            with MirrorWireTests.transport():
                res2 = ke_mirrors.fetch_asset(asset, pool, max_bytes=4096, mirror_preset="cn")
            self.assertTrue(res2.cache_hit)
            self.assertEqual(res2.fetched_bytes, 0)

        with tempfile.TemporaryDirectory() as tmp:
            pool = Path(tmp) / "pool"
            wires = [_MemoryHTTP(200, tampered) for _ in asset["mirrors"]]
            with MirrorWireTests.transport(*wires), self.assertRaises(ke_mirrors.IntegrityError):
                ke_mirrors.fetch_asset(asset, pool, max_bytes=4096, mirror_preset="cn")
            self.assertFalse((pool / f"{good_sha}.asset").exists())

        with tempfile.TemporaryDirectory() as tmp:
            pool = Path(tmp) / "pool"
            staging = pool / ".staging"
            staging.mkdir(parents=True)
            (staging / f"sha256-{good_sha}.part").write_bytes(payload[:300])

            wire = _MemoryHTTP(206, payload[300:],
                               extra=f"Content-Range: bytes 300-{len(payload)-1}/{len(payload)}\r\n".encode())
            with MirrorWireTests.transport(wire):
                res = ke_mirrors.fetch_asset(asset, pool, max_bytes=4096, mirror_preset="cn")
            self.assertIn(b"Range: bytes=300-", wire.request)
            self.assertEqual(res.fetched_bytes, len(payload) - 300)
            self.assertEqual(res.pool_path.read_bytes(), payload)

        unverified = {"id": "no-hash", "size_bytes": 100, "sha256": None, "verification": {}, "mirrors": asset["mirrors"]}
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ke_mirrors.VerificationUnavailableError):
            ke_mirrors.fetch_asset(unverified, Path(tmp) / "pool", max_bytes=4096)

    def test_same_volume_hardlink_pool_uses_zero_extra_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pool_file = base / "pool" / "abc.asset"
            pool_file.parent.mkdir(parents=True)
            data = b"hardlink payload check" * 100
            pool_file.write_bytes(data)
            sha = hashlib.sha256(data).hexdigest()
            dest = base / "release" / "models" / "m.gguf"
            info = ke_mirrors.link_or_copy_from_pool(pool_file, dest, expected_sha256=sha)
            self.assertEqual(info["mode"], "hardlink")
            self.assertEqual(info["extra_bytes"], 0)
            self.assertTrue(os.path.samefile(pool_file, dest))


def minimal_pe(machine=0x8664, magic=0x020B, optional_size=240):
    """PEReader-compatible PE32+ fixture with a single non-executable data section."""
    data = bytearray(1024)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 64)
    if optional_size in (2, 40):  # Reproduce the old, header-only fixtures exactly.
        struct.pack_into("<4sH14xH2xH", data, 64, b"PE\0\0", machine, optional_size, magic)
        return bytes(data)
    struct.pack_into("<4sHH12xHH", data, 64, b"PE\0\0", machine, 1, optional_size, 0x22)
    struct.pack_into("<H6xI12xQIIH6xH6xII4xH", data, 88, magic, 512, 0x140000000,
                     4096, 512, 6, 6, 8192, 512, 3)
    directories = 0 if optional_size == 112 else 16
    struct.pack_into("<I", data, 88 + 108, directories)
    table = 88 + 112 + 8 * directories
    struct.pack_into("<8sIIII12xI", data, table, b".data", 512, 4096, 512, 512, 0xC0000040)
    return bytes(data)


@contextmanager
def assembly_inputs(base, *, use_installed=False):
    """Only substitute trusted input pins. Rebuild and verify the actual nine-item catalogue."""
    produce = ke_builder._producer
    search = produce("ke_search.py")
    rules = search.load_tier_a_rules()
    if use_installed and (ROOT / "package/resources/manuals").exists():
        yield ROOT, rules["approved_originals"]
        return

    root = base / "checkout"
    for rel in (*ke_builder.LAYER0_COMPANION_FILES, *ke_builder.NOTICE_FILES,
                *("package/" + name for name in ke_builder.UI_FILES),
                "config/v03-license-lock.json", "config/maps/regions.json", "config/components.json",
                *ke_builder._host_specs()["kiwix"]["repo"]):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, root / rel)
    spec = importlib.util.spec_from_file_location("manual_fixtures", ROOT / "tests/test_prepare_manuals.py")
    fixtures = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixtures)
    manuals = fixtures.MANUALS
    for item in [*manuals.PDFS, *manuals.EVIDENCE]:
        data = fixtures.synthetic_input(item)
        path = base / "sources" / item["href"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        item.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    archive = root / "package/resources/manuals"
    manuals.build(archive, source=base / "sources")
    for rule in rules["approved_originals"]:
        path = archive / rule["path"]
        rule.update(bytes=path.stat().st_size, sha256=ke_mirrors.hash_file(path))
    search._manuals_verifier = lambda: manuals
    search.load_tier_a_rules = lambda: rules
    with patch.object(ke_builder, "detect_base_dir", return_value=root), \
            patch.object(ke_builder, "_producer", lambda name: search if name == "ke_search.py" else produce(name)):
        yield root, rules["approved_originals"]


def check_release_schema(case, root, *, complete):
    """Exercise a re-pinned complete release and an unpinned partial release."""
    path = root / "release-manifest.json"
    original = path.read_bytes()
    doc = json.loads(original)
    case.assertIs(doc["complete"], complete)
    pending = doc["manual_or_range_pending"]
    case.assertIs(bool(pending), not complete)

    def reject(changed, error):
        raw = ke_builder._json_bytes(changed)
        path.write_bytes(raw)
        pin = hashlib.sha256(raw).hexdigest() if complete else None
        with case.assertRaisesRegex(ke_mirrors.IntegrityError, error):
            ke_builder.verify_assembled_release(root, release_manifest_sha256=pin)

    try:
        for key in doc:
            with case.subTest(removed=key):
                reject({k: v for k, v in doc.items() if k != key}, "release manifest fields")
        for key, value in (("unexpected", True), ("transfer_Mode", "hardlink")):
            with case.subTest(added=key):
                reject(doc | {key: value}, "release manifest fields")
        by_id = dict.fromkeys(pending or ["maps-protomaps-builds-metadata"], True)
        for value in ({}, "", by_id, None, [False], [None], [""], ["  "]):
            with case.subTest(pending=value):
                reject(doc | {"manual_or_range_pending": value}, "manual_or_range_pending")
    finally:
        path.write_bytes(original)


class AssembleReleaseTests(unittest.TestCase):
    def test_runner_requires_complete_pe32_plus_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "llama-server.exe"
            exe.with_name("ggml.dll").write_bytes(b"dll")
            valid = minimal_pe()

            def change(offset, value):
                return valid[:offset] + struct.pack("<I", value) + valid[offset + 4:]

            bad_second = bytearray(change(70, 2))
            struct.pack_into("<II", bad_second, 328 + 40 + 16, 1, 1024)
            for data in (valid, minimal_pe(0xAA64), minimal_pe(optional_size=112)):
                exe.write_bytes(data)
                receipt = ke_builder._version(exe, "a" * 64)
                self.assertEqual(receipt["sha256"], hashlib.sha256(data).hexdigest())
            for i, data in enumerate((
                b"MZ" + bytes(62), b"MZ" + bytes(126), valid[:63], valid[:89], valid[:-1],
                b"!!" + valid[2:], valid[:60] + bytes.fromhex("ffffffff") + valid[64:],
                valid[:60] + bytes((63, 0, 0, 0)) + valid[64:], valid[:67] + b"!" + valid[68:],
                minimal_pe(0x014C), minimal_pe(magic=0x010B), minimal_pe(optional_size=1),
                minimal_pe(optional_size=2)[:90], minimal_pe(optional_size=40)[:128],
                minimal_pe(0xAA64, optional_size=40)[:128],
                minimal_pe(optional_size=111), minimal_pe(optional_size=239), minimal_pe(optional_size=65535),
                change(70, 0), change(70, 6), change(88 + 108, 17),
                change(88 + 32, 256), change(88 + 36, 256), change(88 + 36, 768),
                change(88 + 60, 367), change(88 + 60, 1025),
                change(328 + 16, 0xFFFFFFFF), change(328 + 20, 0xFFFFFFFF), bad_second,
            )):
                with self.subTest(case=i), self.assertRaisesRegex(ValueError, "Invalid executable header"):
                    exe.write_bytes(data)
                    ke_builder._version(exe, "a" * 64)

    def test_four_gb_complete_release_has_no_map_or_broken_links(self):
        args = dict(disk_gb=4, ram_gb=4, vram_gb=0, tier="tier_a_only")
        production = ke_builder.build_plan(**args)
        ids = {a["id"] for a in production["assets"]}
        self.assertEqual(len(ids), 7)
        self.assertFalse(production["runtime_entrypoints"]["region_map_required"])
        manifest = ke_builder.load_manifest()
        manifest["assets"] = [a for a in manifest["assets"] if a["id"] in ids]
        specs = ke_builder._host_specs()
        components = ke_builder._producer("ke_components.py")
        with tempfile.TemporaryDirectory() as tmp, assembly_inputs(Path(tmp)) as (root, originals):
            base = Path(tmp)
            pool, path, out = base / "pool", base / "plan", base / "release"
            pool.mkdir()
            lengths = iter([25, 24, 32, 24, 26, 29])
            for asset in manifest["assets"]:
                if asset["category"] == "runtime":
                    data = io.BytesIO()
                    with zipfile.ZipFile(data, "w") as archive:
                        archive.writestr("llama-server.exe", minimal_pe())
                        archive.writestr("ggml.dll", b"library")
                    asset["unpacked_bytes"] = len(minimal_pe()) + len(b"library")
                    payload = data.getvalue()
                else:
                    payload = (b"GGUF" if asset["category"] == "model" else b"ZIM\x04") + asset["id"].encode()
                    payload = payload[:20].ljust(next(lengths), b".")
                asset.update(size_bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest())
                (pool / (asset["sha256"] + ".asset")).write_bytes(payload)

            # Model all five host layouts with inert bytes. No installed executables are copied.
            dummy, launcher = base / "dummy", base / "launcher"
            dummy.write_bytes(b"host fixture")
            launcher.write_bytes(minimal_pe())
            digest = ke_mirrors.hash_file(dummy)
            host = {"Start-KE.exe": (launcher, ke_mirrors.hash_file(launcher))}
            fixed = {}
            for key, spec in specs.items():
                fixed[key] = 0
                host[spec["receipt_target"]] = (dummy, digest)
                for name in (*spec["fixed"], *spec["generated"]):
                    if name in spec.get("preview", ()):
                        continue
                    host[components._target(key, name)] = (dummy, digest)
                    if name in spec["fixed"]:
                        spec["fixed"][name] = [dummy.stat().st_size, digest]
                        fixed[key] += dummy.stat().st_size
                for name in spec.get("repo", ()):
                    host["build-scripts/" + name] = (root / name, ke_mirrors.hash_file(root / name))

            with patch.object(ke_builder, "_load_manifest_cached", return_value=manifest), \
                    patch.object(ke_builder, "HOST_FIXED", fixed), \
                    patch.object(ke_builder, "_host_specs", return_value=specs), \
                    patch.object(ke_builder, "_host_inputs", return_value=(host, [])):
                plan = ke_builder.build_plan(**args)
                self.assertEqual({a["id"] for a in plan["assets"]}, ids)
                path.write_bytes(ke_builder._json_bytes(plan))
                report = ke_builder.assemble_release(plan_path=path, pool_dir=pool, out_dir=out)
                self.assertTrue(report["complete"] and report["ok"])
                self.assertEqual(report["map_status"], "not_required")
                self.assertTrue(json.loads((out / "release-manifest.json").read_bytes())["complete"])
                self.assertFalse((out / ke_builder.MAP_POINTER).exists())
                self.assertIn("未包含地区地图", (out / ke_builder.MAP_INDEX).read_text(encoding="utf8"))
                self.assertEqual(ke_builder.verify_html_links(out), [])
                pin = report["release_manifest_sha256"]
                verified = ke_builder.verify_assembled_release(out, release_manifest_sha256=pin)
                self.assertEqual(verified, report["verification"])
                self.assertTrue(verified["complete"] and verified["ok"])
                self.assertEqual(verified["broken_html_links"], 0)
                self.check_originals(out, originals)

                # A mixed placement has to prove its exact subset, even after re-pinning.
                inventory = out / "release-manifest.json"
                original = inventory.read_bytes()
                doc = json.loads(original)
                placed = [r for r in doc["files"] if "transfer_mode" in r]
                self.assertEqual(sorted(r["bytes"] for r in placed), [24, 24, 25, 26, 29, 32])
                for r in placed:
                    r["transfer_mode"] = "hardlink" if r["bytes"] == 25 else "copy"

                def check(saved):
                    doc["hardlink_summary"].update(hardlink_count=1, copy_count=5, hardlink_saved_bytes=saved)
                    raw = ke_builder._json_bytes(doc)
                    inventory.write_bytes(raw)
                    return ke_builder.verify_assembled_release(out, release_manifest_sha256=hashlib.sha256(raw).hexdigest())

                self.assertTrue(check(25)["ok"])
                check_release_schema(self, out, complete=True)
                # Each mutation receives its own fresh external digest. A valid
                # digest alone cannot establish the row schema or provenance.
                rows = {r["path"]: r for r in doc["files"]}
                for name, key, value in (("LICENSE", "transfer_Mode", "hardlink"),
                                         ("models/spark-1.7b.gguf", "unexpected", True)):
                    with self.subTest(name=name, key=key):
                        rows[name][key] = value
                        with self.assertRaisesRegex(ke_mirrors.IntegrityError, "release file fields"):
                            check(25)
                        del rows[name][key]
                self.assertEqual(rows["find.html"]["source_asset_id"], "layer0")
                for value in ("junk", None, False, "spark-x26-1.7b-q4km", "", "repository_or_map"):
                    with self.subTest(name="find.html", owner=value):
                        rows["find.html"]["source_asset_id"] = value
                        with self.assertRaisesRegex(ke_mirrors.IntegrityError, "source_asset_id"):
                            check(25)
                rows["find.html"]["source_asset_id"] = "layer0"
                for saved in (27, 26):
                    with self.assertRaisesRegex(ke_mirrors.IntegrityError, "Transfer statistics"):
                        check(saved)
                for name in ("LICENSE", "llama-server.exe", "find.html"):
                    row = next(r for r in doc["files"] if Path(r["path"]).name == name)
                    self.assertNotIn("transfer_mode", row)
                    for mode in ("INVALID", None, "hardlink", "copy", False):
                        with self.subTest(name=name, mode=mode), self.assertRaisesRegex(
                                ke_mirrors.IntegrityError, "Unexpected transfer mode"):
                            row["transfer_mode"] = mode
                            check(25)
                    del row["transfer_mode"]
                del placed[0]["transfer_mode"]
                with self.assertRaisesRegex(ke_mirrors.IntegrityError, "Invalid direct asset transfer mode"):
                    check(25)
                for mode in ("unknown", None, False):
                    with self.subTest(mode=mode), self.assertRaisesRegex(ke_mirrors.IntegrityError, "transfer mode"):
                        placed[0]["transfer_mode"] = mode
                        check(25)
                inventory.write_bytes(original)

                # Force a real dangling link in the trusted inputs. The candidate must never be published.
                failed = base / "failed"
                with (root / "package/guide.html").open("ab") as guide:
                    guide.write(b'<a href="missing.html">missing</a>')
                with self.assertRaisesRegex(ke_mirrors.IntegrityError, "Broken local HTML links"):
                    ke_builder.assemble_release(plan_path=path, pool_dir=pool, out_dir=failed)
                self.assertFalse(json.loads((failed / "release-manifest.json").read_bytes())["complete"])

    def check_originals(self, out_dir, originals):
        self.assertEqual(len(originals), 9)
        for rule in originals:
            raw = (out_dir / "resources/manuals" / rule["path"]).read_bytes()
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), (rule["bytes"], rule["sha256"]))
        self.assertIn("cdc-140835.pdf", (out_dir / "find.html").read_text(encoding="utf8"))

    def test_end_to_end_assemble_hardlinks_archives_layer0_and_verify(self):
        """B-09: Verify ke_builder.py assemble closes schema-2 plan -> pool -> release -> SHA256SUMS + verify."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pool = base / "pool"
            out_dir = base / "release"
            pool.mkdir()

            model_bytes = b"GGUF synthetic verified model payload!" * 128
            model_sha = hashlib.sha256(model_bytes).hexdigest()
            (pool / f"{model_sha}.asset").write_bytes(model_bytes)

            exe = minimal_pe()
            zip_buf = io.BytesIO()
            with zipfile.ZipFile(zip_buf, "w") as zf:
                zf.writestr("llama-b13267/llama-server.exe", exe)
                zf.writestr("llama-b13267/LICENSE", b"MIT License")
                zf.writestr("llama-b13267/ggml.dll", b"fake")
            zip_bytes = zip_buf.getvalue()
            zip_sha = hashlib.sha256(zip_bytes).hexdigest()
            (pool / f"{zip_sha}.asset").write_bytes(zip_bytes)

            # A synthetic *trusted manifest* is the input of this isolated offline fixture.
            # A caller-supplied plan may never override a production digest.
            manifest = ke_builder.load_manifest()
            by_id = {a["id"]: a for a in manifest["assets"]}
            runtime = by_id["llama-cpp-b13267-win-cpu-x64"]
            runtime.update(size_bytes=len(zip_bytes), unpacked_bytes=len(exe) + len(b"MIT License") + len(b"fake"), sha256=zip_sha)
            model = by_id["spark-x26-1.7b-q4km"]
            model.update(size_bytes=len(model_bytes), sha256=model_sha)
            manifest["assets"] = [runtime, model, by_id["maps-protomaps-builds-metadata"]]
            with patch.object(ke_builder, "_load_manifest_cached", return_value=manifest), \
                    assembly_inputs(base, use_installed=True) as (root, originals):
                plan_doc = ke_builder.build_plan(disk_gb=8, ram_gb=4)
                plan_path = base / "plan.json"
                plan_path.write_text(json.dumps(plan_doc), encoding="utf-8")
                report = ke_builder.assemble_release(plan_path=plan_path, pool_dir=pool, out_dir=out_dir,
                                                     repo_root=root, verify=True, allow_partial=True)
                self.assertTrue(report["ok"])
                self.assertTrue(report["direct_complete"])
                self.assertFalse(report["complete"])
                self.assertEqual(report["map_status"], "pending")
                self.assertIn("kiwix", report["host_missing"])
                self.assertTrue(report["verification"]["ok"])
                self.assertGreater(report["verification"]["broken_html_links"], 0)
                self.assertEqual(report["hardlink_summary"]["hardlink_count"], 1)
                self.assertEqual(report["hardlink_summary"]["extracted_file_count"], 3)
                receipt = json.loads((out_dir / runtime["target_path"] / "runtime-version.json").read_bytes())
                self.assertEqual(receipt, {"schema": 1, "runtime": "llama.cpp",
                                           "companion_files": [dict(path="ggml.dll", bytes=4,
                                                                    sha256=hashlib.sha256(b"fake").hexdigest())],
                                           "build": 13267, "bytes": len(exe), "sha256": hashlib.sha256(exe).hexdigest(),
                                           "archive_sha256": zip_sha})
                self.check_originals(out_dir, originals)
                extra = out_dir / "stray.dat"
                extra.write_bytes(b"unmanaged")
                with self.assertRaises(ke_mirrors.IntegrityError):
                    ke_builder.verify_assembled_release(out_dir)
                extra.unlink()

                # Verify hardlink identity on regular model file
                self.assertTrue(os.path.samefile(pool / f"{model_sha}.asset", out_dir / "models" / "spark-1.7b.gguf"))
                # Verify extracted archive files
                self.assertEqual((out_dir / "runtimes" / "windows-x64-llama-b13267-cpu" / "llama-server.exe").read_bytes(), exe)
                # Verify Layer 0 companions & metadata
                for rel in (*ke_builder.LAYER0_COMPANION_FILES, "LICENSE", "find.html", "SHA256SUMS", "release-manifest.json"):
                    self.assertTrue((out_dir / rel).is_file(), f"Missing {rel}")

                # Tampering with an assembled file must fail verify_assembled_release()
                (out_dir / "core" / "KE.txt").write_bytes(b"tampered")
                with self.assertRaises(ke_mirrors.IntegrityError):
                    ke_builder.verify_assembled_release(out_dir)

                # Missing direct asset fails strictly by default, succeeds with allow_partial=True
                (pool / f"{model_sha}.asset").unlink()
                out_strict = base / "release-strict"
                with self.assertRaises(FileNotFoundError):
                    ke_builder.assemble_release(plan_path=plan_path, pool_dir=pool, out_dir=out_strict, repo_root=root, verify=True, allow_partial=False)

                out_partial = base / "release-partial"
                partial_rep = ke_builder.assemble_release(
                    plan_path=plan_path, pool_dir=pool, out_dir=out_partial, repo_root=root, verify=True, allow_partial=True
                )
                self.assertTrue(partial_rep["ok"])
                self.assertFalse(partial_rep["complete"])
                self.assertEqual(partial_rep["missing_asset_count"], 1)


class AuditSeedAndHygieneTests(unittest.TestCase):
    def test_root_license_and_audit_license_passes_cleanly_on_repo(self):
        license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)
        self.assertIn("CC0 1.0", license_text)
        self.assertIn("Layer 1 Third-Party Assets", license_text)
        self.assertEqual(hashlib.sha256((ROOT / "THIRD-PARTY.md").read_bytes()).hexdigest(),
                         ke_builder.THIRD_PARTY_SHA256)

        report = ke_builder.audit_license(ROOT)
        self.assertTrue(report["ok"], f"Audit violations: {report['violations']}")
        self.assertEqual(report["layer_0_status"], "open_redistributable")
        self.assertTrue(report["checks"]["root_license_present"])
        self.assertTrue(report["checks"]["key_admission_record_valid"])
        self.assertEqual(report["checks"]["evidence_covered_assets"], 84)
        self.assertEqual(report["checks"]["hardcoded_path_hits"], 0)
        self.assertEqual(report["checks"]["blocked_source_hits"], 0)
        self.assertEqual(report["checks"]["layer0_stray_payload_count"], 0)

    def test_audit_license_enforces_strict_tier_a_whitelist_evidence_and_sha256(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. NC leak in Tier A
            bad = copy.deepcopy(ke_builder.load_manifest())
            bad["assets"][0]["redistribution_tier"] = "tier_a_redistributable"
            bad["assets"][0]["license_spdx"] = "CC-BY-NC-SA-4.0"
            mpath = Path(tmp) / "m1.json"
            mpath.write_text(json.dumps(bad), encoding="utf-8")
            rep = ke_builder.audit_license(ROOT, manifest_path=mpath)
            self.assertFalse(rep["ok"])
            self.assertTrue(any(v["check"] == "tier_a_nc_leak" for v in rep["violations"]))

            # 2. Third-Party / Mixed / Trademark marker in Tier A
            bad2 = copy.deepcopy(ke_builder.load_manifest())
            bad2["assets"][0]["redistribution_tier"] = "tier_a_redistributable"
            bad2["assets"][0]["license_spdx"] = "PD-USGov-With-Third-Party-Photos"
            mpath2 = Path(tmp) / "m2.json"
            mpath2.write_text(json.dumps(bad2), encoding="utf-8")
            rep2 = ke_builder.audit_license(ROOT, manifest_path=mpath2)
            self.assertFalse(rep2["ok"])
            self.assertTrue(any(v["check"] == "tier_a_forbidden_license_marker" for v in rep2["violations"]))

            # 3. Missing license_evidence_url / license_review_note
            bad3 = copy.deepcopy(ke_builder.load_manifest())
            bad3["assets"][0]["license_evidence_url"] = ""
            bad3["assets"][0]["license_review_note"] = ""
            mpath3 = Path(tmp) / "m3.json"
            mpath3.write_text(json.dumps(bad3), encoding="utf-8")
            rep3 = ke_builder.audit_license(ROOT, manifest_path=mpath3)
            self.assertFalse(rep3["ok"])
            checks = {v["check"] for v in rep3["violations"]}
            self.assertIn("missing_license_evidence_url", checks)
            self.assertIn("missing_license_review_note", checks)

            # 4. Normal download lacking SHA-256 (sha1_and_size) cannot enter Tier A
            bad4 = copy.deepcopy(ke_builder.load_manifest())
            fm = next(a for a in bad4["assets"] if a["id"] == "us-army-fm-21-76")
            fm["redistribution_tier"] = "tier_a_redistributable"
            fm["license_spdx"] = "MIT"
            mpath4 = Path(tmp) / "m4.json"
            mpath4.write_text(json.dumps(bad4), encoding="utf-8")
            rep4 = ke_builder.audit_license(ROOT, manifest_path=mpath4)
            self.assertFalse(rep4["ok"])
            self.assertTrue(any(v["check"] == "tier_a_missing_sha256" for v in rep4["violations"]))

    def test_assemble_seed_under_1mb_zero_broken_links_and_works_standalone(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed_dir = Path(tmp) / "ke-v03-seed"
            summary = ke_builder.assemble_seed(seed_dir, repo_root=ROOT)
            self.assertTrue(summary["under_1mb"])
            self.assertLess(summary["total_bytes"], 1024 * 1024)
            self.assertEqual(summary["broken_html_links"], 0)
            self.assertEqual(ke_builder.verify_html_links(seed_dir), [])

            sums_lines = (seed_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
            required_seed_files = {
                "AGENT-START.md",
                "LICENSE",
                "config/maps/regions.json",
                "THIRD-PARTY.md",
                "config/tier-a-rules.json",
                "config/v03-manifest.json",
                "core/KE.txt",
                "core/index.html",
                "core/locale-cn-card.html",
                "examples/powercalc/index.html",
                "examples/stockbook/index.html",
                "find.html",
                "ke_builder.py",
                "ke_mirrors.py",
                "offgrid-power/OFFGRID-POWER.txt",
                "offgrid-power/index.html",
                "prepare-region-map.py",
            }
            actual_seed_files = set()
            for line in sums_lines:
                digest, rel = line.split("  ", 1)
                actual_seed_files.add(rel)
                self.assertEqual(hashlib.sha256((seed_dir / rel).read_bytes()).hexdigest(), digest)
            self.assertTrue(required_seed_files.issubset(actual_seed_files))

            # Execute standalone ke_builder.py inside isolated seed directory (no repo access)
            plan_out = Path(tmp) / "standalone-plan.json"
            proc = subprocess.run(
                [
                    sys.executable, "-I", "-B", str(seed_dir / "ke_builder.py"),
                    "plan", "--disk-gb", "128", "--ram-gb", "16", "--vram-gb", "8",
                    "--region", "四川", "--mirror-preset", "cn", "--tier", "tier_a_only",
                    "--json", "--out", str(plan_out),
                ],
                cwd=seed_dir, capture_output=True, text=True, encoding="utf-8", timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            plan = json.loads(plan_out.read_text(encoding="utf-8"))
            self.assertEqual(plan["inputs"]["region"]["province_slug"], "sichuan")
            self.assertLessEqual(plan["inputs"]["region"]["estimated_map_range_bytes"], ke_builder.RANGE_BUDGET_LIMIT_BYTES)
            self.assertLessEqual(plan["capacity"]["model_share_of_payload_pct"], 25.0)
            self.assertIn("core/index.html", plan["layer0_companions"])
            self.assertIn("examples/stockbook/index.html", plan["layer0_companions"])
            self.assertFalse(plan["runtime_entrypoints"]["region_map_dry_run"].startswith("python -B scripts/"))
            self.assertIn("prepare-region-map.py --region sichuan", plan["runtime_entrypoints"]["region_map_dry_run"])
            for step in plan["steps"]:
                self.assertNotIn("scripts/", step["command"])
                self.assertNotIn(" > ", step["command"])
            self.assertIn("ke_builder.py assemble --plan ", plan["steps"][-1]["command"])

            # Run standalone assemble --allow-partial --verify directly from isolated seed dir
            empty_pool = Path(tmp) / "standalone-pool"
            empty_pool.mkdir()
            rel_out = Path(tmp) / "standalone-release"
            asm_proc = subprocess.run(
                [
                    sys.executable, "-I", "-B", str(seed_dir / "ke_builder.py"),
                    "assemble", "--plan", str(plan_out), "--pool", str(empty_pool),
                    "--out", str(rel_out), "--allow-partial", "--verify", "--json",
                ],
                cwd=seed_dir, capture_output=True, text=True, encoding="utf-8", timeout=20,
            )
            self.assertEqual(asm_proc.returncode, 0, asm_proc.stderr)
            asm_rep = json.loads(asm_proc.stdout)
            self.assertTrue(asm_rep["ok"])
            self.assertEqual(asm_rep["verification"]["broken_html_links"], 0)
            self.assertTrue((rel_out / "config" / "tier-a-rules.json").is_file())

            rendered = (rel_out / "find.html").read_bytes()
            self.assertEqual(rendered, (seed_dir / "find.html").read_bytes())
            self.assertIn(b'id="tier-a-alert"', rendered)
            self.assertIn(b"script-src 'sha256-", rendered)
            self.assertIn(b"function filter()", rendered)
            self.assertFalse(asm_rep["complete"])
            self.assertEqual(sum(p.stat().st_size for p in seed_dir.rglob("*") if p.is_file()), summary["total_bytes"])
            # Execute standalone prepare-region-map.py --dry-run inside isolated seed directory
            map_out = Path(tmp) / "sichuan-map-dryrun"
            mz = str(plan["inputs"]["region"]["recommended_maxzoom"])
            map_proc = subprocess.run(
                [
                    sys.executable, "-I", "-B", str(seed_dir / "prepare-region-map.py"),
                    "--region", "sichuan", "--maxzoom", mz,
                    "--output-dir", str(map_out), "--dry-run",
                ],
                cwd=seed_dir, capture_output=True, text=True, encoding="utf-8", timeout=20,
            )
            self.assertEqual(map_proc.returncode, 0, map_proc.stderr)
            budget_path = map_out / "dry-run-budget.json"
            self.assertTrue(budget_path.is_file())
            budget_doc = json.loads(budget_path.read_text(encoding="utf-8"))
            self.assertEqual(budget_doc["region_id"], "sichuan")
            self.assertTrue(budget_doc["within_budget"])
            self.assertIn("manifest_preview", budget_doc)
            self.assertFalse((map_out / "region-manifest.json").exists())
            self.assertFalse((map_out / "poi-index.json").exists())

    def test_fetch_reads_powershell_utf16le_plan_and_guides_corrupt_json(self):
        payload = b"KE v0.3 UTF-16LE plan compatibility test!" * 16
        good_sha = hashlib.sha256(payload).hexdigest()
        manifest = ke_builder.load_manifest()
        asset = next(a for a in manifest["assets"] if a["id"] == "spark-x26-1.7b-q4km")
        asset.update(size_bytes=len(payload), sha256=good_sha)
        manifest["assets"] = [asset]
        with patch.object(ke_builder, "_load_manifest_cached", return_value=manifest):
            plan_doc = ke_builder.build_plan(disk_gb=4)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            utf16_plan = base / "plan-utf16le.json"
            utf16_plan.write_bytes(json.dumps(plan_doc, ensure_ascii=False, indent=2).encode("utf-16"))
            pool = base / "pool"
            with patch.object(ke_builder, "_load_manifest_cached", return_value=manifest), \
                    patch.object(ke_builder, "load_manifest", return_value=manifest), \
                    MirrorWireTests.transport(_MemoryHTTP(200, payload)):
                res = ke_builder.run_fetch(max_bytes=len(payload), plan_path=utf16_plan, pool_dir=pool)
            self.assertTrue(res["ok"])
            self.assertEqual(res["fetched_count"], 1)
            self.assertEqual(Path(res["results"][0]["pool_path"]).read_bytes(), payload)

            bad_plan = base / "broken-utf16le.json"
            bad_plan.write_bytes('{"schema": 2, truncated'.encode("utf-16"))
            with MirrorWireTests.transport(), self.assertRaisesRegex(ValueError, "--out"):
                ke_builder.run_fetch(max_bytes=len(payload), plan_path=bad_plan, pool_dir=pool)

    def test_frozen_license_rejects_promotions_evidence_and_duplicates(self):
        mutations = [(aid, "redistribution_tier", "tier_a_redistributable") for aid in
                     ("wikipedia-zh-all-maxi", "appropedia-en-maxi", "wikisource-zh-nopic")]
        mutations += [("phet-zh-cn-all", "license_spdx", "MIT"),
                      ("devdocs-python", "license_evidence_url", ""),
                      ("devdocs-python", "license_evidence_url", "http://example.invalid/")]
        reference = next(a for a in ke_builder.load_manifest()["assets"] if a["id"] == "devdocs-bash")
        mutations.extend(("devdocs-python", key, reference[key]) for key in ("sha256", "target_path"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            for aid, key, value in mutations:
                with self.subTest(aid=aid, key=key):
                    doc = ke_builder.load_manifest()
                    item = next(a for a in doc["assets"] if a["id"] == aid)
                    self.assertNotEqual(item[key], value)
                    item[key] = value
                    if aid == "phet-zh-cn-all":
                        item["redistribution_tier"] = "tier_a_redistributable"
                        item["license_review_note"] = "Approved"
                    path.write_text(json.dumps(doc), encoding="utf8")
                    self.assertFalse(ke_builder.audit_license(ROOT, path)["ok"])

    def test_lan_first_for_24_direct_assets_public_http_rejected(self):
        base = ke_builder.build_plan(disk_gb=128, vram_gb=8)
        defaults = {a["id"] for a in base["assets"] if a["acquisition_mode"] == "direct_download"}
        self.assertEqual(len(defaults), 23)
        self.assertEqual(len(defaults - {"devdocs-gnu-make"}), 22)
        self.assertIn("剩余 22 件", (ROOT / "docs/FETCH.md").read_text(encoding="utf-8"))
        assets = ke_builder.build_plan(disk_gb=128, vram_gb=8, include_national_osm=True)["assets"]
        direct = [a for a in assets if a["acquisition_mode"] == "direct_download"]
        self.assertEqual(len(direct), 24)
        self.assertEqual({a["id"] for a in direct}, defaults | {"maps-geofabrik-china-osm"})
        for a in direct:
            spec, _ = ke_mirrors.resolve_verification(a, allow_remote_metadata=False)
            for origin in ("http://192.168.1.12:8888", "http://127.0.0.1"):
                urls = ke_mirrors.resolve_mirrors(a, lan_mirror=origin, verification=spec)
                self.assertEqual(urls[0]["name"], "lan")
                self.assertTrue(urls[0]["url"].startswith(origin + "/pool/"))
        for origin in ("http://example.org", "http://8.8.8.8"):
            with self.assertRaises(ke_mirrors.SecurityPolicyError):
                ke_mirrors.resolve_mirrors(direct[0], lan_mirror=origin)

    def test_shared_byte_meter_includes_failure_and_meta4(self):
        payload = b"abcdefgh"
        asset = dict(id="tiny", size_bytes=8, target_path="tiny", verification={"type": "sha256"},
                     sha256=hashlib.sha256(payload).hexdigest(),
                     mirrors=[{"name": name, "url": "https://" + name + ".example.org/tiny"}
                              for name in ("modelscope", "huggingface")])
        with tempfile.TemporaryDirectory() as tmp:
            pool = Path(tmp)
            first = _MemoryHTTP(200, payload[:6], length=8, failure=TimeoutError())
            second = _MemoryHTTP(200, payload)
            with MirrorWireTests.transport(first, second), self.assertRaises(ke_mirrors.BudgetExceededError):
                ke_mirrors.fetch_asset(asset, pool, max_bytes=8)
            self.assertEqual((first.body, second.body), (payload[:6], b""))
            xml = make_meta4_xml("tiny", payload, [], piece_size=4)
            asset["verification"] = dict(type="meta4_sha256", meta4_url="https://example.org/tiny.meta4")
            failed = _MemoryHTTP(200, b"", length=len(xml), failure=TimeoutError())
            with MirrorWireTests.transport(failed), self.assertRaises(ke_mirrors.VerificationUnavailableError):
                ke_mirrors.fetch_asset(asset, pool, max_bytes=4096)
            with MirrorWireTests.transport(_MemoryHTTP(200, xml), _MemoryHTTP(200, payload)):
                with self.assertRaises(ke_mirrors.BudgetExceededError):
                    ke_mirrors.fetch_asset(asset, pool, max_bytes=len(xml)+7)
            with MirrorWireTests.transport(_MemoryHTTP(200, xml), _MemoryHTTP(200, payload)):
                result = ke_mirrors.fetch_asset(asset, pool, max_bytes=len(xml)+8)
            self.assertEqual((result.pieces_verified, result.fetched_bytes), (2, len(xml)+8))

    def test_rolling_snapshot_pinned_receipt_and_pool_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pool, path = base / "pool", base / "plan.json"
            plan = ke_builder.build_plan(disk_gb=128, include_national_osm=True)
            path.write_text(json.dumps(plan), encoding="utf8")
            aid = "maps-geofabrik-china-osm"
            asset = next(a for a in plan["assets"] if a["id"] == aid)
            data = b"next daily snapshot"
            checksum = hashlib.md5(data).hexdigest().encode()
            checksum_wire = _MemoryHTTP(200, checksum)
            with MirrorWireTests.transport(checksum_wire, _MemoryHTTP(200, data)):
                result = ke_builder.run_fetch(plan_path=path, pool_dir=pool, only_ids=[aid],
                                              include_national_osm=True, max_bytes=len(checksum) + len(data))
            self.assertIn(asset["verification"]["checksum_url"].split("://")[1].split("/", 1)[1].encode(),
                          checksum_wire.request)
            self.assertEqual(result["total_fetched_bytes"], len(checksum)+len(data))
            pin = result["pool_index_sha256"]
            args = dict(plan_path=path, pool_dir=pool, out_dir=base / "partial", allow_partial=True)
            with self.assertRaises(ValueError):
                ke_builder.assemble_release(**args)
            report = ke_builder.assemble_release(**args, pool_index_sha256=pin, verify=True)
            self.assertFalse(report["complete"])
            self.assertEqual(report["assembled_assets"], [aid])
            self.assertTrue(ke_builder.verify_assembled_release(
                args["out_dir"], pool_dir=pool, pool_index_sha256=pin)["ok"])
            with self.assertRaises(ke_mirrors.IntegrityError):
                ke_builder.verify_assembled_release(args["out_dir"])
            with self.assertRaises(ke_mirrors.IntegrityError):
                ke_builder.verify_assembled_release(args["out_dir"], pool_dir=pool, pool_index_sha256="f" * 64)
            index = pool / "pool-index.json"
            raw = index.read_bytes()
            args["out_dir"] = base / "another"
            for key, val in (("pool_file", "../outside"), ("pool_file", str(path)),
                             ("manifest_sha256", "a"*64), ("checksum_url", "https://other.invalid"),
                             ("source", "manifest_sha256"), ("digest", "0"*32), ("algorithm", "sha256")):
                doc = json.loads(raw)
                doc["assets"][aid][key] = val
                index.write_text(json.dumps(doc), encoding="utf8")
                with self.assertRaises((ValueError, ke_mirrors.MirrorError)):
                    ke_builder.assemble_release(**args, pool_index_sha256=ke_mirrors.hash_file(index))
            index.write_bytes(raw)
            Path(result["results"][0]["pool_path"]).write_bytes(b"changed")
            with self.assertRaises(ke_mirrors.IntegrityError):
                ke_builder.assemble_release(**args, pool_index_sha256=pin)

    def test_plan_tampering_nonempty_junction_and_extra_files(self):
        # Keep the helper module's scripts path local to this import.
        with patch.object(sys, "path", sys.path.copy()):
            if __package__:
                from .test_resilient_io import junction
            else:
                from test_resilient_io import junction

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            path, out = base / "plan.json", base / "out"
            args = dict(plan_path=path, pool_dir=base / "pool", out_dir=out, allow_partial=True)
            for mutation in ("fetch_mode", "acquisition_mode", "assets", "none"):
                plan = ke_builder.build_plan(disk_gb=32)
                if mutation == "assets":
                    plan["assets"] = []
                elif mutation != "none":
                    plan["assets"][0][mutation] = "unknown"
                path.write_text(json.dumps(plan), encoding="utf8")
                if mutation != "none":
                    with self.assertRaises(ValueError):
                        ke_builder.assemble_release(**args)
            alias = base / "alias"
            junction(base, alias)
            for other in (alias / "out", alias / "dir/child"):
                with self.assertRaises((ValueError, ke_mirrors.MirrorError)):
                    ke_builder.assemble_seed(other)
                with self.assertRaises((ValueError, ke_mirrors.MirrorError)):
                    ke_builder.assemble_release(**(args | {"out_dir": other}))
            result = ke_builder.assemble_release(**args, verify=True)
            self.assertFalse(result["complete"])
            self.assertIn("guide.html", [r["path"] for r in result["files"]])
            extra = out / "surprise.bin"
            extra.write_bytes(bytes(1048576))
            with self.assertRaises(ValueError):
                ke_builder.assemble_seed(out)
            with self.assertRaises(ValueError):
                ke_builder.assemble_release(**args)
            with self.assertRaises(ke_mirrors.IntegrityError):
                ke_builder.verify_assembled_release(out)
            self.assertEqual(extra.stat().st_size, 1048576)
            names = ke_builder._Targets()
            names.add("guide.html")
            for collision in ("GUIDE.HTML", "guide.html/sub", "user/private"):
                with self.assertRaises(ValueError):
                    names.add(collision)

    def test_western_bbox_cli_and_malformed_archive_exit(self):
        import contextlib
        import shlex
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            self.assertEqual(ke_builder.main(["plan", "--disk-gb", "32", "--name", "Bay Area",
                                              "--bbox", "-122.5,37.7,-122.3,37.8",
                                              "--json", "--out", str(path)]), 0)
            plan = json.loads(path.read_bytes())
            for step in plan["steps"]:
                self.assertEqual(step["argv"], shlex.split(step["command"]))
            self.assertFalse(plan["inputs"]["region"]["china_osm_selected"])
            self.assertNotIn("maps-geofabrik-china-osm", {a["id"] for a in plan["assets"]})
            self.assertEqual(plan, ke_builder._canonical_plan(plan["inputs"]))
            for bounds in ("1,2,1.00000001,4", "1,2,4,2.00000001"):
                with self.assertRaisesRegex(ValueError, "collapses"):
                    ke_builder.build_plan(disk_gb=32, region="Thin", bbox=bounds)
            dry, live = plan["steps"][3:5]
            self.assertIn("--dry-run", dry["argv"])
            self.assertNotIn("--dry-run", live["argv"])
            self.assertIn("Bay Area", live["argv"])
            with patch.object(ke_builder, "_direct_source", return_value=(path, "0"*64)), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(ke_builder.main(["assemble", "--plan", str(path), "--pool", tmp + "/pool",
                                                  "--out", tmp + "/out"]), 2)
                self.assertIn("zip", err.getvalue().lower())

    @staticmethod
    def _cmd_checkout(folder):
        # Raw Git blobs use LF. Materialize the Windows checkout specified by
        # .gitattributes before cmd.exe scans labels and seeks back to them.
        entry = folder / "Make-KE-on-E.cmd"
        script = (ROOT / entry.name).read_bytes().replace(b"\r\n", b"\n")
        entry.write_bytes(script.replace(b"\n", b"\r\n"))
        (folder / "config").mkdir()
        (folder / "docs").mkdir()
        for name in ("prepare-ke.py", "assets.json", "config/profiles.json"):
            shutil.copyfile(ROOT / name, folder / name)
        return entry

    def test_cmd_shift_cwd_trailing_slashes_and_exit_status(self):
        if os.name != "nt":
            self.skipTest("Windows command interpreter required")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tools = base / "脚本 folder"
            tools.mkdir()
            entry = self._cmd_checkout(tools)
            (tools / "prepare-ke.py").write_text(
                "import json,sys\nprint(json.dumps(sys.argv[1:]))\nsys.exit(37)\n", encoding="utf8")
            proc = subprocess.run(
                rf'cmd /d /s /c ""{entry}" "输出 ! dir\" --non-interactive --plan '
                r'--staging "temp dir\" --asset-store "pool dir\""',
                cwd=base, capture_output=True, env=dict(os.environ, ERRORLEVEL="8"))
            self.assertEqual(proc.returncode, 37, proc.stderr)
            args = json.loads(proc.stdout)
            self.assertEqual(args[0], "--destination")
            self.assertEqual(args[2:4], ["--plan", "--staging"])
            self.assertEqual(args[5], "--asset-store")
            self.assertEqual([Path(args[i]) for i in [1, 4, 6]], list(map(Path, ["输出 ! dir", "temp dir", "pool dir"])))

    @unittest.skipUnless(os.name == "nt", "Windows command interpreter required")
    def test_cmd_rejects_empty_argument_before_budget_or_plan(self):
        checkout = tempfile.TemporaryDirectory()
        self.addCleanup(checkout.cleanup)
        root = Path(checkout.name).resolve()
        self._cmd_checkout(root)
        env = dict(os.environ, ERRORLEVEL="0", KE_DESTINATION="")
        for tail, expected in (('--plan --profile rescue "" --budget-bytes 1', 2),
                               ('"" --plan --profile rescue', 2),
                               ('--plan --profile rescue', 0),
                               ('--plan --profile rescue --budget-bytes 1', 2)):
            with self.subTest(tail=tail):
                # Even if a regression drops --plan, a drive root fails before any download.
                extra = {"KE_DESTINATION": ROOT.anchor} if tail.startswith('""') else {}
                proc = subprocess.run(
                    rf'cmd.exe /d /s /c ..\Make-KE-on-E.cmd --non-interactive {tail}',
                    cwd=root / "docs", env={**env, **extra}, timeout=20,
                    capture_output=True, encoding="utf-8")
                self.assertEqual(proc.returncode, expected, proc.stderr + proc.stdout)
                if '""' in tail:
                    self.assertIn("Empty argument", proc.stderr)
                    self.assertFalse(proc.stdout)
                elif not expected:
                    self.assertIn(str(root / ".ke" / "preview-v0.2"), proc.stdout)

    def test_legacy_profiles_and_duplicate_glyph_arguments(self):
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            import ke_release
        self.assertEqual(set(ke_release.LEGACY_PROFILES), set(ke_release.read(ROOT / "config/profiles.json")))
        for profile in ("v03-community", "addon-35b"):
            with self.assertRaisesRegex(ValueError, "Schema 1"):
                ke_release.check_preview(ROOT, profile)
            with self.assertRaisesRegex(ValueError, "Schema 1"):
                ke_release.make_config(ROOT, ROOT, ROOT, profile, (), 1)
            with tempfile.TemporaryDirectory() as tmp:
                proc = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/ke_release.py"),
                                       "--profile", profile, "--destination", tmp, "--out", tmp + "/recipe.json"],
                                      capture_output=True, timeout=20)
                self.assertEqual(proc.returncode, 2)
                self.assertIn(b"invalid choice", proc.stderr)
        for option in ("--input", "--output"):
            for extra, msg in (([option], "Missing value"), ([option + "=second"], "Duplicate option"),
                               ([option, "second"], "Duplicate option")):
                result = subprocess.run(["node", str(ROOT / "scripts/probe-nonbmp-glyph.mjs"), option,
                                         "first", *extra], capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(msg, result.stderr.decode("utf8"))

    def test_key_admission_json_restored_nonempty_and_sanitized(self):
        """M-19B: Hard assertion that kiwix-ucrt64-key-admission.json is valid JSON, >1000 B, with original fingerprints."""
        path = ROOT / "config" / "kiwix-ucrt64-key-admission.json"
        raw = path.read_bytes()
        self.assertGreater(len(raw), 1000, "kiwix-ucrt64-key-admission.json must not be empty or truncated")
        doc = json.loads(raw.decode("utf-8"))
        self.assertEqual(doc["gpg"], "gpg.exe")
        self.assertEqual(doc["keyring_sha256"], "1257d4ccc536c53333445a618039af4c3ea3f56b96601de9af89151ea529c19a")
        expected_masters = {
            "69985C5EB351011C78DF7F6D755B8182ACD22879",
            "6E8FEAFF9644F54EED90EEA0790AE56A1D3CFDDC",
            "9DD0D4217D75A33B896159E6DA7EF2ABAEEA755C",
            "B91BCF3303284BF90CC043CA9F418C233E652008",
            "D55E7A6D7CE9BA1587C0ACACF40D263ECA25678A",
        }
        self.assertEqual(set(doc["master_fingerprints"]), expected_masters)
        packager_fprs = {p["fingerprint"] for p in doc["packagers"]}
        self.assertEqual(
            packager_fprs,
            {
                "AD351C50AE085775EB59333B5F92EFC1A47D45A1",
                "87771331B3F1FF5263856A6D974C8BE49078F532",
                "5F944B027F7FE2091985AA2EFA11531AA0AA7F57",
            },
        )

    def test_five_fixed_files_hardening_and_zero_legacy_hardcoded_paths(self):
        legacy_e = "E" + ":\\KnowledgeEmber"
        legacy_git_gpg = "C" + ":\\Program Files\\Git\\usr\\bin\\gpg.exe"
        legacy_csc = "C" + ":\\Windows\\Microsoft.NET\\Framework64\\v4.0.30319\\csc.exe"
        files = [
            ROOT / "Make-KE-on-E.cmd",
            ROOT / "scripts" / "resilient_io.py",
            ROOT / "scripts" / "probe-nonbmp-glyph.mjs",
            ROOT / "scripts" / "prepare-kiwix-ucrt64.py",
            ROOT / "config" / "kiwix-ucrt64-key-admission.json",
            ROOT / "src" / "KeWeb" / "Coding" / "WorkspaceSandbox.cs",
        ]
        for path in files:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(legacy_e, text, str(path))
            self.assertNotIn(legacy_git_gpg, text, str(path))
            self.assertNotIn(legacy_csc, text, str(path))

        # 1. resilient_io safety tests (B-10 + N-05)
        spec = importlib.util.spec_from_file_location("resilient_io_v03", ROOT / "scripts" / "resilient_io.py")
        rio = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rio)

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("KE_DRIVE_ANCHOR", None)
            self.assertIsNone(rio._default_anchor())
            # N-05: Ordinary FileNotFoundError with anchor=None must fail IMMEDIATELY (not retry 25.5s!)
            t0 = time.monotonic()
            with self.assertRaises(FileNotFoundError):
                rio.resilient_call(lambda: Path(ROOT / "__definitely_missing_file_xyz__").read_bytes(), anchor=None)
            self.assertLess(time.monotonic() - t0, 1.0)

        with patch.dict(os.environ, {"KE_DRIVE_ANCHOR": str(ROOT)}):
            self.assertEqual(rio._default_anchor(), ROOT)

        # B-10: sync_tree empty source, overlapping dirs, protected user/logs/work, and unmanaged files
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            empty_src = base / "empty_src"
            empty_src.mkdir()
            dst = base / "dst"
            (dst / "user").mkdir(parents=True)
            (dst / "logs").mkdir(parents=True)
            (dst / "work").mkdir(parents=True)
            (dst / "user" / "notes.txt").write_text("precious user notes", encoding="utf-8")
            (dst / "logs" / "run.log").write_text("log entry", encoding="utf-8")
            (dst / "work" / "tmp.dat").write_text("work data", encoding="utf-8")
            (dst / "unmanaged.txt").write_text("keep me", encoding="utf-8")
            (dst / "stale_managed.txt").write_text("old managed", encoding="utf-8")

            # Empty source MUST raise ValueError and delete NOTHING
            with self.assertRaises(ValueError):
                rio.sync_tree(empty_src, dst)
            self.assertTrue((dst / "user" / "notes.txt").is_file())
            self.assertTrue((dst / "unmanaged.txt").is_file())
            self.assertTrue((dst / "stale_managed.txt").is_file())

            # Overlapping source/destination MUST raise ValueError
            with self.assertRaises(ValueError):
                rio.sync_tree(dst, dst / "user")
            with self.assertRaises(ValueError):
                rio.sync_tree(dst, dst)

            # Valid non-empty source: default sync_tree does ZERO deletions (preserves everything)
            src = base / "src"
            src.mkdir()
            (src / "app.txt").write_text("v2", encoding="utf-8")
            rep = rio.sync_tree(src, dst)
            self.assertEqual(rep["copied"], 1)
            self.assertEqual(rep["removed"], 0)
            self.assertEqual((dst / "app.txt").read_text(encoding="utf-8"), "v2")
            self.assertTrue((dst / "user" / "notes.txt").is_file())
            self.assertTrue((dst / "logs" / "run.log").is_file())
            self.assertTrue((dst / "work" / "tmp.dat").is_file())
            self.assertTrue((dst / "unmanaged.txt").is_file())
            self.assertTrue((dst / "stale_managed.txt").is_file())

            # delete_stale=True without managed_files MUST fail
            with self.assertRaises(ValueError):
                rio.sync_tree(src, dst, delete_stale=True)

            # delete_stale=True with explicit managed_files ONLY deletes listed stale managed files,
            # NEVER user/logs/work or unmanaged files!
            manifest = base / "handoff.json"
            manifest.write_text(json.dumps({"handoff_id": "test", "files": {"app.txt": hashlib.sha256(b"v2").hexdigest()}}))
            rep2 = rio.sync_tree(
                src,
                dst,
                delete_stale=True,
                source_manifest=manifest, manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(), handoff_id="test",
                managed_files=["app.txt", "stale_managed.txt", "user/notes.txt"],
            )
            self.assertEqual(rep2["removed"], 1)
            self.assertFalse((dst / "stale_managed.txt").exists())
            self.assertTrue((dst / "user" / "notes.txt").is_file())
            self.assertTrue((dst / "logs" / "run.log").is_file())
            self.assertTrue((dst / "work" / "tmp.dat").is_file())
            self.assertTrue((dst / "unmanaged.txt").is_file())

        # 2. prepare-kiwix-ucrt64.py GPG + gpgv pre-flight check (N-05)
        kspec = importlib.util.spec_from_file_location("kiwix_preflight_v03", ROOT / "scripts" / "prepare-kiwix-ucrt64.py")
        kmod = importlib.util.module_from_spec(kspec)
        kspec.loader.exec_module(kmod)
        with tempfile.TemporaryDirectory() as tmp:
            gdir = Path(tmp)
            fake_gpg = gdir / "gpg.exe"
            fake_gpg.write_bytes(b"fake")
            with self.assertRaisesRegex(RuntimeError, "gpgv"):
                kmod.validate_gpg_tools(fake_gpg)
            (gdir / "gpgv.exe").write_bytes(b"fake")
            gpg_p, gpgv_p = kmod.validate_gpg_tools(fake_gpg)
            self.assertEqual(gpg_p, fake_gpg)
            self.assertEqual(gpgv_p, gdir / "gpgv.exe")

        # 3. probe-nonbmp-glyph.mjs rejects missing --input/--output values (N-05)
        node_bin = shutil.which("node") or shutil.which("node.exe")
        if node_bin:
            for bad_argv in (["--input"], ["--output"], ["--input", "--output", "out"], ["--input="]):
                with self.subTest(node_argv=bad_argv):
                    p = subprocess.run(
                        [node_bin, str(ROOT / "scripts" / "probe-nonbmp-glyph.mjs"), *bad_argv],
                        capture_output=True, text=True, encoding="utf-8", timeout=15,
                    )
                    self.assertNotEqual(p.returncode, 0, f"Expected failure for {bad_argv}")
                    self.assertIn("Missing value", p.stderr)

        # 4. Make-KE-on-E.cmd handles spaces + trailing backslash + --non-interactive + real exit code (M-19E)
        if os.name == "nt":
            cmd_text = (ROOT / "Make-KE-on-E.cmd").read_text(encoding="utf-8")
            self.assertIn("setlocal EnableExtensions DisableDelayedExpansion", cmd_text)
            with tempfile.TemporaryDirectory() as tmp:
                entry = self._cmd_checkout(Path(tmp))
                spaced = Path(tmp) / "My KE Drive"
                # Trailing backslash on a path with spaces MUST NOT corrupt subsequent --plan flag!
                proc_ok = subprocess.run(
                    ["cmd.exe", "/c", str(entry), f"{spaced}\\", "--profile", "rescue", "--plan", "--non-interactive"],
                    capture_output=True, text=True, encoding="utf-8", timeout=20,
                )
                self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr + proc_ok.stdout)
                self.assertIn("My KE Drive", proc_ok.stdout)

                # Invalid flag must return real non-zero exit code without hanging on pause
                proc_bad = subprocess.run(
                    ["cmd.exe", "/c", str(entry), str(spaced), "--nonexistent-flag-xyz", "--non-interactive"],
                    capture_output=True, text=True, encoding="utf-8", timeout=20,
                )
                self.assertNotEqual(proc_bad.returncode, 0)


class ReleaseContractTests(unittest.TestCase):
    def test_fixed_host_sizes_and_overflow_witnesses(self):
        specs = ke_builder._host_specs()
        self.assertEqual(sum(len(s["fixed"]) for s in specs.values()), 936)
        for disk, ram, gpu, tier in ((4, 4, 0, "tier_a_only"), (4, 4, 0, "include_tier_b"),
                                     (32, 8, 4, "include_tier_b")):
            plan = ke_builder.build_plan(disk_gb=disk, ram_gb=ram, vram_gb=gpu, tier=tier)
            cap = plan["capacity"]
            self.assertEqual(cap["host_fixed_bytes"], 576_812_123)
            self.assertEqual(plan["runtime_entrypoints"]["region_map_required"], disk >= 8)
            lower = sum(a["installed_bytes"] for a in plan["assets"]) + 576_812_123
            self.assertGreaterEqual(cap["planned_total_bytes"], lower + 81 * ke_builder.MIB)
            self.assertLessEqual(cap["planned_total_bytes"] + cap["parity_reserve_bytes"], cap["usable_bytes"])

    def test_host_inventory_includes_kiwix_recipes_and_optional_glyph_history(self):
        components = ke_builder._producer("ke_components.py")
        specs = ke_builder._host_specs()
        plan = ke_builder.build_plan(disk_gb=4)
        rows = {}

        def add(name, size=1, digest="0" * 64):
            self.assertNotIn(name, rows)
            rows[name] = dict(source_asset_id="host", bytes=size, sha256=digest)

        add("Start-KE.exe")
        for key, spec in specs.items():
            add(spec["receipt_target"])
            for name, pair in spec["fixed"].items():
                if name not in spec.get("preview", ()):
                    add(components._target(key, name), *pair)
            for name in spec["generated"]:
                add(components._target(key, name))
            for name in spec.get("repo", ()):
                add("build-scripts/" + name, (ROOT / name).stat().st_size, ke_mirrors.hash_file(ROOT / name))
        self.assertEqual(ke_builder._host_inventory(plan, rows), ([], set(rows)))
        for name, pair in specs["glyphs"]["historical_browser"].items():
            add(components._target("glyphs", name), *pair)
        add("resources/glyphs/batches/nonbmp-181248-181503/previous-glyph-manifest.json")
        self.assertEqual(ke_builder._host_inventory(plan, rows), ([], set(rows)))
        rows["kiwix-manifest.json"]["bytes"] = ke_builder.HOST_GENERATED_LIMIT
        with self.assertRaises(ke_mirrors.IntegrityError):
            ke_builder._host_inventory(plan, rows)
        rows["kiwix-manifest.json"]["bytes"] = 1
        del rows["build-scripts/prepare-ke.py"]
        with self.assertRaises(ke_mirrors.IntegrityError):
            ke_builder._host_inventory(plan, rows)

    def test_fetch_approval_and_manual_pdf_gate(self):
        plan = ke_builder.build_plan(disk_gb=128, tier="include_tier_b")
        pdfs = {"us-army-fm-21-76", "us-army-fm-4-25-11", "us-navy-neets-mod01", "us-navy-neets-mod02"}
        matches = [a for a in plan["assets"] if a["id"] in pdfs]
        self.assertEqual({a["id"] for a in matches}, pdfs)
        for a in matches:
            self.assertEqual(a["acquisition_mode"], "manual_portal_only")
            self.assertIsNone(a["sha256"])
            self.assertGreater(a["size_bytes"], 0)
            self.assertRegex(a["verification"]["sha1"], r"^[0-9a-f]{40}$")
            self.assertRegex(a["verification"]["md5"], r"^[0-9a-f]{32}$")
            with self.assertRaises(ke_mirrors.VerificationUnavailableError):
                ke_mirrors.resolve_verification(a)
        command = plan["steps"][2]
        budget = plan["maker_storage"]["fetch_budget_bytes"]
        self.assertGreater(budget, plan["maker_storage"]["pool_download_bytes"])
        self.assertEqual(command["argv"][command["argv"].index("--max-bytes") + 1], str(budget))
        self.assertIn(f"--max-bytes {budget}", command["command"])
        self.assertIn(f"'--max-bytes' '{budget}'", command["powershell"])
        with tempfile.TemporaryDirectory() as tmp:
            path, pool = Path(tmp) / "plan.json", Path(tmp) / "pool"
            path.write_text(json.dumps(plan), encoding="utf8")
            for limit in (None, 0, -1):
                with MirrorWireTests.transport(), self.assertRaisesRegex(ValueError, "--max-bytes"):
                    ke_builder.run_fetch(plan_path=path, pool_dir=pool, max_bytes=limit)
                proc = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/ke_builder.py"),
                                       "fetch", "--plan", str(path), "--pool", str(pool), "--only-ids", *sorted(pdfs),
                                       *([] if limit is None else ["--max-bytes", str(limit)])], capture_output=True)
                self.assertEqual(proc.returncode, 2)
                self.assertIn(b"--max-bytes", proc.stderr)
            self.assertFalse(pool.exists())
            with MirrorWireTests.transport():
                result = ke_builder.run_fetch(plan_path=path, pool_dir=pool, max_bytes=1, only_ids=list(pdfs))
            self.assertEqual(result["fetched_count"], 0)
            self.assertEqual(len(result["skipped_non_direct"]), 4)

    def test_permanent_policy_and_notices(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ke_builder.assemble_seed(base / "seed")
            lic = base / "seed/LICENSE"
            lic.write_bytes(b"x" * lic.stat().st_size)
            self.assertFalse(ke_builder.audit_license(base / "seed")["ok"])
            path, pool, manifest = base / "plan", base / "pool", base / "manifest"
            path.write_text(json.dumps(ke_builder.build_plan(disk_gb=128)), encoding="utf8")
            for rules in ([], [dict(pattern="irrelevant", id="foo", match_type="substring_ci")]):
                changed = ke_builder.load_manifest()
                changed["blocked_sources"] = rules
                manifest.write_text(json.dumps(changed), encoding="utf8")
                self.assertFalse(ke_builder.audit_license(ROOT, manifest)["ok"])
                with self.assertRaises(ValueError):
                    ke_builder.build_plan(disk_gb=128, manifest_path=manifest)
                with patch.object(ke_builder, "_load_manifest_cached", return_value=changed):
                    with self.assertRaises(ValueError):
                        ke_builder.build_plan(disk_gb=128)
                    with MirrorWireTests.transport(), self.assertRaises(ValueError):
                        ke_builder.run_fetch(plan_path=path, pool_dir=pool, max_bytes=42)
                    with self.assertRaises(ValueError):
                        ke_builder.assemble_release(plan_path=path, pool_dir=pool, out_dir=base / "out",
                                                    allow_partial=True)
                self.assertFalse(pool.exists())

    @staticmethod
    def rebuild_inventory(root, doc):
        for row in doc["files"]:
            path = root / row["path"]
            row.update(bytes=path.stat().st_size, sha256=ke_mirrors.hash_file(path))
        doc["total_bytes"] = sum(r["bytes"] for r in doc["files"])
        doc["total_files"] = len(doc["files"])
        sums = ke_builder._sums(doc["files"])
        (root / "SHA256SUMS").write_bytes(sums)
        doc["sha256sums_sha256"] = hashlib.sha256(sums).hexdigest()
        raw = ke_builder._json_bytes(doc)
        (root / "release-manifest.json").write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def test_reject_forged_state_and_rewritten_checksums(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            path, out = base / "plan", base / "release"
            plan = ke_builder.build_plan(disk_gb=128, tier="include_tier_b")
            path.write_text(json.dumps(plan), encoding="utf8")
            result = ke_builder.assemble_release(plan_path=path, pool_dir=base / "pool", out_dir=out,
                                                 verify=True, allow_partial=True)
            report = out / "release-manifest.json"
            doc = json.loads(report.read_bytes())
            self.assertEqual(result["installed_bytes"], sum(f.stat().st_size for f in out.rglob("*") if f.is_file()))
            self.assertTrue(ke_builder.verify_assembled_release(out)["ok"])
            check_release_schema(self, out, complete=False)
            rows = {r["path"]: r for r in doc["files"]}
            for name in (*ke_builder.LAYER0_COMPANION_FILES, *ke_builder.NOTICE_FILES):
                with self.subTest(name=name, owner="layer0"):
                    self.assertEqual(rows[name]["source_asset_id"], "repository_or_map")
                    rows[name]["source_asset_id"] = "layer0"
                    raw = ke_builder._json_bytes(doc)
                    report.write_bytes(raw)
                    with self.assertRaisesRegex(ke_mirrors.IntegrityError, "Repository file differs"):
                        ke_builder.verify_assembled_release(out, release_manifest_sha256=hashlib.sha256(raw).hexdigest())
                    rows[name]["source_asset_id"] = "repository_or_map"
            for key, value in (("schema", 99), ("distribution_status", "open_redistributable"),
                               ("missing_assets", []), ("manual_or_range_pending", []),
                               ("host_missing", []), ("direct_complete", True), ("complete", True),
                               ("core_missing", ["LICENSE"]), ("map_status", "not_required")):
                report.write_bytes(ke_builder._json_bytes(doc | {key: value}))
                with self.subTest(key=key), self.assertRaises(ke_mirrors.IntegrityError):
                    ke_builder.verify_assembled_release(out)
            counts = doc["hardlink_summary"]
            malformed = [None, [], {}, counts | {"unknown": 0}, counts | {"copy_count": 1}]
            malformed.extend(counts | {field: value} for field in counts for value in (None, False, -1, 0.0))
            for key, cases in (("hardlink_summary", malformed),
                               ("total_files", (None, True, -1, float(doc["total_files"])))):
                for value in cases:
                    report.write_bytes(ke_builder._json_bytes(doc | {key: value}))
                    with self.subTest(key=key, value=value), self.assertRaises(ke_mirrors.IntegrityError):
                        ke_builder.verify_assembled_release(out)
            for name in ("LICENSE", "THIRD-PARTY.md"):
                body = (out / name).read_bytes()
                self.assertEqual(body, (ROOT / name).read_bytes())
                self.assertIn(f'href="{name}"', (out / "guide.html").read_text(encoding="utf8"))
                (out / name).write_bytes(b"x" * len(body))
                self.rebuild_inventory(out, copy.deepcopy(doc))
                with self.assertRaises(ke_mirrors.IntegrityError):
                    ke_builder.verify_assembled_release(out)
                (out / name).write_bytes(body)
            for aid in ("us-army-fm-4-25-11", "wikipedia-zh-all-nopic"):
                asset = next(a for a in plan["assets"] if a["id"] == aid or
                             (aid.startswith("wikipedia") and a["id"].startswith("wikipedia-zh-")))
                forged = copy.deepcopy(doc)
                rel = asset["target_path"]
                (out / rel).parent.mkdir(parents=True, exist_ok=True)
                (out / rel).write_bytes(b"not a PDF")
                forged["files"].append(dict(path=rel, source_asset_id=asset["id"]))
                forged["assembled_assets"].append(asset["id"])
                for key in ("missing_assets", "manual_or_range_pending"):
                    if asset["id"] in forged[key]:
                        forged[key].remove(asset["id"])
                self.rebuild_inventory(out, forged)
                with self.assertRaises(ke_mirrors.IntegrityError):
                    ke_builder.verify_assembled_release(out)
                (out / rel).unlink()

    def test_runtime_receipt_covers_both_cuda_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            path, pool, out = base / "plan", base / "pool", base / "out"
            pool.mkdir()
            manifest = ke_builder.load_manifest()
            cuda = "llama-cpp-b13267-win-cuda-x64"
            main = {"llama-server.exe": minimal_pe(), "llama-cli.exe": b"aux",
                    "z/ggml.DLL": b"nested", "ggml.dll": b"ggml"}
            libs = {"cudart64_12.dll": b"aaa", "cublas64_12.dll": b"bbb", "cublasLt64_12.dll": b"ccc"}
            manifest["assets"] = [a for a in manifest["assets"] if a["id"] in ke_builder.CUDA_PAIR]
            for asset in manifest["assets"]:
                data = main if asset["id"] == cuda else libs
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as zf:
                    for name, payload in data.items():
                        zf.writestr("bundle/" + name, payload)
                blob = buf.getvalue()
                asset.update(size_bytes=len(blob), unpacked_bytes=sum(map(len, data.values())),
                             sha256=hashlib.sha256(blob).hexdigest())
                (pool / (asset["sha256"] + ".asset")).write_bytes(blob)
            with patch.object(ke_builder, "_load_manifest_cached", return_value=manifest):
                plan = ke_builder.build_plan(disk_gb=16, ram_gb=8, vram_gb=4, tier="include_tier_b")
                path.write_text(json.dumps(plan), encoding="utf8")
                report = ke_builder.assemble_release(plan_path=path, pool_dir=pool, out_dir=out,
                                                     allow_partial=True, verify=True)
                asset = next(a for a in plan["assets"] if a["id"] == cuda)
                directory = out / asset["target_path"]
                self.assertEqual((out / "tools" / cuda / "llama-cli.exe").read_bytes(), b"aux")
                receipt = directory / "runtime-version.json"
                version = json.loads(receipt.read_bytes())
                self.assertEqual(version["archive_sha256"], asset["sha256"])
                self.assertEqual(version["companion_files"], [
                    dict(path=n, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                    for n, data in sorted((main | libs).items()) if n.lower().endswith(".dll")])
                pin = report["release_manifest_sha256"]
                self.assertTrue(ke_builder.verify_assembled_release(out, release_manifest_sha256=pin)["ok"])
                doc = json.loads((out / "release-manifest.json").read_bytes())
                for key, value in (("build", 13266), ("build", 13267.0), ("bytes", True),
                                   ("sha256", "a" * 64), ("companion_files", version["companion_files"][1:]),
                                   ("companion_files", version["companion_files"][::-1])):
                    receipt.write_bytes(ke_builder._json_bytes(version | {key: value}))
                    forged = self.rebuild_inventory(out, doc)
                    with self.subTest(key=key), self.assertRaises(ke_mirrors.IntegrityError):
                        ke_builder.verify_assembled_release(out, release_manifest_sha256=forged)
                receipt.write_bytes(ke_builder._json_bytes(version))
                lib = directory / "cudart64_12.dll"
                lib.write_bytes(b"xxx")
                forged = self.rebuild_inventory(out, doc)
                with self.assertRaises(ke_mirrors.IntegrityError):
                    ke_builder.verify_assembled_release(out, release_manifest_sha256=forged)
                lib.write_bytes(b"aaa")
                self.rebuild_inventory(out, doc)
                extra = directory / "extra.dll"
                extra.write_bytes(b"x")
                with self.assertRaises(ke_mirrors.IntegrityError):
                    ke_builder.verify_assembled_release(out, release_manifest_sha256=pin)
                extra.unlink()
                lib.unlink()
                with self.assertRaises(ke_mirrors.IntegrityError):
                    ke_builder.verify_assembled_release(out, release_manifest_sha256=pin)


class _MemoryHTTP:
    """Offer headers and body in one raw read, just as a fast socket can."""
    def __init__(self, status, body, *, length=None, extra=b"", failure=None):
        self.body = bytearray()
        self.request = bytearray()
        self.failure = failure
        size = len(body) if length is None else length
        self.head = f"HTTP/1.1 {status} Fixture\r\nContent-Length: {size}\r\n".encode() + extra + b"\r\n"
        self.data = io.BytesIO(self.head + body)

    def makefile(self, mode, buffering=-1):
        wire = self

        class Raw(io.RawIOBase):
            def readable(self):
                return True

            def readinto(self, buf):
                before = wire.data.tell()
                count = wire.data.readinto(buf)
                if not count and wire.failure:
                    raise wire.failure
                offset = max(0, len(wire.head) - before)
                wire.body.extend(buf[offset:count])
                return count

        return Raw() if buffering == 0 else io.BufferedReader(Raw())

    def sendall(self, data):
        self.request.extend(data)

    def close(self):
        pass


class MirrorWireTests(unittest.TestCase):
    @staticmethod
    def transport(*sockets):
        from contextlib import ExitStack
        from http.client import HTTPConnection, HTTPSConnection

        items = iter(sockets)

        def connect(conn):
            conn.sock = next(items)

        stack = ExitStack()
        for cls in HTTPConnection, HTTPSConnection:
            stack.enter_context(patch.object(cls, "connect", connect))
        # Also prevent DNS if a different transport is accidentally selected.
        stack.enter_context(patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")))
        return stack

    def test_coalesced_headers_do_not_spend_another_mirrors_budget(self):
        from http.client import HTTPResponse

        # Control: the stock header reader does prefetch the whole body here.
        control = _MemoryHTTP(200, b"abcdefgh")
        with HTTPResponse(control) as response:
            response.begin()
            self.assertEqual(control.body, b"abcdefgh")
        one = _MemoryHTTP(200, b"abcdef", length=8, failure=TimeoutError("after 6 B"))
        two = _MemoryHTTP(200, b"abcdefgh")
        budget = ke_mirrors.ByteBudget(8)
        client = ke_mirrors.make_opener(budget=budget)
        with self.transport(one, two):
            with client.open("https://one.invalid/") as first:
                self.assertIsInstance(first, HTTPResponse)
                self.assertIsInstance(first.fp, io.BufferedReader)
                self.assertEqual(one.body, b"")
                self.assertEqual(budget.read(first, 8), b"abcdef")
                with self.assertRaises(TimeoutError):
                    budget.read(first, 8)
            self.assertEqual((budget.used, one.body), (6, b"abcdef"))
            with client.open("https://two.invalid/") as second:
                self.assertEqual(two.body, b"")
                self.assertEqual(budget.read(second, 8), b"ab")
                with self.assertRaises(ke_mirrors.BudgetExceededError):
                    second.read(1)
        self.assertEqual((budget.used, budget.remaining, two.body), (8, 0, b"ab"))

    def test_run_fetch_rejects_forwarding_openers_before_any_io(self):
        from types import SimpleNamespace
        from urllib.request import ProxyHandler, build_opener

        aid = "maps-geofabrik-china-osm"
        plan = ke_builder.build_plan(disk_gb=128, include_national_osm=True)
        payload = b"abcdefgh"
        base = build_opener(ProxyHandler({}))
        delegated = lambda *a, **kw: base.open(*a, **kw)
        clients = (base, SimpleNamespace(open=base.open), SimpleNamespace(open=delegated), delegated, False)
        for status in (301, 302, 307, 308):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                path, pool = Path(tmp) / "plan.json", Path(tmp) / "pool"
                path.write_text(json.dumps(plan), encoding="utf8")
                args = dict(plan_path=path, pool_dir=pool, only_ids=[aid], max_bytes=40,
                            include_national_osm=True, lan_mirror="http://127.0.0.1")
                md5 = _MemoryHTTP(200, hashlib.md5(payload).hexdigest().encode())
                redirect = _MemoryHTTP(status, b"redirect", extra=b"Location: https://next.invalid/blob\r\n")
                target = _MemoryHTTP(200, payload)
                wires = (md5, redirect, target)
                with self.transport(*wires):
                    for client in clients:
                        with self.subTest(client=client), self.assertRaises(ke_mirrors.SecurityPolicyError):
                            ke_builder.run_fetch(**args, opener=client)
                        self.assertFalse(pool.exists())
                        self.assertFalse(any(w.request or w.body for w in wires))
                    report = ke_builder.run_fetch(**args)
                self.assertTrue(report["ok"])
                self.assertEqual(report["total_fetched_bytes"], 40)
                self.assertEqual([len(w.body) for w in wires], [32, 0, 8])

    def test_library_rejects_mutable_openers_at_each_boundary(self):
        budget = ke_mirrors.ByteBudget(40)
        client = ke_mirrors.make_opener(budget=budget)
        client.open = unittest.mock.Mock(side_effect=AssertionError("unexpected request"))
        url = "https://origin.invalid/data"
        data = b"abcdefgh"
        spec = ke_mirrors.VerificationSpec("sha256", hashlib.sha256(data).hexdigest(), 8, "manifest_sha256")
        asset = dict(id="tiny", size_bytes=8, sha256=spec.digest, mirrors=[dict(name="official", url=url)])
        with self.transport(), tempfile.TemporaryDirectory() as tmp:
            pool = Path(tmp) / "pool"
            with self.assertRaises(ke_mirrors.SecurityPolicyError):
                ke_mirrors.fetch_asset(asset, pool, opener=client, max_bytes=40)
            with self.assertRaises(ke_mirrors.SecurityPolicyError):
                ke_mirrors.resolve_verification(asset, opener=client)
            with self.assertRaises(ke_mirrors.SecurityPolicyError):
                ke_mirrors.fetch_meta4(url, budget=budget, opener=client)
            with self.assertRaises(ke_mirrors.SecurityPolicyError):
                ke_mirrors._download_with_resume(url, pool / "part", spec, opener=client, timeout=5,
                                                 allow_lan_http=False, blocked_sources=None, budget=budget)
            with self.assertRaises(ke_mirrors.SecurityPolicyError):
                ke_mirrors._open_response(client, url, {}, 5, budget, None)
            self.assertFalse(pool.exists())
            self.assertEqual(budget.used, 0)
            client.open.assert_not_called()

    def test_run_fetch_coalesced_timeout_error_and_resume(self):
        aid = "maps-geofabrik-china-osm"
        plan = ke_builder.build_plan(disk_gb=128, include_national_osm=True)
        payload = b"abcdefgh"
        for limit in (40, 48):
            with self.subTest(limit=limit), tempfile.TemporaryDirectory() as tmp:
                path, pool = Path(tmp) / "plan.json", Path(tmp) / "pool"
                path.write_text(json.dumps(plan), encoding="utf8")
                md5 = _MemoryHTTP(200, hashlib.md5(payload).hexdigest().encode())
                first = _MemoryHTTP(200, payload[:6], length=8, failure=TimeoutError())
                error = _MemoryHTTP(404, b"not here")
                last = _MemoryHTTP(206, payload[6:], extra=b"Content-Range: bytes 6-7/8\r\n")
                args = dict(plan_path=path, pool_dir=pool, only_ids=[aid], max_bytes=limit,
                            include_national_osm=True, lan_mirror="http://127.0.0.1")
                with self.transport(md5, first, error, last):
                    if limit == 40:
                        with self.assertRaises(ke_mirrors.BudgetExceededError):
                            ke_builder.run_fetch(**args)
                        self.assertEqual(last.request, b"")
                        self.assertFalse((pool / "pool-index.json").exists())
                    else:
                        report = ke_builder.run_fetch(**args)
                        self.assertTrue(report["ok"])
                        self.assertEqual(report["total_fetched_bytes"], 48)
                        self.assertIn(b"Range: bytes=6-", last.request)
                self.assertIn(b"Range: bytes=6-", error.request)
                self.assertEqual([len(s.body) for s in (md5, first, error, last)],
                                 [32, 6, 2, 0] if limit == 40 else [32, 6, 8, 2])

    def test_transport_bills_partial_reads_and_errors_only_once(self):
        from http.client import IncompleteRead
        for failure in (IncompleteRead(b""), ConnectionResetError(), TimeoutError()):
            wire = _MemoryHTTP(200, b"123", length=8, failure=failure)
            budget = ke_mirrors.ByteBudget(8)
            with self.subTest(failure=failure), self.transport(wire):
                with ke_mirrors.make_opener(budget=budget).open("https://test.invalid/") as resp:
                    self.assertEqual(budget.read(resp, 8), b"123")
                    with self.assertRaises((ke_mirrors.MirrorError, OSError)):
                        budget.read(resp, 5)
                self.assertEqual((budget.used, wire.body), (3, b"123"))
        error = _MemoryHTTP(503, b"server error")
        budget = ke_mirrors.ByteBudget(4)
        with self.transport(error), self.assertRaises(ke_mirrors.BudgetExceededError):
            ke_mirrors.fetch_meta4("https://test.invalid/meta4", budget=budget)
        self.assertEqual((budget.used, error.body), (4, b"serv"))

    def test_redirect_rechecks_target_and_does_not_drain_body(self):
        for target in ("https://mirrors.ustc.edu.cn.:443//%256biwix/a",
                       "//mirrors.%62fsu.edu.cn/kiwix", "https://good.invalid/a%252fkiwix",
                       "https://good.invalid/a b", "https://user@good.invalid/"):
            old = _MemoryHTTP(302, b"redirect body", extra=f"Location: {target}\r\n".encode())
            with self.subTest(target=target), self.transport(old):
                budget = ke_mirrors.ByteBudget(4)
                with self.assertRaises(ke_mirrors.MirrorError):
                    ke_mirrors.make_opener(budget=budget).open("https://origin.invalid/")
                self.assertEqual((budget.used, old.body), (0, b""))
        old = _MemoryHTTP(307, b"redirect body", extra=b"Location: /accepted\r\n")
        new = _MemoryHTTP(200, b"good")
        with self.transport(old, new):
            budget = ke_mirrors.ByteBudget(4)
            with ke_mirrors.make_opener(budget=budget).open("https://origin.invalid/") as resp:
                self.assertEqual(resp.read(), b"good")
            self.assertEqual((budget.used, old.body), (4, b""))

    def test_ambiguous_url_and_final_request(self):
        bad = ("", "https:///file", "https://:443/a", "https://user@host/a", "https://host:/x",
               "https://host:abc/x", "https://host:0/x", "https://host:65536/x", "https://host/a b",
               "https://host/\tx", "https://host/\u200bx", "https://host/%00", "https://host/%2500",
               "https://host/%", "https://host/%z1", "https://host/%ff", "https://host/%2F",
               "https://host/%255C", "https://host/%252e%252e/x", "https://xn--invalid-./")
        for item in bad:
            with self.subTest(url=item), self.assertRaises(ke_mirrors.SecurityPolicyError):
                ke_mirrors.validate_url(item)
        self.assertEqual(ke_mirrors.validate_url("https://BÜCHER.Example...:443/data%20set"),
                         "https://xn--bcher-kva.example/data%20set")
        req = ke_mirrors.Request("https://good.invalid/allowed", headers={"Host": "other.invalid"})
        with self.transport(), self.assertRaises(ke_mirrors.SecurityPolicyError):
            ke_mirrors.make_opener(budget=ke_mirrors.ByteBudget(10)).open(req)
        for field, change in (("host", "other.invalid"), ("selector", "/other")):
            req = ke_mirrors.Request("https://good.invalid/allowed")
            setattr(req, field, change)
            with self.transport(), self.assertRaises(ke_mirrors.SecurityPolicyError):
                ke_mirrors.make_opener(budget=ke_mirrors.ByteBudget(10)).open(req)

    def test_equivalent_blocked_urls_rejected_before_any_io(self):
        plan = ke_builder.build_plan(disk_gb=128)
        with tempfile.TemporaryDirectory() as tmp:
            path, pool = Path(tmp) / "plan.json", Path(tmp) / "pool"
            path.write_text(json.dumps(plan), encoding="utf8")
            manifest = ke_builder.load_manifest()
            for site in ("tuna.tsinghua.edu.cn", "ustc.edu.cn", "bfsu.edu.cn"):
                host = "mirrors." + site
                for variant in (host + ".../kiwix", host.upper() + ":443//Kiwix",
                                host.replace("m", "%6D") + "/kiwix", "ｍｉｒｒｏｒｓ。" + site + "/kiwix",
                                host + "/%256biwix", host + "/base/../kiwix", host + "/%2fkiwix",
                                host + "/%2e//kiwix", host + ":8443/kiwix"):
                    url = "https://" + variant
                    with self.subTest(url=url):
                        manifest["assets"][0]["mirrors"][0]["url"] = url
                        with self.assertRaises(ke_mirrors.MirrorError):
                            ke_builder.validate_manifest(manifest)
                        with self.assertRaises(ke_mirrors.MirrorError):
                            ke_mirrors.resolve_mirrors(dict(mirrors=[dict(url=url)]))
                        with self.assertRaises(ke_mirrors.MirrorError):
                            ke_builder.build_plan(disk_gb=128, lan_mirror=url)
                        with self.transport(), self.assertRaises(ke_mirrors.MirrorError):
                            ke_builder.run_fetch(plan_path=path, pool_dir=pool, lan_mirror=url, max_bytes=4096)
                        with self.assertRaises(ke_mirrors.MirrorError):
                            ke_mirrors.SafeRedirectHandler().redirect_request(
                                ke_mirrors.Request("https://origin.invalid/"), io.BytesIO(), 302, "", {}, url)


class MirrorBudgetRegressionTests(unittest.TestCase):
    @staticmethod
    def response(url, data, counts, *, timeout=False):
        """Real HTTPResponse with separate raw header/body reads and no socket."""
        from http.client import HTTPResponse

        class Raw(io.RawIOBase):
            def __init__(self):
                self.headers = io.BytesIO(f"HTTP/1.1 200 OK\r\nContent-Length: {len(data)}\r\n\r\n".encode())
                self.body = io.BytesIO(data[:6] if timeout else data)

            def readable(self):
                return True

            def readinto(self, buf):
                size = self.headers.readinto(buf)
                if size:
                    return size
                size = self.body.readinto(buf)
                if not size and timeout:
                    raise TimeoutError("interrupted after 6 B")
                counts.append(size)
                return size

        class Socket:
            def makefile(self, mode):
                return io.BufferedReader(Raw())

        response = HTTPResponse(Socket())
        response.url = url
        response.begin()
        return response

    def test_buffered_timeout_charged_before_next_mirror(self):
        counts = []
        meter = ke_mirrors.ByteBudget(8)
        with self.response("https://first.invalid/", b"abcdefgh", counts, timeout=True) as first:
            self.assertEqual(meter.read(first, 8), b"abcdef")
            with self.assertRaises(TimeoutError):
                meter.read(first, 8)
        self.assertEqual((meter.used, meter.remaining, sum(counts)), (6, 2, 6))
        with self.response("https://next.invalid/", b"abcdefgh", counts) as second:
            self.assertEqual(meter.read(second, 8), b"ab")
            with self.assertRaises(ke_mirrors.BudgetExceededError):
                meter.read(second, 8)
        self.assertEqual((meter.used, sum(counts)), (8, 8))

    def test_opaque_read_timeout_reserves_full_request(self):
        class Opaque:
            def read(self, n):
                raise TimeoutError("unknown partial read")

        meter = ke_mirrors.ByteBudget(8)
        with self.assertRaises(ke_mirrors.BudgetExceededError):
            meter.read(Opaque(), 1024)
        self.assertEqual(meter.used, 8)

    def test_run_fetch_counts_md5_and_buffered_timeout(self):
        aid = "maps-geofabrik-china-osm"
        plan = ke_builder.build_plan(disk_gb=128, include_national_osm=True)
        payload = b"abcdefgh"
        checksum = _MemoryHTTP(200, hashlib.md5(payload).hexdigest().encode())
        first = _MemoryHTTP(200, payload[:6], length=8, failure=TimeoutError())
        second = _MemoryHTTP(200, payload)
        with tempfile.TemporaryDirectory() as tmp:
            path, pool = Path(tmp) / "plan.json", Path(tmp) / "pool"
            path.write_text(json.dumps(plan), encoding="utf8")
            with MirrorWireTests.transport(checksum, first, second), self.assertRaises(ke_mirrors.BudgetExceededError):
                ke_builder.run_fetch(plan_path=path, pool_dir=pool, only_ids=[aid], max_bytes=40,
                                     include_national_osm=True, lan_mirror="http://127.0.0.1")
            self.assertNotIn(b"Range:", first.request)
            self.assertIn(b"Range: bytes=6-", second.request)
            self.assertEqual([len(w.body) for w in (checksum, first, second)], [32, 6, 0])
            self.assertFalse((pool / "pool-index.json").exists())

    def test_quarantines_two_bad_mirrors_with_same_clock(self):
        bodies = iter((b"wrong-1!", b"wrong-2!", b"correct!"))
        asset = dict(id="tiny", size_bytes=8, sha256=hashlib.sha256(b"correct!").hexdigest(),
                     mirrors=[dict(name=name, url=f"https://{name.replace('_', '-')}.invalid/tiny")
                              for name in ("modelscope", "hf_mirror", "huggingface")])
        with tempfile.TemporaryDirectory() as tmp, patch.object(ke_mirrors.time, "time_ns", return_value=1):
            pool = Path(tmp)
            with MirrorWireTests.transport(*(_MemoryHTTP(200, b) for b in bodies)):
                result = ke_mirrors.fetch_asset(asset, pool, max_bytes=24)
            self.assertEqual([a.status for a in result.attempts], ["integrity_error", "integrity_error", "ok"])
            self.assertEqual((result.mirror_used, result.fetched_bytes), ("huggingface", 24))
            self.assertEqual(result.pool_path.read_bytes(), b"correct!")
            self.assertCountEqual([p.read_bytes() for p in (pool / ".staging").glob("*.bad-*.part")],
                                  [b"wrong-1!", b"wrong-2!"])

    def test_direct_fetch_requires_budget_and_strong_pin(self):
        asset = dict(id="archive", size_bytes=8, verification=dict(type="sha1_and_size", sha1="a"*40),
                     mirrors=[dict(name="official", url="https://example.invalid/archive")])
        with self.assertRaises(ke_mirrors.VerificationUnavailableError):
            ke_mirrors.resolve_verification(asset)
        wire = _MemoryHTTP(200, b"abcdefgh")
        with tempfile.TemporaryDirectory() as tmp, MirrorWireTests.transport(wire):
            for value in (None, 0, -1, True):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "--max-bytes"):
                    ke_mirrors.fetch_asset(asset, Path(tmp), max_bytes=value)
            with self.assertRaises(ke_mirrors.VerificationUnavailableError):
                ke_mirrors.fetch_asset(asset, Path(tmp), max_bytes=8)
            self.assertEqual(wire.request, b"")
            asset["sha512"] = hashlib.sha512(b"abcdefgh").hexdigest()
            result = ke_mirrors.fetch_asset(asset, Path(tmp), max_bytes=8)
            self.assertEqual((result.algorithm, result.digest), ("sha512", asset["sha512"]))

    def test_blocked_sources_cannot_be_weakened_in_mirror_layer(self):
        for override in ([], [dict(pattern="unrelated")]):
            for path in ("/kiwix/a", ":443/kiwix/a", ".:443//%6biwix/a"):
                url = "https://mirrors.tuna.tsinghua.edu.cn" + path
                with self.subTest(url=url, override=override), self.assertRaises(ke_mirrors.BlockedSourceError):
                    ke_mirrors.resolve_mirrors(dict(mirrors=[dict(url=url)]), blocked_sources=override)


if __name__ == "__main__":
    unittest.main()
