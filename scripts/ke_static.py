"""Assemble a personal, static KE ZIP from trusted offline inputs. No requests or executables."""

import argparse
from hashlib import sha256
import io
import json
from pathlib import Path
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_STORED

if __package__:
    from . import ke_pack as pack, ke_reader as reader
else:
    import ke_pack as pack
    import ke_reader as reader


PROJECT = Path(__file__).resolve().parents[1]
LIMIT = 100_000_000
cat, practice, asm = pack.catalog, pack.ke_practice, reader.asm
# Optional, previously printed edition only. Locally generated PDFs need independent review.
PRINTS = {
    "handbook.pdf": ("KE-v0.2-handbook-9p.pdf", 786264,
                     "dac769286b01ccd0006f4217beca1bdc4f6079b6265037446c87b3aed88c7824"),
    "zhejiang.pdf": ("KE-v0.2-map-zhejiang-20261109.pdf", 4163325,
                     "ffed39955cd82ebf2cf56446608154fd69d83aad7a621a148ecb96d32beb2fe5"),
}


def section(text, enabled, html):
    start, end = ("<!-- PRINTS -->", "<!-- /PRINTS -->") if html else ("[PRINTS]", "[/PRINTS]")
    lines = text.splitlines()
    cat.require(lines.count(start) == lines.count(end) == 1 and lines.index(start) < lines.index(end),
                "Expected a single optional print section")
    left, right = lines.index(start), lines.index(end)
    text = "\n".join(lines[:left] + (lines[left+1:right] if enabled else []) + lines[right+1:]) + "\n"
    for name in PRINTS:
        cat.require(("print/" + name in text) == enabled, "Inconsistent print links")
    return text.encode("utf8")


def read(src, size=1_000_000):
    cat.require(cat.regular(src) and src.stat().st_nlink == 1 and src.stat().st_size <= size,
                f"Missing, linked or oversized input {src.name}")
    return src.read_bytes()


def stage(root, originals, cache, prints):
    for name in ("index.html", "KE.txt"):
        source = read(PROJECT / "static-reader" / name).decode("utf8")
        reader.write(root, name, section(source, prints is not None, name.endswith(".html")))
    for name in ("core/index.html", "core/KE.txt", "core/locale-cn-card.html",
                 "offgrid-power/index.html", "offgrid-power/OFFGRID-POWER.txt",
                 "examples/powercalc/index.html"):
        reader.write(root, name, read(PROJECT / name))
    manuals = originals / "resources/manuals"
    cat.require(reader.checked(manuals).is_dir(), "Choose a prepared source with resources/manuals")
    reader.prep.verify_manuals(originals)
    for path in asm.tree_files(manuals):
        reader.write(root, path.relative_to(originals).as_posix(), read(path, 12_000_000))
    reader.prep.verify_manuals(root)
    reader.write(root, "find.html", reader.prep.search_bytes(root))

    # Do not import scripts or copy editable pages from an already used device.
    kit = pack.practice_contents()
    rows = list(practice.references(cat, kit).values())
    practice.assemble(cat, kit, rows, cache, root / "practice")
    if prints is not None:
        for name, (src, size, digest) in PRINTS.items():
            payload = read(prints / src, size)
            cat.require(len(payload) == size and sha256(payload).hexdigest() == digest,
                        f"Unreviewed print attachment: {src}")
            reader.write(root, "print/" + name, payload)


def archive(root):
    files = asm.tree_files(root)
    cat.require(sum(f.stat().st_size for f in files) < LIMIT, "Static collection exceeds cap")
    payload = {f.relative_to(root).as_posix(): read(f, LIMIT) for f in files}
    payload["SHA256SUMS"] = practice.checksums(payload)
    cat.require(sum(map(len, payload.values())) <= LIMIT, "Extracted files exceed cap")
    buf = io.BytesIO()
    with ZipFile(buf, "w", compression=ZIP_STORED) as z:
        for name, data in sorted(payload.items()):
            info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, data)
    raw = buf.getvalue()
    cat.require(len(raw) <= LIMIT, "Static ZIP exceeds cap")
    return raw, dict(files=len(payload), extracted_bytes=sum(map(len, payload.values())),
                     bytes=len(raw), sha256=sha256(raw).hexdigest(),
                     sha256sums=sha256(payload["SHA256SUMS"]).hexdigest(),
                     status="distribution_blocked")


def build(originals, cache, prints=None, output=None, pin=None):
    originals, cache = map(reader.checked, (originals, cache))
    prints = None if prints is None else reader.checked(prints)
    cat.require((output is None) == (pin is None), "Supply both the output path and a trusted plan digest")
    if output is not None:
        output = reader.checked(output)
        cat.require(output.suffix.lower() == ".zip" and not output.exists()
                    and all(p is None or not asm.overlap(output, p) for p in (originals, cache, prints)),
                    "Choose a new ZIP outside all inputs")
    with tempfile.TemporaryDirectory(prefix="ke-static-") as name:
        root = reader.checked(Path(name))
        stage(root, originals, cache, prints)
        data, result = archive(root)
    result["prints"] = prints is not None
    if output is not None:
        cat.require(pin == result["sha256"], "Different contents or unexpected plan digest")
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as dst:
            dst.write(data)
        cat.verify_file(output, result)
    return result


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("plan", "build"))
    cli.add_argument("--manuals-from", required=True, type=Path)
    cli.add_argument("--practice-cache", required=True, type=Path)
    cli.add_argument("--prints", type=Path)
    cli.add_argument("--out", type=Path)
    cli.add_argument("--sha256")
    args = cli.parse_args(argv)
    if (args.action == "plan") != (args.out is None and args.sha256 is None):
        cli.error("Supply --out and --sha256 for build only")
    try:
        result = build(args.manuals_from, args.practice_cache, args.prints, args.out, args.sha256)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
