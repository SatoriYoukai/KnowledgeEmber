"""Rebuild one KE static direct edition from a trusted, extracted seed. Python 3.10+."""

import argparse
from contextlib import redirect_stdout
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import build_opener
from zipfile import ZIP_STORED, ZipFile, ZipInfo


ROOT = Path(__file__).absolute().parent
TARGET_NAME = "KE-v0.3-static-direct.zip"
TARGET_SIZE = 38_203_173
TARGET_SHA = "03aeeb5b8a0e5ae3a17ab921b4a09f7485685050a1ffd44a845a5485431eda35"
SUMS_SHA = "d53f2aa8e5f69f3ca9af73c0115cf23031d2bb6826f34aaeefcc3f3c181132e6"
CATALOG_SHA = "ac5455140a05b8fcf8d935c84f0306a241e1b2470b3728e9e0b5f90e605f3f54"
GUIDE_SHA = "57ed31aaeec47c460a18695f89c136987f9eb3da4edd28b3aaf54c38f2893127"
PDF_TOTAL = 37_903_022
TEMPLATES = frozenset({
    "KE.txt", "SHA256SUMS", "core/KE.txt", "core/index.html", "core/locale-cn-card.html",
    "examples/powercalc/index.html", "find.html", "index.html",
    "offgrid-power/OFFGRID-POWER.txt", "offgrid-power/index.html",
    "practice/KE.txt", "practice/SHA256SUMS", "practice/index.html", "practice/references.json",
    "practice/parity-lesson/KE.txt", "practice/parity-lesson/index.html",
    "practice/stockbook/README.txt", "practice/stockbook/index.html",
    "resources/manuals/LICENSES_AND_SCOPE.html", "resources/manuals/catalog.json",
    "resources/manuals/index.html", "resources/manuals/manuals-ui.js",
})
MANUALS = ("cdc-104068", "cdc-132189", "cdc-140835", "cdc-158986")
LESSONS = ("cards", "classic", "hk", "record", "sort", "zj")
PDFS = {key: "resources/manuals/originals/" + key + ".pdf" for key in MANUALS}
PDFS.update({key: "practice/pdf/" + key + ".pdf" for key in LESSONS})
MEMBERS = TEMPLATES | set(PDFS.values())
SEED_FILES = {"AGENTS.md", "LICENSE-MIT.txt", "ke_sow.py", "ke_catalog.py", "seed.json", "SHA256SUMS"} | {
    "template/" + name for name in TEMPLATES}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def local(value, *, directory=False, missing=False):
    """Inspect existing path components without resolving symlinks. Never accept a drive root."""
    path = Path(value)
    require(".." not in path.parts and not (path.drive and not path.root), "Use a direct local path")
    path = path.absolute()
    require(path != Path(path.anchor) and not path.anchor.startswith(("\\\\", "//")),
            "Use a dedicated local path")
    for part in path.parts[1:]:
        require(":" not in part and "\\" not in part and not part.endswith((" ", ".")),
                "Unsafe local path component")
    for component in reversed((path, *path.parents)):
        try:
            info = component.lstat()
        except FileNotFoundError:
            if missing:
                require(component.parent.resolve(strict=True) == component.parent, "Do not use aliased paths")
                return path
            raise
        require(not stat.S_ISLNK(info.st_mode) and
                not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                "Symlinks and reparse points are not allowed")
        if component != path or directory:
            require(stat.S_ISDIR(info.st_mode), "Expected a directory")
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Expected an unlinked regular file")
    require(path.resolve(strict=True) == path, "Do not use aliased paths")
    return path


def read_small(path):
    with local(path).open("rb") as stream:
        data = stream.read(100_001)
    require(0 < len(data) <= 100_000, "Missing or oversized seed member")
    return data


def sums(files):
    return "".join(f"{sha256(data).hexdigest()}  {name}\n"
                   for name, data in sorted(files.items())).encode("ascii")


