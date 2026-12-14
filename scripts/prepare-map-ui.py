"""Prepare the pinned, fully local MapLibre/PMTiles basemap browser assets."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import time


WORK = Path(__file__).resolve().parents[1] / ".ke"
DEFAULT_STAGING = WORK / "staging/map-ui"
DEFAULT_DESTINATION = WORK / "assets-derived/map-ui"
FONT_STACK = ["NotoSansCJKsc-Regular"]
LANGUAGE = "zh-Hans"
SPRITES_COMMIT = "028c18f713baecad011301ff7a69acc39bcc2ae7"
PACKAGES = [
    {
        "name": "maplibre-gl", "version": "6.17.0", "file": "maplibre-gl-6.17.0.tgz",
        "url": "https://registry.npmjs.org/maplibre-gl/-/maplibre-gl-6.17.0.tgz",
        "bytes": 6234685,
        "integrity": "sha512-2chIZwpLGenoUQOcnm9Pk4SLbA8ppNFq8jlpXiq9vcYm3Y1wJ3fc82FL0GLwBaPYJCLzPv/mC46KEupVov75rQ==",
        "commit": "839df0849182abd7558a6727df16d8bdc4e4d15e",
        "license": "BSD-3-Clause",
        "members": {
            "dist/maplibre-gl.mjs": "vendor/maplibre/maplibre-gl.mjs",
            "dist/maplibre-gl-shared.mjs": "vendor/maplibre/maplibre-gl-shared.mjs",
            "dist/maplibre-gl-worker.mjs": "vendor/maplibre/maplibre-gl-worker.mjs",
            "dist/maplibre-gl.css": "vendor/maplibre/maplibre-gl.css",
            "LICENSE.txt": "vendor/maplibre/LICENSE.txt",
            "package.json": "vendor/maplibre/package.json",
        },
    },
    {
        "name": "pmtiles", "version": "4.5.0", "file": "pmtiles-4.5.0.tgz",
        "url": "https://registry.npmjs.org/pmtiles/-/pmtiles-4.5.0.tgz",
        "bytes": 96124,
        "integrity": "sha512-CBeD4SoUluFziGdy/8k7FOjQxQy486n+929W/tWophauvMICpkZ26vGBWhDt/6b1FZQWNaf4jFdT/5+q0Wii5w==",
        "commit": "3b10e67edb65c6b04549f74c0279cef8328d859c",
        "license": "BSD-3-Clause AND MIT",
        "members": {
            "dist/pmtiles.js": "vendor/pmtiles/pmtiles.js",
            "package.json": "vendor/pmtiles/package.json",
        },
    },
    {
        "name": "@protomaps/basemaps", "version": "5.7.2", "file": "basemaps-5.7.2.tgz",
        "url": "https://registry.npmjs.org/@protomaps/basemaps/-/basemaps-5.7.2.tgz",
        "bytes": 59103,
        "integrity": "sha512-K1Yk6bWdULulYg+R2QRVXx4NzJZan5YQhpejEG0c1/sXruJrfPIPZuakpf3jwAgVmjIRVQwAv+yRafDeN0aaUQ==",
        "commit": "3ea8293a28131c3dc63f1bb20827bdb8a76df06f",
        "license": "BSD-3-Clause",
        "members": {"package.json": "vendor/basemaps/package.json"},
    },
    {
        "name": "fflate", "version": "0.8.2", "file": "fflate-0.8.2.tgz",
        "url": "https://registry.npmjs.org/fflate/-/fflate-0.8.2.tgz",
        "bytes": 168507,
        "integrity": "sha512-cPJU47OaAoCbg0pBvzsgpTPhmhqI5eJjh/JIu8tPj5q+T7iLvW/JAYUqmE7KOB4R1ZyEhzBaIQpQpardBF5z8A==",
        "license": "MIT",
        "members": {"LICENSE": "vendor/pmtiles/fflate-LICENSE"},
    },
]
RAW_FILES = [
    ("pmtiles-LICENSE", "vendor/pmtiles/LICENSE", 1713,
     "0371c38f338835f7fc13ed71176f3d92144e22c8b736a31cced57adbbeb647b3",
     "https://raw.githubusercontent.com/protomaps/PMTiles/3b10e67edb65c6b04549f74c0279cef8328d859c/LICENSE", "BSD-3-Clause"),
    ("basemaps-LICENSE.md", "vendor/basemaps/LICENSE.md", 3289,
     "74f975cfedd168098c43b5cfd6e587e40604684c4ffcec3e90d24b3b09c061b0",
     "https://raw.githubusercontent.com/protomaps/basemaps/3ea8293a28131c3dc63f1bb20827bdb8a76df06f/LICENSE.md", "BSD-3-Clause"),
    ("basemaps-readme.md", "vendor/basemaps/UPSTREAM-README.md", 4691,
     "3c33200e82fbe2b2f64d2cfacd5001e0a56ece7f676972e692b600448ca80028",
     "https://raw.githubusercontent.com/protomaps/basemaps/3ea8293a28131c3dc63f1bb20827bdb8a76df06f/README.md", "BSD-3-Clause AND CC0-1.0"),
    ("sprites-LICENSE.md", "vendor/sprites/LICENSE.md", 1074,
     "46d0ca73c10d7366ef7bf3932d8508267096393ccc9ef3a41d1b1d1fe37023f1",
     "https://raw.githubusercontent.com/tangrams/icons/92510779634f4a006c61ea70e50cb8c52c765a81/LICENSE.md", "MIT"),
    ("assets-readme.md", "vendor/sprites/UPSTREAM-README.md", 1420,
     "0642fa83cf4315e564439a3fc461ef21303d54ce1f981cbae71a90bd46cc1ce0",
     f"https://raw.githubusercontent.com/protomaps/basemaps-assets/{SPRITES_COMMIT}/README.md", "MIT"),
    ("pmtiles-package-lock.json", "vendor/pmtiles/UPSTREAM-package-lock.json", 158922,
     "bb4207f9ec841ed88ddf864abf17f4c9ff28862ff82fdeab959110b1ffa27ed4",
     "https://raw.githubusercontent.com/protomaps/PMTiles/3b10e67edb65c6b04549f74c0279cef8328d859c/js/package-lock.json", "BSD-3-Clause"),
]
for sprite_name, size, sha256 in [
    ("light.json", 3549, "bfac76cf7ed5c2aa2992695904056a1c6b07785b7fd20e6c640cb44fd6244a2e"),
    ("light.png", 16174, "b6a34640917bdc57d0bd080836db33376371a3312ebe7b849045268015de3481"),
    ("light@2x.json", 3579, "1fb5b123fbe35d2e1f6ac171513ce01df89e671273a417ee89c44886a4c132f0"),
    ("light@2x.png", 28852, "23f6e9df27c2e9a14385763980a24e3608966bfc8192a106058bc2ca959ab563"),
]:
    RAW_FILES.append((sprite_name, f"vendor/sprites/{sprite_name}", size, sha256,
                      f"https://raw.githubusercontent.com/protomaps/basemaps-assets/{SPRITES_COMMIT}/sprites/v4/{sprite_name}", "MIT"))


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def fetch(url, path, size, expected, algorithm, curl):
    def matches(candidate):
        if not candidate.is_file() or candidate.is_symlink() or candidate.stat().st_size != size:
            return False
        actual = hashlib.new(algorithm, candidate.read_bytes()).digest()
        return actual == expected

    if path.exists():
        if not matches(path):
            raise ValueError(f"Cached input differs from the fixed source. Kept {path}")
        return path.read_bytes()
    partial = path.with_suffix(path.suffix + ".part")
    if partial.exists():
        if matches(partial):
            partial.replace(path)
            return path.read_bytes()
        retained = partial.with_name(partial.name + f".failed-{time.time_ns()}")
        partial.rename(retained)
        print(f"Retained earlier partial input. {retained}")
    subprocess.run([curl, "--disable", "--fail", "--location", "--silent", "--show-error",
                    "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "15",
                    "--max-time", "180", "--retry", "2", "--max-filesize", str(size), "--output", str(partial), url], check=True)
    if not matches(partial):
        raise ValueError(f"Downloaded input failed its fixed hash or size. Kept {partial}")
    partial.replace(path)
    return path.read_bytes()


def local_formatted_fonts(value):
    if isinstance(value, dict):
        return {key: ["literal", FONT_STACK] if key == "text-font" else local_formatted_fonts(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [local_formatted_fonts(item) for item in value]
    return value


def generate_style(source, node):
    generator = """
