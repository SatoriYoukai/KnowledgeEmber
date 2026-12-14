"""Build the pinned, self-contained browser OCR module on the KE mother drive."""

import argparse
import base64
import hashlib
import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".ke"
SPEC = importlib.util.spec_from_file_location("ke_prepare", ROOT / "prepare-ke.py")
PREPARE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PREPARE)
DATA_COMMIT = "806cd9adc8c6e8abc11c782db1818c990576bebc"
DATA_ROOT = f"https://raw.githubusercontent.com/naptha/tessdata/{DATA_COMMIT}"
ARTIFACTS = [
    {
        "id": "ocr-tesseract-js-7.0.0",
        "url": "https://registry.npmjs.org/tesseract.js/-/tesseract.js-7.0.0.tgz",
        "bytes": 616435,
        "sha256": "9a93bf51c3387f945d10a24bf8b3a4bf2e45c7c7161b8242aafbaf9d3c4b606a",
        "integrity": "sha512-exPBkd+z+wM1BuMkx/Bjv43OeLBxhL5kKWsz/9JY+DXcXdiBjiAch0V49QR3oAJqCaL5qURE0vx9Eo+G5YE7mA==",
        "version": "7.0.0",
        "commit": "42eae669e4b3a66429d8516f078912cc747a89df",
        "license": "Apache-2.0",
    },
    {
        "id": "ocr-tesseract-core-7.0.0",
        "url": "https://registry.npmjs.org/tesseract.js-core/-/tesseract.js-core-7.0.0.tgz",
        "bytes": 16935308,
        "sha256": "ba584355515eaff877552022853c0e71f2cb70466e759d1d6940484929718ee0",
        "integrity": "sha512-WnNH518NzmbSq9zgTPeoF8c+xmilS8rFIl1YKbk/ptuuc7p6cLNELNuPAzcmsYw450ca6bLa8j3t0VAtq435Vw==",
        "version": "7.0.0",
        "commit": "acffef2b66eb44a31df297e11d905f4b39001068",
        "license": "Apache-2.0",
    },
    {
        "id": "ocr-eng-best-int",
        "url": DATA_ROOT + "/4.0.0_best_int/eng.traineddata.gz",
        "bytes": 2952873,
        "sha256": "45b4cb346724ac1774f1c36f42f182b887bcdb28ebe63e6fff90ac41f3fcff91",
        "version": "4.0.0_best_int",
        "commit": DATA_COMMIT,
        "license": "Apache-2.0",
    },
    {
        "id": "ocr-chi-sim-best-int",
        "url": DATA_ROOT + "/4.0.0_best_int/chi_sim.traineddata.gz",
        "bytes": 1718768,
        "sha256": "b8a23f10c7de500891eb458a8adc9cc58ab7f242f08b7d149f5e9aea4ad5db7c",
        "version": "4.0.0_best_int",
        "commit": DATA_COMMIT,
        "license": "Apache-2.0",
    },
    {
        "id": "ocr-tessdata-license",
        "url": DATA_ROOT + "/LICENSE",
        "bytes": 11357,
        "sha256": "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
        "commit": DATA_COMMIT,
        "license": "Apache-2.0",
    },
]
LICENSE_INPUTS = ROOT / "package" / "resources" / "ocr" / "licenses" / "UPSTREAM_INPUTS.json"


def load_license_inputs():
    metadata = json.loads(LICENSE_INPUTS.read_text(encoding="utf-8"))
    if metadata["schema"] != 1:
        raise ValueError("Unknown OCR license input schema.")
    ids = {asset["id"] for asset in ARTIFACTS}
    outputs = {"licenses/UPSTREAM_INPUTS.json", "licenses/tesseract-js-LICENSE.txt",
               "licenses/tesseract-js-package.json", "licenses/tesseract-core-LICENSE.txt",
               "licenses/tesseract-core-package.json", "licenses/tessdata-LICENSE.txt"}
    for asset in metadata["sources"]:
        if asset["id"] in ids or not re.fullmatch(r"[a-z0-9._-]+", asset["id"]):
            raise ValueError("Duplicate or invalid OCR license source ID.")
        ids.add(asset["id"])
        output = PREPARE.safe_path(asset["output"]).as_posix()
        if not output.startswith("licenses/") or output in outputs:
            raise ValueError("Duplicate or invalid OCR license output.")
        outputs.add(output)
        if not re.fullmatch(r"[a-f0-9]{64}", asset["sha256"]) or type(asset["bytes"]) is not int or asset["bytes"] <= 0:
            raise ValueError("OCR license source requires a fixed size and SHA-256.")
        if not any(asset["url"].startswith(f"https://{host}/")
                   for host in ("registry.npmjs.org", "raw.githubusercontent.com", "gitlab.com")):
            raise ValueError("Unexpected OCR license download source.")
    return metadata


def verify_integrity(path, integrity):
    digest = hashlib.sha512()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if base64.b64encode(digest.digest()).decode("ascii") != integrity.removeprefix("sha512-"):
        raise ValueError(f"Official npm integrity check failed {path}")


