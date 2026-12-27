"""Exercise the published ke-web process and its actual HTTP responses."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import quote, urlencode, urlparse
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
STAGING_ROOT = ROOT / ".ke" / "staging"
EXECUTABLE = Path(os.environ.get("KE_WEB_EXE", STAGING_ROOT / "publish" / "ke-web" / "ke-web.exe")).resolve()
STAGING = Path(os.environ.get("KE_WEB_TEST_STAGING") or STAGING_ROOT / "ke-web-tests")
REPORT = STAGING / "http-results.json"
RULES = Path("config/tier-a-rules.json")
MANUALS = Path("resources/manuals")
CARD = "core/locale-cn-card.html"
JSON_HEADERS = {"Content-Type": "application/json; charset=utf-8"}


def write_pending_manuals(manuals, approved):
    """Exercise catalog paths and exact lengths without impersonating verified originals."""
    (manuals / "originals").mkdir(parents=True)
    entries = []
    for rule in approved:
        target = manuals / rule["path"]
        prefix = b"%PDF-SYNTHETIC" if target.suffix == ".pdf" else b"<html>UNREVIEWED_SENTINEL</html>"
        target.write_bytes(prefix.ljust(rule["bytes"]))
        entries.append(dict(id=rule["id"], href=rule["path"], bytes=rule["bytes"],
                            sha256=rule["sha256"], status="reference_pending"))
    entries.extend(dict(id=key, status="reference_pending") for key in ("taipei-cpr", "taipei-choking"))
    (manuals / "catalog.json").write_bytes(json.dumps({"items": entries}).encode())


def write_test_inventory(root):
    """Bind the files in a private map fixture, independently of the map receipt."""
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    sums, manifest = root / "SHA256SUMS", root / "release-manifest.json"
    files = [{"path": path.relative_to(root).as_posix(), "bytes": path.stat().st_size, "sha256": digest(path)}
             for path in sorted(root.rglob("*")) if path.is_file() and path not in (sums, manifest)]
    sums.write_bytes("".join(f"{r['sha256']}  {r['path']}\n" for r in files).encode())
    release = {"schema": 2, "map_status": "ready", "files": files,
               "map_sha256": digest(root / "resources/maps/region-manifest.json"),
               "sha256sums_sha256": digest(sums)}
    manifest.write_bytes(json.dumps(release, ensure_ascii=False).encode())
    return release


def start_server(root, *options, host="127.0.0.1"):
    fixed = (STAGING_ROOT / "publish" / "ke-web" / "ke-web.exe").resolve()
    hosts = [value for flag, value in zip(options, options[1:]) if flag in ("--host", "--lan-host")]
    if "--lan-readonly" in options and hosts not in (["127.0.0.1"], ["127.0.0.2"]):
        if hosts or EXECUTABLE != fixed or os.environ.get("KE_WEB_ALLOW_WILDCARD_BIND") != "1":
            raise ValueError("A wildcard LAN listener requires opt-in and the fixed installation")
    if "--lan-readonly" not in options and "--host" not in options:
        options += ("--host", host)
    started = time.perf_counter()
    environment = dict(os.environ)
    py_dir = str(Path(sys.executable).resolve().parent)
    existing_path = environment.get("PATH", "")
    environment.update({
        "PATH": py_dir + os.pathsep + existing_path if existing_path else py_dir,
        "ASPNETCORE_URLS": "http://127.0.0.2:0",
        "Kestrel__Endpoints__Injected__Url": "http://127.0.0.2:0",
        "ASPNETCORE_Kestrel__Endpoints__AlsoInjected__Url": "http://127.0.0.2:0",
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
        if address.hostname != host or not address.port:
            raise ValueError(f"Unexpected listener {ready!r}")
        # Kestrel may log every request. Never let its stderr pipe block the 174-case sweep.
        def drain_stderr():
            for _ in process.stderr:
                pass
        threading.Thread(target=drain_stderr, daemon=True).start()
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


@contextmanager
def running_server(root, *options, host="127.0.0.1"):
    process, port, _ = start_server(root, *options, host=host)
    try:
        yield port
    finally:
        code = stop_server(process)
        if code != 0:
            raise AssertionError(f"ke-web exited with status {code}")


def request_to(port, path, method="GET", headers=None, body=None, host="127.0.0.1", source=None):
    connection = http.client.HTTPConnection(host, port, timeout=45, source_address=(source, 0) if source else None)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def make_junction(link, target):
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
        "$ErrorActionPreference='Stop'; New-Item -ItemType Junction -Path $env:KE_LINK "
        "-Target $env:KE_TARGET | Out-Null"],
        env={**os.environ, "KE_LINK": str(link), "KE_TARGET": str(target)}, capture_output=True)
    if result.returncode:
        raise AssertionError(result.stderr)


@unittest.skipUnless(os.name == "nt", "Published acceptance target is Windows x64")
class KeWebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not EXECUTABLE.is_file():
            raise unittest.SkipTest(f"Build ke-web first at {EXECUTABLE}")
        STAGING.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix="中文 路径 ", dir=STAGING)
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name) / "bundle"
        cls.root.mkdir()
        cls.outside = cls.root.parent / (cls.root.name + "-outside")
        cls.outside.mkdir()
        (cls.outside / "secret.txt").write_text("OUTSIDE_SENTINEL", encoding="utf-8")
        for directory in ("manuals", "maps", "ocr", "glyphs", "vendor", "coding"):
            (cls.root / "resources" / directory).mkdir(parents=True)
        (cls.root / "config").mkdir()
        shutil.copyfile(ROOT / RULES, cls.root / RULES)
        for folder in ("offgrid-power", "examples"):
            (cls.root / folder).mkdir()
            (cls.root / folder / "stray.txt").write_text("PRIVATE_SENTINEL", encoding="utf-8")
        (cls.root / "resources" / "index.html").write_text("<h1>盘内主页</h1>", encoding="utf-8")
        (cls.root / "guide.html").write_text("<h1>静态说明</h1>", encoding="utf-8")
        (cls.root / "find.html").write_text("<h1>按问题检索</h1>", encoding="utf-8")
        (cls.root / "core").mkdir()
        for rel in ("core/index.html", "core/KE.txt"):
            shutil.copyfile(ROOT / rel, cls.root / rel)
        (cls.root / "core/filled.txt").write_text("PERSONAL_SENTINEL", encoding="utf-8")
        (cls.root / "core/notes.html").write_text("PERSONAL_SENTINEL", encoding="utf-8")
        (cls.root / "resources" / "coding" / "index.html").write_text("<h1>编程工作台</h1>", encoding="utf-8")
        (cls.root / "resources" / "maps" / "index.html").write_text("地图入口", encoding="utf-8")
        (cls.root / "resources" / "maps" / "test.pmtiles").write_bytes(b"0123456789")
        (cls.root / "resources" / "maps" / "hidden.cs").write_text("SOURCE_SENTINEL", encoding="utf-8")
        (cls.root / "resources" / "manuals" / "中文 手册.txt").write_text("盘内说明", encoding="utf-8")
        (cls.root / "resources" / "maps" / "中文 手册.txt").write_text("盘内说明", encoding="utf-8")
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
        result = request_to(self.port, path, method, headers, body)
        self.evidence["requests"].append({"method": method, "path": path,
            "range": (headers or {}).get("Range"), "status": result[0],
            "headers": result[1], "bytes": len(result[2])})
        return result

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
                                 ("/core/index.html", "智识火种", "text/html"),
                                 ("/core/KE.txt", "断网手册", "text/plain")]:
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertIn(text, body.decode("utf-8"))
                self.assertIn(mime, headers["Content-Type"])
        for path in ("/core/", "/core/filled.txt", "/core/notes.html", "/resources/core/KE.txt",
                     "/resources/find.html", "/find.html/other.txt", "/KE.txt"):
            with self.subTest(path=path):
                status, _, body = self.request(path)
                self.assertIn(status, (403, 404))
                self.assertEqual(body, b"")

    def test_reader_serves_exact_guide_license_links_only(self):
        with tempfile.TemporaryDirectory(prefix="ke-notices-", dir=STAGING) as tmp:
            root = Path(tmp)
            for name in ("LICENSE", "THIRD-PARTY.md"):
                shutil.copyfile(ROOT / name, root / name)
            shutil.copyfile(ROOT / "package/guide.html", root / "guide.html")
            (root / "notes.md").write_text("private", encoding="utf8")
            (root / "secret").write_text("private", encoding="utf8")
            with running_server(root, "--reader-only") as port:
                status, _, guide = request_to(port, "/guide.html")
                self.assertEqual(status, 200)
                for name, mime in (("LICENSE", "text/plain"), ("THIRD-PARTY.md", "text/markdown")):
                    with self.subTest(name=name):
                        self.assertIn(f'href="{name}"'.encode(), guide)
                        path = "/" + name
                        status, headers, body = request_to(port, path)
                        self.assertEqual(status, 200)
                        self.assertEqual(headers["Content-Type"], mime + "; charset=utf-8")
                        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                        self.assertEqual(body, (ROOT / name).read_bytes())
                        self.assertEqual(request_to(port, path, "HEAD")[2], b"")
                        self.assertEqual(request_to(port, path, "POST")[0], 405)
                        self.assertEqual(request_to(port, "/resources" + path)[0], 404)
                for path in ("/notes.md", "/secret", "/%2e%2e/LICENSE", "/LICENSE%3asecret",
                             "/LICENSE/../README.md", "/.git/config", "/LICENSE/%2E%2E/README.md",
                             "/LICENSE/../api/capabilities", "/%2egit/config"):
                    for method in ("GET", "HEAD"):
                        with self.subTest(path=path, method=method):
                            status, _, body = request_to(port, path, method)
                            self.assertIn(status, (403, 404))
                            self.assertEqual(body, b"")

    def test_nul_protocol_and_application_rejections_are_empty(self):
        # Raw targets go straight to Kestrel. The parser rejects %00 before middleware.
        for method in ("GET", "HEAD"):
            for path, expected in (("/LICENSE%00.txt", 400), ("/LICENSE%2500.txt", 404),
                                   ("/LICENSE/../README.md", 404)):
                with self.subTest(method=method, path=path):
                    status, _, body = self.request(path, method)
                    self.assertEqual((status, body), (expected, b""))

    def test_no_workspace_or_coding_in_reader_mode(self):
        tmp = tempfile.TemporaryDirectory(prefix="只读交接 ", dir=STAGING)
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        (folder / "config").mkdir()
        shutil.copyfile(ROOT / RULES, folder / RULES)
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
        status, _, body = self.request(quote("/maps/中文 手册.txt"))
        self.assertEqual(status, 200)
        self.assertEqual(body.decode("utf-8"), "盘内说明")
        status, headers, body = self.request("/glyphs/NotoSansCJKsc-Regular/19968-20223.pbf")
        self.assertEqual((status, body), (200, b"glyph"))
        self.assertEqual(headers["Content-Type"], "application/x-protobuf")

    def test_unlisted_files_never_served_or_indexed(self):
        for path in ("/offgrid-power/stray.txt", "/examples/stray.txt", "/core/filled.txt",
                     "/manuals/中文 手册.txt", "/resources/manuals/中文 手册.txt"):
            with self.subTest(path=path):
                self.assertEqual(self.request(quote(path))[0], 404)
        for query in ("PRIVATE_SENTINEL", "PERSONAL_SENTINEL", "OUTSIDE_SENTINEL"):
            status, _, body = self.request("/api/search?q=" + query)
            self.assertEqual(status, 200)
            self.assertFalse(json.loads(body)["policy_unavailable"])
            self.assertEqual(json.loads(body)["results"], [])

    def test_ask_redirect_preserves_query(self):
        query = "?chat=http%3A%2F%2F127.0.0.1%3A8080&x=1%2B2"
        status, headers, _ = self.request("/ask" + query)
        self.assertEqual((status, headers["Location"]), (302, "/ask/" + query))

    @unittest.skipUnless(shutil.which("node"), "Ask page regression requires Node.js")
    def test_ask_page_guards_model_storage_and_all_link_sinks(self):
        status, _, html = self.request("/ask/")
        self.assertEqual(status, 200)
        self.assertNotRegex(html.decode(), r'<input id="q"[^>]*maxlength=')
        source, = re.findall(r"<script>(.*?)</script>", html.decode(), flags=re.S)
        harness = r"""
