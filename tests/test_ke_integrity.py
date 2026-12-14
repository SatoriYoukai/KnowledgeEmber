"""Use synthetic trees only. No installed KE drive, downloads or third-party modules."""

from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ke_integrity.py"
SPEC = importlib.util.spec_from_file_location("ke_integrity", SCRIPT)
ke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ke)


def junction(source, target):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(source), str(target))
    else:
        target.symlink_to(source, target_is_directory=True)


def write_json(path, data):
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="ke-integrity-")
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name).resolve()
        self.root = self.base / "第一份 副本"
        self.second = self.base / "第二份"
        self.target = self.base / "新 目标"
        self.manifest = self.base / "目录.json"
        self.asset = "资料/小册子.bin"
        self.file = self.root / self.asset
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(b"handbook")

    def build(self):
        self.pin = ke.create(self.root, self.manifest, standalone=True)["manifest_sha256"]
        shutil.copytree(self.root, self.second)
        return json.loads(self.manifest.read_text(encoding="utf-8"))

    def recover(self):
        return ke.recover(self.root, self.second, self.target, self.manifest, self.pin)

    def check(self):
        return ke.verify(self.root, self.manifest, self.pin)

    def release(self):
        return {"schema": 1, "generator": "KE assemble-release", "payload_bytes": 8,
                "mutable_roots": ["user", "work", "logs", "notes/private"],
                "files": [{"managed": True, "path": self.asset, "bytes": 8,
                           "sha256": sha256(b"handbook").hexdigest()}]}

    def test_release_allowlist_excludes_personal_data_and_recovers_receipt(self):
        receipt = self.root / ke.RELEASE
        digest = write_json(receipt, self.release())
        for name in ("user/memo", "logs/info", "work/audio", "notes/private/test", "unknown.txt"):
            path = self.root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("private")
        result = ke.create(self.root, self.manifest, release_sha256=digest)
        self.assertEqual(result["files"], 2)
        self.pin = result["manifest_sha256"]
        shutil.copytree(self.root, self.second)
        receipt.unlink()
        self.assertEqual(self.check()["errors"], [{"path": ke.RELEASE, "missing": True}])
        self.assertEqual(self.recover()["chunks_from_second"], 1)
        names = {p.relative_to(self.target).as_posix() for p in self.target.rglob("*") if p.is_file()}
        self.assertEqual(names, {self.asset, ke.RELEASE})
        self.assertEqual(sha256((self.target / ke.RELEASE).read_bytes()).hexdigest(), digest)

    def test_release_requires_verified_managed_payload_and_cannot_be_bypassed(self):
        with self.assertRaises(FileNotFoundError):
            ke.create(self.root, self.manifest)
        receipt = self.root / ke.RELEASE
        write_json(receipt, self.release())
        with self.assertRaisesRegex(ValueError, "mismatch"):
            ke.create(self.root, self.manifest, release_sha256="f" * 64)
        with self.assertRaises(ValueError):
            ke.create(self.root, self.manifest, standalone=True)
        self.file.write_bytes(b"handboox")
        with self.assertRaisesRegex(ValueError, "failed verification"):
            ke.create(self.root, self.manifest)
        for update in ({"managed": False}, {"path": "notes/private/name"}, {"path": "LOGS/output.txt"},
                       {"path": ke.RELEASE}, {"path": "../asset"}):
            value = self.release()
            value["files"][0].update(update)
            write_json(receipt, value)
            with self.subTest(update=update), self.assertRaises(ValueError):
                ke.create(self.root, self.manifest)
        self.assertFalse(self.manifest.exists())

    def test_standalone_is_deterministic_and_skips_mutable_roots(self):
        for name in ("USER", "logs", "work", "user-data", ".git", "__pycache__"):
            folder = self.root / name
            folder.mkdir()
            (folder / "private").write_bytes(b"secret")
        data = self.build()
        self.assertEqual([f["path"] for f in data["files"]], [self.asset])
        manifest2 = self.base / "other.json"
        ke.create(self.second, manifest2, standalone=True)
        self.assertEqual(self.manifest.read_bytes(), manifest2.read_bytes())
        self.assertTrue(self.check()["ok"])

    def test_complementary_damage_actual_eight_mib_boundary_and_tail(self):
        n = 8 * 1024 * 1024
        self.assertEqual(ke.CHUNK_BYTES, n)
        self.file.write_bytes(b"A" * n + b"B" * n + b"end")
        value = self.build()
        self.assertEqual(value["files"][0]["chunks"],
                         [sha256(data).hexdigest() for data in (b"A" * n, b"B" * n, b"end")])
        donor = self.second / self.asset
        with donor.open("r+b") as stream:
            stream.write(b"Z")
        with self.file.open("r+b") as stream:
            stream.seek(n)
            stream.write(b"Z")
            stream.truncate(2 * n + 1)
        self.assertEqual(self.check()["errors"], [{"path": self.asset, "bad_chunks": [1, 2],
                                                   "actual_bytes": 2 * n + 1}])
        report = self.recover()
        self.assertEqual(report["chunks_from_second"], 2)
        self.assertEqual(report["bytes_from_second"], n + 3)
        self.assertTrue(ke.verify(self.target, self.manifest, self.pin)["ok"])
        self.assertEqual(self.file.stat().st_size, 2 * n + 1)
        with donor.open("rb") as stream:
            self.assertEqual(stream.read(1), b"Z")

    def test_missing_file_and_empty_file(self):
        empty = self.root / "empty"
        empty.touch()
        self.build()
        self.file.unlink()
        empty.unlink()
        (self.second / "empty").unlink()
        self.assertEqual(len(self.check()["errors"]), 2)
        self.assertEqual(self.recover()["bytes_from_second"], 8)
        self.assertEqual((self.target / "empty").read_bytes(), b"")
        self.assertEqual((self.target / self.asset).read_bytes(), b"handbook")

    def test_extra_trailing_bytes_repaired_without_using_donor(self):
        self.build()
        (self.second / self.asset).unlink()
        self.file.write_bytes(b"handbookgarbage")
        self.assertEqual(self.check()["errors"][0]["actual_bytes"], 15)
        self.assertEqual(self.recover()["bytes_from_second"], 0)
        self.assertEqual((self.target / self.asset).read_bytes(), b"handbook")

    def test_read_error_is_located_then_recovered(self):
        self.build()
        original = ke._block

        def failed_read(stream, entry, index):
            if Path(stream.name) == self.file:
                raise OSError("simulated media I/O error")
            return original(stream, entry, index)

        with patch.object(ke, "_block", side_effect=failed_read):
            self.assertEqual(self.check()["errors"], [{"path": self.asset, "unreadable_chunks": [0]}])
            self.assertEqual(self.recover()["chunks_from_second"], 1)

    def test_same_block_bad_in_both_does_not_publish(self):
        self.build()
        self.file.write_bytes(b"firstbad")
        (self.second / self.asset).write_bytes(b"otherbad")
        with self.assertRaisesRegex(ValueError, "chunk 0"):
            self.recover()
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.base.glob(".ke-recovery-*")))
        self.assertEqual(self.file.read_bytes(), b"firstbad")
        self.assertEqual((self.second / self.asset).read_bytes(), b"otherbad")

    def test_corrupt_sidecar_and_inconsistent_whole_hash(self):
        data = self.build()
        data["files"][0]["sha256"] = "0" * 64
        changed = write_json(self.manifest, data)
        with self.assertRaisesRegex(ValueError, "Manifest SHA-256 mismatch"):
            self.check()
        with self.assertRaisesRegex(ValueError, "Manifest SHA-256 mismatch"):
            self.recover()
        self.pin = changed
        self.assertTrue(self.check()["errors"][0]["whole_hash_mismatch"])
        with self.assertRaisesRegex(ValueError, "failed verification"):
            self.recover()
        self.assertFalse(self.target.exists())

    def test_invalid_paths_and_duplicate_names_fail_before_write(self):
        data = self.build()
        record = data["files"][0]
        for name in ("", "..", "../outside", "a/./b", "a//b", r"dir\..\x", "/tmp/a", "C:/bad",
                     "x:y", "//server/share", "aux.txt", "LPT¹", "name.", "end ", "bad\x00file",
                     "logs/a", "USER/private", "Work/junk"):
            data["files"] = [dict(record, path=name)]
            self.pin = write_json(self.manifest, data)
            with self.subTest(path=name), self.assertRaises(ValueError):
                self.recover()
        for names in (("A", "a"), ("dir", "DIR/child"), ("é", "e\u0301")):
            data["files"] = [dict(record, path=n) for n in names]
            self.pin = write_json(self.manifest, data)
            with self.subTest(names=names), self.assertRaises(ValueError):
                self.recover()
        self.assertFalse(self.target.exists())

    def test_bad_inventory_schema_or_chunk_metadata(self):
        data = self.build()
        entry = data["files"][0]
        variants = [dict(data, format="other"), dict(data, chunk_bytes=1), dict(data, files=[])]
        for change in ({"chunks": []}, {"chunks": ["not SHA"]}, {"bytes": -1}, {"bytes": True},
                       {"bytes": ke.MAX_BYTES + 1}, {"bytes": 0, "chunks": []}):
            variants.append(dict(data, files=[dict(entry, **change)]))
        for variant in variants:
            self.pin = write_json(self.manifest, variant)
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                self.check()
        raw = b'{"files":[],"files":[]}'
        self.manifest.write_bytes(raw)
        self.pin = sha256(raw).hexdigest()
        with self.assertRaisesRegex(ValueError, "Repeated"):
            self.check()

    def test_project_ceiling_allows_exactly_460_decimal_gb_without_large_files(self):
        limit = 460_000_000_000
        self.assertEqual(ke.MAX_BYTES, limit)
        record = self.release()["files"][0]
        records = [dict(record, path="first", bytes=100_000_000_001),
                   dict(record, path="second", bytes=359_999_999_999)]
        self.assertEqual(ke._records(records, release=True), limit)
        records[1]["bytes"] += 1
        with self.assertRaisesRegex(ValueError, "over limit"):
            ke._records(records, release=True)
        # A block inventory covers the receipt as well as the managed payload.
        n = (limit + ke.CHUNK_BYTES - 1) // ke.CHUNK_BYTES
        inventory = [dict(record, bytes=limit, chunks=["0" * 64] * n)]
        self.assertEqual(ke._records(inventory), limit)
        inventory.append(dict(record, path=ke.RELEASE, chunks=["1" * 64]))
        with self.assertRaisesRegex(ValueError, "over limit"):
            ke._records(inventory)

    def test_reject_directory_junction_or_symlink_for_source_donor_and_target(self):
        self.build()
        moved = self.base / "outside"
        self.file.parent.rename(moved)
        junction(moved, self.file.parent)
        with self.assertRaisesRegex(ValueError, "reparse point"):
            self.check()
        with self.assertRaisesRegex(ValueError, "reparse point"):
            self.recover()
        (self.second / self.asset).unlink()
        with self.assertRaisesRegex(ValueError, "reparse point"):
            ke.recover(self.second, self.root, self.target, self.manifest, self.pin)
        with self.assertRaisesRegex(ValueError, "reparse point"):
            ke.recover(self.root, self.second, self.file.parent / "out", self.manifest, self.pin)
        self.assertFalse((moved / "out").exists())
        self.assertFalse(self.target.exists())

    def test_hard_links_rejected(self):
        self.build()
        os.link(self.file, self.base / "alias")
        with self.assertRaisesRegex(ValueError, "Hard-linked"):
            self.check()
        with self.assertRaisesRegex(ValueError, "Hard-linked"):
            self.recover()

    def test_refuse_overwrite_and_overlapping_paths(self):
        self.build()
        with self.assertRaises(FileExistsError):
            ke.create(self.root, self.manifest, standalone=True)
        with self.assertRaises(ValueError):
            ke.create(self.root, self.root / "new.json", standalone=True)
        with self.assertRaises(ValueError):
            ke.recover(self.root, self.root, self.target, self.manifest, self.pin)
        for target in (self.root / "new", self.second / "new", self.base / ".." / "new"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                ke.recover(self.root, self.second, target, self.manifest, self.pin)
        self.target.mkdir()
        with self.assertRaises(FileExistsError):
            self.recover()

    def test_late_target_creation_does_not_replace_another_copy(self):
        self.build()
        restore = ke._restore_file

        def collision(*args):
            restore(*args)
            self.target.mkdir()
            (self.target / "mine").write_bytes(b"keep")

        with patch.object(ke, "_restore_file", side_effect=collision), self.assertRaises(FileExistsError):
            self.recover()
        self.assertEqual((self.target / "mine").read_bytes(), b"keep")

    def test_cli_reports_clean_corrupt_and_invalid(self):
        def run(code, *args):
            result = subprocess.run([sys.executable, "-B", str(SCRIPT), *args], capture_output=True)
            self.assertEqual(result.returncode, code, result.stderr)
            return json.loads(result.stdout if code < 2 else result.stderr)

        pin = run(0, "create", self.root, self.manifest, "--standalone")["manifest_sha256"]
        flags = [self.manifest, "--sha256", pin]
        shutil.copytree(self.root, self.second)
        self.file.write_bytes(b"damage")
        self.assertFalse(run(1, "verify", self.root, *flags)["ok"])
        self.assertTrue(run(0, "recover", self.root, self.second, self.target, *flags)["ok"])
        self.assertTrue(run(0, "verify", self.target, *flags)["ok"])
        self.assertFalse(run(2, "recover", self.root, self.second, self.target, *flags)["ok"])


if __name__ == "__main__":
    unittest.main()