const fs = require('fs');
const vm = require('vm');
const context = {};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), context);
const b = context.basemaps;
const style = {
  version: 8,
  name: 'KE Zhejiang light Chinese',
  glyphs: '/glyphs/{fontstack}/{range}.pbf',
  sprite: '/vendor/sprites/light',
  sources: {protomaps: {type: 'vector', url: 'pmtiles:///maps/zhejiang.pmtiles',
    attribution: '<a href="https://protomaps.com">Protomaps</a> © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'}},
  layers: b.layers('protomaps', b.namedFlavor('light'), {lang: process.argv[2]})
};
process.stdout.write(JSON.stringify(style));
"""
    result = subprocess.run([node, "-e", generator, str(source), LANGUAGE], check=True,
                            stdout=subprocess.PIPE, encoding="utf-8")
    style = json.loads(result.stdout)
    for layer in style["layers"]:
        layout = layer.get("layout", {})
        if "text-font" in layout:
            layout["text-font"] = FONT_STACK
        if "text-field" in layout:
            layout["text-field"] = local_formatted_fonts(layout["text-field"])
    style["metadata"] = {
        "ke:generator": "@protomaps/basemaps@5.7.2",
        "ke:language": LANGUAGE,
        "ke:font-stack": FONT_STACK,
        "ke:changes": "Layout and formatted text runs use the packaged Noto CJK font. Runtime replaces all three resource URLs with absolute loopback URLs.",
    }
    return (json.dumps(style, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def validate_existing(destination, manifest):
    if manifest.get("schema") != 1 or manifest.get("kind") != "ke-map-ui":
        raise ValueError("The existing map UI manifest has an unsupported schema.")
    expected_packages = [{"name": item["name"], "version": item["version"]} for item in PACKAGES]
    if (manifest.get("packages") != expected_packages or manifest.get("sprites_commit") != SPRITES_COMMIT
            or manifest.get("font_stack") != FONT_STACK or manifest.get("language") != LANGUAGE):
        raise ValueError("Existing assets use a different fixed map UI version. Choose a new destination.")
    expected_paths = {path for package in PACKAGES for path in package["members"].values()}
    expected_paths.update(item[1] for item in RAW_FILES)
    expected_paths.add("vendor/basemaps/style-light-zh.json")
    if {item["path"] for item in manifest.get("files", [])} != expected_paths:
        raise ValueError("The map UI manifest is missing fixed browser assets or contains unexpected entries.")
    for entry in manifest["files"]:
        relative = Path(entry["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("An existing map UI manifest contains an invalid path.")
        path = destination / relative
        try:
            path.resolve().relative_to(destination.resolve())
        except ValueError as error:
            raise ValueError("A map UI manifest path escapes its asset directory.") from error
        if (not path.is_file() or path.is_symlink() or path.stat().st_size != entry["bytes"]
                or sha256(path.read_bytes()) != entry["sha256"]):
            raise ValueError(f"Existing map UI asset differs from its manifest. Kept {path}")
    runtime_manifest = destination / "vendor" / "map-ui-manifest.json"
    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    if not runtime_manifest.is_file() or runtime_manifest.read_text(encoding="utf-8") != manifest_text:
        raise ValueError("The browser-visible map UI manifest differs from the verified asset manifest.")
    return len(manifest["files"]), sum(entry["bytes"] for entry in manifest["files"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging", type=Path, default=DEFAULT_STAGING)
    parser.add_argument("--destination", type=Path, default=DEFAULT_DESTINATION)
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    staging, destination = args.staging.resolve(), args.destination.resolve()
    if not args.staging.is_absolute() or not args.destination.is_absolute():
        parser.error("Use absolute staging and destination paths.")
    if args.staging != staging or args.destination != destination:
        parser.error("Use direct directories without links or parent traversal.")
    if staging == Path(staging.anchor) or destination == Path(destination.anchor):
        parser.error("Use dedicated directories rather than volume roots.")
    if staging.is_relative_to(destination) or destination.is_relative_to(staging):
        parser.error("Staging and destination must be separate directories.")
    if staging.drive.casefold() != destination.drive.casefold():
        parser.error("Use staging and destination directories on the same volume for atomic publication.")
    if args.plan:
        print(json.dumps({"staging": str(staging), "destination": str(destination),
                          "packages": PACKAGES, "raw_files": RAW_FILES}, ensure_ascii=False, indent=2))
        return
    if destination.exists():
        manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
        count, size = validate_existing(destination, manifest)
        print(f"Verified existing map UI. {count} files, {size} bytes. {destination}")
        return
    if shutil.disk_usage(staging.anchor).free < 5 * 1024**3 + 50 * 1024**2:
        raise OSError("Map UI preparation must retain at least 5 GiB of free space.")
    curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
    node = shutil.which("node")
    if not curl or not node:
        raise OSError("The preparation machine needs curl and Node 24.")
    node_version = subprocess.check_output([node, "--version"], encoding="utf-8").strip()
    if not node_version.startswith("v24."):
        raise ValueError(f"Use the fixed Node 24 preparation runtime. Found {node_version}")
    staging.mkdir(parents=True, exist_ok=True)
    lock = staging / "prepare-ui.lock"
    lock_handle = lock.open("x", encoding="ascii")
    build = None
    try:
        with lock_handle:
            lock_handle.write(str(os.getpid()))
        build = Path(tempfile.mkdtemp(dir=staging, prefix="build-"))
        files, inputs = [], []

        def write_file(relative, data, source, license_name, source_member=None):
            output = build / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(data)
            files.append({"path": relative, "bytes": len(data), "sha256": sha256(data),
                          "source": source, "source_member": source_member, "license": license_name})

        basemaps_source = staging / "basemaps.js"
        for package in PACKAGES:
            expected = base64.b64decode(package["integrity"].split("-", 1)[1])
            path = staging / package["file"]
            data = fetch(package["url"], path, package["bytes"], expected, "sha512", curl)
            inputs.append({key: value for key, value in package.items() if key != "members"})
            inputs[-1]["sha256"] = sha256(data)
            with tarfile.open(path, "r:gz") as archive:
                for member, relative in package["members"].items():
                    entry = archive.getmember("package/" + member)
                    if not entry.isfile():
                        raise ValueError(f"The pinned package member is not a regular file. {member}")
                    write_file(relative, archive.extractfile(entry).read(), package["url"], package["license"], entry.name)
                if package["name"] == "@protomaps/basemaps":
                    basemaps_source.write_bytes(archive.extractfile("package/dist/basemaps.js").read())
        for name, relative, size, expected, url, license_name in RAW_FILES:
            data = fetch(url, staging / name, size, bytes.fromhex(expected), "sha256", curl)
            inputs.append({"url": url, "bytes": size, "sha256": expected, "license": license_name})
            write_file(relative, data, url, license_name)
        style = generate_style(basemaps_source, node)
        write_file("vendor/basemaps/style-light-zh.json", style,
                   "@protomaps/basemaps@5.7.2 generated by scripts/prepare-map-ui.py",
                   "BSD-3-Clause AND CC0-1.0")
        manifest = {
            "schema": 1, "kind": "ke-map-ui", "node_version": node_version,
            "packages": [{"name": item["name"], "version": item["version"]} for item in PACKAGES],
            "version_selection": "MapLibre 6.17.0 ESM was approved after reviewing GHSA-jrc7-96c5-q579. The main module, shared module and worker are kept together.",
            "security_advisory": "https://github.com/maplibre/maplibre-gl-js/security/advisories/GHSA-jrc7-96c5-q579",
            "sprites_commit": SPRITES_COMMIT, "font_stack": FONT_STACK,
            "language": LANGUAGE,
            "inputs": inputs, "files": sorted(files, key=lambda item: item["path"]),
        }
        manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        (build / "manifest.json").write_text(manifest_text, encoding="utf-8")
        (build / "vendor" / "map-ui-manifest.json").write_text(manifest_text, encoding="utf-8")
        count, size = validate_existing(build, manifest)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if build.resolve().parent != staging or destination.exists():
            raise ValueError("The output changed during preparation. The staged build was retained.")
        build.replace(destination)
        build = None
        print(f"Prepared map UI. {count} files, {size} bytes. {destination}")
    finally:
        lock.unlink(missing_ok=True)
        if build is not None:
            print(f"Retained incomplete build for inspection. {build}")


if __name__ == "__main__":
    main()
