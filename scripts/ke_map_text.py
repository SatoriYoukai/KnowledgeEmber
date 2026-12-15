"""Plan, fetch or verify four frozen KE map source texts. No repository required."""

import argparse
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from typing import NamedTuple


LIMIT = 100_000
CURL = "curl.exe" if os.name == "nt" else "curl"


class Source(NamedTuple):
    file: str
    title: str
    url: str
    size: int
    sha256: str
    body_sha256: str
    tag: str
    attribute: tuple[str, str] | None = None

    def record(self):
        return {"file": self.file, "title": self.title, "source": self.url, "bytes": self.size,
                "sha256": self.sha256, "body_text_sha256": self.body_sha256}


# Texts packaged with the 2026-11-09 Zhejiang tiles. Never learn locks from live pages.
SOURCES = (
    Source("LICENSE-ODbL.txt", "Open Data Commons Open Database License (ODbL) v1.0",
           "https://opendatacommons.org/licenses/odbl/1.0/index.html", 25788,
           "76d9c2bec5f27eb60ab3247e876b311aa4871b7e982cc5e80c161d6ee0468a4c",
           "19dfaa850651d1118426af7c294487c1aaf64f0beaae67def5d1cb5442565a01", "section"),
    Source("SOURCE-Protomaps.txt", "Basemap Downloads | Protomaps Docs",
           "https://docs.protomaps.com/basemaps/downloads", 1890,
           "0fa278ebf3dfe0ea1bc96b5afe46fc91c219889eb5f0642a21490cf4c5b6c8cb",
           "98e5ca71e27bc1f385ca27e9f6618a58c450ad8ed6c84216ea108ff26bc80c88", "main"),
    Source("SOURCE-OpenStreetMap-copyright.txt", "Copyright and License | OpenStreetMap",
           "https://www.openstreetmap.org/copyright", 5457,
           "dbf3047fa9462b6eebba596b59b2ee31ac0dd6a9039920cb5b7bd71152f3d155",
           "95618c2ecbdef3210266ffda2754b744b2a588c3c7f8df0617f32e7d7e04b3c7", "div", ("lang", "en")),
    Source("LICENSE-NaturalEarth-terms.txt", "Terms of Use | Natural Earth",
           "https://www.naturalearthdata.com/about/terms-of-use/", 4467,
           "1cfbfdab4bf549003899b0244755dad96c8411442bdbfe30fb4425d74c2eb17b",
           "d59f24a5056707592839da2cbe918ca74268e46e0969c79a560569fe1541dba2", "div", ("class", "entry")),
)
BUDGET = len(SOURCES) * LIMIT
# The locked ODbL address issues two permanent redirects on its own host.
# Match each target byte-for-byte. Never pass a server-supplied URL to curl.
ODBL_REDIRECTS = ("https://opendatacommons.org/licenses/odbl/1-0",
                  "https://opendatacommons.org/licenses/odbl/1-0/")


# Kept identical to prepare-zhejiang-map.py for a standalone download kit.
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


def prefix(source):
    return (source.title + "\n" + source.url + "\n\n").encode("utf-8")


def validate(source, data):
    head = prefix(source)
    if (len(data) != source.size or not data.startswith(head) or
            hashlib.sha256(data).hexdigest() != source.sha256 or
            hashlib.sha256(data[len(head):]).hexdigest() != source.body_sha256):
        raise ValueError(f"{source.file}: frozen text mismatch. Review the source; do not update the lock automatically.")


