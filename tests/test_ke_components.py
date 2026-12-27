"""No downloads or existing media required. Fixtures are synthetic private builds."""

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ke_components", ROOT / "scripts/ke_components.py")
kc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(kc)


def rec(path, data):
    return {"path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf8")


class Tests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.work = Path(td.name)
        self.conf = kc._read(kc.CONFIG)[0]
        self.specs = {s["id"]: s for s in self.conf["components"]}

    def test_no_modules_requires_no_outputs(self):
        self.assertEqual(kc.inputs(self.work, set()), [])
        with self.assertRaisesRegex(ValueError, "Unknown modules"):
            kc.inputs(self.work, {"old"})

    def test_web_offline_restore_matches_the_two_catalogue_packs(self):
        # With the SDK defaults, a clean self-contained win-x64 restore also
        # requests WindowsDesktop, even though the service does not use it.
        project = ElementTree.parse(ROOT / "src/KeWeb/KeWeb.csproj")
        self.assertEqual(project.findtext("./PropertyGroup/DisableTransitiveFrameworkReferenceDownloads"), "true")
        corpus = {(ROOT / "src/KeWeb" / name).resolve().relative_to(ROOT).as_posix()
                  for item in project.findall("./ItemGroup/ReviewedText") for name in item.get("Include").split(";")}
        self.assertEqual(len(corpus), 6)
        sources = kc._web_sources()
        self.assertTrue(corpus <= sources.keys())
        self.assertNotIn("src/keweb/nuget.config", {p.casefold() for p in sources})
        self.assertIn("scripts/build-ke-web.ps1", sources)
        self.assertIn("config/tier-a-rules.json", sources)
        packages = kc._web_packages(kc.checks.read_catalog()["ke-web"])
        self.assertEqual({r["package"] for r in packages}, {
            "microsoft.netcore.app.runtime.win-x64", "microsoft.aspnetcore.app.runtime.win-x64"})
        self.assertEqual({r["version"] for r in packages}, {
            project.findtext("./PropertyGroup/RuntimeFrameworkVersion")})

    def test_new_checkout_reports_missing_receipts_and_locked_assets(self):
        items = kc.inputs(self.work, set(kc.MODULES))
        self.assertEqual(len([x for x in items if not x["source"]]), 8)
        ids = {x["id"]: x for x in items}
        self.assertEqual(ids["wiki"]["bytes"], 26601056121)
        self.assertEqual(ids["whisper-model"]["bytes"], 487601967)
        self.assertEqual(ids["wiki-content"]["sha256"], kc._hash(kc.WIKI)["sha256"])
        provenance = kc._read(kc.WIKI)[0]
        prefixes = provenance["runtime_binding"]["license_materials_selector"]["target_prefixes"]
        for prefix in prefixes:
            self.assertTrue(any(p.startswith(prefix) for p in self.specs["kiwix"]["fixed"]))
        self.assertEqual(provenance["verification"]["status"], "historical_verified")
        self.assertFalse(any((self.work / x).exists() for x in ("assets", "staging", "assets-derived")))

    def test_web_dependency_and_new_ocr_path(self):
        self.assertEqual(self.specs["ocr"]["source"], "assets-derived/ocr-v3")
        parts = kc.inputs(self.work, {"ocr", "maps"})
        self.assertEqual({s["id"] for s in parts}, {
            "ocr-missing-receipt", "maps-missing-receipt", "ke-web-missing-receipt",
            "map-ui-missing-receipt", "glyphs-missing-receipt",
        })
        self.assertTrue(all((ROOT / "package/resources/ocr" / p).is_file()
                            for p in self.specs["ocr"]["preview"]))

    def test_component_names_and_pins_are_unambiguous(self):
        targets = []
        for key, spec in self.specs.items():
            fixed = kc._fixed(spec["fixed"])
            generated = set(spec["generated"])
            self.assertFalse(set(fixed) & generated)
            self.assertFalse(spec["source"].startswith("/"))
            for path in spec.get("repo", []):
                self.assertTrue((ROOT / kc.relative(path)).is_file())
            for path in set(fixed) | generated:
                targets.append(kc.relative(kc._target(key, path)).casefold())
            targets.append(kc.relative(spec["receipt_target"]).casefold())
        self.assertEqual(len(targets), len(set(targets)))
        self.assertEqual(kc._target("maps", "zhejiang-20261109-z0-15.pmtiles"), "resources/maps/zhejiang.pmtiles")
        self.assertEqual(kc._target("whisper", "licenses/example"), "licenses/whisper/example")
        self.assertEqual(kc._target("codex", "licenses/LICENSE"), "licenses/upstream/codex/LICENSE")
        self.assertEqual(len([p for p in self.specs["glyphs"]["fixed"] if p.endswith(".pbf")]), 257)

    def fake_web(self):
        spec = self.specs["ke-web"]
        folder = self.work / spec["source"]
        folder.mkdir(parents=True)
        data = {"ke-web.exe": b"local-app", "runtime.dll": b"sdk-code"}
        for name, payload in data.items():
            (folder / name).write_bytes(payload)
        rows = [rec(name, payload) for name, payload in data.items()]
        spec.update(fixed={"runtime.dll": [rows[1]["bytes"], rows[1]["sha256"]]}, generated=["ke-web.exe"])
        receipt = folder / spec["receipt"]
        dump(receipt, dict(files=rows, self_contained=True, runtime_identifier="win-x64",
                           source_files=[dict(path=p, **row) for p, row in kc._web_sources().items()],
                           runtime_packages=kc._web_packages(kc.checks.read_catalog()["ke-web"]),
                           sdk="10.0.403", runtime="10.0.14", target_framework="net10.0"))
        config = self.work / "components.json"
        dump(config, self.conf)
        return config, receipt

    def test_rejects_changed_runtime_dependencies(self):
        config, receipt = self.fake_web()
        manifest = json.loads(receipt.read_bytes())
        manifest["runtime_packages"][0]["sha256"] = "0" * 64
        dump(receipt, manifest)
        with patch.object(kc, "CONFIG", config), self.assertRaisesRegex(ValueError, "NuGet"):
            kc.inputs(self.work, {"web"})

    def test_assembly_emits_only_approved_files_and_full_digests(self):
        config, receipt = self.fake_web()
        (receipt.parent / "private.txt").write_text("private", encoding="utf8")
        with patch.object(kc, "CONFIG", config):
            items = kc.inputs(self.work, {"web"})
        self.assertEqual(len(items), 3)
        self.assertNotIn("private.txt", str(items))
        for item in items:
            self.assertEqual(item["kind"], "file")
            kc.checks.verify_file(Path(item["source"]), item)
        self.assertEqual([x["id"] for x in items if x["target"].endswith("ke-web.exe")], ["ke-web"])

    def test_web_rejects_stale_source_receipts(self):
        config, receipt = self.fake_web()
        value = kc._read(receipt)[0]
        self.assertTrue(any(x["path"] == "scripts/build-ke-web.ps1" for x in value["source_files"]))
        self.assertTrue(any(x["path"] == "src/KeWeb/Program.cs" for x in value["source_files"]))
        with patch.object(kc, "CONFIG", config):
            value["source_files"][0]["sha256"] = "0" * 64
            dump(receipt, value)
            with self.assertRaisesRegex(ValueError, "Web source snapshot"):
                kc.inputs(self.work, {"web"})
            del value["source_files"]
            dump(receipt, value)
            with self.assertRaisesRegex(ValueError, "Web source snapshot"):
                kc.inputs(self.work, {"web"})

    def test_receipt_cannot_replace_a_locked_runtime(self):
        config, receipt = self.fake_web()
        value = kc._read(receipt)[0]
        (receipt.parent / "runtime.dll").write_bytes(b"tampered")
        value["files"][1] = rec("runtime.dll", b"tampered")
        dump(receipt, value)
        with patch.object(kc, "CONFIG", config), self.assertRaisesRegex(ValueError, "changed locked output"):
            kc.inputs(self.work, {"web"})

    def test_receipt_cannot_introduce_new_paths_or_wrong_digest(self):
        config, receipt = self.fake_web()
        original = kc._read(receipt)[0]
        with patch.object(kc, "CONFIG", config):
            for name in ("private.txt", "../target", "runtime.DLL", "user/file"):
                with self.subTest(name=name):
                    dump(receipt, dict(original, files=original["files"] + [rec(name, b"1")]))
                    with self.assertRaises(ValueError):
                        kc.inputs(self.work, {"web"})
            dump(receipt, original)
            (receipt.parent / "ke-web.exe").write_bytes(b"tampering")
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                kc.inputs(self.work, {"web"})

    def test_whisper_rejects_missing_or_outdated_producer(self):
        spec = self.specs["whisper"]
        receipt = self.work / spec["source"] / "manifest.json"
        sources = kc.checks.read_catalog()["whisper"]["inputs"]
        record = dict(inputs=sources[:-1], model=sources[-1])
        for digest in (None, "0" * 64):
            if digest:
                record["producer_script_sha256"] = digest
                record["prerequisite_script_sha256"] = digest
            dump(receipt, record)
            with self.assertRaisesRegex(ValueError, "Whisper producer snapshot"):
                kc.inputs(self.work, {"whisper"})

    def test_source_tree_pin_and_known_empty_map_file(self):
        spec = self.specs["kiwix"]
        self.assertIn("config/kiwix-crt-headers-closure/publication-whitelist.json", spec["repo"])
        self.assertEqual(len([p for p in spec["repo"] if p.startswith("config/kiwix-crt-headers-closure/")]), 17)
        self.assertNotIn("build-records/acceptance/kiwix-3.8.2-zim.json", spec["fixed"])
        empty = kc._fixed(self.specs["map-ui"]["fixed"])["vendor/maplibre/maplibre-gl-shared.mjs"]
        self.assertEqual(empty["sha256"], hashlib.sha256(b"").hexdigest())
        with self.assertRaises(ValueError):
            kc._record({"bytes": 0, "sha256": "0" * 64})


if __name__ == "__main__":
    unittest.main()
