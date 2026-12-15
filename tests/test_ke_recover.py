"""Windows two-copy recovery integration tests. All payloads are synthetic and temporary."""
import argparse
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / ".ke" / "tools" / "KE-Recover.exe"
SPEC = importlib.util.spec_from_file_location("ke_integrity", ROOT / "scripts" / "ke_integrity.py")
ke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ke)


def digest(path):
    result = sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(65536), b""):
            result.update(block)
    return result.hexdigest()


class RecoverWindowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.name != "nt" or not EXE.is_file():
            raise unittest.SkipTest("Build KE-Recover.exe on Windows first.")

    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="ke-recovery-test-")
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name).resolve()
        self.a, self.b = self.base / "第一 份", self.base / "第二份"
        self.target, self.index = self.base / "全新 副本", self.base / "独立清单.json"
        self.name = "文档/一份 资料.txt"
        self.asset = self.a / self.name
        self.asset.parent.mkdir(parents=True)
        self.asset.write_bytes(b"reference bytes")

    def prepare(self, release=False):
        self.pin = ke.create(self.a, self.index, standalone=not release)["manifest_sha256"]
        shutil.copytree(self.a, self.b)
        self.manifest = json.loads(self.index.read_bytes())

    def repin(self):
        self.index.write_bytes(json.dumps(self.manifest, ensure_ascii=True).encode("utf-8"))
        self.pin = digest(self.index)

    def command(self, first=None, second=None, target=None, manifest=None, pin=None):
        return [first or self.a, second or self.b, target or self.target, manifest or self.index,
                "--sha256", self.pin if pin is None else pin]

    def invoke(self, args, code, stdin=""):
        result = subprocess.run([EXE, *args], cwd=self.base, capture_output=True,
                                input=stdin, encoding="utf-8", timeout=60)
        message = result.stdout + result.stderr
        self.assertEqual(result.returncode, code, message)
        return message

    def report(self, code=0, **overrides):
        result = json.loads(self.invoke([*self.command(**overrides), "--json"], code))
        self.assertEqual((result["exit_code"], result["ok"]), (code, code == 0))
        if code:
            self.assertTrue(result["error"])
        else:
            self.assertEqual(result["files_verified"], result["files"])
            self.assertIsNone(result["incomplete_directory"])
        return result

    def test_release_allowlist_and_read_only_sources(self):
        receipt = self.a / ke.RELEASE
        row = dict(path=self.name, bytes=self.asset.stat().st_size, sha256=digest(self.asset), managed=True)
        receipt.write_bytes(json.dumps(dict(schema=1, generator="KE assemble-release", files=[row],
                                            payload_bytes=row["bytes"])).encode())
        for name in ("user/note", "logs/data", "work/cache", "unknown.txt"):
            path = self.a / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"personal")
        self.prepare(release=True)
        receipt.unlink()
        for path in (self.asset, self.b / self.name, self.b / ke.RELEASE, self.index):
            path.chmod(stat.S_IREAD)

        def sources():
            paths = [p for root in (self.a, self.b) for p in root.rglob("*") if p.is_file()]
            return {p: (digest(p), p.stat().st_mtime_ns) for p in paths + [self.index]}

        original = sources()
        result = self.report(pin=self.pin.upper())
        self.assertEqual(result["manifest_sha256"], self.pin)
        self.assertEqual(result["target"], str(self.target))
        self.assertEqual(result["bytes_from_second"], (self.b / ke.RELEASE).stat().st_size)
        actual = {p.relative_to(self.target).as_posix() for p in self.target.rglob("*") if p.is_file()}
        self.assertEqual(actual, {ke.RELEASE, self.name})
        self.assertEqual(sources(), original)
        self.assertTrue(ke.verify(self.target, self.index, self.pin)["ok"])
        self.assertFalse(list(self.base.glob(".ke-recovery-*")))

    def test_complementary_blocks_truncated_tail_and_empty_file(self):
        block = 8 * 1024 * 1024
        with self.asset.open("wb") as file:
            file.write(b"A" * block)
            file.write(b"B" * block)
            file.write(b"tail!")
        (self.a / "empty").touch()
        self.prepare()
        for root in (self.a, self.b):
            (root / "empty").unlink()
        with self.asset.open("r+b") as file:
            file.seek(block)
            file.write(b"x")
            file.truncate(2 * block + 1)
        with (self.b / self.name).open("r+b") as file:
            file.write(b"z")
        result = self.report()
        self.assertEqual((result["chunks_from_second"], result["bytes_from_second"]), (2, block + 5))
        self.assertEqual((self.target / "empty").read_bytes(), b"")
        self.assertEqual(self.asset.stat().st_size, 2 * block + 1)
        self.assertTrue(ke.verify(self.target, self.index, self.pin)["ok"])

    def test_primary_is_preferred_and_untrusted_tail_ignored(self):
        self.prepare()
        self.asset.write_bytes(b"reference bytes" + b"do not copy this tail")
        (self.b / self.name).unlink()
        result = self.report()
        self.assertEqual(result["bytes_from_second"], 0)
        self.assertEqual((self.target / self.name).read_bytes(), b"reference bytes")

    def test_deep_paths_repeated_parents_and_exact_block_boundary(self):
        folder = self.a / ("a" * 100) / ("b" * 108) / ("文" * 35)
        folder.mkdir(parents=True)
        (folder / "一").write_bytes(b"1")
        with (folder / "二").open("wb") as file:
            file.truncate(ke.CHUNK_BYTES)
        self.assertGreater(len(str(folder)), 260)
        self.prepare()
        (folder / "二").unlink()
        result = self.report()
        self.assertEqual((result["chunks_from_second"], result["bytes_from_second"]), (1, ke.CHUNK_BYTES))
        self.assertTrue(ke.verify(self.target, self.index, self.pin)["ok"])

    def test_private_alternate_stream_not_copied(self):
        self.prepare()
        stream = Path(str(self.asset) + ":personal")
        try:
            stream.write_bytes(b"not managed")
        except OSError:
            self.skipTest("The temporary filesystem does not support alternate streams.")
        self.report()
        self.assertEqual(stream.read_bytes(), b"not managed")
        self.assertFalse(Path(str(self.target / self.name) + ":personal").exists())
        self.assertTrue(ke.verify(self.target, self.index, self.pin)["ok"])

    def test_sharing_violation_on_primary_does_not_block_recovery(self):
        self.prepare()
        with self.asset.open("r+b"):
            result = self.report()
        self.assertEqual(result["chunks_from_second"], 1)
        self.assertTrue(ke.verify(self.target, self.index, self.pin)["ok"])

    def test_same_block_damaged_never_publishes_bad_bytes(self):
        self.prepare()
        self.asset.write_bytes(b"corrupted bytes")
        (self.b / self.name).unlink()
        result = self.report(1)
        self.assertEqual((result["path"], result["chunk"]), (self.name, 0))
        self.assertFalse(self.target.exists())
        stage = Path(result["incomplete_directory"])
        self.assertEqual(stage.parent, self.base)
        self.assertTrue(stage.name.startswith(".ke-recovery-"))
        self.assertEqual((stage / self.name).stat().st_size, 0)
        self.assertEqual(self.asset.read_bytes(), b"corrupted bytes")
        self.assertIn("块 0", self.invoke(self.command(), 1))
        self.assertFalse(self.target.exists())

    def test_whole_hash_failure_even_with_correct_chunks(self):
        self.prepare()
        self.manifest["files"][0]["sha256"] = "f" * 64
        self.repin()
        self.assertIn("整文件", self.report(1)["error"])
        self.assertFalse(self.target.exists())

    def test_interactive_dragged_paths_cli_and_relative_paths(self):
        self.prepare()
        values = [self.a, self.b, self.target, self.index]
        stdin = "".join(f'"{path}"\n' for path in values) + self.pin + "\n"
        self.assertIn("恢复并复读通过", self.invoke([], 0, stdin))
        self.assertTrue(ke.verify(self.target, self.index, self.pin)["ok"])
        result = self.report(first=".\\" + self.a.name, second=self.b.name,
                             manifest=self.index.name, target="相对目录")
        self.assertEqual(result["target"], str(self.base / "相对目录"))
        self.assertIn("用法", self.invoke(["--help"], 0))
        self.assertIn("已取消", self.invoke([], 2, ""))
        self.invoke(self.command()[:-2], 2)
        self.invoke([*self.command(), "--json", "--json"], 2)

    def test_no_overwrite_or_overlap_and_existing_parent_required(self):
        self.prepare()
        for overrides in (dict(target=self.a / "new"), dict(target=self.b / "new"),
                          dict(first=self.b), dict(second=self.asset.parent), dict(target=self.index),
                          dict(target=self.base / "missing" / "new"), dict(target=self.base),
                          dict(target=self.base / "x" / ".." / "new"), dict(first=self.a / ".." / self.a.name),
                          dict(second=self.a.with_name(self.a.name.upper()))):
            with self.subTest(overrides=overrides):
                self.report(2, **overrides)
        inside = self.a / "embedded.json"
        inside.write_bytes(self.index.read_bytes())
        self.report(2, manifest=inside)
        self.target.write_bytes(b"original")
        self.report(2)
        self.assertEqual(self.target.read_bytes(), b"original")
        self.target.unlink()
        self.target.mkdir()
        self.report(2)
        self.assertEqual(list(self.target.iterdir()), [])
        self.assertFalse(list(self.base.glob(".ke-recovery-*")))

    def test_reject_linked_source_donor_manifest_and_output_parent(self):
        import _winapi
        self.prepare()
        for root in (self.a, self.b):
            alias = self.base / "second-name"
            os.link(root / self.name, alias)
            self.assertIn("硬链接", self.report(2)["error"])
            alias.unlink()
            linked = root / "文档"
            original = self.base / "external"
            linked.rename(original)
            _winapi.CreateJunction(str(original), str(linked))
            self.assertIn("重解析点", self.report(2)["error"])
            linked.rmdir()
            original.rename(linked)
        redirect = self.base / "new-parent"
        _winapi.CreateJunction(str(self.b), str(redirect))
        self.report(2, target=redirect / "nested")
        self.report(2, target=redirect)
        self.assertFalse((self.b / "nested").exists())
        os.link(self.index, self.base / "hard-index")
        self.assertIn("硬链接", self.report(2)["error"])
        self.assertFalse(self.target.exists())

    def test_bad_digest_or_bad_metadata_never_stages(self):
        self.prepare()
        original = self.index.read_bytes()
        for pin in ("0" * 64, self.pin[:-1], "x" * 64):
            self.report(2, pin=pin)
        for data in (b"invalid-json", original + b"x", original.replace(b"8388608", b"1024"),
                     original.replace(b'{"format"', b'{"format":"ke-integrity-v1","format"'),
                     original.replace(b'"bytes":15', b'"bytes":false'), b"\xff"):
            with self.subTest(data=data[:16]):
                self.index.write_bytes(data)
                self.assertIn("SHA-256 不符", self.report(2)["error"])
                self.report(2, pin=digest(self.index))
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.base.glob(".ke-recovery-*")))

    def test_unsafe_entries_and_conflicts_rejected_before_writing(self):
        self.prepare()
        entry = self.manifest["files"][0]
        paths = ["../outside", r"dir\..\out", "/root", "C:/drive", "bad:stream", "AUX.txt", "LPT¹",
                 "trailing.", "a/./b", "a//b", "USER/x", "LoGs/x", ".staging/data", "a/work/note",
                 "nested/.git/config", ".ke/private", "secret/.env.local", ".ssh/id_rsa", "user-data/notes"]
        for names in [[name] for name in paths] + [["a", "A"], ["x", "x/y"], ["é", "e\u0301"]]:
            with self.subTest(names=names):
                self.manifest["files"] = [dict(entry, path=name) for name in names]
                self.repin()
                self.report(2)
        self.assertFalse(list(self.base.glob(".ke-recovery-*")))
        self.assertFalse(self.target.exists())

    def test_460gb_boundary_without_large_physical_payload(self):
        self.prepare()
        row = self.manifest["files"][0]
        row["bytes"] = ke.MAX_BYTES
        row["chunks"] = ["1" * 64] * ((ke.MAX_BYTES + ke.CHUNK_BYTES - 1) // ke.CHUNK_BYTES)
        self.repin()
        if shutil.disk_usage(self.base).free < ke.MAX_BYTES:
            result = self.report(2)
            self.assertIn("可用空间不足", result["error"])
            self.assertIsNone(result["incomplete_directory"])
        else:
            result = self.report(1)
            self.assertEqual(result["chunk"], 0)
        self.assertEqual(result["bytes"], 460_000_000_000)
        row["bytes"] += 1
        self.repin()
        self.assertIn("容量上限", self.report(2)["error"])
        self.assertFalse(self.target.exists())

    def during_write(self, action):
        # A large second file lets us observe the stage after the first file was
        # closed, but before the separate read-back pass. No production test hook.
        first = self.a / "000-first.txt"
        first.write_bytes(b"first")
        with (self.a / "001-padding.bin").open("wb") as out:
            out.truncate(64 * 1024 * 1024)
        self.b.mkdir()
        self.pin = ke.create(self.a, self.index, standalone=True)["manifest_sha256"]
        with subprocess.Popen([EXE, *self.command(), "--json"], cwd=self.base,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, encoding="utf-8") as process:
            try:
                until = time.monotonic() + 30
                while process.poll() is None and time.monotonic() < until:
                    stage = next(self.base.glob(".ke-recovery-*"), None)
                    if stage and (stage / "001-padding.bin").exists():
                        break
                    time.sleep(.002)
                else:
                    self.fail("No live temporary stage observed.")
                self.assertFalse(self.target.exists())
                action(stage, process)
                stdout, stderr = process.communicate(timeout=60)
                self.assertNotEqual(process.returncode, 0, stdout + stderr)
                self.assertTrue(stage.is_dir())
                self.assertEqual(first.read_bytes(), b"first")
                return json.loads(stdout) if stdout else None
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()

    def test_killed_process_cannot_leave_published_partial_result(self):
        self.during_write(lambda stage, process: process.kill())
        self.assertFalse(self.target.exists())

    def test_full_readback_rejects_changed_earlier_file(self):
        result = self.during_write(lambda stage, _: (stage / "000-first.txt").write_bytes(b"other"))
        self.assertIn("复读", result["error"])
        self.assertEqual((result["exit_code"], result["path"], result["chunk"]), (1, "000-first.txt", 0))
        self.assertFalse(self.target.exists())

    def test_late_destination_does_not_get_replaced_or_merged(self):
        def external_destination(stage, process):
            self.target.mkdir()
            (self.target / "external").write_bytes(b"not ours")

        result = self.during_write(external_destination)
        self.assertEqual(result["exit_code"], 2)
        self.assertEqual(list(self.target.iterdir()), [self.target / "external"])
        self.assertEqual((self.target / "external").read_bytes(), b"not ours")

    def test_foreign_file_in_stage_prevents_publication(self):
        result = self.during_write(lambda stage, _: (stage / "external").write_bytes(b"not in manifest"))
        self.assertEqual(result["exit_code"], 2)
        self.assertIn("额外", result["error"])
        self.assertFalse(self.target.exists())

    def test_junction_in_stage_cannot_redirect_writes(self):
        import _winapi
        outside = self.base / "outside"
        outside.mkdir()
        result = self.during_write(lambda stage, _: _winapi.CreateJunction(str(outside), str(stage / "文档")))
        self.assertEqual(result["exit_code"], 2)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse(self.target.exists())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--exe", type=Path, default=EXE)
    options, rest = parser.parse_known_args()
    EXE = options.exe.resolve()
    if os.name != "nt" or not EXE.is_file():
        parser.error("Build KE-Recover.exe on Windows first.")
    unittest.main(argv=[sys.argv[0], *rest])
