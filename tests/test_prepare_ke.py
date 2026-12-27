import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile


SOURCE = Path(__file__).resolve().parents[1] / "prepare-ke.py"
SPEC = importlib.util.spec_from_file_location("prepare_ke", SOURCE)
ke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ke)


def asset_for(data, key="tiny-model", target="models/测试 文件.gguf", kind="file", optional=False):
    return {
        "id": key,
        "kind": kind,
        "url": f"https://huggingface.co/owner/repo/resolve/{'a' * 40}/{key}",
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "target": target,
        "optional": optional,
    }


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="ke-unit-")
        self.root = Path(self.temporary.name)
        self.project = self.root / "源码 中文"
        self.project.mkdir()
        (self.project / "package").mkdir()
        (self.project / "package" / "Start-KE.exe").write_bytes(b"test launcher")
        (self.project / "package" / "guide.html").write_text("指南", encoding="utf-8")
        (self.project / "LICENSE").write_bytes(b"test notice")
        (self.project / "THIRD-PARTY.md").write_text("许可证", encoding="utf-8")
        (self.project / "config").mkdir()
        (self.project / "config/package-files.json").write_text(json.dumps({
            "schema": 1, "files": ["package/guide.html", "LICENSE", "THIRD-PARTY.md"]
        }), encoding="utf-8")
        self.destination = self.root / "发布 中文 空格"
        self.store = self.root / "已校验 资产"
        self.staging = self.root / "下载 暂存"
        self.here_patch = patch.object(ke, "HERE", self.project)
        self.here_patch.start()
        self.addCleanup(self.here_patch.stop)
        self.addCleanup(self.temporary.cleanup)
        self.output_patch = patch("sys.stdout", new_callable=io.StringIO)
        self.output_patch.start()
        self.addCleanup(self.output_patch.stop)
        self.data = "可核验的小样本".encode("utf-8")
        self.asset = asset_for(self.data)
        self.write_manifest([self.asset])

    def write_manifest(self, assets):
        (self.project / "assets.json").write_text(json.dumps({"schema": 1, "assets": assets}), encoding="utf-8")

    def prepare_directories(self):
        for path in (self.destination, self.store, self.staging):
            path.mkdir(parents=True, exist_ok=True)

    def curl_result(self, command, check=False):
        output = Path(command[command.index("--output") + 1])
        output.write_bytes(self.data)
        return subprocess.CompletedProcess(command, 0)

    def main_args(self, *extra):
        return [str(SOURCE), "--destination", str(self.destination), "--asset-store", str(self.store),
                "--staging", str(self.staging), *extra]

    def test_preview_ignores_private_files_inside_package_source(self):
        unexpected = self.project / "package" / "resources" / "private"
        unexpected.mkdir(parents=True)
        (unexpected / "notes.txt").write_bytes(b"private")
        ke.publish_package(self.destination, [self.asset])
        self.assertFalse((self.destination / "resources").exists())
        self.assertEqual((self.destination / "Start-KE.exe").read_bytes(), b"test launcher")

    def test_pinned_package_input_cannot_be_missing(self):
        (self.project / "package/guide.html").unlink()
        with self.assertRaises(OSError):
            ke.publish_package(self.destination, [self.asset])
        self.assertFalse(self.destination.exists())

    def test_valid_chinese_and_middle_spaces(self):
        self.assertEqual(ke.safe_path("models/中文 模型.gguf"), Path("models") / "中文 模型.gguf")

    def test_windows_unsafe_names_are_rejected(self):
        for name in ("../x", "/x", "models/.. /x", "models/CON", "models/con.txt", "models/CON .txt",
                     "models/NUL", "models/LPT9.gguf", "models/COM¹.bin", "models/foo.", "models/foo ",
                     "models/a:b", "models/a\\b", "models//a", "models/./a", "models/a?b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                ke.safe_path(name)

    def test_missing_hash_or_size_rejected_before_io(self):
        for field in ("sha256", "bytes"):
            for value in (None, "", -1):
                with self.subTest(field=field, value=value):
                    invalid = {**self.asset, field: value}
                    self.write_manifest([invalid])
                    with patch.object(ke.subprocess, "run") as run, self.assertRaises(ValueError):
                        ke.load_assets(False)
                    run.assert_not_called()
        invalid = dict(self.asset)
        del invalid["sha256"]
        self.write_manifest([invalid])
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            ke.load_assets(False)
        self.assertFalse(self.store.exists())
        self.assertFalse(self.destination.exists())

    def test_ids_include_optional_and_reject_unknown(self):
        optional = asset_for(b"other", "optional-model", "models/other.gguf", optional=True)
        self.write_manifest([self.asset, optional])
        self.assertEqual(ke.load_assets(False), [self.asset])
        self.assertEqual(ke.load_assets(False, {optional["id"]}), [optional])
        self.assertEqual(len(ke.load_assets(True)), 2)
        with self.assertRaises(ValueError):
            ke.load_assets(True, {"absent"})

    def test_plan_is_zero_write_and_zero_download(self):
        with patch("sys.argv", self.main_args("--ids", self.asset["id"], "--plan")), \
                patch.object(ke.subprocess, "run") as run:
            ke.main()
        run.assert_not_called()
        self.assertFalse(self.destination.exists())
        self.assertFalse(self.store.exists())
        self.assertFalse(self.staging.exists())

    def test_explicit_empty_ids_is_rejected_without_default_download(self):
        for selection in (",", ",,,", ""):
            with self.subTest(selection=selection):
                with patch("sys.argv", self.main_args("--ids", selection)), \
                        patch("sys.stderr", new_callable=io.StringIO), patch.object(ke.subprocess, "run") as run, \
                        self.assertRaises(SystemExit) as raised:
                    ke.main()
                self.assertEqual(raised.exception.code, 2)
                run.assert_not_called()
        self.assertFalse(self.destination.exists())
        self.assertFalse(self.store.exists())
        self.assertFalse(self.staging.exists())

    def test_main_populates_cache_release_and_licenses_once(self):
        with patch("sys.argv", self.main_args()), patch.object(ke.shutil, "which", return_value="curl"), \
                patch.object(ke.subprocess, "run", side_effect=self.curl_result) as run:
            ke.main()
            ke.main()
        self.assertEqual(run.call_count, 1)
        self.assertEqual((self.destination / self.asset["target"]).read_bytes(), self.data)
        self.assertEqual((self.store / f"{self.asset['sha256']}.asset").read_bytes(), self.data)
        self.assertTrue((self.destination / "THIRD-PARTY.md").is_file())
        self.assertEqual((self.destination / "LICENSE").read_bytes(), b"test notice")
        self.assertEqual(list(self.staging.iterdir()), [])
        self.assertFalse((self.store / ".prepare.lock").exists())
        self.assertEqual(len(list(self.store.iterdir())), 1)

    def test_second_release_uses_same_cached_asset(self):
        self.prepare_directories()
        with patch.object(ke.subprocess, "run", side_effect=self.curl_result) as run:
            ke.prepare_asset(self.asset, self.destination, self.staging, "curl", self.store)
            second = self.root / "另一盘 发布"
            ke.prepare_asset(self.asset, second, self.staging, "curl", self.store)
        self.assertEqual(run.call_count, 1)
        self.assertEqual((second / self.asset["target"]).read_bytes(), self.data)

    def test_existing_release_can_seed_missing_cache_without_download(self):
        self.prepare_directories()
        output = self.destination / self.asset["target"]
        output.parent.mkdir()
        output.write_bytes(self.data)
        with patch.object(ke.subprocess, "run") as run:
            ke.prepare_asset(self.asset, self.destination, self.staging, "curl", self.store)
        run.assert_not_called()
        self.assertTrue(ke.verify(self.store / f"{self.asset['sha256']}.asset", self.asset["sha256"]))

    def test_existing_bad_release_is_preserved(self):
        self.prepare_directories()
        output = self.destination / self.asset["target"]
        output.parent.mkdir()
        output.write_bytes(b"operator file")
        with patch.object(ke.subprocess, "run") as run, self.assertRaises(ValueError):
            ke.prepare_asset(self.asset, self.destination, self.staging, "curl", self.store)
        run.assert_not_called()
        self.assertEqual(output.read_bytes(), b"operator file")

    def test_existing_bad_cache_is_preserved(self):
        self.prepare_directories()
        cached = self.store / f"{self.asset['sha256']}.asset"
        cached.write_bytes(b"operator file")
        with patch.object(ke.subprocess, "run") as run, self.assertRaises(ValueError):
            ke.prepare_asset(self.asset, self.destination, self.staging, "curl", self.store)
        run.assert_not_called()
        self.assertEqual(cached.read_bytes(), b"operator file")

    def test_bad_download_stays_in_staging_and_next_attempt_restarts(self):
        self.prepare_directories()
        partial = self.staging / f"{self.asset['sha256']}.part"
        bad = b"x" * len(self.data)

        def wrong_download(command, check=False):
            partial.write_bytes(bad)
            return subprocess.CompletedProcess(command, 0)

        with patch.object(ke.subprocess, "run", side_effect=wrong_download), self.assertRaises(ValueError):
            ke.prepare_asset(self.asset, self.destination, self.staging, "curl", self.store)
        self.assertEqual(partial.read_bytes(), bad)
        self.assertEqual(list(self.store.iterdir()), [])
        self.assertFalse((self.destination / self.asset["target"]).exists())

        def restarted_download(command, check=False):
            self.assertFalse(partial.exists())
            return self.curl_result(command, check)

        with patch.object(ke.subprocess, "run", side_effect=restarted_download):
            ke.prepare_asset(self.asset, self.destination, self.staging, "curl", self.store)
        failed = list(self.staging.glob("*.failed-*.part"))
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0].read_bytes(), bad)

    def test_download_failure_preserves_previous_good_release(self):
        self.prepare_directories()
        (self.destination / "keep.txt").write_bytes(b"good release")
        cached = self.store / ("0" * 64 + ".asset")
        cached.write_bytes(b"previous verified asset")
        with patch.object(ke.subprocess, "run", return_value=subprocess.CompletedProcess([], 28)), \
                self.assertRaises(OSError):
            ke.prepare_asset(self.asset, self.destination, self.staging, "curl", self.store)
        self.assertEqual((self.destination / "keep.txt").read_bytes(), b"good release")
        self.assertEqual(cached.read_bytes(), b"previous verified asset")

    def test_interrupted_copy_has_no_partial_final_file(self):
        self.prepare_directories()
        source = self.root / "source.bin"
        source.write_bytes(self.data)
        output = self.destination / "copied.bin"

        def interrupted(read, write, size):
            write.write(read.read(1))
            raise OSError("simulated interruption")

        with patch.object(ke.shutil, "copyfileobj", side_effect=interrupted), self.assertRaises(OSError):
            ke.atomic_copy(source, output, self.asset["sha256"], len(self.data))
        self.assertFalse(output.exists())
        self.assertEqual(list(self.destination.iterdir()), [])
        self.assertEqual(source.read_bytes(), self.data)

    def test_atomic_copy_preserves_source_mode_before_publishing(self):
        self.prepare_directories()
        source = self.root / "Start-KE.command"
        source.write_bytes(self.data)
        output = self.destination / source.name
        with patch.object(ke.shutil, "copymode", wraps=shutil.copymode) as copy_mode:
            ke.atomic_copy(source, output, self.asset["sha256"], len(self.data))
        copy_mode.assert_called_once()
        self.assertEqual(copy_mode.call_args.args[0], source)
        self.assertEqual(copy_mode.call_args.args[1].parent, output.parent)
        self.assertEqual(output.read_bytes(), self.data)

    def test_atomic_copy_keeps_posix_execute_or_windows_read_only_mode(self):
        self.prepare_directories()
        source = self.root / "Start-KE.command"
        source.write_bytes(self.data)
        # Windows chmod only exposes the read-only flag. Exercise an actual
        # non-default mode on either platform, including the final rename.
        mode = 0o444 if os.name == "nt" else 0o755
        source.chmod(mode)
        output = self.destination / source.name
        try:
            ke.atomic_copy(source, output, self.asset["sha256"], len(self.data))
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), mode)
            self.assertEqual(output.read_bytes(), self.data)
        finally:
            if os.name == "nt":
                for path in (source, output):
                    if path.exists():
                        path.chmod(0o666)

    def test_locks_protect_shared_cache_across_destinations_and_staging(self):
        with ke.prepare_locks(self.destination, self.store, self.staging):
            with self.assertRaises(OSError):
                with ke.prepare_locks(self.root / "another-release", self.store, self.root / "another-staging"):
                    self.fail("shared cache lock was bypassed")
            self.assertTrue((self.store / ".prepare.lock").exists())
        self.assertFalse((self.store / ".prepare.lock").exists())

    def test_windows_archive_preflights_existing_files(self):
        self.prepare_directories()
        archive = self.root / "runtime.zip"
        with zipfile.ZipFile(archive, "w") as zip_file:
            zip_file.writestr("root/llama-server.exe", b"runtime")
            zip_file.writestr("root/ggml.dll", b"library")
        runtime_asset = asset_for(archive.read_bytes(), "runtime", "runtimes/windows-x64-cpu", "archive")
        target = self.destination / runtime_asset["target"]
        target.mkdir(parents=True)
        (target / "ggml.dll").write_bytes(b"operator library")
        with self.assertRaises(ValueError):
            ke.extract_windows(archive, target, self.staging, runtime_asset)
        self.assertFalse((target / "llama-server.exe").exists())
        self.assertEqual((target / "ggml.dll").read_bytes(), b"operator library")

    def test_windows_archive_rejects_device_name(self):
        self.prepare_directories()
        archive = self.root / "runtime.zip"
        with zipfile.ZipFile(archive, "w") as zip_file:
            zip_file.writestr("root/NUL", b"invalid")
        runtime_asset = asset_for(archive.read_bytes(), "runtime", "runtimes/windows-x64-cpu", "archive")
        with self.assertRaises(ValueError):
            ke.extract_windows(archive, self.destination / runtime_asset["target"], self.staging, runtime_asset)

    def test_receipt_merges_successive_selected_batches(self):
        self.prepare_directories()
        other = asset_for(b"other", "other", "models/other.gguf")
        ke.publish_package(self.destination, [self.asset])
        ke.publish_package(self.destination, [other])
        receipt = json.loads((self.destination / "assets.json").read_text(encoding="utf-8"))
        self.assertEqual([asset["id"] for asset in receipt["assets"]], [self.asset["id"], other["id"]])

    @unittest.skipUnless(os.name == "nt" and os.environ.get("KE_TEST_SECOND_VOLUME"), "set KE_TEST_SECOND_VOLUME to an independent scratch directory")
    def test_actual_cross_drive_staging_cache_and_chinese_release(self):
        with tempfile.TemporaryDirectory(prefix="ke-unit-cross-", dir=os.environ["KE_TEST_SECOND_VOLUME"]) as other_drive:
            self.store = Path(other_drive) / "已校验 资产"
            self.staging = Path(other_drive) / "下载 暂存"
            self.prepare_directories()
            self.assertNotEqual(self.destination.drive.casefold(), self.store.drive.casefold())
            with patch.object(ke.subprocess, "run", side_effect=self.curl_result):
                ke.prepare_asset(self.asset, self.destination, self.staging, "curl", self.store)
            self.assertEqual((self.destination / self.asset["target"]).read_bytes(), self.data)

    def test_cross_volume_cache_promotion_copies_then_removes_partial(self):
        self.prepare_directories()
        original_replace = Path.replace

        def cross_volume(path, target):
            if path.suffix == ".part":
                raise OSError(errno.EXDEV, "simulated different volumes")
            return original_replace(path, target)

        with patch.object(ke.subprocess, "run", side_effect=self.curl_result), \
                patch.object(Path, "replace", cross_volume):
            cached = ke.cached_asset(self.asset, self.store, self.staging, "curl")
        self.assertEqual(cached.read_bytes(), self.data)
        self.assertEqual(list(self.staging.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
