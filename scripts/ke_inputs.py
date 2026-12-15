"""Explicit source choices for the same KE catalogue. No model, map tile or HTML guessing."""

import argparse
import json
from pathlib import Path

if __package__:
    from . import ke_catalog as cat, ke_fetch, ke_map_text
else:
    import ke_catalog as cat
    import ke_fetch
    import ke_map_text


def select(modules, map_text=False, wiki_mirror=None):
    """Filter only locked historical pages and optionally replace a single ZIM endpoint."""
    result = dict(modules)
    if map_text:
        cat.require("maps" in result, "No maps module in this selection")
        rows = result["maps"]["inputs"]
        pages = {s.file[:-4] + ".html": s.url for s in ke_map_text.SOURCES}
        omitted = [r for r in rows if r["id"] in pages]
        cat.require(set(pages) == ke_fetch.MAP_HTML and len(omitted) == len(pages)
                    and {r["id"]: r["url"] for r in omitted if r["kind"] == "download"} == pages,
                    "Map source pages do not match the locked set")
        remaining = [r for r in rows if r["id"] not in pages]
        cat.require({r["id"] for r in remaining if r["kind"] == "download"}
                    == {"go-pmtiles-1.31.2", "LICENSE-go-pmtiles.txt"}, "Unexpected map tools")
        result["maps"] = dict(result["maps"], inputs=remaining)
    if wiki_mirror is not None:
        cat.require("wiki" in result, "No wiki module in this selection")
        rows = result["wiki"]["inputs"]
        candidates = [r for r in rows if r["kind"] == "download"]
        cat.require(len(candidates) == 1, "Expected one ZIM")
        zim = candidates[0]
        url = ke_fetch.mirror_url(zim, wiki_mirror)
        result["wiki"] = dict(result["wiki"], inputs=[dict(r, url=url) if r is zim else r for r in rows])
    return result


def text_plan():
    return dict(folder=".ke/map-text", html_snapshot_verified=False, budget_bytes=ke_map_text.BUDGET,
                text_bytes=sum(row.size for row in ke_map_text.SOURCES),
                sources=[row.record() for row in ke_map_text.SOURCES])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("plan", "fetch", "verify", "seed"))
    parser.add_argument("--map-text", action="store_true",
                        help="Use separately verified map text. Excludes four historic pages only.")
    parser.add_argument("--wiki-mirror", choices=sorted(ke_fetch.WIKI_MIRRORS))
    parser.add_argument("--budget-bytes", type=int)
    parser.add_argument("--work", type=Path, default=cat.ROOT / ".ke")
    parser.add_argument("--cache", type=Path)
    parser.add_argument("modules", nargs="+")
    args = parser.parse_args(argv)
    try:
        cat.require(args.map_text or args.wiki_mirror, "Use ke_catalog.py for the original inputs")
        cat.require((args.action == "fetch") == (args.budget_bytes is not None),
                    "Supply a byte budget for fetch only")
        modules = cat.read_catalog()
        selection = select({k: modules[k] for k in args.modules}, args.map_text, args.wiki_mirror)
        work = args.work.absolute()
        cache = args.cache.absolute() if args.cache else work / "assets"
        cat.require(work.parent != work and cache.parent != cache
                    and ".." not in work.parts and ".." not in cache.parts, "Choose dedicated directories")
        if args.action == "plan":
            report = cat.plan(selection)
            if args.map_text:
                report["map_text"] = text_plan()
            if args.wiki_mirror:
                report["wiki_url"] = next(r["url"] for r in selection["wiki"]["inputs"]
                                          if r["kind"] == "download")
            print(json.dumps(report, indent=2))
            return
        if args.map_text:
            ke_map_text.verify(work / "map-text")
        if args.action == "fetch":
            cat.fetch(selection, cache, args.budget_bytes)
        elif args.action == "verify":
            cat.verify_cache(selection, cache)
        else:
            cat.seed(selection, cache, work)
        print(f"OK {args.action} {len(cat.downloads(selection))} direct entries"
              + (" and four frozen texts, not raw HTML" if args.map_text else ""))
    except (ValueError, OSError, TypeError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
