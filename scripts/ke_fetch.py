"""Inspect, fetch or verify the locked direct inputs of an extracted KE fetch kit."""

import argparse
from contextlib import redirect_stdout
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import stat
import sys


ROOT = Path(__file__).resolve().parent
FILES = ("AGENTS.md", "ke_catalog.py", "ke_fetch.py", "plans.json")
RAW = "raw.githubusercontent.com"
HOSTS = {
    "profile": {"github.com", "huggingface.co"},
    "manuals": {"stacks.cdc.gov"},
    "kiwix": {"codeload.github.com", RAW, "repo.msys2.org", "wrapdb.mesonbuild.com"},
    "ke-web": {"api.nuget.org", "builds.dotnet.microsoft.com"},
    "wiki": {"download.kiwix.org"},
    "ocr": {"gitlab.com", RAW, "registry.npmjs.org"},
    "glyphs": {RAW},
    "map-ui": {RAW, "registry.npmjs.org"},
    "maps": {"docs.protomaps.com", "github.com", "opendatacommons.org", RAW,
             "www.naturalearthdata.com", "www.openstreetmap.org"},
    "whisper": {"codeload.github.com", "github.com", "huggingface.co", RAW},
    "codex": {"github.com"},
}


def require(ok, why):
    if not ok:
        raise ValueError(why)


def checksums(files):
    return "".join(f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n" for name in FILES).encode("ascii")


def read_kit(root):
    # Check the fixed file set before importing the helper. The trusted ZIP hash travels separately.
    files = {}
    for name in (*FILES, "SHA256SUMS"):
        path = root / name
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and not
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                f"Unexpected kit file type: {name}")
        files[name] = path.read_bytes()
    require(files["SHA256SUMS"] == checksums(files), "Kit checksum mismatch. Restore the trusted archive.")
    spec = importlib.util.spec_from_file_location("ke_catalog", root / "ke_catalog.py")
    catalog = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(catalog)
    document = json.loads(files["plans.json"], object_pairs_hook=catalog.pairs)
    validate(catalog, document)
    return catalog, document


def check_asset(catalog, name, row):
    require("/" not in catalog.relative(name), "Invalid asset ID")
    catalog.check_record(row)
    require(set(row) == {"module", "url", "bytes", catalog.digest(row), "cache"}, "Invalid asset fields")
    require(row["cache"] == ".ke/assets/" + catalog.cache_name(row), "Non-canonical cache name")
    url = catalog.https(row["url"])
    require(url.hostname in HOSTS[row["module"]] and row["url"] == f"https://{url.hostname}{url.path}"
            and re.fullmatch(r"/[A-Za-z0-9_@+./~-]+", url.path)
            and not {"", ".", ".."}.intersection(url.path.rstrip("/").split("/")[1:])
            and ".pmtiles" not in url.path.lower(), f"Unexpected direct source for {name}")
    if row["module"] == "manuals":
        require(re.fullmatch(r"cdc-[0-9]+", name) and
                url.path == f"/view/cdc/{name[4:]}/cdc_{name[4:]}_DS1.pdf", "Expected a locked PDF")


def validate(catalog, document):
    require(set(document) == {"schema", "assets", "plans"} and document["schema"] == 1, "Unknown kit schema")
    assets = document["assets"]
    require(isinstance(assets, dict) and assets, "Missing direct inputs")
    sizes = {}
    for name, row in assets.items():
        check_asset(catalog, name, row)
        require(sizes.setdefault(row["cache"], row["bytes"]) == row["bytes"], "Conflicting asset sizes")
    keys, defaults, referenced = set(), set(), set()
    for plan in document["plans"]:
        require(set(plan) == {"capacity_gb", "profile", "default", "downloads", "download_count", "download_bytes"},
                "Unexpected plan field")
        size, profile, ids = plan["capacity_gb"], plan["profile"], plan["downloads"]
        require(type(size) is int and size > 0 and re.fullmatch(r"[a-z0-9-]+", profile)
                and (size, profile) not in keys and type(plan["default"]) is bool, "Invalid plan key")
        keys.add((size, profile))
        if plan["default"]:
            require(size not in defaults, "Repeated default")
            defaults.add(size)
        require(isinstance(ids, list) and ids and len(ids) == len(set(ids)), "Missing or repeated IDs")
        referenced.update(ids)
        paths = {assets[name]["cache"] for name in ids}
        require(len(paths) == plan["download_count"] and sum(sizes[p] for p in paths) == plan["download_bytes"],
                "Plan count or budget differs from locked inputs")
    require(referenced == assets.keys() and defaults == {n for n, _ in keys}, "Incomplete kit index")


