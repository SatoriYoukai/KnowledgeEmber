"""Synthetic offline block handoffs. Never open an installed KE drive."""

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


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ke_blocks.py"
SPEC = importlib.util.spec_from_file_location("ke_blocks", SCRIPT)
b = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(b)
ke = b.ke
N = 8388608


def digest(path):
    state = sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            state.update(data)
    return state.hexdigest()


def save(path, value):
    raw = (json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def junction(real, link):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(real), str(link))
    else:
        link.symlink_to(real, target_is_directory=True)


class BlockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ke-block-test-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "甲地 受损"
        self.donor = self.base / "乙地"
        self.blocks = self.base / "送回"
        self.out = self.base / "取回"
        self.manifest = self.base / "清单.json"
        self.request = self.base / "单.json"
        self.name = "资料/手册 一.bin"
        self.first = self.root / self.name
        self.second = self.donor / self.name
        self.first.parent.mkdir(parents=True)
        self.second.parent.mkdir(parents=True)

    def seal(self, *parts):
        with self.first.open("wb") as stream:
            for part in parts:
                stream.write(part)
        self.pin = ke.create(self.root, self.manifest, standalone=True)["manifest_sha256"]
        self.inventory = json.loads(self.manifest.read_bytes())
        self.entry = self.inventory["files"][0]
        shutil.copyfile(self.first, self.second)
        self.size = self.entry["bytes"]

    def scan(self):
        return b.scan(self.root, self.manifest, self.pin, self.name, self.request)

    def send(self, amount=0, **kwargs):
        return b.send(self.donor, self.manifest, self.request, self.blocks, self.pin, self.name, amount, **kwargs)

    def restore(self, amount=None):
        return b.restore(self.root, self.manifest, self.blocks, self.out, self.pin, self.name,
                         self.size if amount is None else amount)

    def load(self, request_pin=None):
        return b.load_request(self.manifest, self.pin, self.name, self.request, request_pin)

    def missing(self):
        self.seal(b"owner-selected payload")
        self.first.unlink()
        return self.scan()

    def assert_clean(self):
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.base.glob(".ke-*")))

    def test_anonymous_request_with_independent_pin(self):
        report = self.missing()
        expected = {"format": "ke-block-request-v1", "file_sha256": self.entry["sha256"],
                    "file_bytes": self.size, "chunk_bytes": N, "indexes": [0]}
        raw = self.request.read_bytes()
        self.assertEqual(json.loads(raw), expected)
        self.assertTrue(raw.isascii())
        self.assertNotIn(b"://", raw)
        self.assertFalse(report["source_verified"])
        self.assertEqual(report["request_sha256"], sha256(raw).hexdigest())
        self.assertEqual(report["transport_bytes"], self.size)
        self.assertEqual(self.load(report["request_sha256"].upper()), (self.entry, [0]))
        self.request.write_bytes(raw + b"\n")
        self.assertEqual(self.load(), (self.entry, [0]))
        with self.assertRaises(ValueError):
            self.load(report["request_sha256"])
        with patch.object(b, "_source", side_effect=AssertionError("payload opened")), self.assertRaises(ValueError):
            self.send(self.size, request_pin=report["request_sha256"])
        self.assertFalse(self.blocks.exists())

    def test_real_boundary_tail_only_reads_requested_donor_blocks(self):
        tail = b"short tail"
        self.seal(b"A" * N, b"B" * N, tail)
        with self.first.open("r+b") as stream:
            stream.seek(N)
            stream.write(b"!")
            stream.truncate(2 * N + 1)
        with self.second.open("r+b") as stream:
            stream.write(b"?")  # Sender also damaged, outside the requested set.
        before = [digest(f) for f in (self.first, self.second)]
        self.assertEqual(N, b.CHUNK_BYTES)
        report = self.scan()
        self.assertEqual(self.load()[1], [1, 2])
        self.assertEqual(report["transport_bytes"], N + len(tail))
        with patch.object(ke, "_block", wraps=ke._block) as read:
            sent = self.send(N + len(tail), request_pin=report["request_sha256"])
            self.assertEqual([call.args[2] for call in read.call_args_list], [1, 2])
        self.assertEqual(sent["unique_blocks"], 2)
        self.assertEqual({file.name: file.stat().st_size for file in self.blocks.iterdir()},
                         {self.entry["chunks"][1]+".block": N, self.entry["chunks"][2]+".block": len(tail)})
        result = self.restore()
        self.assertEqual(result["chunks_from_transport"], 2)
        self.assertEqual(result["bytes_from_transport"], N + len(tail))
        self.assertTrue(result["output_verified"])
        self.assertIsNone(ke._check_file(self.out, self.entry))
        self.assertEqual(before, [digest(f) for f in (self.first, self.second)])

    def test_duplicate_hash_sent_once_and_reused_for_every_occurrence(self):
        self.seal(b"A" * N, b"A" * N, b"tail")
        self.first.unlink()
        with self.second.open("r+b") as stream:
            stream.write(b"?")  # A second *requested* position has identical good bytes.
        self.scan()
        self.assertEqual(self.load()[1], [0, 1, 2])
        with self.assertRaises(ValueError):
            self.send(N + 3)
        report = self.send(N + 4)
        self.assertEqual(report["transport_bytes"], N + 4)
        self.assertEqual(report["unique_blocks"], 2)
        with self.assertRaises(ValueError):
            self.restore(N + 4)
        recovered = self.restore()
        self.assertEqual(recovered["transport_bytes"], N + 4)
        self.assertEqual(recovered["bytes_from_transport"], 2 * N + 4)
        self.assertEqual(recovered["chunks_from_transport"], 3)
        self.assertEqual(digest(self.out / self.name), self.entry["sha256"])

    def test_even_a_matching_duplicate_outside_the_request_is_not_read(self):
        self.seal(b"D"*N, b"D"*N)
        for file in (self.first, self.second):
            with file.open("r+b") as stream:
                stream.write(b"?")
        self.scan()
        self.assertEqual(self.load()[1], [0])
        with patch.object(ke, "_block", wraps=ke._block) as read:
            with self.assertRaises(ValueError):
                self.send(N)
            self.assertEqual([call.args[2] for call in read.call_args_list], [0])
        self.assertFalse(self.blocks.exists())

    def test_donor_may_use_different_pinned_inventory_and_relative_name(self):
        report = self.missing()
        new_name = "another/name.bin"
        alternate = self.donor / new_name
        alternate.parent.mkdir()
        self.second.rename(alternate)
        (self.donor / "extra").write_bytes(b"other edition")
        other_manifest = self.base / "other.json"
        other_pin = ke.create(self.donor, other_manifest, standalone=True)["manifest_sha256"]
        self.assertNotEqual(other_pin, self.pin)
        with self.assertRaises(ValueError):
            b.load_request(other_manifest, other_pin, "extra", self.request)
        b.send(self.donor, other_manifest, self.request, self.blocks, other_pin, new_name, self.size,
               report["request_sha256"])
        self.restore()
        self.assertEqual([p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file()],
                         [self.name])
        self.assertEqual((self.out / self.name).read_bytes(), alternate.read_bytes())

    def test_empty_request_and_trailing_bytes(self):
        self.seal(b"correct")
        self.first.write_bytes(b"correcttrailing private bytes")
        self.second.unlink()
        report = self.scan()
        self.assertFalse(report["source_verified"])
        self.assertEqual(report["transport_bytes"], 0)
        self.assertEqual(self.load()[1], [])
        with patch.object(b, "_source", side_effect=AssertionError("no donor needed")):
            self.send(0)
        self.assertEqual(list(self.blocks.iterdir()), [])
        self.restore()
        self.assertEqual((self.out / self.name).read_bytes(), b"correct")
        self.assertTrue(self.first.read_bytes().endswith(b"private bytes"))

    def test_missing_empty_file_rebuilt_with_zero_budget(self):
        self.seal(b"")
        self.first.unlink()
        self.assertFalse(self.scan()["source_verified"])
        self.send(0)
        self.assertTrue(self.restore(0)["output_verified"])
        self.assertEqual((self.out / self.name).read_bytes(), b"")

    def test_healthy_selection_ignores_other_payloads_and_personal_files(self):
        unrelated = self.root / "another.txt"
        unrelated.write_bytes(b"other asset")
        self.seal(b"selected")
        unrelated.unlink()
        private = self.root / "logs" / "note"
        private.parent.mkdir()
        private.write_bytes(b"private")
        original = Path.open

        def guarded(path, *args, **kwargs):
            if path.is_relative_to(self.root) and path != self.first:
                self.fail("opened an unrelated file")
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", guarded):
            self.assertTrue(self.scan()["source_verified"])
            self.send(0)
            self.restore(len(b"selected"))
        self.assertEqual((self.out/self.name).read_bytes(), b"selected")
        self.assertFalse((self.out/"logs").exists())
        self.assertFalse((self.out/"another.txt").exists())

    def test_source_changed_during_scan_no_request(self):
        self.seal(b"selected")
        original = ke._block

        def change(stream, entry, index):
            data = original(stream, entry, index)
            with self.first.open("ab") as other:
                other.write(b"trailing")
            return data

        with patch.object(ke, "_block", side_effect=change), self.assertRaises(ValueError):
            self.scan()
        self.assertFalse(self.request.exists())

    def test_read_error_yields_request_and_recovery(self):
        self.seal(b"good")
        original = ke._block

        def failing(stream, entry, index):
            if Path(stream.name) == self.first:
                raise OSError("synthetic unreadable block")
            return original(stream, entry, index)

        with patch.object(ke, "_block", side_effect=failing):
            self.scan()
            self.assertEqual(self.load()[1], [0])
            self.send(4)
            self.restore()
        self.assertEqual((self.out / self.name).read_bytes(), b"good")

    def test_bad_donor_and_broken_write_never_publish(self):
        self.missing()
        self.second.write_bytes(b"x" * self.size)
        with self.assertRaises(ValueError):
            self.send(self.size)
        self.assertFalse(self.blocks.exists())
        self.second.write_bytes(b"owner-selected payload")
        with patch.object(ke, "_write_sync", side_effect=OSError("no space")), self.assertRaises(OSError):
            self.send(self.size)
        self.assertFalse(self.blocks.exists())
        self.send(self.size)
        with patch.object(ke, "_check_file", return_value={"bad_chunks": [0]}), self.assertRaises(ValueError):
            self.restore()
        self.assert_clean()

    def test_strict_json_and_indexes_never_open_payload(self):
        self.missing()
        # A metadata-only fixture with three distinct signed positions.
        self.entry.update(bytes=2*N+1, chunks=["a"*64,"b"*64,"c"*64])
        self.pin = save(self.manifest, self.inventory)
        good = dict(json.loads(self.request.read_bytes()), file_bytes=2*N+1)
        changes = [{"url":"https://invalid.example/"}, {"path":"user/secret"}, {"command":"ignored"},
                   {"file_sha256":good["file_sha256"].upper()}, {"file_sha256":"0"*64}, {"file_bytes":True},
                   {"file_bytes":2*N+1.0}, {"chunk_bytes":1}, {"chunk_bytes":float(N)}, {"format":"other"}]
        changes.extend({"indexes":bad} for bad in ([True], [-1], [3], [0.0], ["0"], [1,0], [0,0],
                                                    [0,1,2,3], [[0]], {}, "0", None))
        with patch.object(b,"_source",side_effect=AssertionError("payload opened")):
            for change in changes:
                save(self.request, dict(good, **change))
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.send(2*N+1)
            for raw in (b"", b"[]", b"not JSON", b"\xff", b"["*1500+b"]"*1500,
                        b'{"indexes":[],' + json.dumps(good).encode()[1:],
                        b" " * (b.MAX_REQUEST + 1)):
                self.request.write_bytes(raw)
                with self.assertRaises(ValueError):
                    self.load()
        self.assertFalse(self.blocks.exists())

    def test_entire_inventory_and_path_checked_before_payload(self):
        self.missing()
        with patch.object(b,"_source",side_effect=AssertionError("payload opened")):
            for path in ("", "资料", self.name + "x", "../bad", "资料//bad", "C:/bad",
                         r"folder\bad", r"\\server\share", "https://invalid", "AUX", "LOGS/x"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    b.load_request(self.manifest, self.pin, path, self.request)
            with self.assertRaises(ValueError):
                b.load_request(self.manifest, "a"*64, self.name, self.request)
            bad_entry = dict(self.entry, path="../unrelated")
            self.inventory["files"].append(bad_entry)
            self.pin = save(self.manifest, self.inventory)
            with self.assertRaises(ValueError):
                self.load()
            self.inventory["files"].pop()
            for name in (".git/config", "assets/UsEr/secret", "work/temp", "nested/LOGS/trace",
                         "private/.staging/tmp", "a/__pycache__/x"):
                self.entry["path"] = name
                self.pin = save(self.manifest, self.inventory)
                with self.subTest(name=name), self.assertRaises(ValueError):
                    b.send(self.donor,self.manifest,self.request,self.blocks,self.pin,name,self.size)
        self.assertFalse(self.blocks.exists())

    def test_inconsistent_lengths_or_whole_hash_cannot_publish(self):
        self.seal(b"A"*N, b"end")
        self.entry.update(sha256="a"*64)
        self.pin = save(self.manifest, self.inventory)
        with self.assertRaises(ValueError):
            self.scan()
        self.blocks.mkdir()
        with self.assertRaises(ValueError):
            self.restore()
        self.entry["chunks"][1] = self.entry["chunks"][0]
        self.pin = save(self.manifest, self.inventory)
        with patch.object(b,"_source",side_effect=AssertionError("unsafe inventory")), self.assertRaises(ValueError):
            self.scan()
        self.assertFalse(self.request.exists())
        self.assert_clean()

    def test_budget_and_free_space_before_any_payload_access(self):
        self.missing()
        with patch.object(b, "_source", side_effect=AssertionError("payload opened")):
            for amount in (-1, True, float(self.size), self.size - 1):
                with self.assertRaises(ValueError):
                    self.send(amount)
            with patch.object(b.shutil, "disk_usage") as space:
                space.return_value.free = self.size - 1
                with self.assertRaises(OSError):
                    self.send(self.size)
                self.assertFalse(self.blocks.exists())
                self.blocks.mkdir()
                with self.assertRaises(OSError):
                    self.restore()
                with self.assertRaises(ValueError):
                    self.restore(self.size - 1)
        self.assert_clean()

    def test_reject_foreign_files_subdirectories_case_and_unused_matching_block(self):
        self.missing()
        self.send(self.size)
        source, = self.blocks.iterdir()
        for extra in ("hidden.private", "otherdir", "f"*64+".block"):
            unexpected = self.blocks/extra
            if extra == "otherdir":
                unexpected.mkdir()
            else:
                unexpected.write_bytes(b"extra")
            with self.subTest(extra=extra), self.assertRaises(ValueError) as caught:
                self.restore()
            self.assertNotIn(extra, str(caught.exception))
            if unexpected.is_dir():
                unexpected.rmdir()
            else:
                unexpected.unlink()
        upper = source.rename(self.blocks/"move").rename(self.blocks/source.name.upper())
        with self.assertRaises(ValueError):
            self.restore()
        upper.rename(self.blocks/"move").rename(source)
        shutil.copyfile(self.second,self.first)
        with self.assertRaises(ValueError):
            self.restore()
        self.assert_clean()

    def test_missing_wrong_size_tampered_and_replaced_blocks(self):
        self.missing()
        self.send(self.size)
        block, = self.blocks.iterdir()
        valid = block.read_bytes()
        for data in (valid[:-1], valid + b"!", b"!" * len(valid)):
            block.write_bytes(data)
            with self.assertRaises(ValueError):
                self.restore()
            self.assert_clean()
        block.unlink()
        with self.assertRaises(ValueError):
            self.restore()
        block.mkdir()
        with self.assertRaises(ValueError):
            self.restore()
        self.assert_clean()

    def test_unexpected_stage_file_and_mid_run_target_collision(self):
        self.missing()
        read = b._read_block

        def leak(stage, name, size):
            data = read(stage, name, size)
            (stage / "extra").write_bytes(b"private")
            return data

        with patch.object(b, "_read_block", side_effect=leak), self.assertRaises(ValueError):
            self.send(self.size)
        self.assertFalse(self.blocks.exists())
        self.send(self.size)
        original = ke._check_file

        def injected(stage, entry):
            (stage / "not-selected").write_bytes(b"hidden")
            return original(stage, entry)

        with patch.object(ke,"_check_file",side_effect=injected), self.assertRaises(ValueError):
            self.restore()
        self.assert_clean()

        def collision(stage, entry):
            self.out.mkdir()
            (self.out/"keep").write_bytes(b"do not replace")
            return original(stage, entry)

        with patch.object(ke,"_check_file",side_effect=collision), self.assertRaises(FileExistsError):
            self.restore()
        self.assertEqual((self.out/"keep").read_bytes(), b"do not replace")
        self.assertFalse((self.out/self.name).exists())

    def test_source_target_manifest_and_mail_must_be_separate_and_new(self):
        self.missing()
        with self.assertRaises(FileExistsError):
            self.scan()
        with self.assertRaises(ValueError):
            b.scan(self.root,self.manifest,self.pin,self.name,self.root/"request.json")
        with self.assertRaises(ValueError):
            b.send(self.donor,self.manifest,self.request,self.donor/"new",self.pin,self.name,self.size)
        inside = self.donor / "inside"
        shutil.copyfile(self.request,inside)
        with self.assertRaises(ValueError):
            b.send(self.donor,self.manifest,inside,self.blocks,self.pin,self.name,self.size)
        self.send(self.size)
        with self.assertRaises(FileExistsError):
            self.send(self.size)
        for target in [self.root / "inside", self.blocks / "inside"]:
            with self.assertRaises(ValueError):
                b.restore(self.root,self.manifest,self.blocks,target,self.pin,self.name,self.size)
        self.out.mkdir()
        with self.assertRaises(FileExistsError):
            self.restore()

    def test_symlinks_junctions_and_hardlinks(self):
        self.seal(b"selected")
        self.scan()
        self.first.unlink()
        self.request.unlink()
        self.scan()
        other = self.base / "alias"
        for protected in (self.request, self.manifest, self.second):
            os.link(protected,other)
            with self.assertRaises(ValueError):
                self.send(self.size)
            other.unlink()
        self.send(self.size)
        block, = self.blocks.iterdir()
        os.link(block,other)
        with self.assertRaises(ValueError):
            self.restore()
        other.unlink()
        for folder in (self.blocks, self.first.parent, self.second.parent, self.base):
            link = self.base/"linked"
            junction(folder,link)
            try:
                with self.assertRaises(ValueError):
                    b.restore(self.root,self.manifest,link,self.out,self.pin,self.name,self.size)
                with self.assertRaises(ValueError):
                    b.restore(self.root,self.manifest,self.blocks,link/"new",self.pin,self.name,self.size)
            finally:
                link.rmdir() if os.name == "nt" else link.unlink()
        real = self.first.parent.rename(self.base / "real")
        junction(real,self.first.parent)
        with self.assertRaises(ValueError):
            self.restore()
        self.assert_clean()

    def test_maximum_indexes_metadata_only(self):
        self.missing()
        size = ke.MAX_BYTES
        n = (size + N - 1) // N
        self.entry.update(bytes=size, chunks=["d"*64]*(n-1)+["e"*64])
        self.pin = save(self.manifest,self.inventory)
        request = dict(json.loads(self.request.read_bytes()),file_bytes=size,indexes=list(range(n)))
        save(self.request,request)
        self.assertLess(self.request.stat().st_size,b.MAX_REQUEST)
        with patch.object(b,"_source",side_effect=AssertionError("payload opened")):
            summary = b.inspect(self.manifest,self.pin,self.name,self.request)
        self.assertEqual(summary["requested_chunks"],n)
        self.assertEqual(summary["transport_bytes"],N+size%N)

    def test_isolated_cli_handoff_from_only_two_script_files(self):
        self.seal(b"verified")
        self.first.write_bytes(b"damaged!")
        kit = self.base / "独立工具"
        kit.mkdir()
        for name in ("ke_integrity.py","ke_blocks.py"):
            shutil.copyfile(SCRIPT.parent/name,kit/name)
        (self.base/"ke_integrity.py").write_bytes(b"raise RuntimeError('wrong module')")
        options = ["--sha256",self.pin,"--path",self.name]

        def run(*args, code=0):
            p = subprocess.run([sys.executable,"-I","-B",kit/SCRIPT.name,*args,*options],
                               cwd=self.base,capture_output=True,timeout=20)
            self.assertEqual(p.returncode,code,p.stderr)
            return json.loads(p.stderr if code else p.stdout)

        receipt = run("scan",self.root,self.manifest,"--request",self.request)
        details = run("inspect",self.manifest,self.request)
        self.assertEqual(details["indexes"],[0])
        self.assertEqual(details["request_sha256"],receipt["request_sha256"])
        args = ["send",self.donor,self.manifest,self.request,self.blocks,
                "--budget-bytes",str(details["transport_bytes"])]
        self.assertFalse(run(*args,"--request-sha256","0"*64,code=2)["ok"])
        self.assertTrue(run(*args,"--request-sha256",details["request_sha256"])["output_verified"])
        result = run("restore",self.root,self.manifest,self.blocks,self.out,
                     "--budget-bytes",str(details["file_bytes"]))
        self.assertTrue(result["output_verified"])
        self.assertEqual((self.out/self.name).read_bytes(),b"verified")
        self.assertEqual(self.first.read_bytes(),b"damaged!")
        self.assertEqual(len(list(kit.iterdir())),2)


if __name__ == "__main__":
    unittest.main()
