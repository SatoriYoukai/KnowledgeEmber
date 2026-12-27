"""Use a trusted KE practice kit to plan, acquire and bind a personal set of original PDFs."""

import argparse
from contextlib import redirect_stdout
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import stat
import sys
from urllib.request import build_opener


ROOT = Path(__file__).resolve().parent
# Target -> repository input. Do not enumerate any possibly used directory.
READER = {
    "index.html": "practice/index.html",
    "KE.txt": "practice/KE.txt",
    "references.json": "practice/references.json",
    "stockbook/index.html": "examples/stockbook/index.html",
    "stockbook/README.txt": "examples/stockbook/README.md",
    "parity-lesson/index.html": "examples/parity-lesson/index.html",
    "parity-lesson/KE.txt": "examples/parity-lesson/KE.txt",
}
KIT = {**READER, "AGENTS.md": "docs/PRACTICE.md", "ke_practice.py": "scripts/ke_practice.py",
       "ke_catalog.py": "scripts/ke_catalog.py"}
AFCD = "www.afcd.gov.hk"
TARGETS = {
    "zj": ("zjjcmspublic.oss-cn-hangzhou-zwynet-d01-a.internet.cloud.zj.gov.cn", [81, 82, 83]),
    "hk": (AFCD, [4, 5]), "sort": (AFCD, [1, 2]), "record": (AFCD, [2]),
    "cards": ("www.csunplugged.org", [1, 2]), "classic": ("classic.csunplugged.org", [1, 3, 4]),
}


def checksums(files):
    return "".join(f"{hashlib.sha256(body).hexdigest()}  {name}\n"
                   for name, body in sorted(files.items())).encode("ascii")


