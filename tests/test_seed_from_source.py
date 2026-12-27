"""Independent no-PDF seed reconstruction checks. No mocks, network, cached kit or direct ZIP."""

from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_practice as practice
    import ke_seed as seed
finally:
    sys.path.pop(0)

sow = seed.sow
# Hash of the original seed's 27-line inventory. Independent of the zlib version.
SEED_SUMS = "d3d5f0f7b48965be2c7f32b8627738e990c74ff5f7050b625cc199cdeaa3ffcf"
SOURCES = (
    "LICENSE", "config/tier-a-rules.json",
    "scripts/ke_seed.py", "scripts/ke_sow.py", "scripts/ke_catalog.py", "scripts/ke_practice.py",
    "scripts/ke_search.py", "scripts/prepare-manuals.py", "core/index.html", "core/KE.txt",
    "core/locale-cn-card.html", "offgrid-power/index.html", "offgrid-power/OFFGRID-POWER.txt",
    "examples/powercalc/index.html",
    "static-reader/index.html", "static-reader/KE.txt", *practice.READER.values(),
)


class SourceSeedTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="ke-seed-source-")
        self.addCleanup(work.cleanup)
        self.work = Path(work.name).resolve()
        self.checkout = self.work / "干净 源码"
        for name in SOURCES:
            dest = self.checkout / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, dest)

    def cli(self, *args, success=True):
        result = subprocess.run([sys.executable, "-I", "-B", "scripts/ke_seed.py", *map(str, args)],
                                cwd=self.checkout, capture_output=True, timeout=20)
        self.assertEqual(result.returncode == 0, success, result.stderr[-1000:])
        if success:
            return json.loads(result.stdout)
        self.assertEqual(result.stdout, b"")
        return result.stderr.decode("utf-8", errors="replace")

    def test_isolated_source_only_reproduces_all_members(self):
        # Enforce a negative I/O boundary in an isolated process. The API returns bytes in memory.
        check = """
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
from scripts import ke_seed
def audit(event, args):
    if event.startswith("socket.") or event == "open" and str(args[0]).lower().endswith(
        (".pdf", ".asset", ".part", ".zip")):
        raise AssertionError("unexpected input")
sys.addaudithook(audit)
sys.stdout.buffer.write(ke_seed.from_source())
"""
        result = subprocess.run([sys.executable, "-I", "-B", "-c", check], cwd=self.checkout,
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr[-1000:])
        self.assertEqual(result.stdout, seed.from_source())
        self.assertEqual({p.relative_to(self.checkout).as_posix() for p in self.checkout.rglob("*") if p.is_file()},
                         set(SOURCES))
        with ZipFile(io.BytesIO(result.stdout)) as archive:
            self.assertEqual(archive.namelist(), sorted(sow.SEED_FILES))
            self.assertEqual(len(archive.namelist()), 28)
            for info in archive.infolist():
                self.assertEqual(info.compress_type, ZIP_DEFLATED)
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(info.external_attr, 0o100644 << 16)
                self.assertFalse(info.filename.endswith(".pdf"))
            files = {name: archive.read(name) for name in archive.namelist()}
        self.assertLess(len(result.stdout), 350_000)
        self.assertLess(sum(map(len, files.values())), 350_000)
        self.assertIn(f"{sow.TARGET_SIZE:,} 字节", files["AGENTS.md"].decode())
        self.assertIn(sow.TARGET_SHA.encode(), files["AGENTS.md"])
        inventory = files.pop("SHA256SUMS")
        self.assertEqual(sha256(inventory).hexdigest(), SEED_SUMS)
        self.assertEqual(sow.sums(files), inventory)
        templates = {name: files["template/" + name] for name in sow.TEMPLATES}
        self.assertEqual(sha256(templates["SHA256SUMS"]).hexdigest(), sow.SUMS_SHA)
        self.assertEqual(sow.encode(sow.recipe(templates)), files["seed.json"])

    def test_cli_explicit_scope_and_no_replacement(self):
        report = self.cli("--from-source")
        self.assertEqual((report["files"], report["verified_templates"]), (28, 22))
        self.assertEqual((report["required_pdfs"], report["required_pdf_bytes"]), (10, sow.PDF_TOTAL))
        self.assertEqual((report["verified_pdfs"], report["downloaded_pdfs"], report["downloaded_bytes"]), (0, 0, 0))
        self.assertFalse(report["target_verified"])
        self.assertEqual(report["distribution_status"], "distribution_blocked")
        target = self.work / "新建" / "seed.zip"
        self.assertEqual(self.cli("--from-source", "--out", target), report)
        original = target.read_bytes()
        self.assertEqual(sha256(original).hexdigest(), report["sha256"])
        self.cli("--from-source", "--out", target, success=False)
        self.cli("--from-source", "--direct", target, success=False)
        self.assertIn("Wrong direct ZIP size", self.cli("--direct", target, success=False))
        self.assertEqual(target.read_bytes(), original)
        self.cli("--from-source", "--out", "practice/unwanted.zip", success=False)
        self.assertFalse((self.checkout / "practice/unwanted.zip").exists())

    def test_recipient_and_producer_guards_still_require_originals(self):
        folder = self.work / "seed"
        with ZipFile(io.BytesIO(seed.from_source())) as archive:
            self.assertEqual(archive.namelist(), sorted(sow.SEED_FILES))
            archive.extractall(folder)
        previous = sys.dont_write_bytecode
        self.addCleanup(setattr, sys, "dont_write_bytecode", previous)
        sys.dont_write_bytecode = True
        cat, templates, doc = sow.load(folder)
        self.assertEqual(len(templates), 22)
        missing = self.work / "no-cache"
        plan = sow.cache_plan(cat, doc["inputs"], missing)
        self.assertEqual(sum(row["remaining_bytes"] for row in plan), sow.PDF_TOTAL)
        self.assertFalse(any(row["verified"] for row in plan))
        self.assertFalse(missing.exists())
        # A template tree is never accepted as a verified installed collection.
        with self.assertRaises(ValueError):
            seed._checkout_module("prepare-manuals.py").verify_existing(folder / "template/resources/manuals")
        with self.assertRaises(ValueError):
            seed._checkout_module("ke_search.py").render(folder / "template")
        shutil.copyfile(folder / "AGENTS.md", folder / "unexpected.md")
        with self.assertRaisesRegex(ValueError, "Unexpected item"):
            sow.load(folder)

    def test_changed_pdf_commitment_is_not_resealed(self):
        path = self.checkout / "practice/references.json"
        doc = json.loads(path.read_bytes())
        doc["references"][0]["bytes"] += 1
        path.write_text(json.dumps(doc), encoding="utf-8")
        self.assertIn("template digest mismatch",
                      self.cli("--from-source", "--out", "seed.zip", success=False))
        self.assertFalse((self.checkout / "seed.zip").exists())

    def test_linked_input_fails_closed(self):
        original = self.checkout / "core/KE.txt"
        alias = self.work / "other.txt"
        try:
            os.link(original, alias)
        except OSError as error:
            self.skipTest(str(error))
        self.cli("--from-source", success=False)

    def test_changed_mit_notice_cannot_be_resealed(self):
        path = self.checkout / "LICENSE"
        data = path.read_bytes()
        self.assertIn(b"Permission is hereby granted", data)
        path.write_bytes(data.replace(b"Permission is hereby granted", b"Permission is hereby revoked"))
        self.assertIn("Untrusted MIT notice", self.cli("--from-source", success=False))

    def test_changed_helper_fails_closed(self):
        with (self.checkout / "scripts/ke_catalog.py").open("ab") as src:
            src.write(b"\n")
        self.assertIn("Untrusted download helper", self.cli("--from-source", success=False))


if __name__ == "__main__":
    unittest.main()
