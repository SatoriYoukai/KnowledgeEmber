"""Knowledge Ember (KE) v0.3 adaptive builder, multi-mirror fetcher, release assembler, license auditor, and seed packager.

Designed for both humans and autonomous AI agents using only Python 3.10+ standard library.
Works both inside the KE source repository and inside a standalone <1 MiB seed directory.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
from functools import cache
import hashlib
from html.parser import HTMLParser
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
import sys
import shlex
import shutil
import tempfile
from typing import Any
import zipfile

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import ke_mirrors  # noqa: E402


MIB = 1024 * 1024
GIB = 1024 * 1024 * 1024
DECIMAL_GB = 1_000_000_000
USABLE_RATIO_OF_DECIMAL = 0.965  # 128 decimal GB -> ~115.04 binary GiB after decimal->binary + FS overhead
# Shared with the standalone planner. Enforce these bounds on assembly.
HOST_FIXED = {"ke-web": 110_392_307, "ocr": 50_203_591, "map-ui": 2_172_227,
              "glyphs": 32_052_825, "kiwix": 381_991_173}
HOST_KEYS = frozenset(HOST_FIXED)
REPOSITORY_LIMIT = 8 * MIB
LAUNCHER_LIMIT = MIB
HOST_GENERATED_LIMIT = 64 * MIB
METADATA_LIMIT = 8 * MIB
NOTICE_FILES = ("LICENSE", "THIRD-PARTY.md")
THIRD_PARTY_SHA256 = "2edff83ffb8bcdd1e6638f7a97ed441c13f28b9d7ba28c793c74f22ebea48724"
LICENSE_SHA256 = "3e8d9fec7313ad85418e0a352a4f438f49c3dd8770809c91916a92737603672e"
SEED_MAX_BYTES = 1 * MIB
RANGE_BUDGET_LIMIT_BYTES = 1 * GIB

REQUIRED_ASSET_FIELDS = (
    "id",
    "category",
    "redistribution_tier",
    "license_spdx",
    "license_evidence_url",
    "license_review_note",
    "size_bytes",
    "sha256",
    "mirrors",
    "min_disk_gb",
    "min_ram_gb",
    "optional_addon",
    "target_path",
    "target_kind",
    "notes",
)

VALID_TIERS = {"tier_a_redistributable", "tier_b_manifest_only"}

# Strict whitelist for Tier A redistributable third-party assets (M-18, B-07, B-08)
TIER_A_ALLOWED_LICENSES = frozenset({
    "MIT",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "0BSD",
    "PSF-2.0",
    "GFDL-1.3-or-later",
    "CC-BY-SA-4.0",
    "CC-BY-SA-2.5-3.0-4.0",
    "ODbL-1.0",
})

TIER_A_NC_MARKERS = ("-nc", "noncommercial", "non-commercial")
TIER_A_FORBIDDEN_MARKERS = (
    "-nc",
    "noncommercial",
    "non-commercial",
    "mixed",
    "third-party",
    "trademark",
    "nvidia",
    "proprietary",
    "all-rights-reserved",
)

# Conservative average vector tile sizes (bytes) by zoom, matching scripts/prepare-region-map.py
AVG_TILE_BYTES_BY_ZOOM = {
    0: 45_000, 1: 45_000, 2: 50_000, 3: 55_000, 4: 60_000, 5: 65_000,
    6: 70_000, 7: 70_000, 8: 65_000, 9: 55_000, 10: 45_000, 11: 35_000,
    12: 26_000, 13: 18_000, 14: 12_000, 15: 9_000,
}

# Known Chinese province/municipality/SAR ASCII slugs (used only for custom --bbox slug normalization,
# NEVER to accept an unrecorded preset without --bbox!)
KNOWN_CN_PROVINCE_SLUGS: dict[str, tuple[str, str]] = {
    "anhui": ("anhui", "安徽"), "安徽": ("anhui", "安徽"),
    "beijing": ("beijing", "北京"), "北京": ("beijing", "北京"),
    "chongqing": ("chongqing", "重庆"), "重庆": ("chongqing", "重庆"),
    "fujian": ("fujian", "福建"), "福建": ("fujian", "福建"),
    "gansu": ("gansu", "甘肃"), "甘肃": ("gansu", "甘肃"),
    "guangdong": ("guangdong", "广东"), "广东": ("guangdong", "广东"),
    "guangxi": ("guangxi", "广西"), "广西": ("guangxi", "广西"),
    "guizhou": ("guizhou", "贵州"), "贵州": ("guizhou", "贵州"),
    "hainan": ("hainan", "海南"), "海南": ("hainan", "海南"),
    "hebei": ("hebei", "河北"), "河北": ("hebei", "河北"),
    "heilongjiang": ("heilongjiang", "黑龙江"), "黑龙江": ("heilongjiang", "黑龙江"),
    "henan": ("henan", "河南"), "河南": ("henan", "河南"),
    "hong_kong": ("hong_kong", "香港"), "hongkong": ("hong_kong", "香港"), "香港": ("hong_kong", "香港"),
    "hubei": ("hubei", "湖北"), "湖北": ("hubei", "湖北"),
    "hunan": ("hunan", "湖南"), "湖南": ("hunan", "湖南"),
    "inner_mongolia": ("inner_mongolia", "内蒙古"), "内蒙古": ("inner_mongolia", "内蒙古"),
    "jiangsu": ("jiangsu", "江苏"), "江苏": ("jiangsu", "江苏"),
    "jiangxi": ("jiangxi", "江西"), "江西": ("jiangxi", "江西"),
    "jilin": ("jilin", "吉林"), "吉林": ("jilin", "吉林"),
    "liaoning": ("liaoning", "辽宁"), "辽宁": ("liaoning", "辽宁"),
    "macau": ("macau", "澳门"), "澳门": ("macau", "澳门"),
    "ningxia": ("ningxia", "宁夏"), "宁夏": ("ningxia", "宁夏"),
    "qinghai": ("qinghai", "青海"), "青海": ("qinghai", "青海"),
    "shaanxi": ("shaanxi", "陕西"), "陕西": ("shaanxi", "陕西"),
    "shandong": ("shandong", "山东"), "山东": ("shandong", "山东"),
    "shanghai": ("shanghai", "上海"), "上海": ("shanghai", "上海"),
    "shanxi": ("shanxi", "山西"), "山西": ("shanxi", "山西"),
    "sichuan": ("sichuan", "四川"), "四川": ("sichuan", "四川"),
    "tianjin": ("tianjin", "天津"), "天津": ("tianjin", "天津"),
    "tibet": ("tibet", "西藏"), "西藏": ("tibet", "西藏"),
    "xinjiang": ("xinjiang", "新疆"), "新疆": ("xinjiang", "新疆"),
    "yunnan": ("yunnan", "云南"), "云南": ("yunnan", "云南"),
    "zhejiang": ("zhejiang", "浙江"), "浙江": ("zhejiang", "浙江"),
}

FALLBACK_PROVINCE_OSM_BYTES: dict[str, int] = {
    "guangdong": 198 * MIB,
    "sichuan": 115 * MIB,
    "zhejiang": 96 * MIB,
    "jiangsu": 112 * MIB,
    "shandong": 122 * MIB,
    "beijing": 64 * MIB,
    "shanghai": 58 * MIB,
    "hubei": 92 * MIB,
    "shaanxi": 121 * MIB,
    "chongqing": 62 * MIB,
}

MUTABLE_ROOTS = frozenset({"user", "user-data", "logs", "log", "work"})

LAYER0_COMPANION_FILES = (
    "core/index.html",
    "core/KE.txt",
    "core/locale-cn-card.html",
    "offgrid-power/index.html",
    "offgrid-power/OFFGRID-POWER.txt",
    "examples/powercalc/index.html",
    "examples/stockbook/index.html",
    "config/tier-a-rules.json",
)


def detect_base_dir() -> Path:
    """Resolve base directory for both repo checkout (scripts/) and standalone seed layout."""
    if (HERE / "config" / "v03-manifest.json").is_file():
        return HERE
    if (HERE.parent / "config" / "v03-manifest.json").is_file():
        return HERE.parent
    return HERE.parent


def _is_standalone_seed_layout() -> bool:
    return (HERE / "config" / "v03-manifest.json").is_file()


def _script_relpath(script_name: str) -> str:
    return script_name if _is_standalone_seed_layout() else f"scripts/{script_name}"


def default_manifest_path() -> Path:
    return detect_base_dir() / "config" / "v03-manifest.json"


def default_regions_path() -> Path:
    return detect_base_dir() / "config" / "maps" / "regions.json"


_MANIFEST_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}
_REGIONS_CACHE: dict[tuple[str, int, int], tuple[dict[str, Any], list[dict[str, Any]]]] = {}


checked = ke_mirrors.checked_path
safe = ke_mirrors.safe_relative_path
CUDA_PAIR = {"llama-cpp-b13267-win-cuda-x64", "cudart-12.4-win-x64"}
NATIONAL_OSM = "maps-geofabrik-china-osm"
CPU_RUNTIME = "llama-cpp-b13267-win-cpu-x64"
ADDON_35B = ("qwen4-35b-a3b-ud-q4km-00001", "qwen4-35b-a3b-ud-q4km-00002", "qwen4-35b-a3b-mmproj-f16")
LICENSE_LOCK = "6628c4fa5b09f3120fc50fb8b6fc0e8b569f7b633b68d8994f2efeb45e08bec6"
PROFILE_POLICY_SHA256 = "b1bff3d0652bb2e5322f41f56e28fb03f0e456c0bbcc684ab2866394edad5682"
BLOCKED_POLICY_SHA256 = "ddae24f687a94192dfeae4786a8f038925938058801b137b30e3610f9f05f19b"


def identity(doc):
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _reviewed_assets(manifest, root):
    lock = json.loads(checked(root / "config/v03-license-lock.json").read_bytes())
    expected = {tier: {a["id"]: identity(a) for a in manifest["assets"] if a["redistribution_tier"] == tier}
                for tier in VALID_TIERS}
    expected.update(blocked_sources=manifest.get("blocked_sources"),
                    blocked_sources_sha256=BLOCKED_POLICY_SHA256,
                    profiles=manifest.get("profiles"), profiles_sha256=PROFILE_POLICY_SHA256)
    return (len(manifest["assets"]) == sum(len(expected[t]) for t in VALID_TIERS)
            and identity(lock) == LICENSE_LOCK and identity(expected) == LICENSE_LOCK)


def _profile_policy(data):
    """Check independent ceilings and runtime identity even when reusing an in-memory manifest."""
    profiles = data.get("profiles")
    ceilings = {"v03-pocket": .50, "v03-rescue": .35, "v03-field": .25, "v03-balanced": .25,
                "v03-community": .25, "v03-archive": .25, "addon-35b": .45}
    if not isinstance(profiles, dict) or profiles.keys() != ceilings.keys():
        raise ValueError("Unexpected set of model profiles")
    for name, limit in ceilings.items():
        cfg = profiles[name]
        if (not isinstance(cfg, dict) or cfg.get("unified_llama_cpp_release") != "b13267"
                or cfg.get("max_model_ratio") != limit):
            raise ValueError(f"Unreviewed runtime or model ratio for {name}")
    if profiles["addon-35b"].get("default_models") != list(ADDON_35B):
        raise ValueError("addon-35b requires both Qwen4 shards and the reviewed projector")
    if identity(profiles) != PROFILE_POLICY_SHA256:
        raise ValueError("Model profiles differ from the reviewed baseline")


def _require_runtime_assets(assets):
    runners = {a["id"] for a in assets if a["category"] == "runtime"}
    addon = {a["id"] for a in assets if a.get("addon_group") == "addon-35b"
             and a["category"] == "model" and a["optional_addon"] is True}
    if not {CPU_RUNTIME, *CUDA_PAIR} <= runners or addon != set(ADDON_35B):
        raise ValueError("Missing b13267 runtime dependencies or incomplete addon-35b asset set")


def _blocked_policy(data):
    rules = data.get("blocked_sources")
    if identity(rules) != BLOCKED_POLICY_SHA256 or rules != list(ke_mirrors.DEFAULT_BLOCKED_SOURCES):
        raise ValueError("Permanent blocked_sources policy differs from reviewed baseline")
    return rules


def load_manifest(path: Path | None = None) -> dict[str, Any]:
    manifest_path = Path(path) if path else default_manifest_path()
    data = json.loads(checked(manifest_path).read_text(encoding="utf-8-sig"))
    validate_manifest(data)
    if not _reviewed_assets(data, detect_base_dir()):
        raise ValueError("Asset identities or license tiers differ from the reviewed set")
    return data


def _load_manifest_cached(path: Path | None = None) -> dict[str, Any]:
    manifest_path = checked(path or default_manifest_path())
    lock = checked(detect_base_dir() / "config/v03-license-lock.json")
    key = (str(manifest_path), ke_mirrors.hash_file(manifest_path), ke_mirrors.hash_file(lock))
    cached = _MANIFEST_CACHE.get(key)
    if cached is not None:
        if not _reviewed_assets(cached, detect_base_dir()):
            raise ValueError("Cached manifest differs from the reviewed lock")
        return cached
    data = load_manifest(manifest_path)
    _MANIFEST_CACHE[key] = data
    return data


def validate_manifest(data: dict[str, Any]) -> None:
    """Validate v0.3 schema v2 manifest structure, fields, hashes, and blocked_sources compliance."""
    if data.get("schema") != 2:
        raise ValueError(f"Unsupported manifest schema: {data.get('schema')!r} (expected 2)")
    blocked = _blocked_policy(data)
    _profile_policy(data)
    assets = data.get("assets")
    if not isinstance(assets, list) or not assets:
        raise ValueError("Manifest must contain a non-empty assets list")

    seen_ids: set[str] = set()
    digests, targets = set(), {}
    for asset in assets:
        for req_field in REQUIRED_ASSET_FIELDS:
            if req_field not in asset:
                raise ValueError(f"Asset {asset.get('id')!r} missing required field {req_field!r}")
        aid = asset["id"]
        if not isinstance(aid, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]+", aid):
            raise ValueError(f"Invalid asset id: {aid!r}")
        if aid in seen_ids:
            raise ValueError(f"Duplicate asset id: {aid!r}")
        seen_ids.add(aid)
        kind = asset["verification"]["type"]
        if kind not in {"sha256", "remote_md5_and_size", "meta4_sha256",
                        "manual_portal_only", "protomaps_builds_metadata"}:
            raise ValueError(f"Unknown acquisition mode: {kind}")
        portal_dir = kind == "manual_portal_only" and asset["target_path"].endswith("/")
        expected = "directory" if _is_archive_asset(asset) or portal_dir else "file"
        if asset["target_kind"] != expected:
            raise ValueError(f"Wrong target_kind for {aid}")
        key = safe(asset["target_path"], expected).as_posix().casefold()
        if key in targets and {aid, targets[key]} != CUDA_PAIR:
            raise ValueError(f"Duplicate target: {key}")
        targets[key] = aid
        if asset["sha256"]:
            if asset["sha256"] in digests:
                raise ValueError(f"Duplicate SHA-256 on {aid}")
            digests.add(asset["sha256"])

        ke_mirrors.check_blocked_source(aid, blocked)
        if asset.get("target_path"):
            ke_mirrors.check_blocked_source(str(asset["target_path"]), blocked)

        if asset["redistribution_tier"] not in VALID_TIERS:
            raise ValueError(f"Invalid redistribution_tier on {aid}: {asset['redistribution_tier']!r}")
        ev_url = str(asset.get("license_evidence_url") or "")
        if not ev_url.strip():
            raise ValueError(f"Asset {aid} missing non-empty license_evidence_url")
        ke_mirrors.validate_url(ev_url, allow_lan_http=False, blocked_sources=blocked)
        rev_note = str(asset.get("license_review_note") or "").strip()
        if len(rev_note) < 8:
            raise ValueError(f"Asset {aid} missing non-empty license_review_note")

        if type(asset["size_bytes"]) is not int or asset["size_bytes"] <= 0:
            raise ValueError(f"Invalid size_bytes on {aid}: {asset['size_bytes']!r}")
        if type(asset["min_disk_gb"]) is not int or asset["min_disk_gb"] <= 0:
            raise ValueError(f"Invalid min_disk_gb on {aid}")
        if type(asset["min_ram_gb"]) is not int or asset["min_ram_gb"] < 0:
            raise ValueError(f"Invalid min_ram_gb on {aid}")
        if type(asset["optional_addon"]) is not bool:
            raise ValueError(f"Invalid optional_addon on {aid}")

        sha256 = asset["sha256"]
        ver = asset.get("verification") or {}
        if sha256 is not None:
            if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
                raise ValueError(f"Invalid lowercase 64-hex sha256 on {aid}: {sha256!r}")
        else:
            if not ver.get("type"):
                raise ValueError(f"Asset {aid} has sha256=null without explicit verification.type")

        mirrors = asset["mirrors"]
        if not isinstance(mirrors, list) or not mirrors:
            raise ValueError(f"Asset {aid} must declare at least one mirror")
        for m in mirrors:
            url = str(m.get("url", ""))
            sample_url = url.replace("{province_slug}", "zhejiang")
            ke_mirrors.validate_url(sample_url, allow_lan_http=False, blocked_sources=blocked)
        for key in ("meta4_url", "metadata_url", "checksum_url", "checksum_url_template", "portal_url"):
            if ver.get(key):
                sample_url = str(ver[key]).replace("{province_slug}", "zhejiang")
                ke_mirrors.validate_url(sample_url, allow_lan_http=False, blocked_sources=blocked)
    _require_runtime_assets(assets)


@cache
def _map_rules():
    return _producer("prepare-region-map.py")


def _lonlat_to_tile(lon: float, lat: float, zoom: int) -> tuple[int, int]:
    n = 1 << zoom
    lat_rad = math.radians(max(-85.05112878, min(85.05112878, lat)))
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def _estimate_range_bytes(bbox: list[float], maxzoom: int) -> int:
    min_lon, min_lat, max_lon, max_lat = bbox
    estimated = 0
    for z in range(0, maxzoom + 1):
        x0, y1 = _lonlat_to_tile(min_lon, min_lat, z)
        x1, y0 = _lonlat_to_tile(max_lon, max_lat, z)
        count = (abs(x1 - x0) + 1) * (abs(y1 - y0) + 1)
        estimated += count * AVG_TILE_BYTES_BY_ZOOM.get(z, 10_000)
    return int(estimated * 1.05) + 256 * 1024


def compute_recommended_maxzoom(
    bbox: list[float],
    *,
    default_maxzoom: int = 14,
    budget_limit_bytes: int = RANGE_BUDGET_LIMIT_BYTES,
) -> tuple[int, int]:
    """Return the highest zoom in [0, default_maxzoom] whose estimated Range transfer fits within budget_limit_bytes."""
    for z in range(default_maxzoom, -1, -1):
        est = _estimate_range_bytes(bbox, z)
        if est <= budget_limit_bytes:
            return z, est
    return 0, _estimate_range_bytes(bbox, 0)


def load_regions_catalog(regions_path: Path | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rpath = checked(regions_path or default_regions_path())
    st = rpath.stat()
    key = (str(rpath), st.st_mtime_ns, st.st_size)
    cached = _REGIONS_CACHE.get(key)
    if cached is not None:
        return cached
    data = json.loads(rpath.read_text(encoding="utf-8-sig"))
    regions = data.get("regions")
    if not isinstance(regions, list) or not regions:
        raise ValueError(f"Invalid or empty regions catalog: {rpath}")
    ids = set()
    for entry in regions:
        rid = entry["id"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", rid) or rid in ids:
            raise ValueError("Unsafe or duplicate region id")
        safe(rid)
        ids.add(rid)
        if "boundary_geojson" in entry:
            checked(detect_base_dir() / safe(entry["boundary_geojson"]))
    result = (data, regions)
    _REGIONS_CACHE[key] = result
    return result


def resolve_region(
    region_input: str | None,
    *,
    bbox: str | None = None,
    regions_path: Path | None = None,
) -> dict[str, Any]:
    """Resolve region strictly against config/maps/regions.json presets or explicit --bbox.

    NEVER silently falls back to Zhejiang on unrecognized region names (M-16).
    """
    catalog, regions = load_regions_catalog(regions_path)
    default_mz = int(catalog.get("default_maxzoom", 14))
    budget_limit = int(catalog.get("range_budget_limit_bytes", RANGE_BUDGET_LIMIT_BYTES))

    if region_input is None and bbox is not None:
        raise ValueError("--bbox requires an explicit --region name")
    if bbox is not None and not bbox.strip():
        raise ValueError("Empty bbox")
    raw = ("浙江" if region_input is None else region_input).strip()
    if re.search(r"[\x00-\x1f\x7f]", raw) or raw.startswith("-"):
        raise ValueError("Invalid region label")
    if not raw:
        raise ValueError("Region name must not be empty.")
    maps = _map_rules()
    cleaned = maps.region_label(raw)
    parsed_bbox = maps.parse_bbox_arg(bbox) if bbox is not None else None
    matched_entry = maps.named_region(raw, regions)
    if matched_entry and (parsed_bbox is None or parsed_bbox == matched_entry["bbox"]):
        entry_bbox = [float(v) for v in matched_entry["bbox"]]
        rec_mz_raw = matched_entry.get("recommended_maxzoom")
        if isinstance(rec_mz_raw, int) and not isinstance(rec_mz_raw, bool) and 0 <= rec_mz_raw <= 15:
            rec_mz = rec_mz_raw
            est_bytes = _estimate_range_bytes(entry_bbox, rec_mz)
            if est_bytes > budget_limit:
                rec_mz, est_bytes = compute_recommended_maxzoom(
                    entry_bbox, default_maxzoom=rec_mz, budget_limit_bytes=budget_limit
                )
        else:
            rec_mz, est_bytes = compute_recommended_maxzoom(
                entry_bbox, default_maxzoom=default_mz, budget_limit_bytes=budget_limit
            )
        label = maps.region_label(str(matched_entry["name"]))
        return {
            "input": raw,
            "province_slug": str(matched_entry["id"]).lower(),
            "province_label": label,
            "display_name": str(matched_entry["name"]),
            "matched": True,
            "custom_bbox": False,
            "bbox": entry_bbox,
            "recommended_maxzoom": rec_mz,
            "estimated_map_range_bytes": est_bytes,
        }

    # Custom explicit --bbox support for non-preset regions
    if parsed_bbox is not None:
        rec_mz, est_bytes = compute_recommended_maxzoom(
            parsed_bbox, default_maxzoom=default_mz, budget_limit_bytes=budget_limit
        )
        known_slug = None
        label = cleaned or raw
        for candidate in (raw, raw.lower(), cleaned, cleaned.lower()):
            if candidate in KNOWN_CN_PROVINCE_SLUGS:
                known_slug, label = KNOWN_CN_PROVINCE_SLUGS[candidate]
                break
        if known_slug:
            slug = known_slug
        else:
            ascii_slug = re.sub(r"[^a-z0-9_-]+", "-", raw.lower()).strip("-")
            if ascii_slug and ascii_slug[0].isalnum():
                slug = ascii_slug[:32]
            else:
                tag = hashlib.sha256(f"{raw}:{parsed_bbox}".encode("utf-8")).hexdigest()[:8]
                slug = f"custom-{tag}"
        if slug == "zhejiang" or (matched_entry and matched_entry["id"] == "zhejiang"):
            slug = maps.custom_zhejiang_id(raw, parsed_bbox)
            label += "（自定义矩形）"
        safe(slug)
        return {
            "input": raw,
            "province_slug": slug,
            "province_label": label,
            "display_name": raw,
            "matched": False,
            "custom_bbox": True,
            "bbox": parsed_bbox,
            "recommended_maxzoom": rec_mz,
            "estimated_map_range_bytes": est_bytes,
        }

    # Strict failure: NEVER silently default to Zhejiang!
    available_str = ", ".join(sorted(r["id"] for r in regions))
    raise ValueError(
        f"Unrecognized region preset {raw!r} (normalized: {cleaned!r}); not listed in config/maps/regions.json. "
        f"Built-in presets: [{available_str}]. "
        f"To target another region without falling back silently, pass an explicit WGS-84 "
        f"--bbox minLon,minLat,maxLon,maxLat alongside --region {raw!r}."
    )


def _instantiate_asset(asset: dict[str, Any], region_info: dict[str, Any]) -> dict[str, Any]:
    """Instantiate region template placeholders cleanly without mutating the source manifest."""
    out = json.loads(json.dumps(asset))
    if out["id"] == "maps-osm-fr-china-province-template":
        slug = region_info["province_slug"]
        label = region_info["province_label"]
        out["id"] = f"maps-osm-fr-{slug}"
        out["name"] = f"OpenStreetMap.fr {label} ({slug}) 省级离线矢量地图"
        out["target_path"] = out["target_path"].replace("{province_slug}", slug)
        for m in out["mirrors"]:
            m["url"] = m["url"].replace("{province_slug}", slug)
        ver = out.get("verification") or {}
        if "checksum_url_template" in ver:
            ver["checksum_url"] = ver.pop("checksum_url_template").replace("{province_slug}", slug)
        est_map = out.pop("province_estimated_bytes", None) or {}
        if slug in est_map:
            out["size_bytes"] = int(est_map[slug])
        elif slug in FALLBACK_PROVINCE_OSM_BYTES:
            out["size_bytes"] = int(FALLBACK_PROVINCE_OSM_BYTES[slug])
        out["size_is_estimated"] = True
    if out["verification"]["type"] == "protomaps_builds_metadata":
        # Bound the entire installed batch, including POIs, geometry and pointer.
        out["installed_limit_bytes"] = RANGE_BUDGET_LIMIT_BYTES + 16 * MIB
    return out


def _installed_bytes(asset: dict[str, Any]) -> int:
    return int(asset.get("installed_limit_bytes") or asset.get("unpacked_bytes") or asset["size_bytes"])


def _is_archive_asset(asset: dict[str, Any]) -> bool:
    if asset.get("unpacked_bytes") and int(asset["unpacked_bytes"]) != int(asset["size_bytes"]):
        return True
    mirrors = asset.get("mirrors") or []
    if mirrors and str(mirrors[0].get("url", "")).lower().endswith(".zip"):
        return True
    return False


def _asset_meets_hardware(asset: dict[str, Any], *, disk_gb: int, ram_gb: int, vram_gb: int) -> bool:
    if disk_gb < int(asset.get("min_disk_gb", 0)):
        return False
    if ram_gb < int(asset.get("min_ram_gb", 0)):
        return False
    if vram_gb < int(asset.get("min_vram_gb", 0)):
        return False
    return True


def _select_base_profile(manifest: dict[str, Any], disk_gb: int) -> tuple[str, dict[str, Any], str | None]:
    """Select base profile solely from manifest['profiles'] min_disk_gb thresholds (M-14 single source)."""
    profiles = manifest.get("profiles") or {}
    base_entries = [
        (key, cfg)
        for key, cfg in profiles.items()
        if key != "addon-35b" and isinstance(cfg, dict) and "min_disk_gb" in cfg
    ]
    if not base_entries:
        raise ValueError("Manifest defines no base profiles with min_disk_gb thresholds.")
    base_entries.sort(key=lambda kv: int(kv[1]["min_disk_gb"]))

    chosen_key, chosen_cfg = base_entries[0]
    warning = None
    if disk_gb == 1:
        return "below-minimum", dict(chosen_cfg, max_model_ratio=0), "Seed only: use assemble-seed. No direct downloads."
    if disk_gb < int(chosen_cfg["min_disk_gb"]):
        warning = (
            f"disk_gb={disk_gb} is below the smallest profile threshold "
            f"({chosen_key} min_disk_gb={chosen_cfg['min_disk_gb']} GB); only minimal components may fit."
        )
        return "below-minimum", chosen_cfg, warning

    for key, cfg in base_entries:
        if disk_gb >= int(cfg["min_disk_gb"]):
            chosen_key, chosen_cfg = key, cfg
    return chosen_key, chosen_cfg, None


def _usable_space_breakdown(disk_gb: int) -> dict[str, int]:
    if type(disk_gb) is not int or disk_gb <= 0:
        raise ValueError("disk_gb must be a positive integer")
    nominal_bytes = disk_gb * DECIMAL_GB
    usable_bytes = int(nominal_bytes * USABLE_RATIO_OF_DECIMAL)
    # Reserve ~7% for XOR parity & recovery headroom (min 256 MiB or 8% on tiny sticks)
    if disk_gb <= 4:
        parity_reserve_bytes = max(256 * MIB, int(usable_bytes * 0.08))
    else:
        parity_reserve_bytes = int(usable_bytes * 0.07)
    if not _is_standalone_seed_layout():
        _host_specs()  # refuse catalog drift before selecting any assets
    fixed = sum(HOST_FIXED[key] for key in HOST_KEYS)
    layer0_bytes = REPOSITORY_LIMIT + LAUNCHER_LIMIT + HOST_GENERATED_LIMIT + METADATA_LIMIT
    overhead = fixed + layer0_bytes
    payload_budget_bytes = usable_bytes - parity_reserve_bytes - overhead
    if payload_budget_bytes <= 0:
        raise ValueError(f"disk_gb={disk_gb} leaves insufficient usable space for payload")
    return {
        "nominal_bytes": nominal_bytes,
        "usable_bytes": usable_bytes,
        "parity_reserve_bytes": parity_reserve_bytes,
        "layer0_bytes": layer0_bytes,
        "host_fixed_bytes": fixed,
        "overhead_bytes": overhead,
        "payload_budget_bytes": payload_budget_bytes,
    }


def _select_models_and_runtimes(
    manifest: dict[str, Any],
    *,
    disk_gb: int,
    ram_gb: int,
    vram_gb: int,
    usable_bytes: int,
    payload_budget_bytes: int,
    tier: str,
    include_addon_35b: bool,
    profile_cfg: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str], bool, str | None]:
    """Solve Pareto-optimal model + unified llama.cpp b13267 runtime allocation with strict hardware & ratio checks."""
    assets = manifest["assets"]
    by_id = {a["id"]: a for a in assets}
    warnings: list[str] = []
    selected: list[dict[str, Any]] = []
    selected_ids: set[str] = set()
    addon_35b_selected = False
    addon_35b_status: str | None = None

    def add_if_fits(aid: str, budget_limit: int, *, allow_carry_only: bool = False) -> bool:
        if aid in selected_ids or aid not in by_id:
            return False
        item = by_id[aid]
        if tier == "tier_a_only" and item["redistribution_tier"] != "tier_a_redistributable":
            return False
        if not allow_carry_only:
            if not _asset_meets_hardware(item, disk_gb=disk_gb, ram_gb=ram_gb, vram_gb=vram_gb):
                return False
        else:
            if disk_gb < int(item.get("min_disk_gb", 0)):
                return False
        cur = sum(_installed_bytes(x) for x in selected)
        if cur + _installed_bytes(item) > budget_limit:
            return False
        selected.append(item)
        selected_ids.add(aid)
        return True

    def add_group_if_fits(aids: list[str], budget_limit: int, *, allow_carry_only: bool = False) -> bool:
        items = []
        for aid in aids:
            if aid in selected_ids:
                continue
            if aid not in by_id:
                return False
            item = by_id[aid]
            if tier == "tier_a_only" and item["redistribution_tier"] != "tier_a_redistributable":
                return False
            if not allow_carry_only:
                if not _asset_meets_hardware(item, disk_gb=disk_gb, ram_gb=ram_gb, vram_gb=vram_gb):
                    return False
            else:
                if disk_gb < int(item.get("min_disk_gb", 0)):
                    return False
            items.append(item)
        cur = sum(_installed_bytes(x) for x in selected)
        need = sum(_installed_bytes(x) for x in items)
        if cur + need > budget_limit:
            return False
        for item in items:
            selected.append(item)
            selected_ids.add(item["id"])
        return True

    if ram_gb < 4:
        warnings.append("RAM < 4 GB: skipping local LLM weights and running pure Layer 0 + offline knowledge mode.")
        return selected, warnings, False, None

    addon_cfg = manifest["profiles"]["addon-35b"]
    addon_min_disk = int(addon_cfg.get("min_disk_gb", 128))
    addon_max_ratio = float(addon_cfg.get("max_model_ratio", 0.45))
    base_max_ratio = float(profile_cfg.get("max_model_ratio", 0.25))

    addon_eligible_disk = include_addon_35b and disk_gb >= addon_min_disk
    if include_addon_35b and not addon_eligible_disk:
        warnings.append(
            f"addon-35b requires disk_gb >= {addon_min_disk} GB (got {disk_gb} GB); "
            "skipped addon-35b without substituting another model family."
        )

    # Strict budget ceiling derived directly from manifest profile max_model_ratio
    effective_ratio = addon_max_ratio if addon_eligible_disk else base_max_ratio
    model_budget = min(int(usable_bytes * effective_ratio), payload_budget_bytes)

    # 1. Unified llama.cpp b13267 CPU runner (strictly respects min_disk_gb / min_ram_gb)
    add_if_fits(CPU_RUNTIME, model_budget)

    # 2. Unified llama.cpp b13267 CUDA runner (strictly enforces min_disk>=16, min_ram>=8, min_vram>=4!)
    if vram_gb >= 4 and ram_gb >= 8 and disk_gb >= 16:
        if tier == "include_tier_b":
            add_group_if_fits(["llama-cpp-b13267-win-cuda-x64", "cudart-12.4-win-x64"], model_budget)
        else:
            if add_if_fits("llama-cpp-b13267-win-cuda-x64", model_budget):
                warnings.append(
                    "tier_a_only mode excludes NVIDIA cudart-12.4-win-x64 (LicenseRef-NVIDIA-CUDA-12.4); "
                    "use system CUDA 12.4 Toolkit or switch to --tier include_tier_b for bundled CUDA DLLs."
                )

    # 3. Consumer models matched strictly to RAM + disk capacity
    # Rescue floor (4 GB RAM, >=4 GB disk): Spark-X2.6-1.7B
    add_if_fits("spark-x26-1.7b-q4km", model_budget)

    # 16 GB RAM flagship consumer multimodal: Qwen3.5-9B + mmproj (for >=64 GB drives)
    if ram_gb >= 16 and disk_gb >= 64:
        add_group_if_fits(["qwen35-9b-q4km", "qwen35-9b-mmproj-f16"], model_budget)

    # 8 GB RAM consumer workhorse: Qwen3.5-4B + mmproj, plus Spark-X2.6-4B on >=32 GB drives
    if ram_gb >= 8 and disk_gb >= 16:
        add_group_if_fits(["qwen35-4b-q4km", "qwen35-4b-mmproj-f16"], model_budget)
    if ram_gb >= 8 and disk_gb >= 32:
        add_if_fits("spark-x26-4b-q4km", model_budget)

    # 256+ GB archive optional diverse 4B model (Gemma-4-E4B, text-only) if room stays within budget
    if ram_gb >= 8 and disk_gb >= 256:
        add_if_fits("gemma4-e4b-it-q4km", model_budget)

    # 4. Standalone optional addon-35b (NEVER selected by default, NEVER silently substituted!)
    if addon_eligible_disk:
        _require_runtime_assets(assets)
        addon_ids = list(ADDON_35B)
        cpu_ready = ram_gb >= addon_cfg["min_ram_gb"] and CPU_RUNTIME in selected_ids
        gpu_ready = (ram_gb >= addon_cfg["gpu_min_ram_gb"] and vram_gb >= addon_cfg["gpu_min_vram_gb"]
                     and CUDA_PAIR <= selected_ids)
        carry_only = not (cpu_ready or gpu_ready)
        if add_group_if_fits(addon_ids, model_budget, allow_carry_only=True):
            addon_35b_selected = True
            if carry_only:
                addon_35b_status = "carry_only_unverified_on_host"
                warnings.append(addon_cfg["description"])
            else:
                addon_35b_status = "host_capable"
        else:
            warnings.append(
                f"disk_gb={disk_gb} cannot fit Qwen4-35B-A3B within max_model_ratio={addon_max_ratio:.0%}; "
                "skipped addon-35b without silently substituting Qwen3.5."
            )

    return selected, warnings, addon_35b_selected, addon_35b_status


def _select_knowledge_and_maps(
    assets: list[dict[str, Any]],
    *,
    disk_gb: int,
    ram_gb: int,
    vram_gb: int,
    remaining_bytes: int,
    tier: str,
    region_info: dict[str, Any],
    include_national_osm: bool,
) -> list[dict[str, Any]]:
    """Pack highest civilization-value-per-GB knowledge, manuals, and maps within remaining_bytes."""
    candidates = []
    selected = []
    # An explicit nationwide request reserves its own space before variable-size knowledge packs.
    if include_national_osm:
        national = next((a for a in assets if a["id"] == NATIONAL_OSM), None)
        if (not national or national["redistribution_tier"] != "tier_a_redistributable"
                or not _asset_meets_hardware(national, disk_gb=disk_gb, ram_gb=ram_gb, vram_gb=vram_gb)
                or _installed_bytes(national) > remaining_bytes):
            raise ValueError("--include-national-osm requires at least 32 GB disk, 4 GB RAM and room for China OSM")
        selected.append(_instantiate_asset(national, region_info))
        remaining_bytes -= _installed_bytes(national)
    for asset in assets:
        if asset["category"] in {"runtime", "model"} or asset["id"] == NATIONAL_OSM:
            continue
        if asset["optional_addon"]:
            continue
        if tier == "tier_a_only" and asset["redistribution_tier"] != "tier_a_redistributable":
            continue
        if not _asset_meets_hardware(asset, disk_gb=disk_gb, ram_gb=ram_gb, vram_gb=vram_gb):
            continue
        if "province_estimated_bytes" in asset and region_info["custom_bbox"]:
            west, south, east, north = region_info["bbox"]
            if east <= 73 or west >= 136 or north <= 3 or south >= 54:
                continue
        if ("province_estimated_bytes" in asset and
                region_info["province_slug"] not in asset["province_estimated_bytes"]):
            continue
        candidates.append(_instantiate_asset(asset, region_info))

    # Resolve supersedes groups (e.g. wikipedia-zh: top_mini < all_nopic < all_maxi)
    grouped: dict[str, list[dict[str, Any]]] = {}
    ungrouped: list[dict[str, Any]] = []
    for c in candidates:
        sg = c.get("supersedes_group")
        if sg:
            grouped.setdefault(sg, []).append(c)
        else:
            ungrouped.append(c)

    used = 0
    deferred_groups: list[tuple[str, list[dict[str, Any]]]] = []

    # 1. Pick best fitting encyclopedia variant per supersedes group with sensible headroom.
    # If a non-primary group (e.g. wikipedia-en in tier_a_only) only has a large option exceeding 48%,
    # defer it until after high-density compact references are packed so it fills remaining room cleanly!
    supersedes_order = sorted(grouped.keys(), key=lambda g: (0 if g == "wikipedia-zh" else 1, g))
    for sg in supersedes_order:
        options = sorted(grouped[sg], key=lambda x: x.get("supersedes_rank", 0), reverse=True)
        max_for_single_wiki = int(remaining_bytes * (0.72 if sg == "wikipedia-zh" else 0.48))
        chosen = None
        for opt in options:
            sz = _installed_bytes(opt)
            if sz <= max_for_single_wiki and used + sz <= remaining_bytes:
                chosen = opt
                break
        if chosen is not None:
            selected.append(chosen)
            used += _installed_bytes(chosen)
        else:
            deferred_groups.append((sg, options))

    # 2. Sort remaining high-density knowledge/manuals/maps by priority desc, then smaller size first
    ungrouped.sort(key=lambda x: (-int(x.get("priority", 50)), _installed_bytes(x), x["id"]))
    for item in ungrouped:
        sz = _installed_bytes(item)
        if used + sz <= remaining_bytes:
            selected.append(item)
            used += sz

    # 3. Fill any remaining generous room with deferred supersedes groups (e.g. wikipedia-en-all-nopic on 128 GB Tier A)
    for _sg, options in deferred_groups:
        for opt in options:
            sz = _installed_bytes(opt)
            if used + sz <= remaining_bytes:
                selected.append(opt)
                used += sz
                break

    return selected


def _enforce_model_ratio_invariants(
    model_and_runtime: list[dict[str, Any]],
    *,
    manifest: dict[str, Any],
    disk_gb: int,
    ram_gb: int,
    vram_gb: int,
    space: dict[str, int],
    tier: str,
    region_info: dict[str, Any],
    max_model_ratio: float,
    include_national_osm: bool,
    enforce_payload_ratio: bool,
    warnings: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Enforce the usable-space ceiling and, on standard disks, both payload ceilings."""
    demotion_order = [
        ("gemma4-e4b-it-q4km",),
        ("spark-x26-4b-q4km",),
        ("qwen35-4b-q4km", "qwen35-4b-mmproj-f16"),
        ("qwen35-9b-q4km", "qwen35-9b-mmproj-f16"),
        ("llama-cpp-b13267-win-cuda-x64", "cudart-12.4-win-x64"),
        ("spark-x26-1.7b-q4km",),
        ("llama-cpp-b13267-win-cpu-x64",),
    ]

    current_models = list(model_and_runtime)
    usable_limit = int(space["usable_bytes"] * max_model_ratio)
    demoted: list[str] = []

    while True:
        model_bytes = sum(_installed_bytes(a) for a in current_models)
        remaining_for_knowledge = space["payload_budget_bytes"] - model_bytes
        knowledge_and_maps = _select_knowledge_and_maps(
            manifest["assets"],
            disk_gb=disk_gb,
            ram_gb=ram_gb,
            vram_gb=vram_gb,
            remaining_bytes=remaining_for_knowledge,
            include_national_osm=include_national_osm,
            tier=tier,
            region_info=region_info,
        )
        knowledge_bytes = sum(_installed_bytes(a) for a in knowledge_and_maps)
        total_assets_bytes = model_bytes + knowledge_bytes

        usable_ok = model_bytes <= usable_limit
        direct = model_bytes + sum(_installed_bytes(a) for a in knowledge_and_maps
                                   if a["verification"]["type"] not in {"manual_portal_only", "protomaps_builds_metadata"})
        if usable_ok and (not enforce_payload_ratio or model_bytes <= min(total_assets_bytes, direct) * max_model_ratio):
            break
        if not current_models:
            break

        # Demote the lowest-priority group currently present
        cur_ids = {a["id"] for a in current_models}
        dropped_group = None
        for group in demotion_order:
            present = [aid for aid in group if aid in cur_ids]
            if present:
                dropped_group = set(present)
                demoted.extend(present)
                break
        if not dropped_group:
            # Safety fallback: drop the largest remaining model/runtime item
            largest = max(current_models, key=_installed_bytes)
            dropped_group = {largest["id"]}
            demoted.append(largest["id"])
        current_models = [a for a in current_models if a["id"] not in dropped_group]

    if demoted:
        warnings.append(
            f"Auto-demoted [{', '.join(demoted)}] to satisfy <= {max_model_ratio:.0%} model share "
            "under the selected capacity policy."
        )
    return current_models, knowledge_and_maps


