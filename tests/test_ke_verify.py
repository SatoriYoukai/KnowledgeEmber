"""Windows verifier integration checks. All fixtures live in fresh temporary directories."""

import argparse
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ke_integrity", ROOT / "scripts" / "ke_integrity.py")
ke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ke)
EXE = ROOT / ".ke" / "tools" / "KE-Verify.exe"


def digest(path):
    h = sha256()
    with path.open("rb") as stream:
        for part in iter(lambda: stream.read(65536), b""):
            h.update(part)
    return h.hexdigest()


class VerifyWindowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.name != "nt" or not EXE.is_file():
            raise unittest.SkipTest("Build KE-Verify.exe on Windows first.")

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ke-verify-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "模拟 副本"
        self.core = self.root / "core"
        self.html = self.core / "index.html"
        self.book = self.core / "KE.txt"
        self.asset = self.root / "模拟 模型.bin"
        self.core.mkdir(parents=True)
        self.html.write_bytes(b"<p>test</p>")
        self.book.write_text("测试材料。", encoding="utf-8")
        self.asset.write_bytes(b"asset")
        (self.root / "empty").touch()
        (self.root / "binary.exe").write_bytes(b"synthetic placeholder")
        self.index("blocks.json")

    def index(self, name, extra=()):
        self.manifest = self.base / name
        receipt = self.root / "release-manifest.json"
        rows = [
            dict(path=p.relative_to(self.root).as_posix(), bytes=p.stat().st_size,
                 sha256=digest(p), managed=True)
            for p in [self.asset, self.html, self.book, self.root / "empty", self.root / "binary.exe", *extra]
        ]
        receipt.write_text(json.dumps({"schema": 1, "generator": "KE assemble-release", "files": rows,
                                      "payload_bytes": sum(r["bytes"] for r in rows)}), encoding="utf-8")
        self.pin = ke.create(self.root, self.manifest, release_sha256=digest(receipt))["manifest_sha256"]
        self.value = json.loads(self.manifest.read_bytes())

    def invoke(self, code, args, stdin=""):
        completed = subprocess.run([EXE, *args], cwd=self.base, capture_output=True, timeout=40,
                                   input=stdin, encoding="utf-8")
        output = completed.stdout + completed.stderr
        self.assertEqual(completed.returncode, code, output)
        return output

    def check(self, code, scope="all", pin=None, manifest=None):
        return self.invoke(code, [self.root, manifest or self.manifest,
                                  "--sha256", self.pin if pin is None else pin, "--scope", scope])

    def change_inventory(self):
        with self.manifest.open("w", encoding="utf-8") as output:
            json.dump(self.value, output, ensure_ascii=True)
        self.pin = digest(self.manifest)

    def test_full_and_interactive_read_only_preserve_every_file(self):
        personal = self.root / "user"
        personal.mkdir()
        (personal / "note").write_bytes(b"private")
        (self.root / "unknown").write_bytes(b"ignored")
        for path in (self.html, self.asset, self.manifest):
            path.chmod(stat.S_IREAD)

        def snapshot():
            return {p.relative_to(self.base): (digest(p), p.stat().st_mtime_ns)
                    for p in self.base.rglob("*") if p.is_file()}

        original = snapshot()
        self.assertIn("通过  all  已检查 6 项", self.check(0, pin=self.pin.upper()))
        output = self.invoke(0, [], f'"{self.root}"\n"{self.manifest}"\n{self.pin}\n1\n')
        self.assertIn("通过  core  已检查 2 项", output)
        self.assertIn("其他文件未检查", output)
        full = self.invoke(0, [], f'"{self.root}"\n"{self.manifest}"\n{self.pin}\n2\n')
        self.assertIn("通过  all  已检查 6 项", full)
        self.assertEqual(snapshot(), original)

    def manuals(self):
        paths = [
            self.root / "resources/manuals/index.html",
            self.root / "resources/manuals/中文 资料/cafe\u0301.txt",
            self.root / "resources/manuals-old/index.html",
            self.root / "resources/manuals2/index.html",
        ]
        for n, path in enumerate(paths):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bytes([n]) * (n + 3))
        self.index("modules.json", paths)
        return paths

    def test_path_uses_only_component_matches_and_authenticated_names(self):
        index, nested, sibling, similar = self.manuals()
        sibling.write_bytes(b"corrupt")
        similar.unlink()
        self.asset.unlink()
        # Reading this unselected link would be fatal, even if its contents matched.
        os.link(self.book, self.base / "unselected-link")
        output = self.check(0, scope="path:resources/manuals")
        self.assertIn("范围 path:resources/manuals", output)
        self.assertIn("共 2 项，7 字节", output)
        self.assertIn("通过  path:resources/manuals  已检查 2 项", output)
        self.assertIn("其他文件未检查", output)
        self.assertIn("不保证模块依赖齐全或能运行", output)
        self.assertNotIn("manuals-old", output)
        self.assertIn("硬链接", self.check(2, scope="path:core/KE.txt"))
        index.unlink()
        # The disk name uses decomposed Unicode. The query uses NFC and case changes.
        # Only the exact inventory name can open the real file on NTFS.
        self.assertEqual(nested.name, "cafe\u0301.txt")
        file_output = self.check(0, scope="path:RESOURCES/manuals/中文 资料/café.txt")
        self.assertIn("共 1 项，4 字节", file_output)
        self.assertIn("共 1 项，0 字节", self.check(0, scope="path:empty"))

    def test_path_reports_selected_absence_and_corruption_only(self):
        index, nested, sibling, _ = self.manuals()
        index.unlink()
        nested.write_bytes(b"oops")
        sibling.unlink()
        output = self.check(1, scope="path:resources/manuals")
        self.assertIn("缺件  resources/manuals/index.html", output)
        self.assertIn("坏块  resources/manuals/中文 资料/", output)
        self.assertIn("已检查 2 项，异常 2 项", output)
        self.assertNotIn("manuals-old", output)
        self.assertIn("共 1 项，3 字节", self.check(1, scope="path:resources/manuals/index.html"))
        self.assertIn("共 1 项，4 字节", self.check(1, scope="path:resources/manuals/中文 资料"))

    def test_path_interactive_directory_and_file(self):
        self.manuals()
        prompts = f'"{self.root}"\n"{self.manifest}"\n{self.pin}\n3\n'
        out = self.invoke(0, [], prompts + "resources/manuals\n")
        self.assertIn("子目录", out)
        self.assertIn("通过  path:resources/manuals  已检查 2 项", out)
        out = self.invoke(0, [], prompts + '"core/KE.txt"\n')
        self.assertIn("通过  path:core/KE.txt  已检查 1 项", out)
        self.invoke(2, [], prompts + "\n")
        self.assertIn("path:resources/manuals", self.invoke(0, ["--help"]))

    def test_path_rejects_invalid_syntax_and_unlisted_files(self):
        (self.core / "unlisted").write_bytes(b"not in the inventory")
        self.asset.unlink()
        for name in ("", " ", ".", "..", "/core", "core/", "//server/share", "C:/core", "C:core",
                     r"core\KE.txt", r"..\core", "core/../core", "core/./index.html", "core//KE.txt",
                     "core/*", "core:stream", "CON.txt", "logs/a", "user/a"):
            with self.subTest(name=name):
                out = self.check(2, scope="path:" + name)
                self.assertIn("相对路径", out)
                self.assertNotIn("缺件", out)
        for name in ("cor", "core/KE", "core/unlisted", "missing"):
            with self.subTest(name=name):
                self.assertIn("没有匹配项", self.check(2, scope="path:" + name))

    def test_path_checks_pin_and_all_inventory_records_before_payloads(self):
        self.book.unlink()
        self.assertIn("SHA-256 不符", self.check(2, scope="path:core", pin="f" * 64))
        other = next(row for row in self.value["files"] if row["path"] == self.asset.name)
        other["chunks"] = []
        self.change_inventory()
        output = self.check(2, scope="path:core")
        self.assertNotIn("缺件", output)
        self.assertIn("清单格式", output)
        other["chunks"] = ["1" * 64]
        other["path"] = "../outside"
        self.change_inventory()
        self.assertNotIn("缺件", self.check(2, scope="path:core"))

    def test_handoff_checks_contents_as_well_as_names(self):
        out = self.check(0, scope="handoff")
        self.assertIn("通过  handoff  已检查 6 项", out)
        self.assertIn("目录名称相符", out)
        args = f"{self.root}\n{self.manifest}\n{self.pin}\n4\n"
        self.assertIn("通过  handoff", self.invoke(0, [], args))
        self.assertIn("handoff", self.invoke(0, ["--help"]))
        self.asset.write_bytes(b"wrong")
        self.assertIn("坏块", self.check(1, scope="handoff"))
        self.asset.unlink()
        self.assertIn("缺少清单", self.check(1, scope="handoff"))

    def test_handoff_will_not_list_unexpected_names_or_enter_personal_directories(self):
        extra = self.core / "someones-private-copy.txt"
        extra.write_bytes(b"private-content")
        self.assertIn("通过  all", self.check(0))
        self.assertIn("SHA-256 不符", self.check(2, scope="handoff", pin="f" * 64))
        out = self.check(1, scope="handoff")
        self.assertIn("清单外项目", out)
        self.assertNotIn(extra.name, out)
        self.assertNotIn("private-content", out)
        extra.unlink()
        (self.root / "user").mkdir()
        self.assertIn("尚未检查文件内容", self.check(1, scope="handoff"))

    def test_handoff_rejects_even_pinned_withdrawn_directories(self):
        folder = self.root / "resources" / "manuals"
        folder.mkdir(parents=True)
        home = folder / "index.html"
        home.write_bytes(b"approved")
        self.index("approved.json", [home])
        for step, name in enumerate(("handbook", "TRIAL-References")):
            with self.subTest(name=name):
                prior = folder / name / "old.html"
                prior.parent.mkdir()
                prior.write_bytes(b"stale")
                self.assertIn("已停用", self.check(1, scope="handoff"))
                self.index(f"stale-{step}.json", [home, prior])
                self.assertIn("已停用", self.check(1, scope="handoff"))
                self.assertIn("通过  all", self.check(0))
                prior.unlink()
                prior.parent.rmdir()
                self.index(f"again-{step}.json", [home])
                self.assertIn("通过  handoff", self.check(0, scope="handoff"))

    def test_handoff_never_enters_an_unlisted_or_replaced_directory(self):
        import _winapi
        extra = self.root / "unused"
        outside = self.base / "elsewhere"
        outside.mkdir()
        (outside / "sentinel").touch()
        _winapi.CreateJunction(str(outside), str(extra))
        self.assertIn("清单外项目", self.check(1, scope="handoff"))
        extra.rmdir()
        keep = self.base / "keep"
        self.core.rename(keep)
        _winapi.CreateJunction(str(keep), str(self.core))
        self.assertIn("重解析点", self.check(2, scope="handoff"))

    def test_core_does_not_claim_full_coverage(self):
        self.asset.unlink()
        self.assertIn("范围 core", self.check(0, scope="core"))
        self.assertIn("缺件  模拟 模型.bin", self.check(1))
        self.html.unlink()
        self.assertIn("缺件  core/index.html", self.check(1, scope="core"))
        self.value["files"] = [row for row in self.value["files"] if row["path"] != "core/index.html"]
        self.change_inventory()
        self.assertIn("同时收录", self.check(2, scope="core"))

    def test_multi_block_tail_and_zero_length(self):
        with self.asset.open("wb") as output:
            for i in range(128):
                output.write(bytes([i]) * 65536)
            output.write(b"tail")
        self.index("large.json")
        self.check(0)
        with self.asset.open("r+b") as output:
            output.seek(ke.CHUNK_BYTES)
            output.write(b"Z")
        (self.root / "empty").write_bytes(b"x")
        output = self.check(1)
        self.assertIn("块 1，起始字节 8388608", output)
        self.assertIn("长度不符  empty", output)
        self.assertIn("异常 2 项", output)
        self.assertIn([1], [e.get("bad_chunks") for e in ke.verify(self.root, self.manifest, self.pin)["errors"]])
        self.asset.write_bytes(b"")
        self.assertIn("块 0 至 1", self.check(1))

    def test_whole_file_digest_and_length_are_enforced(self):
        row = next(r for r in self.value["files"] if r["path"] == "core/KE.txt")
        row["sha256"] = "0" * 64
        self.change_inventory()
        self.assertIn("整文件 SHA-256 不符", self.check(1, scope="core"))
        self.html.write_bytes(self.html.read_bytes() + b"x")
        self.assertIn("长度不符  core/index.html", self.check(1, scope="core"))

    def test_pin_required_and_verified_before_parsing(self):
        self.invoke(2, [self.root, self.manifest, "--scope", "all"])
        self.check(2, pin="a" * 63)
        self.check(2, pin="z" * 64)
        self.manifest.write_bytes(b"invalid-json")
        self.assertIn("SHA-256 不符", self.check(2))

    def test_external_manifest_and_dedicated_paths(self):
        copied = self.root / "embedded.json"
        copied.write_bytes(self.manifest.read_bytes())
        self.assertIn("目录之外", self.check(2, manifest=copied))
        self.check(2, scope="unknown")
        self.invoke(2, [self.root / ".." / self.root.name, self.manifest,
                        "--sha256", self.pin, "--scope", "all"])
        self.invoke(0, [".\\" + self.root.name, self.manifest.name,
                        "--scope", "all", "--sha256", self.pin])

    def test_refuse_junction_and_hard_links(self):
        import _winapi
        os.link(self.asset, self.base / "linked")
        self.assertIn("硬链接", self.check(2))
        original = self.base / "elsewhere"
        self.core.rename(original)
        _winapi.CreateJunction(str(original), str(self.core))
        self.assertIn("重解析点", self.check(2, scope="core"))
        os.link(self.manifest, self.base / "inventory-link")
        self.assertIn("硬链接", self.check(2))

    def test_refuse_unsafe_fields_before_any_payload_read(self):
        self.book.unlink()
        last = self.value["files"][-1]
        for name in ("../outside", r"x\..\y", "logs/secret", "C:/drive", "CON.txt",
                     "a:named-stream", "dir/a.", "core", "Core/KE.TXT"):
            with self.subTest(name=name):
                last["path"] = name
                self.change_inventory()
                self.assertNotIn("缺件", self.check(2, scope="core"))

    def test_reject_duplicate_fields_bad_encoding_and_wrong_chunk_metadata(self):
        original = self.manifest.read_bytes()
        for content in (original.replace(b'{"format"', b'{"format":"ke-integrity-v1","format"', 1),
                        original.replace(b"8388608", b"8388608.0", 1),
                        original.replace(b"8388608", b"1048576", 1),
                        original.replace(b"binary.exe", b"bad\xfffile", 1),
                        original + b"x"):
            self.manifest.write_bytes(content)
            self.check(2, pin=digest(self.manifest))
        self.value["files"][0]["chunks"] = []
        self.change_inventory()
        self.check(2)

    def test_460_gb_limit_in_metadata_only(self):
        # No large payloads. The core scope validates every record but reads only the two book files.
        model = next(row for row in self.value["files"] if row["path"] == self.asset.name)
        model["bytes"] = ke.MAX_BYTES - sum(row["bytes"] for row in self.value["files"] if row is not model)
        model["chunks"] = ["f" * 64] * ((model["bytes"] + ke.CHUNK_BYTES - 1) // ke.CHUNK_BYTES)
        self.change_inventory()
        self.check(0, scope="core")
        self.check(0, scope="path:core")
        self.assertIn(f"共 1 项，{model['bytes']} 字节", self.check(1, scope="path:" + self.asset.name))
        model["bytes"] += 1
        self.change_inventory()
        self.assertIn("容量上限", self.check(2, scope="core"))
        self.assertIn("容量上限", self.check(2, scope="path:core"))


if __name__ == "__main__":
    arguments = argparse.ArgumentParser(add_help=False)
    arguments.add_argument("--exe", type=Path, default=EXE)
    options, rest = arguments.parse_known_args()
    EXE = options.exe.resolve()
    if os.name != "nt" or not EXE.is_file():
        arguments.error("Build KE-Verify.exe on Windows first.")
    unittest.main(argv=[sys.argv[0], *rest])
