"""Multi-mirror resolver, RFC 5854 .meta4 parser, and hash-locked resumable fetcher for KE v0.3.

Zero third-party dependencies (Python 3.10+ standard library only). Designed to work
both inside the KE repository and inside a standalone <1 MB seed kit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import errno
import hashlib
import ipaddress
import io
import unicodedata
from functools import lru_cache, partial
import json
from http.client import HTTPResponse, IncompleteRead
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit
from urllib.request import (HTTPHandler, HTTPRedirectHandler, HTTPSHandler,
                            ProxyHandler, Request, build_opener)
import xml.etree.ElementTree as ET


CHUNK_SIZE = 1024 * 1024
DEFAULT_TIMEOUT = 45
MAX_META4_BYTES = 2 * 1024 * 1024
MAX_MD5_BYTES = 4096
USER_AGENT = "KnowledgeEmber-v0.3-MirrorClient/1.0"

DEFAULT_BLOCKED_SOURCES: tuple[dict[str, str], ...] = (
    {
        "id": "blocked-wikihow-zim",
        "pattern": "wikihow",
        "match_type": "substring_ci",
        "reason": "wikiHow ZIM archives have been permanently delisted upstream by Kiwix / publisher takedown; do not reference or attempt to fetch.",
    },
    {
        "id": "blocked-tuna-kiwix",
        "pattern": "mirrors.tuna.tsinghua.edu.cn/kiwix",
        "match_type": "substring_ci",
        "reason": "Tsinghua TUNA Kiwix mirror returns HTTP 404 (decommissioned); use lb.download.kiwix.org + .meta4 verified mirrors instead.",
    },
    {
        "id": "blocked-ustc-kiwix",
        "pattern": "mirrors.ustc.edu.cn/kiwix",
        "match_type": "substring_ci",
        "reason": "USTC Kiwix mirror returns HTTP 404 (decommissioned); use lb.download.kiwix.org + .meta4 verified mirrors instead.",
    },
    {
        "id": "blocked-bfsu-kiwix",
        "pattern": "mirrors.bfsu.edu.cn/kiwix",
        "match_type": "substring_ci",
        "reason": "BFSU Kiwix mirror returns HTTP 404 (decommissioned); use lb.download.kiwix.org + .meta4 verified mirrors instead.",
    },
)

PRESET_ORDERS: dict[str, tuple[str, ...]] = {
    "cn": (
        "lan",
        "modelscope",
        "hf_mirror",
        "kiwix_lb",
        "kiwix_meta4",
        "kiwix_wikimedia",
        "kiwix_fau",
        "kiwix_your",
        "huggingface",
        "github_direct",
        "official",
        "archive_org",
    ),
    "global": (
        "lan",
        "huggingface",
        "kiwix_lb",
        "kiwix_meta4",
        "kiwix_wikimedia",
        "kiwix_fau",
        "kiwix_your",
        "modelscope",
        "hf_mirror",
        "github_direct",
        "official",
        "archive_org",
    ),
}


class MirrorError(Exception):
    """Base error for KE mirror resolution and fetching."""


class BlockedSourceError(MirrorError):
    """Raised when a URL or asset references a permanently blocked/dead source."""


class SecurityPolicyError(MirrorError):
    """Raised when a URL, redirect, or path violates KE security boundaries."""


class VerificationUnavailableError(MirrorError):
    """Raised when an asset lacks verifiable cryptographic metadata (no silent downgrade)."""


class IntegrityError(MirrorError):
    """Raised when a downloaded or cached file fails size or cryptographic hash verification."""


class BudgetExceededError(MirrorError):
    """Raised when remaining payload bytes exceed the caller's explicit --max-bytes budget."""


@dataclass(frozen=True)
class Meta4Mirror:
    url: str
    priority: int = 100
    location: str = ""


@dataclass(frozen=True)
class Meta4Record:
    filename: str
    size_bytes: int | None
    sha256: str | None
    sha512: str | None = None
    sha1: str | None = None
    md5: str | None = None
    piece_type: str | None = None
    piece_length: int | None = None
    piece_hashes: tuple[str, ...] = ()
    mirrors: tuple[Meta4Mirror, ...] = ()


@dataclass(frozen=True)
class VerificationSpec:
    algorithm: str  # "sha256" | "sha512" | "md5" (rolling snapshots only)
    digest: str
    size_bytes: int | None
    source: str
    piece_type: str | None = None
    piece_length: int | None = None
    piece_hashes: tuple[str, ...] = ()


@dataclass
class MirrorAttempt:
    mirror_name: str
    url: str
    status: str
    detail: str = ""


@dataclass
class FetchResult:
    asset_id: str
    pool_path: Path
    cache_hit: bool
    fetched_bytes: int
    total_bytes: int
    algorithm: str
    digest: str
    mirror_used: str | None
    verification_source: str
    pieces_verified: int
    attempts: list[MirrorAttempt] = field(default_factory=list)