def mit_notice():
    """Shared by the source-checkout packers. Detached kits already carry these bytes."""
    path = ROOT.parent / "LICENSE"
    info = path.lstat()
    if (ROOT.name != "scripts" or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Missing or linked LICENSE")
    text = path.read_text(encoding="utf-8")
    start = text.index("## 1. Layer 0")
    notice = (text[start:text.index("\n---", start)].strip() + "\n").encode("utf-8")
    if hashlib.sha256(notice).hexdigest() != "b87eb149349738efb3350ec8c846e0c85eadf7d2bc86c0c30744fcbe6d98ed2f":
        raise ValueError("Review changed MIT notice before issuing a kit")
    return notice


def references(cat, files):
    doc = json.loads(files["references.json"], object_pairs_hook=cat.pairs)
    cat.require(doc["schema"] == 1 and doc["reviewed"] == "2026-12-15", "Unknown edition")
    cat.require([r["id"] for r in doc["references"]] == list(TARGETS), "Expected six unique sources")
    records = {}
    for row in doc["references"]:
        key = row["id"]
        host, pages = TARGETS[key]
        cat.check_record(row)
        url = cat.https(row["url"])
        cat.require(url.hostname == host and row["url"] == f"https://{host}{url.path}"
                    and re.fullmatch(r"/(?:[a-zA-Z0-9_./()~-]|%[0-9A-F]{2})+\.pdf", url.path)
                    and not {"", ".", ".."}.intersection(url.path[1:].split("/")),
                    "Unexpected PDF source")
        cat.require(row["pages"] == pages and cat.digest(row) == "sha256"
                    and row["bytes"] <= 32_000_000, "Invalid PDF metadata")
        marker = f'data-ref="{key}"'.encode()
        cat.require(files["index.html"].count(marker) == 1, "Missing or repeated reference")
        records[key] = dict(kind="download", seed="pdf/" + key + ".pdf",
                            **{k: row[k] for k in ("id", "url", "bytes", "sha256", "pages")})
    cat.require(len({r["sha256"] for r in records.values()}) == len(TARGETS), "Repeated digest")
    return records


def read_kit(root):
    files = {}
    for name in (*KIT, "LICENSE-MIT.txt", "SHA256SUMS"):
        src = root / name
        for parent in (src, src.parent):
            s = parent.lstat()
            if (stat.S_ISLNK(s.st_mode) or
                    getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise ValueError(f"Unexpected link in kit: {name}")
        if not src.is_file() or src.stat().st_nlink != 1 or src.stat().st_size > 1_000_000:
            raise ValueError(f"Unexpected kit input: {name}")
        files[name] = src.read_bytes()
    if files.pop("SHA256SUMS") != checksums(files):
        raise ValueError("Kit checksum mismatch. Restore the trusted archive.")
    spec = importlib.util.spec_from_file_location("ke_catalog", root / "ke_catalog.py")
    cat = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cat)
    return cat, files, references(cat, files)


def assemble(cat, files, rows, cache, dst):
    selection = {"practice": {"inputs": rows}}
    cat.verify_cache(selection, cache)
    cat.require(dst.is_absolute() and dst != Path(dst.anchor) and ".." not in dst.parts,
                "Use a new directory")
    cat.regular(dst / "SHA256SUMS")
    dst.mkdir(parents=True, exist_ok=False)
    cat.seed(selection, cache, dst)
    reader = {k: files[k] for k in READER}
    for row in rows:
        marker = f'data-ref="{row["id"]}"'.encode()
        url = f'{row["seed"]}#page={row["pages"][0]}'
        reader["index.html"] = reader["index.html"].replace(marker, marker + f' href="{url}"'.encode())
    pins = checksums(reader) + "".join(
        f'{row["sha256"]}  {row["seed"]}\n' for row in rows).encode("ascii")
    for name, data in {**reader, "SHA256SUMS": pins}.items():
        path = dst / name
        path.parent.mkdir(exist_ok=True, parents=True)
        with path.open("xb") as target:
            target.write(data)
        cat.verify_file(path, {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return {"files": len(reader) + len(rows) + 1, "sha256sums": hashlib.sha256(pins).hexdigest()}


def pdf_opener(cat):
    class SameHost(cat.TLSOnly):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            cat.require(cat.https(newurl).hostname == cat.https(req.full_url).hostname,
                        "Unexpected redirect to another host")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = build_opener(SameHost())
    opener.addheaders = [("User-Agent", "KnowledgeEmber/0.3 (personal offline reading; PDF verification)"),
                         ("Accept", "application/pdf")]
    return opener


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("plan", "fetch", "verify", "assemble"))
    p.add_argument("--cache", type=Path, default=ROOT / ".ke" / "assets")
    p.add_argument("--id", nargs="+", choices=tuple(TARGETS))
    p.add_argument("--budget-bytes", type=int)
    p.add_argument("--out", type=Path)
    args = p.parse_args(argv)
    if (args.action == "fetch") != (args.budget_bytes is not None):
        p.error("Specify --budget-bytes only and always for fetch")
    if (args.action == "assemble") != (args.out is not None):
        p.error("Specify --out only and always for assemble")
    if args.id and len(set(args.id)) != len(args.id):
        p.error("Repeated ID")
    try:
        cat, files, records = read_kit(ROOT)
        rows = [r for key, r in records.items() if not args.id or key in args.id]
        selection = {"practice": {"inputs": rows}}
        cache = args.cache.absolute()
        cat.require(cache != Path(cache.anchor) and ".." not in cache.parts, "Use a dedicated cache")
        report = {"action": args.action, "selected": [r["id"] for r in rows]}
        if args.action == "plan":
            report["remaining_bytes"] = sum(cat.remaining(cache / cat.cache_name(r), r) for r in rows)
            report["downloads"] = [dict(**r, cache=cat.cache_name(r)) for r in rows]
        elif args.action == "fetch":
            with redirect_stdout(sys.stderr):
                report["fetched_bytes"] = cat.fetch(selection, cache, args.budget_bytes, pdf_opener(cat))
            cat.verify_cache(selection, cache)
        elif args.action == "verify":
            cat.verify_cache(selection, cache)
        else:
            report.update(assemble(cat, files, rows, cache, args.out.absolute()))
        print(json.dumps(report, sort_keys=True))
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as e:
        p.error(str(e))


if __name__ == "__main__":
    main()
