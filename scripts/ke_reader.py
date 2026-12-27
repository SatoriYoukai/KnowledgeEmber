"""Build a standalone Windows reader from verified web/map/OCR receipts and reviewed manuals."""

import argparse
import importlib.util
import json
from pathlib import Path
import tempfile


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ke_release", ROOT / "scripts/ke_release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
asm, prep = release.asm, release.prep
LIMIT = 500_000_000

# No crawler over the checkout, uploads, runtime state or the enclosing manuals source.
SOURCES = {
    "Read-KE.cmd": "reader/Read-KE.cmd",
    "guide.html": "reader/guide.html",
    "resources/index.html": "reader/home.html",
    "core/index.html": "core/index.html",
    "core/KE.txt": "core/KE.txt",
    "core/locale-cn-card.html": "core/locale-cn-card.html",
    "offgrid-power/index.html": "offgrid-power/index.html",
    "offgrid-power/OFFGRID-POWER.txt": "offgrid-power/OFFGRID-POWER.txt",
    "examples/powercalc/index.html": "examples/powercalc/index.html",
    "config/tier-a-rules.json": "config/tier-a-rules.json",
    "LICENSE": "LICENSE",
    "THIRD-PARTY.md": "THIRD-PARTY.md",
}
for directory, names in (
    ("maps", ("index.html", "map-ui.js", "map-ui.css")),
    ("ocr", ("index.html", "app.js", "styles.css", "recognition.html", "recognition.js",
             "licenses/UPSTREAM_INPUTS.json")),
    ("vendor", ("ke-home.css",)),
):
    for name in names:
        target = "resources/" + directory + "/" + name
        SOURCES[target] = "package/" + target


def checked(path):
    return asm.checked_path(str(path.absolute()))


def write(root, relative, payload):
    dest = root / prep.safe_path(relative)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("xb") as f:
        f.write(payload)


def prepare(staging, originals):
    """The entire originals subtree must reproduce the generation rules, even in plan mode."""
    manuals = originals / "resources/manuals"
    if not checked(manuals).is_dir():
        raise ValueError("Choose a prepared bundle with resources/manuals")
    prep.verify_manuals(originals)
    for target, rel in SOURCES.items():
        src = prep.plain_source(ROOT / rel)
        if src.stat().st_nlink != 1:
            raise ValueError(f"Linked reader input: {rel}")
        payload = src.read_bytes()
        if target == "Read-KE.cmd":
            payload = payload.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        write(staging, target, payload)
    for path in asm.tree_files(manuals):
        if path.stat().st_nlink != 1:
            raise ValueError("Linked manuals input")
        write(staging, path.relative_to(originals).as_posix(), path.read_bytes())
    prep.verify_manuals(staging)
    write(staging, "find.html", prep.search_bytes(staging))
    return [dict(path=f.relative_to(staging).as_posix(), bytes=f.stat().st_size, sha256=prep.digest(f))
            for f in asm.tree_files(staging)]


def reader(work, originals, output, *, build=False, pin=None):
    work, originals, output = map(checked, (work, originals, output))
    if output.exists():
        raise ValueError("Choose a new output directory. Keep the original intact.")
    if asm.overlap(originals, output) or any(asm.overlap(output, work / s)
                                             for s in ("assets", "assets-derived", "staging")):
        raise ValueError("Keep the output independent of source, build and cache directories")
    components = release.inputs(work, ("web", "maps", "ocr"))
    # The assembler consumes a sealed preview. Limit this temporary folder to small reader
    # files and manuals, and copy the larger checked inputs directly from their producers.
    with tempfile.TemporaryDirectory(prefix="ke-reader-") as tmp:
        staging = checked(Path(tmp))
        cfg = dict(schema=1, package_source=str(staging), package_files=prepare(staging, originals),
                   strict_package=True, destination=str(output), mutable_roots=[],
                   asset_store=str(work / "assets"), staging=str(work / "staging/reader-assembly"),
                   components=components, limit_bytes=LIMIT)
        plan = asm.describe_plan(asm.load_plan(cfg))
        expected = plan["expected_manifest_sha256"]
        if not plan["ready"] or not expected:
            raise ValueError("Reader requires a complete pinned plan")
        if not build:
            return plan
        if pin != expected:
            raise ValueError("The plan has changed or the supplied SHA-256 differs")
        # Fail on a destination created since planning. A failed build stays inspectable.
        output.mkdir(parents=True, exist_ok=False)
        result = asm.assemble(cfg)
        if result["manifest_sha256"] != expected:
            raise ValueError("Reader receipt differs from plan")
        verification = asm.verify_release(output, LIMIT, expected)
        if not verification["ok"]:
            raise ValueError("Fresh reader failed verification")
        return dict(plan=plan, verification=verification)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "build"))
    parser.add_argument("--work", type=Path, default=ROOT / ".ke")
    parser.add_argument("--manuals-from", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sha256", help="expected_manifest_sha256 from the matching reader plan")
    a = parser.parse_args(argv)
    build = a.action == "build"
    if build != (a.sha256 is not None):
        parser.error("Supply --sha256 for build only")
    try:
        print(json.dumps(reader(a.work, a.manuals_from, a.out, build=build, pin=a.sha256),
                         ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