def _is_private_lan_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    lower = hostname.lower()
    if lower in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        addr = ipaddress.ip_address(lower)
        return addr.is_loopback or any(addr in ipaddress.ip_network(net) for net in
                                       ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
    except ValueError:
        return False


def _match_blocked_source(
    value: str,
    blocked_sources: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> None:
    """Reject any URL, asset ID, or path matching the blocked_sources blacklist."""
    # Callers may extend the baseline but can never replace or clear it.
    rules = DEFAULT_BLOCKED_SOURCES
    if blocked_sources and tuple(blocked_sources) != rules:
        rules += tuple(blocked_sources)
    haystack = value.lower()
    for rule in rules:
        pattern = str(rule.get("pattern", "")).strip()
        if not pattern:
            continue
        match_type = rule.get("match_type", "substring_ci")
        matched = False
        if match_type == "substring_ci":
            matched = pattern.lower() in haystack
        elif match_type == "regex":
            matched = bool(re.search(pattern, value, re.IGNORECASE))
        if matched:
            reason = rule.get("reason", "Blocked source")
            rule_id = rule.get("id", pattern)
            raise BlockedSourceError(f"Blocked source [{rule_id}] matched {value!r}: {reason}")


def check_blocked_source(value, blocked_sources=None):
    if value.lower().startswith(("http://", "https://")):
        validate_url(value, allow_lan_http=True, blocked_sources=blocked_sources)
    else:
        _match_blocked_source(value, blocked_sources)


def _unsafe_url_text(text):
    return any(c.isspace() or unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in text)


def _canonical_host(parsed):
    authority = parsed.netloc
    port = parsed.port  # urlsplit defers validation until this property is accessed
    if (not parsed.hostname or "@" in authority or "%" in authority
            or authority.endswith(":") or port == 0):
        raise SecurityPolicyError("Invalid or ambiguous URL authority")
    if "[" in authority or "]" in authority:
        if not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?", authority):
            raise SecurityPolicyError("Malformed IPv6 authority")
        return str(ipaddress.IPv6Address(parsed.hostname)), port
    name = unicodedata.normalize("NFKC", parsed.hostname).lower().rstrip(".\u3002\uff61")
    host = name.encode("idna").decode("ascii").lower()
    # Reject malformed ACE labels as well as IDNA mappings that do not round-trip.
    if (not host or len(host) > 253 or host.encode("ascii").decode("idna").encode("idna") != host.encode("ascii")
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", p) for p in host.split("."))):
        raise SecurityPolicyError("Invalid DNS name")
    return host, port


def _decoded_path(path):
    # Bounded recursion protects both against nested escapes and costly inputs.
    for _ in range(8):
        path = unicodedata.normalize("NFKC", path)
        if "\\" in path or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in path):
            raise SecurityPolicyError("Unsafe character in URL path")
        if "%" not in path:
            return path
        if re.search(r"%(?![0-9a-f]{2})|%(?:2f|5c)", path, re.I):
            raise SecurityPolicyError("Invalid escape or encoded path separator")
        path = unquote(path, errors="strict")
    raise SecurityPolicyError("Too many URL-encoding layers")


@lru_cache(maxsize=4096)
def _url_parts(url, allow_lan_http):
    if "\\" in url or "#" in url or _unsafe_url_text(url):
        raise SecurityPolicyError("Unsafe URL characters")
    parsed = urlsplit(url)
    host, port = _canonical_host(parsed)
    if parsed.scheme != "https" and not (
            parsed.scheme == "http" and allow_lan_http and _is_private_lan_host(host)):
        raise SecurityPolicyError("HTTPS is required")
    authority = f"[{host}]" if ":" in host else host
    if port is not None and port != (443 if parsed.scheme == "https" else 80):
        authority += f":{port}"
    # Preserve path/query encodings for signatures. Canonicalize a separate view
    # for policy, including repeated slashes and dot segments. Traversal is still
    # forbidden even if the resulting path is otherwise allowed.
    parts, traversal = [], False
    for part in _decoded_path(parsed.path).split("/"):
        if part in {".", ".."}:
            traversal = True
            if part == ".." and parts:
                parts.pop()
        elif part:
            parts.append(part)
    path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(parsed.query, safe="/?%:@!$&'()*+,;=-._~")
    wire = urlunsplit((parsed.scheme, authority, path, query, ""))
    return wire, host + "/" + "/".join(parts), traversal


def validate_url(
    url: str,
    *,
    allow_lan_http: bool = False,
    blocked_sources: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> str:
    """Use the same IDNA authority for policy, ordering, requests and redirects."""
    if not isinstance(url, str) or not url:
        raise SecurityPolicyError("Expected a non-empty URL")
    _match_blocked_source(url, blocked_sources)
    try:
        wire, policy, traversal = _url_parts(url, allow_lan_http)
    except ValueError as exc:
        raise SecurityPolicyError("Malformed URL") from exc
    _match_blocked_source(policy, blocked_sources)
    if wire != url:
        _match_blocked_source(wire, blocked_sources)
    if traversal:
        raise SecurityPolicyError("URL path contains traversal segment")
    return wire


def _validate_request(req, allow_lan_http, blocked_sources):
    url = validate_url(req.full_url, allow_lan_http=allow_lan_http, blocked_sources=blocked_sources)
    parsed = urlsplit(url)
    selector = parsed.path + ("?" + parsed.query if parsed.query else "")
    if ((req.type, req.host, req.selector) != (parsed.scheme, parsed.netloc, selector)
            or req.get_header("Host", parsed.netloc) != parsed.netloc):
        raise SecurityPolicyError("Request authority or selector differs from validated URL")


def validate_mirror_prefix(prefix, blocked_sources=None):
    """Validate even if a plan has no direct downloads or all assets are cached."""
    if prefix is None:
        return None
    if not isinstance(prefix, str) or "?" in prefix:
        raise SecurityPolicyError("Expected a mirror origin or path prefix")
    return validate_url(prefix, allow_lan_http=True, blocked_sources=blocked_sources).rstrip("/")


@lru_cache(maxsize=4096)
def safe_relative_path(name: str, target_kind: str = "file") -> Path:
    """Ensure a relative path is Windows/POSIX safe without traversal or reserved device names."""
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise SecurityPolicyError(f"Unsafe relative path: {name!r}")
    if target_kind not in ("file", "directory"):
        raise SecurityPolicyError("Unknown target_kind")
    if target_kind == "directory":
        name = name.removesuffix("/")
    pure = PurePosixPath(name)
    parts = name.split("/")
    if pure.is_absolute() or any(p in {"", ".", ".."} for p in parts):
        raise SecurityPolicyError(f"Unsafe relative path: {name!r}")
    reserved = {"CON", "PRN", "AUX", "NUL"}
    reserved.update(f"{pfx}{i}" for pfx in ("COM", "LPT") for i in range(1, 10))
    for part in parts:
        if (
            part.endswith((".", " "))
            or any(ord(c) < 32 or 127 <= ord(c) <= 159 or c in '<>"|?*' for c in part)
            or part.split(".", 1)[0].rstrip(" ").upper() in reserved
        ):
            raise SecurityPolicyError(f"Unsafe path component in {name!r}")
    return Path(*parts)


def checked_path(path: Path) -> Path:
    path = Path(path).absolute()
    if ".." in path.parts or path.drive.startswith("\\\\"):
        raise SecurityPolicyError(f"Unsafe local path: {path}")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise SecurityPolicyError(f"Link or reparse point: {part}")
    return path


@dataclass
class ByteBudget:
    limit: int
    used: int = 0

    def __post_init__(self):
        if type(self.limit) is not int or self.limit <= 0:
            raise ValueError("--max-bytes must be an explicit positive integer")
        if type(self.used) is not int or not 0 <= self.used <= self.limit:
            raise ValueError("Invalid prior byte count")

    @property
    def remaining(self):
        return self.limit - self.used

    def require_remaining(self):
        if self.remaining <= 0:
            raise BudgetExceededError(f"Budget exhausted after {self.used} B")

    def read(self, response, n):
        self.require_remaining()
        if n <= 0:
            raise ValueError("Read length must be positive")
        n = min(n, self.remaining)
        if isinstance(response, _BudgetResponse):
            if response.stream.budget is not self:
                raise BudgetExceededError("HTTP response uses a different budget")
            try:
                return response.read1(n)  # Already charged by the raw transport.
            except IncompleteRead as exc:
                self.require_remaining()
                raise MirrorError("Incomplete response") from exc
        # HTTPResponse.read(n) may consume several short reads, then time out
        # without returning any of them. read1 exposes each short read at once.
        read1 = getattr(response, "read1", None)
        try:
            data = read1(n) if read1 else response.read(n)
        except IncompleteRead as exc:
            self.used += len(exc.partial)
            self.require_remaining()
            raise MirrorError("Incomplete response") from exc
        except OSError:
            # Without read1, a timeout can hide partial progress. Reserve
            # the requested length before attempting another mirror.
            if not read1:
                self.used += n
                self.require_remaining()
            raise
        self.used += len(data)
        if len(data) > n:
            raise BudgetExceededError("Response exceeded requested length")
        return data


class _BudgetStream(io.RawIOBase):
    """Single socket/makefile adapter below HTTPResponse's BufferedReader."""

    def __init__(self, sock, budget):
        self.budget = budget
        self.body = False
        self.raw = sock.makefile("rb", buffering=0)
        if isinstance(self.raw, io.BufferedReader):
            # A socket adapter may ignore buffering=0. Detach before the first read.
            self.raw = self.raw.detach()

    def makefile(self, mode):
        return io.BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, buf):
        # Never let a header readline pull in even the first byte of the body.
        # HTTPResponse.begin handles interim 100 responses before switching.
        if not self.body:
            return self.raw.readinto(memoryview(buf)[:1])
        self.budget.require_remaining()
        target = memoryview(buf)[:self.budget.remaining]
        try:
            count = self.raw.readinto(target)
        except IncompleteRead as exc:
            self.budget.used += len(exc.partial)
            raise
        # Charge before any higher-level read, chunk decoding or retry can fail.
        self.budget.used += count or 0
        return count

    def close(self):
        if not self.closed and hasattr(self, "raw"):
            self.raw.close()
        super().close()


class _BudgetResponse(HTTPResponse):
    def __init__(self, sock, *args, budget, **kwargs):
        self.stream = _BudgetStream(sock, budget)
        super().__init__(self.stream, *args, **kwargs)

    def begin(self):
        super().begin()
        self.stream.body = True


class _BudgetHandler(HTTPHandler, HTTPSHandler):
    """Install the same transport on both HTTPS and explicit LAN HTTP."""

    def __init__(self, budget, allow_lan_http, blocked_sources):
        super().__init__()
        self.budget = budget
        self.allow_lan_http = allow_lan_http
        self.blocked_sources = blocked_sources

    def do_open(self, http_class, req, **kwargs):
        self.budget.require_remaining()
        _validate_request(req, self.allow_lan_http, self.blocked_sources)

        def connect(*args, **options):
            conn = http_class(*args, **options)
            conn.response_class = partial(_BudgetResponse, budget=self.budget)
            return conn

        return super().do_open(connect, req, **kwargs)


class SafeRedirectHandler(HTTPRedirectHandler):
    """Redirect handler enforcing HTTPS and blocked_sources on every hop."""

    def __init__(
        self,
        *,
        allow_lan_http: bool = False,
        blocked_sources: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    ):
        super().__init__()
        self.allow_lan_http = allow_lan_http
        self.blocked_sources = blocked_sources

    def http_error_302(self, req, fp, code, msg, headers):
        # Inspect the raw Location before urllib strips controls or quotes spaces.
        target = headers.get("location", headers.get("uri"))
        if target is not None:
            try:
                if _unsafe_url_text(target):
                    raise SecurityPolicyError("Unsafe redirect location")
                parts = urlsplit(target)
                if (parts.scheme or target.startswith("//")) and not parts.hostname:
                    raise SecurityPolicyError("Malformed redirect authority")
                validate_url(urljoin(req.full_url, target), allow_lan_http=self.allow_lan_http,
                             blocked_sources=self.blocked_sources)
            except ValueError as exc:
                fp.close()
                raise SecurityPolicyError("Malformed redirect URL") from exc
            except MirrorError:
                fp.close()
                raise
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Close instead of draining the old body. urllib's subsequent read is empty.
        fp.close()
        url = validate_url(newurl, allow_lan_http=self.allow_lan_http, blocked_sources=self.blocked_sources)
        new = super().redirect_request(req, fp, code, msg, headers, url)
        _validate_request(new, self.allow_lan_http, self.blocked_sources)
        return new


def make_opener(
    *,
    budget: ByteBudget,
    allow_lan_http: bool = False,
    blocked_sources: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
):
    return build_opener(
        ProxyHandler({}),  # No implicit authority rewrites or proxy body reads.
        _BudgetHandler(budget, allow_lan_http, blocked_sources),
        SafeRedirectHandler(allow_lan_http=allow_lan_http, blocked_sources=blocked_sources),
    )


def require_internal_transport(opener):
    # An OpenerDirector (even one we created) has mutable handlers and methods.
    # Keep the old keyword for explicit rejection, never invoke caller code.
    if opener is not None:
        raise SecurityPolicyError("External HTTP openers are not permitted")


def _open_response(client, url, headers, timeout, budget, blocked_sources, *, allow_lan_http=False):
    require_internal_transport(client)
    budget.require_remaining()
    clean = validate_url(url, allow_lan_http=allow_lan_http, blocked_sources=blocked_sources)
    req = Request(clean, headers=headers)
    _validate_request(req, allow_lan_http, blocked_sources)
    client = make_opener(budget=budget, allow_lan_http=allow_lan_http, blocked_sources=blocked_sources)
    try:
        return client.open(req, timeout=timeout)
    except HTTPError as exc:
        # Never leave a failed request's stream exposed to unmetered reads.
        # Limit error cleanup to a small bounded prefix, even without a length.
        with exc:
            if exc.fp is not None:
                left = 4096
                while left:
                    data = budget.read(exc.fp, left)
                    if not data:
                        break
                    left -= len(data)
                budget.require_remaining()
        raise


def parse_meta4(
    xml_bytes: bytes,
    *,
    blocked_sources: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> Meta4Record:
    """Parse an RFC 5854 Metalink v4 (.meta4) document into verified hashes, size, and HTTPS mirrors."""
    if not xml_bytes or len(xml_bytes) > MAX_META4_BYTES:
        raise MirrorError(f"Invalid .meta4 payload size: {len(xml_bytes)} bytes")
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise MirrorError(f"Malformed .meta4 XML: {exc}") from exc

    # Support namespaced RFC 5854 metalink or unnamespaced test fixtures
    ns_uri = ""
    if root.tag.startswith("{"):
        ns_uri = root.tag[1:].split("}", 1)[0]

    def tag(local: str) -> str:
        return f"{{{ns_uri}}}{local}" if ns_uri else local

    file_el = root.find(tag("file"))
    if file_el is None:
        raise MirrorError("Missing <file> element in .meta4 document")
    filename = (file_el.attrib.get("name") or "").strip()
    if not filename:
        raise MirrorError("Missing filename attribute on <file> in .meta4 document")
    check_blocked_source(filename, blocked_sources)

    size_text = file_el.findtext(tag("size"))
    size_bytes: int | None = None
    if size_text is not None and size_text.strip():
        try:
            size_bytes = int(size_text.strip())
        except ValueError as exc:
            raise MirrorError(f"Invalid <size> in .meta4: {size_text!r}") from exc
        if size_bytes <= 0:
            raise MirrorError(f"Non-positive <size> in .meta4: {size_bytes}")

    hashes: dict[str, str] = {}
    for hash_el in file_el.findall(tag("hash")):
        htype = (hash_el.attrib.get("type") or "").strip().lower().replace("-", "")
        hval = (hash_el.text or "").strip().lower()
        if htype in {"sha256", "sha512", "sha1", "md5"} and re.fullmatch(r"[0-9a-f]+", hval):
            expected_len = hashlib.new(htype).digest_size * 2
            if len(hval) == expected_len:
                hashes[htype] = hval

    piece_type: str | None = None
    piece_length: int | None = None
    piece_hashes: list[str] = []
    pieces_el = file_el.find(tag("pieces"))
    if pieces_el is not None:
        raw_ptype = (pieces_el.attrib.get("type") or "").strip().lower().replace("-", "")
        raw_plen = (pieces_el.attrib.get("length") or "").strip()
        if raw_ptype in {"sha256", "sha512", "sha1"} and raw_plen.isdigit() and int(raw_plen) > 0:
            piece_type = raw_ptype
            piece_length = int(raw_plen)
            expected_len = hashlib.new(piece_type).digest_size * 2
            for ph_el in pieces_el.findall(tag("hash")):
                pval = (ph_el.text or "").strip().lower()
                if len(pval) == expected_len and re.fullmatch(r"[0-9a-f]+", pval):
                    piece_hashes.append(pval)
                else:
                    raise MirrorError("Malformed .meta4 piece hash")
        if not piece_hashes or (size_bytes and len(piece_hashes) != (size_bytes + piece_length - 1) // piece_length):
            raise MirrorError("Unsupported or incomplete .meta4 pieces")

    mirrors: list[Meta4Mirror] = []
    seen_urls: set[str] = set()
    for url_el in file_el.findall(tag("url")):
        raw_url = url_el.text or ""
        if not raw_url or raw_url in seen_urls:
            continue
        try:
            clean_url = validate_url(raw_url, allow_lan_http=False, blocked_sources=blocked_sources)
        except (SecurityPolicyError, BlockedSourceError):
            # Skip non-HTTPS (e.g. http/ftp/rsync) or blocked mirrors safely
            continue
        raw_prio = (url_el.attrib.get("priority") or "100").strip()
        prio = int(raw_prio) if raw_prio.isdigit() else 100
        loc = (url_el.attrib.get("location") or "").strip().lower()
        mirrors.append(Meta4Mirror(url=clean_url, priority=prio, location=loc))
        seen_urls.add(clean_url)

    mirrors.sort(key=lambda m: (m.priority, m.url))
    return Meta4Record(
        filename=filename,
        size_bytes=size_bytes,
        sha256=hashes.get("sha256"),
        sha512=hashes.get("sha512"),
        sha1=hashes.get("sha1"),
        md5=hashes.get("md5"),
        piece_type=piece_type,
        piece_length=piece_length,
        piece_hashes=tuple(piece_hashes),
        mirrors=tuple(mirrors),
    )


def _metadata(response, limit, budget):
    """Never interpret a budget-truncated checksum or Metalink document."""
    meter = budget or ByteBudget(limit + 1)
    length = response.headers.get("Content-Length")
    size = int(length) if length and length.isdigit() else None
    if size is not None and size > limit:
        raise MirrorError("Metadata too large")
    if size is not None and size > meter.remaining:
        raise BudgetExceededError("Metadata exceeds remaining budget")
    result = bytearray()
    while size is None or len(result) < size:
        data = meter.read(response, (limit + 1 if size is None else size) - len(result))
        if not data:
            break
        result.extend(data)
        if len(result) > limit:
            raise MirrorError("Metadata too large")
    if size is not None and size != len(result):
        raise MirrorError("Truncated metadata")
    return bytes(result)


def fetch_meta4(
    meta4_url: str,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    budget=None,
    opener=None,
    blocked_sources: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> Meta4Record:
    """Download and parse a remote .meta4 XML verification file over HTTPS."""
    budget = budget or ByteBudget(MAX_META4_BYTES + 1)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/metalink4+xml, application/xml, */*"}
    with _open_response(opener, meta4_url, headers, timeout, budget, blocked_sources) as resp:
        validate_url(resp.geturl(), blocked_sources=blocked_sources)
        if getattr(resp, "status", 200) != 200:
            raise MirrorError(f"Unexpected HTTP status {resp.status} for {meta4_url}")
        raw = _metadata(resp, MAX_META4_BYTES, budget)
        if len(raw) > MAX_META4_BYTES:
            raise MirrorError(f".meta4 exceeds maximum allowed size ({MAX_META4_BYTES} bytes): {meta4_url}")
    return parse_meta4(raw, blocked_sources=blocked_sources)


def pool_filename(algorithm: str, digest: str) -> str:
    """Canonical content-addressed cache filename inside the asset pool."""
    if not isinstance(digest, str) or algorithm not in {"sha256", "sha512", "md5"} or not re.fullmatch(
            "[0-9a-f]{%d}" % (hashlib.new(algorithm).digest_size * 2), digest):
        raise SecurityPolicyError("Invalid pool algorithm or digest")
    algo = algorithm.lower()
    hex_digest = digest.lower()
    if algo == "sha256":
        return f"{hex_digest}.asset"
    return f"{algo}-{hex_digest}.asset"


def resolve_verification(
    asset: dict[str, Any],
    *,
    meta4_record: Meta4Record | None = None,
    opener=None,
    timeout: int = DEFAULT_TIMEOUT,
    blocked_sources: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    allow_remote_metadata: bool = True,
    budget=None,
) -> tuple[VerificationSpec, Meta4Record | None]:
    """Resolve cryptographic verification parameters; refuse unverified downgrade downloads."""
    require_internal_transport(opener)
    ver = asset.get("verification") or {}
    vtype = ver.get("type", "sha256")
    size_bytes = asset.get("size_bytes")
    if size_bytes is not None and (type(size_bytes) is not int or size_bytes <= 0):
        raise VerificationUnavailableError(f"Asset {asset.get('id')} has invalid size_bytes: {size_bytes!r}")

    if vtype == "manual_portal_only" or asset.get("acquisition_mode") == "manual_portal_only":
        portal = ver.get("portal_url", "")
        raise VerificationUnavailableError(
            f"Asset {asset.get('id')} requires manual portal acquisition (no direct hash-locked download): {portal}"
        )
    if vtype == "protomaps_builds_metadata" and ver.get("range_extract_only"):
        raise VerificationUnavailableError(
            f"Asset {asset.get('id')} is a range-extract-only basemap source; bulk download is prohibited."
        )

    sha256 = asset.get("sha256")
    if sha256 is not None:
        if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", sha256):
            raise VerificationUnavailableError(f"Asset {asset.get('id')} has malformed sha256: {sha256!r}")
        sha256 = sha256.lower()
    sha512 = asset.get("sha512") or ver.get("sha512")
    if not (sha256 or sha512) and (vtype == "sha1_and_size" or ver.get("sha1") or asset.get("sha1")):
        raise VerificationUnavailableError(
            f"Asset {asset.get('id')} cannot be fetched with SHA-1 alone. Pin SHA-256 or SHA-512."
        )

    # Cross-check or load .meta4 when applicable
    if vtype == "meta4_sha256":
        meta4_url = ver.get("meta4_url")
        if meta4_record is None and allow_remote_metadata and meta4_url:
            try:
                meta4_record = fetch_meta4(meta4_url, timeout=timeout,
                                           blocked_sources=blocked_sources, budget=budget)
            except BudgetExceededError:
                raise
            except (OSError, MirrorError, ET.ParseError) as exc:
                raise VerificationUnavailableError(f"Required .meta4 unavailable: {exc}") from exc
        if allow_remote_metadata and meta4_record is None:
            raise VerificationUnavailableError("Missing mandatory .meta4")
        if meta4_record is not None:
            if not meta4_record.sha256 or not meta4_record.size_bytes:
                raise VerificationUnavailableError("Incomplete .meta4 checksum or length")
            if sha256 and meta4_record.sha256 and meta4_record.sha256 != sha256:
                raise IntegrityError(
                    f".meta4 SHA-256 mismatch for {asset.get('id')}: manifest={sha256} meta4={meta4_record.sha256}"
                )
            if size_bytes and meta4_record.size_bytes and meta4_record.size_bytes != size_bytes:
                raise IntegrityError(
                    f".meta4 size mismatch for {asset.get('id')}: manifest={size_bytes} meta4={meta4_record.size_bytes}"
                )
            effective_sha = sha256 or meta4_record.sha256
            effective_size = size_bytes or meta4_record.size_bytes
            if not effective_sha:
                raise VerificationUnavailableError(f"No SHA-256 available in manifest or .meta4 for {asset.get('id')}")
            return (
                VerificationSpec(
                    algorithm="sha256",
                    digest=effective_sha,
                    size_bytes=effective_size,
                    source="meta4_sha256",
                    piece_type=meta4_record.piece_type,
                    piece_length=meta4_record.piece_length,
                    piece_hashes=meta4_record.piece_hashes,
                ),
                meta4_record,
            )

    if sha256:
        return (
            VerificationSpec(
                algorithm="sha256",
                digest=sha256,
                size_bytes=size_bytes,
                source="manifest_sha256",
            ),
            meta4_record,
        )

    if sha512 is not None:
        if not isinstance(sha512, str) or not re.fullmatch(r"[0-9a-fA-F]{128}", sha512) or not size_bytes:
            raise VerificationUnavailableError(f"Asset {asset.get('id')} missing valid sha512/size_bytes")
        return VerificationSpec("sha512", sha512.lower(), size_bytes, "manifest_sha512"), meta4_record

    if vtype == "remote_md5_and_size":
        checksum_url = ver.get("checksum_url")
        observed_md5 = ver.get("observed_md5")
        md5_val = None
        if allow_remote_metadata and checksum_url:
            budget = budget or ByteBudget(MAX_MD5_BYTES + 1)
            with _open_response(opener, checksum_url, {"User-Agent": USER_AGENT}, timeout,
                                budget, blocked_sources) as resp:
                validate_url(resp.geturl(), blocked_sources=blocked_sources)
                if getattr(resp, "status", 200) != 200:
                    raise VerificationUnavailableError("Invalid checksum response")
                txt = _metadata(resp, MAX_MD5_BYTES, budget).decode("utf-8", "replace").strip()
            match = re.fullmatch(r"([0-9a-fA-F]{32})(?:[ \t]+[^\r\n]+)?", txt)
            if match:
                md5_val = match.group(1).lower()
        elif isinstance(observed_md5, str) and re.fullmatch(r"[0-9a-fA-F]{32}", observed_md5):
            md5_val = observed_md5.lower()
        if not md5_val:
            raise VerificationUnavailableError(
                f"Unable to lock remote MD5 checksum for {asset.get('id')}; refusing unverified download."
            )
        return (
            VerificationSpec(
                algorithm="md5",
                digest=md5_val,
                size_bytes=None,  # Daily extracts may update size alongside daily .md5
                source="remote_md5",
            ),
            meta4_record,
        )

    raise VerificationUnavailableError(
        f"Asset {asset.get('id')} has no supported cryptographic verification hash; refusing unverified download."
    )


def resolve_mirrors(
    asset: dict[str, Any],
    *,
    mirror_preset: str = "cn",
    lan_mirror: str | None = None,
    meta4_record: Meta4Record | None = None,
    blocked_sources: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    verification: VerificationSpec | None = None,
) -> list[dict[str, str]]:
    """Build ordered, validated mirror candidate list for an asset."""
    if mirror_preset not in PRESET_ORDERS:
        raise ValueError(f"Unknown mirror_preset {mirror_preset!r}; expected one of {sorted(PRESET_ORDERS)}")
    order = PRESET_ORDERS[mirror_preset]
    rank_map = {name: idx for idx, name in enumerate(order)}

    candidates: list[tuple[int, int, str, str]] = []
    seen_urls: set[str] = set()
    seq = 0

    if asset.get("target_path"):
        safe_relative_path(asset["target_path"], asset.get("target_kind", "file"))
    # 1. Optional custom LAN mirror prefix (highest priority when specified)
    prefix = validate_mirror_prefix(lan_mirror, blocked_sources)
    if prefix:
        lan_urls = []
        if verification is not None:
            lan_urls.append(f"{prefix}/pool/{pool_filename(verification.algorithm, verification.digest)}")
        target_path = asset.get("target_path", "")
        if target_path and "{" not in target_path and not target_path.endswith("/"):
            safe_relative_path(target_path)
            lan_urls.append(f"{prefix}/{target_path}")
        for u in lan_urls:
            u = validate_url(u, allow_lan_http=True, blocked_sources=blocked_sources)
            if u not in seen_urls:
                candidates.append((rank_map["lan"], seq, "lan", u))
                seen_urls.add(u)
                seq += 1

    # 2. Manifest-declared mirrors ordered by preset preference
    for entry in asset.get("mirrors") or []:
        mname = str(entry.get("name", "official"))
        raw_url = str(entry.get("url", ""))
        if not raw_url or "{" in raw_url:
            continue
        if mname == "lan":
            # Only a separately supplied LAN prefix may generate private HTTP candidates.
            if raw_url not in seen_urls:
                raise SecurityPolicyError("Unconfigured LAN URL in plan")
            continue
        clean_url = validate_url(raw_url, allow_lan_http=False, blocked_sources=blocked_sources)
        if clean_url not in seen_urls:
            rank = rank_map.get(mname, len(order))
            candidates.append((rank, seq, mname, clean_url))
            seen_urls.add(clean_url)
            seq += 1

    # 3. Mirrors discovered inside .meta4 XML
    if meta4_record is not None:
        base_rank = rank_map.get("kiwix_meta4", len(order))
        for m in meta4_record.mirrors:
            clean_url = validate_url(m.url, blocked_sources=blocked_sources)
            if clean_url not in seen_urls:
                candidates.append((base_rank, seq, f"meta4:{m.location or 'global'}", clean_url))
                seen_urls.add(clean_url)
                seq += 1

    candidates.sort(key=lambda item: (item[0], item[1]))
    return [{"name": name, "url": url} for _, _, name, url in candidates]


def hash_file(path: Path, algorithm: str = "sha256") -> str:
    h = hashlib.new(algorithm.lower())
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_SIZE), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_file_integrity(path: Path, spec: VerificationSpec) -> None:
    """Verify regular file existence, size, whole-file cryptographic hash, and optional .meta4 pieces."""
    checked_path(path)
    if not path.is_file() or path.is_symlink():
        raise IntegrityError(f"Expected regular file does not exist: {path}")
    actual_size = path.stat().st_size
    if spec.size_bytes is not None and actual_size != spec.size_bytes:
        raise IntegrityError(
            f"Size mismatch for {path.name}: expected {spec.size_bytes} bytes, got {actual_size} bytes"
        )
    whole_hasher = hashlib.new(spec.algorithm)
    check_pieces = bool(spec.piece_type and spec.piece_length and spec.piece_hashes)
    piece_idx = 0
    piece_buf_rem = spec.piece_length or 0
    piece_hasher = hashlib.new(spec.piece_type) if check_pieces else None

    with path.open("rb") as stream:
        while True:
            chunk = stream.read(CHUNK_SIZE)
            if not chunk:
                break
            whole_hasher.update(chunk)
            if check_pieces and piece_hasher is not None and spec.piece_length:
                view = memoryview(chunk)
                offset = 0
                while offset < len(view):
                    take = min(piece_buf_rem, len(view) - offset)
                    piece_hasher.update(view[offset : offset + take])
                    offset += take
                    piece_buf_rem -= take
                    if piece_buf_rem == 0:
                        if piece_idx >= len(spec.piece_hashes):
                            raise IntegrityError(f"File exceeds .meta4 piece count: {path.name}")
                        got_piece = piece_hasher.hexdigest()
                        if got_piece != spec.piece_hashes[piece_idx]:
                            raise IntegrityError(
                                f".meta4 piece #{piece_idx} hash mismatch for {path.name}: "
                                f"expected {spec.piece_hashes[piece_idx]}, got {got_piece}"
                            )
                        piece_idx += 1
                        piece_hasher = hashlib.new(spec.piece_type)
                        piece_buf_rem = spec.piece_length

    if check_pieces and piece_hasher is not None and spec.piece_length:
        if piece_buf_rem < spec.piece_length:
            if piece_idx >= len(spec.piece_hashes):
                raise IntegrityError(f"Trailing data exceeds .meta4 piece count: {path.name}")
            got_piece = piece_hasher.hexdigest()
            if got_piece != spec.piece_hashes[piece_idx]:
                raise IntegrityError(
                    f".meta4 final piece #{piece_idx} hash mismatch for {path.name}: "
                    f"expected {spec.piece_hashes[piece_idx]}, got {got_piece}"
                )
            piece_idx += 1
        if piece_idx != len(spec.piece_hashes):
            raise IntegrityError(
                f".meta4 piece count mismatch for {path.name}: expected {len(spec.piece_hashes)}, verified {piece_idx}"
            )

    actual_digest = whole_hasher.hexdigest()
    if actual_digest != spec.digest.lower():
        raise IntegrityError(
            f"{spec.algorithm.upper()} mismatch for {path.name}: expected {spec.digest}, got {actual_digest}"
        )


def _quarantine(part_path: Path, reason: str) -> None:
    """Reserve a unique sibling atomically, including on coarse clocks."""
    with tempfile.NamedTemporaryFile(
        dir=part_path.parent, prefix=f"{part_path.stem}.{reason}-{time.time_ns()}-",
        suffix=".part", delete=False,
    ) as reservation:
        failed = Path(reservation.name)
    try:
        part_path.replace(failed)
    except OSError:
        failed.unlink(missing_ok=True)
        raise


def _download_with_resume(
    url: str,
    part_path: Path,
    spec: VerificationSpec,
    *,
    opener=None,
    timeout: int,
    allow_lan_http: bool,
    blocked_sources: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
    budget: ByteBudget,
) -> int:
    """Download URL to part_path with HTTP 206 resume support. Returns newly fetched byte count."""
    require_internal_transport(opener)
    part_path.parent.mkdir(parents=True, exist_ok=True)
    start = 0
    if part_path.exists():
        if part_path.is_symlink() or not part_path.is_file():
            raise SecurityPolicyError(f"Unsafe partial file: {part_path}")
        start = part_path.stat().st_size
        if spec.size_bytes is not None and start > spec.size_bytes:
            # Oversized partial cannot be valid; quarantine before restarting cleanly
            _quarantine(part_path, "oversized")
            start = 0
        elif spec.size_bytes is not None and start == spec.size_bytes:
            return 0

    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    if start > 0:
        headers["Range"] = f"bytes={start}-"

    with _open_response(opener, url, headers, timeout, budget, blocked_sources,
                        allow_lan_http=allow_lan_http) as resp:
        validate_url(resp.geturl(), allow_lan_http=allow_lan_http, blocked_sources=blocked_sources)
        status = getattr(resp, "status", 200)
        resp_headers = resp.headers
        encoding = (resp_headers.get("Content-Encoding") or "identity").strip().lower()
        if encoding != "identity":
            raise MirrorError(f"Server returned unexpected Content-Encoding={encoding!r} for {url}")

        if start > 0 and status == 206:
            content_range = resp_headers.get("Content-Range") or ""
            m = re.match(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", content_range.strip())
            if not m or int(m.group(1)) != start:
                raise MirrorError(f"Invalid Content-Range {content_range!r} for resume offset {start}")
            if spec.size_bytes is not None and m.group(3) != "*" and int(m.group(3)) != spec.size_bytes:
                raise IntegrityError(
                    f"Server total size {m.group(3)} differs from locked size {spec.size_bytes}"
                )
            mode = "ab"
        elif status == 200:
            # Server ignored Range or fresh download
            if start > 0:
                start = 0
            cl = resp_headers.get("Content-Length")
            if cl is not None and cl.isdigit() and spec.size_bytes is not None and int(cl) != spec.size_bytes:
                raise IntegrityError(
                    f"Server Content-Length {cl} differs from locked size {spec.size_bytes}"
                )
            mode = "wb"
        else:
            raise MirrorError(f"Unexpected HTTP status {status} from {url}")

        # Pre-check Content-Length against max_bytes budget if declared
        max_bytes = budget.remaining
        cl_hdr = resp_headers.get("Content-Length")
        if cl_hdr is not None and cl_hdr.isdigit():
            if int(cl_hdr) > max_bytes:
                raise BudgetExceededError(
                    f"Transfer requires {int(cl_hdr)} bytes, exceeding --max-bytes {max_bytes}"
                )

        fetched = 0
        with part_path.open(mode) as out:
            if mode == "ab":
                out.seek(0, os.SEEK_END)
                if out.tell() != start:
                    raise MirrorError("Partial file changed concurrently during resume")
            while True:
                if ((spec.size_bytes is not None and start + fetched == spec.size_bytes)
                        or (cl_hdr and cl_hdr.isdigit() and fetched == int(cl_hdr))):
                    break
                chunk = budget.read(resp, CHUNK_SIZE)
                if not chunk:
                    break
                fetched += len(chunk)
                if fetched > max_bytes:
                    raise BudgetExceededError(
                        f"Download exceeded --max-bytes budget ({max_bytes} bytes) while reading {url}"
                    )
                if spec.size_bytes is not None and (start + fetched) > spec.size_bytes:
                    raise IntegrityError(
                        f"Server streamed more bytes ({start + fetched}) than locked size ({spec.size_bytes})"
                    )
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
    return fetched


def fetch_asset(
    asset: dict[str, Any],
    pool_dir: Path,
    *,
    mirror_preset: str = "cn",
    lan_mirror: str | None = None,
    max_bytes: int | None = None,
    blocked_sources: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    opener=None,
    timeout: int = DEFAULT_TIMEOUT,
) -> FetchResult:
    """Idempotently fetch an asset into pool_dir with multi-mirror failover and strict hash lock."""
    require_internal_transport(opener)
    asset_id = str(asset.get("id", "unknown"))
    check_blocked_source(asset_id, blocked_sources)
    if asset.get("target_path"):
        check_blocked_source(str(asset["target_path"]), blocked_sources)
        safe_relative_path(asset["target_path"], asset.get("target_kind", "file"))
    budget = ByteBudget(max_bytes)
    # Gate every candidate before metadata I/O, even on a cache hit.
    resolve_mirrors(asset, mirror_preset=mirror_preset, lan_mirror=lan_mirror, blocked_sources=blocked_sources)
    pool_dir = checked_path(pool_dir)
    pool_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = checked_path(pool_dir / ".staging")
    staging_dir.mkdir(parents=True, exist_ok=True)

    allow_lan_http = bool(lan_mirror)
    spec, meta4_record = resolve_verification(
        asset,
        timeout=timeout,
        blocked_sources=blocked_sources,
        allow_remote_metadata=True, budget=budget,
    )
    target_file = checked_path(pool_dir / pool_filename(spec.algorithm, spec.digest))

    # 1. Idempotent cache hit check (re-verifies full hash!)
    if target_file.exists() or target_file.is_symlink():
        verify_file_integrity(target_file, spec)
        return FetchResult(
            asset_id=asset_id,
            pool_path=target_file,
            cache_hit=True,
            fetched_bytes=budget.used,
            verification_source=spec.source, pieces_verified=len(spec.piece_hashes or ()),
            total_bytes=target_file.stat().st_size,
            algorithm=spec.algorithm,
            digest=spec.digest,
            mirror_used="local_pool_cache",
            attempts=[],
        )

    mirrors = resolve_mirrors(
        asset,
        mirror_preset=mirror_preset,
        lan_mirror=lan_mirror,
        meta4_record=meta4_record,
        blocked_sources=blocked_sources,
        verification=spec,
    )
    if not mirrors:
        raise MirrorError(f"No valid HTTPS mirrors available for asset {asset_id}")

    part_path = staging_dir / f"{spec.algorithm}-{spec.digest}.part"
    attempts: list[MirrorAttempt] = []
    checked_path(part_path)
    if part_path.exists() and part_path.stat().st_nlink != 1:
        raise SecurityPolicyError("Hardlinked partial file")
    saw_integrity_failure = False
    last_error: Exception | None = None

    for candidate in mirrors:
        mname = candidate["name"]
        murl = candidate["url"]
        try:
            newly_fetched = _download_with_resume(
                murl,
                part_path,
                spec,
                timeout=timeout,
                allow_lan_http=(allow_lan_http and mname == "lan"),
                blocked_sources=blocked_sources,
                budget=budget,
            )
            verify_file_integrity(part_path, spec)
            # Atomic promote into content-addressed pool
            part_path.replace(target_file)
            attempts.append(MirrorAttempt(mirror_name=mname, url=murl, status="ok", detail=f"fetched={newly_fetched}B"))
            return FetchResult(
                asset_id=asset_id,
                pool_path=target_file,
                cache_hit=False,
                fetched_bytes=budget.used,
                verification_source=spec.source, pieces_verified=len(spec.piece_hashes or ()),
                total_bytes=target_file.stat().st_size,
                algorithm=spec.algorithm,
                digest=spec.digest,
                mirror_used=mname,
                attempts=attempts,
            )
        except BudgetExceededError:
            attempts.append(MirrorAttempt(mirror_name=mname, url=murl, status="budget_exceeded"))
            raise
        except IntegrityError as exc:
            saw_integrity_failure = True
            last_error = exc
            attempts.append(MirrorAttempt(mirror_name=mname, url=murl, status="integrity_error", detail=str(exc)))
            # Quarantine corrupted partial before trying next mirror
            if part_path.exists():
                _quarantine(part_path, "bad")
        except (HTTPError, URLError, OSError, MirrorError) as exc:
            last_error = exc
            attempts.append(MirrorAttempt(mirror_name=mname, url=murl, status="failed", detail=str(exc)))
            continue

    if saw_integrity_failure:
        raise IntegrityError(
            f"All mirrors failed integrity verification for {asset_id}; last error: {last_error}"
        )
    raise MirrorError(f"All {len(mirrors)} mirrors failed for {asset_id}; last error: {last_error}")


def same_volume(path_a: Path, path_b: Path) -> bool:
    """Return True if two paths reside on the same filesystem/volume (eligible for hardlinks)."""
    a = checked_path(path_a)
    b = checked_path(path_b)
    if os.name == "nt":
        return a.drive.casefold() == b.drive.casefold() and bool(a.drive)
    a_existing = a
    while not a_existing.exists() and a_existing != a_existing.parent:
        a_existing = a_existing.parent
    b_existing = b
    while not b_existing.exists() and b_existing != b_existing.parent:
        b_existing = b_existing.parent
    return a_existing.stat().st_dev == b_existing.stat().st_dev


def link_or_copy_from_pool(
    pool_file: Path,
    destination: Path,
    *,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Place a verified pool asset at destination via zero-copy same-volume hardlink (fallback: atomic copy)."""
    pool_file = checked_path(pool_file)
    destination = checked_path(destination)
    if not pool_file.is_file() or pool_file.is_symlink():
        raise IntegrityError(f"Pool file missing or symlink: {pool_file}")
    if expected_sha256:
        actual = hash_file(pool_file, "sha256")
        if actual != expected_sha256.lower():
            raise IntegrityError(f"Pool file corrupted: {pool_file}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if os.path.samefile(pool_file, destination):
            return {"mode": "existing_hardlink", "extra_bytes": 0, "path": str(destination)}
        if destination.stat().st_size == pool_file.stat().st_size and hash_file(destination) == hash_file(pool_file):
            return {"mode": "existing_verified", "extra_bytes": 0, "path": str(destination)}
        raise IntegrityError(f"Destination exists with differing contents: {destination}")

    if same_volume(pool_file, destination):
        try:
            os.link(pool_file, destination)
            return {"mode": "hardlink", "extra_bytes": 0, "path": str(destination)}
        except OSError as exc:
            if exc.errno not in {errno.EXDEV, errno.EPERM, errno.EACCES} and getattr(exc, "winerror", None) not in {1, 5, 17}:
                raise

    # Atomic copy fallback across volumes
    size = pool_file.stat().st_size
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".ke-copy-", suffix=".tmp", delete=False) as out:
            tmp = Path(out.name)
            with pool_file.open("rb") as src:
                shutil.copyfileobj(src, out, CHUNK_SIZE)
            out.flush()
            os.fsync(out.fileno())
        tmp.replace(destination)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink(missing_ok=True)
    return {"mode": "copy", "extra_bytes": size, "path": str(destination)}


def receipt(asset, result, manifest_digest, pool):
    """Build a portable receipt. The issuer must keep the index digest outside the pool."""
    safe_relative_path(asset["target_path"], asset["target_kind"])
    filename = pool_filename(result.algorithm, result.digest)
    path = checked_path(pool / filename)
    if path != result.pool_path or not path.is_file() or path.stat().st_size != result.total_bytes:
        raise IntegrityError("Pool entry differs from verified download")
    return dict(pool_file=filename, algorithm=result.algorithm, digest=result.digest,
                total_bytes=result.total_bytes, sha256=hash_file(path), manifest_sha256=manifest_digest,
                id=asset["id"], target_path=asset["target_path"], source=result.verification_source,
                checksum_url=asset["verification"].get("checksum_url"), mirror_used=result.mirror_used,
                pieces_verified=result.pieces_verified)


def verify_receipt(pool, asset, row, manifest_digest):
    """Verify each index entry, including those not used by the current plan."""
    if (not isinstance(row, dict) or row.get("id") != asset["id"]
            or row.get("manifest_sha256") != manifest_digest or row.get("target_path") != asset["target_path"]
            or type(row.get("total_bytes")) is not int or row["total_bytes"] <= 0):
        raise IntegrityError("Unbound or malformed pool receipt")
    algo, digest = row.get("algorithm"), row.get("digest")
    filename = pool_filename(algo, digest)
    if row.get("pool_file") != filename:
        raise SecurityPolicyError("Noncanonical pool filename")
    path = checked_path(pool / filename)
    ver = asset["verification"]
    if ver["type"] == "remote_md5_and_size":
        if (algo != "md5" or row.get("source") != "remote_md5"
                or row.get("checksum_url") != ver["checksum_url"]):
            raise IntegrityError("Rolling snapshot source mismatch")
        spec = VerificationSpec("md5", digest, row["total_bytes"], "remote_md5")
    else:
        spec, _ = resolve_verification(asset, allow_remote_metadata=False)
        source = "meta4_sha256" if ver["type"] == "meta4_sha256" else spec.source
        if (algo, digest, row.get("source")) != (spec.algorithm, spec.digest, source):
            raise IntegrityError("Pool digest conflicts with pinned manifest")
    verify_file_integrity(path, spec)
    if path.stat().st_size != row["total_bytes"] or hash_file(path) != row.get("sha256"):
        raise IntegrityError("Invalid snapshot length or SHA-256")
    return path
