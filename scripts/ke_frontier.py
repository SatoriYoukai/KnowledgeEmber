"""Estimate useful Windows media sizes, keeping measured bytes separate from planned content."""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GB = 1_000_000_000
# From the private v0.1 manifest on 2026-11-13. Footprint only, not a redistributable payload.
MODULE = {"wiki": 26_999_067_392, "web": 110_847_987, "ocr": 50_227_079,
          "maps": 266_730_548, "whisper": 497_411_931, "codex": 617_921_372}
OLD_RUNTIME = {"runtimes/windows-x64-cpu": 64_247_581, "runtimes/windows-x64-cuda": 1_252_403_485}
# Decimal GB. Keep a conservative 100 MB for small files, guides, licences and metadata.
BASE = 100_000_000
TOOLS = ("web", "ocr", "maps", "whisper")
ALL = tuple(MODULE)
# Capacity, engineered ceiling, model profile, modules, proposed curated content, recovery reserve.
OPTIONS = [
    (8, 7, "rescue", (), 3, 1),
    (32, 28, "field", TOOLS, 13, 3),
    (64, 56, "balanced", ALL, 9, 3),
    (128, 112, "community", ALL, 25, 9),
    (256, 224, "archive", ALL, 100, 24),
    (512, 460, "archive", ALL, 300, 56),
]


def read(rel):
    return json.loads((ROOT / rel).read_bytes())


def footprint(profile):
    ids = read("config/profiles.json")[profile]
    index = {r["id"]: r for r in read("assets.json")["assets"]}
    archives = read("config/qwen4-source-checks.json")["archives"]
    rows = [index[i] for i in ids]
    installed = sum(r["bytes"] for r in rows if r["kind"] == "file")
    installed += sum(size for target, size in OLD_RUNTIME.items() if any(r["target"] == target for r in rows))
    for row in rows:
        if row["kind"] == "archive" and row["target"] not in OLD_RUNTIME:
            item = archives[row["url"].rsplit("/",1)[1]]
            if item["release_sha256"] != row["sha256"]:
                raise ValueError("Archive pin changed")
            installed += item["uncompressed_total"]
    return installed, sum({r["sha256"]: r["bytes"] for r in rows}.values())


def frontier(options=OPTIONS):
    rows = []
    for capacity, ceiling, profile, modules, content, repair in options:
        installed, download = footprint(profile)
        base = installed + BASE + sum(MODULE[k] for k in modules)
        used = base + (content + repair) * GB
        if used > ceiling * GB or ceiling > capacity:
            raise ValueError(f"Over budget for {profile}")
        rows.append(dict(capacity_gb=capacity, ceiling_gb=ceiling, profile=profile, modules=list(modules),
                         model_and_runtime_download_bytes=download, estimated_base_bytes=base,
                         proposed_content_gb=content, recovery_reserve_gb=repair,
                         projected_bytes=used, unallocated_bytes=capacity*GB-used))
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--json", action="store_true")
    p.add_argument("--max-gb", type=int, default=512)
    args = p.parse_args()
    rows = [r for r in frontier() if r["capacity_gb"] <= args.max_gb]
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print("GB   profile      base   content*   recovery*   total*   ceiling  free*")
        for r in rows:
            print(f"{r['capacity_gb']:3}  {r['profile']:10} {r['estimated_base_bytes']/GB:6.2f} "
                  f"{r['proposed_content_gb']:9} {r['recovery_reserve_gb']:11} "
                  f"{r['projected_bytes']/GB:9.2f} {r['ceiling_gb']:8} {r['unallocated_bytes']/GB:6.2f}")
        print("* proposal/estimate only; no claim these collections or parity files exist.")