def select(document, capacity, profile=None, modules=(), ids=()):
    require(not (modules and ids), "Select modules or asset IDs")
    plans = [p for p in document["plans"] if p["capacity_gb"] == capacity and
             (p["profile"] == profile if profile else p["default"])]
    require(len(plans) == 1, "Unavailable capacity/profile. Check AGENTS.md for supported choices.")
    plan, = plans
    assets = document["assets"]
    require(set(modules) <= {assets[i]["module"] for i in plan["downloads"]}, "Unknown module in this plan")
    require(set(ids) <= set(plan["downloads"]), "Unknown asset ID in this plan")
    inputs = [dict(assets[i], id=i, kind="download") for i in plan["downloads"]
              if (not modules or assets[i]["module"] in modules) and (not ids or i in ids)]
    require(inputs, "Empty selection")
    return plan["profile"], {"selected": {"inputs": inputs}}


def describe(catalog, selection, cache, capacity, profile):
    rows = {}
    for item in selection["selected"]["inputs"]:
        path = item["cache"]
        if path not in rows:
            target = cache / catalog.cache_name(item)
            need = catalog.remaining(target, item)
            ready = catalog.regular(target)
            if not ready and need == 0:
                catalog.verify_file(target.with_suffix(".part"), item)
            rows[path] = {k: item[k] for k in ("url", "bytes", catalog.digest(item), "cache")}
            rows[path].update(remaining_bytes=need, verified=ready, uses=[])
        use = dict(module=item["module"], id=item["id"])
        if item["url"] != rows[path]["url"]:
            use["url"] = item["url"]
        rows[path]["uses"].append(use)
    return dict(schema=1, capacity_gb=capacity, profile=profile, download_count=len(rows),
                download_bytes=sum(r["bytes"] for r in rows.values()),
                remaining_bytes=sum(r["remaining_bytes"] for r in rows.values()), downloads=list(rows.values()))


def render(plan):
    yield (f"{plan['capacity_gb']} GB / {plan['profile']}  {plan['download_count']} 件，"
           f"总量 {plan['download_bytes']} B，预计新增载荷 {plan['remaining_bytes']} B")
    for row in plan["downloads"]:
        yield f"{row['bytes']} B  剩余 {row['remaining_bytes']} B  {row['url']}"
        algo = "sha256" if "sha256" in row else "sha512"
        yield f"  {algo}={row[algo]}"
        yield f"  {row['cache']}  " + ("缓存已核验" if row["verified"] else "待完成")
        for use in row["uses"]:
            yield f"  {use['module']}/{use['id']} {use.get('url', '')}".rstrip()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("plan", "fetch", "verify"))
    parser.add_argument("--capacity", required=True, type=int, help="Decimal GB")
    parser.add_argument("--profile", help="Optional alternative for 128 GB")
    filters = parser.add_mutually_exclusive_group()
    filters.add_argument("--module", action="extend", nargs="+", default=[])
    filters.add_argument("--id", action="extend", nargs="+", default=[])
    parser.add_argument("--cache", type=Path, default=ROOT / ".ke/assets")
    parser.add_argument("--budget-bytes", type=int, help="Required for fetch, maximum new payload bytes")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "fetch":
            require(args.budget_bytes is not None and args.budget_bytes >= 0, "fetch requires --budget-bytes >= 0")
        else:
            require(args.budget_bytes is None, "Only fetch takes a budget")
        catalog, doc = read_kit(ROOT)
        profile, selected = select(doc, args.capacity, args.profile, args.module, args.id)
        cache = args.cache.absolute()
        require(cache != Path(cache.anchor) and cache != ROOT and cache not in ROOT.parents
                and ".." not in cache.parts, "Use a dedicated cache directory")
        if args.action == "plan":
            result = describe(catalog, selected, cache, args.capacity, profile)
            print(json.dumps(result, indent=2) if args.json else "\n".join(render(result)))
            return
        result = dict(action=args.action, capacity_gb=args.capacity, profile=profile,
                      verified_count=len(catalog.downloads(selected)))
        if args.action == "verify":
            catalog.verify_cache(selected, cache)
        else:
            with redirect_stdout(sys.stderr):
                result["fetched_bytes"] = catalog.fetch(selected, cache, args.budget_bytes)
        print(json.dumps(result) if args.json else f"OK  已核验 {result['verified_count']} 件，仅限直取文件。")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.stdout.reconfigure(encoding="utf-8")
    main()
