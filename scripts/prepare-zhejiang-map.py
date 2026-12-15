"""Build the approved Zhejiang z0-15 PMTiles cutout using HTTP Range requests."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
import zipfile


PROJECT = Path(__file__).resolve().parents[1]
WORK = PROJECT / ".ke"
SOURCE_URL = "https://build.protomaps.com/20261109.pmtiles"
SOURCE_BYTES = 139_407_008_771
SOURCE_BLAKE3 = "486b01339886dc58b27f2ee70ee74badece550a8a0f4da980a67e9a9252d84a7"
TOOL_URL = "https://github.com/protomaps/go-pmtiles/releases/download/v1.31.2/go-pmtiles_1.31.2_Windows_x86_64.zip"
TOOL_BYTES = 17_842_310
TOOL_SHA256 = "a658baa4d7e55020aef6ca17bd9ff9faa1582671266b36f58c52db0ac8e785a1"
MAX_OUTPUT = 30_000_000_000
TRANSFER_LIMIT = 1024**3
SEGMENT_BYTES = 1024**2
BUDGET_BASELINE = 88_279_012
BUDGET_FILENAME = "range-budget-20261109-511dcd77251c.json"
BUDGET_SEED_SHA256 = "1e3d8e256063ffc77535e6e3fd77716cdc1f3aa7fe5963450be744f31c31617c"
RESERVE = 5 * 1024**3
LICENSES = [
    ("LICENSE-go-pmtiles.txt", "https://raw.githubusercontent.com/protomaps/go-pmtiles/v1.31.2/LICENSE",
     1457, "9500fb7d824af20acfb30e32e8350d98ba60525610a91008e91fd83e16da7bb5"),
]
SOURCE_DOCUMENTS = [
    ("LICENSE-ODbL", "Open Data Commons Open Database License (ODbL) v1.0",
     "https://opendatacommons.org/licenses/odbl/1.0/index.html",
     51176, "b8d8aebb21bf405f93f6e21bbf0d8f0a749844f9812ec58692f189add6402b47", "section", None),
    ("SOURCE-Protomaps", "Basemap Downloads | Protomaps Docs",
     "https://docs.protomaps.com/basemaps/downloads",
     28534, "b39402026bb93df4921e2c4a243598238838dfded9e350630a3e3a518a3a7c01", "main", None),
    ("SOURCE-OpenStreetMap-copyright", "Copyright and License | OpenStreetMap",
     "https://www.openstreetmap.org/copyright",
     21314, "6d4bdaf1f27ff1f25fa5527bde785049c2f1db1aabd4fcab08f338d874df28cd", "div", ("lang", "en")),
    ("LICENSE-NaturalEarth-terms", "Terms of Use | Natural Earth",
     "https://www.naturalearthdata.com/about/terms-of-use/",
     38013, "a4168336d2d6961c89cbf2e341cec26d729008c030b324e01ded1b4ccb86533f", "div", ("class", "entry")),
]


class DocumentText(HTMLParser):
    """Extract one locked document subtree while retaining visible text order."""

    BLOCK_TAGS = {"br", "div", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "p", "section", "blockquote", "tr"}

    def __init__(self, root_tag, root_attribute):
        super().__init__(convert_charrefs=True)
        self.root_tag = root_tag
        self.root_attribute = root_attribute
        self.depth = 0
        self.complete = False
        self.suppressed = 0
        self.parts = []
        self.original_text = []

    def handle_starttag(self, tag, attrs):
        if self.complete:
            return
        if not self.depth:
            if tag != self.root_tag or (self.root_attribute and self.root_attribute not in attrs):
                return
            self.depth = 1
        elif tag == self.root_tag:
            self.depth += 1
        if tag in {"script", "style", "noscript", "iframe"}:
            self.suppressed += 1
        if tag in self.BLOCK_TAGS and not self.suppressed:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if not self.depth:
            return
        if tag in {"script", "style", "noscript", "iframe"}:
            self.suppressed -= 1
        if tag in self.BLOCK_TAGS and not self.suppressed:
            self.parts.append("\n")
        if tag == self.root_tag:
            self.depth -= 1
            if not self.depth:
                self.complete = True

    def handle_data(self, data):
        if self.depth and not self.suppressed:
            self.parts.append(data)
            self.original_text.append(data)

    def text(self):
        if not self.complete or not self.original_text:
            raise ValueError("Locked source document subtree is missing or incomplete.")
        body = "\n".join(line.strip() for line in "".join(self.parts).splitlines())
        body = re.sub(r"\n{3,}", "\n\n", body).strip() + "\n"
        if "".join(body.split()) != "".join("".join(self.original_text).split()):
            raise ValueError("Plain-text extraction changed source characters or their order.")
        return body


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class RangeBudget:
    """Commit reservations across processes before any upstream request starts."""

    def __init__(self, path, source_url, region_sha256, limit=TRANSFER_LIMIT, baseline=BUDGET_BASELINE):
        if type(limit) is not int or not 0 < limit <= TRANSFER_LIMIT:
            raise ValueError("Persistent budget limit must be at most 1 GiB.")
        if type(baseline) is not int or not 0 <= baseline <= limit:
            raise ValueError("Persistent budget baseline is invalid.")
        self.path = path
        self.lock_path = path.with_suffix(path.suffix + ".lock")
        self.scope = {"source_url": source_url, "region_sha256": region_sha256,
                      "limit_bytes": limit, "baseline_bytes": baseline}
        self.thread_lock = threading.Lock()

    @contextmanager
    def transaction(self):
        import msvcrt
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.thread_lock:
            with self.lock_path.open("a+b") as handle:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

    def read_locked(self):
        if not self.path.is_file():
            raise ValueError(f"Persistent range budget is missing; automatic reset is forbidden: {self.path}")
        state = json.loads(self.path.read_text(encoding="utf-8"))
        if type(state.get("schema")) is not int or state["schema"] != 1 or any(state.get(key) != value for key, value in self.scope.items()):
            raise ValueError("Persistent range budget has a different source, region, schema or limit.")
        used = state.get("reserved_bytes")
        if type(used) is not int or not self.scope["baseline_bytes"] <= used <= self.scope["limit_bytes"]:
            raise ValueError("Persistent range budget counter is invalid; no network request is permitted.")
        if type(state.get("etag_observed")) is not bool:
            raise ValueError("Persistent range source identifier state is invalid.")
        etag = state.get("observed_etag")
        if etag is not None and (not isinstance(etag, str) or not re.fullmatch(r'(W/)?"[\x21\x23-\x7e\x80-\xff]*"', etag)):
            raise ValueError("Persistent range source ETag is invalid.")
        strong = etag if etag and not etag.startswith("W/") else None
        if state.get("strong_etag") != strong:
            raise ValueError("Persistent range strong ETag is inconsistent.")
        if not state["etag_observed"] and etag is not None:
            raise ValueError("Persistent range source observation is inconsistent.")
        if type(state.get("reservation_count")) is not int or state["reservation_count"] < 0:
            raise ValueError("Persistent range reservation count is invalid.")
        return state

    def commit_locked(self, state):
        with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".range-budget-", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write((json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.close()
                temporary.unlink(missing_ok=True)
                raise
        try:
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def initialize_once(self, evidence):
        with self.transaction():
            if self.path.exists():
                raise ValueError("Persistent budget already exists and will be preserved.")
            if type(self.scope["baseline_bytes"]) is not int or not 0 <= self.scope["baseline_bytes"] <= self.scope["limit_bytes"]:
                raise ValueError("Budget baseline is outside the approved limit.")
            state = {"schema": 1, **self.scope, "reserved_bytes": self.scope["baseline_bytes"],
                     "etag_observed": False, "observed_etag": None, "strong_etag": None,
                     "seed_evidence": evidence, "reservation_count": 0}
            with self.path.open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
                stream.flush()
                os.fsync(stream.fileno())

    def snapshot(self):
        with self.transaction():
            return self.read_locked()

    def reserve(self, length):
        if type(length) is not int or length <= 0:
            raise ValueError("A reservation must be a positive integer byte count.")
        with self.transaction():
            state = self.read_locked()
            if state["reserved_bytes"] + length > state["limit_bytes"]:
                raise RuntimeError("The persistent 1 GiB range budget would be exceeded.")
            state["reserved_bytes"] += length
            state["reservation_count"] += 1
            state["updated_at_utc"] = datetime.now(timezone.utc).isoformat()
            self.commit_locked(state)
            return state

    def observe_etag(self, etag):
        with self.transaction():
            state = self.read_locked()
            if state["etag_observed"]:
                if state["observed_etag"] != etag:
                    raise ValueError("The locked upstream source identifier changed.")
            else:
                state.update({"etag_observed": True, "observed_etag": etag,
                              "strong_etag": etag if etag and not etag.startswith("W/") else None})
                self.commit_locked(state)
            return state


class RetryableRangeError(RuntimeError):
    pass


class StrictRangeProxy:
    """Expose one upstream object with pre-reserved, bounded closed ranges."""

    def __init__(self, source_url, source_bytes, audit_path, limit=TRANSFER_LIMIT,
                 budget=None, segment_bytes=SEGMENT_BYTES, timeout=30):
        if type(limit) is not int or not 0 < limit <= TRANSFER_LIMIT:
            raise ValueError("A range proxy limit must be at most 1 GiB.")
        if type(segment_bytes) is not int or not 0 < segment_bytes <= SEGMENT_BYTES:
            raise ValueError("An upstream segment must be at most 1 MiB.")
        self.source_url = source_url
        self.source_bytes = source_bytes
        self.limit = limit
        self.audit_path = audit_path
        self.lock = threading.Lock()
        self.budget = budget
        initial = budget.snapshot() if budget is not None else {}
        if initial and (initial["source_url"] != source_url or initial["limit_bytes"] != limit):
            raise ValueError("The proxy and persistent budget refer to different sources or limits.")
        self.reserved_at_start = initial.get("reserved_bytes", 0)
        self.reserved = self.reserved_at_start
        self.reserved_this_run = 0
        self.bytes_read = 0
        self.downstream_bytes = 0
        self.segment_bytes = segment_bytes
        self.timeout = timeout
        self.segment_slots = threading.BoundedSemaphore(4)
        self.active_segments = 0
        self.peak_segments = 0
        self.etag_observed = initial.get("etag_observed", False)
        self.observed_etag = initial.get("observed_etag")
        self.strong_etag = initial.get("strong_etag")
        self.records = []
        self.error = None
        self.server = None
        self.thread = None
        self.audit = None
        self.connections = []
        self.active_sockets = set()
        self.downstream_sockets = set()
        owner = self
        tls_context = ssl.create_default_context()

        def tracked(connection_type):
            class Connection(connection_type):
                def getresponse(connection):
                    with owner.lock:
                        if connection.sock is not None:
                            owner.active_sockets.add(connection.sock)
                    return super().getresponse()

            def create(*arguments, **keywords):
                connection = Connection(*arguments, **keywords)
                with owner.lock:
                    owner.connections.append(connection)
                return connection
            return create

        class TrackedHTTP(HTTPHandler):
            def http_open(self, request):
                return self.do_open(tracked(HTTPConnection), request)

        class TrackedHTTPS(HTTPSHandler):
            def https_open(self, request):
                return self.do_open(tracked(HTTPSConnection), request, context=tls_context)

        handlers = [NoRedirect(), TrackedHTTP(), TrackedHTTPS()]
        if source_url.startswith("http://127.0.0.1:"):
            handlers.append(ProxyHandler({}))
        self.opener = build_opener(*handlers)

    def reserve(self, length):
        if self.budget is not None:
            self.ensure_ok()
            committed = self.budget.reserve(length)
            with self.lock:
                self.reserved = max(self.reserved, committed["reserved_bytes"])
                self.reserved_this_run += length
            return committed
        with self.lock:
            if self.error:
                raise RuntimeError(self.error)
            if self.reserved + length > self.limit:
                self.error = "The 1 GiB cumulative upstream range budget would be exceeded."
                raise RuntimeError(self.error)
            self.reserved += length
            self.reserved_this_run += length
            return {"reserved_bytes": self.reserved, "strong_etag": self.strong_etag}

    def observe_etag(self, etag):
        if etag is not None and not re.fullmatch(r'(W/)?"[\x21\x23-\x7e\x80-\xff]*"', etag):
            raise ValueError("The upstream ETag header is malformed.")
        if self.budget is not None:
            committed = self.budget.observe_etag(etag)
            with self.lock:
                self.etag_observed = committed["etag_observed"]
                self.observed_etag = committed["observed_etag"]
                self.strong_etag = committed["strong_etag"]
            return
        with self.lock:
            if self.etag_observed and self.observed_etag != etag:
                raise ValueError("The locked upstream source identifier changed.")
            self.etag_observed = True
            self.observed_etag = etag
            self.strong_etag = etag if etag and not etag.startswith("W/") else None

    @contextmanager
    def segment_slot(self):
        with self.segment_slots:
            self.ensure_ok()
            with self.lock:
                self.active_segments += 1
                self.peak_segments = max(self.peak_segments, self.active_segments)
            try:
                yield
            finally:
                with self.lock:
                    self.active_segments -= 1

    def fail(self, message, exclude_downstream=None):
        with self.lock:
            if self.error is None:
                self.error = message
        self.cancel_active(exclude_downstream)

    def cancel_active(self, exclude_downstream=None):
        with self.lock:
            sockets = list(self.active_sockets)
            sockets.extend(connection.sock for connection in self.connections if connection.sock is not None)
            sockets.extend(connection for connection in self.downstream_sockets if connection is not exclude_downstream)
        for active in sockets:
            try:
                active.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            # Detach before closing the owned descriptor. This interrupts a
            # Windows blocking recv without waiting for BufferedReader's lock,
            # and subsequent response cleanup cannot close a reused descriptor.
            try:
                descriptor = active.detach()
                if descriptor >= 0:
                    socket.close(descriptor)
            except OSError as error:
                with self.lock:
                    self.error = self.error or f"Could not close an owned upstream socket: {error}"

    def record(self, item):
        with self.lock:
            self.bytes_read += item["body_bytes_read"]
            self.records.append(item)
            self.audit.write(json.dumps(item, ensure_ascii=False) + "\n")
            self.audit.flush()

    def ensure_ok(self):
        if self.error:
            raise RuntimeError(self.error)

    def snapshot(self):
        with self.lock:
            return {"limit_bytes": self.limit, "reserved_bytes": self.reserved,
                    "reserved_at_start_bytes": self.reserved_at_start,
                    "reserved_this_run_bytes": self.reserved_this_run,
                    "body_bytes_read": self.bytes_read, "request_count": len(self.records),
                    "downstream_bytes_written": self.downstream_bytes,
                    "max_segment_bytes": self.segment_bytes, "parallel_segment_limit": 4,
                    "peak_segments_in_flight": self.peak_segments, "retry_limit": 1,
                    "observed_etag": self.observed_etag, "strong_etag": self.strong_etag,
                    "failure": self.error, "audit_file": self.audit_path.name,
                    "policy": "Closed segments <=1 MiB; complete validation before forwarding; reserve before each attempt; no refunds or redirects; strict 206, Content-Range and stable source identifier."}

    def fetch_once(self, start, end, client_range, attempt):
        length = end - start + 1
        if not 0 < length <= self.segment_bytes:
            raise ValueError("The upstream request exceeds the segment limit.")
        item = {"range": [start, end], "client_range": client_range, "attempt": attempt,
                "reserved_bytes": 0, "upstream_status": None, "content_range": None,
                "body_bytes_read": 0, "validated_body_bytes": 0}
        upstream = None
        buffer = None
        header_validated = False
        try:
            committed = self.reserve(length)
            item["reserved_bytes"] = length
            item["budget_total_after_reservation"] = committed["reserved_bytes"]
            self.ensure_ok()
            request = Request(self.source_url, headers={"Range": f"bytes={start}-{end}",
                              "Accept-Encoding": "identity", "User-Agent": "KnowledgeEmber-map-builder/0.1"})
            if committed.get("strong_etag"):
                request.add_header("If-Match", committed["strong_etag"])
            upstream = self.opener.open(request, timeout=self.timeout)
            item["upstream_status"] = upstream.status
            item["content_range"] = upstream.headers.get("Content-Range")
            item["etag"] = upstream.headers.get("ETag")
            expected = f"bytes {start}-{end}/{self.source_bytes}"
            if upstream.status != 206 or item["content_range"] != expected:
                raise ValueError(f"Upstream rejected closed range policy: status {upstream.status}, Content-Range {item['content_range']!r}.")
            declared_length = upstream.headers.get("Content-Length")
            if declared_length is not None and declared_length != str(length):
                raise ValueError("Upstream Content-Length differs from the requested range.")
            self.observe_etag(item["etag"])
            header_validated = True
            buffer = bytearray(length)
            received = 0
            while received < length:
                self.ensure_ok()
                chunk = upstream.read1(min(65536, length - received))
                if not chunk:
                    raise RetryableRangeError(f"Upstream short read with {length - received} bytes missing.")
                buffer[received:received + len(chunk)] = chunk
                received += len(chunk)
                item["body_bytes_read"] += len(chunk)
            item["validated_body_bytes"] = length
            return buffer
        except Exception as error:
            if upstream is not None:
                upstream.close()
                upstream = None
            if isinstance(error, HTTPError):
                item["upstream_status"] = error.code
                error.close()
            item["error"] = str(error)
            retryable = (isinstance(error, (RetryableRangeError, TimeoutError))
                         or isinstance(error, URLError) and isinstance(error.reason, TimeoutError)
                         or header_validated and isinstance(error, (OSError, HTTPException)))
            item["retryable"] = retryable
            buffer = None
            if retryable:
                raise RetryableRangeError(str(error)) from None
            raise
        finally:
            if upstream is not None:
                upstream.close()
            self.record(item)

    def fetch_segment(self, start, end, client_range):
        for attempt in (1, 2):
            try:
                return self.fetch_once(start, end, client_range, attempt)
            except RetryableRangeError:
                if attempt == 2:
                    raise

    def __enter__(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *arguments):
                pass

            def do_GET(self):
                range_header = self.headers.get("Range", "")
                interval = re.fullmatch(r"bytes=(0|[1-9][0-9]*)-(0|[1-9][0-9]*)", range_header) if len(range_header) < 80 else None
                if self.path != "/20261109.pmtiles" or not interval:
                    self.send_error(416, "A single closed byte range is required.")
                    return
                start, end = map(int, interval.groups())
                if start > end or end >= owner.source_bytes:
                    self.send_error(416, "Byte range is outside the locked source.")
                    return
                length = end - start + 1
                headers_sent = False
                with owner.lock:
                    owner.downstream_sockets.add(self.connection)
                try:
                    for offset in range(start, end + 1, owner.segment_bytes):
                        segment_end = min(offset + owner.segment_bytes - 1, end)
                        with owner.segment_slot():
                            buffer = owner.fetch_segment(offset, segment_end, [start, end])
                            try:
                                owner.ensure_ok()
                                if not headers_sent:
                                    self.send_response(206)
                                    self.send_header("Content-Type", "application/octet-stream")
                                    self.send_header("Content-Range", f"bytes {start}-{end}/{owner.source_bytes}")
                                    self.send_header("Content-Length", str(length))
                                    self.send_header("Accept-Ranges", "bytes")
                                    if owner.observed_etag is not None:
                                        self.send_header("ETag", owner.observed_etag)
                                    self.end_headers()
                                    headers_sent = True
                                self.wfile.write(buffer)
                                self.wfile.flush()
                                with owner.lock:
                                    owner.downstream_bytes += len(buffer)
                            finally:
                                del buffer
                except Exception as error:
                    owner.fail(str(error), exclude_downstream=self.connection)
                    if not headers_sent and self.connection.fileno() >= 0:
                        try:
                            self.send_error(502, "The bounded source request failed.")
                        except ConnectionError:
                            # A parallel budget failure can close this client first.
                            pass
                    self.close_connection = True
                finally:
                    with owner.lock:
                        owner.downstream_sockets.discard(self.connection)

        self.audit = self.audit_path.open("x", encoding="utf-8")
        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            self.server.daemon_threads = False
            self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self.thread.start()
        except BaseException:
            if self.server is not None:
                self.server.server_close()
            self.audit.close()
            raise
        self.url = f"http://127.0.0.1:{self.server.server_port}/20261109.pmtiles"
        return self

    def __exit__(self, exception_type, exception, traceback):
        if exception is not None:
            self.fail(str(exception))
        self.server.shutdown()
        self.cancel_active()
        self.server.server_close()
        self.thread.join()
        self.audit.close()
        stats = self.audit_path.with_suffix(".summary.json")
        stats.write_text(json.dumps(self.snapshot(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def matches(path, size, sha256):
    return path.is_file() and path.stat().st_size == size and digest(path) == sha256


def checked_copy(source, output, size, sha256):
    if output.exists():
        if matches(output, size, sha256):
            return
        raise ValueError(f"Existing file differs and was preserved: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".ke-map-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            with source.open("rb") as read:
                shutil.copyfileobj(read, stream)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        if not matches(temporary, size, sha256):
            raise ValueError(f"Copied file failed verification: {source}")
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def prepare_locks(staging, destination):
    paths = {staging / "prepare-map.lock", destination.parent / f".{destination.name}.prepare-map.lock"}
    acquired = []
    try:
        for path in sorted(paths, key=lambda item: str(item).casefold()):
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                handle = path.open("x", encoding="ascii")
            except FileExistsError as error:
                raise OSError(f"Another map preparation or interrupted run holds {path}") from error
            acquired.append((path, handle))
            handle.write(str(os.getpid()))
            handle.flush()
        yield
    finally:
        for path, handle in reversed(acquired):
            handle.close()
            path.unlink(missing_ok=True)


def fixed_download(url, output, size, sha256):
    if output.exists():
        if matches(output, size, sha256):
            return
        raise ValueError(f"Existing file failed verification and was preserved: {output}")
    partial = output.with_suffix(output.suffix + ".part")
    if partial.exists() and not matches(partial, size, sha256):
        partial.rename(partial.with_name(partial.name + f".failed-{time.time_ns()}"))
    if not partial.exists():
        subprocess.run([
            "curl.exe", "--disable", "--fail", "--location", "--proto", "=https",
            "--proto-redir", "=https", "--connect-timeout", "15", "--retry", "2",
            "--max-filesize", str(size), "--output", str(partial), url,
        ], check=True)
    if not matches(partial, size, sha256):
        raise ValueError(f"Downloaded file failed verification and remains in staging: {partial}")
    partial.replace(output)


def verify_source_text(folder):
    # Resolve the trusted sibling explicitly, including under python -I. The
    # default HTML path and the cumulative Range guard need no extra module.
    import importlib.util
    spec = importlib.util.spec_from_file_location("ke_map_text", Path(__file__).with_name("ke_map_text.py"))
    text = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(text)
    return text.verify(folder)


def stage_verified_source_text(folder, staging):
    records = verify_source_text(folder)
    if [(r["file"], r["title"], r["source"]) for r in records] != [
            (stem + ".txt", title, url) for stem, title, url, *_ in SOURCE_DOCUMENTS]:
        raise ValueError("Frozen text and map source identities differ.")
    for record in records:
        name = record["file"]
        target = staging / name
        if target.is_symlink() or target.resolve() != target.absolute():
            raise ValueError(f"Invalid staging path for frozen source text: {name}")
        checked_copy(folder / name, target, record["bytes"], record["sha256"])
        record.update(source_kind="frozen-visible-text", html_snapshot_verified=False,
                      transformation="Verified UTF-8 title, URL and visible text against frozen file and body SHA-256.")
    return records


def license_records(staging, verified_text=None):
    records = []
    for name, url, size, sha256 in LICENSES:
        fixed_download(url, staging / name, size, sha256)
        records.append({"file": name, "source": url, "bytes": size, "sha256": sha256})
    if verified_text is not None:
        for record in verified_text:
            if not matches(staging / record["file"], record["bytes"], record["sha256"]):
                raise ValueError(f"Staged source text changed: {record['file']}")
        return records + verified_text
    for stem, title, url, size, sha256, root_tag, root_attribute in SOURCE_DOCUMENTS:
        raw = staging / (stem + ".html")
        fixed_download(url, raw, size, sha256)
        parser = DocumentText(root_tag, root_attribute)
        parser.feed(raw.read_text(encoding="utf-8"))
        parser.close()
        body = parser.text()
        data = (title + "\n" + url + "\n\n" + body).encode("utf-8")
        target = staging / (stem + ".txt")
        text_hash = hashlib.sha256(data).hexdigest()
        if target.exists() and not matches(target, len(data), text_hash):
            raise ValueError(f"Existing plain-text source differs and was preserved: {target}")
        if not target.exists():
            target.write_bytes(data)
        records.append({"file": target.name, "source": url, "bytes": len(data), "sha256": text_hash,
                        "source_snapshot": {"file": raw.name, "bytes": size, "sha256": sha256,
                                            "location": "production staging archive"},
                        "transformation": "Visible document text in original order; HTML entities decoded and whitespace normalized",
                        "body_text_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest()})
    return records


def run_recorded(command, log_path, environment, proxy=None):
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=environment)
    try:
        output, _ = process.communicate()
    except BaseException:
        process.kill()
        process.wait()
        raise
    log_path.write_bytes(output)
    text = output.decode("utf-8", errors="replace")
    print(text, flush=True)
    if proxy is not None:
        proxy.ensure_ok()
    if process.returncode:
        raise RuntimeError(f"PMTiles exited {process.returncode}; see {log_path}")
    return text


def extract_guarded(command, output, log_path, environment, proxy):
    with log_path.open("wb") as log:
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=environment)
        try:
            while process.poll() is None:
                proxy.ensure_ok()
                if output.exists() and output.stat().st_size > MAX_OUTPUT:
                    raise RuntimeError("Map exceeded the 30 GB review limit. Consult the design owner before retrying.")
                if shutil.disk_usage(output.parent).free < RESERVE:
                    raise OSError("Less than 5 GiB free. Extraction stopped with the partial file preserved.")
                time.sleep(1)
            if process.returncode:
                raise RuntimeError(f"PMTiles extraction exited {process.returncode}; see {log_path}")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    proxy.ensure_ok()
    if output.stat().st_size > MAX_OUTPUT:
        raise RuntimeError("Map exceeded the 30 GB review limit. Consult the design owner before publishing.")
    if shutil.disk_usage(output.parent).free < RESERVE:
        raise OSError("Less than 5 GiB free after extraction. The partial file was preserved.")


def verified_publication(destination, region_info, partial):
    final = destination / "zhejiang-20261109-z0-15.pmtiles"
    manifest_path = destination / "map-manifest.json"
    pending_manifest = destination / "map-manifest.json.pending"
    if not final.exists() and not pending_manifest.exists():
        if manifest_path.exists():
            raise ValueError("Existing manifest has no corresponding map and was preserved.")
        if destination.exists() and any(destination.iterdir()):
            raise ValueError("Existing output directory has unmanaged files and was preserved.")
        return False
    candidate = manifest_path if manifest_path.exists() else pending_manifest
    if not candidate.is_file():
        raise ValueError("Existing map has no verification manifest and was preserved.")
    old = json.loads(candidate.read_text(encoding="utf-8"))
    if (old["boundary"]["sha256"] != region_info["sha256"] or old["source"]["url"] != SOURCE_URL
            or old["source"]["version"] != "4.15.2" or old["zooms"] != [0, 15]
            or old["tool"]["zip_sha256"] != TOOL_SHA256):
        raise ValueError("Existing map uses another locked source, boundary, tool or zoom range.")
    guard = old["source"].get("range_guard", {})
    if (guard.get("limit_bytes") != TRANSFER_LIMIT or guard.get("failure") is not None
            or not 0 <= guard.get("body_bytes_read", -1) <= guard.get("reserved_bytes", -1) <= TRANSFER_LIMIT
            or not any(item["file"] == "range-proxy-audit.jsonl" for item in old.get("build_evidence", []))):
        raise ValueError("Existing map lacks a successful bounded-source audit and was preserved.")
    map_source = final if final.exists() else partial
    if not matches(map_source, old["output"]["bytes"], old["output"]["sha256"]):
        raise ValueError("Existing map or pending archive failed verification and was preserved.")
    records = [{"file": "zhejiang-region.geojson", **region_info}, *old["licenses"], *old.get("build_evidence", [])]
    for record in records:
        name = record["file"]
        if Path(name).name != name:
            raise ValueError("Pending publication contains an unsafe file name.")
        target = destination / name
        if not target.exists() and candidate == pending_manifest:
            staging_name = record.get("staging_file", name)
            if Path(staging_name).name != staging_name:
                raise ValueError("Pending publication contains an unsafe staging file name.")
            source = partial.parent / staging_name
            if not matches(source, record["bytes"], record["sha256"]):
                raise ValueError(f"Pending publication source is missing or differs: {staging_name}")
            checked_copy(source, target, record["bytes"], record["sha256"])
        if not matches(target, record["bytes"], record["sha256"]):
            raise ValueError(f"Existing publication failed verification and was preserved: {name}")
    if candidate == pending_manifest:
        if not final.exists():
            partial.replace(final)
        pending_manifest.replace(manifest_path)
        print("Committed the verified pending map publication.")
    print(f"Verified existing map: {final}")
    return True


def prepare(args):
    staging = args.staging
    destination = args.destination
    region_info = json.loads((PROJECT / "config/maps/zhejiang-boundary.json").read_text(encoding="utf-8"))
    region_source = PROJECT / "config/maps/zhejiang-region.geojson"
    if not matches(region_source, region_info["bytes"], region_info["sha256"]):
        raise ValueError("The locked Zhejiang boundary failed verification.")
    geometry = json.loads(region_source.read_text(encoding="utf-8"))
    if geometry["type"] != "MultiPolygon":
        raise ValueError("The approved region must be a WGS84 MultiPolygon.")
    budget = RangeBudget(staging / BUDGET_FILENAME, SOURCE_URL, region_info["sha256"])
    if args.init_budget:
        seed = PROJECT / "config/maps/map-range-budget-seed.json"
        if digest(seed) != BUDGET_SEED_SHA256:
            raise ValueError("The fixed budget seed has changed.")
        if (budget.lock_path.exists() or any(staging.glob("range-proxy-*"))
                or any(staging.glob("*.pmtiles.part*")) or any(destination.glob("*.pmtiles"))):
            raise ValueError("Range-budget initialization requires a fresh workspace. Restore any missing ledger.")
        evidence = json.loads(seed.read_text(encoding="utf-8"))
        if any(evidence.get(key) != value for key, value in budget.scope.items()):
            raise ValueError("Budget seed does not match the locked source, region or limit.")
        budget.initialize_once(evidence)
        print(f"Initialized fixed cumulative budget without downloading: {budget.path}")
        return
    region = staging / "zhejiang-region.geojson"
    if region.exists() and not matches(region, region_info["bytes"], region_info["sha256"]):
        raise ValueError(f"Existing boundary differs and was preserved: {region}")
    checked_copy(region_source, region, region_info["bytes"], region_info["sha256"])
    final = destination / "zhejiang-20261109-z0-15.pmtiles"
    partial = staging / "zhejiang-20261109-z0-15.pmtiles.part"
    if verified_publication(destination, region_info, partial):
        return
    # A missing or damaged ledger must fail before even downloading the helper ZIP.
    if not budget.path.is_file():
        raise ValueError("Missing range budget. Use --init-budget only for a new workspace, or restore the original ledger.")
    budget.snapshot()
    verified_text = None
    if args.verified_source_text is not None:
        verified_text = stage_verified_source_text(args.verified_source_text, staging)
    if shutil.disk_usage(staging).free < MAX_OUTPUT + RESERVE:
        raise OSError("Preparation requires room for the 30 GB review limit plus 5 GiB reserve.")
    tool_zip = staging / "go-pmtiles-1.31.2.zip"
    fixed_download(TOOL_URL, tool_zip, TOOL_BYTES, TOOL_SHA256)
    tool_directory = staging / "go-pmtiles-1.31.2"
    tool_directory.mkdir(exist_ok=True)
    tool = tool_directory / "pmtiles.exe"
    with zipfile.ZipFile(tool_zip) as archive:
        expected_executable = archive.read("pmtiles.exe")
        executable_hash = hashlib.sha256(expected_executable).hexdigest()
        if tool.exists() and not matches(tool, len(expected_executable), executable_hash):
            raise ValueError("Existing PMTiles executable differs from the locked ZIP.")
        if not tool.exists():
            tool.write_bytes(expected_executable)
    environment = os.environ.copy()
    for key in ("TMP", "TEMP", "TMPDIR"):
        environment[key] = str(staging)
    version = run_recorded([str(tool), "version"], staging / "tool-version.txt", environment).strip()
    audit_path = staging / f"range-proxy-{time.time_ns()}.jsonl"
    with StrictRangeProxy(SOURCE_URL, SOURCE_BYTES, audit_path, budget=budget) as proxy:
        request = Request(proxy.url, headers={"Range": "bytes=0-126"})
        with build_opener(ProxyHandler({})).open(request, timeout=90) as response:
            source_range = {"status": response.status, "content_range": response.headers.get("Content-Range"),
                            "etag": response.headers.get("ETag")}
            if len(response.read(128)) != 127:
                raise ValueError("Source header range length differs from the PMTiles v3 header.")
        source_show = run_recorded([str(tool), "show", proxy.url], staging / "source-show.txt", environment, proxy)
        if not all(text in source_show for text in ("min zoom: 0", "max zoom: 15", "clustered: true", "version 4.15.2")):
            raise ValueError("The source zooms, clustered flag or basemap version differ from the locked build.")
        source_metadata_text = run_recorded([str(tool), "show", proxy.url, "--metadata"],
                                            staging / "source-metadata.json", environment, proxy)
        source_metadata = json.loads(source_metadata_text)
        command = [str(tool), "extract", proxy.url, str(partial), f"--region={region}",
                   "--maxzoom=15", "--download-threads=4", "--overfetch=0.05"]
        estimate = run_recorded(command + ["--dry-run"], staging / "extract-estimate.txt", environment, proxy)
        archive_size = re.search(r"archive size of ([0-9.]+)\s*([kMGT]?B)", estimate)
        if not archive_size:
            raise ValueError("The fixed tool's dry run did not report an archive-size estimate.")
        estimated_bytes = float(archive_size[1]) * {"B": 1, "kB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}[archive_size[2]]
        if estimated_bytes > MAX_OUTPUT:
            raise ValueError("Dry run exceeds the 30 GB review limit. Request a design decision.")
        if args.estimate_only:
            return
        if partial.exists():
            partial.rename(partial.with_name(partial.name + f".interrupted-{time.time_ns()}"))
        print(f"Extracting the province cutout with four range-download workers. Log: {staging / 'extract.log'}", flush=True)
        extract_guarded(command, partial, staging / "extract.log", environment, proxy)
    proxy.ensure_ok()
    proxy_stats = proxy.snapshot()
    budget_snapshot = budget.snapshot()
    proxy_stats["reserved_bytes"] = budget_snapshot["reserved_bytes"]
    proxy_stats["remaining_bytes"] = TRANSFER_LIMIT - budget_snapshot["reserved_bytes"]
    proxy_stats["accounting_scope"] = "Strict-proxy cumulative reservations for this source and Zhejiang boundary"
    verification = run_recorded([str(tool), "verify", str(partial)], staging / "verify.txt", environment)
    output_show = run_recorded([str(tool), "show", str(partial)], staging / "output-show.txt", environment)
    output_header = json.loads(run_recorded([str(tool), "show", str(partial), "--header-json"],
                                             staging / "output-header.json", environment))
    if output_header["minzoom"] != 0 or output_header["maxzoom"] != 15 or "clustered: true" not in output_show:
        raise ValueError("The extracted map does not retain the approved z0-15 clustered archive.")
    output = {"file": final.name, "bytes": partial.stat().st_size, "sha256": digest(partial)}
    licensing = license_records(staging, verified_text)
    attribution_source = PROJECT / "config/maps/ATTRIBUTION.txt"
    attribution_record = {"file": attribution_source.name, "bytes": attribution_source.stat().st_size,
                          "sha256": digest(attribution_source)}
    checked_copy(attribution_source, staging / attribution_source.name,
                 attribution_record["bytes"], attribution_record["sha256"])
    audit_record = {"file": "range-proxy-audit.jsonl", "staging_file": audit_path.name,
                    "bytes": audit_path.stat().st_size, "sha256": digest(audit_path)}
    snapshot_path = staging / (audit_path.stem + "-budget.json")
    snapshot_path.write_text(json.dumps(budget_snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    budget_record = {"file": "range-budget-snapshot.json", "bytes": snapshot_path.stat().st_size,
                     "staging_file": snapshot_path.name, "sha256": digest(snapshot_path)}
    manifest = {
        "schema": 1, "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "region": "浙江省（含舟山等海岛及行政海域）", "zooms": [0, 15],
        "source": {"url": SOURCE_URL, "version": "4.15.2", "bytes": SOURCE_BYTES,
                   "published_blake3": SOURCE_BLAKE3, "full_source_hash_verified": False,
                   "access": "Strict bounded HTTP Range proxy", "range_preflight": source_range,
                   "range_guard": proxy_stats, "metadata": source_metadata},
        "boundary": region_info, "tool": {"version": version, "url": TOOL_URL,
                   "zip_bytes": TOOL_BYTES, "zip_sha256": TOOL_SHA256, "exe_sha256": executable_hash},
        "extraction": {"download_threads": 4, "overfetch": 0.05, "dry_run": estimate,
                       "verify_output": verification, "header": output_header},
        "attribution": "© OpenStreetMap contributors · Protomaps Basemap · ODbL 1.0",
        "licenses": licensing, "build_evidence": [attribution_record, audit_record, budget_record], "output": output,
    }
    destination.mkdir(parents=True, exist_ok=True)
    pending_manifest = destination / "map-manifest.json.pending"
    if pending_manifest.exists():
        raise ValueError("An existing pending publication was preserved.")
    with tempfile.NamedTemporaryFile(dir=destination, prefix=".map-manifest-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(pending_manifest)
    finally:
        temporary.unlink(missing_ok=True)
    verified_publication(destination, region_info, partial)
    print(f"Verified map ready: {final} ({output['bytes']} bytes; SHA-256 {output['sha256']})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging", type=Path, default=WORK / "staging/maps")
    parser.add_argument("--destination", type=Path, default=WORK / "assets-derived/maps")
    parser.add_argument("--verified-source-text", type=Path,
                        help="Verify and stage the four frozen ke_map_text.py TXT files instead of fetching source HTML.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--estimate-only", action="store_true")
    modes.add_argument("--init-budget", action="store_true",
                       help="Initialize the pinned cumulative budget once in a new staging directory and exit offline.")
    args = parser.parse_args()
    paths = [args.staging, args.destination]
    if any(not path.is_absolute() for path in paths):
        parser.error("Staging and derived-output paths must be absolute.")
    if any(path.absolute() != path.resolve() for path in paths):
        parser.error("Use direct paths without aliases or parent traversal.")
    args.staging, args.destination = [path.resolve() for path in paths]
    paths = [args.staging, args.destination]
    if os.name != "nt":
        parser.error("The map builder requires native Windows.")
    if args.staging.drive.casefold() != args.destination.drive.casefold():
        parser.error("Staging and destination must share a volume for atomic publication.")
    if args.staging == args.destination or args.staging in args.destination.parents or args.destination in args.staging.parents:
        parser.error("Staging and derived-output directories must be separate.")
    if any(path == Path(path.anchor) for path in paths):
        parser.error("Use dedicated directories rather than a drive root.")
    with prepare_locks(args.staging, args.destination):
        prepare(args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.CalledProcessError) as error:
        print(f"KE map preparation failed: {error}", file=sys.stderr)
        sys.exit(1)
