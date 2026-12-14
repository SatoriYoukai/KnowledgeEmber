"""Compose a local, relocatable Windows recipe. No download, no change to the inputs."""
from pathlib import Path
import argparse
import importlib.util
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ke_assembler", ROOT / "scripts/assemble-release.py")
asm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(asm)
prep = asm.PREPARE


def read(path):
    return json.loads(path.read_bytes())


MODULES = ("web", "wiki", "maps", "ocr", "whisper", "codex")


def inputs(work, modules):
    if not modules:
        return []
    requested = set(modules)
    if requested - set(MODULES):
        raise ValueError("Unknown module")
    if requested.intersection(("wiki", "maps", "ocr")):
        requested.add("web")
    spec = importlib.util.spec_from_file_location("ke_components", ROOT / "scripts/ke_components.py")
    comp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(comp)
    return comp.inputs(work, requested)


def check_preview(preview, profile):
    if not (preview / "Start-KE.exe").is_file():
        raise ValueError("Build launcher and run prepare-ke.py first")
    for path in ("guide.html", "find.html", "core/index.html", "core/KE.txt", "THIRD-PARTY.md"):
        if not (preview / path).is_file():
            raise ValueError(f"Missing preview file {path}")
    receipt = read(preview / "assets.json")
    keys = read(ROOT / "config/profiles.json")[profile]
    expected = prep.load_assets(False, keys)
    if receipt.get("schema") != 1 or sorted(receipt["assets"], key=lambda x: x["id"]) != sorted(expected, key=lambda x: x["id"]):
        raise ValueError("Preview assets do not match the selected profile. Use a dedicated directory.")
    for asset in expected:
        path = prep.output_path(preview, asset["target"])
        if asset["kind"] == "file":
            if not path.is_file() or path.stat().st_size != asset["bytes"]:
                raise ValueError(f"Missing or incomplete weight {path.name}")
        elif not (path / "llama-server.exe").is_file():
            raise ValueError(f"Missing llama-server.exe in {path}")
    prep.verify_manuals(preview)
    if (preview / "find.html").read_bytes() != prep.search_bytes(preview):
        raise ValueError("Stale offline index. Regenerate the preview in a new directory.")
    allowed = {"find.html", "THIRD-PARTY.md", "assets.json", "core", "models", "runtimes", "licenses"}
    allowed.update(p.name for p in (ROOT / "package").iterdir())
    for path in preview.iterdir():
        if path.name not in allowed:
            raise ValueError(f"Use an unused, dedicated preview. Unexpected item {path.name}")
    return expected


def locked_files(preview, assets):
    """Publish only recognized preview paths, pinning weights and unpacked runtime files."""
    expected = {}
    def add(row):
        key = prep.safe_path(row["path"]).as_posix()
        if key.casefold() in expected:
            raise ValueError(f"Duplicate package input: {key}")
        expected[key.casefold()] = row

    runtimes = read(ROOT / "config/runtime-files.json")
    for asset in assets:
        if asset["kind"] == "file":
            add(dict(path=asset["target"], bytes=asset["bytes"], sha256=asset["sha256"]))
        else:
            for row in runtimes[asset["sha256"]]:
                add(dict(row, path=asset["target"] + "/" + row["path"]))
    notice = ROOT / "THIRD-PARTY.md"
    add(dict(path=notice.name, bytes=notice.stat().st_size, sha256=prep.digest(notice)))
    for folder in ("package", "core", "licenses"):
        base = ROOT / folder
        for source in asm.tree_files(base, []):
            name = source.relative_to(base if folder=="package" else ROOT).as_posix()
            if name.startswith("resources/manuals/") or name == "Start-KE.exe":
                continue
            add(dict(path=name, bytes=source.stat().st_size, sha256=prep.digest(source)))
    # The launcher is stamped by the local compiler. The manuals and index have
    # already passed the independent catalogue and renderer checks.
    for item in asm.tree_files(preview):
        name = item.relative_to(preview).as_posix()
        if name in ("find.html", "assets.json", "Start-KE.exe") or name.startswith("resources/manuals/"):
            add(dict(path=name, bytes=item.stat().st_size, sha256=prep.digest(item)))
        elif name.casefold() not in expected:
            raise ValueError(f"Unexpected preview input: {name}")
    return list(expected.values())


def make_config(work, preview, destination, profile, modules, limit):
    work, preview, destination = [asm.checked_path(str(p.absolute())) for p in (work, preview, destination)]
    if asm.overlap(preview, destination):
        raise ValueError("Preview and release must be independent")
    assets = check_preview(preview, profile)
    components = inputs(work, modules)
    cfg = dict(schema=1, destination=str(destination), asset_store=str(work / "assets"),
               staging=str(work / "staging/assemble-release"), package_source=str(preview),
               limit_bytes=asm.byte_limit(limit), components=components, mutable_roots=["user","logs","work"],
               adopt_existing=[], package_files=locked_files(preview, assets), strict_package=True)
    return cfg


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", type=Path, default=ROOT / ".ke")
    p.add_argument("--preview", type=Path)
    p.add_argument("--destination", required=True, type=Path)
    p.add_argument("--profile", choices=list(read(ROOT / "config/profiles.json")), required=True)
    p.add_argument("--modules", nargs="*", choices=MODULES, default=[])
    p.add_argument("--limit-gb", type=int, default=112)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    cfg = make_config(args.work, args.preview or args.work / "preview-v0.2", args.destination,
                      args.profile, args.modules, args.limit_gb * 10**9)
    output = asm.checked_path(str(args.out.absolute()))
    for path in (cfg["package_source"], cfg["destination"], cfg["asset_store"], cfg["staging"]):
        if asm.overlap(output, Path(path)):
            p.error("Write the recipe outside preview, release, asset store and assembly staging")
    report = asm.describe_plan(asm.load_plan(cfg))
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as out:
        json.dump(cfg, out, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ready"] else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(str(exc))