def build_plan(
    *,
    disk_gb: int,
    ram_gb: int = 16,
    vram_gb: int = 0,
    region: str | None = None,
    bbox: str | None = None,
    mirror_preset: str = "cn",
    tier: str = "tier_a_only",
    include_addon_35b: bool = False,
    include_national_osm: bool = False,
    lan_mirror: str | None = None,
    manifest_path: Path | None = None,
    regions_path: Path | None = None,
) -> dict[str, Any]:
    """Generate a complete, deterministic, machine-readable v0.3 build plan."""
    if type(disk_gb) is not int or disk_gb <= 0:
        raise ValueError(f"disk_gb must be a positive integer (got {disk_gb!r})")
    if type(ram_gb) is not int or ram_gb < 0:
        raise ValueError(f"ram_gb must be a non-negative integer (got {ram_gb!r})")
    if type(vram_gb) is not int or vram_gb < 0:
        raise ValueError(f"vram_gb must be a non-negative integer (got {vram_gb!r})")
    if type(include_addon_35b) is not bool or type(include_national_osm) is not bool:
        raise ValueError("Optional asset switches require explicit Boolean inputs")
    if tier not in {"tier_a_only", "include_tier_b"}:
        raise ValueError(f"Invalid tier {tier!r}; expected 'tier_a_only' or 'include_tier_b'")
    if mirror_preset not in ke_mirrors.PRESET_ORDERS:
        raise ValueError(f"Invalid mirror_preset {mirror_preset!r}")

    manifest = _load_manifest_cached(manifest_path)
    blocked = _blocked_policy(manifest)
    _profile_policy(manifest)
    ke_mirrors.validate_mirror_prefix(lan_mirror, blocked)
    region_info = resolve_region(region, bbox=bbox, regions_path=regions_path)
    space = _usable_space_breakdown(disk_gb)

    base_profile_key, profile_cfg, profile_warning = _select_base_profile(manifest, disk_gb)
    warnings: list[str] = []
    if profile_warning:
        warnings.append(profile_warning)

    model_and_runtime, sel_warnings, addon_35b_selected, addon_35b_status = _select_models_and_runtimes(
        manifest,
        disk_gb=disk_gb,
        ram_gb=ram_gb,
        vram_gb=vram_gb,
        usable_bytes=space["usable_bytes"],
        payload_budget_bytes=space["payload_budget_bytes"],
        tier=tier,
        include_addon_35b=include_addon_35b,
        profile_cfg=profile_cfg,
    )
    warnings.extend(sel_warnings)

    addon_cfg = manifest["profiles"]["addon-35b"]
    effective_max_ratio = float(addon_cfg["max_model_ratio"]) if addon_35b_selected else float(profile_cfg["max_model_ratio"])
    enforce_payload_cap = (not addon_35b_selected) and (disk_gb >= 32)

    model_and_runtime, knowledge_and_maps = _enforce_model_ratio_invariants(
        model_and_runtime,
        manifest=manifest,
        disk_gb=disk_gb,
        ram_gb=ram_gb,
        vram_gb=vram_gb,
        space=space,
        tier=tier,
        region_info=region_info,
        max_model_ratio=effective_max_ratio,
        include_national_osm=include_national_osm,
        enforce_payload_ratio=enforce_payload_cap,
        warnings=warnings,
    )

    # Re-check whether addon-35b assets are still actually present in final selection
    addon_35b_ids = set(ADDON_35B)
    final_model_ids = {a["id"] for a in model_and_runtime}
    if addon_35b_selected:
        if not include_addon_35b or not {CPU_RUNTIME, *ADDON_35B} <= final_model_ids:
            raise ValueError("Incomplete or unauthorized addon-35b selection")
        if addon_35b_status == "host_capable" and ram_gb < 48 and not (
                ram_gb >= 8 and vram_gb >= 48 and CUDA_PAIR <= final_model_ids):
            raise ValueError("Missing addon-35b host runtime dependencies")
    elif addon_35b_ids & final_model_ids:
        raise ValueError("Unexpected partial addon-35b selection")

    all_selected = [*model_and_runtime, *knowledge_and_maps]
    model_runtime_installed = sum(_installed_bytes(a) for a in model_and_runtime)
    knowledge_installed = sum(_installed_bytes(a) for a in knowledge_and_maps)
    total_installed = model_runtime_installed + knowledge_installed + space["overhead_bytes"]
    region_info["china_osm_selected"] = any(a["id"] == NATIONAL_OSM for a in all_selected)
    total_assets_installed = model_runtime_installed + knowledge_installed

    # Deduplicated download pool size & honest same-volume hardlink peak calculations (M-17)
    downloadable_items = []
    manual_or_range_items = []
    pool_bytes_by_key: dict[str, int] = {}
    archive_unpacked_bytes = 0
    largest_archive_unpacked_bytes = 0
    non_pool_installed_bytes = 0

    planned_assets = []
    for asset in all_selected:
        ver = asset.get("verification") or {}
        vtype = ver.get("type", "sha256")
        is_direct_download = vtype not in {"manual_portal_only", "protomaps_builds_metadata"}
        mirrors = ke_mirrors.resolve_mirrors(
            asset,
            mirror_preset=mirror_preset,
            lan_mirror=lan_mirror,
            blocked_sources=blocked,
        )
        installed_sz = _installed_bytes(asset)
        is_archive = _is_archive_asset(asset)
        entry: dict[str, Any] = {
            "id": asset["id"],
            "name": asset["name"],
            "category": asset["category"],
            "redistribution_tier": asset["redistribution_tier"],
            "license_spdx": asset["license_spdx"],
            "license_evidence_url": asset["license_evidence_url"],
            "license_review_note": asset["license_review_note"],
            "size_bytes": asset["size_bytes"],
            "installed_bytes": installed_sz,
            "is_archive": is_archive,
            "sha256": asset["sha256"],
            "verification": ver,
            "target_path": asset["target_path"],
            "target_kind": asset["target_kind"],
            "optional_addon": asset["optional_addon"],
            "addon_group": asset.get("addon_group"),
            "acquisition_mode": "direct_download" if is_direct_download else vtype,
            "mirrors": mirrors,
            "notes": asset["notes"],
        }
        if asset.get("size_is_estimated"):
            entry["size_is_estimated"] = True
        if addon_35b_selected and asset["id"] in addon_35b_ids and addon_35b_status:
            entry["host_compatibility"] = addon_35b_status
        planned_assets.append(entry)
        if is_direct_download:
            downloadable_items.append(entry)
            dedup_key = asset["sha256"] or f"id:{asset['id']}"
            pool_bytes_by_key.setdefault(dedup_key, asset["size_bytes"])
            if is_archive:
                # Compressed archive stays in pool AND full unpacked directory exists in release (M-17)
                archive_unpacked_bytes += installed_sz
                largest_archive_unpacked_bytes = max(largest_archive_unpacked_bytes, installed_sz)
        else:
            manual_or_range_items.append(entry)
            non_pool_installed_bytes += installed_sz

    pool_download_bytes = sum(pool_bytes_by_key.values())
    # Honest maker peak model (M-17):
    # - Pool holds all compressed archives + regular files (pool_download_bytes).
    # - Archives occupy BOTH pool (compressed) AND release (full archive_unpacked_bytes).
    # - Non-pool items (Protomaps range extracts, manual portal files) occupy non_pool_installed_bytes.
    # - Temp workspace accounts for archive staging extraction, regional map build temp, and checksum/parity temp.
    map_and_verify_temp_bytes = (
        max(512 * MIB, largest_archive_unpacked_bytes + 256 * MIB) if disk_gb >= 16 else 256 * MIB
    )
    maker_peak_hardlink_bytes = (
        pool_download_bytes
        + archive_unpacked_bytes
        + non_pool_installed_bytes
        + space["overhead_bytes"]
        + map_and_verify_temp_bytes
    )
    maker_peak_copy_bytes = pool_download_bytes + total_installed + map_and_verify_temp_bytes
    hardlink_saved_bytes = max(0, maker_peak_copy_bytes - maker_peak_hardlink_bytes)

    profile_name = f"{base_profile_key}+addon-35b" if addon_35b_selected else base_profile_key
    # Apply 35B runtime parameters ONLY when 35B was actually selected (M-15)
    active_rt_cfg = addon_cfg if addon_35b_selected else profile_cfg
    default_ctx = int(active_rt_cfg["default_ctx_size"])
    if ram_gb < 8 and default_ctx > 4096:
        default_ctx = 4096
    runtime_params = {
        "unified_llama_cpp_release": active_rt_cfg["unified_llama_cpp_release"],
        "default_ctx_size": default_ctx,
        "kv_cache_quant": active_rt_cfg["kv_cache_quant"],
        "flash_attn": active_rt_cfg["flash_attn"],
    }

    runtime_params["per_model"] = {
        a["id"]: dict(default_ctx_size=min(4096 if ram_gb < 8 else 32768,
                                          (addon_cfg if a["id"] in addon_35b_ids else profile_cfg)["default_ctx_size"]),
                      kv_cache_quant="q4_0" if a["id"] in addon_35b_ids else "q8_0",
                      carry_only=a.get("host_compatibility") == "carry_only_unverified_on_host")
        for a in planned_assets if a["category"] == "model" and "mmproj" not in a["id"]
    }
    model_share_usable_pct = round((model_runtime_installed / space["usable_bytes"]) * 100.0, 2)
    model_share_payload_pct = round(
        (model_runtime_installed / total_assets_installed) * 100.0, 2
    ) if total_assets_installed else 0.0
    knowledge_share_payload_pct = round(
        (knowledge_installed / total_assets_installed) * 100.0, 2
    ) if total_assets_installed else 0.0

    # Default grid: 2,700 standard 32-256 GB plans, 12 emergency 4 GB plans
    # (five hosts + 1.7B), and 12 seed-only 1 GB plans. Check raw bytes after
    # acquisition modes are assigned. Explicit 35B has a separate ceiling.
    free_after_plan_bytes = space["usable_bytes"] - total_installed - space["parity_reserve_bytes"]
    direct_installed = sum(a["installed_bytes"] for a in downloadable_items)
    if free_after_plan_bytes < 0 or (disk_gb == 1 and planned_assets):
        raise ValueError("Disk budget exceeded or nonempty seed-only payload")
    if disk_gb == 4 and 2 * model_runtime_installed > space["usable_bytes"]:
        raise ValueError("Emergency model and runtime exceed 50% of usable space")
    if enforce_payload_cap and 4 * model_runtime_installed > min(
            space["usable_bytes"], total_assets_installed, direct_installed):
        raise ValueError("Standard model and runtime exceed a 25% ceiling")
    tier_a_count = sum(1 for a in planned_assets if a["redistribution_tier"] == "tier_a_redistributable")
    tier_b_count = sum(1 for a in planned_assets if a["redistribution_tier"] == "tier_b_manifest_only")

    plan_filename = f"ke-v03-plan-{disk_gb}gb.json"
    builder_cmd = _script_relpath("ke_builder.py")
    region_map_cmd = _script_relpath("prepare-region-map.py")
    rec_mz = region_info["recommended_maxzoom"]

    region_args = ["--region", region_info["input"]]
    map_args = ["--region", region_info["province_slug"]]
    if region_info["custom_bbox"]:
        bbox_arg = "--bbox=" + ",".join(map(str, region_info["bbox"]))
        region_args.append(bbox_arg)
        map_args = [bbox_arg, "--name", region_info["display_name"], "--id", region_info["province_slug"]]
    base = ["python", "-B", builder_cmd]
    map_argv = ["python", "-B", region_map_cmd, *map_args, "--maxzoom", str(rec_mz),
                "--output-dir", "region-map"]
    lan_args = ["--lan-mirror", lan_mirror] if lan_mirror else []
    metadata_limits = {"meta4_sha256": ke_mirrors.MAX_META4_BYTES + 1,
                       "remote_md5_and_size": ke_mirrors.MAX_MD5_BYTES + 1}
    fetch_budget = pool_download_bytes + sum(metadata_limits.get(a["verification"]["type"], 0)
                                             for a in downloadable_items)
    osm_args = ["--include-national-osm"] if include_national_osm else []
    commands = [
        ("Audit licenses offline", base + ["audit-license", "--json"]),
        ("Save this plan", base + ["plan", "--disk-gb", str(disk_gb), "--ram-gb", str(ram_gb),
         "--vram-gb", str(vram_gb), *region_args, "--mirror-preset", mirror_preset, "--tier", tier,
         *(["--include-addon-35b"] if include_addon_35b else []), *osm_args, *lan_args, "--json", "--out", plan_filename]),
    ]
    if downloadable_items:
        commands.append(("Verify downloads and retain the pool index SHA-256 separately",
                         base + ["fetch", "--plan", plan_filename, "--pool", "pool",
                                 "--mirror-preset", mirror_preset, *osm_args, *lan_args,
                                 "--max-bytes", str(fetch_budget), "--json"]))
    map_required = any(a["acquisition_mode"] == "protomaps_builds_metadata" for a in planned_assets)
    if map_required:
        commands.extend([("Estimate only", map_argv + ["--dry-run"]),
                         ("Produce map after authorization and retain the receipt digest", map_argv)])
    commands.append(("Assemble and verify", base + ["assemble", "--plan", plan_filename, "--pool", "pool",
                     *(["--pool-index-sha256", "<POOL_SHA256>"] if downloadable_items else []),
                     "--host-dir", "host", "--launcher-sha256", "<LAUNCHER_SHA256>",
                     *(["--map-dir", "region-map", "--map-sha256", "<MAP_SHA256>"] if map_required else []),
                     "--out", "release", "--verify"]))
    steps = [dict(step=i, title=title, argv=cmd, command=shlex.join(cmd),
                  powershell="& " + " ".join("'" + arg.replace("'", "''") + "'" for arg in cmd))
             for i, (title, cmd) in enumerate(commands, 1)]
    region_map_dry_run = shlex.join(map_argv + ["--dry-run"])
    assemble_cmd = steps[-1]["command"]

    result: dict[str, Any] = {
        "schema": 2,
        "ke_version": manifest["version"],
        "profile": profile_name,
        "inputs": {
            "disk_gb": disk_gb,
            "ram_gb": ram_gb,
            "vram_gb": vram_gb,
            "region": region_info,
            "mirror_preset": mirror_preset,
            "tier": tier,
            "include_addon_35b": include_addon_35b,
            "include_national_osm": include_national_osm,
            "addon_35b_selected": addon_35b_selected,
            "addon_35b_status": addon_35b_status,
            "lan_mirror": lan_mirror,
        },
        "runtime_config": runtime_params,
        "layer0_companions": [*LAYER0_COMPANION_FILES, *NOTICE_FILES, "find.html"],
        "runtime_entrypoints": {
            "region_map_dry_run": region_map_dry_run,
            "region_map_argv": map_argv,
            "region_map_required": map_required,
            "assemble_command": assemble_cmd,
            "lan_readonly_command": "ke-web.exe --root <RELEASE_DIR> --lan-readonly",
            "ask_path": "/ask/",
            "lan_qr_path": "/lan/",
            "maps_path": "/maps/",
        },
        "capacity": {
            "nominal_gb": disk_gb,
            "nominal_bytes": space["nominal_bytes"],
            "usable_bytes": space["usable_bytes"],
            "usable_gib": round(space["usable_bytes"] / GIB, 2),
            "parity_reserve_bytes": space["parity_reserve_bytes"],
            "parity_reserve_gib": round(space["parity_reserve_bytes"] / GIB, 2),
            "layer0_bytes": space["layer0_bytes"],
            "host_fixed_bytes": space["host_fixed_bytes"],
            "repository_limit_bytes": REPOSITORY_LIMIT,
            "launcher_limit_bytes": LAUNCHER_LIMIT,
            "host_generated_limit_bytes": HOST_GENERATED_LIMIT,
            "metadata_limit_bytes": METADATA_LIMIT,
            "overhead_bytes": space["overhead_bytes"],
            "planned_total_bytes": total_installed,
            "model_and_runtime_bytes": model_runtime_installed,
            "model_and_runtime_gib": round(model_runtime_installed / GIB, 2),
            "knowledge_and_maps_bytes": knowledge_installed,
            "knowledge_and_maps_gib": round(knowledge_installed / GIB, 2),
            "total_installed_bytes": total_installed,
            "total_installed_gib": round(total_installed / GIB, 2),
            "free_headroom_bytes": free_after_plan_bytes,
            "free_headroom_gib": round(free_after_plan_bytes / GIB, 2),
            "model_share_of_usable_pct": model_share_usable_pct,
            "model_share_of_payload_pct": model_share_payload_pct,
            "knowledge_share_of_payload_pct": knowledge_share_payload_pct,
            "max_model_ratio_limit_pct": round(effective_max_ratio * 100.0, 2),
        },
        "maker_storage": {
            "pool_download_bytes": pool_download_bytes,
            "fetch_budget_bytes": fetch_budget,
            "same_volume_peak_bytes": maker_peak_hardlink_bytes,
            "copy_peak_bytes": maker_peak_copy_bytes,
            "pool_download_gib": round(pool_download_bytes / GIB, 2),
            "archive_unpacked_bytes": archive_unpacked_bytes,
            "archive_unpacked_gib": round(archive_unpacked_bytes / GIB, 2),
            "non_pool_installed_bytes": non_pool_installed_bytes,
            "map_and_verify_temp_bytes": map_and_verify_temp_bytes,
            "maker_peak_hardlink_bytes": maker_peak_hardlink_bytes,
            "maker_peak_hardlink_gib": round(maker_peak_hardlink_bytes / GIB, 2),
            "maker_peak_copy_bytes": maker_peak_copy_bytes,
            "maker_peak_copy_gib": round(maker_peak_copy_bytes / GIB, 2),
            "hardlink_saved_bytes": hardlink_saved_bytes,
            "hardlink_saved_gib": round(hardlink_saved_bytes / GIB, 2),
            "hardlink_assumptions": (
                "Same-volume hardlink savings apply only to regular non-archive assets (GGUF/ZIM/PDF/PBF) when "
                "pool_dir and out_dir are on the same filesystem volume and pool_dir is maintained read-only/immutable "
                "after verification. Compressed archives occupy BOTH pool (compressed) and release (full unpacked) space. "
                "If read-only pool immutability or same-volume placement cannot be guaranteed, budget maker_peak_copy_bytes."
            ),
        },
        "license_summary": {
            "layer_0_status": "open_redistributable",
            "tier_mode": tier,
            "tier_a_count": tier_a_count,
            "tier_b_count": tier_b_count,
            "direct_download_count": len(downloadable_items),
            "manual_or_range_count": len(manual_or_range_items),
        },
        "warnings": warnings,
        "assets": planned_assets,
        "steps": steps,
    }
    return result


