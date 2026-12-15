"""Exercise the published ke-web process and its actual HTTP responses."""

import argparse
import http.client
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import quote, urlparse


ROOT = Path(__file__).resolve().parents[1]
STAGING_ROOT = ROOT / ".ke" / "staging"
EXECUTABLE = Path(os.environ.get("KE_WEB_EXE", STAGING_ROOT / "publish" / "ke-web" / "ke-web.exe")).resolve()
STAGING = STAGING_ROOT / "ke-web-tests"
REPORT = STAGING / "http-results.json"


def start_server(root, *options):
    started = time.perf_counter()
    environment = dict(os.environ)
    environment.update({
        "ASPNETCORE_URLS": "http://0.0.0.0:0",
        "Kestrel__Endpoints__Injected__Url": "http://0.0.0.0:0",
        "ASPNETCORE_Kestrel__Endpoints__AlsoInjected__Url": "http://0.0.0.0:0",
        "ASPNETCORE_HTTP_PORTS": "65532",
        "DOTNET_HTTP_PORTS": "65533",
        "DOTNET_ROOT": str(root / "absent-dotnet"),
        "DOTNET_ROOT_X64": str(root / "absent-dotnet"),
        "DOTNET_MULTILEVEL_LOOKUP": "0",
    })
    process = subprocess.Popen([str(EXECUTABLE), "--root", str(root), "--watch-stdin", *options],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", env=environment)
    ready_lines = queue.Queue()
    threading.Thread(target=lambda: ready_lines.put(process.stdout.readline()), daemon=True).start()
    try:
        line = ready_lines.get(timeout=90)
        ready = json.loads(line)
        if ready.get("event") != "ready":
            raise ValueError(f"Unexpected startup line {line!r}")
        address = urlparse(ready["url"])
        if address.hostname != "127.0.0.1" or not address.port:
            raise ValueError(f"Unexpected listener {ready!r}")
        return process, address.port, time.perf_counter() - started
    except BaseException:
        process.stdin.close()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=15)
        error = process.stderr.read()
        process.stdout.close()
        process.stderr.close()
        print(error, file=sys.stderr)
        raise


def stop_server(process):
    process.stdin.close()
    try:
        code = process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=15)
        raise
    finally:
        process.stdout.close()
        process.stderr.close()
    return code


