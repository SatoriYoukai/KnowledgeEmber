"""End-to-end verification suite for KE v0.3 Workstream 3:
1. Generic region-parameterized offline maps (prepare-region-map.py + regions.json + map-ui.js WGS-84,
   strict OSM facility semantics, exact polygon centroids, persistent Range budget ledger, atomic publishing)
2. KeWeb --lan-readonly mode, pure-C# offline SVG QR codes, and coding/write isolation
3. KeWeb offline BM25 knowledge retrieval (/api/search) and grounded RAG (/api/ask + /ask/)
   tested strictly against real production repository documents (no synthetic test doc pollution).
"""

import base64
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import quote, urlparse
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
REGION_SCRIPT = ROOT / "scripts" / "prepare-region-map.py"
REGIONS_JSON = ROOT / "config" / "maps" / "regions.json"
MAP_UI_JS = ROOT / "package" / "resources" / "maps" / "map-ui.js"
MAP_HTML = ROOT / "package" / "resources" / "maps" / "index.html"
DEFAULT_KE_WEB_EXE = (ROOT / ".ke" / "staging" / "publish" / "ke-web" / "ke-web.exe").resolve()
KE_WEB_EXE = Path(os.environ.get("KE_WEB_EXE", DEFAULT_KE_WEB_EXE)).resolve()