def _read_plan_json(plan_path: Path) -> dict[str, Any]:
    """Read a plan JSON file cleanly across UTF-8, UTF-8-BOM, and Windows PowerShell 5.1 UTF-16LE/BE."""
    raw = checked(plan_path).read_bytes()
    encoding_note = "utf-8"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding_note = "utf-16"
        text = raw.decode("utf-16")
    elif raw.startswith(b"\xef\xbb\xbf"):
        encoding_note = "utf-8-sig"
        text = raw.decode("utf-8-sig")
    elif b"\x00" in raw[:64]:
        encoding_note = "utf-16-le" if raw[1:2] == b"\x00" else "utf-16-be"
        try:
            text = raw.decode(encoding_note)
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"Unable to decode plan file {plan_path} ({encoding_note}): {exc}. "
                "Please regenerate with `--json --out <plan.json>` instead of PowerShell `>` redirection."
            ) from exc
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"Plan file {plan_path} is not valid UTF-8: {exc}. "
                "On Windows PowerShell 5.1, please use `--json --out <plan.json>` instead of `>` redirection."
            ) from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Malformed plan JSON in {plan_path} (decoded as {encoding_note}): {exc}. "
            "If this file was created via PowerShell `>` redirection, regenerate with `--json --out <plan.json>`."
        ) from exc
    if not isinstance(data, dict):
        raise ValueError(f"Unrecognized v0.3 plan file (expected JSON object): {plan_path}")
    return data


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    checked(target).parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".ke-asm-", suffix=".tmp", delete=False) as fh:
            tmp = Path(fh.name)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(target)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink(missing_ok=True)