@unittest.skipUnless(os.name == "nt", "Published acceptance target is Windows x64")
class KeWebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not EXECUTABLE.is_file():
            raise unittest.SkipTest(f"Build ke-web first at {EXECUTABLE}")
        STAGING.mkdir(parents=True, exist_ok=True)
        cls.root = Path(tempfile.mkdtemp(prefix="中文 路径 ", dir=STAGING))
        cls.outside = cls.root.parent / (cls.root.name + "-outside")
        cls.outside.mkdir()
        (cls.outside / "secret.txt").write_text("OUTSIDE_SENTINEL", encoding="utf-8")
        for directory in ("manuals", "maps", "ocr", "glyphs", "vendor", "coding"):
            (cls.root / "resources" / directory).mkdir(parents=True)
        (cls.root / "resources" / "index.html").write_text("<h1>盘内主页</h1>", encoding="utf-8")
        (cls.root / "guide.html").write_text("<h1>静态说明</h1>", encoding="utf-8")
        (cls.root / "find.html").write_text("<h1>按问题检索</h1>", encoding="utf-8")
        (cls.root / "core").mkdir()
        (cls.root / "core/index.html").write_text("<h1>小册</h1>", encoding="utf-8")
        (cls.root / "core/KE.txt").write_text("纸笔复算", encoding="utf-8")
        (cls.root / "core/filled.txt").write_text("PERSONAL_SENTINEL", encoding="utf-8")
        (cls.root / "core/notes.html").write_text("PERSONAL_SENTINEL", encoding="utf-8")
        (cls.root / "resources" / "coding" / "index.html").write_text("<h1>编程工作台</h1>", encoding="utf-8")
        (cls.root / "resources" / "maps" / "index.html").write_text("地图入口", encoding="utf-8")
        (cls.root / "resources" / "maps" / "test.pmtiles").write_bytes(b"0123456789")
        (cls.root / "resources" / "maps" / "hidden.cs").write_text("SOURCE_SENTINEL", encoding="utf-8")
        (cls.root / "resources" / "manuals" / "中文 手册.txt").write_text("盘内说明", encoding="utf-8")
        (cls.root / "resources" / "ocr" / "licenses").mkdir()
        (cls.root / "resources" / "ocr" / "licenses" / "tesseract-js-LICENSE.md").write_bytes(
            "# 许可原文\r\nCopyright 测试原文\r\n".encode("utf-8"))
        (cls.root / "resources" / "glyphs" / "NotoSansCJKsc-Regular").mkdir()
        (cls.root / "resources" / "glyphs" / "NotoSansCJKsc-Regular" / "19968-20223.pbf").write_bytes(b"glyph")
        (cls.root / "models").mkdir()
        (cls.root / "models" / "secret.txt").write_text("MODEL_SENTINEL", encoding="utf-8")
        cls.process, cls.port, startup_seconds = start_server(cls.root)
        cls.evidence = {"executable": str(EXECUTABLE), "fixture_root": str(cls.root),
                        "pid": cls.process.pid, "url": f"http://127.0.0.1:{cls.port}/",
                        "startup_seconds": startup_seconds, "requests": []}

    @classmethod
    def tearDownClass(cls):
        cls.evidence["exit_code"] = stop_server(cls.process)
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(cls.evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"HTTP evidence {REPORT}")

    def request(self, path, method="GET", headers=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            body = response.read()
            result = (response.status, dict(response.getheaders()), body)
            self.evidence["requests"].append({"method": method, "path": path,
                "range": (headers or {}).get("Range"), "status": result[0],
                "headers": result[1], "bytes": len(body)})
            return result
        finally:
            connection.close()

    def test_home_and_direct_guide(self):
        for path, expected in [("/", "盘内主页"), ("/index.html", "盘内主页"),
                               ("/INDEX.HTML", "盘内主页"), ("/guide.html", "静态说明")]:
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertIn(expected, body.decode("utf-8"))
                self.assertIn("text/html", headers["Content-Type"])

    def test_guide_links_are_limited_to_fixed_reader_files(self):
        for path, text, mime in [("/find.html", "按问题检索", "text/html"),
                                 ("/core/index.html", "小册", "text/html"),
                                 ("/core/KE.txt", "纸笔复算", "text/plain")]:
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertIn(text, body.decode("utf-8"))
                self.assertIn(mime, headers["Content-Type"])
        for path in ("/core/", "/core/filled.txt", "/core/notes.html", "/resources/core/KE.txt",
                     "/resources/find.html", "/find.html/other.txt", "/KE.txt"):
            with self.subTest(path=path):
                status, _, body = self.request(path)
                self.assertIn(status, (400, 404))
                self.assertNotIn(b"PERSONAL_SENTINEL", body)

    def test_no_workspace_or_coding_in_reader_mode(self):
        folder = Path(tempfile.mkdtemp(prefix="只读交接 ", dir=STAGING))
        (folder / "resources/coding").mkdir(parents=True)
        (folder / "resources/index.html").write_text("reader", encoding="utf8")
        (folder / "resources/coding/index.html").write_text("editor", encoding="utf8")
        (folder / "find.html").write_text("search", encoding="utf8")
        before = {p: p.read_bytes() if p.is_file() else None for p in folder.rglob("*")}
        service, port, _ = start_server(folder, "--reader-only")
        self.port = port
        try:
            self.assertEqual(self.request("/")[2], b"reader")
            self.assertEqual(self.request("/find.html")[2], b"search")
            for url in ("/coding/", "/resources/coding/index.html", "/api/coding", "/api/coding/status"):
                self.assertEqual(self.request(url)[0], 404, url)
            self.assertEqual(self.request("/api/coding", method="POST", body=b"")[0], 405)
        finally:
            del self.port
            self.assertEqual(stop_server(service), 0)
        self.assertEqual({p: p.read_bytes() if p.is_file() else None for p in folder.rglob("*")}, before)

    def test_directory_index_redirect_stays_local(self):
        status, headers, _ = self.request("/maps")
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "/maps/")
        self.assertEqual(self.request("/maps/")[0], 200)
        for path in ["//maps", "//maps/", "/%2fmaps", "/%2F%2Fmaps"]:
            with self.subTest(path=path):
                status, headers, _ = self.request(path)
                self.assertIn(status, (400, 404))
                self.assertFalse(headers.get("Location", "").startswith("//"))

    def test_chinese_spaces_and_glyphs(self):
        status, _, body = self.request(quote("/manuals/中文 手册.txt"))
        self.assertEqual(status, 200)
        self.assertEqual(body.decode("utf-8"), "盘内说明")
        status, headers, body = self.request("/glyphs/NotoSansCJKsc-Regular/19968-20223.pbf")
        self.assertEqual((status, body), (200, b"glyph"))
        self.assertEqual(headers["Content-Type"], "application/x-protobuf")

    def test_full_file_and_head(self):
        status, headers, body = self.request("/maps/test.pmtiles")
        self.assertEqual((status, body), (200, b"0123456789"))
        self.assertEqual(headers["Content-Type"], "application/vnd.pmtiles")
        self.assertEqual(headers["Accept-Ranges"], "bytes")
        status, headers, body = self.request("/maps/test.pmtiles", method="HEAD")
        self.assertEqual((status, body), (200, b""))
        self.assertEqual(headers["Content-Length"], "10")

    def test_markdown_license_keeps_original_bytes(self):
        original = (self.root / "resources" / "ocr" / "licenses" / "tesseract-js-LICENSE.md").read_bytes()
        status, headers, body = self.request("/ocr/licenses/tesseract-js-LICENSE.md")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "text/plain; charset=utf-8")
        self.assertEqual(body, original)

    def test_partial_ranges(self):
        cases = [("bytes=0-3", b"0123", "bytes 0-3/10"),
                 ("bytes=8-", b"89", "bytes 8-9/10"),
                 ("bytes=-3", b"789", "bytes 7-9/10")]
        for requested, expected, content_range in cases:
            with self.subTest(range=requested):
                status, headers, body = self.request("/maps/test.pmtiles", headers={"Range": requested})
                self.assertEqual((status, body), (206, expected))
                self.assertEqual(headers["Content-Range"], content_range)
                self.assertEqual(int(headers["Content-Length"]), len(expected))

    def test_unsatisfiable_range(self):
        status, headers, body = self.request("/maps/test.pmtiles", headers={"Range": "bytes=10-"})
        self.assertEqual((status, body), (416, b""))
        self.assertEqual(headers["Content-Range"], "bytes */10")

    def test_write_methods_rejected(self):
        for method in ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"]:
            with self.subTest(method=method):
                status, headers, _ = self.request("/maps/test.pmtiles", method=method)
                self.assertEqual(status, 405)
                self.assertEqual(headers["Allow"], "GET, HEAD")
        self.assertEqual((self.root / "resources/maps/test.pmtiles").read_bytes(), b"0123456789")

    def test_query_is_not_a_file_path(self):
        self.assertEqual(self.request("/maps/test.pmtiles?path=../../models/secret.txt")[2], b"0123456789")

    def test_private_paths_and_encoded_traversal(self):
        denied = ["/models/secret.txt", "/uploads/secret.txt", "/src/Program.cs",
                  "/manuals-private/secret.txt", "/../models/secret.txt", "/maps/../../models/secret.txt",
                  "/maps/%2e%2e/%2e%2e/models/secret.txt", "/maps/%2e%2e%2f%2e%2e%2fmodels/secret.txt",
                  "/maps/%5c..%5c..%5cmodels%5csecret.txt", "/maps/%252e%252e/models/secret.txt",
                  "/maps/C%3a/secret.txt", "/maps/test.pmtiles%3asecret", "/maps/test.pmtiles.",
                  "/maps/test.pmtiles%20", "/maps/CON.txt", "/maps/CON%20.txt", "/maps/CONIN$.txt",
                  "/maps/LPT1.txt", "/maps/.env",
                  "/maps/hidden.cs", "/maps/%00.txt"]
        for path in denied:
            with self.subTest(path=path):
                status, _, body = self.request(path)
                self.assertIn(status, (400, 404))
                self.assertNotIn(b"SENTINEL", body)

    def test_resources_alias_preserves_the_same_whitelist(self):
        for path, expected in [("/resources/", "盘内主页".encode()),
                               ("/resources/index.html", "盘内主页".encode()),
                               ("/resources/maps/test.pmtiles", b"0123456789")]:
            with self.subTest(path=path):
                status, _, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertIn(expected, body)
        for path in ["/resources/models/secret.txt", "/resources/uploads/secret.txt",
                     "/resources/wiki/secret.txt", "/resources/guide.html",
                     "/resources/resources/maps/test.pmtiles", "/resources/resources/index.html",
                     "/resources/maps/%2e%2e/%2e%2e/guide.html"]:
            with self.subTest(path=path):
                status, _, body = self.request(path)
                self.assertIn(status, (400, 404))
                self.assertNotIn(b"SENTINEL", body)

    def test_junction_cannot_expose_external_file(self):
        junction = self.root / "resources/manuals/linked"
        quoted_link = str(junction).replace("'", "''")
        quoted_target = str(self.outside).replace("'", "''")
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            f"$ErrorActionPreference='Stop'; New-Item -ItemType Junction -Path '{quoted_link}' -Target '{quoted_target}' | Out-Null"],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        status, _, body = self.request("/manuals/linked/secret.txt")
        self.assertEqual(status, 404)
        self.assertNotIn(b"OUTSIDE_SENTINEL", body)

    def test_inherited_environment_cannot_add_listener(self):
        output = subprocess.check_output(["netstat.exe", "-ano", "-p", "tcp"], text=True)
        listeners = []
        for line in output.splitlines():
            columns = line.split()
            if len(columns) == 5 and columns[0] == "TCP" and columns[-1] == str(self.process.pid):
                if columns[2] == "0.0.0.0:0":
                    listeners.append(columns[1])
        self.assertEqual(listeners, [f"127.0.0.1:{self.port}"])
        self.evidence["listeners"] = listeners

    def test_stdin_eof_stops_server_and_listener(self):
        child, port, _ = start_server(self.root)
        started = time.perf_counter()
        self.assertEqual(stop_server(child), 0)
        self.evidence["stdin_shutdown_seconds"] = time.perf_counter() - started
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=2)

    def test_invalid_options_never_report_ready(self):
        for arguments in [[], ["--root", str(self.root), "--port", "65536"],
                          ["--root", str(self.root), "--unknown"]]:
            with self.subTest(arguments=arguments):
                result = subprocess.run([str(EXECUTABLE), *arguments], capture_output=True,
                                        text=True, encoding="utf-8", timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('"event":"ready"', result.stdout)

    def _bootstrap_coding_token(self):
        status, _, body = self.request("/api/coding/bootstrap", headers={"X-KE-Bootstrap": "1"})
        self.assertEqual(status, 200)
        return json.loads(body.decode("utf-8"))["token"]

    def test_coding_static_entry_and_bootstrap_csrf_guards(self):
        status, headers, _ = self.request("/coding")
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "/coding/")
        status, _, body = self.request("/coding/")
        self.assertEqual(status, 200)
        self.assertIn("编程工作台", body.decode("utf-8"))

        status, _, _ = self.request("/api/coding/bootstrap")
        self.assertEqual(status, 403)

        status, _, _ = self.request("/api/coding/bootstrap",
                                    headers={"X-KE-Bootstrap": "1", "Origin": "https://evil.example"})
        self.assertEqual(status, 403)

        token = self._bootstrap_coding_token()
        self.assertTrue(len(token) >= 32)

        status, _, _ = self.request("/api/coding/workspaces")
        self.assertEqual(status, 403)

    def test_coding_workspace_file_checkpoint_and_sandbox(self):
        token = self._bootstrap_coding_token()
        headers = {"X-KE-Coding-Token": token, "Content-Type": "application/json"}

        status, _, body = self.request(
            "/api/coding/workspaces/template", method="POST", headers=headers,
            body=json.dumps({"template": "python-cli", "name": "demo"}).encode("utf-8"),
        )
        self.assertEqual(status, 200, body.decode("utf-8", "replace"))
        ws_data = json.loads(body.decode("utf-8"))
        self.assertTrue(Path(ws_data["active"]).is_relative_to(self.root / "user" / "workspace"))

        status, _, body = self.request(
            "/api/coding/file", method="POST", headers=headers,
            body=json.dumps({"path": "hello.py", "content": "x = 1\n"}).encode("utf-8"),
        )
        self.assertEqual(status, 200, body.decode("utf-8", "replace"))

        status, _, body = self.request(
            "/api/coding/file", method="POST", headers=headers,
            body=json.dumps({"path": "hello.py", "content": "x = 2\n"}).encode("utf-8"),
        )
        self.assertEqual(status, 200)
        cp_id = json.loads(body.decode("utf-8"))["checkpointId"]
        self.assertTrue(cp_id)

        status, _, body = self.request("/api/coding/file?path=hello.py", headers={"X-KE-Coding-Token": token})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["content"], "x = 2\n")

        status, _, body = self.request(
            "/api/coding/checkpoints/restore", method="POST", headers=headers,
            body=json.dumps({"id": cp_id}).encode("utf-8"),
        )
        self.assertEqual(status, 200)

        status, _, body = self.request("/api/coding/file?path=hello.py", headers={"X-KE-Coding-Token": token})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["content"], "x = 1\n")

        status, _, body = self.request("/api/coding/file?path=../../models/secret.txt",
                                       headers={"X-KE-Coding-Token": token})
        self.assertIn(status, (400, 403))
        self.assertNotIn(b"MODEL_SENTINEL", body)

        status, _, body = self.request(
            "/api/coding/exec", method="POST", headers=headers,
            body=json.dumps({"command": "python -c \"import os; print(os.environ['TEMP'])\""}).encode("utf-8"),
        )
        self.assertEqual(status, 200, body.decode("utf-8", "replace"))
        exec_res = json.loads(body.decode("utf-8"))
        self.assertTrue(exec_res["ok"], exec_res)
        lines = exec_res["output"].strip().splitlines()
        self.assertTrue(any(line.strip().startswith(str(self.root)) for line in lines), exec_res)

    def test_coding_cli_help(self):
        result = subprocess.run([str(EXECUTABLE), "--cli", "--help"], capture_output=True,
                                text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0)
        self.assertIn("--verify-cmd", result.stdout)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path, default=EXECUTABLE)
    parser.add_argument("--report", type=Path, default=REPORT)
    options, unittest_options = parser.parse_known_args()
    EXECUTABLE = options.exe.resolve()
    REPORT = options.report.resolve()
    if os.name == "nt" and not EXECUTABLE.is_file():
        parser.error(f"Build ke-web first or specify --exe. Missing: {EXECUTABLE}")
    unittest.main(argv=[sys.argv[0], *unittest_options], verbosity=2)
