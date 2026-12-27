"""Offline checks for the distinct practice kit and its optional, privately assembled PDF set."""

import copy
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from urllib.request import Request
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_pack
    import ke_practice as pr
finally:
    sys.path.pop(0)


class PracticeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "实践 册"
        self.z = ke_pack.archive(practice=True)
        with ZipFile(io.BytesIO(self.z)) as src:
            src.extractall(self.root)
        self.cat, self.files, self.records = pr.read_kit(self.root)

    def call(self, *args, ok=True):
        result = subprocess.run([sys.executable, "-I", "-B", self.root / "ke_practice.py", *args],
                                capture_output=True, cwd=self.root)
        self.assertEqual(result.returncode, 0 if ok else 2, result.stderr)
        if ok:
            return json.loads(result.stdout)

    def test_whitelist_and_pins(self):
        self.assertEqual(self.z, ke_pack.archive(practice=True))
        with ZipFile(io.BytesIO(self.z)) as src:
            self.assertEqual(set(src.namelist()), {*pr.KIT, "LICENSE-MIT.txt", "SHA256SUMS"})
            self.assertEqual(src.read("LICENSE-MIT.txt"), ke_pack.mit_notice())
            self.assertFalse(any(n.endswith((".pdf", ".asset")) for n in src.namelist()))
            self.assertEqual(src.read("SHA256SUMS"), pr.checksums(self.files))
        self.assertEqual(len(self.files), 11)
        with self.assertRaises(ValueError):
            ke_pack.archive(practice=True, pocket=True)
        self.assertNotIn(b'href="pdf/', self.files["index.html"])

    def test_isolated_plan(self):
        plan = self.call("plan")
        self.assertEqual(plan["remaining_bytes"], 34_663_897)
        self.assertEqual(len(plan["downloads"]), 6)
        self.assertEqual(self.call("plan", "--id", "cards")["remaining_bytes"], 86223)
        self.assertEqual(self.call("plan", "--id", "classic", "cards")["remaining_bytes"], 20_416_952)
        self.assertFalse((self.root / ".ke").exists())
        for row in plan["downloads"]:
            self.assertRegex(row["cache"], r"^[a-f0-9]{64}\.asset$")
            self.assertEqual(row["seed"], "pdf/" + row["id"] + ".pdf")

    def test_no_implicit_network_or_output(self):
        for args in (["fetch"], ["fetch", "--budget-bytes", "0"], ["verify"],
                     ["plan", "--id", "hk", "hk"], ["plan", "--id", "../x"], ["plan", "--out", "x"],
                     ["plan", "--cache", "../outside"], ["assemble"], ["assemble", "--out", "x"]):
            self.call(*args, ok=False)
        self.assertFalse((self.root / "x").exists())

    def test_checksum_gate(self):
        for name in ("KE.txt", "LICENSE-MIT.txt"):
            with self.subTest(name=name):
                (self.root / name).write_bytes(b"edited")
                self.call("plan", ok=False)
                (self.root / name).write_bytes(self.files[name])

    def test_reference_limits(self):
        doc = json.loads(self.files["references.json"])
        for change in (dict(id="../../out"), dict(pages=[9]), dict(bytes=0),
                       dict(url="https://example.org/file.pdf"), dict(url=doc["references"][0]["url"] + "?token=123"),
                       dict(sha256="e" * 63), dict(sha256=doc["references"][1]["sha256"])):
            edited = copy.deepcopy(doc)
            edited["references"][0].update(change)
            with self.assertRaises(ValueError):
                pr.references(self.cat, {**self.files, "references.json": json.dumps(edited).encode()})
        with self.assertRaises(ValueError):
            pr.references(self.cat, {**self.files, "index.html": b""})

    def test_other_host_not_followed(self):
        handler = next(h for h in pr.pdf_opener(self.cat).handlers if isinstance(h, self.cat.TLSOnly))
        req = Request(self.records["cards"]["url"])
        with self.assertRaises(ValueError):
            handler.redirect_request(req, None, 302, "", {}, "https://example.org/c.pdf")

    def test_partial_personal_copy(self):
        folder = self.root / "inputs"
        folder.mkdir()
        (folder / "user.json").write_bytes(b"private")
        (self.root / "stockbook/my-records.json").write_bytes(b"private")
        body = b"%PDF-synthetic data"
        row = dict(self.records["cards"], bytes=len(body), sha256=hashlib.sha256(body).hexdigest())
        source = folder / self.cat.cache_name(row)
        dest = self.root / "空白 新目录"
        source.write_bytes(body[:-1] + b"x")
        with self.assertRaises(ValueError):
            pr.assemble(self.cat, self.files, [row], folder, dest)
        self.assertFalse(dest.exists())
        source.write_bytes(body)
        summary = pr.assemble(self.cat, self.files, [row], folder, dest)
        self.assertEqual(summary["files"], 9)
        self.assertEqual([p.name for p in dest.rglob("*.json")], ["references.json"])
        self.assertFalse(list(dest.rglob("*.py")))
        self.assertEqual((dest / "pdf/cards.pdf").read_bytes(), body)
        html = (dest / "index.html").read_text(encoding="utf8")
        self.assertEqual(re.findall('href="(pdf/[^"]+)"', html), ["pdf/cards.pdf#page=1"])
        sums = (dest / "SHA256SUMS").read_bytes()
        self.assertEqual(hashlib.sha256(sums).hexdigest(), summary["sha256sums"])
        for line in sums.decode().splitlines():
            digest, name = line.split("  ")
            self.assertEqual(hashlib.sha256((dest / name).read_bytes()).hexdigest(), digest)
        with self.assertRaises(FileExistsError):
            pr.assemble(self.cat, self.files, [row], folder, dest)
        self.assertEqual(source.read_bytes(), body)

    def test_no_script_or_network_inside_worksheet(self):
        s = self.files["index.html"].decode()
        self.assertNotIn("<script", s.lower())
        self.assertFalse(re.search(r'(?:src|href)="(https?:|//)', s, re.I))
        for name in re.findall('href="([^"#]+)"', s):
            self.assertIn(name, pr.READER)
        for term in ("7 月 6 日", "7 月 16 日", "3 整天", "余 3 捆", "另放待核", "实点"):
            self.assertIn(term, s)
            self.assertIn(term, self.files["KE.txt"].decode())


if __name__ == "__main__":
    unittest.main()
