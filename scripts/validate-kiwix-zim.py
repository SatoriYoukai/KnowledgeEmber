"""Validate the verified ZIM through the independently built Kiwix 3.8.2 runtime."""

import argparse
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


PROJECT = Path(__file__).resolve().parents[1]
WORK = PROJECT / ".ke"
RUNTIME = WORK / "assets-derived/kiwix-ucrt64/runtimes/windows-x64-kiwix"
ZIM = WORK / "assets/704b43f43d2e8026990cc5577cf7571c25ab2ca5d4e4f2624a182b5f0fe57c10.asset"
RELEASE_ZIM = "resources/wiki/wikipedia_zh_all_maxi_2026-08.zim"
RELEASE_RUNTIME = "runtimes/windows-x64-kiwix"
ZIM_BYTES = 26_601_056_121
records = []


class LoopbackRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        target = urllib.parse.urlsplit(new_url)
        if target.scheme != "http" or target.hostname != "127.0.0.1" or target.port != port:
            raise ValueError("Redirect left the owned loopback endpoint")
        return super().redirect_request(request, response, code, message, headers, new_url)


opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), LoopbackRedirect())


class ContentHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images = []
        self.search_links = []
        self.article_text = []
        self.article_depth = 0
        self.results_depth = 0
        self.ignored_depth = 0

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        if tag == "div":
            if self.article_depth:
                self.article_depth += 1
            elif attributes.get("id") == "mw-content-text":
                self.article_depth = 1
            if self.results_depth:
                self.results_depth += 1
            elif "results" in attributes.get("class", "").split():
                self.results_depth = 1
        if tag in {"script", "style", "title", "nav", "noscript"}:
            self.ignored_depth += 1
        if tag == "img" and self.article_depth and attributes.get("src"):
            self.images.append(attributes["src"])
        if tag == "a" and self.results_depth and attributes.get("href"):
            self.search_links.append(attributes["href"])

    def handle_endtag(self, tag):
        if tag == "div":
            self.article_depth = max(0, self.article_depth - 1)
            self.results_depth = max(0, self.results_depth - 1)
        if tag in {"script", "style", "title", "nav", "noscript"}:
            self.ignored_depth = max(0, self.ignored_depth - 1)

    def handle_data(self, text):
        if self.article_depth and not self.ignored_depth:
            self.article_text.append(text)