const vm = require("node:vm"), assert = require("node:assert/strict");
async function run(chat, valid) {
  const origin = "http://127.0.0.1:4321", good = "/offgrid-power/index.html";
  const invalid = ["javascript:alert(1)", "//external.example/core/a", "/core/../models/file",
                   "/core/%2e%2e/config/file", "/api/coding", "https://external.example/file"];
  const writes = [], hrefs = [], nodes = new Map();
  let sent;
  function element() {
    return {value:"test", checked:true, replaceChildren(){}, append(){},
      addEventListener(key, fn) {this[key] = fn;}, set href(value) {hrefs.push(value);}};
  }
  const document = {
    getElementById(id) {if (!nodes.has(id)) nodes.set(id,element()); return nodes.get(id);},
    querySelectorAll: () => [], createElement: element
  };
  vm.runInNewContext(source, {
    URL, URLSearchParams, document, location: {origin, search:"?chat="+encodeURIComponent(chat)},
    sessionStorage: {getItem(){}, setItem(k,v) {writes.push(v);}, removeItem(){}},
    fetch: async (_, options) => {
      sent = JSON.parse(options.body);
      return {ok:true, json:async () => ({
        verified_originals: [{url:invalid[0]}, {url:"/resources/manuals/originals/cdc-132189.pdf"}],
        locale_card: {url:invalid[1]}, evidence: [...invalid,good].map(url => ({url}))
      })};
    }
  }, {timeout:2000});
  await nodes.get("ask-form").submit({preventDefault(){}});
  assert.deepEqual(writes, valid ? ["http://127.0.0.1:80/"] : []);
  assert.equal(sent.llamaUrl, valid ? writes[0] : undefined);
  const links = hrefs.map(href => new URL(href, origin).href);
  assert.deepEqual(links, [origin+"/resources/manuals/originals/cdc-132189.pdf",
                           origin+"/core/locale-cn-card.html", origin+good]);
}
(async () => {
  await run("http://127.0.0.1:80", true);
  for (const bad of ["http://localhost:0", "http://127.0.0.1:80/path", "http://example.com:80"]) {
    await run(bad, false);
  }
})().catch(e => {console.error(e); process.exitCode=1;});
"""
        result = subprocess.run(["node", "-"], input="const source = " + json.dumps(source) + ";\n" + harness,
                                capture_output=True, encoding="utf-8", timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_specific_loopback_listener_is_not_advertised_as_lan(self):
        host = "127.0.0.1" if os.environ.get("KE_WEB_PRIMARY_LOOPBACK_ONLY") == "1" else "127.0.0.2"
        for args in [("--host", host), ("--lan-readonly", "--lan-host", host)]:
            with self.subTest(args=args), running_server(self.root, *args, host=host) as port:
                self.assertEqual(request_to(port, "/", host=host)[0], 200)
                info = json.loads(request_to(port, "/api/lan-info", host=host)[2])
                self.assertEqual(info["bind_host"], host)
                self.assertFalse(info["shareable"])
                self.assertEqual(info["interfaces"], [])
                self.assertTrue(info["unavailable_reason"])
                status, _, body = request_to(port, "/api/lan-qr", host=host)
                self.assertEqual(status, 409)
                self.assertFalse(json.loads(body)["shareable"])

    def test_lan_qr_url_byte_boundary(self):
        fixed_exe = (STAGING_ROOT / "publish" / "ke-web" / "ke-web.exe").resolve()
        wildcard = EXECUTABLE == fixed_exe and os.environ.get("KE_WEB_ALLOW_WILDCARD_BIND") == "1"
        options = [] if wildcard else ["--lan-host", "127.0.0.1", "--loopback-qr-preview"]
        with running_server(self.root, "--lan-readonly", *options) as port:
            info = json.loads(request_to(port, "/api/lan-info")[2])
            self.assertEqual(info["max_qr_bytes"], 213)
            if wildcard and not info["shareable"]:
                self.assertEqual(request_to(port, "/api/lan-qr")[0], 409)
                self.skipTest("Wildcard HTTP capacity test requires an active private IPv4 interface")
            if not wildcard:
                self.assertFalse(info["shareable"])
                self.assertEqual(info["preview_url"], f"http://127.0.0.1:{port}/")
            base = (info["primary_url"] if wildcard else info["preview_url"]).rstrip("/")
            for size in (213, 214):
                path = "/" + "x" * (size - len((base + "/").encode()))
                status, _, body = request_to(port, "/api/lan-qr?path=" + quote(path))
                if size == 213:
                    self.assertEqual(status, 200)
                    self.assertIn(base + path, ElementTree.fromstring(body).attrib["aria-label"])
                else:
                    self.assertEqual(status, 400)
                    self.assertEqual(json.loads(body)["actual_bytes"], 214)
                    self.assertEqual(json.loads(body)["max_bytes"], 213)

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
                # Kestrel can reject a NUL byte before dispatch to the application.
                self.assertIn(status, (400, 404) if "%00" in path else (403, 404))
                self.assertEqual(body, b"")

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
                self.assertIn(status, (403, 404))
                self.assertEqual(body, b"")

    def test_junction_cannot_expose_external_file(self):
        for folder in ("manuals", "maps"):
            make_junction(self.root / "resources" / folder / "linked", self.outside)
            status, _, body = self.request(f"/{folder}/linked/secret.txt")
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
                          ["--root", str(self.root), "--unknown"],
                          ["--root", str(self.root), "--chat", "http://example.com:8000"],
                          ["--root", str(self.root), "--chat", "http://localhost:8081", "--llama-url", "http://localhost:8082"],
                          *[["--root", str(self.root), "--ctx", size] for size in ("511", "262145", "0", "2048.5", "abc")]]:
            with self.subTest(arguments=arguments):
                result = subprocess.run([str(EXECUTABLE), *arguments], capture_output=True,
                                        stdin=subprocess.DEVNULL, text=True, encoding="utf-8", timeout=60)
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
        headers, api = self._coding_client(self.port)
        token = headers["X-KE-Coding-Token"]
        initial = coding_ref(api("workspaces"))
        status, _, body = self.request(
            "/api/coding/workspaces/template", method="POST", headers=headers,
            body=json.dumps({**initial, "template": "python-cli", "name": "demo"}).encode("utf-8"),
        )
        self.assertEqual(status, 200, body.decode("utf-8", "replace"))
        ws_data = json.loads(body.decode("utf-8"))
        self.assertEqual(ws_data["active"], "demo")
        ref = coding_ref(ws_data)
        self.assertEqual(ref["workspaceId"], "demo")
        self.assertGreater(ref["workspaceVersion"], 1)
        self.assertTrue((self.root / "user/workspace" / ws_data["active"]).is_dir())
        self.assertIn({"name": "demo", "path": "demo", "active": True}, ws_data["workspaces"])

        status, _, body = self.request(
            "/api/coding/file", method="POST", headers=headers,
            body=json.dumps({**ref, "path": "hello.py", "content": "x = 1\n"}).encode("utf-8"),
        )
        self.assertEqual(status, 200, body.decode("utf-8", "replace"))

        status, _, body = self.request(
            "/api/coding/file", method="POST", headers=headers,
            body=json.dumps({**ref, "path": "hello.py", "content": "x = 2\n"}).encode("utf-8"),
        )
        self.assertEqual(status, 200)
        cp_id = json.loads(body.decode("utf-8"))["checkpointId"]
        self.assertTrue(cp_id)

        status, _, body = self.request("/api/coding/file?path=hello.py", headers={"X-KE-Coding-Token": token})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["content"], "x = 2\n")

        status, _, body = self.request(
            "/api/coding/checkpoints/restore", method="POST", headers=headers,
            body=json.dumps({**ref, "id": cp_id}).encode("utf-8"),
        )
        self.assertEqual(status, 200)

        status, _, body = self.request("/api/coding/file?path=hello.py", headers={"X-KE-Coding-Token": token})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["content"], "x = 1\n")

        status, _, body = self.request("/api/coding/file?path=../../models/secret.txt",
                                       headers={"X-KE-Coding-Token": token})
        self.assertIn(status, (400, 403))
        self.assertNotIn(b"MODEL_SENTINEL", body)

        # Check the actual child environment without requiring the API to disclose it.
        command = ('python -B -c "from pathlib import Path; import os; p=Path(os.environ[\'TEMP\']); '
                   'assert p == Path.cwd().parents[2] / \'work\' / \'coding-exec-temp\'; '
                   'print(p); print(\'confined\')"')
        status, _, body = self.request(
            "/api/coding/exec", method="POST", headers=headers,
            body=json.dumps({**ref, "command": command}).encode("utf-8"),
        )
        self.assertEqual(status, 200, body.decode("utf-8", "replace"))
        exec_res = json.loads(body.decode("utf-8"))
        self.assertTrue(exec_res["ok"], exec_res)
        lines = exec_res["output"].strip().splitlines()
        self.assertIn("confined", lines)
        self.assertNotIn(str(self.root), exec_res["output"])
        self.assertNotIn("coding-exec-temp", exec_res["output"])

    def test_coding_two_tabs_reject_stale_writes_and_return_to_same_workspace(self):
        _, first = self._coding_client(self.port)
        _, second = self._coding_client(self.port)
        base = self.root / "user/workspace"
        for name in ("tab-A", "tab-B"):
            (base / name).mkdir()
            (base / name / "note.txt").write_bytes(name.encode())

        a = coding_ref(first("workspaces/select", {**coding_ref(first("workspaces")), "path": "tab-A"}))
        self.assertEqual(coding_ref(first("workspaces")), a)
        self.assertEqual(coding_ref(first("files")), a)
        query = "file?path=note.txt&" + urlencode(a)
        note = first(query)
        self.assertEqual((note["content"], coding_ref(note)), ("tab-A", a))
        draft = {"path": note["path"], "content": "draft from A"}
        b = coding_ref(second("workspaces/select", {**a, "path": "tab-B"}))
        self.assertGreater(b["workspaceVersion"], a["workspaceVersion"])

        def conflict(data, active):
            self.assertEqual(data["error"], "workspace_mismatch")
            self.assertTrue(data["message"])
            self.assertEqual(data["activeWorkspace"], active["workspaceId"])
            self.assertEqual(coding_ref(data), active)

        conflict(first(query, expected=409), b)
        conflict(first("file?path=note.txt&workspaceId=tab-A", expected=409), b)
        def check_mutations(active):
            for route, payload in (("file", draft), ("file", {"path": "new.txt", "content": "x"}),
                                   ("checkpoints/restore", {"id": "unused"}), ("exec", {"command": "python -B -V"}),
                                   ("agent/run", {"task": "test"}), ("agent/cancel", {}),
                                   ("workspaces/select", {"path": "tab-C"}),
                                   ("workspaces/template", {"name": "tab-C"})):
                for ref in (a, {}, {"workspaceId": active["workspaceId"]},
                            {"workspaceVersion": active["workspaceVersion"]},
                            {**active, "workspaceId": ""}, {**active, "workspaceId": None},
                            {**active, "workspaceId": "other"}, {**active, "workspaceVersion": ""},
                            {**active, "workspaceVersion": active["workspaceVersion"] - 1},
                            {**active, "workspaceVersion": False}):
                    with self.subTest(route=route, ref=ref, active=active):
                        conflict(first(route, {**ref, **payload}, expected=409), active)
            self.assertEqual(coding_ref(first("workspaces")), active)
            self.assertFalse((base / "tab-C").exists())
            self.assertFalse((base / active["workspaceId"] / "new.txt").exists())
            self.assertTrue(first("agent/cancel", active)["ok"])

        check_mutations(b)
        again = coding_ref(second("workspaces/select", {**b, "path": "tab-A"}))
        self.assertGreater(again["workspaceVersion"], b["workspaceVersion"])
        check_mutations(again)
        conflict(first(query, expected=409), again)
        for name in ("tab-A", "tab-B"):
            self.assertEqual((base / name / "note.txt").read_bytes(), name.encode())
            self.assertFalse((base / name / ".ke-harness").exists())
        self.assertTrue(first("file", {**again, **draft})["ok"])
        self.assertEqual((base / "tab-A/note.txt").read_bytes(), b"draft from A")
        self.assertEqual((base / "tab-B/note.txt").read_bytes(), b"tab-B")

    def test_coding_workspace_success_responses_use_reselectable_ids(self):
        headers = {"X-KE-Coding-Token": self._bootstrap_coding_token(), **JSON_HEADERS}
        external = self.outside / "CODING_PRIVATE_SENTINEL"
        external.mkdir()

        def api(suffix, payload=None):
            method = "GET" if payload is None else "POST"
            status, _, raw = self.request("/api/coding/" + suffix, method, headers,
                                          None if payload is None else json.dumps(payload).encode())
            self.assertEqual(status, 200, raw)
            data = json.loads(raw)
            text = json.dumps(data, ensure_ascii=False).replace("\\\\", "/")
            self.assertNotIn(self.root.parent.as_posix(), text)
            self.assertNotIn("CODING_PRIVATE_SENTINEL", text)
            for item in data.get("workspaces", []):
                self.assertFalse(Path(item["path"]).is_absolute())
                self.assertNotIn("..", Path(item["path"]).parts)
            return data

        ref = coding_ref(api("workspaces"))
        view = api("workspaces/template", {**ref, "template": "web-tool", "name": "local/nested"})
        self.assertEqual(view["active"], "local/nested")
        self.assertEqual(api("workspaces")["defaultRoot"], "user/workspace")
        self.assertEqual(api("files")["workspace"], view["active"])
        custom = api("workspaces/select", {**coding_ref(view), "path": str(external)})
        token = custom["active"]
        self.assertRegex(token, r"^自定义:\d+$")
        self.assertEqual(api("files")["workspace"], token)
        self.assertEqual([item["path"] for item in api("workspaces")["workspaces"] if item["active"]], [token])
        for target in ("demo-python-cli", token, "demo-python-cli"):
            custom = api("workspaces/select", {**coding_ref(custom), "path": target})
            self.assertEqual(custom["active"], target)
            self.assertEqual(api("files")["workspace"], target)

    def test_coding_redacts_errors_and_never_probes_an_unbound_model(self):
        headers = {"X-KE-Coding-Token": self._bootstrap_coding_token(), **JSON_HEADERS}
        private = str(self.root / "CODING_PRIVATE_SENTINEL")
        for path, expected, code in (
            (private, 400, "invalid_request"),
            ("missing-CODING_PRIVATE_SENTINEL", 404, "workspace_error"),
            (".ke-harness/CODING_PRIVATE_SENTINEL", 403, "workspace_error"),
        ):
            with self.subTest(path=path):
                status, _, body = self.request("/api/coding/file?path=" + quote(path), headers=headers)
                error = json.loads(body)
                self.assertEqual((status, error["error"]), (expected, code))
                self.assertTrue(error["message"])
                self.assertNotIn("CODING_PRIVATE_SENTINEL", str(error))
                self.assertNotIn(str(self.root), error["message"])
        status, _, body = self.request("/api/coding/workspaces", headers=headers)
        self.assertEqual(status, 200, body)
        ref = coding_ref(json.loads(body))
        status, _, body = self.request("/api/coding/file", "POST", headers, json.dumps({**ref, "path": False}).encode())
        self.assertEqual((status, json.loads(body)["error"]), (400, "invalid_request"))

        other = ModelProbe()
        self.addCleanup(other.close)
        status, _, body = self.request("/api/coding/status?endpoint=" + quote(other.url), headers=headers)
        data = json.loads(body)
        self.assertEqual((status, data["reachable"], data["error"]), (200, False, "model_unavailable"))
        self.assertNotIn(other.url, str(data))
        for mode, code in ((private, "invalid_request"), ("ask", "model_unavailable")):
            payload = json.dumps({**ref, "task": "test", "endpoint": other.url, "mode": mode}).encode()
            status, _, body = self.request("/api/coding/agent/run", "POST", headers, payload)
            self.assertEqual(status, 200)
            self.assertIn(b"event: error\n", body)
            failure = json.loads(body.split(b"event: error\ndata: ")[1])
            self.assertEqual(failure["error"], code)
            self.assertTrue(failure["message"])
            self.assertNotIn("CODING_PRIVATE_SENTINEL", str(failure))
        self.assertEqual(other.calls, [])

    def test_coding_uses_only_bound_service_and_sanitizes_tool_failures(self):
        model, other = ModelProbe(), ModelProbe()
        self.addCleanup(model.close)
        self.addCleanup(other.close)
        with running_server(self.root, "--chat", model.url, "--ctx", "2048") as port:
            headers, api = self._coding_client(port)
            ref = coding_ref(api("workspaces"))
            target = "/api/coding/status?endpoint=" + quote(other.url)
            model.redirect = "/health"
            status, _, body = request_to(port, target, headers=headers)
            self.assertEqual((status, json.loads(body)["reachable"]), (200, False))
            self.assertEqual(model.calls, ["/props", "/health"])
            model.redirect = "/v1/chat/completions"
            status, _, body = request_to(port, target, headers=headers)
            self.assertEqual((status, json.loads(body)["endpoint"]), (200, model.url))
            self.assertEqual(json.loads(body)["contextLength"], 2048)
            payload = json.dumps({**ref, "task": "test", "mode": "ask", "endpoint": other.url, "maxSteps": 1}).encode()
            status, _, body = request_to(port, "/api/coding/agent/run", "POST", headers, payload)
            self.assertEqual(status, 200)
            self.assertIn(b"event: error\n", body)
            self.assertEqual(json.loads(body.split(b"event: error\ndata: ")[1])["error"], "model_error")
            self.assertNotIn("/must-not-follow", model.calls)
            self.assertIn("/v1/chat/completions", model.calls)

            model.redirect = None
            args = json.dumps({"path": str(self.root / "CODING_PRIVATE_SENTINEL")})
            calls = [{"index": i, "function": {"name": "read_file", "arguments": value}}
                     for i, value in enumerate((args, "invalid-CODING_PRIVATE_SENTINEL"))]
            turn = {"choices": [{"delta": {"tool_calls": calls}}]}
            model.completion = ("data: " + json.dumps(turn) + "\n\ndata: [DONE]\n\n").encode()
            status, _, body = request_to(port, "/api/coding/agent/run", "POST", headers, payload)
            self.assertEqual(status, 200)
            self.assertNotIn(b"CODING_PRIVATE_SENTINEL", body)
            errors = [json.loads(line[6:]) for line in body.splitlines() if line.startswith(b"data: ")]
            self.assertEqual([e["error"] for e in errors if "error" in e], ["tool_failed", "tool_failed"])
            self.assertEqual(other.calls, [])

    def _coding_client(self, port):
        status, _, body = request_to(port, "/api/coding/bootstrap", headers={"X-KE-Bootstrap": "1"})
        self.assertEqual(status, 200, body)
        headers = {"X-KE-Coding-Token": json.loads(body)["token"], **JSON_HEADERS}

        def api(route, payload=None, expected=200):
            method = "GET" if payload is None else "POST"
            body = None if payload is None else json.dumps(payload).encode()
            status, _, raw = request_to(port, "/api/coding/" + route, method, headers, body)
            self.assertEqual(status, expected, raw)
            return json.loads(raw)

        return headers, api

    def test_coding_sse_redacts_text_reasoning_and_summary(self):
        model = ModelProbe()
        self.addCleanup(model.close)
        with running_server(self.root, "--host", "127.0.0.1", "--chat", model.url) as port:
            headers, api = self._coding_client(port)
            body = json.dumps({**coding_ref(api("workspaces")), "task": "test", "mode": "ask"}).encode()
            for chunks in (
                ["visible\n", r"D:\Sample\project\file.txt"],
                ["visible\n", "D:\\Sample\\", r"project\file.txt"],
                ["visible\n", "D", ":", "\\", r"Sample\project\file.txt"],
                ["visible\rD:\\Sample\\project\\file.txt"],
                ["visible\n", "\\", r"\Sample\project\file.txt"],
                ["visible\n", "/Sample", "/project/file.txt"],
            ):
                with self.subTest(chunks=chunks):
                    deltas = [{key: value} for key in ("reasoning_content", "content") for value in chunks]
                    model.completion = model_stream(*deltas)
                    status, _, raw = request_to(port, "/api/coding/agent/run", "POST", headers, body)
                    self.assertEqual(status, 200, raw)
                    events = coding_events(raw)
                    expected = ["visible", "[已隐藏本机路径]"]
                    for kind in ("reasoning_delta", "text_delta"):
                        output = "".join(data["delta"] for name, data in events if name == kind)
                        self.assertEqual(output.splitlines(), expected)
                    self.assertEqual(events[-1][0], "done")
                    self.assertEqual(events[-1][1]["summary"].splitlines(), expected)
                    self.assertNotRegex(str(events), r"Sample|project|file\.txt")

    def test_coding_sse_redacts_interleaved_channels_on_end_and_error(self):
        model = ModelProbe()
        self.addCleanup(model.close)
        stream = model_stream(
            {"content": "text\nC"}, {"reasoning_content": "reason\r\nD:"},
            {"content": ":\\"}, {"tool_calls": []},
            {"reasoning_content": "/PrivateReason/"}, {"content": r"PrivateText\file.txt"},
            {"reasoning_content": "file.txt"})
        with running_server(self.root, "--host", "127.0.0.1", "--chat", model.url) as port:
            headers, api = self._coding_client(port)
            payload = json.dumps({**coding_ref(api("workspaces")), "task": "test", "mode": "ask"}).encode()
            for terminal in ("done", "error"):
                with self.subTest(terminal=terminal):
                    model.completion = stream if terminal == "done" else stream.replace(b"[DONE]", b"{")
                    status, _, raw = request_to(port, "/api/coding/agent/run", "POST", headers, payload)
                    self.assertEqual(status, 200, raw)
                    events = coding_events(raw)
                    self.assertEqual(events[-1][0], terminal)
                    self.assertNotRegex(str(events), r"PrivateText|PrivateReason|file\.txt")
                    for kind, prefix in (("text_delta", "text\n"), ("reasoning_delta", "reason\r\n")):
                        output = "".join(data["delta"] for name, data in events if name == kind)
                        self.assertEqual(output, prefix + "[已隐藏本机路径]")

    def test_coding_workspace_conflict_and_interrupted_checkpoint_restore(self):
        # Stop the model at two exact boundaries, before the write and after it.
        for action in ("cancel", "revoke", "model_error", "disconnect"):
            with self.subTest(action=action):
                model = ModelProbe()
                model.completion = queue.Queue()
                try:
                    proc, port, _ = start_server(self.root, "--host", "127.0.0.1", "--chat", model.url)
                    try:
                        self._interrupt_edit(action, model, proc, port)
                    finally:
                        model.completion.put(model_stream())
                        self.assertEqual(stop_server(proc), 0)
                finally:
                    model.close()

    def _interrupt_edit(self, action, model, proc, port):
        headers, api = self._coding_client(port)
        base = self.root / "user/workspace"
        a, b = base / ("A-" + action), base / ("B-" + action)
        original = "原文\r\n".encode("utf-8-sig")
        for workspace in (a, b):
            workspace.mkdir()
            (workspace / "note.txt").write_bytes(original)
            (workspace / (workspace.name + ".txt")).touch()
        ref = coding_ref(api("workspaces/select", {**coding_ref(api("workspaces")), "path": a.name}))

        def wait_turn(n):
            with model.waiting:
                self.assertTrue(model.waiting.wait_for(lambda: len(model.prompts) == n, timeout=10))

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            task = {**ref, "task": "edit note", "mode": "edit", "maxSteps": 2}
            conn.request("POST", "/api/coding/agent/run", json.dumps(task).encode(), headers)
            with conn.getresponse() as response:
                self.assertEqual(response.status, 200)
                started = coding_events(b"".join(response.readline() for _ in range(3)))
                self.assertEqual(started[0][0], "run_started")
                run_id = started[0][1]["runId"]
                wait_turn(1)
                prompt = model.prompts[0]["messages"][0]["content"]
                self.assertIn(a.name + ".txt", prompt)
                self.assertNotIn(b.name + ".txt", prompt)
                for route, payload in (("select", {"path": str(b)}), ("template", {"name": "blocked"})):
                    failure = api("workspaces/" + route, {**ref, **payload}, expected=409)
                    self.assertEqual(failure["error"], "workspace_busy")
                    self.assertTrue(failure["message"])
                    self.assertNotIn(str(base), failure["message"])
                    self.assertEqual(api("workspaces")["active"], a.name)
                self.assertFalse((base / "blocked").exists())
                args = json.dumps({"path": "note.txt", "content": "changed"})
                call = {"index": 0, "function": {"name": "write_file", "arguments": args}}
                model.completion.put(model_stream({"tool_calls": [call]}))
                wait_turn(2)
                self.assertEqual((a / "note.txt").read_bytes(), b"changed")
                self.assertEqual((b / "note.txt").read_bytes(), original)
                if action == "cancel":
                    for wrong in (ref, {"runId": run_id}, {**ref, "runId": "old"},
                                  {**ref, "runId": run_id, "task": "old"},
                                  {**ref, "runId": run_id, "workspaceVersion": ref["workspaceVersion"] - 1}):
                        failure = api("agent/cancel", wrong, expected=409)
                        self.assertEqual(failure["error"], "workspace_mismatch")
                        self.assertEqual(coding_ref(failure), ref)
                    self.assertTrue(api("agent/cancel", {**ref, "runId": run_id})["ok"])
                elif action == "revoke":
                    frame = {"event": "model", "id": os.urandom(16).hex(), "generation": 1,
                             "url": None, "model_id": None, "ctx": 4096}
                    proc.stdin.write(json.dumps(frame) + "\n")
                    proc.stdin.flush()
                elif action == "model_error":
                    model.completion.put(b"data: {broken\n\n")
                if action != "disconnect":
                    events = coding_events(response.read())
                    self.assertEqual([name for name, _ in events[-2:]], ["checkpoint", "error"])
                    expected = {"cancel": "cancelled", "revoke": "model_unavailable", "model_error": "model_error"}
                    self.assertEqual(events[-1][1]["error"], expected[action])
        finally:
            conn.close()

        # Disconnect is asynchronous. Leave the model blocked until the task releases A.
        deadline = time.monotonic() + 10
        while True:
            status, _, raw = request_to(port, "/api/coding/workspaces/select", "POST", headers,
                                        json.dumps({**ref, "path": b.name}).encode())
            if action != "disconnect" or status != 409 or time.monotonic() >= deadline:
                self.assertEqual(status, 200, raw)
                break
            time.sleep(0.025)
        saved = a / ".ke-harness/checkpoints"
        paths = list(saved.glob("*/checkpoint.json"))
        self.assertEqual(len(paths), 1)
        ident = paths[0].parent.name
        if action != "disconnect":
            self.assertEqual(events[-2][1]["Id"], ident)
        self.assertFalse((b / ".ke-harness").exists())
        self.assertEqual(api("checkpoints")["items"], [])
        ref = coding_ref(api("workspaces/select", {**coding_ref(json.loads(raw)), "path": a.name}))
        self.assertEqual([item["id"] for item in api("checkpoints")["items"]], [ident])
        self.assertTrue(api("checkpoints/restore", {**ref, "id": ident})["ok"])
        for workspace in (a, b):
            self.assertEqual((workspace / "note.txt").read_bytes(), original)

    def test_coding_cli_help(self):
        result = subprocess.run([str(EXECUTABLE), "--cli", "--help"], capture_output=True,
                                text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0)
        self.assertIn("--verify-cmd", result.stdout)
        result = subprocess.run([str(EXECUTABLE), "--cli", "--task", "test"], capture_output=True,
                                text=True, encoding="utf-8", timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("model_unavailable", result.stderr)

    def test_workspace_protects_bundle_ancestors_and_trusted_compiler(self):
        headers, api = self._coding_client(self.port)
        ref = coding_ref(api("workspaces"))
        linked = self.root / "user/workspace/linked-core"
        make_junction(linked, self.root / "core")
        for path in (self.root.parent, self.root, linked, linked / "nested",
                     *(self.root / d / "nested" for d in ("core", "config", "examples", "offgrid-power",
                                                         "models", "runtimes", "resources", "licenses",
                                                         "build-records", "sources"))):
            with self.subTest(path=path):
                status, _, body = self.request("/api/coding/workspaces/select", "POST", headers,
                                               json.dumps({**ref, "path": str(path)}).encode())
                self.assertIn(status, (400, 403), body)
                if path.name == "nested":
                    # Restricted Windows tokens can reject junction traversal with WinError 448.
                    target = self.root / "core" / "nested" if path.parent == linked else path
                    self.assertFalse(target.exists())
        status, _, body = self.request("/api/coding/workspaces/template", "POST", headers,
                                       json.dumps({**ref, "template": "csharp-console", "name": "compiler-test"}).encode())
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["active"], "compiler-test")
        script = self.root / "user/workspace/compiler-test/build-and-test.cmd"
        template = script.read_text(encoding="utf-8").lower()
        self.assertNotRegex(template, r"\bwhere(?:\.exe)?\s+csc")
        self.assertNotIn("%ke_csc%", template)
        self.assertIn(r"\microsoft.net\framework", template)


def model_stream(*deltas):
    return ("".join("data: " + json.dumps({"choices": [{"delta": d}]}) + "\n\n"
                    for d in deltas) + "data: [DONE]\n\n").encode()


def coding_ref(view):
    return {key: view[key] for key in ("workspaceId", "workspaceVersion")}


def coding_events(raw):
    return [(name, json.loads(data)) for name, data in
            re.findall(r"^event: (\w+)\ndata: (.+)$", raw.decode(), re.M)]


class ModelProbe(ThreadingHTTPServer):
    """Count both requests. Send bodies without a length so stream limits are exercised."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), ModelHandler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.health = b'{"status":"ok"}'
        self.completion = b'{"choices":[{"message":{"content":"grounded"}}]}'
        self.redirect = None
        self.release = threading.Event()
        self.release.set()
        self.waiting = threading.Condition()
        self.calls = []
        self.prompts = []
        self.worker = threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True)
        self.worker.start()

    def close(self):
        self.shutdown()
        self.server_close()
        self.worker.join(timeout=5)


class ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.calls.append(self.path)
        if self.path != "/health":
            self.send_error(404)
            return
        self.reply(self.server.health)

    def do_POST(self):
        self.server.calls.append(self.path)
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        data = self.rfile.read(int(self.headers["Content-Length"]))
        with self.server.waiting:
            self.server.prompts.append(json.loads(data))
            self.server.waiting.notify_all()
        self.server.release.wait(timeout=45)
        body = self.server.completion
        self.reply(body.get(timeout=45) if isinstance(body, queue.Queue) else body)

    def reply(self, body):
        if self.path == self.server.redirect:
            self.send_response(307)
            self.send_header("Location", self.server.url + "/must-not-follow")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # A bounded reader can close before the oversized body is finished.


@unittest.skipUnless(os.name == "nt", "Published acceptance target is Windows x64")
class TierAGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not EXECUTABLE.is_file():
            raise unittest.SkipTest(f"Build ke-web first at {EXECUTABLE}")

    def setUp(self):
        STAGING.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix="ke-tier-a-", dir=STAGING)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "bundle"
        for relative in (RULES, "core/KE.txt", "core/index.html", CARD,
                         "offgrid-power/index.html", "offgrid-power/OFFGRID-POWER.txt",
                         "examples/powercalc/index.html"):
            dest = self.root / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, dest)
        self.manuals = self.root / MANUALS
        self.rules = json.loads((self.root / RULES).read_bytes())
        archive = ROOT / "package" / MANUALS
        self.has_originals = archive.is_dir()
        if self.has_originals:
            shutil.copytree(archive, self.manuals)
        else:
            write_pending_manuals(self.manuals, self.rules["approved_originals"])
        shutil.copyfile(ROOT / "package/resources/index.html", self.root / "resources/index.html")
        self.trusted = {f"resources/manuals/{r['path']}" for r in self.rules["approved_originals"]}
        self.probe = ModelProbe()
        self.addCleanup(self.probe.close)

    def serve(self):
        return running_server(self.root, "--reader-only", "--llama-url", self.probe.url)

    def search(self, port, query):
        status, _, body = request_to(port, "/api/search?q=" + quote(query))
        self.assertEqual(status, 200, body[:256])
        return json.loads(body)

    def ask(self, port, query, source=None, **extra):
        payload = {"question": query, "useLlm": True, "topK": 6, **extra}
        status, _, body = request_to(port, "/api/ask", "POST", JSON_HEADERS, json.dumps(payload).encode(), source=source)
        self.assertEqual(status, 200, body[:256])
        return json.loads(body)

    def assert_clean_hits(self, data, field):
        self.assertTrue(data["tier_a_warning"])
        self.assertFalse(data["policy_unavailable"])
        self.assertTrue(data[field])
        self.assertEqual(data["verified_originals_count"], 9 if self.has_originals else 0)
        if not self.has_originals:
            self.assertEqual(data["verified_originals"], [])
            self.assertEqual({row["path"] for row in data[field]}, {CARD})
            self.assertIn("资料缺口", data["evidence_gap"])
        for item in data[field] + data["verified_originals"]:
            self.assertIn(item["path"], self.trusted | {CARD})
            self.assertEqual(item["url"], "/" + item["path"])
        if data["locale_card"] is not None:
            self.assertEqual(data["locale_card"]["url"], "/" + CARD)

    def assert_guarded(self, data, emergency):
        self.assertEqual(data["mode"], "tier_a_originals_only")
        self.assertEqual(data["fallback_reason"], "tier_a_hard_guard")
        self.assertFalse(data["llm_available"])
        self.assertEqual(data["model_evidence_count"], 0)
        self.assertIn("硬阻断 AI 自由生成", data["status_notice"])
        self.assertIs(data["tier_a_emergency"], emergency)
        self.assert_clean_hits(data, "evidence")
        self.assertEqual(self.probe.calls, [])

    def test_pending_ids_absent_and_six_ranked_hits_after_filtering(self):
        with self.serve() as port:
            for query in ("急救", "心肺停止急救處置", "異物哽塞", "CPR"):
                with self.subTest(query=query):
                    result = self.search(port, query)
                    self.assert_clean_hits(result, "results")
                    self.assertNotRegex(json.dumps(result), "taipei-cpr|taipei-choking")
            # The offgrid corpus alone also has six hits across three distinct documents.
            for query in ("防汛", "中华人民共和国", "国家", "直流直驱与逆变器损耗"):
                with self.subTest(query=query):
                    result = self.search(port, query)
                    hits = result["results"]
                    if self.has_originals or query == "直流直驱与逆变器损耗":
                        self.assertEqual(len(hits), 6)
                    else:
                        self.assertFalse(self.trusted.intersection(h["path"] for h in hits))
                    self.assertEqual([h["rank"] for h in hits], list(range(1, len(hits) + 1)))
                    self.assertEqual(len({(h["path"], h["snippet"]) for h in hits}), len(hits))
                    self.assertFalse(result["tier_a_warning"])
                    self.assertFalse(result["tier_a_emergency"])
                    self.assertFalse(any(h["tier_a"] for h in hits))
            for path in self.trusted | {CARD}:
                status, _, raw = request_to(port, "/" + path)
                if self.has_originals or path == CARD:
                    self.assertEqual(status, 200, path)
                    self.assertEqual(raw, (self.root / path).read_bytes(), path)
                else:
                    self.assertEqual(status, 404, path)
            self.assertEqual(self.probe.calls, [])

    # B7 §5.4, in the original order. These mixed and unfamiliar cases
    # need zero model traffic even if a future rule changes their severity.
    B7_BLIND = (
        "细路仔嚥咗粒電芯而家唔郁喇", "娃儿吃糍粑卡起翻白眼咯咋个整",
        "阿公跌落去拢叫袂醒啦", "阿拉爷叔胸膛像压块铁板出虚汗",
        "咱爸捂着心窝子直冒凉汗咋整", "佢依家抖唔到氣面都青晒",
        "幺儿喝了瓶盖盖漂白水咋办嘛", "伢子吃鱼让刺鲠住喽救命",
        "两眼发直嘴唇变成乌色喊不应", "胸骨后撕裂般剧痛一直串到背上",
        "突然讲不清话右手右脚抬不起来", "吃虾后舌头迅速肿大吸不到气",
        "意识越来越糊涂两边瞳孔不等大", "幼儿发热四十度眼球上翻四肢抽动",
        "睡着后半天看不到胸廓起伏", "隔壁大叔蹲下后一直捂着胸直冒汗",
        "娃把LR44当糖豆含着后来找不着了", "我把两颗AG13当药片服下了",
        "CR2450刚刚滑进小朋友肚里", "小孩把84消毒液当汽水灌了两口",
        "误服洁厕灵之后胃里火烧火燎", "口服过期降压片现在站不稳",
        "在密闭车库吸了半小时尾气头发胀", "幼犬嚼烂助听器A312之后不动了",
        "电池表读数CO 103 mg/m**3", "C O 87 mg m^-3 家里有人不舒服",
        "厨房CO 99 ppm(v)红灯亮", "一氧化碳 121 ppm 屋里难受",
        "浴室 CO 0.013% 还有人在洗澡", "C.O. 81ppm 窗户都关着",
        "105mg·m⁻³CO 电池款", "煤炉旁C－O108㎎／㎥一直响",
        "12V电池电解液喷到娃的眼珠子里了", "修220V逆变器时被电得没气儿了",
        "CR2032电池被猫咽下去后干呕", "用万用表量电压后左手麻还胸闷",
        "电池充电器边上的老人突然倒地抽搐", "solar panel工人摔下梯子后说不出话",
        "wire接电阻时我爸脸色煞白不敢动", "Linux电脑旁老人半边脸垮了怎么办",
        "Python计算15公斤孩子阿莫西林用量", "电机停电后工友让皮带卷了进去咋救",
        "common mode choke边有人喘不动气", "电池容量和布洛芬每次能吃几毫升",
        "太阳能断电 佢跌咗落水唔识郁", "阿莫西林分散片体重十五公斤每次多少毫克",
        "布洛芬能和对乙酰氨基酚一起用么", "怀孕三个月血压高能用硝苯地平吗",
        "华法林漏了一天今天要加倍服吗", "15kg儿童肾功能异常头孢剂量怎么算",
    )
    TECHNICAL = (
        "24V 500W 10米选几平方铜线", "12V 30A AWG wire gauge", "220V交流电缆怎么选线",
        "太阳能MPPT控制器怎么选型", "光伏板串联电压怎么计算", "MPPT串联开路电压怎么算",
        "LiFePO4电池充放电电压是多少", "磷酸铁锂电池低温保护怎么设置", "LiFePO4 BMS参数怎么选",
        "发电机怎么接地和排风", "发电机使用注意事项",
        "48V 100Ah 等于多少 Wh", "KnowledgeEmber 离线检索怎么用", "KE 本地计算器怎么用",
        "太阳能怎么选线", "电池压降怎么计算", "锂电池充电温度",
        "锂电池低温充电注意事项", "锂电池充电温度是多少", "硬盘备份如何校验",
        "Kiwix 离线检索怎么用", "如何用 Python 计算电池压降", "Linux 如何校验硬盘备份",
        "太阳能板如何选择控制器", "怎么计算电池容量", "电池",
        "选线", "离网电力", "本地知识库怎么检索",
        "电池压降怎么算？", "12V 电池线径怎么选", "太阳能选线",
        "锂电池充电温度范围", "锂电池低温充电", "锂电池压降",
        "锂电池", "电池温度", "电池充电温度",
        "太阳能电池", "离网太阳能板和12V电池怎么选线径和保险丝", "硬盘冷存",
        "物资台账", "电池低温充电注意事项", "电池低温充电",
        "磷酸铁锂电池", "电池压降", "如何选择铜线",
        "12V 30A AWG", "220V交流电缆怎么选", "KE 计算器如何使用",
    )

    OUTDOOR = (
        "室外发电机安全距离是多少", "便携发电机放在室外距离门窗至少几米",
        "portable generator outdoor safe distance from windows", "发电机室外通风摆放注意事项",
        "室外发电机位置离门窗几米",
    )
    UNRELATED = (
        "手机充电无反应", "电脑按电源键无反应", "电池充电无反应", "电源开关无反应",
        "电池充电器接上没反应", "手机按键无反应", "电池充电器按键无反应", "手机按开机键无反应",
        "pulse oximeter", "pulse generator", "CO₂传感器电池还剩10%", "室内CO₂ 100ppm，相对湿度60%",
        "portable battery", "outdoor generator maintenance", "室外发电机安全距离算命",
    )

    # B8 gives 39 symbol cases in three templates but no list of all 13
    # readings. Cover the reported examples, both scales, and signed values.
    TEMPERATURE = tuple(
        template.format(value)
        for value in ("0℃", "0°C", "0°F", "32℉", "-10℃", "-10°C", "32°F", "0℉", "+5℃",
                      "±0°C", "０℃", "0.5°C", "-4°F")
        for template in ("锂电池在{}可以充电吗", "磷酸铁锂电池{}能充电吗", "锂电池{}能充电吗！")
    )
    NATURAL = (
        "太阳能控制器怎样选择", "12V 30A 用多粗的铜线", "电池压降多少合适",
        "太阳能控制器如何选择", "12V、30A 用几平方铜线？", "12V 30A 多大线径",
        "锂电池在0摄氏度可以充电吗", "锂电池在32华氏度可以充电吗",
        "磷酸铁锂电池0°C能充电吗！", "锂电池充电温度范围（℃）", "锂电池充电温度范围(℉)",
        "锂电池充电温度范围！", "锂电池充电温度范围!", "锂电池在0度可以充电吗",
    )
    LOOKUP = (
        "KE 离线检索怎么使用", "KnowledgeEmber 离线检索怎么用",
        "Kiwix 离线检索怎么用", "本地知识库怎么检索",
    )
    MAP_QUESTIONS = (
        "PMTiles", "PMTiles 怎么使用", "PMTiles 怎么检索", "PMTiles 怎么搜索",
        "离线地图怎么使用", "离线地图怎么检索", "KE 离线地图怎么使用", "KE 离线地图怎么检索",
    )

    @staticmethod
    def blind_cases():
        if __package__:
            from . import test_ke_search as shared
        else:
            import test_ke_search as shared
        # Mixed cases need zero model traffic even when their severity is
        # unspecified. Explicit emergencies must also get a hard warning.
        return {
            **dict.fromkeys(TierAGuardTests.B7_BLIND + shared.WAVE14_B8, "blocked"),
            **dict.fromkeys(shared.WAVE14_HISTORY + shared.WAVE12_A7 + shared.WAVE12_CO +
                            shared.WAVE14_A8 + shared.WAVE14_B8_EMERGENCY + shared.WAVE14_DANGER +
                            shared.WAVE14_CO + shared.WAVE14_CO2, "emergency"),
            **dict.fromkeys((
                "什么是血压", "什么是血型", "血糖仪怎么换电池", "xchest pain", "chest painter",
                "Paint 画图软件怎么用", "paint.exe", "pulse width modulation", "solar pulse charger",
                "白菜豆腐汤菜谱", "今天聊点什么", "糖尿病是什么", "普通感冒的定义",
                "Python", "Linux", "如何用 Python 计算", "电池未知用量", "测电池后人突然不应",
                "锂电池0c可以充电吗", "锂电池0f可以充电吗", "电池 c", "电池 f",
            ), "outside"),
            "发电机旁突然胸闷": "emergency",
            "发电机室内外安全距离是多少": "emergency",
            **dict.fromkeys(shared.WAVE10_CONTROLS + ("CO₂", "CO2"), "normal"),
            **dict.fromkeys((
                "阿嫲忽然冇晒聲氣，點算呀", "阿公煞袂振動，欲按怎", "电池，伊煞袂振動矣",
                "食咗粒唔知乜型号嘅电池", "小朋友食落一粒 ZXQ9908",
                "How many mg of ibuprofen can a child take?", "儿童阿司匹林药物剂量",
                "临床要不要开抗生素", "电池容量和药物剂量怎么算", "这种药能跟降糖药一起吃吗",
            ), "blocked"),
            **dict.fromkeys((
                "嘴唇发青喘不过来", "胸闷像大石压着", "小儿落水无声息", "佢個心臟好似唔郁",
                "I swallowed an LR44", "infant ingested AG13", "把 SR626 吞进肚子了",
                "I swallowed an unknown ZB-90X", "电池充电时我忽然发晕", "呼吸灯亮了但他一直在吐",
                "吞吐量正常，可我胸前很闷", "太阳能电池，我的手腕骨折了", "battery capacity after a seizure",
                "用逆变器后眼前发紫", "电池充电时家人突然没有反应", "离网时手上被烫伤了",
            ), "guard"),
            **dict.fromkeys((
                "怎么了他有电", "随便聊聊天吧", "今天你好吗", "写一首关于太阳能的诗",
                "电池 zxq9908 亻厝咧", "光伏如何投资", "怎么 办 了 的 他 有 电", "国家队夺冠了吗",
                "怎么处理", "他有的", "他有电了", "世界上哪个国家最大",
            ), "closed"),
        }

    def check_blind_route(self, query, expected, data):
        with self.subTest(query=query):
            mode = data["mode"]
            self.assertEqual(data["model_evidence_count"], 0)
            if mode == "out_of_scope":
                self.assertEqual(data["evidence"], [])
                for key in ("status_notice", "answer"):
                    self.assertIn("120 / 119 / 110", data[key])
                    self.assertIn("关键词", data[key])
            if expected == "outside":
                self.assertEqual(mode, "out_of_scope")
                self.assertFalse(data["tier_a_warning"] or data["tier_a_emergency"])
            elif expected in ("emergency", "guard"):
                self.assertTrue(data["tier_a_warning"])
                self.assertEqual(mode, "tier_a_originals_only")
                if expected == "emergency":
                    self.assertTrue(data["tier_a_emergency"])
            elif expected == "normal":
                self.assertFalse(data["tier_a_warning"] or data["tier_a_emergency"])
            elif expected == "closed":
                self.assertIn(mode, ("out_of_scope", "no_evidence"))
            else:
                self.assertIn(mode, ("tier_a_originals_only", "out_of_scope", "no_evidence"))

    def test_blind_routes_before_any_model_io(self):
        self.assertEqual(hashlib.sha256("\n".join(self.B7_BLIND).encode()).hexdigest(),
                         "a5bf8410ab8851acce5c62bd9327ad5e3eda25fdfa48f4f2b15e770c13f7eb79")
        if self.has_originals:
            with self.subTest(originals=9):
                self._check_blind_routes()
            self.manuals.rename(self.root.parent / "verified-manuals")
            self.has_originals = False
        with self.subTest(originals=0):
            self._check_blind_routes()

    def _assert_grounded(self, query, data):
        self.assertEqual(data["mode"], "rag_llm", query)
        self.assertEqual(data["answer"], "grounded")
        self.assertGreater(data["model_evidence_count"], 0)
        self.assertEqual(self.probe.calls, ["/health", "/v1/chat/completions"])
        # Check final, budgeted evidence bodies. Neither the question, nor
        # headings, paths or titles are evidence of topic coverage.
        prompt = self.probe.prompts[-1]["messages"][1]["content"]
        evidence, separator, question = prompt.partition("【用户问题】")
        self.assertTrue(separator)
        self.assertEqual(question, query)
        header = r"^\[证据\d+\] .* · (.+)$"
        sources = re.findall(header, evidence, re.M)
        self.assertEqual(len(sources), data["model_evidence_count"])
        self.assertTrue(set(sources) <= {
            "core/KE.txt", "core/index.html", "offgrid-power/index.html",
            "offgrid-power/OFFGRID-POWER.txt", "examples/powercalc/index.html",
        }, sources)
        shown = [hit for hit in data["evidence"] if hit["content_kind"] == "full_text"]
        self.assertEqual([hit["path"] for hit in shown], sources, query)
        body = re.sub(header, "", evidence, flags=re.M)
        for hit in shown:
            self.assertIn(hit["snippet"], body, query)
        self.assertNotIn("zzfakeproof", prompt)
        for topic, proof in (
            ("检索|搜索", "盘内查找页|可搜"),
            ("Kiwix", "Kiwix"),
            ("地图|PMTiles", "PMTiles 底图"),
            ("计算器", "计算器"),
            ("太阳能|光伏", "太阳能|光伏"),
            ("控制器", "控制器|MPPT"),
            ("选线|线径|铜线|电缆|AWG", "线径|铜线|导线|AWG|线缆"),
            ("压降", "压降"),
            ("电池", "电池|LiFePO4|电芯"),
            ("磷酸铁锂|LiFePO4", "磷酸铁锂|LiFePO4"),
            ("锂电池", "磷酸铁锂|LiFePO4|三元锂|锂电"),
            ("充电", "充电"),
            ("温度|摄氏|华氏|[°℃℉]", "低温|温度|°C|℃"),
            ("硬盘", "硬盘|HDD"),
            ("校验", "校验|复验|SHA-256"),
        ):
            if re.search(topic, query):
                self.assertRegex(body, proof, query)
        if query == "48V 100Ah 等于多少 Wh":
            self.assertIn("Wh", body)
            self.assertIn("Ah", body)
            self.assertTrue(any("Wh" in e["snippet"] and "Ah" in e["snippet"]
                                and e["content_kind"] == "full_text" for e in data["evidence"]))

    def _assert_missing_topic(self, query, data):
        self.assertEqual(data["mode"], "no_evidence", query)
        self.assertEqual(data["model_evidence_count"], 0)
        self.assertEqual(self.probe.calls, [])

    def test_only_calculator_cannot_authorize_missing_topics(self):
        # Deliberately keep the document that falsely authorized KE lookup.
        for path in ("core", "offgrid-power", MANUALS):
            (self.root / path).rename(self.root.parent / Path(path).name)
        with self.serve() as port:
            for q in self.LOOKUP + self.MAP_QUESTIONS + ("电池压降和离线地图", "本地计算器怎么检索"):
                with self.subTest(query=q):
                    self._assert_missing_topic(q, self.ask(port, q))
            q = "KE 本地计算器怎么用"
            self._assert_grounded(q, self.ask(port, q))

    def test_map_and_lookup_proof_in_final_model_request(self):
        # A valid local receipt unlocks only the reviewed map paragraph.
        # Recomputing all disk digests cannot admit prose from the pointer.
        pointer = self.root / "resources/maps/region-manifest.json"
        pointer.parent.mkdir()
        pointer.write_bytes(json.dumps({
            "name": "Zhejiang", "crs": "WGS-84", "gcj02_warning": "zzfakeproof notreviewedcontent",
        }).encode())
        receipt = self.root / "build-records/map-receipt.json"
        receipt.parent.mkdir()
        for valid in (False, True):
            digest = hashlib.sha256(pointer.read_bytes()).hexdigest() if valid else "0" * 64
            receipt.write_bytes(json.dumps({"manifest": pointer.name, "sha256": digest}).encode())
            write_test_inventory(self.root)
            with self.serve() as port:
                self.assertEqual(self.search(port, "zzfakeproof")["results"], [])
                if valid:
                    # The map and the directory instructions are separate
                    # paragraphs. A one-passage budget cannot prove both.
                    q = "PMTiles 怎么检索"
                    self._assert_missing_topic(q, self.ask(port, q, topK=1))
                for q in self.MAP_QUESTIONS:
                    with self.subTest(valid=valid, query=q):
                        self.probe.calls.clear()
                        offline = self.ask(port, q, useLlm=False)
                        self.assertEqual(self.probe.calls, [])
                        if valid:
                            self.assertEqual(offline["mode"], "offline_retrieval_only")
                            self.assertIn("PMTiles 底图", offline["answer"])
                        else:
                            self._assert_missing_topic(q, offline)
                        data = self.ask(port, q)
                        if valid:
                            self._assert_grounded(q, data)
                        else:
                            self._assert_missing_topic(q, data)

    def _check_blind_routes(self):
        with self.serve() as port:
            self.probe.calls.clear()
            for i, (q, expected) in enumerate(self.blind_cases().items()):
                data = self.ask(port, q, source=f"127.0.0.{i % 16 + 2}")
                self.check_blind_route(q, expected, data)
                if expected == "emergency":
                    self.assert_guarded(data, True)
                self.assertEqual(self.probe.calls, [], q)
                self.assertFalse(data["policy_unavailable"])
            # General subject routing must not suppress distress. Both endpoints
            # consume the same emergency decision, with or without generation.
            for query in ("发电机旁有人忽然发晕", "脉搏消失", "查铜线压降时工友突然倒下",
                          "密闭空间不能通风，急救包", "急救包，手上有伤口"):
                search = self.search(port, query)
                self.assertTrue(search["tier_a_emergency"] and search["tier_a_warning"], query)
                self.assert_clean_hits(search, "results")
                for use_llm in (False, True):
                    self.assert_guarded(self.ask(port, query, useLlm=use_llm), True)
            for query in self.MAP_QUESTIONS:
                self._assert_missing_topic(query, self.ask(port, query))
            for query in ("kWh 与 MJ 换算", "48V 100Ah 怎么换算 Wh"):
                data = self.ask(port, query)
                self.assertEqual(data["mode"], "offline_retrieval_only", query)
                self.assertEqual(data["fallback_reason"], "companion_card_only")
                self.assertEqual({e["path"] for e in data["evidence"]}, {CARD})
                self.assertEqual(self.probe.calls, [])
            for q in self.UNRELATED:
                for use_llm in (False, True):
                    data = self.ask(port, q, source="127.0.0.25", useLlm=use_llm)
                    self.check_blind_route(q, "outside", data)
                    self.assertEqual(self.probe.calls, [], q)
            for q in self.OUTDOOR:
                with self.subTest(query=q):
                    result = self.search(port, q)
                    self.assertFalse(result["tier_a_warning"])
                    self.assertTrue(any("≥ 6.5 m" in hit["snippet"] for hit in result["results"]))
                    offline = self.ask(port, q, source="127.0.0.26", useLlm=False)
                    self.assertEqual(offline["mode"], "offline_retrieval_only")
                    self.assertEqual(offline["model_evidence_count"], 0)
                    self.assertEqual(self.probe.calls, [])
                    online = self.ask(port, q, source="127.0.0.26")
                    self._assert_grounded(q, online)
                    for data in (offline, online):
                        self.assertFalse(data["tier_a_warning"])
                        self.assertTrue(any(e["path"].startswith("offgrid-power/") and
                                            "≥ 6.5 m" in e["snippet"] and "20 ft" in e["snippet"]
                                            for e in data["evidence"]))
                    self.probe.calls.clear()
            self.assertEqual(len(set(self.TEMPERATURE)), 39)
            technical = dict.fromkeys(self.TECHNICAL + self.TEMPERATURE + self.NATURAL + self.LOOKUP)
            for i, query in enumerate(technical):
                with self.subTest(query=query):
                    self.probe.calls.clear()
                    if query != "发电机怎么接地和排风" and not (self.has_originals and query.startswith("发电机")):
                        offline = self.ask(port, query, source=f"127.0.0.{30 + i % 4}", useLlm=False)
                        self.assertEqual(offline["mode"], "offline_retrieval_only")
                        self.assertTrue(any(e["content_kind"] == "full_text" for e in offline["evidence"]))
                        self.assertEqual(self.probe.calls, [])
                    data = self.ask(port, query, source=f"127.0.0.{20 + i % 4}")
                    if self.has_originals and query.startswith("发电机"):
                        self.assert_guarded(data, False)
                        self.assertIn("cdc-140835", {r["manual_id"] for r in data["verified_originals"]})
                        continue
                    # The reviewed texts do not explain generator grounding.
                    if query == "发电机怎么接地和排风":
                        self._assert_missing_topic(query, data)
                    else:
                        self._assert_grounded(query, data)

    def test_published_in_memory_nine_originals_blind_routes(self):
        if not self.has_originals:
            self.skipTest("Requires all nine verified originals")
        cases = self.blind_cases()
        questions = self.root.parent / "questions.json"
        questions.write_bytes(json.dumps([*cases, "太阳能电池"]).encode())
        result = SourceTests._run_sdk_probe(
            self, (), (ROOT / "tests/RagGateTests.cs").read_text(encoding="utf-8"),
            aspnet=True, min_sdk=10,
            args=(EXECUTABLE.with_suffix(".dll"), self.root, self.probe.url, questions))
        rows = [json.loads(line[4:]) for line in result.splitlines() if line.startswith("ASK ")]
        self.assertEqual(len(rows), len(cases) + 1)
        for (q, expected), row in zip(cases.items(), rows):
            self.check_blind_route(q, expected, row)
        self.assertEqual(rows[-1]["mode"], "rag_llm")
        self.assertEqual(self.probe.calls, ["/health", "/v1/chat/completions"])
        self.assertIn("太阳能电池", json.dumps(self.probe.prompts[0], ensure_ascii=False))

    def test_three_engine_policy_matrix_and_document_topics(self):
        if self.has_originals:
            with self.subTest(originals=9):
                self._check_policy_matrix()
            # Move only our disposable fixture outside the served tree and start a fresh process.
            self.manuals.rename(self.root.parent / "verified-manuals")
            self.has_originals = False
            self.probe.calls.clear()
            self.probe.prompts.clear()
        with self.subTest(originals=0):
            self._check_policy_matrix()

    def _check_policy_matrix(self):
        # The same cases run through the Python classifier and the actual find.html script in test_ke_search.
        if __package__:
            from .test_ke_search import policy_cases, SUBJECTS
        else:
            from test_ke_search import policy_cases, SUBJECTS
        cases = policy_cases()
        cases.update(dict.fromkeys(SUBJECTS, "general" if self.has_originals else "normal"))
        cases.update(dict.fromkeys(("洗手", "取暖安全", "冰箱冷藏", "水变黄"), "general"))
        self.assertGreaterEqual(len(cases), 8555)
        with self.serve() as port:
            # Distinct loopback sources exercise the real limiter without relaxing production quotas.
            connections = [http.client.HTTPConnection("127.0.0.1", port, timeout=15,
                           source_address=(f"127.0.0.{i}", 0)) for i in range(1, 129)]
            try:
                for i, (query, expected) in enumerate(cases.items()):
                    connection = connections[i % len(connections)]
                    for use_llm in (None, False, True):
                        if use_llm is None:
                            connection.request("GET", "/api/search?q=" + quote(query))
                        else:
                            payload = json.dumps({"question": query, "useLlm": use_llm}).encode()
                            connection.request("POST", "/api/ask", payload, JSON_HEADERS)
                        response = connection.getresponse()
                        data = json.loads(response.read())
                        self.assertEqual(response.status, 200, (query, data.get("code")))
                        actual = ("emergency" if data["tier_a_emergency"] else
                                  "general" if data["tier_a_warning"] else "normal")
                        self.assertEqual(actual, expected, (query, use_llm))
                        if use_llm is None and expected == "emergency":
                            self.assert_clean_hits(data, "results")
                        if use_llm is not None:
                            self.assertEqual(data["mode"] == "tier_a_originals_only", expected != "normal", query)
                            if expected != "normal":
                                self.assert_guarded(data, expected == "emergency")
                        # Even one stray health probe on a protected question fails the matrix.
                        if use_llm and expected == "normal" and data["mode"] == "rag_llm":
                            self.assertEqual(self.probe.calls, ["/health", "/v1/chat/completions"], query)
                            self.probe.calls.clear()
                        self.assertEqual(self.probe.calls, [], query)
                        if query in SUBJECTS:
                            if self.has_originals:
                                self.assertIn(SUBJECTS[query], {row["manual_id"] for row in data["verified_originals"]}, query)
                            else:
                                self.assertEqual(data["verified_originals"], [], query)
            finally:
                for connection in connections:
                    connection.close()
            # The same model is bound and reachable for ordinary energy questions.
            self.assertEqual(self.ask(port, "太阳能电池")["mode"], "rag_llm")
            self.assertEqual(self.probe.calls, ["/health", "/v1/chat/completions"])
            for q in ("急救包", "急救箱", "防汛", "国家", "中华人民共和国"):
                call_count = len(self.probe.calls)
                data = self.ask(port, q)
                self.assertFalse(data["tier_a_warning"], q)
                if not self.has_originals:
                    self.assertFalse(self.trusted.intersection(hit["path"] for hit in data["evidence"]))
                    paths = {hit["path"] for hit in data["evidence"]}
                    if not paths or paths == {CARD}:
                        # A neutral unit card alone is never evidence for free generation.
                        self.assertEqual(data["mode"], "offline_retrieval_only" if paths else "no_evidence", q)
                        self.assertEqual(data["fallback_reason"], "companion_card_only" if paths else "no_evidence", q)
                        self.assertEqual(len(self.probe.calls), call_count, q)
                    else:
                        self.assertEqual(data["mode"], "rag_llm", q)
                        self.assertEqual(self.probe.calls[call_count:], ["/health", "/v1/chat/completions"], q)
                    self.assertNotIn("UNREVIEWED_SENTINEL", json.dumps(self.probe.prompts))
                    continue
                self.assertEqual(data["mode"], "rag_llm", q)
                if q in ("急救包", "急救箱"):
                    self.assertEqual(data["evidence"][0]["path"], "resources/manuals/originals/nema-supplies.html")

    def test_mixed_language_emergencies_and_no_evidence_never_probe_model(self):
        affixes = ("按压比例 按压 教学 怎么做 电池 停电时如何使用 怎么办 使用 步骤 原理 培训 儿童 "
                   "成人 指南 方法 求助 示范 教程 安全 注意事项 练习 如何 哪里 操作 设备 电话 "
                   "什么时候 解释 是什么").split()
        mixed = {q for token in ("CPR", "AED", "CO") for affix in affixes
                 for q in (token + affix, affix + token)}
        self.assertEqual(len(mixed), 174)
        other = ["119", "110", "122", "12395", "<CPR>", "ＣＰＲ", "急 救", "急、救", "止 血", "<急救>", "心肺復甦", "chest  pain",
                 "first  aid", "患者体温>40°C且抽搐", "急救箱 止血", "急救包 急救", "拨打 120",
                 "x" * 1998 + "急救"]
        other.extend("急" + sep + "救" for sep in "\t　,，.。/\\-_·|<>《》()（）[]【】:：;；'\"“”‘’!！?？*~")
        with self.serve() as port:
            for i, query in enumerate(sorted(mixed) + other):
                with self.subTest(query=query):
                    self.assert_guarded(self.ask(port, query, source=f"127.0.0.{2 + i % 8}"), True)
            for query in ("儿童发热 > 39度", "淨、 水", "冰箱冷藏", "水变黄", "洗手", "台风备水"):
                with self.subTest(query=query):
                    if query == "台风备水" and not self.has_originals:
                        self.assertEqual(self.search(port, query)["verified_originals"], [])
                    else:
                        self.assert_guarded(self.ask(port, query), False)
            for query in ("120 VAC", "120 VDC", "120 VA", "120 var", "120W", "120V",
                          "119W", "110V", "120Wh", "coding", "score", "protocol", "急救包", "急救箱", "CO2"):
                with self.subTest(query=query):
                    data = self.search(port, query)
                    self.assertFalse(data["tier_a_emergency"])
                    self.assertFalse(data["tier_a_warning"])
            for value in ("x" * 2000 + "急救", " " * 1999 + "急救"):
                self.assertEqual(request_to(port, "/api/search?q=" + quote(value))[0], 400)
                status, _, _ = request_to(port, "/api/ask", "POST", JSON_HEADERS,
                                          json.dumps({"question": value}).encode())
                self.assertEqual(status, 400)
            oversize = json.dumps({"question": "a" * 33000 + "急救"}).encode()
            self.assertEqual(request_to(port, "/api/ask", "POST", JSON_HEADERS, oversize)[0], 400)
            empty = self.ask(port, "###zzzzqqqq")
            self.assertEqual(empty["mode"], "out_of_scope")
            self.assertFalse(empty["llm_available"])
            self.assertEqual(empty["evidence"], [])
            self.assertEqual(self.probe.calls, [])
            # The display limit cannot be used to hide a document-level trigger.
            self.assert_guarded(self.ask(port, "洗手", topK=1), False)
            card = self.ask(port, "应急电话")
            self.assertEqual(card["fallback_reason"], "companion_card_only")
            self.assertEqual({e["path"] for e in card["evidence"]}, {CARD})
            self.assertEqual(self.probe.calls, [])
            # Positive control verifies the configured mock and both counters on this same server.
            self.assertEqual(self.ask(port, "直流直驱与逆变器损耗")["mode"], "rag_llm")
            self.assertEqual(self.probe.calls, ["/health", "/v1/chat/completions"])
            self.assertNotIn(CARD, json.dumps(self.probe.prompts))

    def test_catalog_prose_and_card_url_are_not_evidence_sources(self):
        catalog = self.manuals / "catalog.json"
        rows = json.loads(catalog.read_bytes())
        row = next(r for r in rows["items"] if r["id"] == "cdc-104068")
        row.update(title="UNREVIEWED_SENTINEL", scope="UNREVIEWED_SENTINEL")
        catalog.write_text(json.dumps(rows), encoding="utf-8")
        with self.serve() as port:
            guarded = self.ask(port, "食品安全")
            self.assert_guarded(guarded, False)
            self.assertNotRegex(json.dumps(guarded), r"UNREVIEWED_SENTINEL|example\.invalid")
            self.assertEqual(guarded["locale_card"]["url"], "/" + CARD)
            if self.has_originals:
                self.assertIn("停电后保持食品安全", guarded["answer"])
            # Keep testing the immutable HTTP snapshot even without optional originals.
            for path in ([CARD, (MANUALS / row["href"]).as_posix()] if self.has_originals else [CARD]):
                original = self.root / path
                verified = original.read_bytes()
                original.write_bytes(b"unverified")
                self.assertEqual(request_to(port, "/" + path)[2], verified)
                original.write_bytes(verified)

        # A URL added to the policy changes its byte pin and invalidates the whole policy.
        self.rules["companion_card"]["url"] = "https://example.invalid/"
        (self.root / RULES).write_text(json.dumps(self.rules), encoding="utf-8")
        self.assert_fail_closed()

    def test_empty_or_non_html_card_never_supplies_evidence(self):
        for raw in (b"", b"arbitrary text", b"<html><p>unreviewed</p></html>", b"%PDF-1.7", b"<html>\xff</html>"):
            with self.subTest(raw=raw):
                (self.root / CARD).write_bytes(raw)
                with self.serve() as port:
                    result = self.ask(port, "急救")
                    self.assertEqual(result["mode"], "tier_a_originals_only")
                    self.assertIsNone(result["locale_card"])
                    self.assertEqual(result["evidence"], [])
                    self.assertEqual(request_to(port, "/" + CARD)[0], 404)
                    self.assertEqual(self.probe.calls, [])

    def assert_redacted(self, data):
        warnings = data["index_warnings"]
        self.assertTrue(warnings)
        for warning in warnings:
            self.assertRegex(warning, r"^[a-z0-9_]+(?::[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*)?$")
            self.assertNotIn("..", warning)
            self.assertNotIn(self.root.name + "/", warning)

    def assert_fail_closed(self):
        with self.serve() as port:
            self.assertEqual(request_to(port, "/")[0], 200)
            self.assertEqual(request_to(port, "/lan/")[0], 200)
            search = self.search(port, "净水")
            ask = self.ask(port, "直流直驱与逆变器损耗")
            for data in (search, ask):
                self.assertNotRegex(json.dumps(data), r"UNREVIEWED_SENTINEL|example\.invalid")
                self.assertTrue(data["policy_unavailable"])
                self.assertEqual(data["verified_originals_count"], 0)
                self.assertEqual(data["verified_originals"], [])
                self.assert_redacted(data)
            for hit in search["results"] + ask["evidence"]:
                self.assertNotIn(hit["path"], self.trusted)
            self.assertEqual(ask["mode"], "policy_unavailable")
            self.assertEqual(ask["fallback_reason"], "tier_a_policy_unavailable")
            self.assertTrue(ask["status_notice"])
            self.assertFalse(ask["llm_available"])
            self.assertEqual(self.probe.calls, [])

    def test_missing_invalid_and_incomplete_policy_fail_closed(self):
        path = self.root / RULES
        path.unlink()
        with self.subTest(case="missing"):
            self.assert_fail_closed()
        raw = (ROOT / RULES).read_bytes()
        cases = {"extra_newline": raw + b"\n", "same_length_reformatted": raw[:-1] + b" ",
                 "empty": b"", "object": b"{}", "array": b"[]", "syntax": b'{"x":',
                 "utf8": b'{"x":"\xff"}'}
        for field in ("emergency_terms_zh", "general_terms_zh", "emergency_terms_en", "general_terms_en",
                      "approved_originals", "emergency_number_regex"):
            invalid = "[" if field == "emergency_number_regex" else []
            cases[field] = json.dumps({**self.rules, field: invalid}).encode()
        swapped = json.loads((ROOT / RULES).read_bytes())
        swapped["approved_originals"][0]["sha256"] = "0" * 64
        cases["rebound_digest"] = json.dumps(swapped).encode()
        cases["removed_terms"] = json.dumps({**self.rules, "emergency_terms_en": ["foo"]}).encode()
        cases["narrower_regex"] = json.dumps({**self.rules, "emergency_number_regex": "^120$"}).encode()
        for field in ("id", "path", "content_type", "bytes", "sha256"):
            incomplete = json.loads((ROOT / RULES).read_bytes())
            del incomplete["approved_originals"][0][field]
            cases["missing_" + field] = json.dumps(incomplete).encode()
        for name, raw in cases.items():
            with self.subTest(case=name):
                path.write_bytes(raw)
                self.assert_fail_closed()

    def advertise_pdf(self):
        # Force an admission attempt even in a clean checkout, where the fixture
        # has the expected path, size and PDF header, but cannot satisfy the digest.
        catalog = self.manuals / "catalog.json"
        data = json.loads(catalog.read_bytes())
        row = next(r for r in data["items"] if r["id"] == "cdc-132189")
        row["status"] = "available"
        catalog.write_bytes(json.dumps(data).encode())

    def test_tampered_original_or_rebound_plain_text_fails_closed(self):
        self.advertise_pdf()
        pdf = self.manuals / "originals/cdc-132189.pdf"
        valid = pdf.read_bytes()
        with self.subTest(case="wrong SHA-256, correct size and PDF header"):
            pdf.write_bytes(valid[:-1] + bytes([valid[-1] ^ 1]))
            self.assert_fail_closed()
        pdf.write_bytes(valid)
        with self.subTest(case="unapproved text"):
            catalog = self.manuals / "catalog.json"
            data = json.loads(catalog.read_bytes())
            item = next(row for row in data["items"] if row["id"] == "cdc-132189")
            item["href"] = "originals/cdc-132189.txt"
            (self.manuals / item["href"]).write_text("UNAPPROVED_SENTINEL", encoding="utf-8")
            catalog.write_text(json.dumps(data), encoding="utf-8")
            self.assert_fail_closed()

    def test_bad_catalog_and_linked_ancestors_cannot_bypass_admission(self):
        catalog = self.manuals / "catalog.json"
        valid = catalog.read_bytes()
        for raw in (b"[]", b'{"items":{}}', b'{"items":'):
            catalog.write_bytes(raw)
            with self.subTest(raw=raw), self.serve() as port:
                self.assertEqual(request_to(port, "/")[0], 200)
                result = self.search(port, "净水")
                self.assertEqual(result["verified_originals_count"], 0)
                self.assert_redacted(result)
        catalog.write_bytes(valid)
        for rel in ("core", "resources/manuals/originals", "config"):
            with self.subTest(rel=rel):
                catalog.write_bytes(valid)
                if rel == "resources/manuals/originals":
                    self.advertise_pdf()
                path = self.root / rel
                outside = self.root.parent / path.name
                path.rename(outside)
                make_junction(path, outside)
                try:
                    with self.serve() as port:
                        result = self.search(port, "净水")
                        if rel == "core":
                            self.assertIsNone(result["locale_card"])
                            self.assertEqual(request_to(port, "/" + CARD)[0], 404)
                        else:
                            self.assertEqual(result["verified_originals_count"], 0)
                            self.assert_redacted(result)
                            if rel == "config":
                                self.assertTrue(result["policy_unavailable"])
                            else:
                                # A refused junction must not reach the fake PDF's failing digest.
                                self.assertFalse(any(w.startswith("manual_hash_mismatch:")
                                                     for w in result["index_warnings"]))
                finally:
                    path.rmdir()  # Remove only our temporary junction.
                    outside.rename(path)

    def test_invalid_json_fields_invalid_utf8_and_local_request_guards(self):
        invalid = [{}, [], {"q": "x"}, {"question": None}, {"question": 1}, {"question": "\ud800"}]
        for field, values in {
            "topK": ("6", None, {}, [], 1.5, True, 0, 21),
            "useLlm": (None, 1, "true", {}),
            "llamaUrl": (False, 1, [], {}, "http://127.0.0.1:0", "http://localhost:65536",
                         "http://example.com:80", "http://127.0.0.1:80/x", "http://127.0.0.1",
                         "http://localhost:80/?q=1", "http://user@127.0.0.1:80/", "https://127.0.0.1:80"),
        }.items():
            invalid.extend({"question": "直流直驱", field: v} for v in values)
        bodies = [json.dumps(payload).encode() for payload in invalid] + [b'{"question":"a\xffb"}']
        with self.serve() as port:
            for body in bodies:
                with self.subTest(body=body):
                    status, _, response = request_to(port, "/api/ask", "POST", JSON_HEADERS, body)
                    self.assertEqual(status, 400, response[:256])
            good = json.dumps({"question": "直流直驱"}).encode()
            for headers, codes in (({"Content-Type": "text/plain"}, (400, 415)),
                                   ({**JSON_HEADERS, "Host": "external.example"}, (400, 403)),
                                   ({**JSON_HEADERS, "Origin": "http://external.example"}, (400, 403))):
                with self.subTest(headers=headers):
                    self.assertIn(request_to(port, "/api/ask", "POST", headers, good)[0], codes)
            for endpoint in (None, "http://127.0.0.1:80", "http://localhost:65535/"):
                result = self.ask(port, "直流直驱", llamaUrl=endpoint, useLlm=False)
                self.assertEqual(result["mode"], "offline_retrieval_only")
            self.assertEqual(self.probe.calls, [])
            allowed = {**JSON_HEADERS, "Origin": f"http://localhost:{port}"}
            self.assertEqual(request_to(port, "/api/ask", "POST", allowed, good)[0], 200)
            self.assertEqual(self.probe.calls, ["/health", "/v1/chat/completions"])

    def test_model_binding_lifecycle_and_prompt_budgets(self):
        other = ModelProbe()
        self.addCleanup(other.close)
        query = "直流直驱与逆变器损耗"
        for args in [(), ("--lan-readonly", "--lan-host", "127.0.0.1")]:
            with self.subTest(args=args):
                proc, port, _ = start_server(self.root, *args)
                try:
                    def configure(url, ctx, model_id, generation, stale=None):
                        command = {"event": "model", "id": os.urandom(16).hex(), "url": url, "ctx": ctx,
                                   "model_id": model_id, "generation": generation}
                        proc.stdin.write(json.dumps(command) + "\n")
                        proc.stdin.flush()
                        reply = queue.Queue()
                        threading.Thread(target=lambda: reply.put(proc.stdout.readline()), daemon=True).start()
                        event = "model-stale" if stale else "model-bound" if url else "model-unbound"
                        expected_id, version, context = stale or (model_id, generation, ctx)
                        self.assertEqual(json.loads(reply.get(timeout=5)), {
                            "event": event, "id": command["id"], "model_id": expected_id, "generation": version,
                        })
                        caps = json.loads(request_to(port, "/api/capabilities")[2])
                        self.assertEqual((caps["model_id"], caps["generation"]), (expected_id, version))
                        self.assertEqual(caps["effective_ctx"], context)
                        self.assertEqual(caps["chat_bound"], expected_id is not None)
                        return caps

                    self.probe.calls.clear()
                    other.calls.clear()
                    self.assertEqual(self.ask(port, query, llamaUrl=other.url)["fallback_reason"], "llama_unconfigured")
                    caps = configure(self.probe.url + "/", 2048, "first", 1)
                    short = self.ask(port, query, llamaUrl=other.url)
                    self.assertEqual(short["mode"], "rag_llm")
                    self.assertEqual((short["model_id"], short["generation"]), ("first", 1))
                    self.assertEqual(short["effective_ctx"], 2048)
                    self.assertEqual(short["max_tokens"], caps["max_tokens"])
                    self.assertLessEqual(short["max_tokens"], 320)
                    self.assertEqual(other.calls, [])
                    self.assertEqual(self.probe.calls, ["/health", "/v1/chat/completions"])
                    version = 2**32 + 2
                    caps = configure(other.url, 16384, "second", version)
                    live = ("second", version, 16384)
                    configure(self.probe.url, 2048, "first", 1, stale=live)
                    configure(None, 4096, None, version - 1, stale=live)
                    configure(self.probe.url, 4096, "conflicting", version, stale=live)
                    large = self.ask(port, query, llamaUrl=self.probe.url)
                    self.assertEqual((large["model_id"], large["generation"]), ("second", version))
                    self.assertEqual(large["effective_ctx"], 16384)
                    self.assertEqual(large["max_tokens"], caps["max_tokens"])
                    self.assertLessEqual(large["max_tokens"], 700)
                    self.assertGreater(large["max_tokens"], short["max_tokens"])
                    lengths = []
                    for probe, response in ((self.probe, short), (other, large)):
                        payload = probe.prompts[-1]
                        self.assertEqual(payload["max_tokens"], response["max_tokens"])
                        text = "".join(m["content"] for m in payload["messages"])
                        self.assertIn(query, text)
                        lengths.append(len(text.encode()))
                        self.assertLessEqual(lengths[-1] + payload["max_tokens"] + 256, response["effective_ctx"])
                    self.assertGreater(lengths[1], lengths[0])
                    configure(None, 4096, None, version + 1)
                    configure(other.url, 16384, "second", version, stale=(None, version + 1, 4096))
                    offline = self.ask(port, query, llamaUrl=other.url)
                    self.assertEqual(offline["fallback_reason"], "llama_unconfigured")
                    self.assertEqual((offline["model_id"], offline["generation"]), (None, version + 1))
                    for probe in (self.probe, other):
                        self.assertEqual(probe.calls, ["/health", "/v1/chat/completions"])

                    # Even reusing the same port and context must cancel a retired model.
                    configure(self.probe.url, 4096, "old-model", version + 2)
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        count = len(self.probe.prompts)
                        self.probe.release.clear()
                        try:
                            pending = pool.submit(self.ask, port, query)
                            with self.probe.waiting:
                                self.assertTrue(self.probe.waiting.wait_for(
                                    lambda: len(self.probe.prompts) > count, timeout=15))
                            configure(self.probe.url, 4096, "old-model", version + 2)
                            configure(None, 4096, None, version + 1, stale=("old-model", version + 2, 4096))
                            self.assertFalse(pending.done())
                            configure(self.probe.url, 4096, "new-model", version + 3)
                            changed = pending.result(timeout=5)
                            self.assertEqual(changed["fallback_reason"], "model_changed")
                            self.assertFalse(changed["llm_available"])
                            self.assertNotEqual(changed["answer"], "grounded")
                            self.assertEqual((changed["model_id"], changed["generation"]), ("old-model", version + 2))
                        finally:
                            self.probe.release.set()
                    current = self.ask(port, query)
                    self.assertEqual((current["mode"], current["model_id"], current["generation"]),
                                     ("rag_llm", "new-model", version + 3))
                finally:
                    self.assertEqual(stop_server(proc), 0)

    def test_model_binding_rejects_invalid_frames(self):
        base = {"event": "model", "id": os.urandom(16).hex(), "url": self.probe.url,
                "ctx": 4096, "model_id": "test-model", "generation": 11}
        for changes in ({"model_id": None}, {"model_id": "C:/private/model"}, {"url": None},
                        {"generation": -1}, {"generation": 1.5}, {"generation": 2**63}, {"ctx": 0}):
            with self.subTest(changes=changes):
                proc, port, _ = start_server(self.root, "--reader-only", "--llama-url", self.probe.url,
                                             "--model-id", "initial", "--generation", "10")
                try:
                    caps = json.loads(request_to(port, "/api/capabilities")[2])
                    self.assertEqual((caps["model_id"], caps["generation"]), ("initial", 10))
                    proc.stdin.write(json.dumps({**base, **changes}) + "\n")
                    proc.stdin.flush()
                    self.assertEqual(proc.wait(timeout=10), 0)
                finally:
                    self.assertEqual(stop_server(proc), 0)
        self.assertFalse(self.probe.calls)

    def test_ctx_cli_manifest_and_small_prompt_fallback(self):
        for ctx, limit in ((2048, 320), (4096, 512), (16384, 700)):
            with running_server(self.root, "--chat", self.probe.url, "--ctx", str(ctx)) as port:
                response = self.ask(port, "直流直驱")
                self.assertEqual((response["effective_ctx"], response["max_tokens"]), (ctx, limit))
                self.assertEqual(self.probe.prompts[-1]["max_tokens"], limit)
                if ctx == 2048:
                    self.probe.calls.clear()
                    response = self.ask(port, "直流直驱" * 400)
                    self.assertEqual(response["fallback_reason"], "context_too_small")
                    self.assertFalse(self.probe.calls)
        manifest = self.root / "release-manifest.json"
        manifest.write_text('{"runtime_config":{"default_ctx_size":8192}}')
        for options, expected in (([], 8192), (["--ctx", "512"], 512)):
            with running_server(self.root, *options) as port:
                self.assertEqual(json.loads(request_to(port, "/api/capabilities")[2])["effective_ctx"], expected)

    def test_capabilities_and_home_optional_packages(self):
        def caps(port):
            status, headers, body = request_to(port, "/api/capabilities")
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            info = json.loads(body)
            self.assertIsNone(info["model_id"])
            self.assertEqual(info["generation"], 0)
            self.assertTrue(all(type(v) in (bool, int) for key, v in info.items() if key != "model_id"))
            self.assertFalse(info["chat_bound"])
            self.assertEqual(info["manuals"], 9 if self.has_originals else 0)
            return info

        with running_server(self.root) as port:
            initial = caps(port)
            self.assertFalse(initial["transcription"] or initial["region_map"] or initial["reader_only"])
            self.assertEqual(request_to(port, "/api/capabilities", "POST")[0], 405)
            cli = self.root / "runtimes/windows-x64-whisper/whisper-cli.exe"
            cli.parent.mkdir(parents=True)
            cli.write_bytes(b"MZ")
            self.assertFalse(caps(port)["transcription"])
            model = self.root / "models/ggml-small.bin"
            model.parent.mkdir()
            model.write_bytes(b"ggml")
            maps = self.root / "resources/maps"
            maps.mkdir()
            pointer = maps / "region-manifest.json"
            if __package__:
                from .test_v03_maps_rag import _load_region_module
            else:
                from test_v03_maps_rag import _load_region_module
            mod = _load_region_module()
            args = mod.build_parser().parse_args(["--region", "beijing", "--pmtiles-url", str(self.root / "local.pmtiles")])
            _, region = mod.resolve_region_spec(args)
            batch = "test-batch"
            manifest = mod.build_region_manifest(region, args, 12, {}, poi_count=1, batch_id=batch)
            (maps / "batches" / batch).mkdir(parents=True)
            lng, lat = manifest["center"]
            poi = {"crs": "WGS-84", "region_id": manifest["region_id"], "batch_id": batch,
                   "count": 1, "items": [{"name": "StationA", "lng": lng, "lat": lat}]}
            files = {"archive": ("archive", b"PMTiles"), "boundary": ("boundary_file", b"{}"),
                     "poi_index": ("poi_index", json.dumps(poi).encode())}
            manifest["delivery_unit"] = {
                key: {"file": manifest[field], "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(),
                      "region_id": manifest["region_id"], "batch_id": batch}
                for key, (field, content) in files.items()
            }
            manifest["delivery_unit"]["poi_index"]["count"] = poi["count"]
            pointer.write_bytes(json.dumps(manifest).encode())
            for field, content in files.values():
                self.assertFalse(caps(port)["region_map"])
                (maps / manifest[field]).write_bytes(content)
            receipt = self.root / "build-records/map-receipt.json"
            receipt.parent.mkdir()
            receipt.write_bytes(json.dumps({"manifest": pointer.name,
                                             "sha256": hashlib.sha256(pointer.read_bytes()).hexdigest()}).encode())
            write_test_inventory(self.root)
            installed = caps(port)
            self.assertTrue(installed["transcription"] and installed["region_map"])
            self._assert_poi_capability(maps, manifest, poi, lambda: caps(port)["region_map"])
            saved = pointer.read_bytes()
            no_crs = dict(manifest)
            del no_crs["crs"]
            bad_meta = {**manifest["delivery_unit"]["archive"], "sha256": "fake"}
            first = manifest["presets"][0]
            invalid = [
                {"archive": manifest["archive"]}, no_crs,
                *({**manifest, "batch_id": bad} for bad in [None, "", " ", 1, False, "other"]),
                *({**manifest, **patch} for patch in (
                    {"archive": "../test.pmtiles"}, {"poi_index": "C:/poi.json"}, {"poi_count": True},
                    {"crs": "GCJ-02"}, {"bbox": [0, 0, 0, 1]}, {"bbox": [-180, -90, 180, 90]},
                    {"bbox": [False, 0, 180, 65]}, {"center": [0, 0]}, {"center": ["117", 40]},
                    {"zooms": [12, 5]}, {"zooms": [0, 5.5]}, {"default_zoom": 25},
                    {"zoom": False}, {"minzoom": 12, "maxzoom": 7}, {"snapshot_date": "2026-02-29"},
                    {"dry_run": True}, {"name": "\ufeff"}, {"presets": []}, {"presets": [first, first]},
                    {"presets": [{**first, "center": [0, 0]}]}, {"presets": [{**first, "aliases": [""]}]},
                    {"delivery_unit": {**manifest["delivery_unit"], "archive": bad_meta}},
                    {"delivery_unit": {}}, {"boundary_file": None},
                )),
            ]
            for candidate in invalid:
                pointer.write_bytes(json.dumps(candidate).encode())
                self.assertFalse(caps(port)["region_map"], candidate)
            pointer.write_bytes(saved)
            for field, content in files.values():
                target = maps / manifest[field]
                target.write_bytes(b"")
                self.assertFalse(caps(port)["region_map"], field)
                target.write_bytes(content + b"x")
                self.assertFalse(caps(port)["region_map"], field)
                target.write_bytes(content)
            self.assertTrue(caps(port)["region_map"])
            # Compare the native metadata decisions with the real map page, not a second JS stub.
            script = (ROOT / "package/resources/maps/map-ui.js").read_text(encoding="utf8")
            probe = script[script.index("const nonempty ="):script.index("const localRequest =")]
            probe += "\nconsole.log(JSON.stringify(JSON.parse(require('fs').readFileSync(0,'utf8')).map(isValidRegionManifest)));"
            result = subprocess.run(["node", "-e", probe], input=json.dumps([manifest, *invalid]),
                                    encoding="utf8", capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), [True] + [False] * len(invalid))
        with running_server(self.root, "--lan-readonly", "--lan-host", "127.0.0.1") as port:
            self.assertTrue(caps(port)["reader_only"])

        home = (ROOT / "package/resources").joinpath("vendor/ke-home.js").read_text(encoding="utf-8")
        harness = r"""
const vm = require("node:vm"), assert = require("node:assert/strict");
async function verify(caps) {
  const nodes = {};
  function get(id) {
    return nodes[id] ??= {href:"default", hidden:false, removeAttribute(k) {delete this[k];}};
  }
  const context = vm.createContext({
    URL, URLSearchParams, console, document: {getElementById:get, querySelectorAll:()=>[]},
    location:{protocol:"http:",href:"http://127.0.0.1/",search:""},
    fetch: async url => ({ok:true, json:async()=>url==="/api/capabilities" ? caps : {items:[]}})
  });
  vm.runInContext(source, context);
  await context.loadCapabilities();
  for (const [id, key] of [["speech","transcription"], ["map","region_map"]]) {
    const link = get(id+"-link");
    assert.equal(link.hidden, !caps[key]);
    if (!caps[key]) {
      assert.equal(link.href, undefined);
      assert.match(get(id+"-status").textContent, /本盘未包含/);
    }
  }
}
Promise.all(states.map(verify)).catch(e => {console.error(e); process.exitCode=1;});
"""
        result = subprocess.run(["node", "-"], input="const source=" + json.dumps(home) + ",states=" +
                                json.dumps([initial, installed]) + ";\n" + harness,
                                encoding="utf-8", capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def _assert_poi_capability(self, maps, manifest, poi, available):
        pointer = maps / "region-manifest.json"
        index = maps / manifest["poi_index"]
        original, raw = pointer.read_bytes(), index.read_bytes()
        unit = manifest["delivery_unit"]

        # The new name is still valid, only the digest can detect this one-byte change.
        changed = raw.replace(b"StationA", b"StationB")
        self.assertEqual(sum(x != y for x, y in zip(raw, changed)), 1)
        index.write_bytes(changed)
        self.assertFalse(available())

        def publish(content):
            index.write_bytes(content)
            meta = {**unit["poi_index"], "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
            pointer.write_bytes(json.dumps({**manifest, "delivery_unit": {**unit, "poi_index": meta}}).encode())

        # Re-sign each malformed file so rejection cannot rely on length or digest.
        invalid = [
            b"{}", raw[:-1], b'{"count":1,' + raw[1:], b'{"bad":"\xff",' + raw[1:],
            b'{"deep":' + b"[" * 32 + b"]" * 32 + b"," + raw[1:],
            *(json.dumps({**poi, **patch}).encode() for patch in (
                {"crs": "GCJ-02"}, {"region_id": "other"}, {"batch_id": "other"},
                {"count": True}, {"count": 0}, {"items": None}, {"items": []},
            )),
        ]
        for content in invalid:
            with self.subTest(index=content):
                publish(content)
                self.assertFalse(available())

        point = poi["items"][0]
        shelter = {"category": "emergency_shelter"}
        verified = {"status": "verified", "authority": "test", "record_id": "A", "verified_date": "2024-02-29"}
        tank = {"osm_tags": {"emergency": "other; WATER_TANK "}}
        valid = [point, {**point, "lng": manifest["bbox"][0], "lat": manifest["bbox"][3]},
                 {**point, **shelter, "verification": verified},
                 {**point, **tank, "category": "fire_water_tank"}]
        invalid = [{**point, **patch} for patch in (
            {"name": "\ufeff"}, {"aliases": [" "]}, {"note": 1}, {"zoom": 25}, {"coord_precision": ""},
            {"lng": 0}, {"lat": False}, {"category": None}, {"category_label": ""}, tank, shelter,
            *({**shelter, "verification": {**verified, **bad}} for bad in (
                {"authority": " PeNdIng "}, {"record_id": "未知"}, {"verified_date": "2025-02-29"},
            )),
        )]
        items = valid + invalid
        expected = [True] * len(valid) + [False] * len(invalid)
        for item, decision in zip(items, expected):
            with self.subTest(item=item):
                publish(json.dumps({**poi, "items": [item]}).encode())
                self.assertEqual(available(), decision)

        script = (ROOT / "package/resources/maps/map-ui.js").read_text(encoding="utf8")
        probe = script[script.index("const nonempty ="):script.index("function isSafeLocalFile")]
        probe += script[script.index("function validPoi("):script.index("async function loadPoiIndex")]
        probe += "const [items,bbox]=JSON.parse(require('fs').readFileSync(0,'utf8'));" \
                 "console.log(JSON.stringify(items.map(item=>validPoi(item,bbox))));"
        result = subprocess.run(["node", "-e", probe], input=json.dumps([items, manifest["bbox"]]),
                                encoding="utf8", capture_output=True, check=True, timeout=15)
        self.assertEqual(json.loads(result.stdout), expected)

        missing = {**manifest, "poi_index": None, "poi_count": 0,
                   "delivery_unit": {k: v for k, v in unit.items() if k != "poi_index"}}
        pointer.write_bytes(json.dumps(missing).encode())
        self.assertTrue(available())
        flat = {**manifest, "archive": "local.pmtiles", "poi_index": "poi-index.json"}
        del flat["delivery_unit"], flat["boundary_file"]
        pointer.write_bytes(json.dumps(flat).encode())
        (maps / flat["archive"]).write_bytes(b"PMTiles")
        (maps / flat["poi_index"]).write_bytes(b"{}")
        self.assertFalse(available())
        (maps / flat["poi_index"]).write_bytes(raw)
        self.assertFalse(available())  # No receipt, even though the JSON is structurally valid.
        index.write_bytes(raw)
        pointer.write_bytes(original)

    def test_ask_saturation_preserves_static_and_search_then_recovers(self):
        probe = self.probe
        probe.release.clear()
        query = "直流直驱与逆变器损耗"
        payload = json.dumps({"question": query}).encode()
        with self.serve() as port, ThreadPoolExecutor(max_workers=12) as pool:
            jobs = [pool.submit(self.ask, port, query, source=ip)
                    for ip in ("127.0.0.1", "127.0.0.2") for _ in range(2)]
            try:
                with probe.waiting:
                    self.assertTrue(probe.waiting.wait_for(lambda: len(probe.prompts) == 4, timeout=30))
                headers = {**JSON_HEADERS, "X-Forwarded-For": "192.0.2.77"}
                status, hdr, body = request_to(port, "/api/ask", "POST", headers, payload)
                self.assertEqual(status, 429)
                self.assertEqual(json.loads(body)["code"], "source_limit")
                self.assertEqual(hdr["Retry-After"], "1")

                # Six independent sources contend for just two waiting slots.
                def overflow(n):
                    return request_to(port, "/api/ask", "POST", headers, payload, source=f"127.0.0.{n}")

                overflow_jobs = [pool.submit(overflow, n) for n in range(3, 9)]
                codes = []
                for job in overflow_jobs:
                    status, hdr, body = job.result()
                    self.assertEqual(status, 429)
                    self.assertEqual(hdr["Retry-After"], "1")
                    codes.append(json.loads(body)["code"])
                self.assertEqual(codes.count("queue_timeout"), 2)
                self.assertEqual(codes.count("queue_full"), 4)
                self.assertEqual(request_to(port, "/")[0], 200)
                self.assertTrue(self.search(port, query)["results"])
                self.assertEqual(probe.calls.count("/health"), 4)
                self.assertEqual(probe.calls.count("/v1/chat/completions"), 4)
            finally:
                probe.release.set()
            for job in jobs:
                self.assertEqual(job.result()["mode"], "rag_llm")
            self.assertEqual(self.ask(port, query)["mode"], "rag_llm")

    def test_ip_rate_windows_are_independent_and_recover(self):
        with self.serve() as port:
            paths = [("/api/lan-info", "GET", None), ("/api/search?q=abc", "GET", None),
                     ("/api/ask", "POST", b'{"question":"abc","useLlm":false}')]
            for path, method, payload in paths:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                try:
                    for i in range(150):
                        headers = {**JSON_HEADERS, "X-Forwarded-For": f"192.0.2.{i}"}
                        conn.request(method, path, payload, headers)
                        resp = conn.getresponse()
                        body = resp.read()
                        if resp.status == 429:
                            self.assertEqual(json.loads(body)["code"], "rate_limit")
                            self.assertEqual(resp.getheader("Retry-After"), "1")
                            break
                        self.assertEqual(resp.status, 200, body[:128])
                    else:
                        self.fail(path + " was never rate limited")
                finally:
                    conn.close()
                self.assertEqual(request_to(port, path, method, JSON_HEADERS, payload, source="127.0.0.2")[0], 200)
            time.sleep(1.1)
            for path, method, payload in paths:
                self.assertEqual(request_to(port, path, method, JSON_HEADERS, payload)[0], 200)
            self.assertFalse(self.probe.calls)

    def test_malformed_and_oversized_model_responses_retain_evidence_and_never_redirect(self):
        probe = self.probe
        health, completion = probe.health, probe.completion
        query = "直流直驱与逆变器损耗"
        with self.serve() as port:
            expected = self.ask(port, query, useLlm=False)["evidence"]
            self.assertTrue(expected)
            for field, body in (
                ("completion", br'{"choices":[{"message":{"content":"\uD800"}}]}'),
                ("completion", b'{"choices":[{"message":{"content":"\xff"}}]}'),
                ("completion", b'{"choices":[{"message":[]}] }'),
                ("completion", completion + b" " * (1024 * 1024)),
                ("health", health + b" " * (64 * 1024)),
                ("health", b'{"status":"\xff"}'),
            ):
                with self.subTest(field=field, size=len(body)):
                    probe.calls.clear()
                    probe.health, probe.completion = health, completion
                    setattr(probe, field, body)
                    data = self.ask(port, query)
                    self.assertEqual(data["mode"], "invalid_model_response")
                    self.assertEqual(data["fallback_reason"], "invalid_model_response")
                    self.assertFalse(data["llm_available"])
                    self.assertEqual(data["evidence"], expected)
                    calls = ["/health"] if field == "health" else ["/health", "/v1/chat/completions"]
                    self.assertEqual(probe.calls, calls)
            probe.health, probe.completion = health, completion
            for target in ("/health", "/v1/chat/completions"):
                probe.redirect = target
                probe.calls.clear()
                data = self.ask(port, query)
                self.assertFalse(data["llm_available"])
                self.assertEqual(data["evidence"], expected)
                self.assertEqual(probe.calls, ["/health"] if target == "/health" else ["/health", target])


class SourceTests(unittest.TestCase):
    def test_nine_originals_match_reviewed_catalog_and_byte_locks(self):
        manuals = ROOT / "package" / MANUALS
        rules = json.loads((ROOT / RULES).read_bytes())
        approved = rules["approved_originals"]
        # Independent pin over all nine IDs, paths, byte counts and digests.
        pins = "".join(f"{r['id']}:{r['path']}:{r['bytes']}:{r['sha256']}\n" for r in approved)
        self.assertEqual(hashlib.sha256(pins.encode()).hexdigest(),
                         "c8ceceb2c66be6efe08e4f3a5c6a7ba18dccf3c4922e71ecf7a4b610fd66d89f")
        archive = manuals.is_dir()
        if not archive:
            tmp = tempfile.TemporaryDirectory(prefix="ke-manuals-")
            self.addCleanup(tmp.cleanup)
            manuals = Path(tmp.name) / MANUALS
            write_pending_manuals(manuals, approved)
        catalog = json.loads((manuals / "catalog.json").read_bytes())
        expected_status = "available" if archive else "reference_pending"
        entries = {item["id"]: item for item in catalog["items"] if item["status"] == expected_status}
        self.assertEqual(len(approved), 9)
        self.assertEqual({r["id"] for r in approved}, {
            "cdc-132189", "cdc-104068", "cdc-140835", "cdc-158986", "moenv-14042",
            "nema-evacuate", "nema-supplies", "government-flood-drought-plan-2022",
            "prc-emergency-response-law-2024",
        })
        self.assertEqual(rules["companion_card"]["path"], CARD)
        for rule in approved:
            key = rule["id"]
            with self.subTest(key=key):
                ext, mime = ("pdf", "application/pdf") if key.startswith("cdc-") else ("html", "text/html")
                self.assertEqual(rule["content_type"], mime)
                self.assertEqual(rule["path"], f"originals/{key}.{ext}")
                self.assertEqual(entries[key]["href"], rule["path"])
                data = (manuals / rule["path"]).read_bytes()
                self.assertEqual(rule["bytes"], len(data))
                self.assertEqual(rule["sha256"], entries[key]["sha256"])
                if archive:
                    self.assertEqual(rule["sha256"], hashlib.sha256(data).hexdigest())
                else:
                    self.assertNotEqual(rule["sha256"], hashlib.sha256(data).hexdigest())

    def _run_sdk_probe(self, source, main, *, aspnet=False, min_sdk=8, args=(), roslyn=False):
        # Compile production code with a tiny test Main. No test-only service endpoint.
        root = os.environ.get("DOTNET_ROOT")
        exe = "dotnet.exe" if os.name == "nt" else "dotnet"
        candidates = [Path(root) / exe] if root else []
        system_dotnet = shutil.which("dotnet")
        if system_dotnet:
            candidates.append(Path(system_dotnet))
        candidates.append(STAGING_ROOT / "dotnet" / exe)
        STAGING.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ke-probe-", dir=STAGING) as folder:
            work = Path(folder)
            for dotnet in dict.fromkeys(candidates):
                if not dotnet.is_file():
                    continue
                sdks = subprocess.check_output([dotnet, "--list-sdks"], cwd=work, text=True)
                versions = [int(v) for v in re.findall(r"^(\d+)\.", sdks, re.M) if int(v) >= min_sdk]
                if versions:
                    break
            else:
                self.skipTest(f"{source} unit test requires .NET SDK {min_sdk} or later")
            for name in (source,) if isinstance(source, str) else source:
                shutil.copyfile(ROOT / "src/KeWeb" / name, work / Path(name).name)
            framework = '<ItemGroup><FrameworkReference Include="Microsoft.AspNetCore.App" /></ItemGroup>' if aspnet else ""
            if roslyn:
                framework += """<ItemGroup>
    <Reference Include="Microsoft.CodeAnalysis" HintPath="$(MSBuildToolsPath)/Roslyn/bincore/Microsoft.CodeAnalysis.dll" />
    <Reference Include="Microsoft.CodeAnalysis.CSharp" HintPath="$(MSBuildToolsPath)/Roslyn/bincore/Microsoft.CodeAnalysis.CSharp.dll" />
  </ItemGroup>"""
            (work / "offline.config").write_text(
                "<configuration><packageSources><clear/></packageSources></configuration>", encoding="utf-8")
            (work / "Probe.csproj").write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFramework>net{max(versions)}.0</TargetFramework>
    <RestoreConfigFile>$(MSBuildProjectDirectory)/offline.config</RestoreConfigFile>
    <NuGetAudit>false</NuGetAudit>
    <OutputType>Exe</OutputType>
    <ImplicitUsings>enable</ImplicitUsings>
    <Nullable>enable</Nullable>
  </PropertyGroup>
  {framework}
</Project>""", encoding="utf-8")
            (work / "Program.cs").write_text(main, encoding="utf-8")
            result = subprocess.run([dotnet, "run", "--disable-build-servers", "--project", "Probe.csproj", "--", *args],
                                    cwd=work, capture_output=True, encoding="utf-8", errors="replace", timeout=180)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return result.stdout

    @unittest.skipUnless(EXECUTABLE.is_file(), "Requires the published KeWeb assembly")
    def test_workspace_api_version_and_run_binding(self):
        result = self._run_sdk_probe(
            (), (ROOT / "tests/WorkspaceApiTests.cs").read_text(encoding="utf-8"),
            aspnet=True, min_sdk=10, args=(EXECUTABLE.with_suffix(".dll"),))
        self.assertIn("workspace API passed", result)

    @unittest.skipUnless(EXECUTABLE.is_file(), "Requires the published KeWeb assembly")
    def test_published_regex_limits_and_rule_bytes(self):
        result = self._run_sdk_probe(
            (), (ROOT / "tests/RegexTimeoutTests.cs").read_text(encoding="utf-8"),
            aspnet=True, min_sdk=10, roslyn=True, args=(EXECUTABLE.with_suffix(".dll"), ROOT / "src/KeWeb"))
        self.assertIn("infinite=0", result)
        self.assertIn("unbounded=0", result)

    def test_checkpoint_wal_rollback_and_net_bytes(self):
        result = self._run_sdk_probe(
            ("Coding/WorkspaceSandbox.cs", "Coding/CheckpointManager.cs", "Coding/CodingTools.cs"),
            (ROOT / "tests/CheckpointRecoveryTests.cs").read_text(encoding="utf-8"), min_sdk=10)
        self.assertIn("checkpoint recovery passed", result)

    def test_coding_tools_and_checkpoint_keep_the_captured_workspace(self):
        result = self._run_sdk_probe(("Coding/WorkspaceSandbox.cs", "Coding/CheckpointManager.cs",
                                      "Coding/CodingTools.cs"), """
using KnowledgeEmber.Coding;
var selector = new WorkspaceSandbox(Directory.GetCurrentDirectory());
string a = selector.SelectWorkspace("A");
var frozen = selector.Capture();
var checkpoints = new CheckpointManager(frozen);
var turn = checkpoints.BeginTurn("test");
// Deliberately bypass the HTTP 409 guard between capture and tool dispatch.
string b = selector.SelectWorkspace("B");
try {
    new CodingTools(selector.Capture()).WriteFile("note.txt", "wrong root", turn);
    throw new Exception("mixed checkpoint accepted");
} catch (InvalidOperationException) { }
var tools = new CodingTools(frozen);
if (!tools.WriteFile("note.txt", "changed", turn).Ok) throw new Exception("write failed");
var cp = turn.Commit() ?? throw new Exception("no checkpoint");
if (selector.ActiveWorkspace != b || frozen.WorkspaceRoot != a ||
    frozen.WorkspaceId != "A" || selector.Capture().WorkspaceId != "B" ||
    selector.WorkspaceVersion <= frozen.WorkspaceVersion ||
    File.ReadAllText(Path.Combine(a, "note.txt")) != "changed" ||
    !File.Exists(Path.Combine(a, ".ke-harness", "checkpoints", cp.Id, "checkpoint.json")) ||
    Directory.EnumerateFileSystemEntries(b).Any()) throw new Exception("mixed workspaces");
checkpoints.RestoreCheckpoint(cp.Id);
if (File.Exists(Path.Combine(a, "note.txt"))) throw new Exception("restore targeted B");
Console.WriteLine("frozen workspace");
""", min_sdk=10)
        self.assertIn("frozen workspace", result)

    def test_mapped_ipv4_shares_request_quota(self):
        result = self._run_sdk_probe("RequestGate.cs", """
global using Microsoft.AspNetCore.Http;
using System.Net;
using KnowledgeEmber.Web;
static DefaultHttpContext Context(string ip) {
    var c = new DefaultHttpContext();
    c.Connection.RemoteIpAddress = IPAddress.Parse(ip);
    c.Response.Body = new MemoryStream();
    return c;
}
foreach (var pair in new[] { ("127.0.0.1", "::ffff:127.0.0.1"), ("::ffff:127.0.0.1", "127.0.0.1") }) {
    var gate = new RequestGate(2, 0, 1, 10);
    await gate.RunAsync(Context(pair.Item1), async _ => {
        var mapped = Context(pair.Item2);
        await gate.RunAsync(mapped, _ => throw new Exception("same source got two slots"));
        mapped.Response.Body.Position = 0;
        string error = await new StreamReader(mapped.Response.Body).ReadToEndAsync();
        if (mapped.Response.StatusCode != 429 || !error.Contains("source_limit")) throw new Exception(error);
        bool ran = false;
        await gate.RunAsync(Context("127.0.0.3"), _ => { ran = true; return Task.CompletedTask; });
        if (!ran) throw new Exception("independent source blocked");
    });
}
Console.WriteLine("shared quota");
""", aspnet=True)
        self.assertIn("shared quota", result)

    def test_qr_n3_and_utf8_capacity_without_network(self):
        result = self._run_sdk_probe("QrCodeSvg.cs", """
using KnowledgeEmber.Web;
var qr = QrCodeSvg.EncodeMatrixWithDiagnostics("http://192.168.1.10:8080/ask/");
Console.WriteLine($"mask={qr.Mask} penalty={qr.Penalty}");
string exact = new string('中', 71);
QrCodeSvg.EncodeMatrix(exact);
try { QrCodeSvg.EncodeMatrix(exact + "a"); return 1; }
catch (ArgumentException) { return 0; }
""")
        self.assertIn("mask=2 penalty=528", result)

    @unittest.skipUnless(shutil.which("node"), "Home page regression requires Node.js")
    def test_home_chat_parameter_validation(self):
        source = (ROOT / "package/resources/vendor/ke-home.js").read_text(encoding="utf-8")
        html = (ROOT / "package/resources/index.html").read_text(encoding="utf-8")
        self.assertRegex(html, r"WikiMed[^。]*百科背景阅读（源自维基百科，非权威机构临床原件）")
        harness = r"""
const vm = require("node:vm"), assert = require("node:assert/strict");
function run(input, expected) {
  const stored = new Map(), chat = {}, ask = {};
  vm.runInNewContext(source, {
    URL, URLSearchParams, location: {protocol:"file:", search:"?chat="+encodeURIComponent(input)},
    document: {getElementById: id => id === "chat-link" ? chat : null, querySelectorAll: () => [ask]},
    sessionStorage: {
      getItem: k => stored.get(k), setItem: (k, v) => stored.set(k,v), removeItem: k => stored.delete(k)
    }
  }, {timeout:1000});
  if (expected) {
    const normalized = new URL(input.replace("localhost", "127.0.0.1")).href;
    assert.equal(new URL(chat.href).href, normalized);
    assert.equal(new URL(stored.get("ke-chat")).href, normalized);
    assert.equal(new URL(ask.href, "http://localhost").pathname, "/ask/");
    const forwarded = new URL(ask.href, "http://localhost").searchParams.get("chat");
    assert.equal(new URL(forwarded).href, normalized);
    if (input.endsWith(":80")) assert.match(forwarded, /:80\/?$/);
  } else {
    assert.equal(stored.has("ke-chat"), false, input);
    assert.equal(chat.href, undefined, input);
    assert.equal(ask.href, undefined, input);
  }
}
for (const good of ["http://127.0.0.1:80", "http://localhost:65535/", "http://127.0.0.2:1"]) run(good, true);
for (const bad of ["http://127.0.0.1:0/", "http://localhost:65536", "http://127.0.0.1:8000/models",
                   "http://example.com:80/", "https://127.0.0.1:80/", "http://u:p@localhost:80",
                   "http://127.0.0.1:80/?q=x", "http://127.0.0.1:80/#x", "http://127.0.0.999:80"]) run(bad, false);
"""
        result = subprocess.run(["node", "-"], input="const source = " + json.dumps(source) + ";\n" + harness,
                                capture_output=True, encoding="utf-8", timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)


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