def _canonical_plan(inputs, manifest_path=None):
    region = inputs["region"]
    bbox = ",".join(map(str, region["bbox"])) if region["custom_bbox"] else None
    return build_plan(**{k: inputs[k] for k in ("disk_gb", "ram_gb", "vram_gb", "tier", "mirror_preset",
                                                 "include_addon_35b", "include_national_osm", "lan_mirror")},
                      region=region["input"], bbox=bbox, manifest_path=manifest_path)


def _trusted_plan(path, manifest_path=None):
    doc = _read_plan_json(path)
    try:
        plan = _canonical_plan(doc["inputs"], manifest_path)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Malformed or incomplete schema-2 plan") from exc
    for key in ("schema", "inputs", "profile", "ke_version", "assets", "runtime_config", "capacity"):
        if identity(doc.get(key)) != identity(plan[key]):
            raise ValueError(f"Plan differs from trusted manifest: {key}")
    return plan


def _pool_index(pool, manifest, pin):
    path = checked(pool / "pool-index.json")
    if not path.exists() and not pin:
        return {}
    raw = path.read_bytes()
    if pin and hashlib.sha256(raw).hexdigest() != pin:
        raise ke_mirrors.IntegrityError("Pool receipt digest mismatch")
    doc = json.loads(raw)
    if not isinstance(doc, dict) or doc.get("schema") != 2 or not isinstance(doc.get("assets"), dict):
        raise ValueError("Invalid pool index")
    catalog = {x["id"]: x for x in manifest["assets"]}
    digest = identity(manifest)
    for aid, row in doc["assets"].items():
        item = catalog.get(aid)
        if item is None and aid.startswith("maps-osm-fr-"):
            slug = aid.removeprefix("maps-osm-fr-")
            template = catalog["maps-osm-fr-china-province-template"]
            if slug in template["province_estimated_bytes"]:
                item = _instantiate_asset(template, dict(province_slug=slug, province_label=slug))
        if not item:
            raise ValueError(f"Unknown receipt asset {aid}")
        if item["verification"]["type"] == "remote_md5_and_size" and not pin:
            raise ValueError("Rolling snapshot requires an independently retained --pool-index-sha256")
        ke_mirrors.verify_receipt(pool, item, row, digest)
    return doc["assets"]


def run_fetch(
    *,
    plan_path: Path,
    pool_dir: Path,
    max_bytes: int | None = None,
    only_ids: list[str] | None = None,
    include_national_osm: bool = False,
    mirror_preset: str | None = None,
    lan_mirror: str | None = None,
    manifest_path: Path | None = None,
    opener=None, pool_index_sha256=None,
) -> dict[str, Any]:
    """Fetch planned assets into pool_dir with idempotent resume, mirror failover, and hash lock."""
    ke_mirrors.require_internal_transport(opener)
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("An approved positive --max-bytes budget is required")
    plan = _trusted_plan(plan_path, manifest_path)
    manifest = load_manifest(manifest_path)
    blocked = _blocked_policy(manifest)
    _profile_policy(manifest)
    manifest_digest = identity(manifest)
    preset = mirror_preset or plan.get("inputs", {}).get("mirror_preset", "cn")
    lan = lan_mirror if lan_mirror is not None else plan.get("inputs", {}).get("lan_mirror")

    ke_mirrors.validate_mirror_prefix(lan, blocked)
    selected_assets = plan["assets"]
    if only_ids:
        wanted = set(only_ids)
        known = {a["id"] for a in selected_assets}
        unknown = wanted - known
        if unknown:
            raise ValueError(f"Unknown asset id(s) not present in plan: {', '.join(sorted(unknown))}")
        selected_assets = [a for a in selected_assets if a["id"] in wanted]

    if any(a["id"] == NATIONAL_OSM for a in selected_assets) and include_national_osm is not True:
        raise ValueError("Fetching nationwide China OSM requires --include-national-osm")
    pool_dir = checked(pool_dir)
    entries = _pool_index(pool_dir, manifest, pool_index_sha256)
    index_path = pool_dir / "pool-index.json"
    pool_dir.mkdir(parents=True, exist_ok=True)
    remaining_budget = max_bytes
    total_fetched = 0
    results = []
    skipped = []

    for asset in selected_assets:
        mode = asset["acquisition_mode"]
        if mode in {"manual_portal_only", "protomaps_builds_metadata"}:
            skipped.append({"id": asset["id"], "reason": mode, "verification": asset.get("verification")})
            continue
        # A private prefix is never a public manifest mirror, including when overridden at fetch.
        public = [m for m in asset["mirrors"] if m["name"] != "lan"]
        if mode != "direct_download":
            raise ValueError(f"Unknown acquisition mode: {mode}")
        if remaining_budget <= 0:
            raise ke_mirrors.BudgetExceededError("Approved fetch budget exhausted")
        res = ke_mirrors.fetch_asset(
            dict(asset, mirrors=public),
            pool_dir,
            mirror_preset=preset,
            lan_mirror=lan,
            max_bytes=remaining_budget,
            blocked_sources=blocked,
        )
        row = ke_mirrors.receipt(asset, res, manifest_digest, pool_dir)
        ke_mirrors.verify_receipt(pool_dir, asset, row, manifest_digest)
        entries[asset["id"]] = row
        total_fetched += res.fetched_bytes
        remaining_budget -= res.fetched_bytes
        results.append(
            {
                "id": res.asset_id,
                "pool_path": str(res.pool_path),
                "cache_hit": res.cache_hit,
                "verification_source": res.verification_source,
                "pieces_verified": res.pieces_verified,
                "fetched_bytes": res.fetched_bytes,
                "total_bytes": res.total_bytes,
                "algorithm": res.algorithm,
                "digest": res.digest,
                "mirror_used": res.mirror_used,
                "attempts": [asdict(a) for a in res.attempts],
            }
        )

    index_bytes = (json.dumps(dict(schema=2, assets=entries), sort_keys=True, indent=2) + "\n").encode()
    _atomic_write_bytes(index_path, index_bytes)
    return {
        "schema": 2,
        "ok": True,
        "pool_dir": str(pool_dir),
        "mirror_preset": preset,
        "fetched_count": len(results),
        "cache_hits": sum(1 for r in results if r["cache_hit"]),
        "total_fetched_bytes": total_fetched,
        "pool_index_sha256": hashlib.sha256(index_bytes).hexdigest(),
        "skipped_non_direct": skipped,
        "results": results,
    }


class _LocalLinkExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for attr_name, attr_val in attrs:
            if attr_name in {"href", "src"} and attr_val:
                self.links.append(attr_val.strip())