def extract(source, html):
    if len(html) > LIMIT:
        raise ValueError(f"{source.file}: response exceeds the page limit.")
    parser = DocumentText(source.tag, source.attribute)
    try:
        # The strict HTML path reads with universal newlines.
        parser.feed(html.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n"))
        parser.close()
        data = prefix(source) + parser.text().encode("utf-8")
    except (ValueError, AssertionError):
        raise ValueError(f"{source.file}: incomplete or invalid source text.") from None
    validate(source, data)
    return data


def plain(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Use direct local paths without links or reparse points.")
    return info


def directory(path, *, new=False):
    if ".." in path.parts or (os.name == "nt" and (path.drive.startswith("\\\\") or
                                                  any(":" in part for part in path.parts[1:]))):
        raise ValueError("Use a direct local directory.")
    path = path.absolute()
    if path == path.parent:
        raise ValueError("Use a dedicated directory, not a volume root.")
    for parent in reversed(path.parents):
        if not stat.S_ISDIR(plain(parent).st_mode):
            raise ValueError("The output parent must be an existing directory.")
    if new:
        try:
            path.lstat()
        except FileNotFoundError:
            return path
        raise ValueError("Fetch needs a new directory. Existing output was preserved.")
    if not stat.S_ISDIR(plain(path).st_mode):
        raise ValueError("Expected a directory of frozen texts.")
    return path


def verify(folder):
    folder = directory(folder)
    if {p.name for p in folder.iterdir()} != {s.file for s in SOURCES}:
        raise ValueError("The dedicated directory must contain exactly the four frozen TXT files.")
    for source in SOURCES:
        path = folder / source.file
        info = plain(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size != source.size:
            raise ValueError(f"{source.file}: wrong file type or size.")
        with path.open("rb") as handle:
            validate(source, handle.read(source.size + 1))
    return [source.record() for source in SOURCES]


def request(source, hop, limit):
    if source not in SOURCES or not 0 < limit <= LIMIT:
        raise ValueError("Invalid source or budget.")
    route = (source.url,) + (ODBL_REDIRECTS if source == SOURCES[0] else ())
    if not 0 <= hop < len(route):
        raise ValueError("Invalid source hop.")
    # One GET per invocation, no auto-follow, retry, output file or error body on disk.
    suffix = 5 + max(len(url) for url in ODBL_REDIRECTS)
    args = [CURL, "--disable", "--silent", "--fail", "--proto", "=https",
            "--connect-timeout", "15", "--max-time", "30", "--max-filesize", str(limit),
            "--output", "-", "--write-out", r"\n%{response_code} %{redirect_url}", route[hop]]
    try:
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as child:
            try:
                response = child.stdout.read(limit + suffix + 1)
                if len(response) > limit + suffix:
                    raise ValueError(f"{source.file}: oversized response.")
                code = child.wait(timeout=5)
            except BaseException:
                child.kill()
                raise
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError(f"{source.file}: failed to run {CURL} with HTTPS support.") from None
    data, delimiter, meta = response.rpartition(b"\n")
    status, space, redirect = meta.partition(b" ")
    if len(data) > limit or not delimiter or not space or not re.fullmatch(b"[0-9]{3}", status):
        raise ValueError(f"{source.file}: incomplete transfer.")
    if not code and status == b"200" and not redirect:
        return data, True
    if (not code and status == b"301" and hop + 1 < len(route)
            and redirect == route[hop + 1].encode("ascii")):
        return data, False
    raise ValueError(f"{source.file}: curl exit {code}, HTTP {status.decode('ascii')}.")


def fetch(folder, budget):
    if type(budget) is not int or budget < BUDGET:
        raise ValueError(f"Reserve at least {BUDGET} response bytes for the four fixed sources.")
    folder = directory(folder, new=True)
    texts, received = {}, 0
    for source in SOURCES:
        remaining, hop = LIMIT, 0
        while True:
            page, final = request(source, hop, remaining)
            received += len(page)
            remaining -= len(page)
            if final:
                break
            hop += 1
        texts[source.file] = extract(source, page)
        del page
    # No files before all four locks pass. Never replace an existing directory or file.
    folder.mkdir()
    for name, data in texts.items():
        with (folder / name).open("xb") as handle:
            handle.write(data)
    verify(folder)
    return received


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("Invalid command or arguments. See --help.")


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("plan", "fetch", "verify"):
        cmd = commands.add_parser(action, allow_abbrev=False)
        cmd.add_argument("--json", action="store_true", help="JSON is always used.")
        if action != "plan":
            cmd.add_argument("--out", required=True, type=Path, help="Dedicated four-file directory. Must be new for fetch.")
        if action == "fetch":
            cmd.add_argument("--budget-bytes", required=True, type=int, help=f"Reserve {BUDGET} response bytes.")
    try:
        args = parser.parse_args(argv)
        result = {"schema": 1, "command": args.command, "kind": "ke-map-visible-text",
                  "page_limit_bytes": LIMIT, "budget_bytes": BUDGET, "text_bytes": sum(s.size for s in SOURCES),
                  "fetch_requires": CURL + " with HTTPS", "sources": [s.record() for s in SOURCES],
                  "allowed_301_route": [SOURCES[0].url, *ODBL_REDIRECTS],
                  "html_snapshot_verified": False}
        if args.command == "fetch":
            result["response_bytes"] = fetch(args.out, args.budget_bytes)
        elif args.command == "verify":
            verify(args.out)
        result["ok"] = True
        result["verified"] = args.command != "plan"
    except (OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=True))
        return 1
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