def archive_file(source, member_name, target):
    member = source.getmember(member_name)
    if not member.isfile():
        raise ValueError(f"Expected regular archive member {member_name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.extractfile(member) as read, target.open("wb") as write:
        shutil.copyfileobj(read, write, 1024 * 1024)


def assemble(archives, output, license_inputs):
    for name in ("index.html", "app.js", "styles.css", "recognition.html", "recognition.js"):
        shutil.copyfile(ROOT / "package" / "resources" / "ocr" / name, output / name)
    with tarfile.open(archives[0], "r:gz") as source:
        for name in ("tesseract.min.js", "worker.min.js", "tesseract.min.js.LICENSE.txt", "worker.min.js.LICENSE.txt"):
            archive_file(source, "package/dist/" + name, output / "vendor" / name)
        archive_file(source, "package/LICENSE.md", output / "licenses" / "tesseract-js-LICENSE.txt")
        archive_file(source, "package/package.json", output / "licenses" / "tesseract-js-package.json")
    with tarfile.open(archives[1], "r:gz") as source:
        for member in source.getmembers():
            path = PurePosixPath(member.name)
            if len(path.parts) == 2 and path.parts[0] == "package" and path.name.startswith("tesseract-core"):
                if path.name.endswith((".js", ".wasm")):
                    archive_file(source, member.name, output / "vendor" / "core" / path.name)
        archive_file(source, "package/LICENSE", output / "licenses" / "tesseract-core-LICENSE.txt")
        archive_file(source, "package/package.json", output / "licenses" / "tesseract-core-package.json")
    for build in ("", "-lstm", "-simd", "-simd-lstm", "-relaxedsimd", "-relaxedsimd-lstm"):
        if not (output / "vendor" / "core" / f"tesseract-core{build}.wasm.js").is_file():
            raise ValueError(f"Core archive lacks supported build {build}")
    (output / "lang").mkdir()
    shutil.copyfile(archives[2], output / "lang" / "eng.traineddata.gz")
    shutil.copyfile(archives[3], output / "lang" / "chi_sim.traineddata.gz")
    shutil.copyfile(archives[4], output / "licenses" / "tessdata-LICENSE.txt")
    for asset, archive in zip(license_inputs["sources"], archives[5:]):
        target = PREPARE.output_path(output, asset["output"])
        if asset.get("archive_member"):
            with tarfile.open(archive, "r:gz") as source:
                archive_file(source, asset["archive_member"], target)
            if not PREPARE.verify(target, asset["license_sha256"], asset["license_bytes"]):
                raise ValueError(f"Extracted license check failed {asset['id']}")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(archive, target)
    (output / "licenses" / "UPSTREAM_INPUTS.json").write_bytes(
        (json.dumps(license_inputs, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=WORK / "assets-derived/ocr-v3")
    parser.add_argument("--asset-store", type=Path, default=WORK / "assets")
    parser.add_argument("--staging", type=Path, default=WORK / "staging/ocr")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    paths = [args.destination, args.asset_store, args.staging]
    if any(not path.is_absolute() or path == Path(path.anchor) or path.resolve() != path for path in paths):
        parser.error("Use dedicated absolute directories for output, cache and staging.")
    destination, cache, staging = [path.resolve() for path in paths]
    for index, path in enumerate((destination, cache, staging)):
        if any(path.is_relative_to(other) or other.is_relative_to(path)
               for other in (destination, cache, staging)[index + 1:]):
            parser.error("Output, cache and staging directories must be separate.")
    license_inputs = load_license_inputs()
    assets = ARTIFACTS + license_inputs["sources"]
    print(f"OCR destination {destination}")
    print(f"Pinned download bytes {sum(asset['bytes'] for asset in assets)}")
    if args.plan:
        for asset in assets:
            print(f"  {asset['id']} {asset['bytes']} {asset['sha256']}")
        return
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if not curl:
        raise OSError("Preparation requires curl.")
    with PREPARE.prepare_locks(destination, cache, staging):
        PREPARE.check_space(destination, 100 * 1024 * 1024)
        archives = []
        for asset in assets:
            path = PREPARE.cached_asset(asset, cache, staging, curl)
            if asset.get("integrity"):
                verify_integrity(path, asset["integrity"])
            archives.append(path)
        with tempfile.TemporaryDirectory(dir=staging, prefix="module-") as temporary:
            output = Path(temporary)
            assemble(archives, output, license_inputs)
            files = [{"path": path.relative_to(output).as_posix(), "bytes": path.stat().st_size,
                      "sha256": PREPARE.digest(path)} for path in sorted(output.rglob("*")) if path.is_file()]
            manifest = {"schema": 1, "module": "KE offline OCR", "worker_count": 1,
                        "engine": "Tesseract.js 7.0.0", "languages": ["chi_sim", "eng"],
                        "cache_method": "none", "sources": assets, "files": files}
            (output / "manifest.json").write_bytes(
                (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            destination.mkdir(parents=True, exist_ok=True)
            for item in files:
                target = PREPARE.output_path(destination, item["path"])
                PREPARE.existing_matches(target, item["sha256"], item["bytes"])
            receipt = output / "manifest.json"
            receipt_target = PREPARE.output_path(destination, "manifest.json")
            PREPARE.existing_matches(receipt_target, PREPARE.digest(receipt), receipt.stat().st_size)
            for item in files:
                PREPARE.atomic_copy(output / item["path"], PREPARE.output_path(destination, item["path"]),
                                    item["sha256"], item["bytes"])
            PREPARE.atomic_copy(receipt, receipt_target, PREPARE.digest(receipt), receipt.stat().st_size)
        print(f"OCR module prepared {destination}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, tarfile.TarError) as error:
        print(f"KE OCR 制作失败 {error}", file=sys.stderr)
        raise SystemExit(1)