def verify_html_links(root_dir: Path) -> list[dict[str, str]]:
    """Verify every local relative href/src across all HTML files in root_dir resolves to an existing file."""
    root = checked(root_dir)
    broken: list[dict[str, str]] = []
    for html_file in sorted(root.rglob("*.html")):
        if not html_file.is_file():
            continue
        parser = _LocalLinkExtractor()
        parser.feed(html_file.read_text(encoding="utf-8", errors="replace"))
        rel_src = html_file.relative_to(root).as_posix()
        for raw_link in parser.links:
            if not raw_link or raw_link.startswith(("#", "http://", "https://", "mailto:", "tel:", "javascript:", "data:")):
                continue
            target_part = raw_link.split("#", 1)[0].split("?", 1)[0].strip()
            if not target_part:
                continue
            if target_part in ("/", "/ask/", "/lan/"):
                continue  # KeWeb routes
            resolved = Path(os.path.abspath(html_file.parent / target_part))
            if target_part.endswith("/"):
                resolved /= "index.html"
            try:
                resolved.relative_to(root)
            except ValueError:
                broken.append({"source": rel_src, "link": raw_link, "reason": "escapes_root"})
                continue
            if not checked(resolved).is_file():
                broken.append({"source": rel_src, "link": raw_link, "reason": "missing_target"})
    return broken


def _generate_companion_find_html(out_dir: Path, repo_root: Path) -> bytes:
    search = _producer("ke_search.py")
    rendered = search.render(out_dir)
    if not all(s in rendered for s in ('id="tier-a-alert"', "<script>", "script-src \'sha256-")):
        raise ValueError("Incomplete offline search")
    return rendered.encode("utf-8")


def _producer(name):
    path = checked(HERE / name)
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _walk(root):
    """Do not traverse a reparse point, including an unregistered directory."""
    stack = [root]
    while stack:
        for child in checked(stack.pop()).iterdir():
            checked(child)
            if child.is_dir():
                stack.append(child)
            elif child.is_file():
                yield child.relative_to(root).as_posix(), child
            else:
                raise ValueError(f"Unsupported entry: {child}")


def _empty(out, *sources):
    out = checked(out)
    if not out.name or out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("Choose a fresh empty output directory")
    for src in sources:
        if src and (checked(src).is_relative_to(out) or out.is_relative_to(checked(src))):
            raise ValueError("Output and inputs overlap")
    return out


def _check_files(root, expected):
    actual = dict(_walk(root))
    if actual.keys() != set(expected):
        raise ke_mirrors.IntegrityError(f"Unexpected or missing files: {sorted(actual.keys() ^ set(expected))[:5]}")
    return sum(p.stat().st_size for p in actual.values())


class _Targets:
    def __init__(self):
        self.files = set()
        self.directories = set()

    def add(self, name, kind="file"):
        rel = safe(name, kind)
        key = rel.as_posix().casefold()
        parents = {p.as_posix().casefold() for p in rel.parents if p.name}
        if (rel.parts[0].casefold() in {"user", "logs", "work", ".ke", ".git", "user-data"}
                or key in self.files or self.files & parents or kind == "file" and key in self.directories):
            raise ValueError(f"Conflicting or protected release target: {name}")
        self.directories.update(parents)
        (self.files if kind == "file" else self.directories).add(key)
        return rel


