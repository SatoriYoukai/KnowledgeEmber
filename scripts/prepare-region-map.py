"""Generic region-parameterized offline PMTiles map builder for Knowledge Ember (v0.3).

Supports built-in presets in config/maps/regions.json or arbitrary WGS-84 bounding boxes,
configurable Protomaps build URLs or local .pmtiles files, a cross-process persistent
file-locked 1 GiB HTTP Range transfer budget ledger, non-destructive dry-run estimation,
atomic staged publishing with SHA-256 verification, and offline reference POI indexing.
"""

import argparse
from contextlib import ExitStack, contextmanager
from datetime import date, datetime, timezone
import hashlib
from http.client import HTTPSConnection, IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from uuid import uuid4


_HERE = Path(__file__).resolve().parent
PROJECT = _HERE if (_HERE / "config" / "maps" / "regions.json").is_file() else _HERE.parent
WORK = PROJECT / ".ke"
REGIONS_CONFIG = PROJECT / "config" / "maps" / "regions.json"
DEFAULT_BUDGET_DIR = WORK / "map-budget"
BUDGET_SEED_PATH = REGIONS_CONFIG.with_name("map-range-budget-seed.json")
ZHEJIANG_SOURCE = "https://build.protomaps.com/20261109.pmtiles"
ZHEJIANG_SHA = "511dcd77251c13c1d3a9ffb98d3648ec5e9ff42c917d33b16f2041cd6c8f8936"
ZHEJIANG_BASELINE = 88_279_012
ZHEJIANG_BBOX = [118.022407, 27.0449372, 123.3936224, 31.1825784]
DEFAULT_PMTILES_URL = "https://build.protomaps.com/20261225.pmtiles"
DEFAULT_MAXZOOM = 14
TRANSFER_LIMIT_MAX = 1024**3  # 1 GiB hard Range transfer guard
SEGMENT_BYTES = 1024**2       # 1 MiB max segment per upstream Range fetch
WGS84_GCJ02_WARNING = (
    "本离线底图使用国际标准 WGS-84，与手机原生 GPS 吻合；"
    "请勿直接叠加高德/腾讯 GCJ-02 坐标，否则会偏移 300–500 米。"
)
POI_SCOPE_NOTICE = (
    "仅包含少量公开预置参考地标（非精确大门入口坐标，亦非全区应急避难场所或医疗设施全集），"
    "现场位置与应急开放状态请以实地官方标识为准。"
)
# Conservative average vector tile sizes (bytes) by zoom for dry-run transfer estimation.
AVG_TILE_BYTES_BY_ZOOM = {
    0: 45_000, 1: 45_000, 2: 50_000, 3: 55_000, 4: 60_000, 5: 65_000,
    6: 70_000, 7: 70_000, 8: 65_000, 9: 55_000, 10: 45_000, 11: 35_000,
    12: 26_000, 13: 18_000, 14: 12_000, 15: 9_000,
}