def recipe(templates):
    """Authenticate the original 31 member digests before trusting either PDF index."""
    require(templates.keys() == TEMPLATES, "Unexpected template set")
    raw = templates["SHA256SUMS"]
    require(sha256(raw).hexdigest() == SUMS_SHA, "Wrong edition of the template checksums")
    hashes = {line[66:]: line[:64] for line in raw.decode("ascii").splitlines()}
    require(hashes.keys() == MEMBERS - {"SHA256SUMS"} and
            raw == "".join(f"{h}  {n}\n" for n, h in sorted(hashes.items())).encode("ascii"),
            "Invalid static checksum list")
    for name in TEMPLATES - {"SHA256SUMS"}:
        require(sha256(templates[name]).hexdigest() == hashes[name], "Changed template: " + name)
    manuals = json.loads(templates["resources/manuals/catalog.json"])["items"]
    lessons = json.loads(templates["practice/references.json"])["references"]
    rows = [row for row in manuals if row["status"] == "available"] + lessons
    require(sorted(row["id"] for row in rows) == sorted(PDFS), "Unexpected source IDs")
    inputs = []
    for item in sorted(rows, key=lambda row: row["id"]):
        name = PDFS[item["id"]]
        url = urlsplit(item["url"])
        require(url.scheme == "https" and url.hostname and url.path.endswith(".pdf") and
                item["url"] == "https://" + url.hostname + url.path and
                item["sha256"] == hashes[name] and type(item["bytes"]) is int and item["bytes"] > 0,
                "Invalid PDF metadata: " + name)
        inputs.append(dict(target=name, url=item["url"], bytes=item["bytes"], sha256=hashes[name]))
    require(sum(row["bytes"] for row in inputs) == PDF_TOTAL and
            len({row["sha256"] for row in inputs}) == len(PDFS), "Wrong download footprint")
    return dict(schema=1, inputs=inputs, target=dict(name=TARGET_NAME, files=len(MEMBERS),
                bytes=TARGET_SIZE, sha256=TARGET_SHA), distribution_status="distribution_blocked")


def encode(doc):
    return (json.dumps(doc, sort_keys=True, indent=2) + "\n").encode("ascii")


def load(root):
    """Read a closed seed tree. No helper import before checking the code against its own pin."""
    root = local(root, directory=True)
    directories = {str(parent) for name in SEED_FILES for parent in Path(name).parents}
    files, pending = {}, [root]
    while pending:
        for path in pending.pop().iterdir():
            relative = path.relative_to(root)
            name = relative.as_posix()
            if str(relative) in directories:
                pending.append(local(path, directory=True))
            else:
                require(name in SEED_FILES, "Unexpected item in seed. Extract to an empty directory.")
                files[name] = read_small(path)
    require(files.keys() == SEED_FILES, "Incomplete seed")
    expected = files.pop("SHA256SUMS")
    require(sums(files) == expected, "Seed checksum mismatch")
    require(sha256(files["ke_catalog.py"]).hexdigest() == CATALOG_SHA, "Untrusted download helper")
    require(sha256(files["AGENTS.md"]).hexdigest() == GUIDE_SHA, "Untrusted instructions")
    templates = {name: files["template/" + name] for name in TEMPLATES}
    doc = recipe(templates)
    require(files["seed.json"] == encode(doc), "Source recipe differs from the pinned edition")
    spec = importlib.util.spec_from_file_location("ke_catalog", root / "ke_catalog.py")
    cat = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cat)
    return cat, templates, doc


def cache_plan(cat, inputs, cache):
    """A fresh, dedicated cache contains only the fixed digests or their partial files."""
    paths = {cat.cache_name(row) for row in inputs}
    allowed = paths | {Path(name).with_suffix(".part").name for name in paths}
    if cache.exists():
        for item in cache.iterdir():
            require(item.name in allowed, "Unexpected cache item or active lock. Use a dedicated cache.")
            local(item)
    report = []
    for row in inputs:
        path = cache / cat.cache_name(row)
        part = path.with_suffix(".part")
        require(not (path.exists() and part.exists()), "Conflicting complete and partial assets")
        remaining = cat.remaining(path, row)
        if not remaining and not path.exists():
            cat.verify_file(part, row)
        report.append(dict(**row, cache=path.name, remaining_bytes=remaining, verified=path.exists()))
    return report


def pdf_opener(cat):
    class SameHost(cat.TLSOnly):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            require(cat.https(req.full_url).hostname == cat.https(newurl).hostname,
                    "Unexpected redirect to a different host")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = build_opener(SameHost())
    opener.addheaders = [("User-Agent", "KnowledgeEmber/0.3 (personal offline reading; PDF verification)"),
                         ("Accept", "application/pdf")]
    return opener


