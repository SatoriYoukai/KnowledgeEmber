"""Exercise the three independent recovery inputs on small, disposable data."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import ke_keep as keep
finally:
    sys.path.pop(0)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return digest(data)


def record(path, data):
    chunks = [digest(data[i:i+8388608]) for i in range(0, len(data), 8388608)]
    return dict(path=path, bytes=len(data), sha256=digest(data), chunks=chunks)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf8")


class KeepTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        here = self.here = Path(td.name).resolve()
        self.root, self.assets = here / "样例", here / "缓存"
        self.plan, self.inv, self.kept = here / "p.json", here / "i.json", here / "edition.zip"
        self.target = here / "交接 结果"
        self.app = b"fake program"
        self.raw = b"verified download"
        self.notes = b"not from the internet"
        self.files = {"paper/notes.txt": self.notes, "readme.txt": self.notes, "zero": b"",
                      "app/data1": self.app, "other/app": self.app, "book": self.raw}
        self.items = [record(k, v) for k, v in self.files.items()]
        for k, v in self.files.items():
            write(self.root / k, v)
        write(self.root / "user" / "not-in-inventory", b"private")
        self.pin = self.inventory()
        mem = io.BytesIO()
        with zipfile.ZipFile(mem, "w") as package:
            package.writestr("vendor/file", self.app)
            package.writestr("vendor/extra", b"unwanted")
        self.data = mem.getvalue()
        self.cached = self.assets / (digest(self.data) + ".asset")
        self.direct = self.assets / (digest(self.raw) + ".asset")
        write(self.cached, self.data)
        write(self.direct, self.raw)
        self.recipes = [
            dict(url="https://example.invalid/app.zip", bytes=len(self.data), sha256=digest(self.data),
                 uses=[dict(id="app")]),
            dict(url="https://example.invalid/book", bytes=len(self.raw), sha256=digest(self.raw),
                 uses=[dict(id="raw")])]
        self.pp = self.recipe()
        self.total = sum(map(len, self.files.values()))

    def inventory(self):
        return write(self.inv, encode(dict(format="ke-integrity-v1", chunk_bytes=8388608, files=self.items)))

    def recipe(self):
        return write(self.plan, encode(dict(media=dict(capacity_gb=128, profile="community"),
                                            downloads=self.recipes)))

    def make(self, **kwargs):
        args = dict(caches=[self.assets], archives=["app"], min_bytes=1)
        args.update(kwargs)
        return keep.make(self.inv, self.pin, self.plan, self.pp, **args)

    def pack(self, **kwargs):
        args = dict(output=self.kept, root=self.root, budget=len(self.notes))
        args.update(kwargs)
        result = self.make(**args)
        self.kpin = result["keep_sha256"]
        return result

    def restore(self, **kwargs):
        config = dict(caches=[self.assets], scope="all", output=self.target, budget=self.total)
        config.update(kwargs)
        return keep.use(self.inv, self.pin, self.kept, self.kpin, **config)

    def verify(self, expected):
        actual = {p.relative_to(self.target).as_posix(): p.read_bytes()
                  for p in self.target.rglob("*") if p.is_file()}
        self.assertEqual(expected, actual)

    def test_plan_then_raw_source_is_lost(self):
        result = self.make()
        self.assertFalse(result["stored_verified"])
        self.assertEqual((result["stored"]["files"], result["stored"]["distinct"]), (3, 2))
        self.assertEqual(result["stored"]["distinct_bytes"], len(self.notes))
        self.assertEqual(result["archives"]["files"], 2)
        self.assertEqual(result["direct"]["files"], 1)
        self.assertEqual(result["download_bytes"], len(self.data) + len(self.raw))
        self.assertFalse(self.kept.exists())
        packed = self.pack()
        self.assertTrue(packed["stored_verified"])
        other = self.here / "another.zip"
        self.assertEqual(self.pack(output=other)["keep_sha256"], packed["keep_sha256"])
        self.assertEqual(digest(self.kept.read_bytes()), self.kpin)
        with zipfile.ZipFile(self.kept) as z:
            self.assertEqual(len(z.namelist()), 3)
            self.assertNotIn(b"private", b"".join(z.read(n) for n in z.namelist()))
        shutil.rmtree(self.root)
        outcome = self.restore()
        self.assertTrue(outcome["output_verified"] and outcome["all_verified"])
        self.assertEqual(outcome["selected_bytes"], self.total)
        self.verify(self.files)

    def test_partial_restore_has_small_budget_and_no_cache(self):
        self.pack()
        shutil.rmtree(self.assets)
        outcome = self.restore(scope="stored", caches=[], budget=2*len(self.notes))
        self.assertFalse(outcome["all_verified"])
        self.assertEqual(outcome["selected_files"], 3)
        self.verify({k: v for k, v in self.files.items() if v in (self.notes, b"")})

    def test_base_uses_only_archives(self):
        self.pack()
        self.direct.unlink()
        outcome = self.restore(scope="base")
        self.assertFalse(outcome["all_verified"])
        self.verify({k: v for k, v in self.files.items() if v != self.raw})

    def test_donor_provides_only_direct_and_no_output_in_check(self):
        self.pack()
        self.direct.unlink()
        (self.root / "app/data1").unlink()
        (self.root / "paper/notes.txt").unlink()
        checked = self.restore(donor=self.root, output=None, budget=None)
        self.assertTrue(checked["inputs_verified"] and checked["all_verified"])
        self.assertFalse(checked["output_verified"])
        self.assertFalse(checked["all_inputs_without_donor"])
        self.assertFalse(self.target.exists())
        self.restore(donor=self.root)
        self.verify(self.files)

    def test_both_digest_pins_required(self):
        with self.assertRaises(ValueError):
            keep.make(self.inv, "0"*64, self.plan, self.pp)
        with self.assertRaises(ValueError):
            keep.make(self.inv, self.pin, self.plan, "0"*64)
        self.pack()
        self.kept.write_bytes(self.kept.read_bytes() + b"\0")
        with self.assertRaisesRegex(ValueError, "archive SHA"):
            self.restore()
        self.assertFalse(self.target.exists())

    def test_both_alias_ids_resolve_once(self):
        self.recipes[0]["uses"].append(dict(id="same-archive"))
        self.pp = self.recipe()
        a = self.make(archives=["app", "same-archive"])
        self.assertEqual(a, self.make(archives=["same-archive"]))
        self.assertEqual(a["archives"]["download_bytes"], len(self.data))
        self.recipes[1]["uses"].append(dict(id="same-archive"))
        self.pp = self.recipe()
        with self.assertRaises(ValueError):
            self.make()

    def test_bad_archive_untrusted_source_and_budget(self):
        with self.assertRaisesRegex(ValueError, "budget"):
            self.pack(budget=len(self.notes)-1)
        self.assertFalse(self.kept.exists())
        with self.assertRaisesRegex(ValueError, "not in"):
            self.make(archives=["absent"])
        write(self.cached, self.data[:-3] + b"xxx")
        with self.assertRaises(ValueError):
            self.pack()
        write(self.cached, self.data)
        write(self.root / "paper/notes.txt", b"corrupt")
        with self.assertRaises(ValueError):
            self.pack()
        self.assertFalse(self.kept.exists())
        self.assertFalse(any(self.here.glob(".ke-keep-*")))

    def test_private_and_retired_paths_refused_at_any_relevant_level(self):
        for name in ("nested/logs/x", "nested/.ENV.private", "work/result", "nested/.ke/x",
                     "resources/manuals/handbook/x", "RESOURCES/manuals/trial-references/x"):
            self.items[-1]["path"] = name
            self.pin = self.inventory()
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.make()

    def test_wrong_duplicate_record_not_inherited(self):
        self.items[1]["chunks"] = [digest(b"other")]
        self.pin = self.inventory()
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.make()

    def test_direct_threshold_and_stored_copy_without_packages(self):
        result = self.pack(min_bytes=2**28, caches=[], archives=[], budget=self.total)
        self.assertEqual(0, result["download_bytes"])
        self.assertEqual(result["stored"]["files"], len(self.files))
        result = self.restore(caches=[])
        self.assertTrue(result["all_inputs_without_donor"])
        self.verify(self.files)

    def test_all_missing_or_short_inputs_reported_before_staging(self):
        self.pack()
        self.direct.unlink()
        write(self.cached, b"short")
        with patch.object(keep.tempfile, "TemporaryDirectory", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "2 unavailable") as error:
                self.restore()
        self.assertIn("app:", str(error.exception))
        self.assertIn("raw:", str(error.exception))
        self.assertFalse(self.target.exists())

    def test_restore_integrity_and_private_stage(self):
        self.pack()
        with self.assertRaisesRegex(ValueError, "budget"):
            self.restore(budget=self.total-1)
        write(self.direct, self.raw[:-1] + b"!")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.restore()
        self.assertFalse(self.target.exists())
        self.assertFalse(any(self.here.glob(".ke-restore-*")))
        write(self.direct, self.raw)
        with patch.object(keep.ke, "_check_file", return_value={"problem": "bad output"}):
            with self.assertRaisesRegex(ValueError, "readback"):
                self.restore()
        self.assertFalse(self.target.exists())
        self.assertFalse(any(self.here.glob(".ke-restore-*")))

    def test_conflicts_and_nonempty_output(self):
        self.pack()
        with self.assertRaises((ValueError, FileExistsError)):
            self.pack()
        with self.assertRaisesRegex(ValueError, "independent"):
            self.restore(output=self.assets / "copy")
        self.target.mkdir()
        write(self.target / "preserve", b"here")
        with self.assertRaises(FileExistsError):
            self.restore()
        self.assertEqual((self.target / "preserve").read_bytes(), b"here")

    def test_no_linked_inputs(self):
        if not hasattr(os, "link"):
            self.skipTest("Hard links unavailable")
        self.pack()
        try:
            os.link(self.direct, self.here / "linked")
        except OSError as e:
            self.skipTest(str(e))
        with self.assertRaisesRegex(ValueError, "linked"):
            self.restore()
        self.assertFalse(self.target.exists())

    def test_replaced_recipe_cannot_redirect_or_hide_inventory(self):
        self.pack()
        with zipfile.ZipFile(self.kept) as z:
            recipe = json.loads(z.read("recipe.json"))
            objects = [(e, z.read(e)) for e in z.infolist()[1:]]
        recipe["direct"] = []
        with zipfile.ZipFile(self.kept, "w") as z:
            raw = keep._canonical(recipe)
            with keep._add(z, "recipe.json", len(raw)) as f:
                f.write(raw)
            for info, content in objects:
                z.writestr(info, content)
        self.kpin = digest(self.kept.read_bytes())
        with self.assertRaisesRegex(ValueError, "cover all"):
            self.restore()
        self.assertFalse(self.target.exists())

    def test_isolated_cli_checks_assembled_inputs_without_checkout(self):
        self.pack()
        tools = self.here / "独立 目录"
        tools.mkdir()
        for name in ("ke_keep.py", "ke_members.py", "ke_integrity.py"):
            shutil.copyfile(SCRIPTS / name, tools / name)
        base = [sys.executable, "-I", "-B", tools / "ke_keep.py"]
        opts = [self.inv, "--sha256", self.pin, "--keep", self.kept, "--keep-sha256", self.kpin]
        data = json.loads(subprocess.check_output([*base, "inspect", *opts], cwd=self.here))
        self.assertFalse(data["inputs_verified"])
        args = [*base, "check", *opts, "--cache", self.assets, "--scope", "all"]
        data = json.loads(subprocess.check_output(args, cwd=self.here))
        self.assertTrue(data["all_inputs_without_donor"])
        self.assertFalse(data["output_verified"])
        result = subprocess.run(args + ["--budget-bytes", "0"], capture_output=True, cwd=self.here)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
