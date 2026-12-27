"""Assemble and verify a KE candidate tree from explicit local component paths."""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ke_prepare_for_release", ROOT / "prepare-ke.py")
PREPARE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PREPARE)
RIO_SPEC = importlib.util.spec_from_file_location("ke_resilient_io", ROOT / "scripts" / "resilient_io.py")
RESILIENT_IO = importlib.util.module_from_spec(RIO_SPEC)
RIO_SPEC.loader.exec_module(RESILIENT_IO)
MANIFEST = "release-manifest.json"
GENERATOR = "KE assemble-release"
EXCLUDED_DIRS = {".git", ".ke", "__pycache__", "logs", "log", "work", "user", "user-data", ".staging"}
EXCLUDED_SUFFIXES = {".log", ".pyc", ".part", ".partial", ".lock"}


def checked_path(value):
    if not isinstance(value, str) or not value:
        raise ValueError("Source and output paths must be explicitly configured.")
    path = Path(value)
    if not path.is_absolute() or path == Path(path.anchor):
        raise ValueError(f"A dedicated absolute path is required: {path}")
    for part in path.parts[1:]:
        PREPARE.safe_path(part)
    for ancestor in reversed([path, *path.parents]):
        try:
            information = ancestor.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(information.st_mode) or getattr(information, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"Symlinks and reparse points are prohibited: {ancestor}")
    return path.resolve()


def overlap(first, second):
    return first.is_relative_to(second) or second.is_relative_to(first)


def tree_files(root, excluded=None):
    files = []
    for path in sorted(root.iterdir()):
        checked_path(str(path))
        if excluded is not None and (path.name.casefold() in EXCLUDED_DIRS
                                     or path.suffix.casefold() in EXCLUDED_SUFFIXES):
            excluded.append(str(path))
            continue
        if path.is_dir():
            files.extend(tree_files(path, excluded))
        elif path.is_file():
            files.append(path)
        else:
            raise ValueError(f"Only regular files and directories are supported: {path}")
    return files


def expected_record(record):
    if (type(record.get("bytes")) is not int or record["bytes"] < 0
            or not isinstance(record.get("sha256"), str)
            or not re.fullmatch(r"[a-fA-F0-9]{64}", record["sha256"])):
        raise ValueError("Expected file records require an exact byte count and SHA-256.")
    return {"bytes": record["bytes"], "sha256": record["sha256"].lower()}


def byte_limit(value):
    if type(value) is not int or not 0 < value <= PREPARE.LIMIT:
        raise ValueError(f"The release limit must be positive and at most {PREPARE.LIMIT:,} bytes.")
    return value


def mutable_roots(value):
    roots = value.get("mutable_roots", ["user", "logs", "work"])
    if not isinstance(roots, list):
        raise ValueError("Mutable roots must be an explicit list of relative directories.")
    for root in roots:
        PREPARE.safe_path(root)
    return roots


def under_mutable(name, roots):
    path = Path(name.casefold())
    return any(path.is_relative_to(Path(root.casefold())) for root in roots)


def public_record(record):
    return {key: record[key] for key in ("path", "bytes", "sha256", "managed", "producer")}


def read_previous(destination, manifest_sha256=None):
    path = destination / MANIFEST
    if not path.exists():
        return None, None, None
    checked_path(str(path))
    raw = path.read_bytes()
    if manifest_sha256 is not None:
        if (not isinstance(manifest_sha256, str)
                or not re.fullmatch(r"[a-fA-F0-9]{64}", manifest_sha256)
                or hashlib.sha256(raw).hexdigest() != manifest_sha256.lower()):
            raise ValueError("Release manifest differs from the trusted SHA-256.")
    value = json.loads(raw.decode("utf-8"))
    if (value.get("schema") != 1 or value.get("generator") != GENERATOR
            or value.get("status") != "candidate" or not isinstance(value.get("files"), list)):
        raise ValueError(f"Existing release manifest is unrecognized and was preserved: {path}")
    known = {}
    mutable = mutable_roots(value)
    for record in value["files"]:
        relative = PREPARE.safe_path(record["path"]).as_posix()
        key = relative.casefold()
        if key == MANIFEST or key.startswith(MANIFEST + "/") or key in known or type(record.get("managed")) is not bool:
            raise ValueError(f"Invalid or duplicate release manifest path: {relative}")
        expected_record(record)
        known[key] = record
    return known, raw, mutable