def zip_info(name):
    info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    return info


def new_zip(value, *excluded):
    path = local(value, missing=True)
    require(path.suffix.lower() == ".zip" and not path.exists() and
            all(path != p and p not in path.parents and path not in p.parents for p in excluded),
            "Choose a new ZIP outside the inputs")
    return path


def rebuild(cat, templates, inputs, cache, out):
    """Stream a stored ZIP, verify before publication, and never replace a destination."""
    pdfs = {row["target"]: row for row in inputs}
    out.parent.mkdir(parents=True, exist_ok=True)
    local(out.parent, directory=True)
    require(shutil.disk_usage(out.parent).free >= TARGET_SIZE, "Insufficient space for output")
    expected = dict(sha256=TARGET_SHA, bytes=TARGET_SIZE)
    part = None
    try:
        with tempfile.NamedTemporaryFile(dir=out.parent, prefix=".ke-sow-", suffix=".part", delete=False) as f:
            part = Path(f.name)
            with ZipFile(f, "w", compression=ZIP_STORED) as archive:
                for name in sorted(MEMBERS):
                    if name in TEMPLATES:
                        archive.writestr(zip_info(name), templates[name])
                    else:
                        row = pdfs[name]
                        path = local(cache / cat.cache_name(row))
                        with path.open("rb") as source, archive.open(zip_info(name), "w") as dst:
                            need = row["bytes"]
                            while need:
                                block = source.read(min(need, 1024 * 1024))
                                require(block, "Short input during assembly")
                                dst.write(block)
                                need -= len(block)
                            require(not source.read(1), "Input grew during assembly")
            f.flush()
            os.fsync(f.fileno())
        cat.verify_file(part, expected)
        cat.promote(part, out)
        part = None
        cat.verify_file(out, expected)
    finally:
        if part is not None:
            part.unlink(missing_ok=True)


def run(root, action, cache, budget=None, out=None):
    require(action in {"plan", "fetch", "verify", "build"}, "Unknown action")
    require((action == "fetch") == (budget is not None) and
            (budget is None or type(budget) is int and budget >= 0),
            "Pass --budget-bytes with fetch only. Use a non-negative integer.")
    require((action == "build") == (out is not None), "Pass --out with build only")
    root = local(root, directory=True)
    cache = local(cache, directory=True, missing=True)
    require(root != cache and root not in cache.parents and cache not in root.parents,
            "The seed and the cache must be separate directories")
    cat, templates, doc = load(root)
    inputs = doc["inputs"]
    rows = cache_plan(cat, inputs, cache)
    total = sum(r["remaining_bytes"] for r in rows)
    report = dict(action=action, target=doc["target"], download_count=len(rows), download_bytes=PDF_TOTAL,
                  distribution_status=doc["distribution_status"])
    if action == "plan":
        return dict(**report, remaining_bytes=total, downloads=rows)
    selected = {"direct": {"inputs": [dict(**r, kind="download", id=Path(r["target"]).stem) for r in inputs]}}
    if action == "fetch":
        require(total <= budget, f"Need {total} payload bytes, budget is {budget}")
        with redirect_stdout(sys.stderr):
            report["fetched_bytes"] = cat.fetch(selected, cache, budget, pdf_opener(cat))
    cat.verify_cache(selected, cache)
    report["verified_count"] = len(rows)
    if action == "build":
        rebuild(cat, templates, inputs, cache, new_zip(out, root, cache))
        report.update(bytes=TARGET_SIZE, sha256=TARGET_SHA)
    return report


def build(root, cache, out):
    """Run the same offline verification and rebuild as the CLI."""
    return run(root, "build", cache, out=out)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("action", choices=("plan", "fetch", "verify", "build"))
    cli.add_argument("--cache", type=Path, default=ROOT.with_name(ROOT.name + "-assets"))
    cli.add_argument("--budget-bytes", type=int)
    cli.add_argument("--out", type=Path)
    cli.add_argument("--json", action="store_true", help="JSON is always emitted on success.")
    args = cli.parse_args(argv)
    try:
        print(json.dumps(run(ROOT, args.action, args.cache, args.budget_bytes, args.out), indent=2))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        cli.error(str(error))


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    main()
