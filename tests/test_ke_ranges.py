"""Offline HTTP fixtures for selective repair. No connections, user files or model downloads."""

from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ke_ranges as tool
import ke_fetch as fetch


def h(data):
    return sha256(data).hexdigest()


class Reply(io.BytesIO):
    def __init__(self, payload=b"", code=206, *headers):
        super().__init__(payload)
        self.status = code
        self.headers = Message()
        for name, value in headers:
            self.headers[name] = value
        self.reads = []

    def read(self, n=-1):
        self.reads.append(n)
        return super().read(n)


class Server:
    def __init__(self, *items):
        self.pending = list(items)
        self.calls = []

    def open(self, request, timeout):
        self.calls.append(request)
        if not self.pending:
            raise AssertionError("unexpected request")
        item = self.pending.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class RangeTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="ke-ranges-")
        self.addCleanup(t.cleanup)
        self.base = Path(t.name).resolve()
        self.folder = self.base / "补入"
        self.file = "models/example.gguf"
        self.inv = self.base / "inventory.json"
        self.req = self.base / "request.json"
        self.prefix = b"x" * tool.ke.CHUNK_BYTES
        self.tail = b"END"
        self.data = self.prefix + self.tail
        self.size = len(self.data)
        self.name = h(self.tail) + ".block"
        self.offset = len(self.prefix)
        self.entry = dict(path=self.file, bytes=self.size, sha256=h(self.data), chunks=[h(self.prefix), h(self.tail)])
        self.inv.write_bytes(json.dumps(dict(format=tool.ke.FORMAT, chunk_bytes=tool.ke.CHUNK_BYTES,
                                             files=[self.entry])).encode())
        self.pin = h(self.inv.read_bytes())
        self.request([1])
        self.url = "https://huggingface.co/repo/snapshot"
        self.spec = (self.url, tool.MODEL_HOSTS)

    def request(self, indexes):
        payload = dict(format="ke-block-request-v1", file_sha256=self.entry["sha256"], file_bytes=self.size,
                       chunk_bytes=tool.ke.CHUNK_BYTES, indexes=indexes)
        self.req.write_bytes(json.dumps(payload).encode())
        self.req_pin = h(self.req.read_bytes())

    def good(self):
        return Reply(self.tail, 206, ("Content-Range", f"bytes {self.offset}-{self.size-1}/{self.size}"),
                     ("Content-Length", "3"))

    def job(self, opener=None, budget=3, **kwargs):
        options = dict(opener=opener or Server(), budget=budget, request_pin=self.req_pin)
        with patch.object(tool, "_origin", return_value=self.spec):
            return tool.run(self.inv, self.pin, self.file, self.req, self.folder, **dict(options, **kwargs))

    def test_plan_is_read_only_and_rejects_foreign_files_and_changed_tickets(self):
        self.assertFalse(self.folder.exists())
        plan = self.job(budget=None, request_pin=None)
        self.assertEqual((plan["request_sha256"], plan["remaining_bytes"]), (self.req_pin, 3))
        self.assertFalse(self.folder.exists())
        for kwargs in (dict(budget=2), dict(budget=True), dict(request_pin=None), dict(request_pin="0" * 64)):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.job(**kwargs)
        with self.assertRaises(ValueError):
            tool.run(self.inv, self.pin, self.file, self.req, self.folder)
        self.req.write_bytes(self.req.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.job()
        self.assertFalse(self.folder.exists())

    def test_range_redirect_hash_and_zero_budget(self):
        redirect = Reply(b"ignored", 302, ("Location", "https://cas-bridge.xethub.hf.co/object?token=secret"))
        payload = self.good()
        server = Server(redirect, payload)
        result = self.job(server)
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual((result["fetched_bytes"], result["blocks_verified"], result["output_file_verified"]),
                         (3, True, False))
        self.assertEqual((self.folder / self.name).read_bytes(), self.tail)
        self.assertTrue(redirect.closed and payload.closed)
        self.assertEqual(redirect.reads, [])
        self.assertEqual(payload.reads, [3])
        self.assertEqual(len(server.calls), 2)
        for req in server.calls:
            self.assertEqual(req.get_header("Range"), f"bytes={self.offset}-{self.size-1}")
            self.assertEqual(req.get_header("Accept-encoding"), "identity")
            self.assertEqual(req.get_method(), "GET")
        self.assertEqual(self.job(budget=0)["fetched_bytes"], 0)

    def test_real_source_locks_and_catalogue_mirrors(self):
        for entry in json.loads((ROOT / "assets.json").read_bytes())["assets"]:
            if entry["kind"] == "file":
                row = dict(entry, path=entry["target"])
                self.assertEqual(tool._origin(row, None)[0], entry["url"])
                with self.assertRaises(ValueError):
                    tool._origin(dict(row, sha256="0"*64), None)
                with self.assertRaises(ValueError):
                    tool._origin(row, "kiwix")
        wiki = json.loads((ROOT / "config/wiki-content-windows-x64.json").read_bytes())
        for name, url in fetch.WIKI_MIRRORS.items():
            self.assertEqual(tool._origin(dict(wiki, path=wiki["target"]), name)[0], url)
        for path in ("resources/maps/tile.pmtiles", "models/not-listed.gguf", "user/record", wiki["target"]):
            with self.assertRaises(ValueError):
                tool._origin(dict(wiki, path=path), None)

    def test_reject_full_download_wrong_boundaries_and_wrong_bytes(self):
        whole = Reply(b"ignored", 200)
        valid = ("Content-Range", f"bytes {self.offset}-{self.size-1}/{self.size}")
        for response in (whole, Reply(b"END", 206, ("Content-Range", "bytes 0-2/3"), ("Content-Length", "3")),
                         Reply(b"END", 206, valid, ("Content-Length", "4")),
                         Reply(b"END", 206, valid, valid, ("Content-Length", "3")),
                         Reply(b"END", 206, valid, ("Content-Length", "3"), ("Content-Encoding", "gzip")),
                         Reply(b"END", 206, valid, ("Content-Length", "3"), ("Transfer-Encoding", "chunked")),
                         Reply(b"END", 206, valid), Reply(b"bad", 206, valid, ("Content-Length", "3")),
                         Reply(b"EN", 206, valid, ("Content-Length", "3"))):
            with self.assertRaises(ValueError):
                self.job(Server(response))
            self.assertFalse(list(self.folder.iterdir()))
            self.assertTrue(response.closed)
        self.assertEqual(whole.reads, [])
        self.assertEqual(self.job(Server(Reply(self.tail, 206, valid, ("Transfer-Encoding", "chunked"))))["fetched_bytes"], 3)

    def test_reject_network_redirect_and_no_signed_url_in_errors(self):
        urls = ("http://huggingface.co/w", "https://bad.example/x", "https://user@huggingface.co/x",
                "https://huggingface.co:9999/a", "https://huggingface.co.evil.invalid/file")
        for url in urls:
            with self.assertRaises(ValueError):
                self.job(Server(Reply(b"", 302, ("Location", url))))
        with self.assertRaises(ValueError):
            self.job(Server(*(Reply(b"", 302, ("Location", "/next")) for _ in range(5))))
        for e in (HTTPError(self.url + "?secret", 403, "secret", Message(), io.BytesIO()), URLError("secret")):
            with self.assertRaises(ValueError) as cm:
                self.job(Server(e))
            self.assertNotIn("secret", str(cm.exception))

    def test_resume_is_block_granular(self):
        self.request([0, 1])
        first = Reply(self.prefix, 206, ("Content-Range", f"bytes 0-{self.offset-1}/{self.size}"),
                      ("Content-Length", str(self.offset)))
        with self.assertRaises(ValueError):
            self.job(Server(first, URLError("temporary")), budget=self.size)
        self.assertEqual(self.job(budget=None)["remaining_bytes"], 3)
        self.assertEqual(self.job(Server(self.good()), budget=3)["fetched_bytes"], 3)
        self.assertEqual(self.job(budget=0)["remaining_bytes"], 0)

    def test_corrupt_cache_extra_files_and_manifest_pin(self):
        with self.assertRaises(ValueError):
            tool.run(self.inv, "0"*64, self.file, self.req, self.folder)
        self.folder.mkdir()
        block = self.folder / self.name
        block.write_bytes(b"BAD")
        with self.assertRaises(ValueError):
            self.job()
        self.assertEqual(block.read_bytes(), b"BAD")
        block.write_bytes(self.tail)
        (self.folder/"unknown").mkdir()
        with self.assertRaises(ValueError):
            self.job()

    def test_one_request_per_distinct_chunk(self):
        entry = dict(self.entry, bytes=self.offset*2, chunks=[h(self.prefix)]*2)
        rows = tool._rows(entry, [0, 1])
        self.assertEqual(len(rows), 1)
        self.assertEqual(next(iter(rows.values()))["indexes"], [0, 1])
        with self.assertRaises(ValueError):
            tool._rows(dict(entry, bytes=self.offset+1), [0, 1])

    def test_fetch_requires_explicit_limits(self):
        args = ["fetch", str(self.inv), str(self.req), str(self.folder),
                "--sha256", self.pin, "--path", self.file]
        for opts in ([], ["--budget-bytes", "3"], ["--request-sha256", self.req_pin]):
            with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
                tool.main([*args, *opts])
        self.assertFalse(self.folder.exists())


if __name__ == "__main__":
    unittest.main()
