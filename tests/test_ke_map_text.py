"""Offline regression tests for the standalone map source texts and opt-in builder path."""

from contextlib import redirect_stdout
import hashlib
import importlib.util
import inspect
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def load(filename):
    spec = importlib.util.spec_from_file_location(filename[:-3], SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


TEXT = load("ke_map_text.py")
MAP = load("prepare-zhejiang-map.py")
BODY = b"Visible & fixed\n"


def fixture(source):
    data = TEXT.prefix(source) + BODY
    return source._replace(size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                           body_sha256=hashlib.sha256(BODY).hexdigest())


def html(source):
    attr = ' %s="%s"' % source.attribute if source.attribute else ""
    return (f'<nav>Outside</nav><{source.tag}{attr}><script>hidden-nonce</script>'
            f'\r\n<p>Visible &amp; fixed</p></{source.tag}><footer>Ignore me</footer>').encode()


class Reply:
    def __init__(self, data, code=0):
        self.stdout = io.BytesIO(data)
        self.code = code

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.stdout.close()

    def wait(self, timeout):
        return self.code

    def kill(self):
        pass


class MapTextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ke-map-text-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.folder = self.base / "资料"
        self.samples = tuple(fixture(s) for s in TEXT.SOURCES)

    def make_folder(self):
        self.folder.mkdir()
        for source in self.samples:
            (self.folder / source.file).write_bytes(TEXT.prefix(source) + BODY)

    def test_isolated_plan_uses_frozen_sources_and_original_parser(self):
        single = self.base / "ke_map_text.py"
        shutil.copyfile(SCRIPTS / single.name, single)
        result = subprocess.run([sys.executable, "-I", "-B", str(single), "plan", "--json"],
                                cwd=self.base, capture_output=True, check=True)
        plan = json.loads(result.stdout)
        self.assertFalse(plan["verified"])
        self.assertFalse(plan["html_snapshot_verified"])
        self.assertEqual(plan["budget_bytes"], 400000)
        self.assertEqual(plan["page_limit_bytes"], 100000)
        self.assertEqual(plan["text_bytes"], 37602)
        self.assertEqual({p.name for p in self.base.iterdir()}, {single.name})
        self.assertEqual(inspect.getsource(MAP.DocumentText), inspect.getsource(TEXT.DocumentText))
        self.assertEqual([(s.file, s.title, s.url, s.tag, s.attribute) for s in TEXT.SOURCES],
                         [(stem+".txt", title, url, tag, attr)
                          for stem, title, url, _, _, tag, attr in MAP.SOURCE_DOCUMENTS])
        self.assertEqual([s.size for s in TEXT.SOURCES], [25788,1890,5457,4467])
        for row, source in zip(plan["sources"], TEXT.SOURCES):
            self.assertEqual(row, source.record())

    def test_no_network_on_invalid_selection_budget_or_reused_output(self):
        self.make_folder()
        with patch.object(TEXT.subprocess, "Popen") as run:
            for command in (["fetch","--out",str(self.base / "new"),"--budget-bytes","399999"],
                            ["fetch","--out",str(self.folder),"--budget-bytes","400000"],
                            ["fetch","--out",str(self.base / "other"),"--budget-bytes","400000",
                             "--url","https://example.invalid/replacement"],
                            ["plan","--insecure"], ["plan","--proxy","other"]):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(TEXT.main(command), 1)
                self.assertFalse(json.loads(buf.getvalue())["ok"])
            run.assert_not_called()
        self.assertFalse((self.base / "new").exists())
        self.assertEqual(len(list(self.folder.iterdir())), 4)

    def test_exact_redirects_share_one_cap_curl_never_follows_or_saves_html(self):
        redirects = [b"x" * 10 + b"\n301 " + url.encode() for url in TEXT.ODBL_REDIRECTS]
        bodies = [html(s) for s in self.samples]
        replies = [Reply(data) for data in redirects + [page + b"\n200 " for page in bodies]]
        with patch.object(TEXT, "SOURCES", self.samples), patch.object(TEXT.subprocess, "Popen", side_effect=replies) as run:
            self.assertEqual(TEXT.fetch(self.folder, 400000), 20 + sum(map(len, bodies)))
            self.assertEqual([r["file"] for r in TEXT.verify(self.folder)], [s.file for s in self.samples])
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual([args[-1] for args in commands],
                         [self.samples[0].url, *TEXT.ODBL_REDIRECTS, *(s.url for s in self.samples[1:])])
        self.assertEqual([args[args.index("--max-filesize")+1] for args in commands],
                         ["100000","99990","99980","100000","100000","100000"])
        for cmd in commands:
            self.assertEqual(cmd[1], "--disable")
            self.assertEqual(cmd[cmd.index("--proto")+1], "=https")
            self.assertEqual(cmd[cmd.index("--output")+1], "-")
            self.assertFalse({"--insecure","--location","--retry","--proxy","--cookie-jar"}.intersection(cmd))
        self.assertEqual({p.name for p in self.folder.iterdir()}, {s.file for s in self.samples})
        for source in self.samples:
            self.assertEqual((self.folder / source.file).read_bytes(), TEXT.prefix(source) + BODY)

    def test_redirect_cap_transport_errors_and_private_payloads_fail_closed(self):
        cases = [(b"private-nonce\n301 https://example.invalid/",0),
                 (b"private-nonce\n301 " + TEXT.ODBL_REDIRECTS[0].encode()+b"?q=token",0),
                 (b"private-nonce\n302 " + TEXT.ODBL_REDIRECTS[0].encode(),0),
                 (b"private-nonce\n403 ",22), (b"private-nonce\n200 ",23),
                 (b"x"*100001+b"\n200 ",0), (b"\xff\n200 ",0), (b"<main>private-nonce\n200 ",0)]
        for data, code in cases:
            with patch.object(TEXT.subprocess, "Popen", return_value=Reply(data,code)) as run:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(TEXT.main(["fetch","--out",str(self.folder),"--budget-bytes","400000"]),1)
                self.assertFalse(json.loads(buf.getvalue())["ok"])
                self.assertNotIn("private-nonce", buf.getvalue())
                self.assertNotIn("token", buf.getvalue())
                run.assert_called_once()
                self.assertFalse(self.folder.exists())
        with self.assertRaises(ValueError):
            TEXT.request(self.samples[0]._replace(url="https://example.invalid/"), 0, 100000)

    def test_last_source_change_prevents_any_publication(self):
        replies = [(html(s),True) for s in self.samples]
        replies[-1] = (replies[-1][0].replace(b"fixed",b"other"), True)
        with patch.object(TEXT, "SOURCES", self.samples), patch.object(TEXT,"request",side_effect=replies):
            with self.assertRaisesRegex(ValueError, "mismatch"):
                TEXT.fetch(self.folder, 400000)
        self.assertFalse(self.folder.exists())

    def test_offline_verify_binds_name_prefix_size_full_and_body_hash(self):
        self.make_folder()
        first = self.samples[0]
        file = self.folder / first.file
        data = file.read_bytes()
        for wrong in (first._replace(title="Other"), first._replace(url="https://example.invalid/"),
                      first._replace(sha256="0"*64), first._replace(body_sha256="0"*64),
                      first._replace(size=len(data)+1)):
            with self.assertRaises(ValueError):
                TEXT.validate(wrong, data)
        with patch.object(TEXT, "SOURCES", self.samples), patch.object(TEXT.subprocess, "Popen") as run:
            self.assertEqual(len(TEXT.verify(self.folder)), 4)
            file.write_bytes(data[:-1]+b"!")
            with self.assertRaisesRegex(ValueError, "mismatch"):
                TEXT.verify(self.folder)
            file.write_bytes(data)
            (self.folder/"extra.html").write_bytes(b"extra")
            with self.assertRaisesRegex(ValueError, "exactly"):
                TEXT.verify(self.folder)
            file.unlink()
            with self.assertRaisesRegex(ValueError, "exactly"):
                TEXT.verify(self.folder)
            run.assert_not_called()

    def test_linked_text_rejected(self):
        self.make_folder()
        target = self.folder / self.samples[0].file
        original = target.rename(self.base / "stand-in")
        try:
            target.symlink_to(original)
        except OSError:
            # Non-admin Windows hosts may not permit symlink creation.
            info = SimpleNamespace(st_mode=0, st_file_attributes=TEXT.stat.FILE_ATTRIBUTE_REPARSE_POINT)
            with self.assertRaisesRegex(ValueError, "links"):
                TEXT.plain(SimpleNamespace(lstat=lambda: info))
            return
        with patch.object(TEXT, "SOURCES", self.samples), self.assertRaisesRegex(ValueError, "links"):
            TEXT.verify(self.folder)

    def test_valid_frozen_text_staged_without_html_and_metadata_is_explicit(self):
        self.make_folder()
        staging = self.base / "staging"
        with patch.object(TEXT, "SOURCES", self.samples), patch.object(MAP,"verify_source_text", TEXT.verify):
            records = MAP.stage_verified_source_text(self.folder, staging)
        with patch.object(MAP,"fixed_download") as download:
            combined = MAP.license_records(staging, records)
            self.assertEqual(len(combined), 5)
            self.assertEqual(download.call_count, 1)
            self.assertEqual(download.call_args.args[1].name, "LICENSE-go-pmtiles.txt")
            for record in combined[1:]:
                self.assertEqual(record["source_kind"], "frozen-visible-text")
                self.assertFalse(record["html_snapshot_verified"])
                self.assertNotIn("source_snapshot", record)
                self.assertEqual((staging/record["file"]).read_bytes(), (self.folder/record["file"]).read_bytes())
            (staging / records[0]["file"]).write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "changed"):
                MAP.license_records(staging, records)

    def test_wrong_text_stops_before_tool_or_map_requests(self):
        self.make_folder()
        staging = self.base / "staging"
        staging.mkdir()
        args = SimpleNamespace(staging=staging, destination=self.base/"dest", init_budget=False,
                               verified_source_text=self.folder)
        with patch.object(MAP,"RangeBudget") as ledger, patch.object(MAP,"fixed_download") as download:
            ledger.return_value.path.is_file.return_value = True
            with self.assertRaisesRegex(ValueError,"wrong file type or size"):
                MAP.prepare(args)
            download.assert_not_called()
            self.assertFalse(any(staging.glob("*.txt")))
            ledger.return_value.snapshot.assert_called_once()

    def test_default_builder_keeps_exact_html_lock_and_metadata(self):
        source = self.samples[0]
        page = html(source)
        spec = (source.file[:-4],source.title,source.url,len(page),hashlib.sha256(page).hexdigest(),
                source.tag,source.attribute)
        self.folder.mkdir()
        (self.folder/(spec[0]+".html")).write_bytes(page)
        with patch.object(MAP,"SOURCE_DOCUMENTS",[spec]), patch.object(MAP,"LICENSES",[]):
            record, = MAP.license_records(self.folder)
            self.assertEqual(record["source_snapshot"]["sha256"], spec[4])
            self.assertEqual(record["sha256"],source.sha256)
            self.assertNotIn("source_kind",record)
            (self.folder/(spec[0]+".html")).write_bytes(page.replace(b"hidden",b"secret"))
            with self.assertRaisesRegex(ValueError, "failed verification"):
                MAP.license_records(self.folder)


if __name__ == "__main__":
    unittest.main()