MAP_INDEX = "resources/maps/index.html"
NO_MAP_PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self'; base-uri 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>未安装地区地图 · 智识火种 KE</title>
<link rel="stylesheet" href="../vendor/ke-home.css">
</head>
<body><main>
<nav><a href="../index.html">返回资料首页</a> · <a href="../../guide.html">使用指南</a></nav>
<h1>当前容量档位未包含地区地图</h1>
<p>本盘不能显示离线地图。需要地图时，请选用含地区地图的方案，另行制作并验收。</p>
</main></body></html>
""".encode("utf-8")

UI_FILES = (
    "guide.html", "resources/index.html", "resources/vendor/ke-home.css", "resources/vendor/ke-home.js",
    MAP_INDEX, "resources/maps/map-ui.css", "resources/maps/map-ui.js",
    "resources/coding/index.html", "resources/coding/coding.css", "resources/coding/coding.js",
    "resources/ocr/index.html", "resources/ocr/app.js", "resources/ocr/styles.css",
    "resources/ocr/recognition.html", "resources/ocr/recognition.js", "resources/ocr/licenses/UPSTREAM_INPUTS.json",
)
MAP_POINTER = "resources/maps/region-manifest.json"
MAP_RECEIPTS = ("resources/maps/manifest.json", "build-records/map-receipt.json")
SYSTEM_FILES = ("find.html", "SHA256SUMS", "release-manifest.json", *MAP_RECEIPTS, "Start-KE.exe")
TRANSFER_FIELDS = ("hardlink_count", "copy_count", "extracted_file_count", "hardlink_saved_bytes")
RELEASE_FIELDS_V2 = frozenset({
    "schema", "ke_version", "profile", "plan_inputs", "runtime_config", "direct_complete",
    "host_missing", "core_missing", "map_status", "map_sha256", "missing_assets",
    "manual_or_range_pending", "assembled_assets", "hardlink_summary", "sha256sums_sha256",
    "total_files", "total_bytes", "files", "distribution_status", "complete",
})


def _host_specs():
    specs = json.loads(checked(detect_base_dir() / "config/components.json").read_bytes())["components"]
    selected = {s["id"]: s for s in specs if s["id"] in HOST_KEYS}
    totals = {key: sum(pair[0] for name, pair in spec["fixed"].items()
                       if name not in spec.get("preview", ())) for key, spec in selected.items()}
    if totals != HOST_FIXED:
        raise ke_mirrors.IntegrityError("Host component sizes differ from the reviewed budget")
    return selected


def _host_inventory(plan, rows):
    """Derive missing components from their complete on-disk inventories."""
    remaining = set(HOST_KEYS)
    bound = set()
    generated = 0
    if not _is_standalone_seed_layout():
        components = _producer("ke_components.py")
        for key, spec in _host_specs().items():
            fixed = {components._target(key, n): pair for n, pair in spec["fixed"].items()
                     if n not in spec.get("preview", ())}
            dynamic = {spec["receipt_target"], *(components._target(key, n) for n in spec["generated"])}
            # ke_components._kiwix adds checkout recipes to its receipt.
            # Glyph batches optionally include historical review and prior BMP evidence.
            dynamic.update("build-scripts/" + n for n in spec.get("repo", ()))
            history = {components._target(key, n): pair for n, pair in spec.get("historical_browser", {}).items()}
            if history.keys() & rows.keys():
                fixed.update(history)
            previous = "resources/glyphs/batches/nonbmp-181248-181503/previous-glyph-manifest.json"
            if key == "glyphs" and previous in rows:
                dynamic.add(previous)
            group = fixed.keys() | dynamic
            if not group.intersection(rows):
                continue
            if not group <= rows.keys():
                raise ke_mirrors.IntegrityError(f"Incomplete host inventory: {key}")
            for name, expected in fixed.items():
                if [rows[name]["bytes"], rows[name]["sha256"]] != expected:
                    raise ke_mirrors.IntegrityError(f"Changed fixed host file: {name}")
            for name in spec.get("repo", ()):
                path = checked(detect_base_dir() / safe(name))
                if rows["build-scripts/" + name]["sha256"] != ke_mirrors.hash_file(path):
                    raise ke_mirrors.IntegrityError(f"Changed Kiwix recipe: {name}")
            generated += sum(rows[n]["bytes"] for n in group) - HOST_FIXED[key]
            remaining.remove(key)
            bound.update(group)
    if "Start-KE.exe" not in rows:
        remaining.add("Start-KE.exe")
    else:
        bound.add("Start-KE.exe")
        if rows["Start-KE.exe"]["bytes"] > LAUNCHER_LIMIT:
            raise ke_mirrors.IntegrityError("Launcher exceeds its reserved budget")
    if generated > HOST_GENERATED_LIMIT or bound != {k for k, r in rows.items() if r["source_asset_id"] == "host"}:
        raise ke_mirrors.IntegrityError("Unexpected or oversized host files")
    return _host_gaps(plan, remaining), bound


def _host_gaps(plan, missing):
    gaps = sorted(missing)
    if {a["id"] for a in plan["assets"]} & CUDA_PAIR == {"llama-cpp-b13267-win-cuda-x64"}:
        gaps.append("cudart-12.4-win-x64 (system dependency unverified)")
    return gaps


def _host_inputs(root, work, launcher_sha256):
    """Use the pinned component producers, without pulling in the legacy ZIM or Zhejiang snapshot."""
    if work is None:
        return {}, sorted(HOST_KEYS | {"Start-KE.exe"})
    work = checked(work)
    launcher = checked(root / "package/Start-KE.exe")
    if not launcher_sha256 or ke_mirrors.hash_file(launcher) != launcher_sha256:
        raise ValueError("Supply the independent Start-KE.exe --launcher-sha256")
    _check_exe(launcher)
    if _is_standalone_seed_layout():
        raise ValueError("Run full host assembly from the reviewed checkout")
    components = _producer("ke_components.py")
    catalog = components.checks.read_catalog()
    specs = _host_specs()
    files = {"Start-KE.exe": (launcher, launcher_sha256)}
    pending = set(HOST_KEYS)
    for key, spec in specs.items():
        folder = checked(work / safe(spec["source"]))
        if not checked(folder / safe(spec["receipt"])).is_file():
            continue
        for name in [*spec["fixed"], *spec["generated"]]:
            checked(folder / safe(name))
        for row in components._expand(work, spec, catalog[key]):
            if row["target"] in files or not row["source"]:
                raise ValueError("Missing or duplicate host member")
            files[row["target"]] = (checked(row["source"]), row["sha256"])
        pending.remove(key)
    fixed_bytes = sum(HOST_FIXED[k] for k in HOST_KEYS - pending)
    total = sum(src.stat().st_size for rel, (src, _) in files.items() if rel != "Start-KE.exe")
    if launcher.stat().st_size > LAUNCHER_LIMIT or total > fixed_bytes + HOST_GENERATED_LIMIT:
        raise ValueError("Host output exceeds its planned allowance")
    return files, sorted(pending)


def _check_exe(path):
    """Check the same PE32+ fixed fields and section extents as WindowsLauncher."""
    invalid = ValueError(f"Invalid executable header: {path.name}")
    with checked(path).open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(0)
        dos = stream.read(64)
        pe = int.from_bytes(dos[0x3C:0x40], "little")
        if len(dos) != 64 or not dos.startswith(b"MZ") or not 64 <= pe <= size - 24:
            raise invalid
        stream.seek(pe)
        coff = stream.read(24)
        if len(coff) != 24 or coff[:4] != b"PE\0\0":
            raise invalid
        machine, sections, optional_size = struct.unpack_from("<HH12xH", coff, 4)
        table = pe + 24 + optional_size
        table_end = table + sections * 40
        if machine not in (0x8664, 0xAA64) or not sections or optional_size < 112 or table_end > size:
            raise invalid
        fixed = stream.read(112)
        if len(fixed) != 112 or fixed[:2] != b"\x0b\x02":
            raise invalid
        section_align, file_align, headers, directories = struct.unpack_from("<II20xI44xI", fixed, 32)
        if (file_align < 512 or file_align & (file_align - 1) or section_align < file_align
                or not table_end <= headers <= size
                or directories > 16 or 112 + directories * 8 > optional_size):
            raise invalid
        stream.seek(table)
        for _ in range(sections):
            entry = stream.read(40)
            if len(entry) != 40:
                raise invalid
            raw_size, raw_offset = struct.unpack_from("<II", entry, 16)
            if raw_size and raw_offset + raw_size > size:
                raise invalid


def _map_receipt(root, digest):
    pointer = json.loads(checked(root / MAP_POINTER).read_bytes())
    return _json_bytes(dict(manifest="region-manifest.json", sha256=digest, attribution=pointer["attribution"]))


def _map_files(folder, pin, plan):
    """The public production manifest is the signed-off receipt. Never copy private audit logs."""
    pointer = checked(folder / "region-manifest.json")
    if not pin or ke_mirrors.hash_file(pointer) != pin:
        raise ke_mirrors.IntegrityError("Supply the trusted production region-manifest.json --map-sha256")
    region = plan["inputs"]["region"]
    maps = _producer("prepare-region-map.py")
    try:
        doc = maps.verify_staged_bundle(folder, region["province_slug"], True)
    except (KeyError, TypeError, RuntimeError) as exc:
        raise ke_mirrors.IntegrityError("Invalid map batch") from exc
    if (doc["bbox"] != region["bbox"] or doc["zooms"] != [0, region["recommended_maxzoom"]]
            or doc.get("epsg") != "EPSG:4326" or "ODbL" not in doc.get("attribution", "")
            or "OpenStreetMap" not in doc["attribution"]):
        raise ValueError("Map geometry, zoom or attribution differs from the production plan")
    if (region["province_slug"] == "zhejiang" and
            doc["delivery_unit"]["boundary"]["sha256"] != maps.ZHEJIANG_SHA):
        raise ValueError("Missing frozen Zhejiang boundary")
    return {MAP_POINTER: (pointer, pin), **{
        "resources/maps/" + item["file"]: (checked(folder / safe(item["file"])), item["sha256"])
        for item in doc["delivery_unit"].values()}}


def _zip_members(src, asset):
    with zipfile.ZipFile(src) as archive:
        entries = []
        for info in archive.infolist():
            if (info.filename != info.orig_filename or stat.S_ISLNK(info.external_attr >> 16)
                    or info.external_attr & 0x400):
                raise ValueError("Unsafe ZIP entry")
            rel = safe(info.filename, "directory" if info.is_dir() else "file")
            if not info.is_dir():
                entries.append((rel, info))
        if not entries or sum(x.file_size for _, x in entries) != asset["installed_bytes"]:
            raise ValueError("Archive unpacked size differs from manifest")
        wrap = len({p.parts[0] for p, _ in entries}) == 1 and all(len(p.parts) > 1 for p, _ in entries)
        return {info: (Path(*rel.parts[1:]) if wrap else rel) for rel, info in entries}


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def _version(exe, archive_sha):
    _check_exe(exe)
    companions = []
    for name, path in _walk(exe.parent):
        if name.casefold().endswith(".exe") and name != "llama-server.exe":
            raise ke_mirrors.IntegrityError(f"Unexpected runtime executable: {name}")
        if name.casefold().endswith(".dll"):
            if safe(name).as_posix() != name or path.stat().st_size <= 0:
                raise ke_mirrors.IntegrityError("Invalid DLL companion")
            companions.append(dict(path=name, bytes=path.stat().st_size, sha256=ke_mirrors.hash_file(path)))
    if not companions:
        raise ke_mirrors.IntegrityError("Missing llama.cpp DLLs")
    return dict(schema=1, runtime="llama.cpp", build=13267, bytes=exe.stat().st_size,
                sha256=ke_mirrors.hash_file(exe), archive_sha256=archive_sha,
                companion_files=sorted(companions, key=lambda r: r["path"]))


def _runtime_target(aid, target, rel):
    # The launcher rejects any executable other than the server. Preserve
    # auxiliary programs separately, without changing archive byte accounting.
    if rel.suffix.casefold() == ".exe" and rel.as_posix() != "llama-server.exe":
        return Path("tools") / aid / rel
    return target / rel


def _direct_source(asset, pool, index):
    if asset["verification"]["type"] == "remote_md5_and_size":
        row = index.get(asset["id"])
        if not row:
            return None
        return checked(pool / row["pool_file"]), row["sha256"]
    spec, _ = ke_mirrors.resolve_verification(asset, allow_remote_metadata=False)
    path = checked(pool / ke_mirrors.pool_filename(spec.algorithm, spec.digest))
    if not path.exists():
        return None
    ke_mirrors.verify_file_integrity(path, spec)
    return path, asset["sha256"] or ke_mirrors.hash_file(path)


def assemble_release(*, plan_path, pool_dir, out_dir, repo_root=None, verify=False, allow_partial=False,
                     pool_index_sha256=None, map_dir=None, map_sha256=None, host_dir=None, launcher_sha256=None):
    plan = _trusted_plan(plan_path)
    root = checked(repo_root or detect_base_dir())
    pool = checked(pool_dir)
    out = _empty(out_dir, pool, host_dir, map_dir, root / "package", root / "core", root / "config")
    index = _pool_index(pool, _load_manifest_cached(), pool_index_sha256)
    names = _Targets()
    for rel in (*LAYER0_COMPANION_FILES, *SYSTEM_FILES, *UI_FILES, *NOTICE_FILES):
        names.add(rel)
    direct, pending, missing, archives, versions = {}, [], [], {}, {}
    map_required = False
    for asset in plan["assets"]:
        aid = asset["id"]
        target = names.add(asset["target_path"], asset["target_kind"])
        mode = asset["acquisition_mode"]
        if mode == "manual_portal_only":
            pending.append(aid)
        elif mode == "protomaps_builds_metadata":
            map_required = True
        elif mode == "direct_download":
            src = _direct_source(asset, pool, index)
            if not src:
                missing.append(aid)
                continue
            if src[0].stat().st_size > asset["size_bytes"]:
                raise ke_mirrors.IntegrityError(f"{aid} exceeds the planned size, review the snapshot")
            direct[aid] = (asset, *src)
            if asset["is_archive"]:
                archives[aid] = {info: names.add(_runtime_target(aid, target, rel).as_posix())
                                 for info, rel in _zip_members(src[0], asset).items()}
                if aid.startswith("llama-cpp-"):
                    if target / "llama-server.exe" not in archives[aid].values():
                        raise ValueError("Missing llama-server.exe in runtime archive")
                    versions[aid] = names.add((target / "runtime-version.json").as_posix())
        else:
            raise ValueError(f"Unknown acquisition mode: {mode}")
    if missing and not allow_partial:
        raise FileNotFoundError(f"Missing {len(missing)} direct assets or trusted receipts: {missing}")

    sources = {}
    gaps = []
    for rel in (*LAYER0_COMPANION_FILES, *NOTICE_FILES):
        src = checked(root / rel)
        if not src.is_file():
            raise FileNotFoundError(f"Required Layer 0: {rel}")
        sources[rel] = (src, ke_mirrors.hash_file(src))
    for rel in UI_FILES:
        src = checked(root / "package" / rel)
        if src.is_file():
            sources[rel] = (src, ke_mirrors.hash_file(src))
        else:
            gaps.append(rel)
    manuals = checked(root / "package/resources/manuals")
    if manuals.is_dir():
        originals = dict(_walk(manuals))
        catalog = _producer("ke_search.py")._verified_catalog(manuals)
        if sum(item["status"] == "available" for item in catalog["items"]) != 9:
            raise ValueError("Full release needs nine reviewed originals")
        for name, path in originals.items():
            rel = "resources/manuals/" + name
            names.add(rel)
            sources[rel] = (path, ke_mirrors.hash_file(path))
    else:
        gaps.append("resources/manuals (9 originals including cdc-140835.pdf)")
    if sources["LICENSE"][1] != LICENSE_SHA256 or sources["THIRD-PARTY.md"][1] != THIRD_PARTY_SHA256:
        raise ke_mirrors.IntegrityError("Release notices differ from reviewed sources")
    if sum(path.stat().st_size for path, _ in sources.values()) > REPOSITORY_LIMIT:
        raise ValueError("Repository inputs exceed the planned allowance")
    if gaps and not allow_partial:
        raise FileNotFoundError(f"Missing mandatory repository inputs: {gaps}")
    host, host_missing = _host_inputs(root, host_dir, launcher_sha256)
    for rel, source in host.items():
        if rel != "Start-KE.exe":
            names.add(rel)
        sources[rel] = source
    host_missing = _host_gaps(plan, host_missing)
    map_status = "pending" if map_required else "not_required"
    if map_dir is not None:
        if not map_required:
            raise ValueError("Map not selected by this plan")
        batch = _map_files(checked(map_dir), map_sha256, plan)
        budget = next(a["installed_bytes"] for a in plan["assets"] if a["target_path"] == MAP_POINTER)
        if sum(path.stat().st_size for path, _ in batch.values()) > budget:
            raise ValueError("Regional map batch exceeds its planned allowance")
        for rel, source in batch.items():
            if rel != MAP_POINTER:
                names.add(rel)
            sources[rel] = source
        map_status = "ready"
    elif map_sha256 is not None:
        raise ValueError("--map-sha256 requires --map-dir")
    elif map_required:
        pending.append("maps-protomaps-builds-metadata")

    # Every path, including ZIP members and generated files, is reserved before the first write.
    out.mkdir(parents=True, exist_ok=True)
    records = {}
    counts = dict.fromkeys(TRANSFER_FIELDS, 0)

    def record(rel, sha, owner):
        path = checked(out / rel)
        records[rel] = dict(path=rel, sha256=sha, bytes=path.stat().st_size, source_asset_id=owner)

    generated = 0

    def write(rel, data, owner="layer0"):
        nonlocal generated
        generated += len(data)
        if generated > METADATA_LIMIT:
            raise ValueError("Generated release metadata exceeds its allowance")
        dest = checked(out / rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as f:
            f.write(data)
        record(rel, hashlib.sha256(data).hexdigest(), owner)

    for rel, (src, sha) in sources.items():
        if rel == MAP_INDEX and not map_required:
            write(rel, NO_MAP_PAGE)
            continue
        dest = checked(out / rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with checked(src).open("rb") as f, dest.open("xb") as g:
            shutil.copyfileobj(f, g, MIB)
        record(rel, sha, "host" if rel in host else "repository_or_map")
    if map_status == "ready":
        # Mirror the map UI receipt for build diagnostics only.
        payload = _map_receipt(out, map_sha256)
        for name in MAP_RECEIPTS:
            write(name, payload)
    write("find.html", _generate_companion_find_html(out, root))
    for aid, (asset, src, sha) in direct.items():
        if aid in archives:
            with zipfile.ZipFile(checked(src)) as zf:
                for info, target in archives[aid].items():
                    dest = checked(out / target)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as f, dest.open("xb") as g:
                        shutil.copyfileobj(f, g, MIB)
                    record(target.as_posix(), ke_mirrors.hash_file(dest), aid)
                    counts["extracted_file_count"] += 1
        else:
            rel = asset["target_path"]
            placed = ke_mirrors.link_or_copy_from_pool(src, out / rel, expected_sha256=sha)
            if placed["mode"] == "hardlink":
                counts["hardlink_count"] += 1
                counts["hardlink_saved_bytes"] += src.stat().st_size
            else:
                counts["copy_count"] += 1
            record(rel, sha, aid)
            records[rel]["transfer_mode"] = placed["mode"]

    # CUDA's main archive and the cudart ZIP share one installation directory.
    for aid, receipt in versions.items():
        version = _version(out / receipt.parent / "llama-server.exe", direct[aid][2])
        write(receipt.as_posix(), _json_bytes(version), aid)
    files = [records[k] for k in sorted(records)]
    sums = _sums(files)
    report = dict(schema=2, ke_version=plan["ke_version"], profile=plan["profile"], plan_inputs=plan["inputs"],
                  runtime_config=plan["runtime_config"], direct_complete=not missing, host_missing=host_missing,
                  core_missing=gaps, map_status=map_status, map_sha256=map_sha256, missing_assets=missing,
                  manual_or_range_pending=pending, assembled_assets=sorted(direct), hardlink_summary=counts,
                  sha256sums_sha256=hashlib.sha256(sums).hexdigest(), total_files=len(files),
                  total_bytes=sum(x["bytes"] for x in files), files=files, distribution_status="distribution_blocked")
    report["complete"] = False
    candidate = _complete(report, plan)
    raw = _json_bytes(report)
    if generated + len(raw) + len(sums) > METADATA_LIMIT:
        raise ValueError("Release inventories exceed planned metadata allowance")
    if report["total_bytes"] + len(sums) + len(raw) > plan["capacity"]["planned_total_bytes"]:
        raise ke_mirrors.IntegrityError("Release exceeds planned size")
    # A failed or interrupted verification must not publish a complete release.
    manifest = "release-manifest.json"
    for name, payload in (("SHA256SUMS", sums), (manifest, raw)):
        with checked(out / name).open("xb") as stream:
            stream.write(payload)
    pin = hashlib.sha256(raw).hexdigest()
    _check_files(out, set(records) | {"SHA256SUMS", manifest})
    verification = None
    if verify or candidate:
        verification = verify_assembled_release(out, release_manifest_sha256=pin, _preflight=candidate)
    if candidate:
        if not verification["ok"] or not verification["complete"] or verification["broken_html_links"]:
            raise ke_mirrors.IntegrityError("Release did not pass final verification")
        target = checked(out / manifest)
        if target.read_bytes() != raw:
            raise ke_mirrors.IntegrityError("Release manifest changed during verification")
        report["complete"] = True
        raw = _json_bytes(report)
        _atomic_write_bytes(target, raw)
        pin = hashlib.sha256(raw).hexdigest()
        if ke_mirrors.hash_file(target) != pin:
            raise ke_mirrors.IntegrityError("Failed to publish verified release manifest")
    return dict(report, ok=report["complete"] or allow_partial, out_dir=str(out), verification=verification,
                release_manifest_sha256=pin, installed_bytes=report["total_bytes"] + len(sums) + len(raw),
                assembled_asset_count=len(direct), missing_asset_count=len(missing),
                manual_or_range_pending_count=len(pending))


def _sums(files):
    return "".join(f"{r['sha256']}  {r['path']}\n" for r in files).encode()


def _complete(report, plan):
    if (not plan["assets"] or report["missing_assets"] or report["host_missing"] or report["core_missing"]
            or report["manual_or_range_pending"] or not report["direct_complete"]):
        return False
    assets = {a["id"]: a for a in plan["assets"] if a["acquisition_mode"] == "direct_download"}
    if set(CUDA_PAIR) & assets.keys() and not CUDA_PAIR <= assets.keys():
        # No proof of a system CUDA installation on a portable target.
        return False
    if any(a["acquisition_mode"] == "manual_portal_only" for a in plan["assets"]):
        return False
    if plan["runtime_entrypoints"]["region_map_required"] and report["map_status"] != "ready":
        return False
    paths = {f["path"] for f in report["files"]}
    required = {*UI_FILES, *LAYER0_COMPANION_FILES, *NOTICE_FILES, "find.html", "Start-KE.exe",
                "resources/manuals/index.html", "resources/manuals/catalog.json",
                "runtimes/windows-x64-ke-web/ke-web.exe", "runtimes/windows-x64-kiwix/kiwix-serve.exe"}
    required.update("resources/manuals/" + r["path"] for r in _producer("ke_search.py").load_tier_a_rules()["approved_originals"])
    if _is_standalone_seed_layout():
        return False
    gaps, _ = _host_inventory(plan, {row["path"]: row for row in report["files"]})
    if gaps:
        return False
    if not required <= paths or set(report["assembled_assets"]) != assets.keys():
        return False
    sizes = {aid: 0 for aid in assets}
    for row in report["files"]:
        aid = row["source_asset_id"]
        if aid in assets and not row["path"].endswith("/runtime-version.json"):
            sizes[aid] += row["bytes"]
    models = sum(size for key, size in sizes.items() if assets[key]["category"] in {"runtime", "model"})
    if plan["inputs"]["disk_gb"] >= 32 and not plan["inputs"]["addon_35b_selected"] and models * 4 > sum(sizes.values()):
        return False
    cap = plan["capacity"]
    actual = report["total_bytes"] + len(_sums(report["files"])) + len(_json_bytes(report))
    return actual <= cap["planned_total_bytes"] <= cap["usable_bytes"] - cap["parity_reserve_bytes"]


def verify_assembled_release(release_dir: Path, *, release_manifest_sha256=None,
                             pool_dir=None, pool_index_sha256=None, _preflight=False) -> dict[str, Any]:
    """Use an independently retained digest for outputs without a static file lock."""
    try:
        if _preflight and not release_manifest_sha256:
            raise ke_mirrors.IntegrityError("Pre-publication verification requires the candidate digest")
        return _verify_release(checked(release_dir), release_manifest_sha256, pool_dir, pool_index_sha256, _preflight)
    except ke_mirrors.IntegrityError:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ke_mirrors.MirrorError) as exc:
        raise ke_mirrors.IntegrityError(f"Invalid release: {exc}") from exc


def _verify_release(root, pin, pool_dir, pool_index_sha256, preflight=False):
    integrity = ke_mirrors.IntegrityError
    raw = checked(root / "release-manifest.json").read_bytes()
    if pin is not None and hashlib.sha256(raw).hexdigest() != pin:
        raise integrity("Release manifest differs from independently retained digest")
    doc = json.loads(raw)
    if type(doc) is not dict or doc.keys() != RELEASE_FIELDS_V2:
        raise integrity("Invalid release manifest fields")
    if (raw != _json_bytes(doc) or type(doc["schema"]) is not int or doc["schema"] != 2
            or doc["distribution_status"] != "distribution_blocked"):
        raise integrity("Invalid release schema, serialization or distribution status")
    # Check the container before truth tests or sorting. Exact IDs are recomputed from the plan below.
    declared_pending = doc["manual_or_range_pending"]
    if type(declared_pending) is not list or any(type(aid) is not str or not aid.strip() for aid in declared_pending):
        raise integrity("Invalid manual_or_range_pending list")
    counts = doc.get("hardlink_summary")
    if (type(counts) is not dict or counts.keys() != set(TRANSFER_FIELDS)
            or any(type(n) is not int or n < 0 for n in (*counts.values(), doc["total_files"], doc["total_bytes"]))):
        raise integrity("Invalid release totals or transfer statistics")
    plan = _canonical_plan(doc["plan_inputs"])
    files = doc["files"]
    rows = {r["path"]: r for r in files}
    if (len(rows) != len(files) or len(files) != doc["total_files"] or
            sum(r["bytes"] for r in files) != doc["total_bytes"] or
            doc["profile"] != plan["profile"] or doc["ke_version"] != plan["ke_version"] or
            identity(doc["plan_inputs"]) != identity(plan["inputs"]) or
            identity(doc["runtime_config"]) != identity(plan["runtime_config"])):
        raise integrity("Release inventory or runtime configuration differs")
    # Only ordinary direct downloads are placed from the pool. Derive this set
    # from the reviewed plan, never from source IDs asserted by the inventory.
    direct_targets = {a["target_path"] for a in plan["assets"]
                      if a["acquisition_mode"] == "direct_download" and not a["is_archive"]}
    fields = {"path", "bytes", "sha256", "source_asset_id"}
    direct_fields = fields | {"transfer_mode"}
    for name, row in rows.items():
        if name in direct_targets:
            if row.get("transfer_mode") not in ("hardlink", "copy"):
                raise integrity("Invalid direct asset transfer mode")
        elif "transfer_mode" in row:
            raise integrity("Unexpected transfer mode on non-direct file")
        if row.keys() != (direct_fields if name in direct_targets else fields):
            raise integrity(f"Invalid release file fields: {name}")
        owner = row["source_asset_id"]
        if type(owner) is not str or not owner:
            raise integrity(f"Invalid source_asset_id: {name}")
        # write() generates these. Copied companions and notices are checked
        # against their repository sources below, even in a partial release.
        if name in ("find.html", *MAP_RECEIPTS) and owner != "layer0":
            raise integrity(f"Invalid generated file source_asset_id: {name}")
    installed = _check_files(root, set(rows) | {"release-manifest.json", "SHA256SUMS"})
    sums = (root / "SHA256SUMS").read_bytes()
    if sums != _sums(files) or hashlib.sha256(sums).hexdigest() != doc["sha256sums_sha256"]:
        raise integrity("SHA256SUMS differs from release inventory")
    if installed != doc["total_bytes"] + len(raw) + len(sums) or installed > plan["capacity"]["planned_total_bytes"]:
        raise integrity("Incorrect or over-budget release size")
    for name, row in rows.items():
        path = checked(root / safe(name))
        if (type(row["bytes"]) is not int or path.stat().st_size != row["bytes"]
                or ke_mirrors.hash_file(path) != row["sha256"]):
            raise integrity(f"Release file differs: {name}")

    host_missing, bound = _host_inventory(plan, rows)
    if bound and not pin:
        raise integrity("Host outputs require a trusted release digest")
    if "Start-KE.exe" in bound:
        _check_exe(root / "Start-KE.exe")
    authority = detect_base_dir()
    for name, digest in zip(NOTICE_FILES, (LICENSE_SHA256, THIRD_PARTY_SHA256)):
        if rows[name]["sha256"] != digest or ke_mirrors.hash_file(checked(authority / name)) != digest:
            raise integrity(f"Invalid release notice: {name}")
    expected = {name: authority / name for name in (*LAYER0_COMPANION_FILES, *NOTICE_FILES)}
    gaps = []
    for name in UI_FILES:
        if name not in rows:
            gaps.append(name)
        elif name == MAP_INDEX and not plan["runtime_entrypoints"]["region_map_required"]:
            if rows[name]["source_asset_id"] != "layer0" or (root / name).read_bytes() != NO_MAP_PAGE:
                raise integrity("Invalid no-map entry page")
            bound.add(name)
        else:
            expected[name] = authority / "package" / name
    if any(k.startswith("resources/manuals/") for k in rows):
        manuals = checked(authority / "package/resources/manuals")
        expected.update({"resources/manuals/" + n: p for n, p in _walk(manuals)})
    else:
        gaps.append("resources/manuals (9 originals including cdc-140835.pdf)")
    for name, path in expected.items():
        if rows[name]["source_asset_id"] != "repository_or_map" or rows[name]["sha256"] != ke_mirrors.hash_file(checked(path)):
            raise integrity(f"Repository file differs: {name}")
    bound.update(expected)
    bound.add("find.html")
    if (root / "find.html").read_bytes() != _generate_companion_find_html(root, root):
        raise integrity("Search index differs from installed originals")

    pending, missing, assembled = [], [], []
    transferred, linked, extracted = 0, [], 0
    map_status = "not_required"
    index = None
    if pool_index_sha256 is not None:
        index = _pool_index(checked(pool_dir), _load_manifest_cached(), pool_index_sha256)
    for a in plan["assets"]:
        aid, rel = a["id"], a["target_path"]
        if a["acquisition_mode"] == "manual_portal_only":
            pending.append(aid)
            continue
        if a["acquisition_mode"] == "protomaps_builds_metadata":
            if MAP_POINTER in rows:
                if not pin:
                    raise integrity("Map outputs require a trusted release digest")
                batch = _map_files(root / "resources/maps", doc["map_sha256"], plan)
                receipt = _map_receipt(root, doc["map_sha256"])
                if (any(rows[n]["source_asset_id"] != "repository_or_map" for n in batch)
                        or any((root / name).read_bytes() != receipt for name in MAP_RECEIPTS)
                        or sum(rows[n]["bytes"] for n in batch) > a["installed_bytes"]):
                    raise integrity("Mismatched map receipt or budget")
                bound.update(batch)
                bound.update(MAP_RECEIPTS)
                map_status = "ready"
            else:
                map_status = "pending"
                pending.append(aid)
            continue
        if a["is_archive"]:
            members = {n for n, r in rows.items() if r["source_asset_id"] == aid}
            if not members:
                missing.append(aid)
                continue
            receipt = rel + "/runtime-version.json"
            if (any(not (n.startswith(rel + "/") or (n.startswith(f"tools/{aid}/") and n.lower().endswith(".exe")))
                    for n in members) or
                    sum(rows[n]["bytes"] for n in members - {receipt}) != a["installed_bytes"]):
                raise integrity("Incomplete runtime archive")
            if aid.startswith("llama-cpp-"):
                version = _version(root / rel / "llama-server.exe", a["sha256"])
                if (receipt not in members or rel + "/llama-server.exe" not in members or
                        (root / receipt).read_bytes() != _json_bytes(version)):
                    raise integrity("Invalid llama.cpp runtime receipt")
            if not pin:
                raise integrity("Extracted runtime members require a trusted release digest")
            extracted += len(members - {receipt})
            bound.update(members)
        elif rel not in rows:
            missing.append(aid)
            continue
        else:
            row = rows[rel]
            if row["source_asset_id"] != aid or not 0 < row["bytes"] <= a["size_bytes"]:
                raise integrity("Unbound or oversized direct asset")
            if a["verification"]["type"] == "remote_md5_and_size":
                if index is not None:
                    if (row["sha256"], row["bytes"]) != (index[aid]["sha256"], index[aid]["total_bytes"]):
                        raise integrity("Rolling snapshot differs from independent receipt")
                elif not pin:
                    raise integrity("Rolling snapshot requires an independent pool or release receipt")
            elif not a["sha256"] or row["sha256"] != a["sha256"] or row["bytes"] != a["size_bytes"]:
                raise integrity("Fixed asset differs from manifest")
            transferred += 1
            if row["transfer_mode"] == "hardlink":
                linked.append(row["bytes"])
            bound.add(rel)
        assembled.append(aid)
    # The pinned placements identify the exact k-element subset in one pass.
    # Filesystem link counts can change when the release is copied elsewhere.
    if (counts["hardlink_count"] != len(linked) or counts["copy_count"] != transferred - len(linked)
            or counts["extracted_file_count"] != extracted or counts["hardlink_saved_bytes"] != sum(linked)):
        raise integrity("Transfer statistics disagree with release inventory")
    if bound != rows.keys():
        raise integrity(f"Unauthorized or missing release files: {sorted(bound ^ rows.keys())[:5]}")
    # The on-disk completion bit remains false until all checks including link resolution pass.
    complete = _complete(doc, plan)
    if (missing != doc["missing_assets"] or sorted(assembled) != doc["assembled_assets"]
            or host_missing != doc["host_missing"] or gaps != doc["core_missing"]
            or map_status != doc["map_status"] or (map_status != "ready" and doc["map_sha256"] is not None)
            or sorted(pending) != sorted(declared_pending)
            or doc["direct_complete"] is not (not missing) or doc["complete"] is not (complete and not preflight)
            or (preflight and not complete)):
        raise integrity("Inconsistent release completeness")
    broken = verify_html_links(root)
    if broken and (complete or not doc["host_missing"] and not pending):
        raise integrity(f"Broken local HTML links: {broken[:3]}")
    return dict(ok=True, complete=complete, verified_files=len(files),
                broken_html_links=len(broken), missing_links=broken)


def _hardcoded_path_patterns() -> list[tuple[str, re.Pattern[str]]]:
    # Build patterns dynamically so this file does not contain literal machine-path strings.
    e_ke = "E" + r":\\KnowledgeEmber"
    e_ke_slash = "E" + ":/KnowledgeEmber"
    git_gpg = "C" + r":\\Program Files\\Git\\usr\\bin\\gpg\.exe"
    net_csc = "C" + r":\\Windows\\Microsoft\.NET\\Framework64\\v4\.0\.30319\\csc\.exe"
    user_home = "C" + r":\\Users\\[A-Za-z0-9._-]+\\"
    cold_store = "S" + r":\\Qixian-ColdStore"
    return [
        ("hardcoded_e_drive", re.compile(e_ke, re.IGNORECASE)),
        ("hardcoded_e_drive_slash", re.compile(e_ke_slash, re.IGNORECASE)),
        ("hardcoded_git_gpg", re.compile(git_gpg, re.IGNORECASE)),
        ("hardcoded_dotnet_csc", re.compile(net_csc, re.IGNORECASE)),
        ("hardcoded_user_profile", re.compile(user_home, re.IGNORECASE)),
        ("hardcoded_private_coldstore", re.compile(cold_store, re.IGNORECASE)),
    ]


def _is_allowed_tier_a_rolling_map(asset: dict[str, Any]) -> bool:
    """Only explicit ODbL-1.0 rolling map feeds with concrete observed upstream metadata may omit static sha256 in Tier A."""
    if asset.get("category") != "maps" or asset.get("license_spdx") != "ODbL-1.0":
        return False
    ver = asset.get("verification") or {}
    vtype = ver.get("type")
    if vtype == "protomaps_builds_metadata":
        return bool(ver.get("range_extract_only") and ver.get("metadata_url") and ver.get("latest_observed_b3sum"))
    if vtype == "remote_md5_and_size":
        return bool(ver.get("checksum_url") and ver.get("observed_md5") and ver.get("observed_date"))
    return False


def audit_license(repo_root: Path | None = None, manifest_path: Path | None = None) -> dict[str, Any]:
    """Audit Layer 0 purity, evidence-backed Tier A whitelist, key-admission integrity, blocked sources, and hardcoded paths."""
    root = checked(repo_root or detect_base_dir())
    mpath = checked(manifest_path) if manifest_path else (root / "config" / "v03-manifest.json")
    violations: list[dict[str, Any]] = []
    checks: dict[str, Any] = {}

    # 1. Validate root LICENSE file presence
    license_file = root / "LICENSE"
    has_root_license = checked(license_file).is_file() and ke_mirrors.hash_file(license_file) == LICENSE_SHA256
    checks["root_license_present"] = has_root_license
    if not has_root_license:
        violations.append(
            {
                "check": "root_license_missing",
                "detail": "Repository root LICENSE file (distinguishing Layer 0 MIT code vs CC0 booklets) is missing or has changed.",
            }
        )

    notices = checked(root / "THIRD-PARTY.md")
    checks["third_party_index_valid"] = notices.is_file() and ke_mirrors.hash_file(notices) == THIRD_PARTY_SHA256
    if not checks["third_party_index_valid"]:
        violations.append({"check": "third_party_index", "detail": "Missing or altered v0.3 third-party index"})

    # 2. Validate v03-manifest.json schema, blocked_sources, evidence fields, and strict Tier A whitelist
    manifest = json.loads(mpath.read_text(encoding="utf-8-sig"))
    try:
        validate_manifest(manifest)
        if not _reviewed_assets(manifest, root):
            violations.append({"check": "frozen_asset_tier_evidence", "detail": "Unreviewed identity or tier change"})
        checks["manifest_schema_valid"] = True
    except Exception as exc:
        checks["manifest_schema_valid"] = False
        violations.append({"check": "manifest_schema", "detail": str(exc)})

    blocked = ke_mirrors.DEFAULT_BLOCKED_SOURCES

    tier_a_count = 0
    tier_b_count = 0
    evidence_covered = 0
    tier_a_rolling_maps: list[str] = []

    for asset in manifest.get("assets", []):
        aid = asset.get("id", "<unknown>")
        spdx = str(asset.get("license_spdx", "")).strip()
        lic_lower = spdx.lower()
        tier = asset.get("redistribution_tier")
        ev_url = str(asset.get("license_evidence_url", "")).strip()
        rev_note = str(asset.get("license_review_note", "")).strip()

        ev_ok = True
        if not ev_url or not ev_url.startswith("https://"):
            ev_ok = False
            violations.append(
                {
                    "check": "missing_license_evidence_url",
                    "asset_id": aid,
                    "detail": "Every asset must declare a non-empty HTTPS license_evidence_url.",
                }
            )
        if len(rev_note) < 8:
            ev_ok = False
            violations.append(
                {
                    "check": "missing_license_review_note",
                    "asset_id": aid,
                    "detail": "Every asset must declare a substantive license_review_note.",
                }
            )
        if ev_ok:
            evidence_covered += 1

        if tier == "tier_a_redistributable":
            tier_a_count += 1
            if any(m in lic_lower for m in TIER_A_NC_MARKERS):
                violations.append(
                    {
                        "check": "tier_a_nc_leak",
                        "asset_id": aid,
                        "license_spdx": spdx,
                        "detail": "Non-commercial license cannot be tier_a_redistributable.",
                    }
                )
            elif any(m in lic_lower for m in TIER_A_FORBIDDEN_MARKERS):
                violations.append(
                    {
                        "check": "tier_a_forbidden_license_marker",
                        "asset_id": aid,
                        "license_spdx": spdx,
                        "detail": "Mixed, third-party-restricted, trademark-encumbered, or proprietary license cannot be Tier A.",
                    }
                )
            elif spdx not in TIER_A_ALLOWED_LICENSES:
                violations.append(
                    {
                        "check": "tier_a_license_not_whitelisted",
                        "asset_id": aid,
                        "license_spdx": spdx,
                        "detail": f"License {spdx!r} is not in the strict Tier A whitelist {sorted(TIER_A_ALLOWED_LICENSES)}.",
                    }
                )

            # Enforce SHA-256 lock on normal Tier A downloads (reject sha1_and_size / manual_portal_only / missing sha256)
            sha256 = asset.get("sha256")
            if not (isinstance(sha256, str) and re.fullmatch(r"[0-9a-f]{64}", sha256)):
                if _is_allowed_tier_a_rolling_map(asset):
                    tier_a_rolling_maps.append(aid)
                else:
                    violations.append(
                        {
                            "check": "tier_a_missing_sha256",
                            "asset_id": aid,
                            "verification_type": (asset.get("verification") or {}).get("type"),
                            "detail": "Normal Tier A downloadable assets must carry a locked 64-hex SHA-256.",
                        }
                    )
        elif tier == "tier_b_manifest_only":
            tier_b_count += 1

    checks["tier_a_assets"] = tier_a_count
    checks["tier_b_assets"] = tier_b_count
    checks["evidence_covered_assets"] = evidence_covered
    checks["tier_a_rolling_map_feeds"] = tier_a_rolling_maps

    # 3. Verify Kiwix key-admission evidence file is non-empty valid JSON with fingerprints (M-19B)
    key_adm_path = root / "config" / "kiwix-ucrt64-key-admission.json"
    if key_adm_path.exists():
        raw_bytes = key_adm_path.read_bytes()
        key_adm_ok = False
        try:
            adm_doc = json.loads(raw_bytes.decode("utf-8"))
            masters = adm_doc.get("master_fingerprints")
            packagers = adm_doc.get("packagers")
            if (
                len(raw_bytes) > 1000
                and isinstance(masters, list)
                and len(masters) >= 3
                and isinstance(packagers, list)
                and len(packagers) >= 1
                and all(isinstance(p.get("fingerprint"), str) and len(p["fingerprint"]) >= 40 for p in packagers)
            ):
                key_adm_ok = True
        except Exception:
            key_adm_ok = False
        checks["key_admission_record_valid"] = key_adm_ok
        if not key_adm_ok:
            violations.append(
                {
                    "check": "invalid_key_admission_record",
                    "file": "config/kiwix-ucrt64-key-admission.json",
                    "bytes": len(raw_bytes),
                    "detail": "config/kiwix-ucrt64-key-admission.json must be non-empty (>1000 B) valid JSON with master and packager fingerprints.",
                }
            )

    # 4. Scan Layer 0 repository directories for stray binary/third-party payloads (.gguf, .zim, .pmtiles)
    forbidden_ext = {".gguf", ".zim", ".pmtiles"}
    layer0_dirs = ["core", "examples", "scripts", "config"]
    stray_payloads = []
    for rel in layer0_dirs:
        folder = root / rel
        if not folder.is_dir():
            continue
        for item in folder.rglob("*"):
            if item.is_file() and item.suffix.lower() in forbidden_ext:
                stray_payloads.append(item.relative_to(root).as_posix())
    if stray_payloads:
        violations.append(
            {
                "check": "layer0_third_party_payload",
                "files": stray_payloads,
                "detail": "Layer 0 Public Open Base must not contain third-party .gguf/.zim/.pmtiles payloads",
            }
        )
    checks["layer0_stray_payload_count"] = len(stray_payloads)

    # 5. Scan key Layer 0 files for blocked sources & hardcoded local paths
    patterns = _hardcoded_path_patterns()
    scan_targets = [
        root / "Make-KE-on-E.cmd",
        root / "AGENT-START.md",
        root / "LICENSE",
        root / "scripts" / "resilient_io.py",
        root / "scripts" / "probe-nonbmp-glyph.mjs",
        root / "scripts" / "prepare-kiwix-ucrt64.py",
        root / "scripts" / "prepare-region-map.py",
        root / "scripts" / "ke_mirrors.py",
        root / "scripts" / "ke_builder.py",
        root / "config" / "kiwix-ucrt64-key-admission.json",
        root / "config" / "maps" / "regions.json",
        root / "config" / "profiles.json",
        root / "config" / "tier-a-rules.json",
        root / "config" / "v03-manifest.json",
        root / "src" / "KeWeb" / "Coding" / "WorkspaceSandbox.cs",
    ]
    scanned_files = 0
    hardcoded_hits = []
    blocked_hits = []

    for path in scan_targets:
        if not path.is_file():
            continue
        scanned_files += 1
        rel_name = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for pname, regex in patterns:
            if regex.search(text):
                hardcoded_hits.append({"file": rel_name, "pattern": pname})
        if rel_name not in {"config/v03-manifest.json", "scripts/ke_mirrors.py", "AGENT-START.md"}:
            for rule in blocked:
                pat = str(rule.get("pattern", "")).lower()
                if pat and pat in text.lower():
                    blocked_hits.append({"file": rel_name, "rule_id": rule.get("id")})

    if hardcoded_hits:
        violations.append({"check": "hardcoded_local_paths", "hits": hardcoded_hits})
    if blocked_hits:
        violations.append({"check": "blocked_source_references", "hits": blocked_hits})
    checks["scanned_files"] = scanned_files
    checks["hardcoded_path_hits"] = len(hardcoded_hits)
    checks["blocked_source_hits"] = len(blocked_hits)

    # Only schema-1 profiles belong in the legacy configuration.
    profiles_path = root / "config" / "profiles.json"
    if profiles_path.is_file():
        profiles = json.loads(profiles_path.read_text(encoding="utf-8"))
        legacy = {"rescue", "field", "balanced", "qwen4", "community", "archive", "legacy"}
        if set(profiles) != legacy:
            violations.append({"check": "profiles_completeness", "difference": sorted(set(profiles) ^ legacy)})
        checks["profiles_checked"] = sorted(profiles.keys())

    return {
        "schema": 2,
        "ok": len(violations) == 0,
        "repo_root": str(root),
        "manifest_path": str(mpath),
        "layer_0_status": "open_redistributable" if len(violations) == 0 else "audit_failed",
        "checks": checks,
        "violations": violations,
    }


def assemble_seed(out_dir: Path, repo_root: Path | None = None) -> dict[str, Any]:
    """Generate a <1 MiB zero-private-repo-dependency bootstrap seed kit with 0 broken HTML links (M-19D)."""
    root = checked(repo_root or detect_base_dir())
    out_dir = _empty(out_dir, root / "core", root / "config", root / "scripts", root / "package")
    if out_dir == Path(out_dir.anchor):
        raise ValueError("Cannot assemble seed into a filesystem root directory")
    out_dir.mkdir(parents=True, exist_ok=True)

    # Validate all locks, including the ones that will ship with the seed.
    manifest_src = root / "config" / "v03-manifest.json"
    if not _reviewed_assets(load_manifest(manifest_src), root):
        raise ValueError("Seed license lock differs from trusted baseline")
    for name, pin in zip(NOTICE_FILES, (LICENSE_SHA256, THIRD_PARTY_SHA256)):
        if ke_mirrors.hash_file(checked(root / name)) != pin:
            raise ValueError(f"Unexpected seed notice: {name}")

    def locate(repo_rel: str, seed_rel: str) -> Path:
        p1 = checked(root / repo_rel)
        if p1.is_file():
            return p1
        p2 = checked(root / seed_rel)
        if p2.is_file():
            return p2
        raise FileNotFoundError(f"Missing seed input: {repo_rel} (or {seed_rel})")

    mappings: list[tuple[Path, str]] = [
        (locate("scripts/ke_search.py", "ke_search.py"), "ke_search.py"),
        (locate("scripts/prepare-manuals.py", "prepare-manuals.py"), "prepare-manuals.py"),
        (locate("config/kiwix-ucrt64-key-admission.json", "config/kiwix-ucrt64-key-admission.json"), "config/kiwix-ucrt64-key-admission.json"),
        (locate("config/v03-license-lock.json", "config/v03-license-lock.json"), "config/v03-license-lock.json"),
        (locate("config/maps/map-range-budget-seed.json", "config/maps/map-range-budget-seed.json"), "config/maps/map-range-budget-seed.json"),
        (locate("scripts/ke_builder.py", "ke_builder.py"), "ke_builder.py"),
        (locate("scripts/ke_mirrors.py", "ke_mirrors.py"), "ke_mirrors.py"),
        (locate("scripts/prepare-region-map.py", "prepare-region-map.py"), "prepare-region-map.py"),
        (locate("config/v03-manifest.json", "config/v03-manifest.json"), "config/v03-manifest.json"),
        (locate("THIRD-PARTY.md", "THIRD-PARTY.md"), "THIRD-PARTY.md"),
        (locate("config/tier-a-rules.json", "config/tier-a-rules.json"), "config/tier-a-rules.json"),
        (locate("config/maps/regions.json", "config/maps/regions.json"), "config/maps/regions.json"),
        (locate("AGENT-START.md", "AGENT-START.md"), "AGENT-START.md"),
        (locate("core/index.html", "core/index.html"), "core/index.html"),
        (locate("core/KE.txt", "core/KE.txt"), "core/KE.txt"),
        (locate("core/locale-cn-card.html", "core/locale-cn-card.html"), "core/locale-cn-card.html"),
        (locate("offgrid-power/index.html", "offgrid-power/index.html"), "offgrid-power/index.html"),
        (locate("offgrid-power/OFFGRID-POWER.txt", "offgrid-power/OFFGRID-POWER.txt"), "offgrid-power/OFFGRID-POWER.txt"),
        (locate("examples/powercalc/index.html", "examples/powercalc/index.html"), "examples/powercalc/index.html"),
        (locate("examples/stockbook/index.html", "examples/stockbook/index.html"), "examples/stockbook/index.html"),
    ]
    mappings.append((checked(root / "LICENSE"), "LICENSE"))
    names = _Targets()
    for name in [*(dst for _, dst in mappings), "find.html", "SHA256SUMS", "seed-manifest.json"]:
        names.add(name)

    # Normalize line endings for reproducible seed copies.
    staged_bytes: dict[str, bytes] = {}
    for src, rel_target in sorted(mappings, key=lambda x: x[1]):
        ke_mirrors.safe_relative_path(rel_target)
        data = src.read_bytes().replace(b"\r\n", b"\n")
        if rel_target == "AGENT-START.md":
            # The checkout's external digest cannot be part of its own input.
            data = b"".join(line for line in data.splitlines(keepends=True)
                            if not line.startswith(b"<!-- checkout-only:agent-digest -->"))
        staged_bytes[rel_target] = data

    def create(name, data):
        dest = checked(out_dir / name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with checked(dest).open("xb") as stream:
            stream.write(data)

    # Write Layer 0 files first so find.html can be generated accurately for out_dir
    for rel_target, data in sorted(staged_bytes.items()):
        create(rel_target, data)

    find_bytes = _generate_companion_find_html(out_dir, root).replace(b"\r\n", b"\n")
    create("find.html", find_bytes)
    staged_bytes["find.html"] = find_bytes

    # Never substitute a bounding rectangle for the frozen province polygon.
    optional_boundaries_included = []
    optional_boundaries_omitted = ["config/maps/zhejiang-region.geojson"]

    # Enforce 0 broken local HTML links across the standalone seed directory (M-19D)
    broken_links = verify_html_links(out_dir)
    if broken_links:
        raise ValueError(f"Seed kit contains broken local HTML links: {broken_links}")

    records = []
    sha_lines = []
    total_bytes = 0
    for rel_target in sorted(staged_bytes):
        data = staged_bytes[rel_target]
        digest = hashlib.sha256(data).hexdigest()
        records.append({"path": rel_target, "bytes": len(data), "sha256": digest})
        sha_lines.append(f"{digest}  {rel_target}\n")
        total_bytes += len(data)

    sums_bytes = "".join(sha_lines).encode("utf-8")
    create("SHA256SUMS", sums_bytes)
    total_bytes += len(sums_bytes)

    manifest_summary = {
        "schema": 2,
        "kind": "ke-v03-agent-seed",
        "zhejiang_boundary": "Not included. Obtain the frozen polygon separately before preparing Zhejiang.",
        "zhejiang_boundary_sha256": _producer("prepare-region-map.py").ZHEJIANG_SHA,
        "zero_private_repo_dependency": True,
        "broken_html_links": 0,
        "optional_boundaries_included": optional_boundaries_included,
        "optional_boundaries_omitted_for_1mb_budget": optional_boundaries_omitted,
        "total_bytes": total_bytes,
        "max_bytes": SEED_MAX_BYTES,
        "under_1mb": total_bytes < SEED_MAX_BYTES,
        "files": records,
        "sha256sums_sha256": hashlib.sha256(sums_bytes).hexdigest(),
    }
    seed_meta_bytes = (json.dumps(manifest_summary, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    total_bytes += len(seed_meta_bytes)
    manifest_summary["total_bytes"] = total_bytes
    manifest_summary["under_1mb"] = total_bytes < SEED_MAX_BYTES
    seed_meta_bytes = (json.dumps(manifest_summary, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    # Recompute once more in case digit count changed length
    final_total = sum(len(v) for v in staged_bytes.values()) + len(sums_bytes) + len(seed_meta_bytes)
    manifest_summary["total_bytes"] = final_total
    manifest_summary["under_1mb"] = final_total < SEED_MAX_BYTES
    seed_meta_bytes = (json.dumps(manifest_summary, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    create("seed-manifest.json", seed_meta_bytes)

    actual = _check_files(out_dir, set(staged_bytes) | {"SHA256SUMS", "seed-manifest.json"})
    if actual != manifest_summary["total_bytes"] or any(
            checked(out_dir / name).read_bytes() != data for name, data in
            {**staged_bytes, "SHA256SUMS": sums_bytes, "seed-manifest.json": seed_meta_bytes}.items()):
        raise ValueError("Seed inventory or actual size changed")
    if actual >= SEED_MAX_BYTES:
        raise ValueError(f"Seed kit exceeded 1 MiB limit: {manifest_summary['total_bytes']} bytes")
    return manifest_summary


def render_plan_text(plan: dict[str, Any]) -> str:
    cap = plan["capacity"]
    mk = plan["maker_storage"]
    inp = plan["inputs"]
    lic = plan["license_summary"]
    rt = plan["runtime_config"]
    lines = [
        f"KE v{plan['ke_version']} 自适应装盘规划 — {inp['disk_gb']} GB ({plan['profile']})",
        f"硬件配置: RAM {inp['ram_gb']} GB | VRAM {inp['vram_gb']} GB | 地区: {inp['region']['province_label']} ({inp['region']['province_slug']}, maxzoom={inp['region']['recommended_maxzoom']})",
        f"镜像预设: {inp['mirror_preset']} | 许可轨: {inp['tier']} | addon-35b: {inp['addon_35b_selected']} ({inp['addon_35b_status'] or 'not_selected'})",
        f"统一运行器: llama.cpp {rt['unified_llama_cpp_release']} (default_ctx_size={rt['default_ctx_size']}, kv_cache_quant={rt['kv_cache_quant']}, flash_attn={rt['flash_attn']})",
        "",
        "容量与占比核算 (真实二进制 GiB):",
        f"  实际可用空间:       {cap['usable_gib']:6.2f} GiB (标称 {cap['nominal_gb']} GB)",
        f"  模型 + 统一运行器:  {cap['model_and_runtime_gib']:6.2f} GiB (占可用空间 {cap['model_share_of_usable_pct']:.2f}% | 占装盘载荷 {cap['model_share_of_payload_pct']:.2f}%)",
        f"  离线知识库 + 地图:  {cap['knowledge_and_maps_gib']:6.2f} GiB (占装盘载荷 {cap['knowledge_share_of_payload_pct']:.2f}%)",
        f"  五类固定宿主: {cap['host_fixed_bytes']:,} B，随盘、启动器和生成预留: {cap['layer0_bytes'] / MIB:6.2f} MiB",
        f"  校验/恢复预留:      {cap['parity_reserve_gib']:6.2f} GiB",
        f"  预计装盘总占用:     {cap['total_installed_gib']:6.2f} GiB (剩余缓冲 {cap['free_headroom_gib']:.2f} GiB)",
        "",
        "制作机磁盘峰值对比 (前提: 共享池与输出同卷且验证后只读不可变):",
        f"  共享资产池下载量:   {mk['pool_download_gib']:6.2f} GiB ({lic['direct_download_count']} 件直取, {lic['manual_or_range_count']} 件Range/门户)",
        f"  压缩包完整解压占用: {mk['archive_unpacked_gib']:6.2f} GiB (与池内压缩包双份计入)",
        f"  同卷硬链接峰值:     {mk['maker_peak_hardlink_gib']:6.2f} GiB (比全量复制节省 {mk['hardlink_saved_gib']:.2f} GiB)",
        f"  跨卷复制峰值:       {mk['maker_peak_copy_gib']:6.2f} GiB",
        f"  许可分层统计:       Layer 0={lic['layer_0_status']} | Tier A={lic['tier_a_count']} 件 | Tier B={lic['tier_b_count']} 件",
    ]
    if plan["warnings"]:
        lines.append("\n注意事项:")
        for w in plan["warnings"]:
            lines.append(f"  [!] {w}")
    lines.append("\n选中资产明细:")
    for a in plan["assets"]:
        tier_tag = "TierA" if a["redistribution_tier"] == "tier_a_redistributable" else "TierB"
        primary_url = a["mirrors"][0]["url"] if a["mirrors"] else "-"
        extra_tag = f" [{a['host_compatibility']}]" if a.get("host_compatibility") else ""
        lines.append(
            f"  - [{tier_tag}] {a['id']} ({a['installed_bytes'] / GIB:.2f} GiB, {a['license_spdx']}){extra_tag} -> {a['target_path']}"
        )
        lines.append(f"      首选镜像: {primary_url}")
    lines.append("\n执行步骤:")
    for s in plan["steps"]:
        lines.append(f"  {s['step']}. {s['title']}")
        lines.append(f"     {s['command']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", allow_abbrev=False, help="Compute adaptive Pareto drive plan for any disk/RAM/VRAM/region.")
    p_plan.add_argument("--disk-gb", type=int, required=True, help="Nominal drive capacity in decimal GB (e.g. 4, 32, 64, 128, 256)")
    p_plan.add_argument("--ram-gb", type=int, default=16, help="Target machine system RAM in GB")
    p_plan.add_argument("--vram-gb", type=int, default=0, help="Target machine GPU VRAM in GB (0 for CPU-only)")
    p_plan.add_argument("--region", "--name", help="Region preset from config/maps/regions.json (or display name with --bbox)")
    p_plan.add_argument("--bbox", help="Optional custom WGS-84 bounding box (minLon,minLat,maxLon,maxLat) for non-preset regions")
    p_plan.add_argument("--mirror-preset", choices=sorted(ke_mirrors.PRESET_ORDERS), default="cn")
    p_plan.add_argument("--tier", choices=["tier_a_only", "include_tier_b"], default="tier_a_only")
    p_plan.add_argument("--include-national-osm", action="store_true", help="Reserve the nationwide China OSM extract (>=32 GB)")
    p_plan.add_argument("--include-addon-35b", action="store_true", help="Opt-in standalone 35B-A3B model pack (>=128 GB)")
    p_plan.add_argument("--lan-mirror", help="Optional private LAN mirror base URL (checked first)")
    p_plan.add_argument("--manifest", type=Path, help="Optional custom v03-manifest.json path")
    p_plan.add_argument("--out", type=Path, help="Optional output file to write UTF-8 plan JSON/text cleanly")
    p_plan.add_argument("--json", action="store_true")

    p_fetch = sub.add_parser("fetch", allow_abbrev=False, help="Resumable multi-mirror hash-verified asset fetch into pool.")
    p_fetch.add_argument("--plan", type=Path, required=True, help="Path to plan JSON created by `plan --json`")
    p_fetch.add_argument("--pool", type=Path, required=True, help="Content-addressed shared asset pool directory")
    p_fetch.add_argument("--max-bytes", required=True, type=int, help="Maximum total new bytes allowed to download in this run")
    p_fetch.add_argument("--include-national-osm", action="store_true", help="Authorize the planned nationwide China OSM extract")
    p_fetch.add_argument("--only-ids", nargs="+", help="Restrict fetch to specific asset IDs from the plan")
    p_fetch.add_argument("--mirror-preset", choices=sorted(ke_mirrors.PRESET_ORDERS))
    p_fetch.add_argument("--lan-mirror", help="Optional private LAN mirror base URL")
    p_fetch.add_argument("--manifest", type=Path, help="Optional v03-manifest.json for blocked_sources")
    p_fetch.add_argument("--pool-index-sha256")
    p_fetch.add_argument("--json", action="store_true")

    p_asm = sub.add_parser("assemble", help="Assemble a verified schema-2 release directory from pool + Layer 0 companions.")
    p_asm.add_argument("--plan", type=Path, required=True, help="Path to schema-2 plan JSON created by `plan --json --out`")
    p_asm.add_argument("--pool", type=Path, required=True, help="Content-addressed verified shared asset pool directory")
    p_asm.add_argument("--out", type=Path, required=True, help="Target release output directory")
    p_asm.add_argument("--repo", type=Path, help="Optional repository or seed root for Layer 0 static companions")
    p_asm.add_argument("--pool-index-sha256", help="Independent fetch receipt digest, required for rolling files")
    p_asm.add_argument("--map-dir", type=Path)
    p_asm.add_argument("--map-sha256", help="Trusted SHA-256 of the production region-manifest.json")
    p_asm.add_argument("--host-dir", type=Path, help="Verified producer work root with component receipts")
    p_asm.add_argument("--launcher-sha256", help="Trusted package/Start-KE.exe digest")
    p_asm.add_argument("--verify", action="store_true", help="Re-hash every assembled file against SHA256SUMS and check HTML links")
    p_asm.add_argument("--allow-partial", action="store_true", help="Allow partial staging assembly when some large pool assets are not yet fetched")
    p_asm.add_argument("--json", action="store_true")

    p_verify = sub.add_parser("verify", help="Independently verify a schema-2 release against a retained digest")
    p_verify.add_argument("--release", type=Path, required=True)
    p_verify.add_argument("--release-manifest-sha256", required=True)
    p_verify.add_argument("--json", action="store_true")

    p_audit = sub.add_parser("audit-license", help="Audit Layer 0 license purity, evidence URLs, blocked sources, and hardcoded paths.")
    p_audit.add_argument("--repo", type=Path, help="Repository root directory")
    p_audit.add_argument("--manifest", type=Path, help="Optional v03-manifest.json path")
    p_audit.add_argument("--json", action="store_true")

    p_seed = sub.add_parser("assemble-seed", help="Assemble a <1 MiB zero-private-repo bootstrap seed kit with 0 broken links.")
    p_seed.add_argument("--out", type=Path, required=True, help="Output directory for seed kit")
    p_seed.add_argument("--repo", type=Path, help="Optional repository root directory")
    p_seed.add_argument("--json", action="store_true")

    argv = list(sys.argv[1:] if argv is None else argv)
    for i in reversed(range(len(argv) - 1)):
        if argv[i] == "--bbox" and argv[i + 1].startswith("-"):
            argv[i:i+2] = ["--bbox=" + argv[i+1]]
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            result = build_plan(
                disk_gb=args.disk_gb,
                ram_gb=args.ram_gb,
                vram_gb=args.vram_gb,
                region=args.region,
                bbox=args.bbox,
                mirror_preset=args.mirror_preset,
                tier=args.tier,
                include_addon_35b=args.include_addon_35b,
                include_national_osm=args.include_national_osm,
                lan_mirror=args.lan_mirror,
                manifest_path=args.manifest,
            )
            rendered = json.dumps(result, ensure_ascii=False, indent=2) if args.json else render_plan_text(result)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(rendered + "\n", encoding="utf-8")
            else:
                print(rendered)
            return 0

        if args.command == "fetch":
            result = run_fetch(
                plan_path=args.plan,
                pool_dir=args.pool, pool_index_sha256=args.pool_index_sha256,
                max_bytes=args.max_bytes,
                only_ids=args.only_ids,
                include_national_osm=args.include_national_osm,
                mirror_preset=args.mirror_preset,
                lan_mirror=args.lan_mirror,
                manifest_path=args.manifest,
            )
            print(
                json.dumps(result, ensure_ascii=False, indent=2)
                if args.json
                else f"OK: verified {result['fetched_count']} asset(s) in {result['pool_dir']} "
                f"(cache_hits={result['cache_hits']}, fetched={result['total_fetched_bytes']} B)."
            )
            return 0

        if args.command == "assemble":
            result = assemble_release(
                plan_path=args.plan,
                pool_dir=args.pool, pool_index_sha256=args.pool_index_sha256,
                out_dir=args.out,
                repo_root=args.repo,
                verify=args.verify, map_dir=args.map_dir, map_sha256=args.map_sha256,
                host_dir=args.host_dir, launcher_sha256=args.launcher_sha256,
                allow_partial=args.allow_partial,
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(
                    f"OK: assembled release at {result['out_dir']} "
                    f"(complete={result['complete']}, files={result['total_files']}, "
                    f"hardlinks={result['hardlink_summary']['hardlink_count']}, "
                    f"verified={bool(result['verification'] and result['verification']['ok'])}). "
                    f"release_manifest_sha256={result['release_manifest_sha256']}"
                )
            return 0 if result["ok"] else 2

        if args.command == "verify":
            result = verify_assembled_release(args.release, release_manifest_sha256=args.release_manifest_sha256)
            print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else
                  f"OK: verified {result['verified_files']} files, complete={result['complete']}")
            return 0

        if args.command == "audit-license":
            result = audit_license(repo_root=args.repo, manifest_path=args.manifest)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                status = "PASS" if result["ok"] else "FAIL"
                print(
                    f"[{status}] Layer 0 status={result['layer_0_status']} | "
                    f"TierA={result['checks'].get('tier_a_assets')} TierB={result['checks'].get('tier_b_assets')} | "
                    f"evidence={result['checks'].get('evidence_covered_assets')} | "
                    f"scanned={result['checks'].get('scanned_files')} violations={len(result['violations'])}"
                )
            return 0 if result["ok"] else 2

        if args.command == "assemble-seed":
            result = assemble_seed(out_dir=args.out, repo_root=args.repo)
            print(
                json.dumps(result, ensure_ascii=False, indent=2)
                if args.json
                else f"OK: seed assembled at {args.out} ({result['total_bytes']} bytes, under_1mb={result['under_1mb']}, broken_links={result['broken_html_links']})."
            )
            return 0
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, zipfile.BadZipFile, ke_mirrors.MirrorError) as exc:
        print(f"KE v0.3 builder error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
