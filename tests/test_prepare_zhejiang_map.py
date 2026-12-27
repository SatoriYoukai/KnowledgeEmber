"""Regression checks for the map builder's bounded source and retry behavior."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import importlib.util
import io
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
from urllib.parse import urlsplit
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
def fake_source(mode, body_gate=None):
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
            if mode == "weak-etag" or (mode == "later-weak-etag" and start >= 4):
                etag = 'W/"fixture-v1"'
            if mode == "bare-etag":
                etag = "fixture-v1"
            if mode != "missing-etag":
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
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/source", calls
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


@contextmanager
def verified_tls(source):
    # Python's SSLContext.load_cert_chain needs filenames. Terminate TLS
    # in memory instead, forwarding to the same blocked HTTP range fixture.
    bridge = r"""
const tls = require("node:tls"), net = require("node:net");
const host = "127.0.0.1";
const [openssl, port] = process.argv.slice(1);
// No default_keyfile in this stdin config. Both PEM blocks stay in pipes.
const {status, stdout} = require("node:child_process").spawnSync(openssl,
  ["req", "-config", "-", "-x509", "-newkey", "rsa:2048", "-days", "2", "-nodes",
   "-subj", "/CN=" + host, "-addext", "subjectAltName=IP:" + host],
  {input: "[req]\ndistinguished_name=dn\n[dn]\n", windowsHide: true, timeout: 15000});
