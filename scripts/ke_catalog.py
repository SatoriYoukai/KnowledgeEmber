"""Validate and fetch Knowledge Ember module inputs. Never execute a recipe."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "catalog" / "modules.json"
CHUNK = 1024 * 1024


def require(condition, why):
    if not condition:
        raise ValueError(why)


def pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate key: " + key)
        result[key] = value
    return result


def regular(path):
    """Reject links and Windows reparse points, including ancestor directories."""
    for part in reversed((path, *path.parents)):
        try:
            info = part.lstat()
        except FileNotFoundError:
            return False
        require(not stat.S_ISLNK(info.st_mode) and
                not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                f"link or reparse point: {part}")
        if part != path:
            require(stat.S_ISDIR(info.st_mode), f"not a directory: {part}")
    require(stat.S_ISREG(info.st_mode), f"not a regular file: {path}")
    return True


def relative(name):
    # All recipe names are ASCII relative paths generated from source manifests.
    require(isinstance(name, str) and name, "missing relative path")
    for part in name.split("/"):
        require(re.fullmatch(r"[a-zA-Z0-9_@+.~-]+", part) and
                not part.endswith(".") and
                not re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", part, re.I),
                f"invalid path: {name}")
    return name


def https(url):
    require(isinstance(url, str) and url.isascii() and "\\" not in url
            and not re.search(r"[\x00-\x20\x7f]", url), "invalid URL")
    p = urlsplit(url)
    require(p.scheme == "https" and p.hostname and p.username is None and
            p.password is None and p.port in (443, None) and not p.fragment, "HTTPS URL required")
    return p


def digest(row):
    return "sha512" if "sha512" in row else "sha256"


def check_record(row):
    require(type(row["bytes"]) is int and row["bytes"] > 0, "invalid byte count")
    algo = digest(row)
    require(len({"sha256", "sha512"}.intersection(row)) == 1 and
            re.fullmatch(r"[0-9a-f]{%d}" % (hashlib.new(algo).digest_size * 2), row[algo]),
            "missing or invalid digest")


def verify_file(path, row):
    require(regular(path), f"missing: {path}")
    require(path.stat().st_size == row["bytes"], f"length mismatch: {path}")
    h = hashlib.new(digest(row))
    with path.open("rb") as f:
        for data in iter(lambda: f.read(CHUNK), b""):
            h.update(data)
    require(h.hexdigest() == row[digest(row)], f"hash mismatch: {path}")


def read_catalog(path=CATALOG, root=ROOT):
    doc = json.loads(path.read_text(encoding="utf8"), object_pairs_hook=pairs)
    require(doc["schema"] == 1 and doc["basis"]["status"] == "distribution_blocked",
            "unknown catalog version or distribution status")
    modules = doc["modules"]
    require(isinstance(modules, dict) and modules, "empty catalog")
    targets, sizes = set(), {}
    for key, mod in modules.items():
        require(re.fullmatch(r"[a-z][a-z0-9-]*", key), "invalid module")
        require(mod["mode"] in {"copy", "build", "range", "subset"}, "unknown build mode")
        require(mod["inputs"] and mod["reference_files"] and mod["note"] and mod["label"],
                "incomplete module: " + key)
        require(all(dep in modules and dep != key for dep in mod["runtime"]), "invalid dependency")
        script = mod["builder"]
        if script is not None:
            require(relative(script).startswith("scripts/") and regular(root / script),
                    f"missing builder: {script}")
        ids = set()
        for item in mod["inputs"]:
            identifier = relative(item["id"]).lower()
            require("/" not in identifier and identifier not in ids, f"duplicate or invalid ID: {identifier}")
            ids.add(identifier)
            url = https(item["url"])
            require(not url.query or item["kind"] == "repo" and url.hostname == "nominatim.openstreetmap.org"
                    and all(v.split("=")[0] in ("q", "format", "polygon_geojson", "limit")
                            for v in url.query.split("&")), "unexpected query string")
            kind = item["kind"]
            require(kind in {"download", "archive", "repo", "range"}, f"unknown source type: {kind}")
            if kind == "range":
                require(key == "maps" and re.fullmatch("[0-9a-f]{64}", item["blake3"]) and
                        type(item["limit_bytes"]) is int and
                        0 < item["limit_bytes"] <= 2**30 < item["bytes"] and
                        item["whole_hash_verified"] is False, "invalid range-only source")
            else:
                check_record(item)
                fingerprint = item[digest(item)]
                require(sizes.setdefault(fingerprint, item["bytes"]) == item["bytes"],
                        "inconsistent byte count for repeated digest")
            if kind in {"repo", "archive"}:
                name = relative(item["path"])
                if kind == "repo":
                    require(name.startswith("config/"), "invalid repository input")
                    verify_file(root / name, item)
            if "seed" in item:
                name = relative(item["seed"]).lower()
                require(kind == "download" and name.startswith(("staging/", "assets-derived/"))
                        and name not in targets, "unsafe seed path or duplicate destination")
                targets.add(name)
            if kind == "download":
                require(not url.path.lower().endswith(".pmtiles"), "bulk basemap downloads prohibited")
            if "kiwix_source" in item:
                require(key == "kiwix" and kind == "download" and item["kiwix_source"] is True,
                        "invalid source-lock entry")
        for item in mod.get("review_files", []):
            check_record(item)
            require(relative(item["path"]).startswith("config/"), "invalid review file")
            if "url" in item:
                require(not https(item["url"]).query, "unexpected query string")
            verify_file(root / item["path"], item)
        for item in mod["reference_files"]:
            check_record(item)
            relative(item["path"])
    return modules


def cache_name(item):
    algo = digest(item)
    return ("" if algo == "sha256" else algo + "-") + item[algo] + ".asset"


def downloads(selection):
    result = {}
    for module in selection.values():
        for row in module["inputs"]:
            if row["kind"] == "download":
                result.setdefault(cache_name(row), row)
    return result


def plan(selection):
    summary = {}
    for key, mod in selection.items():
        rows = downloads({key: mod})
        summary[key] = {
            "inputs": len(rows), "bytes": sum(r["bytes"] for r in rows.values()),
            "not_fetched": [r["id"] for r in mod["inputs"] if r["kind"] != "download"],
            "runtime": mod["runtime"], "note": mod["note"],
        }
    return {"download_bytes": sum(row["bytes"] for row in downloads(selection).values()),
            "modules": summary}


class TLSOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def remaining(path, row):
    if regular(path):
        verify_file(path, row)
        return 0
    part = path.with_suffix(".part")
    if not regular(part):
        return row["bytes"]
    info = part.stat()
    require(info.st_nlink == 1 and info.st_size <= row["bytes"], f"unsafe partial: {part}")
    return row["bytes"] - info.st_size


def promote(part, target):
    # Both paths refer to files in the same cache. Never replace an existing name.
    if os.name == "nt":
        part.rename(target)
    else:
        os.link(part, target)
        part.unlink()


def fetch_one(path, item, need, opener):
    part = path.with_suffix(".part")
    start = item["bytes"] - need
    if need:
        headers = {"Accept-Encoding": "identity"}
        if start:
            headers["Range"] = f"bytes={start}-"
        request = Request(item["url"], headers=headers)
        try:
            response = opener.open(request, timeout=60)
        except HTTPError as err:
            raise ValueError(f"{item['id']}: HTTP {err.code}") from None
        with response:
            https(response.geturl())
            require(response.status == (206 if start else 200), f"{item['id']}: unexpected HTTP status")
            hdr = response.headers
            if start:
                require(hdr.get("Content-Range") ==
                        f"bytes {start}-{item['bytes'] - 1}/{item['bytes']}", "incorrect resumed range")
            require(hdr.get("Content-Encoding", "identity") == "identity", "encoded body")
            require(hdr.get("Content-Length", str(need)) == str(need), "wrong response size")
            with part.open("ab" if regular(part) else "xb") as f:
                require(f.tell() == start, "partial changed")
                while need:
                    data = response.read(min(need, CHUNK))
                    require(data and len(data) <= need, f"{item['id']}: incomplete download")
                    f.write(data)
                    need -= len(data)
    verify_file(part, item)
    promote(part, path)


def fetch(selection, cache, budget, opener=None):
    require(budget >= 0, "budget must be non-negative")
    require(cache != Path(cache.anchor), "use a dedicated cache directory")
    regular(cache / ".ke-catalog.lock")
    cache.mkdir(parents=True, exist_ok=True)
    lock = cache / ".ke-catalog.lock"
    with lock.open("x") as handle:
        handle.write(str(os.getpid()))
    try:
        jobs = []
        for filename, item in downloads(selection).items():
            target = cache / filename
            need = remaining(target, item)
            if not target.exists():
                jobs.append((target, item, need))
        total = sum(need for _, _, need in jobs)
        require(total <= budget, f"need {total} payload bytes, budget is {budget}")
        require(total <= shutil.disk_usage(cache).free, "insufficient free space")
        for path, row, need in jobs:
            print(f"fetch {row['id']}  {need} bytes", flush=True)
            fetch_one(path, row, need, opener or build_opener(TLSOnly()))
        return total
    finally:
        lock.unlink()


def verify_cache(selection, cache):
    for key, row in downloads(selection).items():
        verify_file(cache / key, row)


def seed(selection, cache, work):
    require(work != Path(work.anchor), "use a dedicated work directory")
    verify_cache(selection, cache)
    locks = {}
    for filename, row in downloads(selection).items():
        if row.get("kiwix_source"):
            locks[row["url"]] = {"bytes": row["bytes"], "sha256": row["sha256"]}
        if "seed" not in row:
            continue
        dest = work / relative(row["seed"])
        if not regular(dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            with (cache / filename).open("rb") as source, dest.open("xb") as target:
                shutil.copyfileobj(source, target, CHUNK)
        verify_file(dest, row)
    if locks:
        dest = work / "staging/kiwix-ucrt64/source-cache-lock.json"
        if regular(dest):
            require(json.loads(dest.read_bytes(), object_pairs_hook=pairs) == locks,
                    "Kiwix source-cache lock differs")
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("x", encoding="utf8") as f:
                json.dump(locks, f, indent=2)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    for action in ("check", "plan", "fetch", "verify", "seed", "reference"):
        p = commands.add_parser(action)
        if action in {"fetch", "verify", "seed"}:
            p.add_argument("--cache", type=Path, default=ROOT / ".ke/assets")
        if action == "fetch":
            p.add_argument("--budget-bytes", type=int, required=True, help="Maximum new response payload bytes.")
        if action == "seed":
            p.add_argument("--work", type=Path, default=ROOT / ".ke")
        if action == "reference":
            p.add_argument("--root", type=Path, required=True, help="Compare selected historical release samples.")
        if action == "plan":
            p.add_argument("--json", action="store_true")
        if action != "check":
            p.add_argument("modules", nargs="*" if action == "plan" else "+")
    args = parser.parse_args(argv)
    modules = read_catalog()
    if args.cmd == "check":
        print(f"OK: {len(modules)} modules, {len(downloads(modules))} unique direct inputs (no network).")
        return
    names = args.modules or list(modules)
    require(all(k in modules for k in names), "unknown module, choose from " + ", ".join(modules))
    selected = {key: modules[key] for key in names}
    if args.cmd == "plan":
        report = plan(selected)
        if args.json:
            print(json.dumps(report, ensure_ascii=True, indent=2))
        else:
            for key, details in report["modules"].items():
                print(f"{key:10} {details['inputs']:3} downloads {details['bytes']:14} B  {details['note']}")
            print(f"Direct inputs only, deduplicated: {report['download_bytes']} bytes")
        return
    if args.cmd == "reference":
        for mod in selected.values():
            for row in mod["reference_files"]:
                verify_file(args.root.absolute() / row["path"], row)
        print("OK: historical samples only, not a release verification.")
        return
    cache = args.cache.absolute()
    if args.cmd == "fetch":
        total = fetch(selected, cache, args.budget_bytes)
        print(f"Fetched {total} new payload bytes.")
    elif args.cmd == "seed":
        seed(selected, cache, args.work.absolute())
    else:
        verify_cache(selected, cache)
    print("OK: direct inputs only. No recipes executed, no release or rights approval.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as exc:
        sys.exit(f"Catalog error: {exc}")
