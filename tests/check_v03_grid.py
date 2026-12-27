"""Offline grid of 2,700 standard 25% plans, 12 emergency 4 GB plans and 12 seed-only 1 GB plans."""
from itertools import product
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).absolute().parents[1] / "scripts"))
import ke_builder as builder


def main():
    maxima = [0., 0., 0.]
    planned = assembled = standard = emergency = seed = 0
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        agent, plan_file = root / "agent", root / "plan.json"
        builder.assemble_seed(agent)
        for disk, ram, vram, tier in product([1, 4, *range(32, 257)], (4, 8, 16), (0, 4),
                                             ("tier_a_only", "include_tier_b")):
            plan = builder.build_plan(disk_gb=disk, ram_gb=ram, vram_gb=vram, region="浙江", tier=tier)
            assets = plan["assets"]
            assert not plan["inputs"]["include_national_osm"]
            assert not plan["inputs"]["region"]["china_osm_selected"]
            assert all(a["id"] != "maps-geofabrik-china-osm" for a in assets)
            direct_items = [a for a in assets if a["acquisition_mode"] == "direct_download"]
            budget = sum(a["size_bytes"] + {"meta4_sha256": 2_097_153, "remote_md5_and_size": 4_097}.get(
                a["verification"]["type"], 0) for a in direct_items)
            assert budget == plan["maker_storage"]["fetch_budget_bytes"]
            commands = [row["argv"] for row in plan["steps"] if "fetch" in row["argv"]]
            assert len(commands) == int(bool(direct_items))
            if commands:
                assert int(commands[0][commands[0].index("--max-bytes") + 1]) == budget > 0
            models = sum(a["installed_bytes"] for a in assets if a["category"] in {"runtime", "model"})
            bases = (plan["capacity"]["usable_bytes"], sum(a["installed_bytes"] for a in assets),
                     sum(a["installed_bytes"] for a in assets if a["acquisition_mode"] == "direct_download"))
            cap, mk = plan["capacity"], plan["maker_storage"]
            fixed = 576_812_123
            assert cap["host_fixed_bytes"] == fixed
            overhead = fixed + sum(cap[k] for k in ("repository_limit_bytes", "host_generated_limit_bytes",
                                                     "launcher_limit_bytes", "metadata_limit_bytes"))
            total = bases[1] + overhead
            assert total == cap["planned_total_bytes"] == cap["total_installed_bytes"]
            assert total + cap["parity_reserve_bytes"] <= bases[0], (disk, ram, vram, tier)
            peak = mk["pool_download_bytes"] + mk["map_and_verify_temp_bytes"]
            assert mk["copy_peak_bytes"] == mk["maker_peak_copy_bytes"] == peak + total
            assert mk["same_volume_peak_bytes"] == mk["maker_peak_hardlink_bytes"] == (
                peak + overhead + mk["archive_unpacked_bytes"] + mk["non_pool_installed_bytes"])
            assert cap["model_and_runtime_bytes"] == models
            if disk >= 32:
                assert cap["max_model_ratio_limit_pct"] == 25
                assert 4 * models <= min(bases), (disk, ram, vram, tier)
                maxima = [max(old, 100 * models / (n or 1)) for old, n in zip(maxima, bases)]
                standard += 1
            elif disk == 4:
                assert cap["max_model_ratio_limit_pct"] == 50
                assert 0 < 2 * models <= bases[0], (disk, ram, vram, tier)
                assert {a["id"] for a in assets if a["category"] in {"runtime", "model"}} == {
                    builder.CPU_RUNTIME, "spark-x26-1.7b-q4km"}
                emergency += 1
            else:
                assert disk == 1 and plan["profile"] == "below-minimum"
                assert cap["max_model_ratio_limit_pct"] == cap["model_share_of_usable_pct"] == 0
                assert models == budget == bases[1] == bases[2] == mk["pool_download_bytes"] == 0
                assert not assets
                seed += 1
            planned += 1
            if disk == 4 or (tier == "include_tier_b" and disk >= 32):
                plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf8")
                with tempfile.TemporaryDirectory(dir=root) as out:
                    result = builder.assemble_release(plan_path=plan_file, pool_dir=root / "pool",
                                                      out_dir=Path(out), repo_root=agent, allow_partial=True)
                    assert result["installed_bytes"] <= total
                    assert not result["complete"] and not result["direct_complete"]
                    assert result["map_status"] != "ready" and result["host_missing"]
                    assert result["missing_asset_count"] == sum(
                        a["acquisition_mode"] == "direct_download" for a in assets)
                assembled += 1
                if assembled % 225 == 0:
                    print("assemblies", assembled, flush=True)
        weak = builder.build_plan(disk_gb=128, ram_gb=4, vram_gb=48, include_addon_35b=True)
        assert weak["inputs"]["addon_35b_status"] == "carry_only_unverified_on_host"
        assert (planned, assembled) == (2724, 1362)
        assert (standard, emergency, seed) == (2700, 12, 12)
        assert [round(value, 2) for value in maxima] == [22.48, 24.49, 24.94]
        print(f"standard_25pct_plans={standard} violations=0")
        print(f"small_disk_plans={emergency + seed} violations=0")
        print("plans", planned, "assemblies", assembled, "violations", 0, "max_pct_usable_payload_direct", maxima, "weak", weak["inputs"]["addon_35b_status"])


if __name__ == "__main__":
    main()
