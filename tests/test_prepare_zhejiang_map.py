"""Regression checks for the map builder's bounded source and retry behavior."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import subprocess
import ssl
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/prepare-zhejiang-map.py"
SPEC = importlib.util.spec_from_file_location("prepare_zhejiang_map", SCRIPT)
MAP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MAP)
OPENSSL = shutil.which("openssl")
if OPENSSL is None and os.name == "nt" and shutil.which("git"):
    git_openssl = Path(shutil.which("git")).parents[1] / "usr" / "bin" / "openssl.exe"
    if git_openssl.is_file():
        OPENSSL = str(git_openssl)
# Local responses include durable ledger writes on the shared mechanical disk.
LOCAL_REQUEST_TIMEOUT = 30


@contextmanager
def fake_source(mode, body_gate=None, tls_context=None):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *arguments):
            pass

        def do_GET(self):
            calls.append(self.headers.get("Range"))
            start, end = map(int, self.headers["Range"].removeprefix("bytes=").split("-"))
            body = b"0123456789"[start:end + 1]
            status = 200 if mode == "whole-body" else 206
            self.send_response(status)
            content_range = f"bytes {start}-{end}/10"
            if mode == "wrong-range":
                content_range = f"bytes {start + 1}-{end}/10"
            if mode == "wrong-total":
                content_range = f"bytes {start}-{end}/11"
            self.send_header("Content-Range", content_range)
            self.send_header("Content-Length", str(len(body)))
            etag = '"fixture-v2"' if mode == "changed-etag" and start >= 4 else '"fixture-v1"'
            self.send_header("ETag", etag)
            self.end_headers()
            if mode == "stall-body":
                body_gate[0].set()
                body_gate[1].wait(10)
            if mode == "short-read":
                body = body[:-2]
            if mode in {"middle-short-once", "middle-short-always"} and start == 4:
                if mode == "middle-short-always" or calls.count(self.headers["Range"]) == 1:
                    body = body[:-2]
            if mode == "middle-timeout-once" and start == 4 and calls.count(self.headers["Range"]) == 1:
                time.sleep(0.4)
            if mode == "slow-success":
                time.sleep(0.05)
            try:
                self.wfile.write(body)
            except OSError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = False
    if tls_context is not None:
        server.socket = tls_context.wrap_socket(server.socket, server_side=True)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        scheme = "https" if tls_context is not None else "http"
        yield f"{scheme}://127.0.0.1:{server.server_port}/source", calls
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


class RangeProxyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ke-map-proxy-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.client = build_opener(ProxyHandler({}))

    def proxy(self, source, limit=1024, **options):
        audit = self.folder / options.pop("audit_name", "audit.jsonl")
        proxy = MAP.StrictRangeProxy(source, 10, audit, limit=limit, **options)
        return proxy

    def request(self, proxy, interval="bytes=2-5"):
        return self.client.open(Request(proxy.url, headers={"Range": interval}), timeout=LOCAL_REQUEST_TIMEOUT)

    def test_valid_206_is_forwarded_and_proxy_closes(self):
        with fake_source("normal") as (source, calls):
            with self.proxy(source) as proxy:
                with self.request(proxy) as response:
                    self.assertEqual(response.status, 206)
                    self.assertEqual(response.headers["Content-Range"], "bytes 2-5/10")
                    self.assertEqual(response.read(), b"2345")
                url = proxy.url
            self.assertEqual(calls, ["bytes=2-5"])
            self.assertEqual(proxy.snapshot()["reserved_bytes"], 4)
            self.assertEqual(proxy.snapshot()["body_bytes_read"], 4)
            self.assertIsNone(proxy.error)
            with self.assertRaises(OSError):
                self.client.open(url, timeout=1)

    def rejected_upstream(self, mode):
        with fake_source(mode) as (source, calls):
            with self.proxy(source) as proxy:
                with self.assertRaises(HTTPError) as caught:
                    self.request(proxy)
                self.assertEqual(caught.exception.code, 502)
                caught.exception.close()
            self.assertEqual(len(calls), 1)
            self.assertEqual(proxy.snapshot()["reserved_bytes"], 4)
            self.assertEqual(proxy.snapshot()["body_bytes_read"], 0)
            self.assertIsNotNone(proxy.error)
            return proxy

    def test_upstream_200_is_closed_without_reading_body(self):
        proxy = self.rejected_upstream("whole-body")
        self.assertEqual(proxy.records[0]["upstream_status"], 200)

    def test_mismatched_range_is_closed_without_reading_body(self):
        self.rejected_upstream("wrong-range")

    def test_mismatched_total_is_closed_without_reading_body(self):
        self.rejected_upstream("wrong-total")

    def test_short_read_aborts_and_preserves_full_reservation(self):
        with fake_source("short-read") as (source, calls):
            with self.proxy(source) as proxy:
                with self.assertRaises(HTTPError) as caught:
                    self.request(proxy)
                caught.exception.close()
            self.assertEqual(len(calls), 2)
            self.assertEqual(proxy.snapshot()["reserved_bytes"], 8)
            self.assertEqual(proxy.snapshot()["body_bytes_read"], 4)
            self.assertIn("short read", proxy.error)

    def test_over_budget_is_rejected_before_upstream_request(self):
        with fake_source("normal") as (source, calls):
            with self.proxy(source, limit=3) as proxy:
                with self.assertRaises(HTTPError) as caught:
                    self.request(proxy)
                caught.exception.close()
            self.assertEqual(calls, [])
            self.assertEqual(proxy.snapshot()["reserved_bytes"], 0)

    def test_identical_retry_reserves_fresh_bytes(self):
        with fake_source("normal") as (source, calls):
            with self.proxy(source, limit=8) as proxy:
                for _ in range(2):
                    with self.request(proxy) as response:
                        self.assertEqual(response.read(), b"2345")
                with self.assertRaises(HTTPError) as caught:
                    self.request(proxy)
                caught.exception.close()
            self.assertEqual(calls, ["bytes=2-5", "bytes=2-5"])
            self.assertEqual(proxy.snapshot()["reserved_bytes"], 8)

    def test_concurrent_reservations_cannot_oversubscribe(self):
        proxy = self.proxy("http://127.0.0.1:1/source", limit=10)
        barrier = threading.Barrier(8)

        def reserve():
            barrier.wait()
            try:
                proxy.reserve(6)
                return True
            except RuntimeError:
                return False

        with ThreadPoolExecutor(max_workers=8) as workers:
            outcomes = list(workers.map(lambda _: reserve(), range(8)))
        self.assertEqual(sum(outcomes), 1)
        self.assertEqual(proxy.snapshot()["reserved_bytes"], 6)

    def test_open_multiple_and_outside_ranges_never_reach_upstream(self):
        with fake_source("normal") as (source, calls):
            with self.proxy(source) as proxy:
                for interval in ("bytes=2-", "bytes=-4", "bytes=2-5,7-8", "bytes=0-10", "bytes=5-2"):
                    with self.assertRaises(HTTPError) as caught:
                        self.request(proxy, interval)
                    self.assertEqual(caught.exception.code, 416)
                    caught.exception.close()
            self.assertEqual(calls, [])
            self.assertEqual(proxy.snapshot()["reserved_bytes"], 0)

    def test_middle_segment_short_read_is_retried_without_forwarding_duplicates(self):
        with fake_source("middle-short-once") as (source, calls):
            with self.proxy(source, segment_bytes=4) as proxy:
                with self.request(proxy, "bytes=0-9") as response:
                    self.assertEqual(response.read(), b"0123456789")
            self.assertEqual(calls, ["bytes=0-3", "bytes=4-7", "bytes=4-7", "bytes=8-9"])
            self.assertEqual(proxy.snapshot()["reserved_bytes"], 14)
            self.assertEqual(proxy.snapshot()["downstream_bytes_written"], 10)
            self.assertIsNone(proxy.error)

    def test_middle_segment_failure_becomes_an_explicit_downstream_short_read(self):
        with fake_source("middle-short-always") as (source, calls):
            with self.proxy(source, segment_bytes=4) as proxy:
                with self.request(proxy, "bytes=0-9") as response:
                    with self.assertRaises(IncompleteRead) as caught:
                        response.read()
                    self.assertEqual(caught.exception.partial, b"0123")
            self.assertEqual(calls, ["bytes=0-3", "bytes=4-7", "bytes=4-7"])
            self.assertEqual(proxy.snapshot()["reserved_bytes"], 12)
            self.assertEqual(proxy.snapshot()["downstream_bytes_written"], 4)

    def test_timeout_retries_once_with_fresh_reservation(self):
        with fake_source("middle-timeout-once") as (source, calls):
            with self.proxy(source, segment_bytes=4, timeout=0.1) as proxy:
                with self.request(proxy, "bytes=0-9") as response:
                    self.assertEqual(response.read(), b"0123456789")
            self.assertEqual(calls, ["bytes=0-3", "bytes=4-7", "bytes=4-7", "bytes=8-9"])
            self.assertEqual(proxy.snapshot()["reserved_bytes"], 14)
            self.assertIsNone(proxy.error)

    def test_source_etag_change_fails_without_retry_or_body_read(self):
        with fake_source("changed-etag") as (source, calls):
            with self.proxy(source, segment_bytes=4) as proxy:
                with self.request(proxy, "bytes=0-9") as response:
                    with self.assertRaises(IncompleteRead):
                        response.read()
            self.assertEqual(calls, ["bytes=0-3", "bytes=4-7"])
            self.assertEqual(proxy.records[-1]["body_bytes_read"], 0)
            self.assertEqual(proxy.snapshot()["strong_etag"], '"fixture-v1"')

    def test_global_segment_parallelism_is_at_most_four(self):
        with fake_source("slow-success") as (source, calls):
            with self.proxy(source, segment_bytes=4) as proxy:
                def read():
                    with self.request(proxy, "bytes=0-9") as response:
                        return response.read()

                with ThreadPoolExecutor(max_workers=8) as workers:
                    results = list(workers.map(lambda _: read(), range(8)))
            self.assertEqual(results, [b"0123456789"] * 8)
            self.assertLessEqual(proxy.snapshot()["peak_segments_in_flight"], 4)
            self.assertEqual(len(calls), 24)

    def assert_blocked_body_cancels(self, source, calls, body_gate):
        watchdog = threading.Timer(5, body_gate[1].set)
        watchdog.daemon = True
        watchdog.start()
        try:
            with ThreadPoolExecutor(max_workers=1) as worker:
                with self.proxy(source, limit=4) as proxy:
                    def blocked_read():
                        with self.request(proxy) as response:
                            return response.read()

                    pending = worker.submit(blocked_read)
                    self.assertTrue(body_gate[0].wait(2))
                    started = time.monotonic()
                    with self.assertRaises(HTTPError) as caught:
                        self.request(proxy, "bytes=6-7")
                    caught.exception.close()
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 3, "proxy exit waited for the upstream body")
                with self.assertRaises((IncompleteRead, OSError)):
                    pending.result(timeout=2)
                self.assertEqual(len(calls), 1)
                self.assertEqual(proxy.snapshot()["reserved_bytes"], 4)
        finally:
            body_gate[1].set()
            watchdog.cancel()

    def test_global_failure_interrupts_a_blocked_body_and_exit_is_bounded(self):
        body_gate = (threading.Event(), threading.Event())
        with fake_source("stall-body", body_gate) as (source, calls):
            self.assert_blocked_body_cancels(source, calls, body_gate)

    @unittest.skipUnless(OPENSSL, "OpenSSL is needed to generate the local TLS fixture")
    def test_global_failure_interrupts_a_verified_tls_body(self):
        certificate, key = self.folder / "test.crt", self.folder / "test.key"
        subprocess.run([OPENSSL, "req", "-x509", "-newkey", "rsa:2048",
                        "-keyout", str(key), "-out", str(certificate), "-days", "2", "-nodes",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(str(certificate), str(key))
        trusted_context = ssl.create_default_context(cafile=str(certificate))
        body_gate = (threading.Event(), threading.Event())
        with patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}):
            with patch.object(MAP.ssl, "create_default_context", return_value=trusted_context):
                with fake_source("stall-body", body_gate, server_context) as (source, calls):
                    self.assert_blocked_body_cancels(source, calls, body_gate)


class DocumentTextTests(unittest.TestCase):
    def test_extracts_document_text_without_active_html_and_preserves_characters(self):
        parser = MAP.DocumentText("main", None)
        parser.feed('<nav>menu</nav><main><h1>License &amp; terms</h1><p>Keep <a href="https://example.test">all words</a>.</p><script>external()</script><iframe>hidden</iframe></main><footer>footer</footer>')
        parser.close()
        self.assertEqual(parser.text(), "License & terms\n\nKeep all words.\n")
        self.assertNotIn("<", parser.text())

    def test_missing_or_incomplete_document_is_rejected(self):
        for html in ("<div>wrong document</div>", "<main><p>incomplete"):
            parser = MAP.DocumentText("main", None)
            parser.feed(html)
            with self.assertRaises(ValueError):
                parser.text()

    def test_implicit_paragraph_end_does_not_include_site_footer(self):
        parser = MAP.DocumentText("div", ("class", "entry"))
        parser.feed('<div class="entry"><p>License text<p>Further terms<div>Nested clause</div></div><footer>Site footer</footer>')
        parser.close()
        self.assertEqual(parser.text(), "License text\nFurther terms\nNested clause\n")


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ke-map-publication-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def seed(self, pending, final):
        destination = self.folder / "derived"
        staging = self.folder / "staging"
        destination.mkdir()
        staging.mkdir()
        region_bytes = b"region-fixture"
        info = {"file": "zhejiang-region.geojson", "bytes": len(region_bytes),
                "sha256": hashlib.sha256(region_bytes).hexdigest()}
        (destination / info["file"]).write_bytes(region_bytes)
        audit = b'{}\n'
        (destination / "range-proxy-audit.jsonl").write_bytes(audit)
        attribution = "© OpenStreetMap contributors\n".encode("utf-8")
        (destination / "ATTRIBUTION.txt").write_bytes(attribution)
        map_bytes = b"map-fixture"
        partial = staging / "zhejiang-20261109-z0-15.pmtiles.part"
        output = destination / "zhejiang-20261109-z0-15.pmtiles"
        (output if final else partial).write_bytes(map_bytes)
        manifest = {
            "source": {"url": MAP.SOURCE_URL, "version": "4.15.2", "range_guard": {
                "limit_bytes": MAP.TRANSFER_LIMIT, "reserved_bytes": 4,
                "body_bytes_read": 4, "failure": None}},
            "boundary": info, "zooms": [0, 15],
            "tool": {"zip_sha256": MAP.TOOL_SHA256}, "licenses": [],
            "output": {"file": output.name, "bytes": len(map_bytes),
                       "sha256": hashlib.sha256(map_bytes).hexdigest()},
            "build_evidence": [{"file": "range-proxy-audit.jsonl", "bytes": len(audit),
                                "sha256": hashlib.sha256(audit).hexdigest()},
                               {"file": "ATTRIBUTION.txt", "bytes": len(attribution),
                                "sha256": hashlib.sha256(attribution).hexdigest()}],
        }
        name = "map-manifest.json.pending" if pending else "map-manifest.json"
        (destination / name).write_text(json.dumps(manifest), encoding="utf-8")
        return destination, partial, info

    def test_recovers_final_map_and_pending_manifest(self):
        destination, partial, info = self.seed(pending=True, final=True)
        self.assertTrue(MAP.verified_publication(destination, info, partial))
        self.assertTrue((destination / "map-manifest.json").is_file())
        self.assertFalse((destination / "map-manifest.json.pending").exists())

    def test_recovers_verified_partial_and_pending_manifest(self):
        destination, partial, info = self.seed(pending=True, final=False)
        self.assertTrue(MAP.verified_publication(destination, info, partial))
        self.assertTrue((destination / "zhejiang-20261109-z0-15.pmtiles").is_file())
        self.assertFalse(partial.exists())

    def test_bad_sidecar_is_preserved_and_blocks_manifest_promotion(self):
        destination, partial, info = self.seed(pending=True, final=True)
        region = destination / info["file"]
        region.write_bytes(b"wrong-boundary")
        with self.assertRaises(ValueError):
            MAP.verified_publication(destination, info, partial)
        self.assertEqual(region.read_bytes(), b"wrong-boundary")
        self.assertTrue((destination / "map-manifest.json.pending").is_file())

    def test_pending_manifest_recovers_a_missing_sidecar_from_verified_staging(self):
        destination, partial, info = self.seed(pending=True, final=False)
        region = destination / info["file"]
        staged_region = partial.parent / info["file"]
        staged_region.write_bytes(region.read_bytes())
        region.unlink()
        self.assertTrue(MAP.verified_publication(destination, info, partial))
        self.assertEqual(region.read_bytes(), b"region-fixture")
        self.assertFalse(partial.exists())

    def test_bad_attribution_is_preserved_and_blocks_manifest_promotion(self):
        destination, partial, info = self.seed(pending=True, final=True)
        attribution = destination / "ATTRIBUTION.txt"
        attribution.write_bytes(b"modified attribution")
        with self.assertRaises(ValueError):
            MAP.verified_publication(destination, info, partial)
        self.assertEqual(attribution.read_bytes(), b"modified attribution")
        self.assertTrue((destination / "map-manifest.json.pending").is_file())

    def test_unmanaged_output_is_rejected_before_new_source_requests(self):
        destination = self.folder / "unmanaged"
        destination.mkdir()
        original = destination / "user-file.txt"
        original.write_bytes(b"preserve")
        with self.assertRaises(ValueError):
            MAP.verified_publication(destination, {}, self.folder / "missing.part")
        self.assertEqual(original.read_bytes(), b"preserve")

    def test_bad_existing_map_is_preserved(self):
        destination, partial, info = self.seed(pending=False, final=True)
        output = destination / "zhejiang-20261109-z0-15.pmtiles"
        output.write_bytes(b"wrong-map")
        with self.assertRaises(ValueError):
            MAP.verified_publication(destination, info, partial)
        self.assertEqual(output.read_bytes(), b"wrong-map")

    def test_map_without_bounded_source_audit_is_preserved(self):
        destination, partial, info = self.seed(pending=False, final=True)
        manifest = destination / "map-manifest.json"
        data = json.loads(manifest.read_text())
        del data["source"]["range_guard"]
        manifest.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ValueError):
            MAP.verified_publication(destination, info, partial)
        self.assertTrue((destination / "zhejiang-20261109-z0-15.pmtiles").is_file())

    def test_checked_copy_preserves_mismatched_existing_file(self):
        source, destination = self.folder / "source", self.folder / "destination"
        source.write_bytes(b"good")
        destination.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            MAP.checked_copy(source, destination, 4, hashlib.sha256(b"good").hexdigest())
        self.assertEqual(destination.read_bytes(), b"bad")

    def test_destination_lock_protects_different_staging_directories(self):
        destination = self.folder / "derived"
        with MAP.prepare_locks(self.folder / "stage-one", destination):
            with self.assertRaises(OSError):
                with MAP.prepare_locks(self.folder / "stage-two", destination):
                    self.fail("Shared destination acquired twice.")
        with MAP.prepare_locks(self.folder / "stage-two", destination):
            pass

    def test_overlapping_paths_rejected_before_directory_creation(self):
        invalid = self.folder / "overlap"
        destination = invalid / "never-created"
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--staging", str(invalid),
                                 "--destination", str(destination)], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, check=False, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(invalid.exists())
        self.assertFalse(destination.exists())


@unittest.skipUnless(sys.platform == "win32", "Windows persistent byte-range lock regressions")
class PersistentBudgetTests(unittest.TestCase):
    def test_portable_ledger_is_explicit_once_and_stays_in_staging(self):
        staging = self.folder / "临时 空格"
        destination = self.folder / "output"
        command = [sys.executable, "-B", str(SCRIPT), "--staging", str(staging), "--destination", str(destination)]
        result = subprocess.run([*command, "--init-budget"], capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        ledger = staging / MAP.BUDGET_FILENAME
        state = json.loads(ledger.read_text(encoding="utf-8"))
        self.assertEqual(state["reserved_bytes"], MAP.BUDGET_BASELINE)
        self.assertEqual(state["limit_bytes"], MAP.TRANSFER_LIMIT)
        self.assertFalse(destination.exists())
        self.assertFalse((staging / "go-pmtiles-1.31.2.zip").exists())
        self.assertNotEqual(subprocess.run([*command, "--init-budget"], capture_output=True, timeout=15).returncode, 0)
        self.assertEqual(state, json.loads(ledger.read_text(encoding="utf-8")))
        ledger.unlink()
        self.assertNotEqual(subprocess.run([*command, "--init-budget"], capture_output=True, timeout=15).returncode, 0)
        self.assertFalse(ledger.exists())

    def test_missing_ledger_blocks_before_helper_download(self):
        command = [str(SCRIPT), "--staging", str(self.folder / "stage"), "--destination", str(self.folder / "out")]
        with patch.object(sys, "argv", command), patch.object(MAP, "fixed_download") as fetch:
            with self.assertRaisesRegex(ValueError, "Missing range budget"):
                MAP.main()
            fetch.assert_not_called()

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ke-map-budget-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder / "budget.json"
        self.source = "https://example.invalid/fixed.pmtiles"
        self.region = "a" * 64

    def budget(self, limit=10, baseline=0, source=None):
        return MAP.RangeBudget(self.path, source or self.source, self.region, limit=limit, baseline=baseline)

    def child(self, operation, limit=10, marker=""):
        code = (
            "import importlib.util, pathlib, sys, os, time\n"
            "spec=importlib.util.spec_from_file_location('map_budget_child',sys.argv[1])\n"
            "module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)\n"
            "budget=module.RangeBudget(pathlib.Path(sys.argv[2]),'https://example.invalid/fixed.pmtiles','a'*64,limit=int(sys.argv[3]),baseline=0)\n"
            "operation=sys.argv[4]\n"
            "if operation=='hold':\n"
            " with budget.transaction():\n"
            "  pathlib.Path(sys.argv[5]).write_text('held')\n"
            "  time.sleep(60)\n"
            "elif operation=='commit-and-exit':\n"
            " budget.reserve(4)\n"
            " os._exit(17)\n"
            "else:\n"
            " try:budget.reserve(6)\n"
            " except RuntimeError:sys.exit(3)\n"
        )
        return subprocess.Popen([sys.executable, "-B", "-c", code, str(SCRIPT), str(self.path),
                                 str(limit), operation, str(marker)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)

    def test_historical_baseline_is_initialized_once(self):
        budget = self.budget(limit=MAP.TRANSFER_LIMIT, baseline=MAP.BUDGET_BASELINE)
        budget.initialize_once({"fixture": "approved historical reservation"})
        self.assertEqual(budget.snapshot()["reserved_bytes"], 88_279_012)
        with self.assertRaises(ValueError):
            budget.initialize_once({})
        self.assertEqual(budget.reserve(127)["reserved_bytes"], 88_279_139)

    def test_recreated_budget_continues_counting_without_reset(self):
        first = self.budget()
        first.initialize_once({})
        self.assertEqual(first.reserve(4)["reserved_bytes"], 4)
        second = self.budget()
        self.assertEqual(second.reserve(4)["reserved_bytes"], 8)
        self.assertEqual(second.snapshot()["reservation_count"], 2)

    def test_missing_budget_is_not_automatically_created(self):
        with self.assertRaises(ValueError):
            self.budget().reserve(4)
        self.assertFalse(self.path.exists())

    def test_corrupted_budget_is_preserved_and_cannot_be_reinitialized(self):
        self.budget().initialize_once({})
        self.path.write_bytes(b"broken-budget")
        with self.assertRaises(ValueError):
            self.budget().reserve(4)
        with self.assertRaises(ValueError):
            self.budget().initialize_once({})
        self.assertEqual(self.path.read_bytes(), b"broken-budget")

    def test_boolean_counter_and_source_mismatch_are_rejected(self):
        budget = self.budget()
        budget.initialize_once({})
        with self.assertRaises(ValueError):
            self.budget(source="https://example.invalid/other").reserve(1)
        state = budget.snapshot()
        state["reserved_bytes"] = True
        self.path.write_text(json.dumps(state), encoding="utf-8")
        with self.assertRaises(ValueError):
            budget.reserve(1)

    def test_failed_replace_preserves_committed_budget(self):
        budget = self.budget()
        budget.initialize_once({})
        before = self.path.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("simulated replace failure")):
            with self.assertRaises(OSError):
                budget.reserve(4)
        self.assertEqual(self.path.read_bytes(), before)

    def test_two_processes_cannot_oversubscribe_shared_budget(self):
        budget = self.budget()
        budget.initialize_once({})
        processes = [self.child("reserve") for _ in range(2)]
        try:
            codes = []
            for process in processes:
                _, error = process.communicate(timeout=30)
                self.assertFalse(error, error.decode(errors="replace"))
                codes.append(process.returncode)
            self.assertEqual(sorted(codes), [0, 3])
            self.assertEqual(budget.snapshot()["reserved_bytes"], 6)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stdout.close()
                process.stderr.close()

    def test_process_exit_after_commit_keeps_the_reservation(self):
        budget = self.budget()
        budget.initialize_once({})
        process = self.child("commit-and-exit")
        try:
            _, error = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 17, error.decode(errors="replace"))
            self.assertEqual(self.budget().snapshot()["reserved_bytes"], 4)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
            process.stderr.close()

    def test_terminating_lock_owner_releases_the_byte_lock(self):
        budget = self.budget()
        budget.initialize_once({})
        marker = self.folder / "locked.marker"
        process = self.child("hold", marker=marker)
        try:
            deadline = time.monotonic() + 10
            while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(marker.exists())
            process.kill()
            process.wait(timeout=5)
            self.assertEqual(budget.reserve(4)["reserved_bytes"], 4)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
            process.stderr.close()

    def test_proxy_restart_keeps_prior_source_reservations(self):
        with fake_source("normal") as (source, calls):
            first = self.budget(limit=6, source=source)
            first.initialize_once({})
            with MAP.StrictRangeProxy(source, 10, self.folder / "first.jsonl", limit=6, budget=first) as proxy:
                client = build_opener(ProxyHandler({}))
                reserve = first.reserve

                def delayed_reserve(count):
                    time.sleep(6)
                    return reserve(count)

                with patch.object(first, "reserve", side_effect=delayed_reserve):
                    with client.open(Request(proxy.url, headers={"Range": "bytes=2-5"}), timeout=LOCAL_REQUEST_TIMEOUT) as response:
                        self.assertEqual(response.read(), b"2345")
            second = self.budget(limit=6, source=source)
            with MAP.StrictRangeProxy(source, 10, self.folder / "second.jsonl", limit=6, budget=second) as proxy:
                with self.assertRaises(HTTPError) as caught:
                    client.open(Request(proxy.url, headers={"Range": "bytes=2-5"}), timeout=LOCAL_REQUEST_TIMEOUT)
                caught.exception.close()
            self.assertEqual(calls, ["bytes=2-5"])
            self.assertEqual(second.snapshot()["reserved_bytes"], 4)

    def test_failed_budget_commit_sends_no_upstream_request(self):
        with fake_source("normal") as (source, calls):
            budget = self.budget(limit=10, source=source)
            budget.initialize_once({})
            with MAP.StrictRangeProxy(source, 10, self.folder / "no-request.jsonl", limit=10, budget=budget) as proxy:
                with patch.object(MAP.RangeBudget, "commit_locked", side_effect=OSError("commit refused")):
                    with self.assertRaises(HTTPError) as caught:
                        build_opener(ProxyHandler({})).open(Request(proxy.url, headers={"Range": "bytes=2-5"}), timeout=LOCAL_REQUEST_TIMEOUT)
                    caught.exception.close()
            self.assertEqual(calls, [])
            self.assertEqual(budget.snapshot()["reserved_bytes"], 0)


@unittest.skipUnless(shutil.which("node"), "Node is required for glyph producer checks")
class PortableGlyphTests(unittest.TestCase):
    def test_resume_only_reuses_pinned_regular_ranges(self):
        code = """
            import { link, writeFile } from 'node:fs/promises';
            import { createHash } from 'node:crypto';
            import path from 'node:path';
            import assert from 'node:assert/strict';
            const { optionsFrom, resumeRange } = await import(process.argv[2]);
            assert.equal(optionsFrom(['--resume']).resume, true);
            assert.throws(() => optionsFrom(['--resume', '--probe']));
            assert.throws(() => optionsFrom(['--resume', '--download-only']));
            const p = path.resolve('sample.pbf'), bytes = Buffer.from('sample 1');
            const pin = [bytes.length, createHash('sha256').update(bytes).digest('hex')];
            await writeFile(p+'.part', bytes);
            assert.equal(await resumeRange(p,pin), null);
            await writeFile(p, bytes);
            assert.deepEqual(await resumeRange(p,pin), bytes);
            await assert.rejects(resumeRange(p,undefined));
            await assert.rejects(resumeRange(p,[2,pin[1]]));
            await writeFile(p,'sample 2');
            await assert.rejects(resumeRange(p,pin));
            await writeFile(p,bytes);
            await link(p,p+'.linked');
            await assert.rejects(resumeRange(p,pin));
        """
        script = SCRIPT.parent / "prepare-map-glyphs.mjs"
        with tempfile.TemporaryDirectory(prefix="ke-glyph-resume-") as folder:
            result = subprocess.run([shutil.which("node"), "--input-type=module", "-", script.as_uri()],
                                    input=code.encode("utf-8"), cwd=folder, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_pending_without_historical_reports_and_partial_evidence_fails_closed(self):
        code = """
            import { mkdir, readFile, writeFile } from 'node:fs/promises';
            import path from 'node:path';
            import assert from 'node:assert/strict';
            const { archiveSupplementaryBatch, optionsFrom } = await import(process.argv[2]);
            const root = process.cwd();
            const reports = path.join(root, 'missing');
            const output = path.join(root, 'pending');
            const record = await archiveSupplementaryBatch(output, null, reports);
            const receipt = JSON.parse(await readFile(path.join(output, record.path), 'utf8'));
            assert.equal(receipt.browserReview, 'pending');
            assert.equal(receipt.acceptanceScope, null);
            assert.deepEqual(receipt.browserEvidence, []);
            await mkdir(reports);
            await writeFile(path.join(reports, 'glyph-nonbmp-probe.png'), 'bad');
            await assert.rejects(archiveSupplementaryBatch(output, null, reports));
            assert.throws(() => optionsFrom(['--output', path.parse(root).root]));
            assert.throws(() => optionsFrom(['--staging', root, '--output', output]));
            const config = optionsFrom([]);
            assert.equal(path.basename(path.dirname(path.dirname(config.staging))), '.ke');
        """
        script = SCRIPT.parent / "prepare-map-glyphs.mjs"
        with tempfile.TemporaryDirectory(prefix="ke-glyph-offline-") as folder:
            result = subprocess.run([shutil.which("node"), "--input-type=module", "-", script.as_uri()],
                                    input=code.encode("utf-8"), cwd=folder, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