def load_plan(config, destination_override=None):
    if config.get("schema") != 1:
        raise ValueError("Unsupported release configuration schema.")
    destination = checked_path(destination_override or config["destination"])
    asset_store = checked_path(config["asset_store"])
    staging = checked_path(config["staging"])
    if any(overlap(first, second) for first, second in
           [(destination, asset_store), (destination, staging), (asset_store, staging)]):
        raise ValueError("Destination, asset store, and staging paths must be independent.")
    limit = byte_limit(config.get("limit_bytes", PREPARE.LIMIT))
    components = [{"id": "package", "kind": "tree", "source": config["package_source"], "target": "",
                   "expected_files": config.get("package_files", [])},
                  *config["components"]]
    wanted = {}
    excluded = []
    unresolved = []
    ids = set()
    mutable = mutable_roots(config)
    for component in components:
        component_id = component["id"]
        if component_id in ids:
            raise ValueError(f"Duplicate component ID: {component_id}")
        ids.add(component_id)
        include_build_log = component.get("include_build_log", False)
        if "include_build_log" in component and include_build_log is not True:
            raise ValueError(f"include_build_log must be explicitly true: {component_id}")
        if include_build_log and (component["kind"] != "file" or not component.get("source")):
            raise ValueError(f"Build logs require an explicit file source: {component_id}")
        target = component["target"]
        if target:
            PREPARE.safe_path(target)
        if not component.get("source"):
            unresolved.append(component_id)
            continue
        source = checked_path(component["source"])
        if overlap(destination, source):
            raise ValueError(f"Output and input paths must not contain each other: {source}")
        source_missing = not source.exists()
        if source_missing:
            unresolved.append(component_id)
        expected = {}
        if component["kind"] == "tree":
            if not source_missing and not source.is_dir():
                raise ValueError(f"Tree component is not a directory: {source}")
            files = [] if source_missing else tree_files(source, excluded)
            if component_id == "package" and not source_missing:
                PREPARE.verify_manuals(source)
            for record in component.get("expected_files", []):
                relative = PREPARE.safe_path(record["path"]).as_posix()
                if relative.casefold() in expected:
                    raise ValueError(f"Duplicate expected file: {relative}")
                expected[relative.casefold()] = expected_record(record)
                if source_missing:
                    files.append(source / PREPARE.safe_path(relative))
        elif component["kind"] == "file" and (source_missing or source.is_file()) and target:
            if include_build_log:
                target_path = PREPARE.safe_path(target)
                if (source_missing or source.suffix.casefold() != ".log" or target_path.suffix.casefold() != ".log"
                        or len(target_path.parts) < 2 or target_path.parts[0].casefold() != "build-records"):
                    raise ValueError(f"Build logs must be ordinary .log files targeting build-records/: {source}")
            if ((source.suffix.casefold() in EXCLUDED_SUFFIXES and not include_build_log)
                    or source.name.casefold() in EXCLUDED_DIRS):
                raise ValueError(f"Logs, temporary files, and user files cannot be source components: {source}")
            files = [] if source_missing else [source]
            if include_build_log or "sha256" in component or "bytes" in component:
                expected[""] = expected_record(component)
                files = [source]
        else:
            raise ValueError(f"Invalid component kind or file target: {component_id}")
        if not files:
            if component_id not in unresolved:
                unresolved.append(component_id)
        used_expected = set()
        for path in files:
            relative = path.relative_to(source).as_posix() if component["kind"] == "tree" else ""
            name = "/".join(part for part in (target, relative) if part)
            if under_mutable(name, mutable):
                raise ValueError(f"Controlled inputs cannot target mutable directories: {name}")
            output = PREPARE.output_path(destination, name)
            checked_path(str(output))
            key = name.casefold()
            if component_id != "package" and under_mutable(key, ["resources/manuals"]):
                raise ValueError("Manuals must come from the reviewed package_source tree.")
            if key == MANIFEST or key.startswith(MANIFEST + "/") or key in wanted:
                raise ValueError(f"Duplicate or reserved release target: {name}")
            known = expected.get(relative.casefold())
            if component_id == "package" and config.get("strict_package", False) and not known:
                raise ValueError(f"Unlisted package file appeared after planning: {relative}")
            size = known["bytes"] if source_missing else path.stat().st_size
            if known:
                used_expected.add(relative.casefold())
                if size != known["bytes"]:
                    raise ValueError(f"Source size differs from its expected record: {path}")
            producer = {"component": component_id}
            if component.get("source_url"):
                if not isinstance(component["source_url"], str) or not component["source_url"].startswith("https://"):
                    raise ValueError(f"Producer source_url must use HTTPS: {component_id}")
                producer["source_url"] = component["source_url"]
            wanted[key] = {"path": name, "source": str(path), "producer": producer,
                           "bytes": size, "sha256": known["sha256"] if known else "0" * 64,
                           "managed": True, "expected": known}
        if set(expected) != used_expected:
            raise ValueError(f"Expected source files are absent or excluded: {component_id}")
    for key in wanted:
        if any(parent.as_posix().casefold() in wanted for parent in Path(wanted[key]["path"]).parents
               if parent != Path(".")):
            raise ValueError(f"A release target is both a file and a directory: {wanted[key]['path']}")
    previous, previous_bytes, _ = read_previous(destination)
    existing = {}
    if destination.exists():
        if not destination.is_dir():
            raise ValueError(f"Destination is not a directory: {destination}")
        for path in tree_files(destination):
            relative = path.relative_to(destination).as_posix()
            if relative.casefold() != MANIFEST:
                existing[relative.casefold()] = {"path": relative, "bytes": path.stat().st_size}
    adopted = config.get("adopt_existing", [])
    if not isinstance(adopted, list) or any(name != "assets.json" for name in adopted) or len(set(adopted)) != len(adopted):
        raise ValueError("Only the explicit preparer receipt ['assets.json'] may be adopted.")
    for name in adopted:
        if name in wanted:
            raise ValueError(f"Adopted receipt also appears as an input component: {name}")
        path = PREPARE.output_path(destination, name)
        checked_path(str(path))
        if not path.exists():
            unresolved.append("adopt:" + name)
            continue
        receipt = json.loads(path.read_text(encoding="utf-8"))
        if receipt.get("schema") != 1 or not isinstance(receipt.get("assets"), list):
            raise ValueError(f"Adopted file is not a preparer asset receipt: {path}")
        for asset in receipt["assets"]:
            PREPARE.validate_asset(asset)
        wanted[name] = {"path": name, "source": str(path), "producer": {"component": "prepare-ke-batch-receipt"},
                        "bytes": path.stat().st_size, "sha256": "0" * 64, "managed": True,
                        "expected": None, "adopt_existing": True}
    preserved = [record for key, record in existing.items() if key not in wanted]
    if any(under_mutable(record["path"], ["resources/manuals"]) for record in preserved):
        raise ValueError("Destination contains stale manual files. Preserve it and use a new destination.")
    return {"destination": destination, "asset_store": asset_store, "staging": staging, "limit": limit,
            "wanted": wanted, "existing": existing, "preserved": preserved, "previous": previous or {},
            "previous_manifest_bytes": previous_bytes,
            "excluded": excluded, "unresolved": unresolved, "mutable_roots": mutable}