def _load_region_module():
    spec = importlib.util.spec_from_file_location("prepare_region_map", REGION_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _unused_loopback_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_ke_web(bundle_root, *extra_args, exe=None):
    if exe is None:
        exe = KE_WEB_EXE
    if "--lan-readonly" in extra_args:
        hosts = [host for flag, host in zip(extra_args, extra_args[1:]) if flag in ("--lan-host", "--host")]
        if hosts != ["127.0.0.1"] and not (not hosts and exe == DEFAULT_KE_WEB_EXE
                                           and os.environ.get("KE_WEB_ALLOW_WILDCARD_BIND") == "1"):
            raise ValueError("A wildcard LAN listener requires opt-in and the fixed installation")
    env = dict(os.environ)
    env.update({
        "DOTNET_MULTILEVEL_LOOKUP": "0",
        "ASPNETCORE_URLS": "http://127.0.0.1:0",
    })
    proc = subprocess.Popen(
        [str(exe), "--root", str(bundle_root), "--watch-stdin", *extra_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    q = queue.Queue()
    threading.Thread(target=lambda: q.put(proc.stdout.readline()), daemon=True).start()
    try:
        line = q.get(timeout=45)
        ready = json.loads(line)
        if ready.get("event") != "ready":
            raise RuntimeError(f"Unexpected ready event: {line!r}")
        parsed = urlparse(ready["url"])
        return proc, parsed.port, ready
    except BaseException:
        _stop_ke_web(proc)
        raise


def _stop_ke_web(proc):
    try:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
    except OSError:
        pass
    try:
        code = proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        code = proc.wait(timeout=15)
    finally:
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass
    return code


def _http_request(port, path, method="GET", headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


class GenericRegionMapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ke-v03-region-")
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name).resolve()

    def _args(self, mod, *argv):
        return mod.build_parser().parse_args([
            "--output-dir", str(self.out / "maps"), "--staging", str(self.out / "tools"),
            "--budget-dir", str(self.out / "ledgers"), *map(str, argv),
        ])

    def _publish(self, mod, region="beijing", *extra):
        """Run the real publication path with a tiny local stand-in for the PMTiles CLI."""
        src = self.out / "offline-20261225.pmtiles"
        src.write_bytes(("PMTiles fixture for " + (region or "custom")).encode())
        selection = ["--region", region] if region else []
        args = self._args(mod, *selection, "--pmtiles-url", src, *extra)

        def run(cmd, *, check):
            self.assertTrue(check)
            if cmd[1] == "extract":
                self.assertEqual(Path(cmd[2]), src)
                shutil.copyfile(cmd[2], cmd[3])
            else:
                self.assertEqual(cmd[1], "verify")
                self.assertEqual(Path(cmd[2]).read_bytes(), src.read_bytes())

        with patch.object(mod, "find_pmtiles_binary", return_value=self.out / "fake-cli"), \
                patch.object(mod.subprocess, "run", side_effect=run):
            return mod.prepare_region(args)

    def test_builder_accepts_only_pinned_complete_map_batch(self):
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            import ke_builder as builder
        mod = _load_region_module()
        maps = self.out / "maps"
        for region in ("beijing", "zhejiang"):
            plan = builder.build_plan(disk_gb=32, region=region)
            path = self.out / "plan.json"
            path.write_text(json.dumps(plan), encoding="utf8")
            manifest = self._publish(mod, region, "--maxzoom", plan["inputs"]["region"]["recommended_maxzoom"])
            pin = hashlib.sha256((maps / "region-manifest.json").read_bytes()).hexdigest()
            args = dict(plan_path=path, pool_dir=self.out / "pool", allow_partial=True,
                        map_dir=maps, verify=True, out_dir=self.out / region)
            with self.assertRaises(builder.ke_mirrors.IntegrityError):
                builder.assemble_release(**args, map_sha256="0" * 64)
            result = builder.assemble_release(**args, map_sha256=pin)
            self.assertEqual(result["map_status"], "ready")
            self.assertFalse(result["complete"])
            live = args["out_dir"] / "resources/maps"
            for name in ("manifest.json", "region-manifest.json", manifest["archive"], manifest["poi_index"]):
                item = live / name
                previous = item.read_bytes()
                item.unlink()
                with self.assertRaises(builder.ke_mirrors.IntegrityError):
                    builder.verify_assembled_release(args["out_dir"])
                item.write_bytes(previous)
            (maps / manifest["poi_index"]).write_bytes(b"wrong")
            with self.assertRaises((ValueError, builder.ke_mirrors.IntegrityError)):
                builder.assemble_release(**(args | {"out_dir": self.out / "bad"}), map_sha256=pin)

    def test_zhejiang_id_always_requires_frozen_extent_and_polygon(self):
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            import ke_builder as builder
        mod = _load_region_module()
        bbox = "118.022407,27.0449372,123.3936224,31.1825784"
        for name in ("浙江省", "浙江", "Zhejiang", "浙江全省", "杭州", "杭州市", "Hangzhou",
                     "HANGZHOU", "金华市", "Zhoushan", "嵊泗县"):
            with self.subTest(alias=name):
                info = builder.resolve_region(name, bbox=bbox)
                self.assertEqual(info, builder.resolve_region(name))
                _, spec = mod.resolve_region_spec(self._args(mod, "--bbox", bbox, "--name", name))
                self.assertEqual(info["province_slug"], "zhejiang")
                self.assertEqual(info["province_slug"], spec["id"])
                self.assertEqual(spec["boundary_geojson"], "config/maps/zhejiang-region.geojson")
        for name in ("全省", "全市", "未知地区", "Zhejiang!"):
            _, spec = mod.resolve_region_spec(self._args(mod, "--bbox", bbox, "--name", name))
            self.assertNotEqual(spec["id"], "zhejiang")
            self.assertNotEqual(builder.resolve_region(name, bbox=bbox)["province_slug"], "zhejiang")
        plan = builder.build_plan(disk_gb=32, region="浙江省", bbox=bbox)
        argv = plan["runtime_entrypoints"]["region_map_argv"]
        self.assertEqual(argv[3:5], ["--region", "zhejiang"])
        selectors = ("--bbox", bbox, "--name", "浙江省")
        _, spec = mod.resolve_region_spec(self._args(mod, *selectors))
        self.assertEqual(spec["id"], "zhejiang")
        self.assertTrue(spec["boundary_geojson"])
        manifest = self._publish(mod, None, *selectors, "--id", "zhejiang",
                                 "--maxzoom", plan["inputs"]["region"]["recommended_maxzoom"])
        self.assertEqual(manifest["delivery_unit"]["boundary"]["sha256"], mod.ZHEJIANG_SHA)
        folder = self.out / "maps"
        pointer = folder / "region-manifest.json"
        builder._map_files(folder, mod.file_sha256(pointer), plan)

        # A rectangle with a matching self-reported digest is still not the frozen boundary.
        rectangle = json.dumps(mod.bbox_to_geojson(manifest["bbox"])).encode("utf-8")
        boundary = folder / manifest["boundary_file"]
        boundary.write_bytes(rectangle)
        manifest["delivery_unit"]["boundary"].update(bytes=len(rectangle), sha256=mod.file_sha256(boundary))
        pointer.write_text(json.dumps(manifest), encoding="utf-8")
        plan["inputs"]["region"]["matched"] = False
        with self.assertRaisesRegex(RuntimeError, "frozen Zhejiang"):
            mod.verify_staged_bundle(folder, "zhejiang", True)
        with self.assertRaises((ValueError, builder.ke_mirrors.IntegrityError)):
            builder._map_files(folder, mod.file_sha256(pointer), plan)
        del spec["boundary_geojson"]
        config = self.out / "regions.json"
        config.write_text(json.dumps({"regions": [spec]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "frozen"):
            mod.prepare_region(self._args(mod, *selectors, "--regions-config", config, "--dry-run"))

    def test_custom_zhejiang_rectangle_has_independent_id_and_label(self):
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            import ke_builder as builder
        mod = _load_region_module()
        bbox = "119,28,120,29"
        for name in ("浙江省", "浙江", "Zhejiang", "杭州", "杭州市", "Hangzhou", "浙江全省"):
            info = builder.resolve_region(name, bbox=bbox)
            self.assertTrue(info["custom_bbox"])
            self.assertRegex(info["province_slug"], r"^custom-zhejiang-[0-9a-f]{12}$")
            self.assertIn("自定义矩形", info["province_label"])
            selectors = ("--bbox", bbox, "--name", name)
            with self.assertRaisesRegex(ValueError, "reserved"):
                mod.prepare_region(self._args(mod, *selectors, "--id", "zhejiang", "--dry-run"))
            manifest = self._publish(mod, None, *selectors)
            self.assertEqual(manifest["region_id"], info["province_slug"])
            self.assertIn("自定义矩形", manifest["name"])
            boundary = self.out / "maps" / manifest["boundary_file"]
            self.assertEqual(json.loads(boundary.read_bytes()), mod.bbox_to_geojson(info["bbox"]))

    def test_custom_midpoint_and_overview_cannot_leave_narrow_bbox(self):
        mod = _load_region_module()
        bounds = "1.000001,2,1.0000011,4"
        manifest = self._publish(mod, None, "--bbox", bounds, "--name", "Narrow")
        self.assertEqual(manifest["center"], [1.00000105, 3])
        self.assertEqual(manifest["presets"][0]["center"], manifest["center"])
        folder = self.out / "maps"
        for entry in (manifest, manifest["presets"][0]):
            with patch.dict(entry, center=[1, 3]):
                (folder / "region-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaisesRegex(RuntimeError, "center"):
                    mod.verify_staged_bundle(folder, manifest["region_id"], True)
        poi_file = folder / manifest["poi_index"]
        poi = json.loads(poi_file.read_bytes())
        poi["items"][0]["lng"] = 1
        poi_file.write_text(json.dumps(poi), encoding="utf-8")
        manifest["delivery_unit"]["poi_index"].update(bytes=poi_file.stat().st_size,
                                                      sha256=mod.file_sha256(poi_file))
        (folder / "region-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "POI outside"):
            mod.verify_staged_bundle(folder, manifest["region_id"], True)
        with self.assertRaisesRegex(ValueError, "collapses"):
            mod.parse_bbox_arg("1,2,1.00000001,4")

    def test_regions_catalog_all_9_provinces_coordinates_and_budgets(self):
        mod = _load_region_module()
        data = json.loads(REGIONS_JSON.read_text(encoding="utf-8"))
        self.assertEqual(data["crs"], "WGS-84")
        self.assertIn("GCJ-02", data["gcj02_warning"])
        self.assertIn("landmark_reference", data["poi_scope_notice"])

        regions_by_id = {r["id"]: r for r in data["regions"]}
        expected_9 = ("zhejiang", "beijing", "shanghai", "guangdong", "sichuan", "jiangsu", "hubei", "shaanxi", "chongqing")
        self.assertEqual(set(regions_by_id.keys()), set(expected_9))
        self.assertEqual(sum(len(r["pois"]) for r in data["regions"]), 111)
        self.assertEqual(sum(len(r["presets"]) for r in data["regions"]), 51)

        for rid in expected_9:
            region = regions_by_id[rid]
            rec_z = region.get("recommended_maxzoom")
            self.assertIsInstance(rec_z, int, f"{rid} must declare recommended_maxzoom")
            est = mod.estimate_tile_budget(region["bbox"], rec_z)
            self.assertTrue(
                est["within_budget"],
                f"{rid} default recommended_maxzoom={rec_z} must stay within 1 GiB Range budget",
            )
            min_lon, min_lat, max_lon, max_lat = region["bbox"]
            for preset in region["presets"]:
                x, y = preset["center"]
                self.assertTrue(min_lon <= x <= max_lon and min_lat <= y <= max_lat, preset)
                self.assertEqual(preset["coord_precision"],
                                 "viewport_center" if preset.get("is_overview") else "landmark_reference", preset)
                self.assertTrue(preset["note"].strip(), preset)
            for poi in region["pois"]:
                self.assertEqual(poi.get("coord_precision"), "landmark_reference", f"{rid}/{poi['name']}")
                self.assertTrue(poi["note"].strip(), poi)
                self.assertNotIn(poi["category"], {"shelter", "emergency_shelter"}, poi)
                self.assertNotIn("避难场所", poi["name"], f"Unverified shelter title forbidden in {rid}/{poi['name']}")
                self.assertTrue(min_lon <= poi["lng"] <= max_lon and min_lat <= poi["lat"] <= max_lat,
                                f"{rid}/{poi['name']} outside bbox")

        # Verify specific coordinate & alias fixes from audit-A BLOCKER-3 / MAJOR-16.
        bj_pois = {p["name"]: p for p in regions_by_id["beijing"]["pois"]}
        self.assertFalse(any("奥林匹克公园" in n or "鸟巢" in n for n in bj_pois))
        self.assertNotIn("密云水库", bj_pois["密云区"]["aliases"])

        sh_pois = {p["name"]: p for p in regions_by_id["shanghai"]["pois"]}
        self.assertNotIn("陆家嘴", sh_pois["浦东新区"]["aliases"])
        sh_presets = {p["id"]: p for p in regions_by_id["shanghai"]["presets"]}
        self.assertNotIn("陆家嘴", sh_presets["pudong"]["aliases"])
        self.assertNotIn("徐汇", sh_presets["puxi"]["aliases"])
        self.assertNotIn("闵行", sh_presets["hongqiao"]["aliases"])

        zj_pois = {p["name"]: p for p in regions_by_id["zhejiang"]["pois"]}
        self.assertAlmostEqual(zj_pois["浙江省人民医院（朝晖院区）"]["lng"], 120.16381, places=5)
        self.assertAlmostEqual(zj_pois["浙江省人民医院（朝晖院区）"]["lat"], 30.28758, places=5)

        hb_pois = {p["name"]: p for p in regions_by_id["hubei"]["pois"]}
        self.assertAlmostEqual(hb_pois["华中科技大学同济医学院附属协和医院"]["lng"], 114.26926, places=5)
        self.assertAlmostEqual(hb_pois["华中科技大学同济医学院附属协和医院"]["lat"], 30.58665, places=5)

        cq_pois = {p["name"]: p for p in regions_by_id["chongqing"]["pois"]}
        self.assertAlmostEqual(cq_pois["重庆北站"]["lng"], 106.54727, places=5)
        self.assertAlmostEqual(cq_pois["重庆北站"]["lat"], 29.61232, places=5)

    def test_dry_run_never_overwrites_production_manifest_or_poi(self):
        dest = self.out / "prod-dir"
        dest.mkdir()
        sentinel_manifest = '{"region_id":"zhejiang","dry_run":false,"sentinel":"keep-me"}\n'
        sentinel_poi = '{"region_id":"zhejiang","count":1,"items":[{"name":"SENTINEL"}]}\n'
        (dest / "region-manifest.json").write_text(sentinel_manifest, encoding="utf-8")
        (dest / "poi-index.json").write_text(sentinel_poi, encoding="utf-8")

        res = subprocess.run(
            [
                sys.executable, "-B", str(REGION_SCRIPT), "--budget-dir", str(self.out / "ledger"),
                "--region", "beijing",
                "--pmtiles-url", "https://build.protomaps.com/20261225.pmtiles",
                "--output-dir", str(dest),
                "--dry-run",
            ],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        stdout_preview = json.loads(res.stdout)
        self.assertEqual(stdout_preview["region_id"], "beijing")
        self.assertEqual(stdout_preview["snapshot_date"], "2026-12-25")
        self.assertTrue(stdout_preview["dry_run"])
        self.assertTrue((dest / "dry-run-budget.json").is_file())
        # Production manifest and POI MUST remain byte-for-byte untouched!
        self.assertEqual((dest / "region-manifest.json").read_text(encoding="utf-8"), sentinel_manifest)
        self.assertEqual((dest / "poi-index.json").read_text(encoding="utf-8"), sentinel_poi)
        self.assertFalse((dest / "beijing-region.geojson").exists())

        # Empty output dir + --dry-run must NOT emit formal region-manifest.json or poi-index.json
        fresh = self.out / "fresh-dryrun"
        res_sc = subprocess.run(
            [
                sys.executable, "-B", str(REGION_SCRIPT), "--budget-dir", str(self.out / "ledger"),
                "--region", "sichuan",
                "--output-dir", str(fresh),
                "--dry-run",
            ],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        sc_preview = json.loads(res_sc.stdout)
        self.assertEqual(sc_preview["zooms"], [0, 12], "Sichuan defaults to recommended_maxzoom=12")
        self.assertTrue(sc_preview["range_budget"]["within_budget"])
        self.assertTrue((fresh / "dry-run-budget.json").is_file())
        self.assertFalse((fresh / "region-manifest.json").exists())
        self.assertFalse((fresh / "poi-index.json").exists())

    def test_osm_semantics_polygon_centroid_and_null_snapshot_date(self):
        mod = _load_region_module()
        # MINOR-5: unparseable snapshot date returns None (never today's UTC date)
        self.assertIsNone(mod.extract_snapshot_date("C:/offline/custom-basemap.pmtiles"))
        self.assertIsNone(mod.extract_snapshot_date("C:/20260101/unknown.pmtiles"))
        self.assertIsNone(mod.extract_snapshot_date(r"C:\20260101\unknown.pmtiles"))
        self.assertIsNone(mod.extract_snapshot_date("https://a.invalid/20261109/unknown.pmtiles?day=20260101#20261225"))
        self.assertIsNone(mod.extract_snapshot_date("https://example.com/20261399.pmtiles"))
        self.assertEqual(mod.extract_snapshot_date("https://build.protomaps.com/20261225.pmtiles"), "2026-12-25")

        # Concave U-shaped polygon whose arithmetic centroid falls OUTSIDE the ring
        u_poly = [[
            [113.20, 23.10], [113.25, 23.10], [113.25, 23.15], [113.24, 23.15],
            [113.24, 23.11], [113.21, 23.11], [113.21, 23.15], [113.20, 23.15],
            [113.20, 23.10],
        ]]
        extra_geojson = self.out / "osm-semantics.geojson"
        extra_geojson.write_text(json.dumps({
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [113.28, 23.13]},
                    "properties": {"name:zh-Hans": "广州市演练医院", "amenity": "hospital"},
                },
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[113.30, 23.12], [113.31, 23.12], [113.31, 23.13], [113.30, 23.13], [113.30, 23.12]]],
                    },
                    "properties": {"name": "珠江应急集合广场", "emergency": "assembly_point"},
                },
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [113.29, 23.14]},
                    "properties": {"name": "公交雨棚遮蔽处", "amenity": "shelter"},
                },
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [113.27, 23.15]},
                    "properties": {"name": "未核验临时棚", "emergency": "shelter"},
                },
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [113.26, 23.16]},
                    "properties": {
                        "name": "自报核验甲",
                        "emergency": "shelter",
                        "category": "emergency_shelter",
                        "category_label": "应急避难场所",
                        "verification_source": "待核",
                        "verified": True,
                        "authority": "某市应急管理局",
                        "verified_authority": "某市应急管理局",
                        "verified_date": "2026-12-01",
                    },
                },
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [113.25, 23.12]},
                    "properties": {"name": "消防水池一号", "emergency": "water_tank", "category": "drinking_water",
                                   "category_label": "饮用水源", "amenity": "drinking_water"},
                },
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [113.24, 23.12]},
                    "properties": {"name": "直饮水点一号", "amenity": "drinking_water"},
                },
                {
                    "type": "Feature",
                    "geometry": {"type": "Polygon", "coordinates": u_poly},
                    "properties": {"name": "凹形公园广场", "emergency": "assembly_point"},
                },
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [[[113.10, 23.00], [113.101, 23.00], [113.101, 23.001], [113.10, 23.001], [113.10, 23.00]]],
                            [[[113.32, 23.12], [113.36, 23.12], [113.36, 23.16], [113.32, 23.16], [113.32, 23.12]]],
                        ],
                    },
                    "properties": {"name": "多块园区测试点", "amenity": "hospital"},
                },
            ],
        }, ensure_ascii=False), encoding="utf-8")

        items = {item["name"]: item for item in mod.load_pois_from_geojson(extra_geojson, bbox=[113.0, 22.9, 113.6, 23.4])}
        # BLOCKER-3 strict category separation
        self.assertEqual(items["广州市演练医院"]["category"], "hospital")
        self.assertEqual(items["珠江应急集合广场"]["category"], "assembly_point")
        self.assertEqual(items["珠江应急集合广场"]["category_label"], "应急集合点")
        self.assertEqual(items["公交雨棚遮蔽处"]["category"], "weather_shelter")
        self.assertEqual(items["公交雨棚遮蔽处"]["category_label"], "遮蔽设施")
        for name in ("未核验临时棚", "自报核验甲"):
            self.assertEqual(items[name]["category"], "unverified_shelter")
            self.assertNotIn("避难场所", items[name]["category_label"])
            self.assertNotIn("verification", items[name])
        self.assertEqual(items["消防水池一号"]["category"], "fire_water_tank")
        self.assertEqual(items["消防水池一号"]["category_label"], "消防储水设施")
        self.assertEqual(items["直饮水点一号"]["category"], "drinking_water")
        self.assertEqual(items["直饮水点一号"]["category_label"], "饮用水源")

        # MINOR-4 exact Shoelace centroid for rectangle (113.305, 23.125), eliminating 151 m bias
        self.assertAlmostEqual(items["珠江应急集合广场"]["lng"], 113.305, places=6)
        self.assertAlmostEqual(items["珠江应急集合广场"]["lat"], 23.125, places=6)
        # Concave U-polygon representative point MUST lie inside the polygon
        u_item = items["凹形公园广场"]
        self.assertTrue(mod._point_in_polygon(u_item["lng"], u_item["lat"], u_poly),
                        f"Concave polygon representative point {u_item['lng']},{u_item['lat']} fell outside polygon")
        # The second component has 1600 times the area, but the smaller one still contributes.
        self.assertAlmostEqual(items["多块园区测试点"]["lng"], (113.1005 + 1600 * 113.34) / 1601, places=6)
        self.assertAlmostEqual(items["多块园区测试点"]["lat"], (23.0005 + 1600 * 23.14) / 1601, places=6)

        # Verify local PMTiles dry-run reports snapshot_date=None and transfer_mode=local_extract
        local_preview_dir = self.out / "local-preview"
        res = subprocess.run(
            [
                sys.executable, "-B", str(REGION_SCRIPT), "--budget-dir", str(self.out / "ledger"),
                "--bbox", "113.0,22.9,113.6,23.4",
                "--name", "广州核心区",
                "--id", "gz-core",
                "--pmtiles-url", str(self.out / "custom-local.pmtiles"),
                "--poi-geojson", str(extra_geojson),
                "--output-dir", str(self.out / "local-out"),
                "--dry-run-dir", str(local_preview_dir),
                "--dry-run",
            ],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        preview = json.loads(res.stdout)
        self.assertIsNone(preview["snapshot_date"])
        self.assertTrue(preview["created_at_utc"])
        self.assertEqual(preview["range_budget"]["transfer_mode"], "local_extract")
        self.assertFalse(preview["range_budget"]["http_range_budget_applied"])
        self.assertTrue(preview["range_budget"]["within_budget"])
        self.assertTrue((local_preview_dir / "poi-index.preview.json").is_file())

    def test_polygon_moments_subtract_holes_before_multipolygon_weighting(self):
        mod = _load_region_module()

        def square(x, y, side):
            return [[x, y], [x + side, y], [x + side, y + side], [x, y + side], [x, y]]

        outer, hole = square(0, 0, 10), square(1, 1, 2)
        for ring in (hole, hole[::-1]):
            poly = [outer, ring]
            point, _ = mod._feature_point({"type": "Polygon", "coordinates": poly})
            self.assertEqual(point, (5.125, 5.125))
            # The weighted centroid of the disjoint parts still lies in the first polygon.
            second = [square(11, 3, 2)]
            point, _ = mod._feature_point({"type": "MultiPolygon", "coordinates": [second, poly]})
            self.assertAlmostEqual(point[0], (96 * 5.125 + 4 * 12) / 100)
            self.assertAlmostEqual(point[1], (96 * 5.125 + 4 * 4) / 100)

        # Neither the center of a donut nor the mean of two widely separated islands is usable.
        donut = [outer, square(4, 4, 2)]
        point, _ = mod._feature_point({"type": "Polygon", "coordinates": donut})
        self.assertTrue(mod._point_in_polygon(*point, donut))
        islands = [[outer], [square(20, 0, 10)]]
        point, _ = mod._feature_point({"type": "MultiPolygon", "coordinates": islands})
        self.assertTrue(any(mod._point_in_polygon(*point, island) for island in islands))

    def test_shelter_upgrade_requires_an_independent_matching_record(self):
        mod = _load_region_module()
        geo = self.out / "shelters.geojson"
        table = self.out / "review.json"
        record = {"name": "演练甲", "lng": 116.51, "lat": 39.91, "authority": "演练核查机构",
                  "record_id": "TEST-1", "verified_date": "2026-01-01", "status": "verified"}
        geo.write_text(json.dumps({
            "type": "FeatureCollection",
            "region_id": "beijing", "records": [record],
            "features": [
                {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lng, record["lat"]]},
                 "properties": {**record, "name": name, "emergency": "shelter",
                                "verification_source": "待核", "verified": True, "verification": record}}
                for name, lng in (("演练甲", 116.51), ("演练甲", 116.61), ("演练乙", 116.51))
            ],
        }), encoding="utf-8")

        def preview(*extra):
            args = self._args(mod, "--region", "beijing", "--poi-geojson", geo, "--dry-run", *extra)
            return [item for item in mod.prepare_region(args)["poi_preview"]["items"]
                    if item["name"].startswith("演练")]

        plain = preview()
        self.assertEqual(len(plain), 3)
        self.assertTrue(all(p["category"] == "unverified_shelter" for p in plain))
        self.assertTrue(all("verification" not in p for p in plain))
        # A dual-purpose file cannot certify its own GeoJSON records.
        with self.assertRaisesRegex(ValueError, "independent"):
            preview("--verified-shelters", geo)
        review = {"region_id": "beijing", "records": [record]}
        table.write_text(json.dumps(review), encoding="utf-8")
        items = preview("--verified-shelters", table)
        self.assertEqual(len(items), 3)
        for item in items:
            if item["name"] == record["name"] and item["lng"] == record["lng"]:
                self.assertEqual(item["category"], "emergency_shelter")
                for key in ("authority", "record_id", "verified_date", "status"):
                    self.assertEqual(item["verification"][key], record[key])
            else:
                self.assertEqual(item["category"], "unverified_shelter")
        for invalid in ({**review, "region_id": "shanghai"},
                        *({**review, "records": [{**record, key: value}]} for key, value in
                          (("authority", ""), ("record_id", None), ("verified_date", "2026-02-30"), ("status", "pending")))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                table.write_text(json.dumps(invalid), encoding="utf-8")
                preview("--verified-shelters", table)

    def test_persistent_range_budget_accumulates_across_process_restarts_and_appends_audit(self):
        mod = _load_region_module()
        with self.assertRaises(ValueError):
            mod.estimate_tile_budget([115.4, 39.4, 117.5, 41.0], 12, budget_limit_bytes=1024**3 + 1)

        payload = b"ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        upstream_calls = []

        class RangeHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                upstream_calls.append(self.headers["Range"])
                rng = self.headers["Range"].removeprefix("bytes=")
                s, e = map(int, rng.split("-"))
                chunk = payload[s:e + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {s}-{e}/{len(payload)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("ETag", '"ke-v03-etag"')
                self.end_headers()
                self.wfile.write(chunk)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{srv.server_port}/test-20261225.pmtiles"
            audit_path = self.out / "ledger-dir" / "audit.jsonl"
            ledger = self.out / "stable"
            bbox = [115.42, 39.44, 117.51, 41.06]

            # Run 1: reserve 5 bytes (limit 8) in process 1
            with mod.BoundedRangeProxy(url, audit_path, limit_bytes=8, bbox=bbox, budget_dir=ledger) as proxy1:
                data1, total = proxy1.fetch_segment(0, 4)
                self.assertEqual(data1, b"ABCDE")
                self.assertEqual(total, len(payload))
                snap1 = proxy1.snapshot()
                self.assertEqual(snap1["reserved_bytes"], 5)
                self.assertEqual(snap1["request_count"], 1)

            # Run 2 in a SEPARATE subprocess: reserve 2 more bytes -> cumulative 7, request_count=2
            sub_code = "\n".join([
                "import importlib.util, json, sys",
                "spec = importlib.util.spec_from_file_location('m', sys.argv[1])",
                "m = importlib.util.module_from_spec(spec)",
                "spec.loader.exec_module(m)",
                "bbox = [115.42, 39.44, 117.51, 41.06]",
                "with m.BoundedRangeProxy(sys.argv[2], sys.argv[3], limit_bytes=8, bbox=bbox, budget_dir=sys.argv[4]) as p:",
                "    d, _ = p.fetch_segment(5, 6)",
                "    assert d == b'FG'",
                "    print(json.dumps(p.snapshot()))",
            ])
            sub_res = subprocess.run(
                [sys.executable, "-B", "-c", sub_code, str(REGION_SCRIPT), url, str(audit_path), str(ledger)],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            snap2 = json.loads(sub_res.stdout)
            self.assertEqual(snap2["reserved_bytes"], 7, "Restarted process must accumulate rather than reset budget")
            self.assertEqual(snap2["request_count"], 2)
            self.assertEqual(snap2["this_run_reserved_bytes"], 2)

            # Run 3: requesting 2 more bytes (7 + 2 = 9 > 8) MUST be rejected BEFORE hitting upstream
            calls_before = len(upstream_calls)
            with mod.BoundedRangeProxy(url + "#new", self.out / "other-run" / "audit.jsonl",
                                       limit_bytes=8, bbox=bbox, budget_dir=ledger) as proxy3:
                with self.assertRaises(RuntimeError):
                    proxy3.fetch_segment(7, 8)
                self.assertEqual(len(upstream_calls), calls_before, "Over-budget request must not contact upstream")
                self.assertEqual(proxy3.snapshot()["reserved_bytes"], 7)

            # Audit log opened in append mode must retain records from BOTH Run 1 and Run 2
            audit_lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(audit_lines), 2)
            self.assertEqual(audit_lines[0]["reserved_total"], 5)
            self.assertEqual(audit_lines[1]["reserved_total"], 7)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=5)

    def test_canonical_source_scope_and_historical_seed_are_independent_of_staging(self):
        mod = _load_region_module()
        source = "https://build.protomaps.com/20261109.pmtiles"
        alias = "HTTPS://BUILD.Protomaps.COM:443/20261109.pmtiles#run-two"
        boundary = "511dcd77251c13c1d3a9ffb98d3648ec5e9ff42c917d33b16f2041cd6c8f8936"
        self.assertEqual(mod.make_source_id(source)[0], mod.make_source_id(alias)[0])
        self.assertEqual(mod.make_source_id("http://localhost/a.pmtiles")[0],
                         mod.make_source_id("HTTP://LOCALHOST:80/a.pmtiles#test")[0])
        self.assertNotEqual(mod.make_source_id("https://maps.invalid:444/a.pmtiles")[0],
                            mod.make_source_id("https://maps.invalid/a.pmtiles")[0])
        self.assertEqual(mod.DEFAULT_BUDGET_DIR, ROOT / ".ke" / "map-budget")
        with patch.object(mod, "DEFAULT_BUDGET_DIR", self.out / "persistent"):
            with patch.object(mod, "build_opener") as opener, self.assertRaisesRegex(ValueError, "Missing range budget"):
                mod.BoundedRangeProxy(alias, self.out / "one" / "audit.jsonl", boundary_sha256=boundary).fetch_segment(0, 3)
            opener.return_value.open.assert_not_called()
            self.assertFalse(mod.DEFAULT_BUDGET_DIR.exists())
            args = self._args(mod, "--region", "zhejiang", "--pmtiles-url", alias, "--init-budget-from-seed",
                              "--budget-dir", mod.DEFAULT_BUDGET_DIR)
            with patch.object(mod, "build_opener") as opener:
                self.assertEqual(mod.prepare_region(args)["network_requests"], 0)
                with self.assertRaises(ValueError):
                    mod.prepare_region(args)
                opener.assert_not_called()
            first = mod.BoundedRangeProxy(alias, self.out / "one" / "audit.jsonl", boundary_sha256=boundary)
            self.assertEqual(first.budget.path.parent, self.out / "persistent")
            self.assertEqual(first.snapshot()["reserved_bytes"], 88_279_012)
            self.assertEqual(first.snapshot()["remaining_bytes"], 985_462_812)
            first.reserve(7)
            second = mod.BoundedRangeProxy(source, self.out / "two" / "audit.jsonl", boundary_sha256=boundary)
            self.assertEqual(first.budget.path, second.budget.path)
            self.assertEqual(second.snapshot()["reserved_bytes"], 88_279_019)
            explicit = mod.PersistentRangeBudget.for_scope(None, source + "?token=renewed", region_id="zhejiang")
            self.assertEqual(explicit.path, first.budget.path)
            self.assertEqual(explicit.snapshot()["reserved_bytes"], 88_279_019)
            with self.assertRaises(RuntimeError):
                second.reserve(985_462_806)

            # Budget previews must include the existing reservation without initializing files.
            def preview(ledger):
                args = self._args(mod, "--region", "zhejiang", "--pmtiles-url", alias,
                                  "--dry-run", "--budget-dir", ledger)
                return mod.prepare_region(args)["range_budget"]

            fresh = self.out / "fresh-budget"
            with self.assertRaisesRegex(ValueError, "Missing range budget"):
                preview(fresh)
            self.assertFalse(fresh.exists())
            reopened = preview(first.budget.path.parent)
            self.assertEqual(reopened["reserved_bytes_at_opening"], 88_279_019)
            self.assertEqual(reopened["remaining_bytes_at_opening"], 985_462_805)
            self.assertEqual(reopened["within_budget"], reopened["estimated_range_bytes"] <= 985_462_805)
            first.budget.path.unlink()
            with self.assertRaises(ValueError):
                preview(first.budget.path.parent)
            with self.assertRaises(ValueError):
                second.budget.snapshot()

    def test_invalid_seed_or_corrupt_legacy_ledger_fails_before_contact(self):
        mod = _load_region_module()
        seed = json.loads((REGIONS_JSON.parent / "map-range-budget-seed.json").read_text(encoding="utf-8"))
        seed_file = self.out / "seed.json"
        url = seed["source_url"]

        def open_proxy():
            return mod.BoundedRangeProxy(url, self.out / "audit.jsonl", budget_dir=self.out / "ledger",
                                         boundary_sha256=seed["region_sha256"])

        with patch.object(mod, "BUDGET_SEED_PATH", seed_file), patch.object(mod, "build_opener") as opener:
            for bad in (None, "{", "{}", json.dumps({**seed, "baseline_bytes": 0}),
                        json.dumps({**seed, "region_sha256": "0" * 64}),
                        json.dumps({**seed, "remaining_bytes_at_opening": 985_462_813})):
                if bad is not None:
                    seed_file.write_text(bad, encoding="utf-8")
                with self.subTest(bad=bad), self.assertRaises((ValueError, OSError)):
                    open_proxy().fetch_segment(0, 3)
                opener.return_value.open.assert_not_called()

            seed_file.write_bytes((REGIONS_JSON.parent / "map-range-budget-seed.json").read_bytes())
            mod.PersistentRangeBudget.for_scope(self.out / "ledger", url,
                                                boundary_sha256=seed["region_sha256"]).initialize_from_seed()
            budget = open_proxy().budget
            state = budget.snapshot()
            for bad in ("{", json.dumps({**state, "reserved_bytes": 0}),
                        json.dumps({**state, "body_bytes_read": state["reserved_bytes"] + 1}),
                        json.dumps({**state, "reserved_bytes": state["limit_bytes"] + 1}),
                        json.dumps({**state, "body_bytes_read": -1}),
                        json.dumps({**state, "request_count": True})):
                budget.path.write_text(bad, encoding="utf-8")
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    open_proxy().fetch_segment(0, 3)
                self.assertEqual(budget.path.read_text(encoding="utf-8"), bad)
                opener.return_value.open.assert_not_called()

    def test_range_proxy_exact_byte_accounting_on_success_and_failures(self):
        mod = _load_region_module()

        class Response:
            def __init__(self, status=206, content_range="bytes 0-3/8", etag='"first"', body=b"ABCDE", error=None):
                self.status = status
                self.headers = {"Content-Range": content_range, "Content-Length": "4"}
                if etag is not None:
                    self.headers["ETag"] = etag
                self.body, self.error, self.consumed = body, error, 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                pass

            def read(self, n=-1):
                if n <= 0 or n > 4 - self.consumed:
                    raise AssertionError(f"Attempted to read {n} bytes after {self.consumed} of 4")
                if not self.body and self.error:
                    raise self.error
                part, self.body = self.body[:n], self.body[n:]
                self.consumed += len(part)
                return part

            read1 = read

        def proxy(name, limit=4):
            return mod.BoundedRangeProxy("http://127.0.0.1/source.pmtiles", self.out / name / "audit.jsonl",
                                         budget_dir=self.out / name / "ledger", limit_bytes=limit)

        for name, response, expected in (
            ("exact", Response(), 4), ("200", Response(status=200), 0),
            ("wrong-range", Response(content_range="bytes 1-4/8"), 0),
            ("missing-etag", Response(etag=None), 0), ("empty-etag", Response(etag=""), 0),
            ("weak", Response(etag=' W/"first" '), 0), ("lowercase-weak", Response(etag='w/"x"'), 0),
            ("bare", Response(etag='first'), 0), ("multiple", Response(etag='"first", "second"'), 0),
            ("short", Response(body=b"AB"), 2), ("timeout", Response(body=b"ABC", error=TimeoutError()), 3),
        ):
            p = proxy(name)
            with self.subTest(name=name), patch.object(p.opener, "open", return_value=response):
                if name == "exact":
                    self.assertEqual(p.fetch_segment(0, 3), (b"ABCD", 8))
                else:
                    with self.assertRaises((ValueError, OSError, RuntimeError, http.client.HTTPException)):
                        p.fetch_segment(0, 3)
                self.assertEqual(response.consumed, expected)
                self.assertEqual(p.snapshot()["this_run_bytes_read"], expected)
                state = json.loads(p.budget.path.read_bytes())
                self.assertEqual(state["body_bytes_read"], expected)
                self.assertEqual(state["reserved_bytes"], 4)
                self.assertEqual(p.snapshot()["remaining_bytes"], 0)

        for name, etag in (("lost", None), ("changed", '"second"'), ("weak-later", 'W/"first"'),
                           ("different-size", '"first"')):
            p = proxy(name, 8)
            with self.subTest(name=name), patch.object(p.opener, "open", return_value=Response(etag=' \t"first" ')):
                p.fetch_segment(0, 3)
                p = proxy(name, 8)  # A restart cannot forget either half of the binding.
                second = Response(content_range="bytes 4-7/9" if name == "different-size" else "bytes 4-7/8",
                                  etag=etag)
                with patch.object(p.opener, "open", return_value=second), self.assertRaisesRegex(ValueError, "(?i)etag"):
                    p.fetch_segment(4, 7)
                self.assertEqual(second.consumed, 0)
                state = json.loads(p.budget.path.read_bytes())
                self.assertEqual(state["reserved_bytes"], 8)
                self.assertEqual(state["body_bytes_read"], 4)
                self.assertEqual((state["strong_etag"], state["total_length"]), ('"first"', 8))

    def test_atomic_staged_publish_and_failure_isolation_with_local_pmtiles(self):
        mod = _load_region_module()
        output = self.out / "maps"
        pointer = output / "region-manifest.json"
        audit = self.out / "first-audit.json"
        manifest = self._publish(mod, "beijing", "--audit-out", audit)
        self.assertFalse(manifest["dry_run"])
        self.assertEqual(manifest["region_id"], "beijing")
        self.assertEqual(manifest["crs"], "WGS-84")
        self.assertEqual(manifest["pmtiles_source"]["location"], "local_archive")
        self.assertEqual(json.loads(pointer.read_bytes()), manifest)
        self.assertIn("offline-20261225.pmtiles", audit.read_text(encoding="utf-8"))
        for private in (self.out.name, "offline-20261225.pmtiles", "budget_file", "/tmp/", "C:\\"):
            self.assertNotIn(private, json.dumps(manifest))
        self.assertRegex(manifest["batch_id"], r"^[a-z0-9][a-z0-9_-]{0,63}$")
        self.assertEqual(manifest["output"], manifest["delivery_unit"]["archive"])
        previous = {pointer: pointer.read_bytes()}
        for key, field, basename in (("archive", "archive", "beijing.pmtiles"),
                                     ("boundary", "boundary_file", "beijing-region.geojson"),
                                     ("poi_index", "poi_index", "poi-index.json")):
            meta = manifest["delivery_unit"][key]
            path = output / manifest[field]
            self.assertEqual(path, output / "batches" / manifest["batch_id"] / basename)
            self.assertFalse((output / basename).exists())
            previous[path] = path.read_bytes()
            self.assertEqual(meta["file"], manifest[field])
            self.assertEqual(meta["region_id"], manifest["region_id"])
            self.assertEqual(meta["batch_id"], manifest["batch_id"])
            self.assertEqual(meta["bytes"], len(previous[path]))
            self.assertEqual(meta["sha256"], hashlib.sha256(previous[path]).hexdigest())
        poi = json.loads(previous[output / manifest["poi_index"]])
        self.assertEqual(poi["region_id"], "beijing")
        self.assertEqual(poi["batch_id"], manifest["batch_id"])
        self.assertEqual(poi["count"], manifest["poi_count"])
        self.assertEqual(len(poi["items"]), poi["count"])

        def check_old():
            for path, contents in previous.items():
                self.assertEqual(path.read_bytes(), contents, path)

        # Simulate a disk error as each new artifact is finalized, including a same-region refresh.
        digest = mod.file_sha256
        for basename in ("beijing-region.geojson", "poi-index.json", "beijing.pmtiles"):
            def fail_on_file(path):
                if Path(path).name == basename:
                    raise OSError("injected disk fault")
                return digest(path)

            with self.subTest(file=basename), patch.object(mod, "file_sha256", side_effect=fail_on_file):
                with self.assertRaisesRegex(OSError, "injected disk fault"):
                    self._publish(mod)
                check_old()

        with patch.object(mod, "find_pmtiles_binary", return_value=self.out / "fake-cli"), \
                patch.object(mod.subprocess, "run", side_effect=subprocess.CalledProcessError(2, "extract")):
            with self.assertRaises(subprocess.CalledProcessError):
                mod.prepare_region(self._args(mod, "--region", "shanghai", "--pmtiles-url",
                                              self.out / "offline-20261225.pmtiles"))
            check_old()

        build = mod.build_poi_index
        with patch.object(mod, "build_poi_index", side_effect=lambda *a, **kw: {**build(*a, **kw), "count": 999}):
            with self.assertRaises((RuntimeError, ValueError)):
                self._publish(mod)
            check_old()

        replace = os.replace
        switches = []

        def commit(src, dst):
            if Path(dst) == pointer:
                check_old()
                new = json.loads(Path(src).read_bytes())
                self.assertNotEqual(new["batch_id"], manifest["batch_id"])
                for item in new["delivery_unit"].values():
                    self.assertEqual(digest(output / item["file"]), item["sha256"])
                switches.append(new["batch_id"])
                if len(switches) == 1:
                    raise OSError("injected commit failure")
            return replace(src, dst)

        with patch.object(mod.os, "replace", side_effect=commit):
            with self.assertRaisesRegex(OSError, "injected commit failure"):
                self._publish(mod, "shanghai")
            check_old()
            updated = self._publish(mod, "shanghai", "--skip-poi")
        self.assertEqual(len(switches), 2)
        self.assertEqual(switches[-1], updated["batch_id"])
        self.assertEqual(json.loads(pointer.read_bytes()), updated)
        self.assertEqual(updated["region_id"], "shanghai")
        self.assertEqual(updated["poi_count"], 0)
        self.assertIsNone(updated["poi_index"])
        del previous[pointer]
        check_old()  # Existing readers still have the entire Beijing batch.

    def test_remote_manifest_never_exposes_audit_paths_or_signed_url(self):
        mod = _load_region_module()
        source = "https://TEST_USER:TEST_PASS@maps.invalid/base/20261225.pmtiles?token=PRIVATE#debug"
        budget_info = {"actual_range_guard": {"budget_file": str(self.out / "private.json"),
                                               "reserved_bytes": 7, "body_bytes_read": 5}}
        args = self._args(mod, "--region", "beijing", "--pmtiles-url", source)
        _, spec = mod.resolve_region_spec(args)
        manifest = mod.build_region_manifest(spec, args, 14, budget_info)
        self.assertEqual(manifest["pmtiles_source"]["location"], "https://maps.invalid/base/20261225.pmtiles")
        text = json.dumps(manifest)
        for private in ("TEST_USER", "TEST_PASS", "PRIVATE", "#debug", "budget_file", "private.json", self.out.name):
            self.assertNotIn(private, text)
        self.assertEqual(manifest["range_budget"]["actual_range_guard"]["reserved_bytes"], 7)

    def test_regions_config_and_custom_ids_reject_traversal_before_writes(self):
        mod = _load_region_module()
        config = self.out / "regions.json"
        good = mod.load_regions_catalog()[1]["beijing"]

        def reject(other):
            # A malicious entry must fail even when a different region is requested.
            config.write_text(json.dumps({"crs": "WGS-84", "regions": [good, other]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                mod.prepare_region(self._args(mod, "--regions-config", config, "--region", "beijing", "--dry-run"))

        for bad in ("../other", r"..\other", "/absolute", "a:b", "a" * 49, "con"):
            with self.subTest(bad=bad):
                reject({**good, "id": bad})
                reject({**good, "id": "unused", "presets": [{**good["presets"][0], "id": bad}]})
                with self.assertRaises(ValueError):
                    mod.prepare_region(self._args(mod, "--bbox", "115,39,116,40", "--id", bad,
                                                  "--name", "demo", "--dry-run"))
        boundary = REGIONS_JSON.with_name("zhejiang-region.geojson")
        for ref in ("config/maps/../maps/zhejiang-region.geojson", str(boundary), r"..\outside.geojson"):
            reject({**good, "id": "unused", "boundary_geojson": ref})
        self.assertFalse((self.out / "maps").exists())

    def test_directory_link_in_any_input_or_output_component_is_rejected(self):
        mod = _load_region_module()
        real = self.out / "real"
        real.mkdir()
        link = self.out / "alias"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(real), str(link))
            self.addCleanup(link.rmdir)
        else:
            link.symlink_to(real, target_is_directory=True)
        (real / "source.pmtiles").write_bytes(b"fake")
        (real / "review.json").write_text('{"region_id":"beijing","records":[]}', encoding="utf-8")
        (real / "area.geojson").write_text(json.dumps(mod.bbox_to_geojson([115, 39, 116, 40])), encoding="utf-8")
        (real / "points.geojson").write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
        for flag, basename in (("--output-dir", "maps"), ("--pmtiles-url", "source.pmtiles"),
                               ("--verified-shelters", "review.json"), ("--poi-geojson", "points.geojson")):
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, "symlink|reparse"):
                mod.prepare_region(self._args(mod, "--region", "beijing", flag, link / basename, "--dry-run"))
            with self.subTest(traversal=flag), self.assertRaises(ValueError):
                mod.prepare_region(self._args(mod, "--region", "beijing", flag,
                                              real / ".." / "real" / basename, "--dry-run"))
        self.assertFalse((real / "maps").exists())
        spec = mod.load_regions_catalog()[1]["beijing"]
        config = self.out / "regions.json"
        config.write_text(json.dumps({"regions": [{**spec, "boundary_geojson": "alias/area.geojson"}]}),
                          encoding="utf-8")
        with patch.object(mod, "PROJECT", self.out), self.assertRaisesRegex(ValueError, "symlink|reparse"):
            mod.load_regions_catalog(config)

    def test_map_ui_manifest_guards_trad_simp_dedup_and_null_date(self):
        js_text = MAP_UI_JS.read_text(encoding="utf-8")
        html_text = MAP_HTML.read_text(encoding="utf-8")
        self.assertIn("region-manifest.json", js_text)
        self.assertIn("poi-index.json", js_text)
        self.assertIn("WGS-84", js_text)
        self.assertIn("GCJ-02", js_text)
        self.assertIn("来源日期待核对", js_text)
        self.assertIn("WGS-84", html_text)
        self.assertIn("300–500", html_text)

        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available")

        mod = _load_region_module()
        self.assertIn("""<meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data: blob:; worker-src 'self' blob:; font-src 'self'; object-src 'none'; base-uri 'self'">""", html_text)
        self.assertNotRegex(html_text, r"(?i)<style\b|\s(?:style|on\w+)\s*=|<script(?![^>]*\bsrc=)")
        self.assertNotIn("innerHTML", js_text)
        # Feed real generated manifests and POIs into the UI, including the immutable batch paths.
        _, regions = mod.load_regions_catalog(REGIONS_JSON)
        fixtures = {}
        for rid in regions:
            manifest = self._publish(mod, rid)
            raw = (self.out / "maps" / manifest["poi_index"]).read_bytes()
            fixtures[rid] = [manifest, json.loads(raw), base64.b64encode(raw).decode("ascii")]
        # Exercise the real UI and POI guard for both narrow axes and negative coordinates.
        for rid, bounds in (("narrow", "1.000001,2,1.0000011,4"),
                            ("sliver", "-2.0000012,-1.0000012,-2.0000011,-1.0000011")):
            manifest = self._publish(mod, None, "--bbox=" + bounds, "--name", rid)
            raw = (self.out / "maps" / manifest["poi_index"]).read_bytes()
            self.assertEqual(json.loads(raw)["count"], 1)
            fixtures[rid] = [manifest, json.loads(raw), base64.b64encode(raw).decode("ascii")]
        fixtures["noPoi"] = [self._publish(mod, "beijing", "--skip-poi"), None]
        fixture_file = self.out / "fixtures.json"
        fixture_file.write_text(json.dumps(fixtures), encoding="utf-8")

        node_check = r"""
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import vm from "node:vm";
import {createHash, webcrypto} from "node:crypto";

const [jsPath, fixturePath] = process.argv.slice(2);
const source = (await fs.readFile(jsPath, "utf8")).replace(/^import .*?;\r?\n/, "");
const fixtures = JSON.parse(await fs.readFile(fixturePath, "utf8"));
const [baseManifest, basePoi] = fixtures.beijing;
const origin = "http://127.0.0.1:50001";

async function runCase(manifestObj, poiObj, status = 200, rawPoi = null) {
  class El {
    children = []; dataset = {}; attrs = new Map(); textContent = ""; value = ""; hidden = false; disabled = false;
    listeners = new Map();
    addEventListener(e, fn) { this.listeners.set(e, fn); }
    emit(e, ev = {}) { this.listeners.get(e)?.(ev); }
    append(...kids) { this.children.push(...kids); }
    replaceChildren() { this.children = []; }
    setAttribute(k, v) { this.attrs.set(k, String(v)); }
    getAttribute(k) { return this.attrs.get(k) ?? null; }
    removeAttribute(k) { this.attrs.delete(k); }
  }
  const els = new Map();
  for (const id of ["map-status","map-title","map-eyebrow","map-date","map-meta-detail","wgs84-notice","preset-toolbar","paper-title","place-form","place-name","place-find","place-scope","place-status","place-results","print-status","map-print","map-north","map"]) {
    els.set(id, new El());
  }
  els.get("map-date").setAttribute("datetime", "2026-11-09");
  const document = {
    title: "",
    body: new El(),
    getElementById: id => els.get(id),
    createElement: () => new El(),
    querySelectorAll: sel => sel === "[data-map-tools]" ? [{}] : [],
  };
  let mapInstance = null;
  const fetched = [], archives = [];
  class FakeMap {
    listeners = new Map(); jumps = [];
    constructor(opts) { mapInstance = this; this.opts = opts; }
    addControl() {}
    on(e, fn) { this.listeners.set(e, fn); }
    emit(e) { this.listeners.get(e)?.(); }
    getCanvas() { return {clientWidth: 1000, clientHeight: 600}; }
    getBearing() { return 0; } getPitch() { return 0; } getRoll() { return 0; }
    getZoom() { return 9.2; }
    isMoving() { return false; } loaded() { return true; } isStyleLoaded() { return true; }
    isSourceLoaded() { return true; } areTilesLoaded() { return true; }
    queryRenderedFeatures() { return []; }
    jumpTo(v) { this.jumps.push(v); }
  }
  const ctx = {
    URL, console, document, TextDecoder, crypto: webcrypto,
    location: {protocol: "http:", origin: "http://127.0.0.1:50001", href: "http://127.0.0.1:50001/maps/"},
    window: {
      pmtiles: {
        PMTiles: class {
          constructor(url) { archives.push(String(url)); }
          async getHeader() { return {minZoom: 0, maxZoom: 14}; }
        },
        Protocol: class { add() {} tile() {} },
      },
      setTimeout, clearTimeout,
    },
    maplibregl: {
      Map: FakeMap, GPUInitializationError: class extends Error {},
      NavigationControl: class {}, ScaleControl: class {},
      addProtocol() {}, setWorkerUrl() {}, setWorkerCount() {},
    },
    fetch: async (url, options) => {
      assert.equal(options.mode, "same-origin");
      assert.equal(options.redirect, "error");
      const href = String(url);
      fetched.push(href);
      if (href.endsWith("/region-manifest.json")) {
        if (status === 0) throw new Error("network unavailable");
        return {ok: status === 200, status, arrayBuffer: async () => {
          if (manifestObj instanceof Error) throw manifestObj;
          return new TextEncoder().encode(JSON.stringify(manifestObj)).buffer;
        }};
      }
      if (href.endsWith("/poi-index.json")) {
        if (poiObj instanceof Error) throw poiObj;
        if (rawPoi !== null) return {ok: true, status: 200, arrayBuffer: async () => rawPoi};
        return {ok: poiObj !== null, status: poiObj === null ? 404 : 200,
                arrayBuffer: async () => new TextEncoder().encode(JSON.stringify(poiObj)).buffer};
      }
      return {ok: true, status: 200, json: async () => ({version: 8, layers: []})};
    },
  };
  await vm.runInNewContext(source, ctx);
  const find = query => {
    els.get("place-name").value = query;
    els.get("place-form").emit("submit", {preventDefault() {}});
    return els.get("place-results").children;
  };
  assert.ok(fetched.every(u => new URL(u).origin === origin), "only local fetch is allowed");
  return {els, mapInstance, fetched, archives, ctx, find};
}

for (const [rid, [manifest, poi, bytes]] of Object.entries(fixtures)) {
  if (rid === "noPoi") continue;
  const page = await runCase(manifest, poi, 200, Uint8Array.from(Buffer.from(bytes, "base64")).buffer);
  assert.ok(page.mapInstance, rid + ": " + page.els.get("map-status").textContent);
  assert.deepEqual(page.archives, [origin + "/maps/" + manifest.archive]);
  assert.ok(page.fetched.includes(origin + "/maps/" + manifest.poi_index));
  const transform = page.mapInstance.opts.transformRequest;
  assert.throws(() => transform("pmtiles://https://other.invalid/world.pmtiles"));
  assert.throws(() => transform("pmtiles://" + page.archives[0] + "/../other"));
  assert.throws(() => transform("https://other.invalid/font.pbf"));
  page.mapInstance.emit("idle");
  for (const q of ["避難", "避难", "密云水库", "陆家嘴"]) {
    assert.equal(page.find(q).length, 0, rid + " notes must not match " + q);
  }
  if (rid === "shanghai") {
    for (const [query, name, bad] of [["徐汇", "徐汇区", "浦西中心"], ["闵行", "闵行区", "虹桥枢纽"]]) {
      const district = poi.items.find(p => p.name === name);
      const hits = page.find(query);
      assert.ok(hits[0].textContent.startsWith(name), query);
      assert.ok(!hits.some(el => el.textContent.startsWith(bad)), query);
      for (const text of [district.category_label, district.coord_precision, district.note, "未核验"]) {
        assert.ok(hits[0].textContent.includes(text), hits[0].textContent + " should show " + text);
      }
      hits[0].emit("click");
      assert.deepEqual([...page.mapInstance.jumps.at(-1).center], [district.lng, district.lat]);
      page.mapInstance.emit("idle");
    }
  }
}
// 1. Valid production manifest: datetime synced, POI search works, trad/simp works, preset+POI dedup works
const {delivery_unit, output, ...batchFields} = baseManifest;
const baseFields = {...batchFields, archive: "beijing.pmtiles", boundary_file: "beijing-region.geojson",
                    poi_index: "poi-index.json"};
const poiWithTradTargets = {
  ...basePoi,
  count: basePoi.count + 3,
  items: [
    ...basePoi.items,
    {name: "首都机场T3", aliases: ["机场"], category: "transport", category_label: "交通枢纽", lng: 116.597, lat: 40.079, zoom: 14},
    {name: "紧急避难点示例", aliases: [], category: "assembly_point", category_label: "应急集合点", lng: 116.41, lat: 39.95, zoom: 14},
    {name: "地点甲", aliases: ["精确别名"], category: "landmark", category_label: "地标", lng: 116.52, lat: 39.96,
     coord_precision: "landmark_reference", note: "备注限定词 <b>核实入口</b>", zoom: 14},
  ],
};
const injectedBytes = new TextEncoder().encode(JSON.stringify(poiWithTradTargets));
const injectedPin = {...delivery_unit.poi_index, bytes: injectedBytes.length, count: poiWithTradTargets.count,
                     sha256: createHash("sha256").update(injectedBytes).digest("hex")};
const injectedManifest = {...baseManifest, delivery_unit: {...delivery_unit, poi_index: injectedPin},
                          poi_count: poiWithTradTargets.count, presets: [
  ...baseFields.presets, {id: "partial", label: "精确别名附近", center: [116.3, 39.9], zoom: 10,
                          note: "预设备注限定词", aliases: ["地点甲附近"]},
]};
const c1 = await runCase(injectedManifest, poiWithTradTargets);
assert.ok(c1.mapInstance, "production manifest initializes map");
assert.equal(c1.els.get("map-date").textContent, "2026-12-25");
assert.equal(c1.els.get("map-date").getAttribute("datetime"), "2026-12-25");
c1.mapInstance.emit("idle");

// MINOR-6: Traditional -> Simplified normalization for 避難 / 機場
assert.equal(c1.ctx.placeKey("避難"), c1.ctx.placeKey("避难"), "避難 normalizes to 避难");
assert.equal(c1.ctx.placeKey("機場"), c1.ctx.placeKey("机场"), "機場 normalizes to 机场");

c1.els.get("place-name").value = "機場";
c1.els.get("place-form").emit("submit", {preventDefault() {}});
assert.ok(c1.els.get("place-results").children.some(el => el.textContent.includes("首都机场T3")), "Traditional 機場 finds 首都机场T3");

c1.els.get("place-name").value = "避難";
c1.els.get("place-form").emit("submit", {preventDefault() {}});
assert.ok(c1.els.get("place-results").children.some(el => el.textContent.includes("紧急避难点示例")), "Traditional 避難 finds 避难 item");

// MINOR-6: Preset + POI deduplication for 海淀 / 海淀区
c1.els.get("place-name").value = "海淀";
c1.els.get("place-form").emit("submit", {preventDefault() {}});
const haidianHits = c1.els.get("place-results").children.map(el => el.textContent);
assert.equal(haidianHits.filter(t => t.includes("海淀")).length, 1, "Preset 海淀 and POI 海淀区 deduplicated to 1 entry");

for (const query of ["地点甲", "精确别名"]) {
  const hits = c1.find(query);
  assert.ok(hits[0].textContent.startsWith("地点甲"), "precise name/alias beats partial preset " + query);
  assert.ok(hits[0].textContent.includes("<b>核实入口</b>"));
}
assert.equal(c1.find("备注限定词").length, 0);
assert.equal(c1.find("预设备注限定词").length, 0);

// Only a missing manifest permits legacy Zhejiang. Invalid data stops before PMTiles is opened.
async function rejected(manifest, poi = basePoi, status = 200, rawPoi = null) {
  const result = await runCase(manifest, poi, status, rawPoi);
  assert.equal(result.mapInstance, null, "invalid map initialized");
  assert.deepEqual(result.archives, [], "no archive may open after a failed integrity check");
  assert.equal(result.els.get("map-status").dataset.state, "error");
  assert.ok(result.els.get("map-status").textContent);
  return result;
}
const old = await runCase(null, null, 404);
assert.ok(old.mapInstance);
assert.deepEqual(old.archives, [origin + "/maps/zhejiang.pmtiles"]);
for (const status of [0, 403, 500]) await rejected(null, null, status);
for (const malformed of [{}, null, [], new SyntaxError("invalid JSON"), {version: 8, layers: []}]) {
  await rejected(malformed);
}
const cDry = await rejected({...baseManifest, dry_run: true});
assert.match(cDry.els.get("map-status").textContent, /dry_run/);
await rejected(batchFields);
await rejected(baseFields); // A flat layout cannot opt out of POI byte verification.
await rejected({...baseManifest, boundary_file: undefined});
await rejected({...baseManifest, archive: "batches/wrong/beijing.pmtiles"});
for (const field of ["crs", "batch_id", "archive", "region_id", "poi_count", "poi_index"]) {
  const incomplete = {...baseFields};
  delete incomplete[field];
  await rejected(incomplete);
}
for (const patch of [{crs: "GCJ-02"}, {batch_id: "wrong"}, {poi_count: basePoi.count + 1},
                     {poi_index: null}, {archive: "batches/wrong/beijing.pmtiles"}]) {
  await rejected({...baseFields, ...patch});
}
// Keep the delivery record valid so these cases reach POI schema validation.
async function invalidPoi(poi) {
  const bytes = new TextEncoder().encode(JSON.stringify(poi));
  const pin = {...delivery_unit.poi_index, bytes: bytes.length,
               sha256: createHash("sha256").update(bytes).digest("hex")};
  await rejected({...baseManifest, delivery_unit: {...delivery_unit, poi_index: pin}}, poi, 200, bytes.buffer);
}
for (const patch of [{region_id: "shanghai"}, {crs: "GCJ-02"}, {batch_id: "wrong"}, {batch_id: undefined},
                     {count: basePoi.count + 1}, {items: {}}, {items: basePoi.items.slice(1)}]) {
  await invalidPoi({...basePoi, ...patch});
}
await rejected(baseManifest, null);
await rejected(baseManifest, new SyntaxError("bad POI JSON"));
const edited = Uint8Array.from(Buffer.from(fixtures.beijing[2], "base64"));
const i = edited.indexOf(32);
assert.ok(i > 0);
edited[i] = 9; // Whitespace only: still valid JSON with the right byte and item counts.
assert.deepEqual(JSON.parse(new TextDecoder().decode(edited)), basePoi);
await rejected(baseManifest, basePoi, 200, edited.buffer);
await rejected(baseManifest, basePoi, 200, edited.buffer.slice(0, -1));
for (const fields of [{category: "emergency_shelter", verified: true},
                      {category: "drinking_water", osm_tags: {emergency: "water_tank"}}]) {
  const poi = structuredClone(basePoi);
  Object.assign(poi.items[0], fields);
  await invalidPoi(poi);
}
for (const good of ["zhejiang.pmtiles", "batches/a-0_a/poi-index.json"]) {
  assert.equal(c1.ctx.isSafeLocalFile(good), true, good);
}
for (const bad of ["", null, "x/tiles.pmtiles", "/a", "file:a", "https:evil.test", "https://evil.test/a",
                   "//evil.test/a", "\\evil.test", "../x", "a..b", "a@b", "a?b", "a#b", "a%2fb",
                   "batches/../a", "batches/id/a/b", "batches/a.b/id", "batches/" + "a".repeat(65) + "/file",
                   "a".repeat(129)]) {
  assert.equal(c1.ctx.isSafeLocalFile(bad), false, String(bad));
  await rejected({...baseFields, archive: bad});
  if (bad !== null) await rejected({...baseFields, poi_index: bad});
}

const cNoPoi = await runCase({...fixtures.noPoi[0], snapshot_date: null}, null);
assert.ok(cNoPoi.mapInstance, "poi_index:null still renders map");
assert.ok(!cNoPoi.fetched.some(u => u.endsWith("/poi-index.json")), "poi_index:null MUST NOT fetch poi-index.json");
assert.equal(cNoPoi.els.get("map-date").textContent, "来源日期待核对");
assert.equal(cNoPoi.els.get("map-date").getAttribute("datetime"), null);
console.log("PASS map-ui guards + trad/simp + dedup + null snapshot date");
"""
        run = subprocess.run(
            [node, "--input-type=module", "-", str(MAP_UI_JS), str(fixture_file)],
            input=node_check, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("PASS map-ui guards", run.stdout)


@unittest.skipUnless(os.name == "nt", "KeWeb binary acceptance target is Windows x64")
class KeWebLanAndRagTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not KE_WEB_EXE.is_file():
            raise unittest.SkipTest(f"Build ke-web first at {KE_WEB_EXE}")
        cls.tmp = tempfile.TemporaryDirectory(prefix="ke-v03-web-")
        cls.bundle = Path(cls.tmp.name)
        (cls.bundle / "resources" / "coding").mkdir(parents=True)
        (cls.bundle / "resources" / "maps").mkdir(parents=True)
        (cls.bundle / "resources" / "manuals").mkdir(parents=True)
        (cls.bundle / "core").mkdir()
        (cls.bundle / "offgrid-power").mkdir()
        (cls.bundle / "models").mkdir()

        # Copy ONLY real production repository documents (no synthetic solar-wiring-guide.md injection!)
        shutil.copyfile(ROOT / "core" / "KE.txt", cls.bundle / "core" / "KE.txt")
        shutil.copyfile(ROOT / "core" / "index.html", cls.bundle / "core" / "index.html")
        shutil.copyfile(ROOT / "core" / "locale-cn-card.html", cls.bundle / "core" / "locale-cn-card.html")
        (cls.bundle / "config").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "config" / "tier-a-rules.json", cls.bundle / "config" / "tier-a-rules.json")
        shutil.copyfile(ROOT / "offgrid-power" / "index.html", cls.bundle / "offgrid-power" / "index.html")
        shutil.copyfile(ROOT / "offgrid-power" / "OFFGRID-POWER.txt", cls.bundle / "offgrid-power" / "OFFGRID-POWER.txt")
        (cls.bundle / "examples" / "powercalc").mkdir(parents=True)
        shutil.copyfile(ROOT / "examples" / "powercalc" / "index.html", cls.bundle / "examples" / "powercalc" / "index.html")
        manuals = ROOT / "package" / "resources" / "manuals"
        cls.has_originals = manuals.is_dir()
        if cls.has_originals:
            shutil.copytree(manuals, cls.bundle / "resources" / "manuals", dirs_exist_ok=True)
        shutil.copyfile(ROOT / "package" / "resources" / "index.html", cls.bundle / "resources" / "index.html")
        (cls.bundle / "resources" / "coding" / "index.html").write_text("<h1>CODING_SECRET</h1>", encoding="utf-8")

        # Sentinel private files that MUST NEVER leak via /api/search or HTTP
        (cls.bundle / "core" / "filled.txt").write_text("PRIVATE_PERSONAL_SENTINEL 急救 太阳能", encoding="utf-8")
        (cls.bundle / "models" / "secret.txt").write_text("PRIVATE_MODEL_SENTINEL 急救 太阳能", encoding="utf-8")

        cls.closed_llama_port = _unused_loopback_port()
        cls.proc, cls.port, cls.ready = _start_ke_web(
            cls.bundle,
            "--lan-readonly",
            "--lan-host", "127.0.0.1",
            "--llama-url",
            f"http://127.0.0.1:{cls.closed_llama_port}",
        )

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "proc"):
            code = _stop_ke_web(cls.proc)
            assert code == 0, f"ke-web exited with non-zero code {code}"
        if hasattr(cls, "tmp"):
            cls.tmp.cleanup()

    def test_lan_readonly_blocks_coding_and_all_writes(self):
        self.assertTrue(self.ready.get("lan_readonly"))
        self.assertEqual(self.ready.get("bind_host"), "127.0.0.1")
        self.assertFalse((self.bundle / "user").exists(), "--lan-readonly must never create user/ directory")

        for method, path in [
            ("GET", "/coding/"),
            ("GET", "/resources/coding/index.html"),
            ("GET", "/api/coding"),
            ("GET", "/api/coding/bootstrap"),
            ("GET", "/api/coding/status"),
            ("POST", "/api/coding/exec"),
            ("POST", "/api/coding/file"),
            ("PUT", "/core/KE.txt"),
            ("DELETE", "/core/KE.txt"),
            ("POST", "/core/KE.txt"),
            ("GET", "/core/filled.txt"),
        ]:
            with self.subTest(method=method, path=path):
                status, _, body = _http_request(self.port, path, method=method, body=b"{}")
                self.assertIn(status, (403, 404), f"{method} {path} returned {status}")
                self.assertNotIn(b"CODING_SECRET", body)
                self.assertNotIn(b"PRIVATE_PERSONAL_SENTINEL", body)

        for ok_path, needle in [
            ("/core/locale-cn-card.html", "12395"),
            ("/offgrid-power/index.html", "直流直驱"),
            ("/examples/powercalc/index.html", "离网电力"),
        ]:
            with self.subTest(ok_path=ok_path):
                status, _, body = _http_request(self.port, ok_path)
                self.assertEqual(status, 200, f"{ok_path} returned {status}")
                self.assertIn(needle, body.decode("utf-8"))

    def test_lan_info_and_offline_svg_qr(self):
        wildcard = KE_WEB_EXE == DEFAULT_KE_WEB_EXE and os.environ.get("KE_WEB_ALLOW_WILDCARD_BIND") == "1"
        options = [] if wildcard else ["--lan-host", "127.0.0.1", "--loopback-qr-preview"]
        lan_proc, lan_port, lan_ready = _start_ke_web(self.bundle, "--lan-readonly", *options)
        self.addCleanup(lambda: self.assertEqual(_stop_ke_web(lan_proc), 0))
        self.assertEqual(lan_ready.get("bind_host"), "0.0.0.0" if wildcard else "127.0.0.1")
        status, _, body = _http_request(lan_port, "/api/lan-info")
        self.assertEqual(status, 200)
        info = json.loads(body.decode("utf-8"))
        self.assertTrue(info["lan_readonly"])
        self.assertTrue(info["reader_only"])
        self.assertEqual(info["port"], lan_port)
        self.assertTrue(info["security"]["coding_blocked"])
        self.assertTrue(info["security"]["write_endpoints_blocked"])
        self.assertTrue(info["security"]["offline_qr"])
        for iface in info["interfaces"]:
            self.assertFalse(iface["ip"].startswith("127."))
            self.assertFalse(iface["ip"].startswith("169.254."))

        if not wildcard:
            self.assertFalse(lan_ready["shareable"])
            self.assertEqual(lan_ready["lan_urls"], [])
            self.assertFalse(info["shareable"])
            self.assertIsNone(info["primary_url"])
            self.assertEqual(info["preview_url"], f"http://127.0.0.1:{lan_port}/")
        svg_root = ElementTree.fromstring(info["qr_svg"])
        self.assertTrue(svg_root.tag.endswith("svg"))
        self.assertIn("viewBox", svg_root.attrib)
        paths = [el for el in svg_root.iter() if el.tag.endswith("path")]
        self.assertEqual(len(paths), 1)
        self.assertGreater(len(paths[0].attrib.get("d", "")), 100)

        status, headers, svg_body = _http_request(lan_port, "/api/lan-qr?path=/ask/")
        self.assertEqual(status, 200)
        self.assertIn("image/svg+xml", headers["Content-Type"])
        ElementTree.fromstring(svg_body.decode("utf-8"))

        status, _, html = _http_request(lan_port, "/lan/")
        self.assertEqual(status, 200)
        self.assertIn("<svg", html.decode("utf-8"))

    def test_offline_search_real_production_offgrid_and_first_aid(self):
        # 1. Real production offgrid-power / powercalc query (no synthetic guide injected)
        status, _, body = _http_request(self.port, "/api/search?q=" + quote("直流直驱"))
        self.assertEqual(status, 200)
        dc = json.loads(body.decode("utf-8"))
        self.assertGreater(dc["total_indexed_chunks"], 5)
        self.assertGreaterEqual(len(dc["results"]), 1)
        top = dc["results"][0]
        self.assertTrue(
            top["path"].startswith("offgrid-power/") or top["path"].startswith("examples/powercalc/"),
            f"Unexpected top path for real offgrid query: {top['path']}",
        )
        self.assertIn("直流直驱", top["snippet"])
        doc_status, _, _ = _http_request(self.port, top["url"])
        self.assertEqual(doc_status, 200)
        self.assertNotIn("PRIVATE_PERSONAL_SENTINEL", body.decode("utf-8"))
        self.assertNotIn("PRIVATE_MODEL_SENTINEL", body.decode("utf-8"))

        # Real production solar / LiFePO4 query matches real offgrid-power or powercalc docs
        status_solar, _, body_solar = _http_request(self.port, "/api/search?q=" + quote("太阳能 磷酸铁锂"))
        self.assertEqual(status_solar, 200)
        solar = json.loads(body_solar.decode("utf-8"))
        self.assertGreaterEqual(len(solar["results"]), 1)
        self.assertTrue(any("offgrid-power" in r["path"] or "powercalc" in r["path"] for r in solar["results"]))

        # 2. First-aid / life-safety query triggers Tier-A warning
        status, _, body = _http_request(self.port, "/api/search?q=" + quote("急救"))
        self.assertEqual(status, 200)
        aid = json.loads(body.decode("utf-8"))
        self.assertTrue(aid["tier_a_warning"])
        self.assertIn("Tier-A", aid["tier_a_notice"])
        self.assertGreaterEqual(len(aid["results"]), 1)
        self.assertNotIn("PRIVATE_PERSONAL_SENTINEL", body.decode("utf-8"))
        self.assertNotIn("PRIVATE_MODEL_SENTINEL", body.decode("utf-8"))

        # 3. Fridge food safety during blackout query matches real CDC manual
        status, _, body = _http_request(self.port, "/api/search?q=" + quote("停电后冰箱里的食物怎么处理"))
        self.assertEqual(status, 200)
        food = json.loads(body.decode("utf-8"))
        if self.has_originals:
            self.assertTrue(food["tier_a_warning"])
            self.assertTrue(any("停电后保持食品安全" in r["title"] for r in food["results"]))
        else:
            self.assertEqual(food["verified_originals_count"], 0)
            self.assertEqual(food["verified_originals"], [])
            # A clean checkout still supports explicitly protected topics and discloses missing evidence.
            status, _, body = _http_request(self.port, "/api/search?q=" + quote("冰箱冷藏"))
            self.assertEqual(status, 200)
            limited = json.loads(body)
            self.assertTrue(limited["tier_a_warning"])
            self.assertFalse(limited["tier_a_emergency"])
            self.assertIn("资料缺口", limited["evidence_gap"])
            self.assertEqual({r["path"] for r in limited["results"]}, {"core/locale-cn-card.html"})

    def test_reviewed_corpus_and_map_receipt_gate_search_and_rag(self):
        with patch.object(sys, "path", [str(ROOT / "tests"), *sys.path]):
            from test_ke_web import ModelProbe, running_server, write_test_inventory

        tmp = tempfile.TemporaryDirectory(prefix="ke-reviewed-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        texts = ("core/KE.txt", "core/index.html", "core/locale-cn-card.html",
                 "offgrid-power/index.html", "offgrid-power/OFFGRID-POWER.txt", "examples/powercalc/index.html")
        for rel in (*texts, "config/tier-a-rules.json"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, root / rel)

        # Use the real map producer's public fields. No PMTiles data or network is needed for BM25.
        mod = _load_region_module()
        args = mod.build_parser().parse_args(["--region", "beijing", "--skip-poi",
                                             "--pmtiles-url", str(root / "local.pmtiles")])
        _, region = mod.resolve_region_spec(args)
        manifest = mod.build_region_manifest(region, args, 12, {})
        pointer = "resources/maps/region-manifest.json"
        receipt = "build-records/map-receipt.json"
        for rel in (pointer, receipt):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)

        def write_json(rel, value):
            (root / rel).write_bytes(json.dumps(value, ensure_ascii=False).encode())

        def digest(rel):
            return hashlib.sha256((root / rel).read_bytes()).hexdigest()

        write_json(pointer, manifest)
        pin = digest(pointer)
        write_json(receipt, {"manifest": "region-manifest.json", "sha256": pin})
        receipt_bytes = (root / receipt).read_bytes()

        probe = ModelProbe()
        self.addCleanup(probe.close)

        def ask(query):
            with running_server(root, "--reader-only", "--host", "127.0.0.1", "--chat", probe.url) as port:
                if query == "zzfakeproof":
                    # Scope rejection hides hits. Verify the index independently too.
                    status, _, body = _http_request(port, "/api/search?q=" + query)
                    self.assertEqual(status, 200)
                    self.assertEqual(json.loads(body)["results"], [])
                status, _, body = _http_request(port, "/api/ask", "POST", {"Content-Type": "application/json"},
                                               json.dumps({"question": query, "useLlm": True}).encode())
                self.assertEqual(status, 200, body[:256])
                return json.loads(body)

        write_test_inventory(root)
        valid = ask("WGS-84")
        self.assertEqual(valid["index_warnings"], [])
        self.assertEqual(valid["mode"], "rag_llm")
        self.assertIn(pointer, [item["path"] for item in valid["evidence"]])
        self.assertEqual(probe.calls, ["/health", "/v1/chat/completions"])
        probe.calls.clear()

        # A loose map pointer cannot authorize itself, even without a release inventory.
        for rel in (receipt, "SHA256SUMS", "release-manifest.json"):
            (root / rel).unlink()
        unverified = ask("WGS-84")
        self.assertEqual(unverified["mode"], "no_evidence")
        self.assertEqual(unverified["index_warnings"], ["corpus_unverified:" + pointer])
        # Even a consistent pointer, receipt and inventory cannot make mutable map
        # fields evidence. A separate WGS-84 query must use only the compiled text.
        forged = {**manifest, "name": "zzfakename", "snapshot_date": "zzfakedate",
                  "gcj02_warning": "zzfakeproof notreviewedcontent"}
        write_json(pointer, forged)
        write_json(receipt, {"manifest": "region-manifest.json", "sha256": digest(pointer)})
        for inventoried in (False, True):
            with self.subTest(inventoried=inventoried):
                if inventoried:
                    write_test_inventory(root)
                data = ask("zzfakeproof")
                self.assertEqual(data["mode"], "out_of_scope")
                self.assertEqual(data["evidence"], [])
                self.assertEqual(data["index_warnings"], [])
                self.assertEqual(probe.calls, [])
                fixed = ask("WGS-84")
                self.assertEqual(fixed["mode"], "rag_llm")
                self.assertEqual(fixed["evidence"], valid["evidence"])
                self.assertEqual(probe.calls, ["/health", "/v1/chat/completions"])
                self.assertIn("GCJ-02", json.dumps(probe.prompts[-1]))
                self.assertNotRegex(json.dumps([fixed, probe.prompts]), "zzfake|notreviewedcontent")
                probe.calls.clear()
        write_json(pointer, manifest)
        (root / receipt).write_bytes(receipt_bytes)

        for rel in (*texts, pointer):
            with self.subTest(tampered=rel):
                target = root / rel
                before = target.read_bytes()
                marker = "zzfakeproof notreviewedcontent"
                if rel == pointer:
                    write_json(rel, {**manifest, "gcj02_warning": marker})
                else:
                    fake = (f"<html><body>{marker}</body></html>" if rel.endswith(".html") else marker).encode()
                    target.write_bytes(fake.ljust(len(before)))  # Same size, different content.
                # Even re-hashing the disk inventory must not supersede a binary pin or the map receipt.
                write_test_inventory(root)
                data = ask("zzfakeproof")
                self.assertEqual(data["mode"], "out_of_scope")
                self.assertEqual(data["evidence"], [])
                self.assertEqual(data["index_warnings"], ["corpus_hash_mismatch:" + rel])
                self.assertNotIn("notreviewedcontent", json.dumps(data))
                self.assertEqual(probe.calls, [])
                target.write_bytes(before)

        for fault in ("receipt_missing", "map_sha256", "sha256sums_sha256", "wrong_length", "duplicate_file"):
            with self.subTest(fault=fault):
                (root / receipt).write_bytes(receipt_bytes)
                release = write_test_inventory(root)
                if fault == "receipt_missing":
                    (root / receipt).unlink()
                elif fault == "wrong_length":
                    next(f for f in release["files"] if f["path"] == pointer)["bytes"] += 1
                elif fault == "duplicate_file":
                    release["files"][-1] = release["files"][0]
                else:
                    release[fault] = "0" * 64
                write_json("release-manifest.json", release)
                data = ask("WGS-84")
                self.assertNotIn(pointer, [item["path"] for item in data["evidence"]])
                self.assertTrue(any(w.endswith(":" + pointer) for w in data["index_warnings"]))
                self.assertNotIn(tmp.name, str(data["index_warnings"]))
        self.assertNotIn("notreviewedcontent", json.dumps(probe.prompts))

    def test_lan_readonly_blocks_client_llama_url_ssrf_and_port_oracle(self):
        no_llm_proc, no_llm_port, no_llm_ready = _start_ke_web(
            self.bundle, "--lan-readonly", "--lan-host", "127.0.0.1",
        )
        try:
            self.assertEqual(no_llm_ready.get("bind_host"), "127.0.0.1")
            responses = []
            for probe_url in (None, f"http://127.0.0.1:{no_llm_port}", "http://127.0.0.1:1"):
                payload = {"question": "直流直驱与逆变器损耗", "topK": 3, "useLlm": True}
                if probe_url is not None:
                    payload["llamaUrl"] = probe_url
                status, _, body = _http_request(
                    no_llm_port, "/api/ask", method="POST",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps(payload).encode("utf-8"),
                )
                self.assertEqual(status, 200)
                parsed = json.loads(body.decode("utf-8"))
                self.assertEqual(parsed["mode"], "offline_retrieval_only")
                self.assertFalse(parsed["llm_available"])
                responses.append(body)
            self.assertEqual(responses[0], responses[1])
            self.assertEqual(responses[0], responses[2])
        finally:
            self.assertEqual(_stop_ke_web(no_llm_proc), 0)

        hit_count = {"calls": 0}

        class ProbeTrapHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                hit_count["calls"] += 1
                self.send_response(200)
                self.end_headers()

            def do_POST(self):
                hit_count["calls"] += 1
                self.send_response(200)
                self.end_headers()

        trap = ThreadingHTTPServer(("127.0.0.1", 0), ProbeTrapHandler)
        t = threading.Thread(target=trap.serve_forever, daemon=True)
        t.start()
        try:
            req_body = json.dumps({
                "question": "直流直驱与逆变器损耗",
                "topK": 3,
                "useLlm": True,
                "llamaUrl": f"http://127.0.0.1:{trap.server_port}",
            }).encode("utf-8")
            status, _, body = _http_request(
                self.port, "/api/ask", method="POST",
                headers={"Content-Type": "application/json"}, body=req_body,
            )
            self.assertEqual(status, 200)
            res = json.loads(body.decode("utf-8"))
            self.assertEqual(res["mode"], "offline_retrieval_only")
            self.assertFalse(res["llm_available"])
            self.assertEqual(hit_count["calls"], 0, "Client llamaUrl must never be contacted under --lan-readonly")
        finally:
            trap.shutdown()
            trap.server_close()
            t.join(timeout=5)

    def test_ask_gracefully_degrades_when_llama_offline_and_grounds_when_online(self):
        status, _, page = _http_request(self.port, "/ask/")
        self.assertEqual(status, 200)
        self.assertIn("盘内离线检索与引用问答", page.decode("utf-8"))

        # 1. Tier-A life-safety query must deterministically short-circuit to originals-only mode
        tier_a_req = json.dumps({"question": "停电后急救和冰箱食品安全怎么处理？", "topK": 4}).encode("utf-8")
        status, _, body = _http_request(
            self.port, "/api/ask", method="POST",
            headers={"Content-Type": "application/json"}, body=tier_a_req,
        )
        self.assertEqual(status, 200)
        tier_a_data = json.loads(body.decode("utf-8"))
        self.assertEqual(tier_a_data["mode"], "tier_a_originals_only")
        self.assertEqual(tier_a_data["fallback_reason"], "tier_a_hard_guard")
        self.assertFalse(tier_a_data["llm_available"])
        self.assertIn("硬阻断 AI 自由生成", tier_a_data["status_notice"])
        self.assertTrue(tier_a_data["tier_a_warning"])
        self.assertGreaterEqual(len(tier_a_data["evidence"]), 1)

        # 2. Non-Tier-A query gracefully degrades to offline_retrieval_only when local llama is offline
        req_body = json.dumps({"question": "停电后为什么优先用直流直驱而不是逆变器？", "topK": 4}).encode("utf-8")
        status, _, body = _http_request(
            self.port, "/api/ask", method="POST",
            headers={"Content-Type": "application/json"}, body=req_body,
        )
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["mode"], "offline_retrieval_only")
        self.assertFalse(data["llm_available"])
        self.assertIn("仅离线检索模式", data["status_notice"])
        self.assertFalse(data["tier_a_warning"])
        self.assertGreaterEqual(len(data["evidence"]), 1)

        captured = {"calls": 0}

        class MockLlamaHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path == "/health":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"status":"ok"}')
                else:
                    self.send_error(404)

            def do_POST(self):
                captured["calls"] += 1
                length = int(self.headers.get("Content-Length", "0"))
                captured["payload"] = json.loads(self.rfile.read(length).decode("utf-8"))
                resp = json.dumps({
                    "choices": [{"message": {"content": "根据[证据1]，停电后优先使用直流直驱以减少逆变器空载损耗。"}}]
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        mock_llm = ThreadingHTTPServer(("127.0.0.1", 0), MockLlamaHandler)
        t = threading.Thread(target=mock_llm.serve_forever, daemon=True)
        t.start()
        online_proc = None
        try:
            online_proc, online_port, online_ready = _start_ke_web(
                self.bundle,
                "--lan-readonly",
                "--lan-host", "127.0.0.1",
                "--llama-url",
                f"http://127.0.0.1:{mock_llm.server_port}",
            )
            self.assertEqual(online_ready.get("bind_host"), "127.0.0.1")
            online_req = json.dumps({
                "question": "停电后为什么优先用直流直驱而不是逆变器？",
                "topK": 3,
                "useLlm": True,
            }).encode("utf-8")
            status, _, body = _http_request(
                online_port, "/api/ask", method="POST",
                headers={"Content-Type": "application/json"}, body=online_req,
            )
            self.assertEqual(status, 200)
            res = json.loads(body.decode("utf-8"))
            self.assertEqual(res["mode"], "rag_llm")
            self.assertTrue(res["llm_available"])
            self.assertEqual(captured["calls"], 1)
            self.assertIn("[证据1]", res["answer"])
            self.assertGreaterEqual(len(res["evidence"]), 1)
            msgs = captured["payload"]["messages"]
            self.assertIn("严禁编造", msgs[0]["content"])
            self.assertIn("【盘内证据】", msgs[1]["content"])

            # 3. Even with local llama online, Tier-A query MUST NOT invoke llama-server
            status, _, body = _http_request(
                online_port, "/api/ask", method="POST",
                headers={"Content-Type": "application/json"}, body=tier_a_req,
            )
            self.assertEqual(status, 200)
            tier_a_online = json.loads(body.decode("utf-8"))
            self.assertEqual(tier_a_online["mode"], "tier_a_originals_only")
            self.assertFalse(tier_a_online["llm_available"])
            self.assertEqual(captured["calls"], 1, "Tier-A query must never invoke local LLM")
        finally:
            if online_proc is not None:
                self.assertEqual(_stop_ke_web(online_proc), 0)
            mock_llm.shutdown()
            mock_llm.server_close()
            t.join(timeout=5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
