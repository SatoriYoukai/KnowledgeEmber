import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("assemble_release", ROOT / "scripts" / "assemble-release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class AssembleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="ke-assemble-unit-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.package = self.root / "包 中文"
        self.package.mkdir()
        (self.package / "index.html").write_bytes(b"first home")
        (self.package / "nested").mkdir()
        (self.package / "nested" / "guide.html").write_bytes(b"guide")
        self.resource = self.root / "组件 空格"
        self.resource.mkdir()
        (self.resource / "data.bin").write_bytes(b"resource")
        self.destination = self.root / "发布 中文"
        self.config = {
            "schema": 1, "destination": str(self.destination), "asset_store": str(self.root / "assets"),
            "staging": str(self.root / "staging"), "package_source": str(self.package),
            "components": [{"id": "resource", "kind": "tree", "source": str(self.resource),
                            "target": "resources/example", "source_url": "https://example.org/resource"}],
            "mutable_roots": ["user", "logs", "work"],
        }

    def test_strict_package_rejects_extra_nested_private_file(self):
        self.config["strict_package"] = True
        self.config["package_files"] = [
            dict(path=f.relative_to(self.package).as_posix(), bytes=f.stat().st_size,
                 sha256=hashlib.sha256(f.read_bytes()).hexdigest())
            for f in self.package.rglob("*") if f.is_file()]
        release.load_plan(self.config)
        (self.package / "nested" / "personal.txt").write_bytes(b"do not publish")
        with self.assertRaisesRegex(ValueError, "Unlisted package file"):
            release.load_plan(self.config)
        self.assertFalse(self.destination.exists())

    def assemble(self):
        return release.assemble(self.config)

    def manifest(self):
        return json.loads((self.destination / release.MANIFEST).read_text(encoding="utf-8"))

    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / "scripts" / "assemble-release.py"), *args],
                              cwd=self.root, capture_output=True, text=True, encoding="utf-8", timeout=30)

    def test_cli_requires_explicit_config_for_writes_and_supports_standalone_verify(self):
        for args in [(), ("--plan",), ("--verify",), ("--destination", str(self.destination))]:
            with self.subTest(args=args):
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("Supply --config", result.stderr)
        self.assertFalse(self.destination.exists())
        path = self.root / "local.json"
        path.write_text(json.dumps(self.config), encoding="utf-8-sig")
        plan = self.run_cli("--config", path.name, "--plan")
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertTrue(json.loads(plan.stdout)["ready"])
        self.assertFalse(self.destination.exists())
        built = self.run_cli("--config", path.name)
        self.assertEqual(built.returncode, 0, built.stderr)
        path.unlink()
        verified = self.run_cli("--verify", "--destination", str(self.destination))
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertTrue(json.loads(verified.stdout)["ok"])
        (self.destination / "index.html").write_bytes(b"test corruption")
        mismatch = self.run_cli("--verify", "--destination", str(self.destination))
        self.assertEqual(mismatch.returncode, 1, mismatch.stderr)
        self.assertFalse(json.loads(mismatch.stdout)["ok"])

    def test_predicted_manifest_binds_approved_inputs_before_publishing(self):
        self.assertIsNone(release.describe_plan(release.load_plan(self.config))["expected_manifest_sha256"])
        def pin(root):
            return [dict(path=f.relative_to(root).as_posix(), bytes=f.stat().st_size,
                         sha256=hashlib.sha256(f.read_bytes()).hexdigest())
                    for f in root.rglob("*") if f.is_file()]
        self.config["strict_package"] = True
        self.config["package_files"] = pin(self.package)
        self.config["components"][0]["expected_files"] = pin(self.resource)
        plan = release.describe_plan(release.load_plan(self.config))
        digest = plan["expected_manifest_sha256"]
        self.assertRegex(digest, r"^[a-f0-9]{64}$")
        self.assertFalse(plan["sha256_checked"])
        self.assertEqual(self.assemble()["manifest_sha256"], digest)
        verified = release.verify_release(self.destination, manifest_sha256=digest.upper())
        self.assertTrue(verified["ok"] and verified["pin_checked"])
        self.assertEqual(verified["manifest_sha256"], digest)
        manifest = self.destination / release.MANIFEST
        manifest.write_bytes(manifest.read_bytes() + b" ")
        self.assertTrue(release.verify_release(self.destination)["ok"])
        with patch.object(release.PREPARE, "digest", side_effect=AssertionError("payload already read")):
            with self.assertRaisesRegex(ValueError, "trusted SHA-256"):
                release.verify_release(self.destination, manifest_sha256=digest)
        result = self.run_cli("--verify", "--manifest-sha256", digest, "--destination", str(self.destination))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("trusted SHA-256", result.stderr)

    def test_explicit_approval_rejects_unpinned_or_changed_recipe_before_writes(self):
        with patch.object(release.PREPARE, "prepare_locks", side_effect=AssertionError("locked")):
            with self.assertRaisesRegex(ValueError, "previously approved"):
                release.assemble(self.config, expect_manifest="0" * 64)
        self.config["components"] = []
        self.config["package_files"] = [
            dict(path=f.relative_to(self.package).as_posix(), bytes=f.stat().st_size,
                 sha256=hashlib.sha256(f.read_bytes()).hexdigest())
            for f in self.package.rglob("*") if f.is_file()]
        plan = release.describe_plan(release.load_plan(self.config))
        pin = plan["expected_manifest_sha256"]
        for bad in ("0" * 64, "", pin + "\n", 123):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "previously approved"):
                release.assemble(self.config, expect_manifest=bad)
        with patch.object(release, "describe_plan", side_effect=[plan, dict(plan, expected_manifest_sha256=None)]):
            with self.assertRaisesRegex(ValueError, "previously approved"):
                release.assemble(self.config, expect_manifest=pin)
        self.assertFalse((self.destination / release.MANIFEST).exists())
        self.assertFalse((self.destination / "index.html").exists())
        path = self.root / "approved.json"
        path.write_text(json.dumps(self.config), encoding="utf-8")
        for mode in ("--plan", "--verify"):
            self.assertEqual(self.run_cli("--config", path.name, mode, "--expect-manifest", pin).returncode, 2)
        result = self.run_cli("--config", path.name, "--expect-manifest", pin.upper())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["approved_manifest_checked"])
        self.assertEqual(json.loads(result.stdout)["manifest_sha256"], pin)

    def test_plan_does_not_hash_write_lock_or_copy(self):
        with patch.object(release.PREPARE, "digest", side_effect=AssertionError("hash")), \
                patch.object(release.PREPARE, "atomic_copy", side_effect=AssertionError("copy")), \
                patch.object(release.PREPARE, "prepare_locks", side_effect=AssertionError("lock")), \
                patch.object(Path, "mkdir", side_effect=AssertionError("write")):
            report = release.describe_plan(release.load_plan(self.config))
        self.assertTrue(report["ready"])
        self.assertEqual(report["files"], 3)
        self.assertEqual(report["payload_bytes"], len(b"first homeguideresource"))
        self.assertFalse(self.destination.exists())

    def test_chinese_paths_assemble_and_repeat_without_copying(self):
        first = self.assemble()
        self.assertEqual(first["copied"], 3)
        with patch.object(release.PREPARE, "atomic_copy", side_effect=AssertionError("repeat copied")):
            second = self.assemble()
        self.assertEqual(second["skipped"], 3)
        self.assertTrue(release.verify_release(self.destination)["ok"])
        self.assertEqual(self.manifest()["status"], "candidate")
        self.assertEqual(self.manifest()["acceptance"], "pending")
        self.assertEqual(self.manifest()["release_label"], "v0.2-private-candidate")
        self.assertEqual(self.manifest()["distribution_status"], "distribution_blocked")
        self.assertNotIn(str(self.root), json.dumps(self.manifest()))
        self.assertEqual(self.manifest()["files"][2]["producer"]["component"], "resource")
        legacy = self.manifest()
        legacy.pop("release_label")
        legacy.pop("distribution_status")
        (self.destination / release.MANIFEST).write_text(json.dumps(legacy), encoding="utf-8")
        self.assertTrue(release.verify_release(self.destination)["ok"])

    def test_missing_input_with_expected_size_is_pending_in_plan(self):
        missing = self.root / "not-yet-downloaded.bin"
        self.config["components"] = [{"id": "pending", "kind": "file", "source": str(missing),
                                      "target": "models/tiny.gguf", "bytes": 1000, "sha256": "a" * 64}]
        report = release.describe_plan(release.load_plan(self.config))
        self.assertFalse(report["ready"])
        self.assertEqual(report["unresolved_components"], ["pending"])
        self.assertEqual(report["payload_bytes"], 1000 + len(b"first homeguide"))
        with self.assertRaises(ValueError):
            self.assemble()
        self.assertFalse(self.destination.exists())

    def test_missing_source_placeholder_blocks_real_assembly(self):
        self.config["components"][0]["source"] = None
        report = release.describe_plan(release.load_plan(self.config))
        self.assertFalse(report["ready"])
        with self.assertRaises(ValueError):
            self.assemble()
        self.assertFalse(self.destination.exists())

    def test_wrong_source_hash_fails_before_payload_is_written(self):
        self.config["components"][0]["expected_files"] = [
            {"path": "data.bin", "bytes": len(b"resource"), "sha256": "0" * 64}]
        with self.assertRaisesRegex(ValueError, "Source failed"):
            self.assemble()
        self.assertFalse((self.destination / "index.html").exists())
        self.assertFalse((self.destination / release.MANIFEST).exists())

    def test_zero_byte_maplibre_shared_module_is_preserved_for_file_and_tree(self):
        module = self.resource / "maplibre-gl-shared.mjs"
        module.write_bytes(b"")
        empty_hash = hashlib.sha256(b"").hexdigest()
        for kind in ("file", "tree"):
            with self.subTest(kind=kind):
                self.destination = self.root / ("发布-" + kind)
                self.config["destination"] = str(self.destination)
                if kind == "file":
                    self.config["components"] = [{"id": "maplibre", "kind": "file", "source": str(module),
                                                  "target": "resources/vendor/maplibre-gl-shared.mjs",
                                                  "bytes": 0, "sha256": empty_hash}]
                else:
                    self.config["components"] = [{"id": "maplibre", "kind": "tree", "source": str(self.resource),
                                                  "target": "resources/vendor", "expected_files": [
                                                      {"path": "maplibre-gl-shared.mjs", "bytes": 0,
                                                       "sha256": empty_hash}]}]
                self.assemble()
                output = self.destination / "resources/vendor/maplibre-gl-shared.mjs"
                self.assertTrue(output.is_file())
                self.assertEqual(output.stat().st_size, 0)
                record = next(record for record in self.manifest()["files"] if record["path"].endswith(module.name))
                self.assertEqual(record["bytes"], 0)
                self.assertEqual(record["sha256"], empty_hash)
                self.assertTrue(release.verify_release(self.destination)["ok"])

    def test_unknown_different_file_is_preserved(self):
        self.destination.mkdir()
        (self.destination / "index.html").write_bytes(b"operator note")
        with self.assertRaises(ValueError):
            self.assemble()
        self.assertEqual((self.destination / "index.html").read_bytes(), b"operator note")
        self.assertFalse((self.destination / release.MANIFEST).exists())

    def test_matching_managed_old_version_can_update(self):
        self.assemble()
        (self.package / "index.html").write_bytes(b"new home")
        self.assemble()
        self.assertEqual((self.destination / "index.html").read_bytes(), b"new home")
        self.assertTrue(release.verify_release(self.destination)["ok"])

    def test_locally_modified_managed_file_is_preserved(self):
        self.assemble()
        receipt = (self.destination / release.MANIFEST).read_bytes()
        (self.destination / "index.html").write_bytes(b"operator changed home")
        (self.package / "index.html").write_bytes(b"new home")
        with self.assertRaises(ValueError):
            self.assemble()
        self.assertEqual((self.destination / "index.html").read_bytes(), b"operator changed home")
        self.assertEqual((self.destination / release.MANIFEST).read_bytes(), receipt)

    def test_unmanaged_old_record_does_not_authorize_replacement(self):
        self.assemble()
        manifest = self.manifest()
        for record in manifest["files"]:
            record["managed"] = False
        (self.destination / release.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        (self.package / "index.html").write_bytes(b"new home")
        with self.assertRaises(ValueError):
            self.assemble()
        self.assertEqual((self.destination / "index.html").read_bytes(), b"first home")

    def test_unknown_user_files_preserved_counted_and_excluded_from_manifest(self):
        (self.destination / "user").mkdir(parents=True)
        user = self.destination / "user" / "private notes.txt"
        user.write_bytes(b"private")
        (self.destination / "assets.json").write_bytes(b"base preparer receipt")
        report = self.assemble()
        self.assertEqual(len(report["preserved_files"]), 2)
        self.assertEqual(user.read_bytes(), b"private")
        self.assertNotIn("private notes", json.dumps(self.manifest()))
        self.assertEqual((self.destination / "assets.json").read_bytes(), b"base preparer receipt")
        actual = sum(path.stat().st_size for path in self.destination.rglob("*") if path.is_file())
        self.assertEqual(report["total_bytes"], actual)
        verification = release.verify_release(self.destination)
        self.assertFalse(verification["ok"])
        self.assertEqual(len(verification["untracked_files"]), 2)

    def test_mutable_files_are_allowed_by_verify(self):
        self.assemble()
        (self.destination / "user").mkdir()
        (self.destination / "user" / "notes.txt").write_bytes(b"private")
        report = release.verify_release(self.destination)
        self.assertTrue(report["ok"])
        self.assertEqual(report["untracked_files"], [{"path": "user/notes.txt", "bytes": 7, "mutable": True}])

    def test_explicit_adoption_keeps_preparer_receipt_bytes_and_tracks_hash(self):
        self.destination.mkdir()
        receipt = json.dumps({"schema": 1, "assets": []}).encode("utf-8")
        (self.destination / "assets.json").write_bytes(receipt)
        self.config["adopt_existing"] = ["assets.json"]
        self.assemble()
        self.assertEqual((self.destination / "assets.json").read_bytes(), receipt)
        record = next(record for record in self.manifest()["files"] if record["path"] == "assets.json")
        self.assertEqual(record["sha256"], hashlib.sha256(receipt).hexdigest())
        self.assertEqual(record["producer"], {"component": "prepare-ke-batch-receipt"})
        self.assertTrue(release.verify_release(self.destination)["ok"])
        self.assemble()

    def test_adoption_rejects_arbitrary_user_file_names(self):
        self.config["adopt_existing"] = ["user/notes.txt"]
        with self.assertRaises(ValueError):
            release.load_plan(self.config)
        self.assertFalse(self.destination.exists())

    def test_source_logs_work_and_user_files_are_excluded(self):
        for name in ("logs", "work", "user"):
            (self.resource / name).mkdir()
            (self.resource / name / "private.txt").write_bytes(b"excluded")
        (self.resource / "debug.log").write_bytes(b"excluded")
        plan = release.describe_plan(release.load_plan(self.config))
        self.assertEqual(len(plan["excluded_sources"]), 4)
        self.assemble()
        self.assertFalse((self.destination / "resources/example/user").exists())

    def build_log_component(self):
        source = self.resource / "compiler.LOG"
        content = b"fixed build and signature evidence\n"
        source.write_bytes(content)
        return {"id": "build-log", "kind": "file", "source": str(source),
                "target": "BUILD-RECORDS/projects/compiler.LOG", "include_build_log": True,
                "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}

    def test_explicit_pinned_build_log_is_planned_copied_and_verified(self):
        component = self.build_log_component()
        self.config["components"] = [component]
        with patch.object(release.PREPARE, "digest", side_effect=AssertionError("hash")), \
                patch.object(Path, "mkdir", side_effect=AssertionError("write")):
            plan = release.describe_plan(release.load_plan(self.config))
        self.assertTrue(plan["ready"])
        self.assertFalse(self.destination.exists())
        self.assemble()
        output = self.destination / component["target"]
        self.assertEqual(output.read_bytes(), Path(component["source"]).read_bytes())
        record = next(item for item in self.manifest()["files"] if item["path"] == component["target"])
        self.assertEqual(record["sha256"], component["sha256"])
        self.assertTrue(release.verify_release(self.destination)["ok"])
        output.write_bytes(b"tampered build evidence")
        self.assertFalse(release.verify_release(self.destination)["ok"])

    def test_build_log_default_rejection_and_strict_true_flag(self):
        component = self.build_log_component()
        component.pop("include_build_log")
        self.config["components"] = [component]
        with self.assertRaises(ValueError):
            release.load_plan(self.config)
        for value in (False, None, 0, 1, "true", [], {}):
            component["include_build_log"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                release.load_plan(self.config)
        self.assertFalse(self.destination.exists())

    def test_build_logs_require_complete_valid_size_and_hash(self):
        original = self.build_log_component()
        invalid_records = ({"bytes": None}, {"bytes": True}, {"bytes": -1}, {"sha256": "bad"},
                           {"sha256": None}, {"bytes": original["bytes"] + 1})
        for missing in ("bytes", "sha256"):
            component = copy.deepcopy(original)
            component.pop(missing)
            self.config["components"] = [component]
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                release.load_plan(self.config)
        for changes in invalid_records:
            component = {**original, **changes}
            self.config["components"] = [component]
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                release.load_plan(self.config)
        self.config["components"] = [{**original, "sha256": "0" * 64}]
        with self.assertRaisesRegex(ValueError, "Source failed"):
            self.assemble()
        self.assertFalse(self.destination.exists())

    def test_build_logs_require_ordinary_explicit_file_sources(self):
        original = self.build_log_component()
        directory = self.resource / "directory.log"
        directory.mkdir()
        for changes in ({"kind": "tree", "source": str(self.resource)}, {"source": str(directory)},
                        {"source": str(self.resource / "missing.log")}, {"source": None}):
            self.config["components"] = [{**original, **changes}]
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                release.load_plan(self.config)
        self.assertFalse(self.destination.exists())

    def test_build_logs_require_strict_build_records_target_and_log_suffixes(self):
        original = self.build_log_component()
        for target in ("compiler.log", "build-records-other/compiler.log", "nested/build-records/compiler.log",
                       "user/compiler.log", "build-records/compiler.txt", "build-records",
                       "build-records/../compiler.log", "build-records//compiler.log", "build-records/NUL.log"):
            self.config["components"] = [{**original, "target": target}]
            with self.subTest(target=target), self.assertRaises(ValueError):
                release.load_plan(self.config)
        for suffix in (".lock", ".partial", ".part", ".pyc", ".txt"):
            source = self.resource / ("compiler" + suffix)
            source.write_bytes(Path(original["source"]).read_bytes())
            self.config["components"] = [{**original, "source": str(source)}]
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                release.load_plan(self.config)
        self.assertFalse(self.destination.exists())

    def test_interruption_keeps_old_manifest_and_retry_reuses_checked_files(self):
        self.assemble()
        old_manifest = (self.destination / release.MANIFEST).read_bytes()
        (self.package / "index.html").write_bytes(b"new home")
        (self.resource / "data.bin").write_bytes(b"new resource")
        original = release.PREPARE.atomic_copy

        def interrupted(source, output, sha256, size):
            if output.name == "data.bin":
                raise OSError("simulated interruption")
            return original(source, output, sha256, size)

        with patch.object(release.PREPARE, "atomic_copy", side_effect=interrupted), self.assertRaises(OSError):
            self.assemble()
        self.assertEqual((self.destination / "index.html").read_bytes(), b"new home")
        self.assertEqual((self.destination / release.MANIFEST).read_bytes(), old_manifest)
        self.assertFalse(release.verify_release(self.destination)["ok"])
        final = self.assemble()
        self.assertGreaterEqual(final["skipped"], 2)
        self.assertTrue(release.verify_release(self.destination)["ok"])

    def test_manifest_commit_failure_preserves_previous_manifest(self):
        self.assemble()
        receipt = (self.destination / release.MANIFEST).read_bytes()
        (self.package / "index.html").write_bytes(b"new home")
        original = Path.replace

        def fail_commit(path, target):
            if path.name == release.MANIFEST:
                raise OSError("commit interrupted")
            return original(path, target)

        with patch.object(Path, "replace", fail_commit), self.assertRaises(OSError):
            self.assemble()
        self.assertEqual((self.destination / release.MANIFEST).read_bytes(), receipt)
        self.assemble()
        self.assertTrue(release.verify_release(self.destination)["ok"])

    def test_manifest_modified_during_copy_is_preserved(self):
        self.assemble()
        (self.package / "index.html").write_bytes(b"new home")
        original = release.PREPARE.atomic_copy
        changed = b"operator manifest"

        def modify_manifest(source, output, sha256, size):
            result = original(source, output, sha256, size)
            (self.destination / release.MANIFEST).write_bytes(changed)
            return result

        with patch.object(release.PREPARE, "atomic_copy", side_effect=modify_manifest), self.assertRaises(ValueError):
            self.assemble()
        self.assertEqual((self.destination / release.MANIFEST).read_bytes(), changed)

    def test_new_unknown_file_during_copy_is_counted(self):
        original = release.PREPARE.atomic_copy

        def create_unknown(source, output, sha256, size):
            result = original(source, output, sha256, size)
            (self.destination / "operator.txt").write_bytes(b"operator added")
            return result

        with patch.object(release.PREPARE, "atomic_copy", side_effect=create_unknown):
            report = self.assemble()
        actual = sum(path.stat().st_size for path in self.destination.rglob("*") if path.is_file())
        self.assertEqual(report["total_bytes"], actual)
        self.assertEqual(report["preserved_files"], [{"path": "operator.txt", "bytes": len(b"operator added")}])

    def test_limit_counts_manifest_and_unknown_files_at_exact_boundary(self):
        self.destination.mkdir()
        (self.destination / "operator.txt").write_bytes(b"unknown")
        report = self.assemble()
        self.config["limit_bytes"] = report["total_bytes"]
        self.assertEqual(self.assemble()["total_bytes"], report["total_bytes"])
        self.config["limit_bytes"] -= 1
        with self.assertRaises(ValueError):
            self.assemble()
        self.assertEqual((self.destination / "operator.txt").read_bytes(), b"unknown")

    def test_verify_detects_corruption_and_needs_no_original_sources(self):
        self.assemble()
        (self.package / "index.html").unlink()
        self.assertTrue(release.verify_release(self.destination)["ok"])
        (self.destination / "resources/example/data.bin").write_bytes(b"corrupt!")
        self.assertFalse(release.verify_release(self.destination)["ok"])

    def test_duplicate_case_and_file_directory_collisions_fail_before_writes(self):
        for target in ("INDEX.HTML", "nested", "resources/example/data.bin/child"):
            config = copy.deepcopy(self.config)
            config["components"].append({"id": "collision", "kind": "file",
                                         "source": str(self.resource / "data.bin"), "target": target})
            with self.subTest(target=target), self.assertRaises(ValueError):
                release.load_plan(config)
        self.assertFalse(self.destination.exists())

    def test_unsafe_output_paths_are_rejected(self):
        for target in ("../escape", "resources/NUL", "resources/a.", "resources/a ",
                       "release-manifest.json/child.txt", "RELEASE-MANIFEST.JSON/child.txt"):
            config = copy.deepcopy(self.config)
            config["components"][0]["target"] = target
            with self.subTest(target=target), self.assertRaises(ValueError):
                release.load_plan(config)
        for destination in (str(Path(self.root.anchor)), str(self.package / "release"), str(self.root)):
            with self.subTest(destination=destination), self.assertRaises(ValueError):
                release.load_plan(self.config, destination)

    def test_large_sources_work_on_explicit_paths_without_drive_assumptions(self):
        self.config["components"].append({
            "id": "model", "kind": "file", "target": "models/large.gguf",
            "source": str(self.root / "large.gguf"), "bytes": 68_000_000_000, "sha256": "1" * 64,
        })
        override = self.root / "another drive"
        with patch.object(release.PREPARE, "digest", side_effect=AssertionError("hash")):
            plan = release.load_plan(self.config, str(override))
        self.assertEqual(plan["destination"], override)
        self.assertEqual(plan["unresolved"], ["model"])
        self.assertGreater(release.describe_plan(plan)["additional_space_budget_bytes"], 68_000_000_000)
        self.assertFalse(override.exists())

    def test_insufficient_free_space_preserves_destination_before_hashing_or_writing(self):
        with patch.object(release.PREPARE.shutil, "disk_usage") as usage, \
                patch.object(release.PREPARE, "digest", side_effect=AssertionError("hash")):
            usage.return_value.free = release.PREPARE.RESERVE
            with self.assertRaises(OSError):
                self.assemble()
        self.assertFalse((self.destination / "index.html").exists())
        self.assertFalse((self.destination / release.MANIFEST).exists())

    def test_unreviewed_manuals_block_plan_and_cannot_be_injected_as_a_component(self):
        with patch.object(release.PREPARE, "verify_manuals", side_effect=ValueError("manuals")) as verify:
            with self.assertRaisesRegex(ValueError, "manuals"):
                release.load_plan(self.config)
            verify.assert_called_once_with(self.package)
        self.config["components"][0]["target"] = "Resources/Manuals"
        with self.assertRaisesRegex(ValueError, "reviewed package_source"):
            self.assemble()
        self.assertFalse(self.destination.exists())

    def test_data_from_legacy_manuals_is_rejected_before_writing(self):
        legacy = self.package / "resources" / "manuals" / "handbook"
        legacy.mkdir(parents=True)
        (legacy / "quick-cards.html").write_text("retired draft", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.assemble()
        self.assertFalse(self.destination.exists())

    def test_same_size_prepared_model_corruption_is_rejected_before_copy(self):
        models = self.package / "models"
        models.mkdir()
        expected = b"pinned model"
        (models / "demo.gguf").write_bytes(b"X" * len(expected))
        self.config["package_files"] = [{
            "path": "models/demo.gguf", "bytes": len(expected), "sha256": hashlib.sha256(expected).hexdigest()
        }]
        self.assertTrue(release.describe_plan(release.load_plan(self.config))["ready"])
        with self.assertRaisesRegex(ValueError, "Source failed"):
            self.assemble()
        self.assertFalse((self.destination / "models" / "demo.gguf").exists())
        self.assertFalse((self.destination / release.MANIFEST).exists())

    def test_stale_manuals_preserved_without_assembling_over_them(self):
        folder = self.destination / "resources" / "manuals"
        folder.mkdir(parents=True)
        stale = folder / "outdated.html"
        stale.write_bytes(b"do not publish")
        with self.assertRaisesRegex(ValueError, "stale manual"):
            self.assemble()
        self.assertEqual(stale.read_bytes(), b"do not publish")
        self.assertFalse((self.destination / release.MANIFEST).exists())

    def test_verify_cannot_raise_or_disable_the_hard_byte_limit(self):
        for limit in (release.PREPARE.LIMIT + 1, 0, -1, True, 1.5, "100", None):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                release.verify_release(self.destination, limit)

    @unittest.skipUnless(os.name == "nt", "requires Windows junctions")
    def test_junction_source_and_destination_ancestors_are_rejected(self):
        junction = self.root / "linked-input"
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(self.resource)],
                                capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        try:
            config = copy.deepcopy(self.config)
            config["components"][0]["source"] = str(junction)
            with self.assertRaises(ValueError):
                release.load_plan(config)
            with self.assertRaises(ValueError):
                release.load_plan(self.config, str(junction / "release"))
        finally:
            junction.rmdir()

    def test_manifest_escape_and_duplicate_records_are_rejected(self):
        self.assemble()
        original = self.manifest()
        for relative in ("../outside", "NUL", original["files"][1]["path"]):
            manifest = copy.deepcopy(original)
            manifest["files"][0]["path"] = relative
            (self.destination / release.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                release.verify_release(self.destination)

    def test_staged_unmanaged_file_is_reused_or_rejected_without_replacement(self):
        data = b"A" * 65536
        (self.package / "staged.bin").write_bytes(data)
        self.destination.mkdir()
        output = self.destination / "staged.bin"
        output.write_bytes(b"B" * len(data))
        plan = release.describe_plan(release.load_plan(self.config))
        self.assertLess(plan["additional_space_budget_bytes"], len(data))
        with self.assertRaisesRegex(ValueError, "ownership"):
            self.assemble()
        self.assertEqual(output.read_bytes(), b"B" * len(data))
        self.assertFalse((self.destination / release.MANIFEST).exists())
        output.write_bytes(data)
        self.assemble()
        self.assertTrue(release.verify_release(self.destination)["ok"])

    def test_incremental_update_space_budget_excludes_existing_matching_files(self):
        big_data = b"X" * 1024 * 1024
        big_sha = hashlib.sha256(big_data).hexdigest()
        big_file = self.resource / "big.bin"
        big_file.write_bytes(big_data)
        self.config["components"].append({
            "id": "big", "kind": "file", "source": str(big_file),
            "target": "resources/big.bin", "bytes": len(big_data), "sha256": big_sha
        })
        self.assemble()
        (self.package / "index.html").write_bytes(b"updated home")
        plan = release.describe_plan(release.load_plan(self.config))
        self.assertLess(plan["additional_space_budget_bytes"], len(big_data))


if __name__ == "__main__":
    unittest.main()