def manifest_bytes(records, mutable):
    manifest = {"schema": 1, "generator": GENERATOR, "status": "candidate", "acceptance": "pending",
                "release_label": "v0.2-private-candidate", "distribution_status": "distribution_blocked",
                "payload_bytes": sum(record["bytes"] for record in records),
                "mutable_roots": mutable,
                "files": sorted(records, key=lambda record: record["path"].casefold())}
    return (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def incremental_space_budget(plan, manifest_size):
    """Estimate transient + net-new bytes required, skipping files already verified in destination."""
    bytes_needed = 0
    max_replacement = 0
    for key, record in plan["wanted"].items():
        if record.get("adopt_existing"):
            continue
        existing_entry = plan["existing"].get(key)
        previous_entry = plan["previous"].get(key)
        if existing_entry is None:
            bytes_needed += record["bytes"]
            continue
        # An unmanaged file can only be reused byte-for-byte or rejected, never
        # replaced. The full preflight below still hashes it before any writes.
        if previous_entry is None or previous_entry.get("managed") is not True:
            continue
        matches_previous = (
            existing_entry["bytes"] == record["bytes"]
            and previous_entry.get("bytes") == record["bytes"]
            and (not record["expected"] or previous_entry.get("sha256") == record["sha256"])
        )
        if not matches_previous:
            bytes_needed += max(0, record["bytes"] - existing_entry["bytes"])
            max_replacement = max(max_replacement, record["bytes"])
    return bytes_needed + max_replacement + manifest_size


def describe_plan(plan):
    records = [public_record(record) for record in plan["wanted"].values()]
    preserved_bytes = sum(record["bytes"] for record in plan["preserved"])
    encoded = manifest_bytes(records, plan["mutable_roots"])
    manifest_len = len(encoded)
    # This is a prediction from the recipe. The payload is hashed only during assembly.
    pinned = records and not plan["unresolved"] and all(r["expected"] for r in plan["wanted"].values())
    size = sum(record["bytes"] for record in records) + preserved_bytes + manifest_len
    if size > plan["limit"]:
        raise ValueError(f"Candidate would exceed its byte limit: {size} > {plan['limit']}")
    return {"status": "candidate", "ready": not plan["unresolved"], "destination": str(plan["destination"]),
            "files": len(plan["wanted"]), "payload_bytes": sum(record["bytes"] for record in records),
            "preserved_bytes": preserved_bytes,
            "estimated_total_bytes": size, "limit_bytes": plan["limit"],
            "additional_space_budget_bytes": incremental_space_budget(plan, manifest_len),
            "expected_manifest_sha256": hashlib.sha256(encoded).hexdigest() if pinned else None,
            "preserved_files": plan["preserved"], "excluded_sources": plan["excluded"],
            "unresolved_components": plan["unresolved"], "sha256_checked": False}


def require_expected_manifest(report, expected):
    if expected is None:
        return
    if (not isinstance(expected, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected)
            or report["expected_manifest_sha256"] != expected.lower()):
        raise ValueError("Assembly does not match the previously approved manifest SHA-256. Review the plan.")


def assemble(config, destination_override=None, *, expect_manifest=None):
    plan = load_plan(config, destination_override)
    require_expected_manifest(describe_plan(plan), expect_manifest)
    if plan["unresolved"]:
        raise ValueError(f"Components are not prepared: {', '.join(plan['unresolved'])}")
    with PREPARE.prepare_locks(plan["destination"], plan["asset_store"], plan["staging"]):
        # Refresh metadata after obtaining the same locks used by the asset preparer.
        plan = load_plan(config, destination_override)
        budget = describe_plan(plan)
        require_expected_manifest(budget, expect_manifest)
        if plan["unresolved"]:
            raise ValueError("A component disappeared before the assembly lock was acquired.")
        PREPARE.check_space(plan["destination"], budget["additional_space_budget_bytes"])
        records = []
        actions = []
        for key, record in plan["wanted"].items():
            source = Path(record["source"])
            sha256 = PREPARE.digest(source)
            if source.stat().st_size != record["bytes"] or record["expected"] and sha256 != record["sha256"]:
                raise ValueError(f"Source failed fixed size/SHA-256 verification: {source}")
            current = public_record(record)
            current["sha256"] = sha256
            records.append(current)
            output = PREPARE.output_path(plan["destination"], record["path"])
            if record.get("adopt_existing"):
                old = plan["previous"].get(key)
                if old and (not old["managed"] or not PREPARE.verify(output, old["sha256"], old["bytes"])):
                    raise ValueError(f"Previously adopted receipt changed and was preserved: {output}")
                continue
            if output.exists() and not PREPARE.verify(output, sha256, record["bytes"]):
                old = plan["previous"].get(key)
                if not old or not old["managed"] or not PREPARE.verify(output, old["sha256"], old["bytes"]):
                    raise ValueError(f"Existing file lacks matching managed ownership and was preserved: {output}")
                actions.append((source, output, current, old))
            else:
                actions.append((source, output, current, None))
        encoded = manifest_bytes(records, plan["mutable_roots"])
        expected_digest = budget["expected_manifest_sha256"]
        digest = hashlib.sha256(encoded).hexdigest()
        if expected_digest and expected_digest != digest:
            raise ValueError("Assembled manifest does not match the pinned recipe.")
        total = sum(record["bytes"] for record in records) + sum(record["bytes"] for record in plan["preserved"]) + len(encoded)
        if total > plan["limit"]:
            raise ValueError(f"Candidate would exceed its byte limit: {total} > {plan['limit']}")
        destination = plan["destination"]
        destination.mkdir(parents=True, exist_ok=True)
        copied = 0
        skipped = 0
        # Verified replacement files remain on the destination volume until the final rename.
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".ke-assemble-") as temporary:
            working = Path(temporary)
            for source, output, record, old in actions:
                checked_path(str(output))
                anchor = destination.parent if destination.drive.upper() not in ("", os.environ.get("SystemDrive", "C:").upper()) else None
                if RESILIENT_IO.resilient_call(PREPARE.verify, output, record["sha256"], record["bytes"], anchor=anchor):
                    skipped += 1
                    continue
                if old:
                    pending = working / record["path"]
                    RESILIENT_IO.resilient_call(PREPARE.atomic_copy, source, pending, record["sha256"], record["bytes"], anchor=anchor)
                    if not RESILIENT_IO.resilient_call(PREPARE.verify, output, old["sha256"], old["bytes"], anchor=anchor):
                        raise ValueError(f"Managed file changed during assembly and was preserved: {output}")
                    RESILIENT_IO.resilient_call(pending.replace, output, anchor=anchor)
                else:
                    RESILIENT_IO.resilient_call(PREPARE.atomic_copy, source, output, record["sha256"], record["bytes"], anchor=anchor)
                copied += 1
            # Commit a manifest only after every payload file passes its recorded hash.
            for record in records:
                output = PREPARE.output_path(destination, record["path"])
                if not PREPARE.verify(output, record["sha256"], record["bytes"]):
                    raise ValueError(f"Final payload verification failed: {output}")
            actual = tree_files(destination)
            preserved = [{"path": path.relative_to(destination).as_posix(), "bytes": path.stat().st_size}
                         for path in actual if path.relative_to(destination).as_posix().casefold() not in plan["wanted"]
                         and path.relative_to(destination).as_posix().casefold() != MANIFEST]
            total = sum(record["bytes"] for record in records) + sum(record["bytes"] for record in preserved) + len(encoded)
            if total > plan["limit"]:
                raise ValueError(f"Candidate exceeded its byte limit during assembly: {total} > {plan['limit']}")
            PREPARE.verify_manuals(destination)
            pending = working / MANIFEST
            with pending.open("wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            receipt = PREPARE.output_path(destination, MANIFEST)
            checked_path(str(receipt))
            current_bytes = receipt.read_bytes() if receipt.exists() else None
            if current_bytes != plan["previous_manifest_bytes"]:
                raise ValueError(f"Release manifest changed during assembly and was preserved: {receipt}")
            pending.replace(receipt)
        return {"status": "candidate", "acceptance": "pending", "copied": copied, "skipped": skipped,
                "files": len(records), "total_bytes": total, "preserved_files": preserved,
                "manifest": str(destination / MANIFEST), "manifest_sha256": digest,
                "approved_manifest_checked": expect_manifest is not None}


def verify_release(destination, limit=PREPARE.LIMIT, manifest_sha256=None):
    limit = byte_limit(limit)
    destination = checked_path(str(destination))
    previous, encoded, roots = read_previous(destination, manifest_sha256)
    if previous is None:
        raise ValueError(f"No release manifest exists: {destination / MANIFEST}")
    errors = []
    for record in previous.values():
        path = PREPARE.output_path(destination, record["path"])
        checked_path(str(path))
        if not PREPARE.verify(path, record["sha256"], record["bytes"]):
            errors.append(f"Missing or mismatched file: {record['path']}")
    actual = tree_files(destination)
    extras = []
    for path in actual:
        relative = path.relative_to(destination).as_posix()
        if relative.casefold() != MANIFEST and relative.casefold() not in previous:
            extras.append({"path": relative, "bytes": path.stat().st_size,
                           "mutable": under_mutable(relative, roots)})
    if any(not record["mutable"] for record in extras):
        errors.append("Unknown files outside mutable directories are not covered by the release manifest.")
    total = sum(path.stat().st_size for path in actual)
    if total > limit:
        errors.append(f"Candidate exceeds its byte limit: {total} > {limit}")
    if checked_path(str(destination / MANIFEST)).read_bytes() != encoded:
        errors.append("Release manifest changed during verification.")
    return {"ok": not errors, "status": "candidate", "acceptance": "pending", "files": len(previous),
            "manifest_sha256": hashlib.sha256(encoded).hexdigest(), "pin_checked": manifest_sha256 is not None,
            "total_bytes": total, "untracked_files": extras, "errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="Local component paths and limits. Required to plan or assemble.")
    parser.add_argument("--destination", help="Absolute path to the candidate directory.")
    parser.add_argument("--manifest-sha256", help="For --verify, require this trusted digest before reading the manifest.")
    parser.add_argument("--expect-manifest", help="For assembly, require the approved SHA-256 from a fully pinned plan.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="Read sizes and validate included manuals, without writing.")
    mode.add_argument("--verify", action="store_true", help="Check every recorded SHA-256 without source inputs.")
    args = parser.parse_args()
    if args.manifest_sha256 is not None and not args.verify:
        parser.error("Use --manifest-sha256 with --verify only.")
    if args.expect_manifest is not None and (args.plan or args.verify):
        parser.error("Use --expect-manifest for assembly only.")
    if args.config is None and not (args.verify and args.destination):
        parser.error("Supply --config FILE, or --verify --destination ABSOLUTE_PATH for an existing candidate.")
    config = {}
    if args.config is not None:
        config_path = checked_path(str(args.config.absolute()))
        config = json.loads(config_path.read_text(encoding="utf-8-sig"))
        if not isinstance(config, dict):
            raise ValueError("Expected a JSON configuration object.")
    if args.verify:
        report = verify_release(args.destination or config["destination"], config.get("limit_bytes", PREPARE.LIMIT),
                                args.manifest_sha256)
    elif args.plan:
        report = describe_plan(load_plan(config, args.destination))
    else:
        report = assemble(config, args.destination, expect_manifest=args.expect_manifest)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report.get("ok") is False else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"KE candidate assembly failed: {error}", file=sys.stderr)
        sys.exit(1)
