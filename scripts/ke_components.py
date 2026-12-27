"""Freeze local v0.2 module receipts into file-scoped, SHA-256-bound assembly inputs."""

from pathlib import Path
import hashlib
import importlib.util
import json

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ke_module_checks", ROOT / "scripts/ke_catalog.py")
checks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checks)
require, relative = checks.require, checks.relative
MODULES = {"web", "wiki", "maps", "ocr", "whisper", "codex"}
CONFIG = ROOT / "config/components.json"
WIKI = ROOT / "config/wiki-content-windows-x64.json"


def _read(path):
    require(checks.regular(path), f"Missing input: {path}")
    data = path.read_bytes()
    value = json.loads(data, object_pairs_hook=checks.pairs)
    require(isinstance(value, dict), f"Expected an object: {path}")
    return value, {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _hash(path):
    require(checks.regular(path), f"Missing input: {path}")
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return {"bytes": path.stat().st_size, "sha256": h.hexdigest()}


def _record(data):
    require(isinstance(data, dict) and "sha256" in data, "Missing file digest")
    # MapLibre 6.17.0 intentionally ships an empty shared ESM placeholder.
    if type(data["bytes"]) is int and data["bytes"] == 0:
        require(data["sha256"] == hashlib.sha256(b"").hexdigest(), "Invalid empty file digest")
    else:
        checks.check_record(data)
    return {"bytes": data["bytes"], "sha256": data["sha256"]}


def _index(files, field="path"):
    result, names = {}, set()
    require(isinstance(files, list), "A file inventory must be a list")
    for row in files:
        key = relative(row[field])
        require(key.casefold() not in names, f"Duplicate file: {key}")
        names.add(key.casefold())
        result[key] = _record(row)
    return result


def _fixed(table):
    return _index([{"path": name, "bytes": size, "sha256": sha}
                   for name, (size, sha) in table.items()])


def _entry(name, path, destination, data):
    result = dict(id=name, source=str(path), target=relative(destination), kind="file", **_record(data))
    if destination.lower().endswith(".log"):
        require(destination.startswith("build-records/"), "Build log outside its dedicated directory")
        result["include_build_log"] = True
    return result


def _sources(rows, catalog):
    def signature(row):
        return row["url"], row["bytes"], row["sha256"]

    expected = [signature(row) for row in catalog["inputs"] if row["kind"] == "download"]
    require(sorted(signature(row) for row in rows) == sorted(expected), "Producer source locks differ")


def _maps(info, directory, catalog):
    base, = (s for s in catalog["inputs"] if s["kind"] == "range")
    source = info["source"]
    guard = source["range_guard"]
    require(source["url"] == base["url"] and source["bytes"] == base["bytes"]
            and source["published_blake3"] == base["blake3"] and info["zooms"] == [0, 15]
            and source["full_source_hash_verified"] is False
            and guard["failure"] is None and guard["limit_bytes"] == base["limit_bytes"]
            and 0 < guard["body_bytes_read"] <= guard["reserved_bytes"] <= base["limit_bytes"], "Map source or Range budget mismatch")
    items = [info["boundary"], info["output"], *info["licenses"], *info["build_evidence"]]
    result = _index(items, "file")
    budget, receipt = _read(directory / "range-budget-snapshot.json")
    require(receipt == result["range-budget-snapshot.json"] and
            budget["source_url"] == base["url"] and budget["region_sha256"] == info["boundary"]["sha256"]
            and budget["limit_bytes"] == base["limit_bytes"] and budget["reserved_bytes"] == guard["reserved_bytes"],
            "Map budget evidence is inconsistent")
    return result


def _glyphs(info, directory, catalog, spec, locked):
    require(info["completeBmp"] is True and info["rangeSize"] == 256 and
            info["fontstack"] == "NotoSansCJKsc-Regular", "Unexpected font coverage")
    _sources(info["inputs"], catalog)
    rows = _index(info["files"] + [info["supplementaryBatch"]])
    for name, pinned in locked.items():
        if name.startswith("licenses/"):
            rows[name] = pinned
    batch_path = "batches/nonbmp-181248-181503/batch.json"
    batch, stamp = _read(directory / batch_path)
    require(stamp == rows[batch_path] and batch["requiredCodepoint"] == "U+2C497"
            and batch["file"]["sha256"] == rows["NotoSansCJKsc-Regular/181248-181503.pbf"]["sha256"],
            "Missing or inconsistent supplementary glyph receipt")
    for key, name in (("producer", "prepare-map-glyphs.mjs"), ("probeProducer", "probe-nonbmp-glyph.mjs")):
        require(batch[key]["sha256"] == _hash(ROOT / "scripts" / name)["sha256"],
                f"Rebuild glyphs with {name} from this checkout")
    evidence = _index(batch["browserEvidence"])
    if batch.get("browserReview") == "pending":
        require(not evidence and info.get("browserReview") == "pending", "Invalid pending glyph review")
    else:
        require(batch.get("browserReview") == "historical" and evidence == _fixed(spec["historical_browser"]),
                "Historical browser evidence must be complete")
        locked.update(evidence)
        rows.update(evidence)
    if batch["previousManifest"]:
        previous = _index([batch["previousManifest"]])
        path = "batches/nonbmp-181248-181503/previous-glyph-manifest.json"
        require(list(previous) == [path], "Unexpected previous glyph inventory")
        old, stamp = _read(directory / path)
        require(stamp == previous[path] and _index(old["files"]) ==
                {k: v for k, v in rows.items() if k.endswith(".pbf") and not k.endswith("181248-181503.pbf")},
                "Prior BMP files differ")
        rows.update(previous)
        locked.update(previous)
    return rows


def _kiwix(info, spec, locked):
    require(info["module"] == "kiwix-windows-x64-ucrt64" and info["version"] == "3.8.2"
            and info["status"] == "internal-candidate" and
            all(info["validation"][k] == "passed" for k in
                ("restricted_path_help", "restricted_path_version", "malformed_percent_http_400")),
            "Unexpected Kiwix version or failed validation")
    for path in spec["repo"]:
        locked["build-scripts/" + relative(path)] = _hash(ROOT / path)
    rows = _index(info["files"])
    # The original binary set has four locally compiled programs/libraries.
    # Each one must point to the supplied source archive(s), including patches.
    sources = info["published_sources"]
    for entry in sources.values():
        require(rows[relative(entry["path"])]["sha256"] == entry["sha256"], "Kiwix source digest mismatch")
        if "signature_path" in entry:
            require(relative(entry["signature_path"]) in rows, "Missing Kiwix archive signature")
    runtime = {path for path in rows if path.startswith("runtimes/windows-x64-kiwix/")}
    bindings = info["binary_bindings"]
    require(len(bindings) == len(runtime) == 40 and {r["path"] for r in bindings} == runtime,
            "Incomplete Kiwix binary bindings")
    for binding in bindings:
        require(rows[binding["path"]]["sha256"] == binding["sha256"] and
                binding["source_ids"] and set(binding["source_ids"]) <= sources.keys() and
                set(binding["dependency_files"]) <= runtime,
                f"Invalid source or dependency binding: {binding['path']}")
    return rows


def _web_sources():
    """Match build-ke-web.ps1 on this checkout, with original file bytes."""
    root = ROOT / "src/KeWeb"
    paths = [root / name for name in ("global.json", "KeWeb.csproj")]
    paths.append(ROOT / "config/tier-a-rules.json")
    # Inputs to the KE.ReviewedCorpus embedded resource are part of the build.
    paths += [ROOT / name for name in (
        "core/KE.txt", "core/index.html", "core/locale-cn-card.html",
        "offgrid-power/index.html", "offgrid-power/OFFGRID-POWER.txt", "examples/powercalc/index.html",
    )]
    paths += [ROOT / "scripts" / name for name in ("dev-env.ps1", "build-ke-web.ps1")]
    paths += [item for item in root.rglob("*.cs") if not any(
        name.startswith(".") or name.casefold() in {"bin", "obj"}
        for name in item.relative_to(root).parent.parts)]
    return {item.relative_to(ROOT).as_posix(): _hash(item) for item in paths}


def _web_packages(catalog):
    package_rows = []
    for item in catalog["inputs"]:
        if not item["url"].endswith(".nupkg"):
            continue
        package, version, filename = item["url"].split("/")[-3:]
        require(filename == f"{package}.{version}.nupkg" and version == "10.0.14", "Invalid runtime package")
        package_rows.append(dict(package=package, version=version, file=filename, url=item["url"], **_record(item)))
    require(len(package_rows) == 2, "Expected two runtime packages")
    return sorted(package_rows, key=lambda row: row["package"])


def _inventory(spec, directory, info, marker, catalog, locked):
    key = spec["id"]
    if key == "ke-web":
        require(info["self_contained"] is True and info["runtime_identifier"] == "win-x64"
                and info["sdk"] == "10.0.403" and info["runtime"] == "10.0.14"
                and info["target_framework"] == "net10.0", "Unexpected web runtime")
        require(_index(info.get("source_files", [])) == _web_sources(),
                "Web source snapshot missing or changed. Rebuild with scripts/build-ke-web.ps1.")
        packages = info.get("runtime_packages", [])
        require(isinstance(packages, list) and sorted(packages, key=lambda r: r["package"]) == _web_packages(catalog),
                "Unexpected or missing NuGet runtime packages. Rebuild ke-web.")
    elif key == "ocr":
        _sources(info["sources"], catalog)
        require(info["engine"] == "Tesseract.js 7.0.0" and set(info["languages"]) == {"chi_sim", "eng"},
                "Unexpected OCR version or languages")
        # The preview contributes these files. Verify the generated copies too,
        # and omit them from the additional components to avoid double ownership.
        for path in spec["preview"]:
            locked[relative(path)] = _hash(ROOT / "package/resources/ocr" / path)
    elif key == "codex":
        package, source = catalog["inputs"]
        require(info["component"] == "openai-codex-cli" and info["version"] == "rust-v0.169.0"
                and info["package_sha256"] == package["sha256"] and info["source_archive_sha256"] == source["sha256"]
                and info["version_output"] == "codex-cli 0.169.0", "Unexpected Codex receipt")
    elif key == "map-ui":
        _sources(info["inputs"], catalog)
        require(info["kind"] == "ke-map-ui" and marker == _hash(directory / "manifest.json"),
                "Map UI receipt mismatch")
    elif key == "maps":
        return _maps(info, directory, catalog)
    elif key == "glyphs":
        return _glyphs(info, directory, catalog, spec, locked)
    elif key == "kiwix":
        return _kiwix(info, spec, locked)
    elif key == "whisper":
        _sources([*info["inputs"], info["model"]], catalog)
        require(info.get("producer_script_sha256") == _hash(ROOT / "scripts/prepare-whisper-static.py")["sha256"]
                and info.get("prerequisite_script_sha256") == _hash(ROOT / "scripts/prepare-whisper.py")["sha256"],
                "Whisper producer snapshot missing or changed. Rebuild using prepare-whisper-static.py.")
        rows = _index(info["deployment_files"] + info["licenses"])
        require(info["module"] == "whisper-windows-x64-static" and info["version"] == "1.9.5"
                and info["pe_audit"]["windows_system_dlls_only"] is True
                and not info["isa_audit"]["forbidden_positive_isa_flags"] and
                rows["runtimes/windows-x64-whisper/whisper-cli.exe"]["sha256"] == info["pe_audit"]["sha256"]
                and info["validation"]["producer_help"] == "passed", "Whisper audit mismatch")
        return rows
    else:
        raise ValueError(f"Unknown receipt: {key}")
    return _index(info["files"])


def _target(key, name):
    if key == "ke-web":
        return "runtimes/windows-x64-ke-web/" + name
    if key in {"glyphs", "ocr"}:
        return f"resources/{key}/" + name
    if key == "map-ui":
        return "resources/" + name
    if key == "maps":
        return "resources/maps/" + ("zhejiang.pmtiles" if name.endswith(".pmtiles") else name)
    if key in {"whisper", "codex"} and name.startswith("licenses/"):
        return ("licenses/whisper/" if key == "whisper" else "licenses/upstream/codex/") + name[len("licenses/"):]
    return name


def _expand(work, spec, catalog):
    key = spec["id"]
    directory = work / relative(spec["source"])
    receipt = directory / relative(spec["receipt"])
    if not checks.regular(receipt):
        # The assembler marks this recipe unresolved and will not publish it.
        return [dict(id=key + "-missing-receipt", kind="file", source=None,
                     target=relative(spec["receipt_target"]))]
    info, marker = _read(receipt)
    locked = _fixed(spec["fixed"])
    rows = _inventory(spec, directory, info, marker, catalog, locked)
    expected = set(locked).union(spec["generated"])
    require(set(rows) == expected, f"{key}: receipt file set differs: {sorted(set(rows) ^ expected)[:4]}")
    result = [_entry(key + "-manifest", receipt, spec["receipt_target"], marker)]
    for name, data in sorted(rows.items()):
        require(data["bytes"] or name in locked, f"{key}: unexpected empty output {name}")
        require(name not in locked or data == locked[name], f"{key}: changed locked output {name}")
        path = directory / name
        checks.verify_file(path, data)
        if name in spec.get("preview", []):
            continue
        target = _target(key, name)
        tag = key + "-" + hashlib.sha256(target.encode("utf8")).hexdigest()[:16]
        if target == "runtimes/windows-x64-kiwix/kiwix-serve.exe":
            tag = "kiwix"
        if target == "runtimes/windows-x64-ke-web/ke-web.exe":
            tag = "ke-web"
        result.append(_entry(tag, path, target, data))
    return result


def _asset(work, key, record, target):
    source = work / "assets" / checks.cache_name(record)
    # Stream very large content once during assembly. Pin the complete digest
    # here even for a plan that does not yet have the asset in its cache.
    if checks.regular(source):
        require(source.stat().st_size == record["bytes"], f"Wrong size: {source}")
    entry = _entry(key, source, target, record)
    entry["source_url"] = record["url"]
    return entry


def inputs(work: Path, modules: set[str]) -> list[dict]:
    """Validate receipts, freeze new digests, and return explicit assembly files."""
    work = work.absolute()
    requested = set(modules)
    require(requested <= MODULES, f"Unknown modules: {requested - MODULES}")
    if not requested:
        return []
    if requested.intersection({"wiki", "maps", "ocr"}):
        requested.add("web")
    config, _ = _read(CONFIG)
    require(config["schema"] == 2, "Expected v0.2 component schema")
    specs = config["components"]
    expected = {"web": {"ke-web"}, "ocr": {"ocr"}, "maps": {"maps", "map-ui", "glyphs"},
                "wiki": {"kiwix"}, "whisper": {"whisper"}, "codex": {"codex"}}
    require(len(specs) == sum(map(len, expected.values())) and
            all({s["id"] for s in specs if s["module"] == mod} == names for mod, names in expected.items()),
            "Incomplete module definitions")
    catalog = checks.read_catalog()
    result = []
    for spec in specs:
        if spec["module"] in requested:
            result.extend(_expand(work, spec, catalog[spec["id"]]))
    if "wiki" in requested:
        row, = catalog["wiki"]["inputs"]
        provenance, proof = _read(WIKI)
        binding = provenance["runtime_binding"]
        selector = binding["license_materials_selector"]
        require(binding["component_id"] == "kiwix" and binding["required_tools_version"] == "3.8.2" and
                set(selector["target_prefixes"]) == {"licenses/msys2/", "licenses/build-recipes/", "licenses/upstream/"}
                and set(selector["source_prefixes"]) == {"sources/msys2/", "sources/upstream/", "build-scripts/"}
                and _record(provenance) == _record(row) and provenance["source"] == row["url"]
                and provenance["target"] == "resources/wiki/" + row["url"].split("/")[-1], "Wiki binding mismatch")
        result.append(_asset(work, "wiki", row, provenance["target"]))
        result.append(_entry("wiki-content", WIKI, "licenses/wiki/content-manifest.json", proof))
    if "whisper" in requested:
        row, = (i for i in catalog["whisper"]["inputs"] if i["id"] == "whisper-small-multilingual")
        result.append(_asset(work, "whisper-model", row, "models/ggml-small.bin"))
    for field in ("id", "target"):
        require(len({entry[field].casefold() for entry in result}) == len(result), f"Duplicate component {field}")
    return result