def fetch(path, cap=1024 * 1024):
    started = time.monotonic()
    result = {"path": path, "body_cap": cap, "body_bytes_read": 0, "bounded_complete": False}
    records.append(result)
    body = b""
    try:
        request = urllib.request.Request(base + path, headers={"Accept-Encoding": "identity"})
        try:
            response = opener.open(request, timeout=20)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            content_length = response.headers.get("Content-Length")
            expected_bytes = int(content_length) if content_length is not None else None
            result.update(status=response.status, content_type=response.headers.get("Content-Type"),
                          final_url=response.geturl(), content_length=expected_bytes)
            if expected_bytes is not None and expected_bytes > cap:
                raise ValueError("The response length exceeds the bounded cap")
            body = response.read(cap + 1)
            result["bounded_complete"] = len(body) <= cap and (expected_bytes is None or len(body) == expected_bytes)
            if not result["bounded_complete"]:
                raise ValueError("The response is oversized or truncated")
        return result, body
    except (OSError, ValueError, http.client.HTTPException) as error:
        if isinstance(error, http.client.IncompleteRead):
            body = error.partial
        result["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        result["body_bytes_read"] = len(body)
        result["sha256_of_read_body"] = hashlib.sha256(body).hexdigest()
        result["elapsed_seconds"] = time.monotonic() - started


def owned_listeners(pid):
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = (f"@(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object OwningProcess -EQ {pid} | "
               "Select-Object LocalAddress,LocalPort,OwningProcess) | ConvertTo-Json -Compress")
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=20, check=True,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    values = json.loads(result.stdout or "[]")
    return values if isinstance(values, list) else [values]


def verified_runtime(root, pin):
    """Bind to the externally verified release. Recheck all executable inputs before launch."""
    spec = importlib.util.spec_from_file_location("ke_integrity", PROJECT / "scripts/ke_integrity.py")
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    manifest = verifier._inventory(verifier._checked(root, directory=True), False, pin)
    if manifest.get(RELEASE_ZIM) != (ZIM_BYTES, ZIM.stem):
        raise ValueError("Not the locked Chinese ZIM")
    if verifier._checked(root / RELEASE_ZIM).stat().st_size != ZIM_BYTES:
        raise ValueError("Wrong ZIM size")
    expected = {k: v for k, v in manifest.items() if k.startswith(RELEASE_RUNTIME + "/")}
    if RELEASE_RUNTIME + "/kiwix-serve.exe" not in expected:
        raise ValueError("Missing Kiwix executable receipt")

    def walk(folder):
        for item in verifier._checked(folder, directory=True).iterdir():
            if item.is_dir():
                yield from walk(item)
                continue
            path = verifier._checked(item)
            name = path.relative_to(root).as_posix()
            if name not in expected or path.stat().st_size != expected[name][0]:
                raise ValueError(f"Unexpected Kiwix runtime input: {name}")
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected[name][1]:
                raise ValueError(f"Kiwix runtime hash mismatch: {name}")
            yield name

    if set(walk(root / RELEASE_RUNTIME)) != set(expected):
        raise ValueError("Incomplete Kiwix runtime")
    return len(expected)


def main():
    global base, port
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--asset-store", type=Path)
    parser.add_argument("--verified-release", type=Path, help="Already verified full release, used read-only")
    parser.add_argument("--release-sha256", help="External SHA-256 of release-manifest.json")
    parser.add_argument("--reports", type=Path, default=WORK / "reports")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    bundle = args.verified_release
    if bundle is not None:
        if args.runtime or args.asset_store or not re.fullmatch("[0-9a-fA-F]{64}", args.release_sha256 or ""):
            parser.error("Use --verified-release with --release-sha256 alone, without runtime/cache overrides")
        runtime, zim = bundle / RELEASE_RUNTIME, bundle / RELEASE_ZIM
        paths = [bundle, args.reports]
    else:
        if args.release_sha256 is not None:
            parser.error("--release-sha256 requires --verified-release")
        runtime = args.runtime or RUNTIME
        zim = (args.asset_store or WORK / "assets") / ZIM.name
        paths = [runtime, zim.parent, args.reports]
    if any(not path.is_absolute() or path == Path(path.anchor) or path.resolve() != path for path in paths):
        parser.error("Use dedicated absolute directories without links.")
    if any(path.is_relative_to(other) or other.is_relative_to(path)
           for index, path in enumerate(paths) for other in paths[index + 1:]):
        parser.error("Runtime, cache and reports directories must be independent.")
    ROOT = args.reports / "kiwix-3.8.2-zim-evidence"
    REPORT = args.reports / "kiwix-3.8.2-zim.json"
    if args.plan:
        print(json.dumps({"runtime": str(runtime), "zim": str(zim), "report": str(REPORT)},
                         ensure_ascii=False, indent=2))
        return
    if os.name != "nt":
        parser.error("Kiwix validation requires Windows x64.")
    records.clear()
    if REPORT.exists() or ROOT.exists() or REPORT.is_symlink() or ROOT.is_symlink():
        raise SystemExit("The smoke report already exists. Preserve the original result.")
    if zim.resolve() != zim or (runtime / "kiwix-serve.exe").resolve() != runtime / "kiwix-serve.exe":
        raise SystemExit("Use direct paths for the executable and verified ZIM.")
    try:
        verified = verified_runtime(bundle, args.release_sha256.lower()) if bundle is not None else None
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if zim.stat().st_size != ZIM_BYTES:
        raise SystemExit("Verified cache has the wrong size")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    ROOT.mkdir(parents=True, exist_ok=False)
    launch_cwd = ROOT if bundle is not None else runtime
    log_path = ROOT / "server.log"
    report = {"schema": 1, "started_at_utc": datetime.now(timezone.utc).isoformat(),
              "purpose": "Independent Kiwix 3.8.2 bounded real-ZIM content validation",
              "acceptance_scope": "Catalog, Chinese full-text search, article and image HTTP requests",
              "zim_rehashed": False, "zim": str(zim), "zim_expected_bytes": ZIM_BYTES,
              "zim_previously_verified_sha256": ZIM.stem, "port": port,
              "release_manifest_sha256": args.release_sha256, "runtime_files_rehashed": verified,
              "http": records, "process_stopped": False}
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    child_environment = os.environ.copy()
    cleared_environment_keys = sorted(key for key in child_environment
                                      if key.upper() == "KIWIX_SERVE_CUSTOMIZED_RESOURCES"
                                      or key.upper().startswith("RES_") and key.upper().endswith("_PATH"))
    for key in cleared_environment_keys:
        child_environment.pop(key)
    report["cleared_environment_keys"] = cleared_environment_keys
    child_environment["PATH"] = os.pathsep.join([str(runtime), str(Path(system_root) / "System32"), system_root])
    report["child_path"] = child_environment["PATH"]
    command = [str(runtime / "kiwix-serve.exe"), "--address=127.0.0.1", f"--port={port}",
               "--threads=1", "--blockexternal", f"--attachToProcess={os.getpid()}", str(zim)]
    report["command"] = command
    process = None
    try:
        executable = runtime / "kiwix-serve.exe"
        before = executable.stat()
        checksum = hashlib.sha256()
        with executable.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                checksum.update(block)
        after = executable.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("The executable changed during hashing")
        report["executable"] = {"path": str(executable), "bytes": before.st_size, "sha256": checksum.hexdigest()}
        version = subprocess.run([str(executable), "--version"], cwd=launch_cwd, env=child_environment,
                                 capture_output=True, timeout=30, check=True,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        report["version_output"] = (version.stdout + version.stderr).decode("utf-8", errors="replace")
        if not re.search(r"^kiwix-tools 3\.8\.2(?:\s|$)", report["version_output"]):
            raise ValueError("The actual executable does not report kiwix-tools 3.8.2")
        with log_path.open("wb") as log:
            process = subprocess.Popen(command, cwd=launch_cwd, env=child_environment, stdout=log, stderr=subprocess.STDOUT,
                                       creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
            report["pid"] = process.pid
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"kiwix-serve exited {process.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                        break
                except OSError:
                    time.sleep(0.2)
            else:
                raise TimeoutError("Loopback server did not become ready within 60 seconds")
            report["owned_listeners"] = owned_listeners(process.pid)
            report["owned_loopback_only"] = (len(report["owned_listeners"]) == 1
                                              and report["owned_listeners"][0]["LocalAddress"] == "127.0.0.1"
                                              and report["owned_listeners"][0]["LocalPort"] == port)
            if not report["owned_loopback_only"]:
                raise RuntimeError("Owned process listeners differ from the requested loopback endpoint")
            _, catalog = fetch("/catalog/v2/entries?count=1")
            (ROOT / "verified-zim-catalog.xml").write_bytes(catalog)
            root = ET.fromstring(catalog)
            entries = [item for item in root if item.tag.rsplit("}", 1)[-1] == "entry"]
            if len(entries) != 1:
                raise ValueError("The catalog does not contain exactly the verified archive")
            entry = entries[0]
            report["catalog_fields"] = {item.tag.rsplit("}", 1)[-1]: item.text for item in entry if item.text}
            content_links = [item.get("href") for item in entry
                             if item.tag.rsplit("}", 1)[-1] == "link"
                             and item.get("type") == "text/html"]
            if len(content_links) != 1 or not content_links[0].startswith("/content/"):
                raise ValueError("The catalog does not identify one local content route")
            slug = urllib.parse.unquote(content_links[0].removeprefix("/content/").rstrip("/"))
            report["book_name"] = slug
            escaped = urllib.parse.quote(slug, safe="")
            main_result, main_page = fetch("/content/" + escaped + "/", 4 * 1024 * 1024)
            main_html = main_page.decode("utf-8", errors="replace")
            report["main_page_title"] = re.findall(r"<title[^>]*>(.*?)</title>", main_html, re.S)[:1]
            search_path = "/search?" + urllib.parse.urlencode({"books.name": slug, "pattern": "计算机"})
            search_result, search_page = fetch(search_path, 2 * 1024 * 1024)
            search_html = search_page.decode("utf-8", errors="replace")
            (ROOT / "verified-zim-chinese-search.html").write_bytes(search_page)
            search_parser = ContentHTML()
            search_parser.feed(search_html)
            article_links = []
            content_prefix = "/content/" + escaped + "/"
            for href in search_parser.search_links:
                candidate = urllib.parse.urlsplit(urllib.parse.urljoin(base + search_path, href))
                if (candidate.scheme == "http" and candidate.hostname == "127.0.0.1" and candidate.port == port
                        and candidate.path.startswith(content_prefix) and len(candidate.path) > len(content_prefix)):
                    article_links.append(urllib.parse.urlunsplit(("", "", candidate.path, candidate.query, "")))
            report["search_article_links"] = article_links[:5]
            if not article_links:
                raise ValueError("Full-text search did not return a same-book article link")
            article_path = article_links[0]
            report["article_path"] = article_path
            article_result, article = fetch(article_path, 4 * 1024 * 1024)
            (ROOT / "verified-zim-chinese-article.html").write_bytes(article)
            article_html = article.decode("utf-8", errors="replace")
            report["article_title"] = re.findall(r"<title[^>]*>(.*?)</title>", article_html, re.S)[:1]
            article_parser = ContentHTML()
            article_parser.feed(article_html)
            article_text = " ".join(" ".join(article_parser.article_text).split())
            report["article_body_text_method"] = "mw-content-text text excluding script, style, title, nav and noscript"
            report["article_body_cjk_characters"] = len(re.findall(r"[\u3400-\u9fff]", article_text))
            report["article_body_excerpt"] = article_text[:240]
            report["chinese_text_present"] = "计算机" in article_text and report["article_body_cjk_characters"] >= 50
            local_images = [item for item in article_parser.images if not item.startswith(("http:", "https:", "//", "data:"))]
            if local_images:
                image_url = urllib.parse.urljoin(base + article_path, local_images[0])
                image_path = urllib.parse.urlsplit(image_url).path
                image_result, image_body = fetch(image_path, 2 * 1024 * 1024)
                image_final = urllib.parse.urlsplit(image_result["final_url"])
                report["image_path"] = image_path
                report["image_available"] = (image_result["status"] == 200 and len(image_body) > 0
                                             and (image_result["content_type"] or "").startswith("image/")
                                             and image_final.scheme == "http" and image_final.hostname == "127.0.0.1"
                                             and image_final.port == port and image_final.path.startswith(content_prefix))
            report["license_metadata"] = {}
            for name in ("License", "Licence", "Creator", "Publisher", "Date", "Language", "Name"):
                result, body = fetch("/raw/" + escaped + "/meta/" + name, 65536)
                report["license_metadata"][name] = {"status": result["status"],
                                                     "text": body.decode("utf-8", errors="replace")[:4096] if result["status"] == 200 else ""}
            report["local_content_checks_passed"] = (main_result["status"] == 200 and search_result["status"] == 200
                                                      and len(article_links) > 0 and article_result["status"] == 200
                                                      and report["chinese_text_present"] and report.get("image_available", False))
    except (OSError, ValueError, RuntimeError, ET.ParseError, subprocess.SubprocessError, http.client.HTTPException) as error:
        report["error"] = f"{type(error).__name__}: {error}"
    finally:
        try:
            if process is not None and process.poll() is None:
                process.terminate()
                process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=10)
            except (OSError, subprocess.SubprocessError) as error:
                report["cleanup_error"] = f"{type(error).__name__}: {error}"
        except (OSError, subprocess.SubprocessError) as error:
            report["cleanup_error"] = f"{type(error).__name__}: {error}"
        report["process_stopped"] = process is None or process.poll() is not None
        try:
            report["remaining_owned_listeners"] = owned_listeners(process.pid) if process is not None else []
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            report["cleanup_query_error"] = f"{type(error).__name__}: {error}"
            report["remaining_owned_listeners"] = None
        report["owned_cleanup_passed"] = report["process_stopped"] and report["remaining_owned_listeners"] == []
        report["ended_at_utc"] = datetime.now(timezone.utc).isoformat()
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"report": str(REPORT), "error": report.get("error"),
                          "local_content_checks_passed": report.get("local_content_checks_passed"),
                          "owned_cleanup_passed": report["owned_cleanup_passed"]}, ensure_ascii=False), flush=True)
        raise SystemExit(0 if report.get("local_content_checks_passed") and report["owned_cleanup_passed"] else 1)


if __name__ == "__main__":
    main()