if (status !== 0) process.exit(1);
const pem = stdout.toString("ascii");
const cert = pem.match(/-----BEGIN CERTIFICATE-----[^-]+-----END CERTIFICATE-----/)[0];
const server = tls.createServer({key: pem, cert}, socket => {
  const target = net.connect(Number(port), host);
  socket.on("error", () => target.destroy()).on("close", () => target.destroy());
  target.on("error", () => socket.destroy());
  socket.pipe(target).pipe(socket);
});
server.listen(0, host, () => console.log(JSON.stringify([server.address().port, cert])));
process.stdin.resume().on("end", () => server.close());
"""
    port = str(urlsplit(source).port)
    with subprocess.Popen(["node", "-e", bridge, OPENSSL, port], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            tls_port, cert = json.loads(proc.stdout.readline())
            yield f"https://127.0.0.1:{tls_port}/source", ssl.create_default_context(cadata=cert)
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            if proc.returncode:
                raise RuntimeError(f"TLS fixture exited with {proc.returncode}")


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

    def test_strong_etag_required_before_first_byte(self):
        for mode in ("missing-etag", "weak-etag", "bare-etag"):
            with self.subTest(mode=mode):
                self.rejected_upstream(mode)
                (self.folder / "audit.jsonl").unlink()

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

    def assert_budget_response(self, error):
        with error:
            self.assertEqual(error.code, 429)
            body = error.read()
            self.assertEqual(len(body), int(error.headers["Content-Length"]))
            self.assertIn(b"Cumulative Range budget exceeded.", body)

    def test_over_budget_is_rejected_before_upstream_request(self):
        with fake_source("normal") as (source, calls):
            with self.proxy(source, limit=3) as proxy:
                with self.assertRaises(HTTPError) as caught:
                    self.request(proxy)
                self.assert_budget_response(caught.exception)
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

    def test_later_weak_etag_keeps_first_segment_and_charges_both(self):
        with fake_source("later-weak-etag") as (source, calls):
            budget = MAP.RangeBudget(self.folder / "ledger.json", source, "c" * 64, limit=8)
            budget.initialize_once({})
            with self.proxy(source, limit=8, segment_bytes=4, budget=budget) as proxy:
                with self.request(proxy, "bytes=0-7") as response:
                    with self.assertRaises(IncompleteRead) as caught:
                        response.read()
                    self.assertEqual(caught.exception.partial, b"0123")
            self.assertEqual(calls, ["bytes=0-3", "bytes=4-7"])
            state = budget.snapshot()
            self.assertEqual((state["reserved_bytes"], state["body_bytes_read"], state["requests"]), (8, 4, 2))
            self.assertEqual((state["strong_etag"], state["total_length"]), ('"fixture-v1"', 10))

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
                    self.assert_budget_response(caught.exception)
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

    @unittest.skipUnless(OPENSSL and shutil.which("node"), "In-memory TLS requires OpenSSL and Node.js")
    def test_global_failure_interrupts_a_verified_tls_body(self):
        body_gate = (threading.Event(), threading.Event())
        with fake_source("stall-body", body_gate) as (source, calls), verified_tls(source) as (url, trusted):
            with patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}):
                with patch.object(MAP.ssl, "create_default_context", return_value=trusted):
                    self.assert_blocked_body_cancels(url, calls, body_gate)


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


class SharedBudgetTests(unittest.TestCase):
    """Use the frozen scope and production ledger writers, with no remote HTTP."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ke-shared-map-budget-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.region = MAP._region
        self.seed = json.loads(self.region.BUDGET_SEED_PATH.read_bytes())
        self.digest = self.seed["region_sha256"]
        self.source = "HTTPS://BUILD.Protomaps.COM:443/20261109.pmtiles?renewed"
        self.root = self.folder / "ledger"
        self.generic = self.region.PersistentRangeBudget.for_scope(self.root, self.source, boundary_sha256=self.digest)
        self.frozen = MAP.RangeBudget(self.root / MAP.BUDGET_FILENAME, MAP.SOURCE_URL, self.digest)
        self.assertEqual(self.generic.path, self.frozen.path)
        self.assertEqual(self.generic.lock_path, self.frozen.lock_path)

    def test_alternating_producers_share_bytes_requests_etag_total_and_interrupted_reservation(self):
        self.frozen.initialize_from_seed()
        audit = self.folder / "fake.jsonl"
        for i in range(3):
            proxy = (MAP.StrictRangeProxy(MAP.SOURCE_URL, MAP.SOURCE_BYTES, audit, budget=self.frozen) if i == 1
                     else self.region.BoundedRangeProxy(self.source, audit, boundary_sha256=self.digest,
                                                        budget_dir=self.root))
            start = 4 * i
            response = io.BytesIO(b"abcd")
            response.status = 206
            response.headers = {"Content-Range": f"bytes {start}-{start+3}/{MAP.SOURCE_BYTES}", "ETag": ' "A" '}
            with patch.object(proxy.opener, "open", return_value=response) as contacted:
                if i == 1:
                    self.assertEqual(proxy.fetch_segment(start, start+3, [start, start+3]), b"abcd")
                else:
                    self.assertEqual(proxy.fetch_segment(start, start+3), (b"abcd", MAP.SOURCE_BYTES))
                if i:
                    self.assertEqual(contacted.call_args.args[0].get_header("If-match"), '"A"')
            snap = proxy.snapshot()
            self.assertEqual(snap["reserved_bytes"], MAP.BUDGET_BASELINE + start + 4)
            self.assertEqual(snap["body_bytes_read"], start + 4)
            self.assertEqual(snap["requests"], i + 1)
            self.assertEqual((snap["strong_etag"], snap["total_length"]), ('"A"', MAP.SOURCE_BYTES))
        # Reserve everything still available in another process and stop before its HTTP call.
        child = """
import importlib.util, os, pathlib, sys
spec = importlib.util.spec_from_file_location("zj", sys.argv[1])
zj = importlib.util.module_from_spec(spec)
spec.loader.exec_module(zj)
b = zj.RangeBudget(pathlib.Path(sys.argv[2]), zj.SOURCE_URL, sys.argv[3])
b.reserve(zj.TRANSFER_LIMIT - b.snapshot()["reserved_bytes"])
os._exit(17)
"""
        result = subprocess.run([sys.executable, "-I", "-B", "-c", child, str(SCRIPT),
                                 str(self.generic.path), self.digest], capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 17, result.stderr)
        with patch.object(proxy.opener, "open") as contacted, self.assertRaises(RuntimeError):
            proxy.fetch_segment(0, 0)
        contacted.assert_not_called()
        self.assertEqual(self.generic.snapshot()["reserved_bytes"], MAP.TRANSFER_LIMIT)
        self.assertEqual(self.generic.snapshot()["body_bytes_read"], 12)
        self.assertEqual(self.generic.snapshot()["requests"], 4)

    def test_missing_ledger_or_lock_and_invalid_seed_never_contact_upstream(self):
        def reject():
            with patch.object(self.region, "build_opener") as generic, patch.object(MAP, "build_opener") as frozen:
                with self.assertRaises(ValueError):
                    self.region.BoundedRangeProxy(self.source, self.folder / "one.jsonl",
                                                   budget_dir=self.root, boundary_sha256=self.digest)
                with self.assertRaises(ValueError):
                    MAP.StrictRangeProxy(MAP.SOURCE_URL, MAP.SOURCE_BYTES, self.folder / "two.jsonl", budget=self.frozen)
                generic.assert_not_called()
                frozen.assert_not_called()

        reject()
        corrupt = self.folder / "seed.json"
        corrupt.write_bytes(self.region.BUDGET_SEED_PATH.read_bytes() + b" ")
        with patch.object(self.region, "BUDGET_SEED_PATH", corrupt), self.assertRaisesRegex(ValueError, "SHA-256"):
            self.frozen.initialize_from_seed()
        self.assertFalse(self.root.exists())
        self.generic.initialize_from_seed()
        self.frozen.reserve(4)
        for part in (self.generic.lock_path, self.generic.path):
            original = part.read_bytes()
            part.unlink()
            reject()
            with self.assertRaises(ValueError):
                self.generic.initialize_from_seed()
            self.assertFalse(part.exists())
            part.write_bytes(b"")
            reject()
            part.write_bytes(original)
        self.assertEqual(self.frozen.snapshot()["reserved_bytes"], MAP.BUDGET_BASELINE + 4)

    def _old_ledgers(self, generic, zhejiang):
        generic.parent.mkdir(exist_ok=True, parents=True)
        zhejiang.parent.mkdir(exist_ok=True, parents=True)
        common = dict(schema=1, source_url=MAP.SOURCE_URL, limit_bytes=MAP.TRANSFER_LIMIT,
                      etag_observed=True, observed_etag='"A"', strong_etag='"A"')
        generic.write_text(json.dumps(dict(common, source_id=self.generic.scope["source_id"],
                                           bbox_hash=self.generic.scope["bbox_hash"],
                                           reserved_bytes=MAP.BUDGET_BASELINE + 12, request_count=3,
                                           body_bytes_read=11)), encoding="utf-8")
        generic.with_suffix(".json.lock").write_bytes(b"\0")
        # The earlier Zhejiang schema recorded reservations but did not measure the read counter.
        zhejiang.write_text(json.dumps(dict(common, region_sha256=self.digest, baseline_bytes=MAP.BUDGET_BASELINE,
                                            reserved_bytes=MAP.BUDGET_BASELINE + 4, reservation_count=1,
                                            seed_evidence=self.seed)), encoding="utf-8")
        zhejiang.with_suffix(".json.lock").write_bytes(b"")

    def test_migrate_both_previous_defaults_exactly_once_and_detect_stale_writer(self):
        old_generic = self.folder / "map-budget/range-budget-20261109-04f0926a00eb-fafd8dc3837a.json"
        old_zhejiang = self.folder / "staging/maps/range-budget-20261109-511dcd77251c.json"
        self._old_ledgers(old_generic, old_zhejiang)
        original = old_generic.read_bytes(), old_zhejiang.read_bytes()
        with patch.object(self.region, "WORK", self.folder), \
                patch.object(self.region, "DEFAULT_BUDGET_DIR", old_generic.parent):
            first = self.region.PersistentRangeBudget.for_scope(None, self.source, region_id="zhejiang")
            second = MAP.RangeBudget(old_zhejiang, MAP.SOURCE_URL, self.digest)
            self.assertEqual(first.path, old_zhejiang.parent / MAP.BUDGET_FILENAME)
            self.assertEqual(first.lock_path, second.lock_path)
            with self.assertRaises(ValueError):
                second.initialize_from_seed()
            merged = first.migrate_legacy()
            self.assertEqual(merged["reserved_bytes"], MAP.BUDGET_BASELINE + 16)
            self.assertEqual(merged["requests"], 4)
            self.assertEqual(merged["body_bytes_read"], 11)
            self.assertEqual(merged["legacy_unmeasured_reserved_bytes"], 4)
            self.assertEqual(merged["strong_etag"], '"A"')
            self.assertEqual(merged["total_length"], MAP.SOURCE_BYTES)
            second.reserve(2)
            self.assertEqual(first.snapshot()["reserved_bytes"], MAP.BUDGET_BASELINE + 18)
            with self.assertRaises(ValueError):
                second.migrate_legacy()
            self.assertEqual((old_generic.read_bytes(), old_zhejiang.read_bytes()), original)
            old_zhejiang.write_bytes(original[1] + b" ")
            with self.assertRaisesRegex(ValueError, "legacy"):
                first.reserve(1)

    def test_legacy_conflict_damage_or_combined_overrun_preserves_both_originals(self):
        old_generic = self.root / "range-budget-20261109-04f0926a00eb-fafd8dc3837a.json"
        old_zhejiang = self.root / "range-budget-20261109-511dcd77251c.json"
        self._old_ledgers(old_generic, old_zhejiang)
        good = json.loads(old_generic.read_bytes())
        for bad in (b"{", b"{}", json.dumps(dict(good, reserved_bytes=MAP.TRANSFER_LIMIT)).encode(),
                    json.dumps(dict(good, observed_etag='"B"', strong_etag='"B"')).encode(),
                    json.dumps(dict(good, observed_etag='W/"A"', strong_etag=None)).encode(),
                    json.dumps(dict(good, body_bytes_read=13)).encode(),
                    json.dumps(dict(good, request_count=True)).encode()):
            with self.subTest(bad=bad):
                old_generic.write_bytes(bad)
                with self.assertRaises(ValueError):
                    self.frozen.migrate_legacy()
                self.assertEqual(old_generic.read_bytes(), bad)
                self.assertFalse(self.frozen.path.exists())
                self.assertFalse(self.frozen.lock_path.exists())

    def test_interrupted_legacy_migration_retries_only_with_the_same_sources(self):
        old_generic = self.root / "range-budget-20261109-04f0926a00eb-fafd8dc3837a.json"
        old_zhejiang = self.root / "range-budget-20261109-511dcd77251c.json"
        self._old_ledgers(old_generic, old_zhejiang)
        original = old_generic.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("disk fault")), self.assertRaises(OSError):
            self.frozen.migrate_legacy()
        self.assertFalse(self.generic.path.exists())
        with self.assertRaises(ValueError):
            self.generic.reserve(1)
        old_generic.write_bytes(original + b" ")
        with self.assertRaises(ValueError):
            self.generic.migrate_legacy()
        old_generic.write_bytes(original)
        self.generic.migrate_legacy()
        self.assertEqual(self.frozen.reserve(1)["reserved_bytes"], MAP.BUDGET_BASELINE + 17)
        self.frozen.path.unlink()
        with self.assertRaises(ValueError):
            self.generic.migrate_legacy()


@unittest.skipUnless(sys.platform == "win32", "Windows persistent byte-range lock regressions")
class PersistentBudgetTests(unittest.TestCase):
    def test_portable_ledger_is_explicit_once_and_stays_in_staging(self):
        staging = self.folder / "临时 空格"
        destination = self.folder / "output"
        command = [sys.executable, "-B", str(SCRIPT), "--staging", str(staging), "--destination", str(destination),
                   "--budget-dir", str(staging)]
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
        command = [str(SCRIPT), "--staging", str(self.folder / "stage"), "--destination", str(self.folder / "out"),
                   "--budget-dir", str(self.folder / "ledger")]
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
        self.path = self.budget().path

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
                with caught.exception as error:
                    self.assertEqual(error.code, 429)
                    self.assertIn(b"Cumulative Range budget exceeded.", error.read())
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