CATEGORY_LABELS = {
    "hospital": "医院",
    "clinic": "诊所",
    "pharmacy": "药房",
    "emergency_shelter": "核验应急避难场所",
    "unverified_shelter": "未核验临时遮蔽点",
    "assembly_point": "应急集合点",
    "weather_shelter": "遮蔽设施",
    "fire_water_tank": "消防储水设施",
    "drinking_water": "饮用水源",
    "fire_station": "消防站",
    "police": "公安/派出所",
    "transport": "交通枢纽",
    "station": "车站",
    "city": "城市",
    "district": "行政区",
    "county": "县区",
    "town": "乡镇",
    "village": "村镇",
    "landmark": "地标",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def checked_path(path, *, under=None):
    """Check lexical components before any operation that could resolve a link."""
    path = Path(path)
    win = PureWindowsPath(path)
    if (".." in win.parts or (win.anchor and (under is not None or not path.is_absolute()))
            or str(win).startswith("\\\\") or any(
                ":" in part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                for part in win.parts if part != win.anchor)):
        raise ValueError(f"Unsafe map path: {path}")
    if under is not None:
        path = Path(under) / path
    path = path.absolute()
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Map path contains a symlink or reparse point: {part}")
    return path


def check_id(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", value)
            or PureWindowsPath(value).is_reserved()):
        raise ValueError(f"Invalid region id {value!r}; use lowercase ASCII letters, digits, '-' or '_'.")
    return value


def load_regions_catalog(config_path=REGIONS_CONFIG):
    data = json.loads(checked_path(config_path).read_text(encoding="utf-8"))
    if data.get("crs", "WGS-84") != "WGS-84":
        raise ValueError("Region catalog must use WGS-84.")
    regions = {}
    for entry in data.get("regions", []):
        key = check_id(entry.get("id"))
        if key in regions:
            raise ValueError("Duplicate region id.")
        for preset in entry.get("presets", []):
            check_id(preset.get("id"))
        if "boundary_geojson" in entry:
            boundary = checked_path(entry["boundary_geojson"], under=PROJECT)
            # A standalone bootstrap omits exactly one reviewed external boundary.
            # Keep the reference so Zhejiang still fails closed at selection time.
            external = (_HERE == PROJECT and key == "zhejiang" and
                        entry["boundary_geojson"] == "config/maps/zhejiang-region.geojson")
            if (not boundary.is_file() and not external) or boundary.suffix.lower() != ".geojson":
                raise ValueError("Configured boundary must be a regular GeoJSON file.")
        regions[key] = entry
    return data, regions


def validate_bbox(bbox):
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        raise ValueError("Bounding box must have 4 numeric values: minLon,minLat,maxLon,maxLat.")
    try:
        min_lon, min_lat, max_lon, max_lat = [float(v) for v in bbox]
    except (TypeError, ValueError) as exc:
        raise ValueError("Bounding box coordinates must be finite numbers.") from exc
    if not all(math.isfinite(v) for v in (min_lon, min_lat, max_lon, max_lat)):
        raise ValueError("Bounding box coordinates must be finite numbers.")
    if not (-180.0 <= min_lon < max_lon <= 180.0):
        raise ValueError(f"Invalid WGS-84 longitude bounds: [{min_lon}, {max_lon}].")
    if not (-85.0511 <= min_lat < max_lat <= 85.0511):
        raise ValueError(f"Invalid WGS-84 latitude bounds (Web Mercator range -85.05..85.05): [{min_lat}, {max_lat}].")
    bounds = [round(v, 7) for v in (min_lon, min_lat, max_lon, max_lat)]
    if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
        raise ValueError("--bbox collapses at the supported seven decimal places")
    return bounds


def parse_bbox_arg(text):
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 4:
        raise ValueError("--bbox expects four comma-separated WGS-84 numbers: minLon,minLat,maxLon,maxLat.")
    return validate_bbox(parts)


def region_label(text: str) -> str:
    """Strip full multi-character Chinese administrative suffixes cleanly (handles 壮族自治区, 维吾尔自治区, 回族自治区)."""
    cur = text.strip()
    pattern = re.compile(r"(?:壮族自治区|维吾尔自治区|回族自治区|自治区|特别行政区|省|市)$")
    while True:
        nxt = pattern.sub("", cur).strip()
        if not nxt or nxt == cur:
            break
        cur = nxt
    return cur


def named_region(name, regions):
    """Match names, preset labels and aliases identically in planning and production."""
    lookup = {}
    for entry in regions:
        names = [entry["id"], entry.get("name"), entry.get("en_name"), *(entry.get("aliases") or [])]
        for view in entry.get("presets") or []:
            if view.get("id") not in {"overview", "province", "central"}:
                names.append(view.get("id"))
            names.extend([view.get("label"), *(view.get("aliases") or [])])
        for item in names:
            if not isinstance(item, str) or item.strip() in {"", "全省", "全市"}:
                continue
            lookup.setdefault(item.strip().lower(), entry)
            lookup.setdefault(region_label(item).lower(), entry)
    return lookup.get(name.lower()) or lookup.get(region_label(name).lower())


def custom_zhejiang_id(name, bbox):
    tag = hashlib.sha256(f"{name}:{bbox}".encode("utf-8")).hexdigest()[:12]
    return f"custom-zhejiang-{tag}"


def slugify_region_id(name, bbox):
    ascii_slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if ascii_slug:
        return ascii_slug[:32]
    tag = hashlib.sha256(f"{name}:{bbox}".encode("utf-8")).hexdigest()[:8]
    return f"region-{tag}"


def compute_default_zoom(bbox):
    min_lon, min_lat, max_lon, max_lat = bbox
    lon_span = max(0.01, max_lon - min_lon)
    lat_span = max(0.01, max_lat - min_lat)
    span = max(lon_span, lat_span)
    zoom = round(max(4.0, min(13.0, math.log2(360.0 / span) - 0.5)), 1)
    return zoom


def compute_recommended_maxzoom(bbox, budget_limit_bytes=TRANSFER_LIMIT_MAX, ceiling=DEFAULT_MAXZOOM):
    valid = validate_bbox(bbox)
    for z in range(min(15, ceiling), -1, -1):
        est = estimate_tile_budget(valid, z, budget_limit_bytes)
        if est["within_budget"]:
            return z
    return 0


def bbox_to_geojson(bbox):
    min_lon, min_lat, max_lon, max_lat = bbox
    ring = [
        [min_lon, min_lat],
        [max_lon, min_lat],
        [max_lon, max_lat],
        [min_lon, max_lat],
        [min_lon, min_lat],
    ]
    return {"type": "Polygon", "coordinates": [ring]}


def lonlat_to_tile(lon, lat, zoom):
    n = 1 << zoom
    lat_rad = math.radians(max(-85.05112878, min(85.05112878, lat)))
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def estimate_tile_budget(bbox, maxzoom, budget_limit_bytes=TRANSFER_LIMIT_MAX, is_local=False):
    min_lon, min_lat, max_lon, max_lat = validate_bbox(bbox)
    if not (0 <= maxzoom <= 15):
        raise ValueError("maxzoom must be between 0 and 15.")
    if not is_local and not (0 < budget_limit_bytes <= TRANSFER_LIMIT_MAX):
        raise ValueError(f"Range transfer budget must be between 1 byte and 1 GiB ({TRANSFER_LIMIT_MAX} bytes).")
    per_zoom = []
    total_tiles = 0
    estimated_bytes = 0
    # Add small overhead for PMTiles root/leaf directories and Range overfetch (5%).
    directory_overhead = 256 * 1024
    for z in range(0, maxzoom + 1):
        x0, y1 = lonlat_to_tile(min_lon, min_lat, z)
        x1, y0 = lonlat_to_tile(max_lon, max_lat, z)
        count = (abs(x1 - x0) + 1) * (abs(y1 - y0) + 1)
        avg_bytes = AVG_TILE_BYTES_BY_ZOOM.get(z, 10_000)
        z_bytes = count * avg_bytes
        per_zoom.append({"zoom": z, "tiles": count, "estimated_bytes": z_bytes})
        total_tiles += count
        estimated_bytes += z_bytes
    estimated_range_bytes = int(estimated_bytes * 1.05) + directory_overhead
    if is_local:
        return {
            "transfer_mode": "local_extract",
            "http_range_budget_applied": False,
            "maxzoom": maxzoom,
            "total_tiles": total_tiles,
            "estimated_archive_bytes": estimated_bytes,
            "local_extract_estimate_bytes": estimated_bytes,
            "estimated_range_bytes": 0,
            "range_budget_limit_bytes": None,
            "within_budget": True,
            "overfetch_ratio": 0.0,
            "per_zoom": per_zoom,
        }
    return {
        "transfer_mode": "http_range",
        "http_range_budget_applied": True,
        "maxzoom": maxzoom,
        "total_tiles": total_tiles,
        "estimated_archive_bytes": estimated_bytes,
        "estimated_range_bytes": estimated_range_bytes,
        "range_budget_limit_bytes": budget_limit_bytes,
        "within_budget": estimated_range_bytes <= budget_limit_bytes,
        "overfetch_ratio": 0.05,
        "per_zoom": per_zoom,
    }


def extract_snapshot_date(pmtiles_url):
    """Extract YYYY-MM-DD snapshot date from filename/URL, or None if unavailable.

    Never fabricates today's UTC date as data freshness; build time is stored separately
    in created_at_utc.
    """
    filename = unquote(urlsplit(str(pmtiles_url)).path).replace("\\", "/").split("/")[-1]
    match = re.search(r"(?<!\d)(20[0-9]{2})([0-9]{2})([0-9]{2})(?!\d)", filename)
    if match:
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        try:
            datetime(year, month, day, tzinfo=timezone.utc)
            return f"{year:04d}-{month:02d}-{day:02d}"
        except ValueError:
            return None
    return None


def _clean_ring(ring):
    pts = []
    for pt in ring:
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            try:
                x, y = float(pt[0]), float(pt[1])
            except (TypeError, ValueError):
                continue
            if math.isfinite(x) and math.isfinite(y):
                pts.append((x, y))
    if len(pts) > 1 and pts[0][0] == pts[-1][0] and pts[0][1] == pts[-1][1]:
        pts = pts[:-1]
    return pts


def _ring_signed_area_and_centroid(ring):
    pts = _clean_ring(ring)
    n = len(pts)
    if n == 0:
        return 0.0, None
    if n == 1:
        return 0.0, pts[0]
    if n == 2:
        return 0.0, ((pts[0][0] + pts[1][0]) / 2.0, (pts[0][1] + pts[1][1]) / 2.0)
    # Translate first to avoid subtracting large, nearly equal products for small POIs.
    ox, oy = pts[0]
    pts = [(x - ox, y - oy) for x, y in pts]
    twice_area = 0.0
    cx_acc = 0.0
    cy_acc = 0.0
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        twice_area += cross
        cx_acc += (x0 + x1) * cross
        cy_acc += (y0 + y1) * cross
    area = twice_area * 0.5
    if abs(area) < 1e-15:
        return 0.0, None
    factor = 1.0 / (6.0 * area)
    return area, (ox + cx_acc * factor, oy + cy_acc * factor)


def _point_on_segment(px, py, x0, y0, x1, y1, eps=1e-12):
    cross = (py - y0) * (x1 - x0) - (px - x0) * (y1 - y0)
    if abs(cross) > eps * (abs(x1 - x0) + abs(y1 - y0) + 1.0):
        return False
    return (min(x0, x1) - eps <= px <= max(x0, x1) + eps and
            min(y0, y1) - eps <= py <= max(y0, y1) + eps)


def _point_in_ring(px, py, ring):
    pts = _clean_ring(ring)
    n = len(pts)
    if n < 3:
        return False
    inside = False
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        if _point_on_segment(px, py, x0, y0, x1, y1):
            return True
        if (y0 > py) != (y1 > py):
            x_intersect = x0 + (py - y0) * (x1 - x0) / (y1 - y0)
            if px < x_intersect:
                inside = not inside
    return inside


def _point_in_polygon(px, py, polygon_coords):
    if not polygon_coords:
        return False
    outer = polygon_coords[0]
    if not _point_in_ring(px, py, outer):
        return False
    for hole in polygon_coords[1:]:
        # Strictly inside a hole is outside the polygon.
        pts = _clean_ring(hole)
        n = len(pts)
        if n < 3:
            continue
        on_edge = any(_point_on_segment(px, py, pts[i][0], pts[i][1], pts[(i + 1) % n][0], pts[(i + 1) % n][1])
                      for i in range(n))
        if not on_edge and _point_in_ring(px, py, hole):
            return False
    return True


def _polygon_interior_scan_point(polygon_coords, preferred_y=None):
    outer = _clean_ring(polygon_coords[0])
    if not outer:
        return None
    ys = sorted({p[1] for ring in polygon_coords for p in _clean_ring(ring)})
    min_y, max_y = ys[0], ys[-1]
    candidate_ys = []
    if preferred_y is not None and min_y < preferred_y < max_y:
        candidate_ys.append(preferred_y)
    # Midpoints between consecutive distinct vertex latitudes avoid vertex-touch degeneracy.
    for i in range(len(ys) - 1):
        candidate_ys.append((ys[i] + ys[i + 1]) * 0.5)
    for frac in (0.5, 0.25, 0.75, 0.15, 0.85):
        candidate_ys.append(min_y + (max_y - min_y) * frac)

    all_rings = [_clean_ring(r) for r in polygon_coords if len(_clean_ring(r)) >= 3]
    best_point = None
    best_span = -1.0
    for y in candidate_ys:
        xs = []
        for pts in all_rings:
            n = len(pts)
            for i in range(n):
                x0, y0 = pts[i]
                x1, y1 = pts[(i + 1) % n]
                if (y0 <= y < y1) or (y1 <= y < y0):
                    xs.append(x0 + (y - y0) * (x1 - x0) / (y1 - y0))
        xs.sort()
        for i in range(0, len(xs) - 1, 2):
            span = xs[i + 1] - xs[i]
            mid_x = (xs[i] + xs[i + 1]) * 0.5
            if span > best_span and _point_in_polygon(mid_x, y, polygon_coords):
                best_span = span
                best_point = (mid_x, y)
    return best_point


def _polygon_moments(poly):
    """Accumulate signed first moments before choosing any representative point."""
    area = mx = my = 0.0
    for i, ring in enumerate(poly):
        if not isinstance(ring, list):
            return None
        signed, center = _ring_signed_area_and_centroid(ring)
        if not signed or center is None:
            return None
        weight = -abs(signed) if i else abs(signed)
        area += weight
        mx += weight * center[0]
        my += weight * center[1]
    return (area, mx, my) if area > 0 else None


def _area_and_point(polygons):
    parts = []
    for poly in polygons:
        moments = _polygon_moments(poly) if isinstance(poly, list) else None
        if moments:
            parts.append((*moments, poly))
    if not parts:
        return 0.0, None
    area, mx, my = (math.fsum(p[i] for p in parts) for i in range(3))
    center = (mx / area, my / area)
    if any(_point_in_polygon(*center, poly) for _, _, _, poly in parts):
        return area, center
    # Only fall back after testing the true centroid of the entire geometry.
    for weight, x, y, poly in sorted(parts, key=lambda p: p[0], reverse=True):
        local = (x / weight, y / weight)
        if _point_in_polygon(*local, poly):
            return area, local
        interior = _polygon_interior_scan_point(poly, preferred_y=local[1])
        if interior:
            return area, interior
    return area, None


def _polygon_area_and_point(polygon_coords):
    return _area_and_point([polygon_coords])


def _feature_point(geometry):
    if not isinstance(geometry, dict):
        return None, None
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    if gtype == "Point" and isinstance(coords, list) and len(coords) >= 2:
        try:
            lng, lat = float(coords[0]), float(coords[1])
        except (TypeError, ValueError):
            return None, None
        if math.isfinite(lng) and math.isfinite(lat):
            return (lng, lat), "osm_point_unverified"
    if gtype == "Polygon" and isinstance(coords, list) and coords:
        _, pt = _polygon_area_and_point(coords)
        if pt is not None:
            return pt, "polygon_representative_point"
    if gtype == "MultiPolygon" and isinstance(coords, list) and coords:
        _, best_pt = _area_and_point(coords)
        if best_pt is not None:
            return best_pt, "polygon_representative_point"
    return None, None


def load_shelter_records(path, region_id):
    """Trust only the separate operator-selected register, never feature properties."""
    doc = json.loads(checked_path(path).read_text(encoding="utf-8"))
    if (not isinstance(doc, dict) or doc.get("region_id") != region_id
            or doc.get("crs", "WGS-84") != "WGS-84" or not isinstance(doc.get("records"), list)):
        raise ValueError("Expected a WGS-84 shelter register for the selected region.")
    records, ids = {}, set()
    for row in doc["records"]:
        if not isinstance(row, dict) or row.get("status") != "verified":
            raise ValueError("Shelter status must be verified.")
        for key in ("name", "authority", "record_id", "verified_date"):
            val = row.get(key)
            if (not isinstance(val, str) or not val.strip() or val != val.strip()
                    or val.lower() in {"待核", "待核验", "未核验", "不详", "未知", "unknown", "pending", "n/a", "-"}):
                raise ValueError(f"Missing or invalid shelter {key}.")
        stamp = date.fromisoformat(row["verified_date"])
        if stamp.isoformat() != row["verified_date"] or stamp > date.today():
            raise ValueError("Invalid shelter verification date.")
        for key, bound in (("lng", 180), ("lat", 90)):
            if type(row.get(key)) not in (int, float) or not -bound <= row[key] <= bound:
                raise ValueError(f"Invalid shelter {key}.")
        key = row["name"], round(row["lng"], 6), round(row["lat"], 6)
        identity = row["authority"], row["record_id"]
        if key in records or identity in ids:
            raise ValueError("Ambiguous shelter records.")
        ids.add(identity)
        records[key] = {k: row[k] for k in ("authority", "record_id", "verified_date", "status")}
    return records


def _classify_osm_category(props):
    amenity = str(props.get("amenity", "")).strip().lower()
    healthcare = str(props.get("healthcare", "")).strip().lower()
    emergency = str(props.get("emergency", "")).strip().lower()
    place = str(props.get("place", "")).strip().lower()
    railway = str(props.get("railway", "")).strip().lower()
    cat = str(props.get("category", "")).strip().lower()
    if "water_tank" in {s.strip() for s in emergency.split(";")} or cat == "fire_water_tank":
        return "fire_water_tank", CATEGORY_LABELS["fire_water_tank"]
    if emergency == "shelter" or cat in {"shelter", "emergency_shelter", "unverified_shelter"}:
        return "unverified_shelter", CATEGORY_LABELS["unverified_shelter"]
    if cat in CATEGORY_LABELS:
        return cat, CATEGORY_LABELS[cat]

    if amenity == "hospital" or healthcare == "hospital":
        return "hospital", CATEGORY_LABELS["hospital"]
    if amenity in {"clinic", "doctors"} or healthcare in {"clinic", "centre"}:
        return "clinic", CATEGORY_LABELS["clinic"]
    if amenity == "pharmacy":
        return "pharmacy", CATEGORY_LABELS["pharmacy"]
    if emergency == "assembly_point":
        return "assembly_point", CATEGORY_LABELS["assembly_point"]
    if amenity == "shelter":
        return "weather_shelter", CATEGORY_LABELS["weather_shelter"]
    if amenity == "drinking_water":
        return "drinking_water", CATEGORY_LABELS["drinking_water"]
    if amenity == "fire_station":
        return "fire_station", CATEGORY_LABELS["fire_station"]
    if amenity == "police":
        return "police", CATEGORY_LABELS["police"]
    if railway == "station" or amenity == "bus_station":
        return "transport", CATEGORY_LABELS["transport"]
    if place in {"city", "district", "county", "town", "village"}:
        return place, CATEGORY_LABELS.get(place, "居民点")
    return "landmark", CATEGORY_LABELS["landmark"]


def normalize_poi_item(raw, bbox=None):
    name = str(raw.get("name", "")).strip()
    if not name:
        return None
    try:
        lng = float(raw["lng"])
        lat = float(raw["lat"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (math.isfinite(lng) and math.isfinite(lat) and -180.0 <= lng <= 180.0 and -90.0 <= lat <= 90.0):
        return None
    if bbox is not None:
        min_lon, min_lat, max_lon, max_lat = bbox
        if not (min_lon <= lng <= max_lon and min_lat <= lat <= max_lat):
            return None
    aliases = []
    for alias in raw.get("aliases", []):
        if isinstance(alias, str) and alias.strip() and alias.strip() != name and alias.strip() not in aliases:
            aliases.append(alias.strip())
    cat, cat_label = _classify_osm_category(raw)
    zoom = raw.get("zoom")
    high_detail_cats = {
        "hospital", "clinic", "emergency_shelter", "assembly_point",
        "weather_shelter", "transport", "fire_station", "police",
        "drinking_water", "fire_water_tank",
    }
    if not isinstance(zoom, (int, float)) or not (4 <= zoom <= 17):
        zoom = 14 if cat in high_detail_cats else 12
    # Six decimals can move a validated point out of a very narrow area.
    x, y = round(lng, 6), round(lat, 6)
    if bbox is not None and not (min_lon <= x <= max_lon and min_lat <= y <= max_lat):
        x, y = lng, lat
    item = {
        "name": name,
        "aliases": aliases,
        "category": cat,
        "category_label": cat_label,
        "lng": x,
        "lat": y,
        "zoom": round(float(zoom), 1),
        "coord_precision": str(raw.get("coord_precision") or "landmark_reference").strip(),
    }
    if isinstance(raw.get("note"), str) and raw["note"].strip():
        item["note"] = raw["note"].strip()
    if isinstance(raw.get("osm_tags"), dict) and raw["osm_tags"]:
        item["osm_tags"] = raw["osm_tags"]
    return item


def load_pois_from_geojson(path, bbox=None):
    data = json.loads(checked_path(path).read_text(encoding="utf-8"))
    features = data.get("features", []) if isinstance(data, dict) else []
    items = []
    for feat in features:
        if not isinstance(feat, dict):
            continue
        point, default_precision = _feature_point(feat.get("geometry"))
        if point is None:
            continue
        props = feat.get("properties") or {}
        if not isinstance(props, dict):
            continue
        names = []
        for key in ("name:zh-Hans", "name:zh", "name", "name:zh-Hant", "name:en", "alt_name"):
            val = props.get(key)
            if isinstance(val, str) and val.strip():
                for part in val.split(";"):
                    part = part.strip()
                    if part and part not in names:
                        names.append(part)
        if not names:
            continue
        cat, cat_label = _classify_osm_category(props)
        osm_tags = {
            k: str(props[k]).strip()
            for k in ("amenity", "healthcare", "emergency", "place", "railway")
            if isinstance(props.get(k), str) and props[k].strip()
        }
        note = props.get("note") or props.get("description") or "OSM/GeoJSON 离线参考索引（WGS-84，非精确入口核验）"
        raw_entry = {
            "name": names[0],
            "aliases": names[1:],
            "category": cat,
            "category_label": cat_label,
            "lng": point[0],
            "lat": point[1],
            "coord_precision": default_precision,
            "note": note,
            "osm_tags": osm_tags,
        }
        norm = normalize_poi_item(raw_entry, bbox=bbox)
        if norm:
            items.append(norm)
    return items


def _poi_base_name(name):
    text = str(name or "").strip().lower()
    stripped = re.sub(r"(特别行政区|自治区|自治州|市|县|区|省)$", "", text)
    return stripped if len(stripped) >= 2 else text


def build_poi_index(region_spec, extra_geojson_paths=None, verified_shelters=None):
    bbox = region_spec["bbox"]
    records = {}
    if verified_shelters is not None:
        register = checked_path(verified_shelters)
        if any(register.samefile(checked_path(p)) for p in extra_geojson_paths or []):
            raise ValueError("The official shelter register must be independent of GeoJSON inputs.")
        records = load_shelter_records(register, region_spec["id"])
    merged = []

    def add_item(item):
        if not item:
            return
        new_name = item["name"]
        record = records.get((new_name, item["lng"], item["lat"]))
        if item["category"] == "unverified_shelter" and record:
            item.update(category="emergency_shelter", category_label=CATEGORY_LABELS["emergency_shelter"],
                        verification=record)
        new_base = _poi_base_name(new_name)
        new_names_set = {new_name.lower(), new_base, *(a.lower() for a in item.get("aliases", []))}
        for existing in merged:
            if abs(existing["lng"] - item["lng"]) <= 0.02 and abs(existing["lat"] - item["lat"]) <= 0.02:
                ex_name = existing["name"]
                ex_base = _poi_base_name(ex_name)
                ex_names_set = {ex_name.lower(), ex_base, *(a.lower() for a in existing.get("aliases", []))}
                if new_base == ex_base or (new_name.lower() in ex_names_set) or (ex_name.lower() in new_names_set):
                    # Never transfer verification or water safety between nearby namesakes.
                    if "fire_water_tank" in {existing["category"], item["category"]}:
                        if (existing["lng"], existing["lat"]) != (item["lng"], item["lat"]):
                            continue
                        if item["category"] == "fire_water_tank":
                            existing.clear()
                            existing.update(item)
                        return
                    if "emergency_shelter" in {existing["category"], item["category"]}:
                        if item != existing:
                            continue
                        return
                    for cand in [new_name, *item.get("aliases", [])]:
                        if cand and cand != ex_name and cand not in existing["aliases"]:
                            existing["aliases"].append(cand)
                    return
        merged.append(item)

    for raw in region_spec.get("pois", []):
        add_item(normalize_poi_item(raw, bbox=bbox))
    for preset in region_spec.get("presets", []):
        if preset.get("is_overview"):
            continue
        add_item(normalize_poi_item({
            "name": preset["label"],
            "aliases": preset.get("aliases", []),
            "category": "city",
            "category_label": "预设地标",
            "lng": preset["center"][0],
            "lat": preset["center"][1],
            "zoom": preset.get("zoom", 11),
            "coord_precision": preset.get("coord_precision", "landmark_reference"),
            "note": preset.get("note") or f"{region_spec['name']}内置快速定位参考点（WGS-84）",
        }, bbox=bbox))
    for path in extra_geojson_paths or []:
        for item in load_pois_from_geojson(path, bbox=bbox):
            add_item(item)

    scope_notice = POI_SCOPE_NOTICE
    if extra_geojson_paths:
        scope_notice += "（已合并用户提供的额外 GeoJSON/OSM 参考条目。）"

    return {
        "schema": 1,
        "region_id": region_spec["id"],
        "region_name": region_spec["name"],
        "crs": "WGS-84",
        "epsg": "EPSG:4326",
        "gcj02_warning": WGS84_GCJ02_WARNING,
        "scope_notice": scope_notice,
        "count": len(merged),
        "items": merged,
    }


def resolve_region_spec(args):
    catalog, regions = load_regions_catalog(args.regions_config)

    def preset(key):
        if key not in regions:
            available = ", ".join(sorted(regions))
            raise ValueError(f"Unknown region preset {key!r}. Built-in regions: {available}")
        entry = json.loads(json.dumps(regions[key]))
        entry["bbox"] = validate_bbox(entry["bbox"])
        if key == "zhejiang" and (entry["bbox"] != ZHEJIANG_BBOX or not entry.get("boundary_geojson")):
            raise ValueError("Zhejiang requires the frozen bounds and boundary polygon.")
        return catalog, entry

    if args.region:
        return preset(args.region.strip().lower())

    bbox = parse_bbox_arg(args.bbox)
    name = (args.name or "").strip()
    if not name:
        raise ValueError("--name is required when specifying a custom --bbox.")
    region_id = check_id(args.id if args.id is not None else slugify_region_id(name, bbox))
    match = named_region(name, regions.values()) if args.id is None else None
    alias = match is not None and match["id"] == "zhejiang"
    if bbox == ZHEJIANG_BBOX and (alias or args.id == "zhejiang"):
        return preset("zhejiang")
    if args.id == "zhejiang":
        raise ValueError("The zhejiang ID is reserved for the frozen polygon. Choose a custom ID.")
    if alias or region_id == "zhejiang":
        # A lossy ASCII slug alone cannot claim the frozen identity.
        region_id = custom_zhejiang_id(name, bbox)
    # A midpoint of two seven-decimal endpoints may need eight decimals.
    center = [max(lo, min(hi, round((lo + hi) / 2, 8))) for lo, hi in zip(bbox[:2], bbox[2:])]
    zoom = compute_default_zoom(bbox)
    rec_maxzoom = compute_recommended_maxzoom(bbox, args.budget_bytes)
    en_name = (args.en_name or "").strip() or region_id
    entry = {
        "id": region_id,
        "name": f"{name}（自定义矩形）",
        "en_name": en_name,
        "bbox": bbox,
        "center": center,
        "zoom": zoom,
        "recommended_maxzoom": rec_maxzoom,
        "recommended_maxzoom_reason": f"按自定义范围估算，z{rec_maxzoom} 可落在 1 GiB HTTP Range 预算内。",
        "presets": [
            {
                "id": "overview",
                "label": f"{name}全区",
                "aliases": [name, en_name, "全区", "中心"],
                "center": center,
                "zoom": zoom,
                "is_overview": True,
            }
        ],
        "pois": [
            {
                "name": f"{name}中心",
                "aliases": [name, en_name],
                "category": "landmark",
                "category_label": "区域中心",
                "lng": center[0],
                "lat": center[1],
                "zoom": min(12.0, zoom + 1.5),
                "coord_precision": "landmark_reference",
                "note": "自定义 WGS-84 范围几何中心（公开参考点）",
            }
        ],
    }
    return catalog, entry


def make_source_id(source_url):
    """Share reservations across URL spelling variants and renewed signed query strings."""
    parsed = urlsplit(str(source_url))
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or "\\" in parsed.netloc:
        raise ValueError("Invalid PMTiles source URL.")
    host = parsed.hostname.lower().rstrip(".")
    if ":" in host:
        host = f"[{host}]"
    if parsed.port is not None and parsed.port != {"http": 80, "https": 443}[parsed.scheme]:
        host += f":{parsed.port}"
    # Collapse dot-segments and unreserved percent escapes without disclosing credentials.
    path = re.sub(r"%([a-fA-F0-9]{2})", lambda m: (
        chr(int(m[1], 16)) if re.fullmatch(r"[a-zA-Z0-9._~-]", chr(int(m[1], 16))) else m[0].upper()
    ), parsed.path)
    segments = []
    for segment in path.split("/"):
        if segment == "..":
            if segments:
                segments.pop()
        elif segment not in {"", "."}:
            segments.append(segment)
    base = f"{parsed.scheme}://{host}/" + "/".join(segments)
    digest = hashlib.sha256(base.encode("utf-8")).hexdigest()[:12]
    stem = re.sub(r"[^a-z0-9]+", "-", Path(base.rsplit("/", 1)[-1]).stem.lower()).strip("-")[:24] or "source"
    return f"{stem}-{digest}", base


BUDGET_SEED_SHA256 = "1e3d8e256063ffc77535e6e3fd77716cdc1f3aa7fe5963450be744f31c31617c"
ZHEJIANG_SOURCE_BYTES = 139_407_008_771
ZHEJIANG_LEGACY_FILENAME = "range-budget-20261109-511dcd77251c.json"


def _verified_seed():
    raw = checked_path(BUDGET_SEED_PATH).read_bytes()
    if hashlib.sha256(raw).hexdigest() != BUDGET_SEED_SHA256:
        raise ValueError("Invalid historical Zhejiang range budget seed SHA-256.")
    seed = json.loads(raw)
    if (seed["source_url"] != ZHEJIANG_SOURCE or seed["region_sha256"] != ZHEJIANG_SHA
            or seed["limit_bytes"] != TRANSFER_LIMIT_MAX or seed["baseline_bytes"] != ZHEJIANG_BASELINE
            or seed["remaining_bytes_at_opening"] != TRANSFER_LIMIT_MAX - ZHEJIANG_BASELINE):
        raise ValueError("Invalid historical Zhejiang range budget seed.")
    return seed


def strong_etag(value):
    tag = value.strip() if isinstance(value, str) else ""
    if not re.fullmatch(r'"[\x21\x23-\x7e\x80-\xff]*"', tag):
        raise ValueError("A single strong quoted upstream ETag is required.")
    return tag


def single_header(headers, name, default=None):
    if hasattr(headers, "get_all") and len(headers.get_all(name, [])) > 1:
        raise ValueError(f"Duplicate upstream {name} header.")
    return headers.get(name, default)


def compute_bbox_hash(bbox, boundary_sha256=None):
    valid = validate_bbox(bbox) if bbox is not None else None
    payload = json.dumps({"bbox": valid, "boundary_sha256": boundary_sha256}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def budget_filename(source_id, bbox_hash):
    return f"range-budget-v2-{source_id}-{bbox_hash}.json"


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key in Range ledger.")
        result[key] = value
    return result


def _state_digest(state):
    return hashlib.sha256(json.dumps(state, sort_keys=True, allow_nan=False).encode()).hexdigest()


@contextmanager
def _locked(path, *, create=False):
    """Lock a permanent file, never the JSON inode replaced by a commit."""
    path = checked_path(path)
    created = False
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            handle = path.open("x+b")
            created = True
        except FileExistsError:
            handle = path.open("r+b")
    else:
        handle = path.open("r+b")
    with handle:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield handle, created
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield handle, created
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class RangeBudgetExceeded(RuntimeError):
    """The requested segment would exceed the cumulative reservation limit."""


class PersistentRangeBudget:
    """One scope, lock and schema for both map producers. Reservations never expire."""

    def __init__(self, ledger_dir, source_url, bbox=None, boundary_sha256=None,
                 limit_bytes=TRANSFER_LIMIT_MAX, region_id=None, *, baseline=None, auto_init=True):
        if type(limit_bytes) is not int or not 0 < limit_bytes <= TRANSFER_LIMIT_MAX:
            raise ValueError("Persistent budget limit must be a positive integer at most 1 GiB.")
        source_id, base = make_source_id(source_url)
        if boundary_sha256 is not None:
            if not isinstance(boundary_sha256, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", boundary_sha256):
                raise ValueError("Invalid boundary SHA-256.")
            boundary_sha256 = boundary_sha256.lower()
        self.historical = base == ZHEJIANG_SOURCE and (
            boundary_sha256 == ZHEJIANG_SHA or region_id == "zhejiang"
            or (boundary_sha256 is None and bbox is None)
            or (bbox is not None and validate_bbox(bbox) == ZHEJIANG_BBOX))
        if self.historical:
            if baseline is not None and baseline != ZHEJIANG_BASELINE:
                raise ValueError("Frozen Zhejiang baseline cannot be changed.")
            baseline = _verified_seed()["baseline_bytes"]
            boundary_sha256 = ZHEJIANG_SHA
        if baseline is None:
            baseline = 0
        if type(baseline) is not int or not 0 <= baseline <= limit_bytes:
            raise ValueError("Historical reservation exceeds the requested budget.")
        # The polygon, when present, supersedes the editable display bbox.
        bbox_hash = compute_bbox_hash(None if boundary_sha256 else bbox, boundary_sha256)
        self.scope = dict(source_id=source_id, source_url=base, bbox_hash=bbox_hash,
                          region_sha256=boundary_sha256, limit_bytes=limit_bytes, baseline_bytes=baseline)
        self.baseline = baseline
        self.auto_init = auto_init and not self.historical and baseline == 0
        root = checked_path(ledger_dir or DEFAULT_BUDGET_DIR)
        roots = [root]
        # Both former defaults denote the same frozen scope. Keep the location
        # advertised by ke_plan, and inspect both directories before any contact.
        if self.historical and root in {WORK / "map-budget", WORK / "staging/maps"}:
            roots = [WORK / "staging/maps", WORK / "map-budget"]
        self.path = checked_path(roots[0] / budget_filename(source_id, bbox_hash))
        self.lock_path = self.path.with_suffix(".json.lock")
        names = [f"range-budget-{source_id}-{bbox_hash}.json"]
        if self.historical:
            names.append(ZHEJIANG_LEGACY_FILENAME)
        self.legacy = {f"{i}/{name}": directory / name
                       for i, directory in enumerate(roots) for name in names}
        self.thread_lock = threading.Lock()

    @staticmethod
    def for_scope(ledger_dir, source_url, bbox=None, boundary_sha256=None,
                  limit_bytes=TRANSFER_LIMIT_MAX, region_id=None):
        return PersistentRangeBudget(ledger_dir, source_url, bbox, boundary_sha256, limit_bytes, region_id)

    def _new(self):
        now = datetime.now(timezone.utc).isoformat()
        return dict(schema=2, **self.scope, reserved_bytes=self.baseline, body_bytes_read=0,
                    requests=0, request_count=0, etag_observed=False, observed_etag=None, strong_etag=None,
                    total_length=None, legacy_sha256={}, legacy_unmeasured_reserved_bytes=0,
                    created_at_utc=now, updated_at_utc=now)

    def _validate_state(self, state):
        if not isinstance(state, dict) or type(state.get("schema")) is not int or state["schema"] != 2:
            raise ValueError("Persistent range budget schema is invalid.")
        for key, value in self.scope.items():
            if key not in state or type(state[key]) is not type(value) or state[key] != value:
                raise ValueError(f"Persistent range budget scope mismatch on {key!r}.")
        used = state.get("reserved_bytes")
        if type(used) is not int or not self.baseline <= used <= self.scope["limit_bytes"]:
            raise ValueError("Persistent range budget reserved_bytes is invalid.")
        spent = used - self.baseline
        count = state.get("requests")
        if (type(count) is not int or not 0 <= count <= spent or bool(count) != bool(spent)
                or type(state.get("request_count")) is not int or state["request_count"] != count):
            raise ValueError("Persistent range budget request count is invalid.")
        unmeasured = state.get("legacy_unmeasured_reserved_bytes")
        read = state.get("body_bytes_read")
        if (type(unmeasured) is not int or type(read) is not int
                or not 0 <= unmeasured <= spent or not 0 <= read <= spent - unmeasured):
            raise ValueError("Persistent range budget body_bytes_read is invalid.")
        if not {"observed_etag", "strong_etag", "total_length"} <= state.keys():
            raise ValueError("Missing Range snapshot identity.")
        observed, tag, total = state.get("etag_observed"), state["observed_etag"], state["total_length"]
        if (type(observed) is not bool or state["strong_etag"] != tag
                or (not observed and (read or tag is not None or total is not None))
                or (observed and (not count or tag != strong_etag(tag)
                                  or type(total) is not int or total <= 0))):
            raise ValueError("Persistent range budget ETag or total_length is invalid.")
        return state

    def commit_locked(self, state):
        self._validate_state(state)
        state["updated_at_utc"] = datetime.now(timezone.utc).isoformat()
        sealed = dict(state, state_sha256=_state_digest(state))
        write_json_atomic(self.path, sealed)
        _sync_dir(self.path.parent)

    def _legacy_records(self, locks):
        """Keep the two original ledgers intact. Changes after migration block reuse."""
        rows = {}
        for key, path in self.legacy.items():
            lock = checked_path(path.with_suffix(".json.lock"))
            if not checked_path(path).exists() and not lock.exists():
                continue
            if not path.is_file() or not lock.is_file():
                raise ValueError("Legacy Range budget ledger or lock missing. Restore the original pair.")
            handle, _ = locks.enter_context(_locked(lock))
            # The old Zhejiang writer left its lock empty. The generic writer stamped a NUL.
            marker = b"" if path.name == ZHEJIANG_LEGACY_FILENAME else b"\0"
            if handle.read(2) != marker:
                raise ValueError("Legacy Range budget lock is invalid.")
            rows[key] = path.read_bytes()
        return rows

    def _merge_legacy(self, rows):
        merged = self._new()
        for key, raw in rows.items():
            old = json.loads(raw, object_pairs_hook=_unique_keys)
            if not isinstance(old, dict) or type(old.get("schema")) is not int or old["schema"] != 1:
                raise ValueError("Invalid legacy Range budget schema.")
            zhejiang = self.legacy[key].name == ZHEJIANG_LEGACY_FILENAME
            required = (("region_sha256", "baseline_bytes", "reservation_count") if zhejiang else
                        ("source_id", "bbox_hash", "request_count", "body_bytes_read"))
            if not {"source_url", "limit_bytes", "reserved_bytes", "etag_observed", "observed_etag",
                    "strong_etag", *required} <= old.keys():
                raise ValueError("Incomplete legacy Range budget.")
            for field, value in self.scope.items():
                if field in old and (type(old[field]) is not type(value) or old[field] != value):
                    raise ValueError("Legacy Range budget scope mismatch.")
            if zhejiang and old.get("seed_evidence") != _verified_seed():
                raise ValueError("Unverified legacy Zhejiang seed.")
            count = old["reservation_count" if zhejiang else "request_count"]
            if any(type(old[k]) is not int or old[k] != count
                   for k in ("request_count", "reservation_count", "requests") if k in old):
                raise ValueError("Invalid legacy Range request count.")
            saved = self._new()
            for field in ("reserved_bytes", "body_bytes_read", "etag_observed", "observed_etag",
                          "strong_etag", "total_length"):
                if field in old:
                    saved[field] = old[field]
            saved.update(requests=count, request_count=count)
            if saved["etag_observed"] and "total_length" not in old and self.historical:
                saved["total_length"] = ZHEJIANG_SOURCE_BYTES
            self._validate_state(saved)
            delta = saved["reserved_bytes"] - self.baseline
            # Both former budgets included the exact same seed. Count it only once.
            merged["reserved_bytes"] += delta
            merged["body_bytes_read"] += saved["body_bytes_read"]
            if "body_bytes_read" not in old:
                merged["legacy_unmeasured_reserved_bytes"] += delta
            merged["requests"] += count
            merged["request_count"] += count
            if saved["etag_observed"]:
                self._bind(merged, saved["strong_etag"], saved["total_length"])
        return self._validate_state(merged)

    @contextmanager
    def transaction(self, *, initialize=False, migrate=False):
        with self.thread_lock, ExitStack() as locks:
            # Always acquire the old locks in the same order, then the stable v2
            # lock. Never write an old JSON or use it as an implicit fallback.
            rows = self._legacy_records(locks)
            fingerprints = {k: hashlib.sha256(v).hexdigest() for k, v in rows.items()}
            stamp = _state_digest([self.scope, fingerprints]).encode("ascii")
            create = not checked_path(self.lock_path).exists()
            if create:
                if checked_path(self.path).exists():
                    raise ValueError("Range budget lock missing. Restore the original pair.")
                if not (initialize or migrate or self.auto_init):
                    raise ValueError("Missing range budget. Restore it, use --migrate-budget for verified legacy "
                                     "records, or --init-budget-from-seed only in a fresh workspace.")
                if bool(rows) != migrate:
                    raise ValueError("Legacy Range budget mismatch. Verify the old ledger and use --migrate-budget.")
                if migrate:
                    self._merge_legacy(rows)  # Validate before creating any files.
            handle, created = locks.enter_context(_locked(self.lock_path, create=create))
            marker = handle.read(66)
            if not checked_path(self.path).exists():
                # A failed migration may resume explicitly, only from identical
                # legacy files. Never reconstruct a previously live ledger.
                if not created and not (migrate and rows and marker == b"M" + stamp):
                    raise ValueError("Missing Range budget ledger. Restore the original pair.")
                state = self._merge_legacy(rows) if migrate else self._new()
                state["legacy_sha256"] = fingerprints
                if created:
                    handle.write(b"M" + stamp)
                    handle.flush()
                    os.fsync(handle.fileno())
                self.commit_locked(state)
            else:
                if initialize or migrate:
                    raise ValueError("Persistent budget already exists and will be preserved.")
                if marker not in (b"R" + stamp, b"M" + stamp):
                    raise ValueError("Invalid Range budget lock, scope or legacy reservations.")
                state = json.loads(self.path.read_bytes(), object_pairs_hook=_unique_keys)
                if (not isinstance(state, dict) or state.pop("state_sha256", None) != _state_digest(state)
                        or state.get("legacy_sha256") != fingerprints):
                    raise ValueError("Range budget checksum or legacy reservations changed.")
                self._validate_state(state)
            if marker != b"R" + stamp:
                # Also finish a crash after atomic publication but before the
                # first reservation. A ready marker alone is never sufficient.
                handle.seek(0)
                handle.write(b"R")
                handle.flush()
                os.fsync(handle.fileno())
            yield state

    def initialize_once(self, evidence):
        if self.historical and (self.scope["limit_bytes"] != TRANSFER_LIMIT_MAX or evidence != _verified_seed()):
            raise ValueError("Historical initialization requires the pinned Zhejiang seed.")
        with self.transaction(initialize=True) as state:
            return dict(state)

    def initialize_from_seed(self):
        if not self.historical or self.scope["limit_bytes"] != TRANSFER_LIMIT_MAX:
            raise ValueError("Seed initialization requires the exact frozen Zhejiang scope and limit.")
        return self.initialize_once(_verified_seed())

    def migrate_legacy(self):
        with self.transaction(migrate=True) as state:
            return dict(state)

    def snapshot(self):
        with self.transaction() as state:
            return dict(state)

    def preview_reserved(self):
        """Read a verified commit without initializing anything during a dry run."""
        if (self.auto_init and not self.path.exists() and not self.lock_path.exists()
                and not any(p.exists() or p.with_suffix(".json.lock").exists() for p in self.legacy.values())):
            return 0
        return self.snapshot()["reserved_bytes"]

    def reserve(self, length):
        if type(length) is not int or length <= 0:
            raise ValueError("Reservation length must be a positive integer.")
        with self.transaction() as state:
            if state["reserved_bytes"] + length > state["limit_bytes"]:
                raise RangeBudgetExceeded(
                    f"Cumulative persistent HTTP Range transfer budget ({state['limit_bytes']} bytes) exceeded "
                    f"(already reserved {state['reserved_bytes']} + requested {length})."
                )
            state["reserved_bytes"] += length
            state["requests"] += 1
            state["request_count"] += 1
            self.commit_locked(state)
            return dict(state)

    def record_read(self, body_bytes):
        if type(body_bytes) is not int or body_bytes < 0:
            raise ValueError("body_bytes must be a non-negative integer.")
        with self.transaction() as state:
            state["body_bytes_read"] += body_bytes
            self.commit_locked(state)
            return dict(state)

    @staticmethod
    def _bind(state, etag, total):
        if state["etag_observed"] and (state["strong_etag"] != etag or state["total_length"] != total):
            raise ValueError("Upstream strong ETag or total length changed across extraction requests.")
        state.update(etag_observed=True, strong_etag=etag, observed_etag=etag, total_length=total)

    def observe_etag(self, etag, total):
        etag = strong_etag(etag)
        with self.transaction() as state:
            first = not state["etag_observed"]
            self._bind(state, etag, total)
            if first:
                self.commit_locked(state)
            return dict(state)


class BoundedRangeProxy:
    """HTTP Range proxy backed by PersistentRangeBudget (cumulative <= 1 GiB across restarts)."""

    def __init__(self, source_url, audit_path, limit_bytes=TRANSFER_LIMIT_MAX,
                 segment_bytes=SEGMENT_BYTES, timeout=30, budget=None, bbox=None, boundary_sha256=None,
                 budget_dir=None, region_id=None):
        if type(limit_bytes) is not int or not (0 < limit_bytes <= TRANSFER_LIMIT_MAX):
            raise ValueError("Range budget limit must be > 0 and <= 1 GiB.")
        if type(segment_bytes) is not int or segment_bytes < 1:
            raise ValueError("Invalid Range segment size.")
        parsed = urlsplit(source_url)
        if parsed.scheme not in {"https", "http"}:
            raise ValueError("Remote PMTiles source must use HTTPS (or local test HTTP).")
        if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost"}:
            raise ValueError("Non-loopback PMTiles URL must use HTTPS.")
        self.source_url = parsed._replace(fragment="").geturl()
        self.audit_path = checked_path(audit_path)
        self.limit_bytes = limit_bytes
        self.segment_bytes = min(segment_bytes, SEGMENT_BYTES)
        self.timeout = timeout
        self.lock = threading.Lock()
        if budget is not None:
            if (budget.scope["source_url"] != make_source_id(source_url)[1]
                    or budget.scope["limit_bytes"] != limit_bytes
                    or (boundary_sha256 and budget.scope["region_sha256"] != boundary_sha256.lower())):
                raise ValueError("PersistentRangeBudget does not match proxy source_url or limit_bytes.")
            self.budget = budget
        else:
            self.budget = PersistentRangeBudget.for_scope(
                budget_dir, source_url, bbox=bbox,
                boundary_sha256=boundary_sha256, limit_bytes=limit_bytes, region_id=region_id,
            )
        if self.audit_path in {self.budget.path, self.budget.lock_path, *self.budget.legacy.values(),
                              *(p.with_suffix(".json.lock") for p in self.budget.legacy.values())}:
            raise ValueError("Audit and budget ledger paths must be separate.")
        initial = self.budget.snapshot()
        self.reserved_bytes = initial["reserved_bytes"]
        self.bytes_read = initial["body_bytes_read"]
        self.request_count = initial["request_count"]
        self.this_run_reserved_bytes = 0
        self.this_run_bytes_read = 0
        self.this_run_request_count = 0
        self.error = None
        self.source_bytes = initial["total_length"]
        self.strong_etag = initial["strong_etag"]
        self.server = None
        self.thread = None
        self.audit = None
        tls_context = ssl.create_default_context()

        class TrackedHTTPS(HTTPSHandler):
            def https_open(self, request):
                return self.do_open(HTTPSConnection, request, context=tls_context)

        handlers = [NoRedirect(), HTTPHandler(), TrackedHTTPS()]
        if parsed.hostname in {"127.0.0.1", "localhost"}:
            handlers.append(ProxyHandler({}))
        self.opener = build_opener(*handlers)

    def reserve(self, length):
        with self.lock:
            if self.error:
                raise RuntimeError(self.error)
        try:
            committed = self.budget.reserve(length)
        except (ValueError, RuntimeError, OSError) as exc:
            with self.lock:
                self.error = str(exc)
            raise
        with self.lock:
            self.reserved_bytes = max(self.reserved_bytes, committed["reserved_bytes"])
            self.request_count = max(self.request_count, committed["request_count"])
            self.strong_etag = self.strong_etag or committed["strong_etag"]
            self.this_run_reserved_bytes += length
            self.this_run_request_count += 1
            return self.reserved_bytes

    def fetch_segment(self, start, end):
        if type(start) is not int or type(end) is not int or not 0 <= start <= end < start + self.segment_bytes:
            raise ValueError("Invalid upstream segment.")
        length = end - start + 1
        reserved_after = self.reserve(length)
        req = Request(
            self.source_url,
            headers={
                "Range": f"bytes={start}-{end}",
                "Accept-Encoding": "identity",
                "User-Agent": "KnowledgeEmber-region-map/0.3",
            },
        )
        body = bytearray()
        failure = None
        try:
            if self.strong_etag:
                req.add_header("If-Match", self.strong_etag)
            with self.opener.open(req, timeout=self.timeout) as resp:
                if resp.status != 206:
                    raise ValueError(f"Upstream did not honor HTTP 206 Range request (status={resp.status}).")
                content_range = single_header(resp.headers, "Content-Range", "")
                match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)", content_range)
                if (not match or int(match[1]) != start or int(match[2]) != end or int(match[3]) <= end
                        or single_header(resp.headers, "Content-Encoding", "identity").lower() != "identity"
                        or single_header(resp.headers, "Content-Length", str(length)) != str(length)):
                    raise ValueError(f"Unexpected Content-Range or length: {content_range!r}")
                total = int(match[3])
                bound = self.budget.observe_etag(single_header(resp.headers, "ETag"), total)
                with self.lock:
                    self.source_bytes = total
                    self.strong_etag = bound["strong_etag"]
                # read1 returns partial progress before the next blocking read can time out.
                # The entire segment was durably reserved. Never probe for an extra byte.
                read = getattr(resp, "read1", None) or resp.read
                while len(body) < length:
                    try:
                        chunk = read(length - len(body))
                    except IncompleteRead as exc:
                        body.extend(exc.partial)
                        raise
                    if not chunk:
                        raise ValueError(f"Short Range body: expected {length}, got {len(body)}.")
                    body.extend(chunk)
                return bytes(body), total
        except Exception as exc:
            if isinstance(exc, HTTPError):
                exc.close()
            failure = type(exc).__name__
            with self.lock:
                self.error = self.error or str(exc) or failure
            raise
        finally:
            committed = self.budget.record_read(len(body))
            with self.lock:
                self.bytes_read = max(self.bytes_read, committed["body_bytes_read"])
                self.this_run_bytes_read += len(body)
                if self.audit:
                    self.audit.write(json.dumps({
                        "ts_utc": datetime.now(timezone.utc).isoformat(),
                        "range": [start, end],
                        "bytes": len(body),
                        "failure": failure,
                        "reserved_total": reserved_after,
                        "request_count": committed["request_count"],
                    }) + "\n")
                    self.audit.flush()
                    os.fsync(self.audit.fileno())

    def snapshot(self):
        ledger = self.budget.snapshot()
        with self.lock:
            return {
                "limit_bytes": self.limit_bytes,
                "reserved_bytes": ledger["reserved_bytes"],
                "body_bytes_read": ledger["body_bytes_read"],
                "remaining_bytes": max(0, self.limit_bytes - ledger["reserved_bytes"]),
                "request_count": ledger["request_count"],
                "requests": ledger["requests"],
                "strong_etag": ledger["strong_etag"],
                "total_length": ledger["total_length"],
                "this_run_reserved_bytes": self.this_run_reserved_bytes,
                "this_run_bytes_read": self.this_run_bytes_read,
                "this_run_request_count": self.this_run_request_count,
                "budget_file": str(self.budget.path),
                "source_bytes": ledger["total_length"],
                "failure": self.error,
            }

    def __enter__(self):
        owner = self
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        # Always append audit logs so interrupted or repeated runs remain auditable.
        self.audit = self.audit_path.open("a", encoding="utf-8")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                rng = self.headers.get("Range", "")
                m = re.fullmatch(r"bytes=(0|[1-9][0-9]*)-(0|[1-9][0-9]*)", rng) if len(rng) < 80 else None
                if self.path != "/source.pmtiles" or not m:
                    self.send_error(416, "Closed single byte Range required.")
                    return
                start, end = int(m.group(1)), int(m.group(2))
                if start > end:
                    self.send_error(416, "Invalid byte range.")
                    return
                total_len = end - start + 1
                sent = False
                try:
                    for offset in range(start, end + 1, owner.segment_bytes):
                        seg_end = min(offset + owner.segment_bytes - 1, end)
                        chunk, total_size = owner.fetch_segment(offset, seg_end)
                        if not sent:
                            self.send_response(206)
                            self.send_header("Content-Type", "application/octet-stream")
                            self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
                            self.send_header("Content-Length", str(total_len))
                            self.send_header("Accept-Ranges", "bytes")
                            self.end_headers()
                            sent = True
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except Exception as exc:
                    with owner.lock:
                        if owner.error is None:
                            owner.error = str(exc)
                    if not sent:
                        self.send_error(502, "Bounded Range fetch failed.")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = False  # settle all reservations before closing the audit log
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/source.pmtiles"
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.thread:
            self.thread.join(timeout=5)
        if self.audit:
            self.audit.close()


def file_sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def find_pmtiles_binary(staging=None):
    candidates = []
    if staging:
        candidates.append(Path(staging) / "go-pmtiles-1.31.2" / "pmtiles.exe")
        candidates.append(Path(staging) / "pmtiles.exe")
    candidates.append(WORK / "staging" / "maps" / "go-pmtiles-1.31.2" / "pmtiles.exe")
    for cand in candidates:
        if checked_path(cand).is_file():
            return cand
    found = shutil.which("pmtiles") or shutil.which("pmtiles.exe")
    return Path(found) if found else None


def write_json_atomic(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".ke-region-", delete=False, mode="w", encoding="utf-8"
        ) as fh:
            tmp = Path(fh.name)
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
        tmp = None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _public_budget(info):
    # Never export an audit object wholesale (it can include private paths and error messages).
    fields = ("transfer_mode", "http_range_budget_applied", "maxzoom", "total_tiles",
              "estimated_archive_bytes", "local_extract_estimate_bytes", "estimated_range_bytes",
              "range_budget_limit_bytes", "within_budget", "overfetch_ratio", "per_zoom",
              "reserved_bytes_at_opening", "remaining_bytes_at_opening")
    result = {k: info[k] for k in fields if k in info}
    if "actual_range_guard" in info:
        result["actual_range_guard"] = {
            k: v for k, v in info["actual_range_guard"].items()
            if type(v) is int and (k.endswith("_bytes") or k in {
                "body_bytes_read", "request_count", "this_run_bytes_read", "this_run_request_count"})
        }
    return result


def build_region_manifest(region_spec, args, maxzoom, budget_info, archive_meta=None,
                          boundary_meta=None, poi_meta=None, poi_count=0, batch_id=None):
    archive_name = f"{region_spec['id']}.pmtiles"
    source_str = str(args.pmtiles_url)
    is_local = urlsplit(source_str).scheme not in {"http", "https"}
    prefix = f"batches/{batch_id}/" if batch_id else ""
    manifest = {
        "schema": 1,
        "batch_id": batch_id,
        "region_id": region_spec["id"],
        "name": region_spec["name"],
        "en_name": region_spec.get("en_name", region_spec["id"]),
        "crs": "WGS-84",
        "epsg": "EPSG:4326",
        "gcj02_warning": WGS84_GCJ02_WARNING,
        "poi_scope_notice": POI_SCOPE_NOTICE,
        "archive": prefix + archive_name,
        "boundary_file": prefix + f"{region_spec['id']}-region.geojson",
        "poi_index": None if args.skip_poi else prefix + "poi-index.json",
        "poi_count": 0 if args.skip_poi else poi_count,
        "snapshot_date": extract_snapshot_date(source_str),
        "pmtiles_source": {
            "location": "local_archive" if is_local else make_source_id(source_str)[1],
            "kind": "local_file" if is_local else "http_range",
        },
        "zooms": [0, maxzoom],
        "recommended_maxzoom": region_spec.get("recommended_maxzoom", maxzoom),
        "bbox": region_spec["bbox"],
        "center": region_spec["center"],
        "default_zoom": region_spec["zoom"],
        "presets": [{k: p[k] for k in ("id", "label", "aliases", "center", "zoom", "is_overview",
                                      "coord_precision", "note") if k in p} for p in region_spec["presets"]],
        "range_budget": _public_budget(budget_info),
        "attribution": "© OpenStreetMap contributors · Protomaps Basemap · ODbL 1.0",
        "dry_run": bool(args.dry_run),
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    if archive_meta:
        manifest["output"] = archive_meta
    delivery_unit = {}
    if archive_meta:
        delivery_unit["archive"] = archive_meta
    if boundary_meta:
        delivery_unit["boundary"] = boundary_meta
    if poi_meta:
        delivery_unit["poi_index"] = poi_meta
    if delivery_unit:
        manifest["delivery_unit"] = delivery_unit
    return manifest


def verify_staged_bundle(stage_dir, expected_region_id, expect_poi):
    stage_dir = checked_path(stage_dir)
    manifest = json.loads(checked_path("region-manifest.json", under=stage_dir).read_bytes())
    batch = check_id(manifest.get("batch_id"))
    rid = check_id(expected_region_id)
    if (manifest.get("dry_run") is not False or manifest.get("region_id") != rid
            or manifest.get("crs") != "WGS-84"):
        raise RuntimeError("Invalid production map identity or CRS.")
    bbox = validate_bbox(manifest["bbox"])
    if (any(type(v) not in (int, float) for v in manifest["bbox"]) or manifest["bbox"] != bbox
            or (rid == "zhejiang" and bbox != ZHEJIANG_BBOX)):
        raise RuntimeError("Invalid production map bounds.")

    def in_bounds(point):
        return (isinstance(point, list) and len(point) == 2
                and all(type(v) in (int, float) and bbox[i] <= v <= bbox[i + 2]
                        for i, v in enumerate(point)))

    presets = manifest["presets"]
    if (not isinstance(presets, list) or not presets or not in_bounds(manifest["center"])
            or not all(in_bounds(preset["center"]) for preset in presets)):
        raise RuntimeError("Map center outside the published bounds.")
    files = {
        "archive": ("archive", f"{rid}.pmtiles"),
        "boundary": ("boundary_file", f"{rid}-region.geojson"),
    }
    if expect_poi:
        files["poi_index"] = ("poi_index", "poi-index.json")
    elif manifest["poi_index"] is not None or manifest["poi_count"] != 0:
        raise RuntimeError("Unexpected POI index with --skip-poi.")
    delivery = manifest["delivery_unit"]
    if files.keys() != delivery.keys() or manifest["output"] != delivery["archive"]:
        raise RuntimeError("Incorrect staged delivery unit.")
    for key, (field, filename) in files.items():
        rel = f"batches/{batch}/{filename}"
        item = delivery[key]
        path = checked_path(rel, under=stage_dir)
        if (manifest[field] != rel or item["file"] != rel or item["region_id"] != rid
                or item["batch_id"] != batch or not path.is_file() or path.stat().st_size <= 0
                or item["bytes"] != path.stat().st_size or item["sha256"] != file_sha256(path)):
            raise RuntimeError(f"Staged {key} identity, size or SHA-256 mismatch.")
        if key == "boundary":
            if rid == "zhejiang" and item["sha256"] != ZHEJIANG_SHA:
                raise RuntimeError("Missing frozen Zhejiang boundary")
            json.loads(path.read_bytes())
        elif key == "poi_index":
            doc = json.loads(path.read_bytes())
            if (doc.get("region_id") != rid or doc.get("batch_id") != batch or doc.get("crs") != "WGS-84"
                    or not isinstance(doc.get("items"), list) or type(doc.get("count")) is not int
                    or doc["count"] != len(doc["items"]) or doc["count"] != manifest["poi_count"]
                    or doc["count"] != item["count"]):
                raise RuntimeError("Staged POI identity or count mismatch.")
            if not all(in_bounds([p["lng"], p["lat"]]) for p in doc["items"]):
                raise RuntimeError("POI outside the published bounds.")
    return manifest


def _sync_dir(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write_new(path, payload):
    with checked_path(path).open("xb") as stream:
        if isinstance(payload, bytes):
            stream.write(payload)
        else:
            stream.write((json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode())
        stream.flush()
        os.fsync(stream.fileno())


def prepare_region(args):
    _, region = resolve_region_spec(args)
    rid = region["id"]
    source = str(args.pmtiles_url)
    remote = urlsplit(source).scheme in {"http", "https"}
    if remote:
        make_source_id(source)
    else:
        local = checked_path(source)
        if not args.dry_run and not local.is_file():
            raise FileNotFoundError(f"Local PMTiles source not found: {local}")
    zoom = args.maxzoom if args.maxzoom is not None else int(region.get("recommended_maxzoom", DEFAULT_MAXZOOM))
    info = estimate_tile_budget(region["bbox"], zoom, args.budget_bytes, is_local=not remote)
    output = checked_path(args.output_dir)
    pointer = checked_path("region-manifest.json", under=output)
    batches = checked_path("batches", under=output)
    staging = checked_path(args.staging)
    ledger = checked_path(args.budget_dir)
    if ledger.is_relative_to(output):
        raise ValueError("The private Range ledger must be outside the delivery directory.")
    ref = region.get("boundary_geojson")
    boundary_bytes = (checked_path(ref, under=PROJECT).read_bytes() if ref else
                      (json.dumps(bbox_to_geojson(region["bbox"]), indent=2) + "\n").encode())
    if rid == "zhejiang" and hashlib.sha256(boundary_bytes).hexdigest() != ZHEJIANG_SHA:
        raise ValueError("Frozen Zhejiang boundary differs from trusted polygon")
    if (args.init_budget_from_seed or args.migrate_budget) and (not remote or args.dry_run):
        raise ValueError("Choose an HTTP Range source and a separate offline budget operation.")
    if remote:
        budget = PersistentRangeBudget.for_scope(
            ledger, source, bbox=region["bbox"], region_id=rid, limit_bytes=args.budget_bytes,
            boundary_sha256=hashlib.sha256(boundary_bytes).hexdigest(),
        )
        if budget.path.is_relative_to(output):
            raise ValueError("The private Range ledger must be outside the delivery directory.")
        if args.init_budget_from_seed or args.migrate_budget:
            state = budget.migrate_legacy() if args.migrate_budget else budget.initialize_from_seed()
            return dict(budget_operation="migrated" if args.migrate_budget else "initialized",
                        reserved_bytes=state["reserved_bytes"], network_requests=0)
        reserved = budget.preview_reserved()
        remaining = args.budget_bytes - reserved
        info.update(reserved_bytes_at_opening=reserved, remaining_bytes_at_opening=remaining,
                    within_budget=info["estimated_range_bytes"] <= remaining)
    if args.verified_shelters and args.skip_poi:
        raise ValueError("--verified-shelters cannot be used with --skip-poi.")
    if args.verified_shelters and checked_path(args.verified_shelters).samefile(checked_path(args.regions_config)):
        raise ValueError("Shelter register must be independent of the region catalog.")
    for path in args.poi_geojson:
        checked_path(path)
    poi = None if args.skip_poi else build_poi_index(region, args.poi_geojson, args.verified_shelters)
    count = 0 if poi is None else poi["count"]
    if args.dry_run:
        preview = build_region_manifest(region, args, zoom, info, poi_count=count)
        payload = dict(schema=1, dry_run=True, region_id=rid, name=region["name"],
                       pmtiles_url=preview["pmtiles_source"]["location"], bbox=region["bbox"],
                       recommended_maxzoom=region.get("recommended_maxzoom", zoom),
                       recommended_maxzoom_reason=region.get("recommended_maxzoom_reason"),
                       **info, manifest_preview=preview)
        preview_dir = checked_path(args.dry_run_dir) if args.dry_run_dir else output
        if preview_dir.is_relative_to(batches) or (args.dry_run_dir and preview_dir == output):
            raise ValueError("Choose a separate preview directory outside production batches.")
        write_json_atomic(checked_path("dry-run-budget.json", under=preview_dir), payload)
        if args.dry_run_dir:
            write_json_atomic(checked_path("region-manifest.preview.json", under=preview_dir), preview)
            if poi is not None:
                write_json_atomic(checked_path("poi-index.preview.json", under=preview_dir), poi)
        if poi is not None:
            preview["poi_preview"] = poi
        return preview

    if remote and not info["within_budget"] and not args.allow_over_estimate:
        raise RuntimeError(f"Estimated Range transfer ({info['estimated_range_bytes']:,} bytes) exceeds "
                           f"remaining guard ({remaining:,} bytes). Reduce --maxzoom or shrink --bbox.")
    batch = uuid4().hex
    audit = checked_path(args.audit_out or ledger / "audits" / f"{rid}-{batch}.json")
    if audit.is_relative_to(output) or audit.exists():
        raise ValueError("Use a new private audit file outside the map directory.")
    binary = find_pmtiles_binary(staging)
    if binary is None:
        raise FileNotFoundError("pmtiles CLI not found. Use --dry-run for offline estimation.")
    binary = str(checked_path(binary))
    audit.parent.mkdir(parents=True, exist_ok=True)
    batches.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ke-map-stage-", dir=output) as tmp:
        stage = Path(tmp)
        folder = stage / "batches" / batch
        folder.mkdir(parents=True)

        def metadata(path):
            return dict(file=path.relative_to(stage).as_posix(), region_id=rid, batch_id=batch,
                        bytes=path.stat().st_size, sha256=file_sha256(path))

        boundary = folder / f"{rid}-region.geojson"
        _write_new(boundary, boundary_bytes)
        boundary_meta = metadata(boundary)
        if boundary_meta["sha256"] != hashlib.sha256(boundary_bytes).hexdigest():
            raise RuntimeError("Boundary changed before extraction.")
        poi_meta = None
        if poi is not None:
            poi["batch_id"] = batch
            _write_new(folder / "poi-index.json", poi)
            poi_meta = dict(metadata(folder / "poi-index.json"), count=count)

        archive = folder / f"{rid}.pmtiles"
        options = [str(archive), f"--region={boundary}", f"--maxzoom={zoom}"]
        log = ledger / "audits" / f"range-{rid}-{batch}.jsonl"
        if remote:
            with BoundedRangeProxy(source, log, limit_bytes=args.budget_bytes, budget=budget) as proxy:
                subprocess.run([binary, "extract", proxy.url, *options, "--download-threads=4", "--overfetch=0.05"],
                               check=True)
            if proxy.error:
                raise RuntimeError(proxy.error)
            info["actual_range_guard"] = proxy.snapshot()
        else:
            subprocess.run([binary, "extract", str(local), *options], check=True)

        with checked_path(archive).open("r+b") as handle:
            os.fsync(handle.fileno())
        subprocess.run([binary, "verify", str(archive)], check=True)
        manifest = build_region_manifest(region, args, zoom, info, archive_meta=metadata(archive),
                                         boundary_meta=boundary_meta, poi_meta=poi_meta, poi_count=count, batch_id=batch)
        _write_new(stage / pointer.name, manifest)
        if verify_staged_bundle(stage, rid, not args.skip_poi) != manifest:
            raise RuntimeError("Staged manifest changed before publication.")
        _sync_dir(folder)
        _write_new(audit, dict(manifest=manifest, source=make_source_id(source)[1] if remote else str(local),
                               range_budget=info, range_log=str(log) if remote else None,
                               verified_shelters=str(args.verified_shelters) if args.verified_shelters else None,
                               poi_inputs=[str(p) for p in args.poi_geojson], tool=binary))
        destination = checked_path(batch, under=batches)
        if destination.exists():
            raise FileExistsError(destination)
        # Readers of the previous pointer can finish using an untouched, immutable batch.
        # A crash before the final replace can at worst leave an unreferenced new batch.
        os.rename(folder, destination)
        _sync_dir(batches)
        os.replace(stage / pointer.name, checked_path(pointer))
        _sync_dir(output)
        return manifest


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--regions-config", type=Path, default=REGIONS_CONFIG,
                        help="Path to regions preset catalog (default: config/maps/regions.json).")
    parser.add_argument("--list-regions", action="store_true",
                        help="List built-in Chinese region presets and exit.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--region", type=str,
                       help="Built-in region id (e.g. beijing, sichuan, shanghai, guangdong, zhejiang, chongqing).")
    group.add_argument("--bbox", type=str,
                       help="Custom WGS-84 bounding box: minLon,minLat,maxLon,maxLat.")
    parser.add_argument("--name", type=str, help="Display name for custom --bbox region (e.g. 成都市).")
    parser.add_argument("--id", type=str, help="Optional ASCII slug id for custom --bbox region.")
    parser.add_argument("--en-name", type=str, help="Optional English label for custom --bbox region.")
    parser.add_argument("--maxzoom", type=int, default=None,
                        help="Maximum vector tile zoom 0..15 (default: region recommended_maxzoom within 1 GiB budget).")
    parser.add_argument("--pmtiles-url", type=str, default=DEFAULT_PMTILES_URL,
                        help=f"Protomaps HTTPS URL or local .pmtiles path (default: {DEFAULT_PMTILES_URL}).")
    parser.add_argument("--budget-bytes", type=int, default=TRANSFER_LIMIT_MAX,
                        help="Maximum HTTP Range transfer budget in bytes (default & max: 1 GiB = 1073741824).")
    parser.add_argument("--output-dir", "--destination", dest="output_dir", type=Path,
                        default=WORK / "assets-derived" / "maps-region",
                        help="Directory where verified region-manifest.json, poi-index.json and .pmtiles are published.")
    parser.add_argument("--staging", type=Path, default=WORK / "staging" / "maps",
                        help="Tool lookup directory only. Changing it never resets the Range ledger.")
    parser.add_argument("--budget-dir", type=Path, default=DEFAULT_BUDGET_DIR,
                        help="Stable shared ledger directory (.ke/map-budget, frozen Zhejiang .ke/staging/maps).")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--init-budget-from-seed", action="store_true",
                       help="Initialize the frozen Zhejiang ledger once from its pinned seed and exit offline.")
    modes.add_argument("--migrate-budget", action="store_true",
                       help="Merge verified legacy ledger(s) under lock and exit offline. Keep the old files.")
    parser.add_argument("--audit-out", type=Path,
                        help="New private build audit JSON outside the map output (default: budget-dir/audits/).")
    parser.add_argument("--verified-shelters", type=Path,
                        help="Separate official WGS-84 register JSON: region_id and records with name, lng, lat, "
                             "authority, record_id, verified_date (YYYY-MM-DD) and status=verified.")
    parser.add_argument("--poi-geojson", action="append", type=Path, default=[],
                        help="Optional GeoJSON FeatureCollection file(s) with OSM/POI tags to merge into poi-index.json.")
    parser.add_argument("--skip-poi", action="store_true",
                        help="Skip generating poi-index.json.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Estimate tile/Range budget into dry-run-budget.json without touching production manifests.")
    parser.add_argument("--dry-run-dir", type=Path, default=None,
                        help="Optional isolated preview directory for --dry-run outputs (must differ from --output-dir).")
    parser.add_argument("--allow-over-estimate", action="store_true",
                        help="Allow extraction even when static tile heuristic exceeds budget (runtime 1 GiB proxy cap still holds).")
    return parser


def main(argv=None):
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    for i in reversed(range(len(argv) - 1)):
        if argv[i] == "--bbox" and argv[i + 1].startswith("-"):
            argv[i:i+2] = ["--bbox=" + argv[i+1]]
    args = parser.parse_args(argv)
    if args.list_regions:
        _, regions = load_regions_catalog(args.regions_config)
        summary = [
            {
                "id": r["id"],
                "name": r["name"],
                "bbox": r["bbox"],
                "center": r["center"],
                "zoom": r["zoom"],
                "recommended_maxzoom": r.get("recommended_maxzoom", DEFAULT_MAXZOOM),
                "recommended_maxzoom_reason": r.get("recommended_maxzoom_reason"),
                "presets": len(r.get("presets", [])),
                "pois": len(r.get("pois", [])),
            }
            for r in regions.values()
        ]
        print(json.dumps({"crs": "WGS-84", "regions": summary}, ensure_ascii=False, indent=2))
        return 0
    if not args.region and not args.bbox:
        parser.error("Specify --region <id>, --bbox minLon,minLat,maxLon,maxLat --name <name>, or --list-regions.")
    manifest = prepare_region(args)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"KE region map preparation failed: {exc}", file=sys.stderr)
        sys.exit(1)
