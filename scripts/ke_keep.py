"""Preserve the bytes that cannot be recovered from locked downloads. Offline, Python 3.10+."""
import argparse
from collections import defaultdict
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo, BadZipFile


# Keep the three trusted scripts together even in Python's isolated (-I) mode.
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import ke_integrity as ke
    import ke_members as members
finally:
    sys.path.pop(0)

FORMAT = "ke-keep-v1"
MIN_DIRECT = 8 * 1024 * 1024
ID = re.compile(r"[\w][\w.\-+@~]{0,159}", re.ASCII)
PRIVATE = ke.MUTABLE | {".ke", ".git", "__pycache__", ".ssh", ".gnupg", ".aws", ".env"}


def require(condition, msg):
    if not condition:
        raise ValueError(msg)


def _canonical(row):
    return (json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def _digest(path):
    digest = sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(2**20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inventory(path, pin):
    rows, summary = ke._load(path, ke._hash(pin))
    by_hash = defaultdict(list)
    dirs, names = {}, set()
    for row in rows:
        key = ke._key(row["path"])
        require(not any(tok in PRIVATE or tok.startswith((".env.", ".ke-recovery-"))
                        for tok in key.split("/")), "Private or temporary path in inventory")
        parts = row["path"].split("/")
        for idx in range(1, len(parts)):
            parent = "/".join(parts[:idx])
            require(dirs.setdefault(ke._key(parent), parent) == parent, "Inconsistent directory spelling")
        require(key.split("/")[:3] not in (["resources", "manuals", "handbook"],
                                            ["resources", "manuals", "trial-references"]),
                "Retired handbook directory")
        names.add(key)
        group = by_hash[row["sha256"]]
        if group:
            require(all(row[f] == group[0][f] for f in ("chunks", "bytes")), "Inconsistent duplicate content")
        group.append(row)
    require(not names.intersection(dirs), "Path is both file and directory")
    return by_hash, summary


def _stream(source, entry, dest=None):
    digest = sha256()
    left = entry["bytes"]
    for expected in entry["chunks"]:
        size = min(ke.CHUNK_BYTES, left)
        data = source.read(size)
        require(len(data) == size and sha256(data).hexdigest() == expected, "Block mismatch: " + entry["path"])
        digest.update(data)
        if dest is not None:
            require(dest.write(data) == size, "Incomplete write")
        left -= size
    require(not left and not source.read(1) and digest.hexdigest() == entry["sha256"],
            "Wrong content: " + entry["path"])


def _asset(caches, digest, size):
    for folder in caches:
        try:
            path = ke._checked(folder / (digest + ".asset"))
        except FileNotFoundError:
            continue
        require(path.stat().st_size == size, f"Wrong length at {path}. Supply a verified cache instead.")
        return path
    raise ValueError("Missing locked cache object: " + digest)


def _preflight(recipe, groups, tiers, caches, donor):
    """Check required paths and sizes before reserving or writing the restore directory."""
    errors = []
    for tier in ("archives", "direct"):
        if tier not in tiers:
            continue
        for item in recipe[tier]:
            try:
                h = item["sha256"]
                if tier == "direct" and donor is not None:
                    source = ke._checked(donor / groups[h][0]["path"])
                    require(source.stat().st_size == item["bytes"], f"Wrong length at {source}")
                else:
                    _asset(caches, h, item["bytes"])
            except (OSError, ValueError) as exc:
                errors.append(f"{item['id']}: {exc}")
    if errors:
        raise ValueError(f"{len(errors)} unavailable inputs. " + " | ".join(errors[:16]))


def _what(record):
    size = record["bytes"]
    ident = record["id"]
    require(type(size) is int and 0 < size <= ke.MAX_BYTES, "Invalid asset size")
    require(isinstance(ident, str) and ID.fullmatch(ident), "Invalid asset ID")
    require(record["sha256"] == ke._hash(record["sha256"]), "Expected lowercase SHA-256")
    return ident


def _allocate(groups, summary, plan, plan_pin, minimum, containers, caches):
    obj, plan_pin = ke._read_json(plan, ke._hash(plan_pin))
    require(type(minimum) is int and minimum > 0, "Invalid direct file threshold")
    require(type(obj["media"]["capacity_gb"]) is int and obj["media"]["capacity_gb"] > 0, "Invalid capacity")
    require(type(obj["downloads"]) is list, "Use the JSON result of ke_plan.py")
    require(len(set(containers)) == len(containers), "Repeated archive selector")
    available = {}
    seen = set()
    direct = []
    for row in obj["downloads"]:
        if "sha256" not in row:
            require("sha512" in row, "Download without a lock")
            continue
        pin = row["sha256"]
        item = dict(sha256=pin, bytes=row["bytes"], id=row["uses"][0]["id"])
        ident = _what(item)
        require(pin not in seen, "Repeated download digest")
        seen.add(pin)
        for use in row["uses"]:
            name = use["id"]
            require(isinstance(name, str) and ID.fullmatch(name), "Invalid alias")
            if name in available:
                require(available[name][0]["sha256"] == pin, "Ambiguous download ID")
            available[name] = (item, row.get("url", ""))
        if item["bytes"] >= minimum and pin in groups:
            require(item["bytes"] == groups[pin][0]["bytes"], "Conflicting lengths")
            direct.append(item)
    left = {h: g[0]["bytes"] for h, g in groups.items()}
    for item in direct:
        left.pop(item["sha256"])
    archives, used = [], set()
    for ident in containers:
        require(ident in available, "Archive not in this plan: " + ident)
        item, url = available[ident]
        if item["sha256"] in used:
            continue
        used.add(item["sha256"])
        require(item not in direct, "A direct item cannot also be a container")
        kind = "zip" if url.lower().endswith(".zip") else "tgz"
        require(kind == "zip" or url.lower().endswith((".tar.gz", ".tgz")), "Expected a ZIP, TGZ or TAR.GZ")
        pin = item["sha256"]
        matches = members.scan(_asset(caches, pin, item["bytes"]), pin, item["bytes"], kind, left)
        require(matches, "No matching files for archive: " + ident)
        archives.append(dict(item, kind=kind, contents=sorted(matches)))
        for h in matches:
            left.pop(h)
    return dict(format=FORMAT, inventory_sha256=summary["manifest_sha256"],
                plan_sha256=plan_pin, capacity_gb=obj["media"]["capacity_gb"], profile=obj["media"]["profile"],
                wiki_mirror=obj.get("wiki_mirror"), direct_min_bytes=minimum, direct=direct,
                archives=archives, stored=sorted(left))


def _sets(groups, summary, recipe):
    require(recipe["format"] == FORMAT and recipe["inventory_sha256"] == summary["manifest_sha256"],
            "Wrong inventory for this edition")
    require(type(recipe["direct"]) is list and type(recipe["archives"]) is list and
            type(recipe["stored"]) is list, "Expected source lists")
    names, hashes = set(), set()
    origin = {}

    def take(h, source):
        require(h in groups and h not in origin, "Unknown or repeated digest")
        origin[h] = source

    for h in recipe["stored"]:
        take(h, "stored")
    for kind in ("direct", "archives"):
        for obj in recipe[kind]:
            name = _what(obj)
            digest = obj["sha256"]
            require(name not in names and digest not in hashes, "Repeated download")
            names.add(name)
            hashes.add(digest)
            if kind == "direct":
                take(digest, kind)
                require(obj["bytes"] == groups[digest][0]["bytes"], "Inconsistent size")
            else:
                require(obj["kind"] in ("zip", "tgz") and type(obj["contents"]) is list and obj["contents"],
                        "Invalid archive record")
                for h in obj["contents"]:
                    take(h, kind)
    require(len(origin) == len(groups), "Recipe does not cover all files")
    return origin


def _info(groups, summary, recipe):
    origin = _sets(groups, summary, recipe)
    result = dict(summary, plan_sha256=recipe["plan_sha256"], capacity_gb=recipe["capacity_gb"],
                  profile=recipe["profile"], wiki_mirror=recipe["wiki_mirror"],
                  direct_min_bytes=recipe["direct_min_bytes"])
    for kind in ("stored", "archives", "direct"):
        keys = [h for h, source in origin.items() if source == kind]
        result[kind] = dict(files=sum(len(groups[h]) for h in keys), distinct=len(keys),
                            bytes=sum(len(groups[h]) * groups[h][0]["bytes"] for h in keys),
                            distinct_bytes=sum(groups[h][0]["bytes"] for h in keys))
        if kind != "stored":
            result[kind].update(downloads=[{k: v for k, v in d.items() if k != "contents"} for d in recipe[kind]],
                                download_bytes=sum(item["bytes"] for item in recipe[kind]))
    result["download_bytes"] = result["archives"]["download_bytes"] + result["direct"]["download_bytes"]
    return result


def _targets(scope):
    return {"stored": ("stored",), "base": ("stored", "archives"),
            "all": ("stored", "archives", "direct")}[scope]


def _add(archive, name, size):
    info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    info.compress_type = ZIP_DEFLATED
    info.file_size = size
    return archive.open(info, mode="w", force_zip64=size >= 2**31 - 1)


def _open_kept(archive, groups, summary):
    infos = archive.infolist()
    require(len(infos) <= len(groups) + 1 and infos and infos[0].filename == "recipe.json",
            "Unexpected archive index")
    for info in infos:
        require(info.filename == info.orig_filename and not info.is_dir() and
                info.compress_type == ZIP_DEFLATED and info.flag_bits == 0 and
                stat.S_ISREG(info.external_attr >> 16), "Unexpected entry type")
    require(infos[0].file_size <= ke.MAX_MANIFEST, "Oversize recipe")
    raw = archive.read(infos[0])
    recipe = json.loads(raw.decode("utf8"), object_pairs_hook=ke._unique)
    require(isinstance(recipe, dict) and raw == _canonical(recipe), "Unexpected recipe")
    _sets(groups, summary, recipe)
    require(len(recipe["stored"]) == len(infos) - 1, "Wrong object count")
    for h, member in zip(recipe["stored"], infos[1:]):
        require(member.filename == "objects/" + h and member.file_size == groups[h][0]["bytes"],
                "Unexpected stored object")
    return recipe


def _consume_stored(archive, recipe, emit):
    for h in recipe["stored"]:
        with archive.open("objects/" + h) as source:
            emit(h, source)


def _budget(needed, budget):
    require(type(budget) is int and budget >= needed, f"Logical byte budget must allow {needed} bytes")


def _room(target, needed):
    require(shutil.disk_usage(target.parent).free >= needed, "Not enough free space for output")


def make(inventory, pin, plan, plan_pin, *, caches=(), archives=(), min_bytes=MIN_DIRECT,
         root=None, output=None, budget=None):
    inventory, plan = ke._checked(inventory), ke._checked(plan)
    caches = [ke._checked(p, directory=True) for p in caches]
    ke._separate(inventory, plan, *caches)
    groups, summary = _inventory(inventory, pin)
    if output is not None:
        output = ke._checked(output, new=True)
        root = ke._checked(root, directory=True)
        ke._separate(root, output, inventory, plan, *caches)
    else:
        require(root is None and budget is None, "Plan does not read the source edition or write files")
    recipe = _allocate(groups, summary, plan, plan_pin, min_bytes, archives, caches)
    result = _info(groups, summary, recipe)
    result.update(stored_verified=False, all_verified=False)
    if output is None:
        return result
    needed = result["stored"]["distinct_bytes"]
    _budget(needed, budget)
    raw = _canonical(recipe)
    require(len(raw) <= ke.MAX_MANIFEST, "Recipe too large")
    _room(output, needed + len(raw) + 1024 * len(recipe["stored"]) + needed // 100 + 4096)
    with tempfile.TemporaryDirectory(prefix=".ke-keep-", dir=output.parent) as tmp:
        path = Path(tmp) / "stored.zip"
        with path.open("xb") as f:
            with ZipFile(f, "w") as z:
                with _add(z, "recipe.json", len(raw)) as member:
                    require(member.write(raw) == len(raw), "Short write")
                for h in recipe["stored"]:
                    entry = groups[h][0]
                    with ke._checked(root / entry["path"]).open("rb") as src:
                        with _add(z, "objects/" + h, entry["bytes"]) as dst:
                            _stream(src, entry, dst)
            f.flush()
            os.fsync(f.fileno())
        with ZipFile(path, "r") as z:
            require(_open_kept(z, groups, summary) == recipe, "Recipe mismatch")
            _consume_stored(z, recipe, lambda h, src: _stream(src, groups[h][0]))
        result.update(keep_sha256=_digest(path), keep_bytes=path.stat().st_size, stored_verified=True)
        path.rename(ke._checked(output, new=True))
    return result


def _emit_file(src, entry, stage):
    with ExitStack() as stack:
        dst = None
        if stage is not None:
            target = stage / entry["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            dst = stack.enter_context(ke._checked(target, new=True).open("xb"))
        _stream(src, entry, dst)
        if dst is not None:
            dst.flush()
            os.fsync(dst.fileno())


def _apply(archive, recipe, groups, caches, scope, donor, stage):
    seen = set()
    tiers = _targets(scope)

    def emit(h, reader):
        require(h not in seen, "Object seen twice")
        rows = groups[h]
        _emit_file(reader, rows[0], stage)
        seen.add(h)
        if stage is not None:
            for row in rows[1:]:
                with ke._checked(stage / rows[0]["path"]).open("rb") as first:
                    _emit_file(first, row, stage)

    _consume_stored(archive, recipe, emit)
    if "archives" in tiers:
        for item in recipe["archives"]:
            digest = item["sha256"]
            wanted = {h: groups[h][0]["bytes"] for h in item["contents"]}
            file = _asset(caches, digest, item["bytes"])
            got = members.scan(file, digest, item["bytes"], item["kind"], wanted, emit)
            require(set(got) == set(wanted), "Missing members: " + item["id"])
    if "direct" in tiers:
        for item in recipe["direct"]:
            h = item["sha256"]
            file = (_asset(caches, h, item["bytes"]) if donor is None else
                    ke._checked(donor / groups[h][0]["path"]))
            with file.open("rb") as src:
                emit(h, src)
    return seen


def use(inventory, pin, kept, keep_pin, *, caches=(), donor=None, scope=None,
        output=None, budget=None):
    inventory, kept = ke._checked(inventory), ke._checked(kept)
    caches = [ke._checked(p, directory=True) for p in caches]
    paths = [inventory, kept, *caches]
    if donor is not None:
        require(scope == "all", "A donor supplies direct items in all mode only")
        donor = ke._checked(donor, directory=True)
        paths.append(donor)
    if output is not None:
        require(scope is not None, "Specify the restore scope")
        output = ke._checked(output, new=True)
        paths.append(output)
    else:
        require(budget is None, "A budget applies to restore only")
    ke._separate(*paths)
    groups, summary = _inventory(inventory, pin)
    keep_pin = ke._hash(keep_pin)
    require(_digest(kept) == keep_pin, "Wrong keep archive SHA-256")
    with ZipFile(kept, "r") as archive, ExitStack() as stack:
        recipe = _open_kept(archive, groups, summary)
        result = _info(groups, summary, recipe)
        result.update(keep_sha256=keep_pin, keep_bytes=kept.stat().st_size,
                      all_verified=False, output_verified=False, inputs_verified=False,
                      all_inputs_without_donor=False)
        if scope is None:
            require(not caches, "Inspect does not read a cache")
            return result
        tiers = _targets(scope)
        origin = _sets(groups, summary, recipe)
        selected = {h for h, tier in origin.items() if tier in tiers}
        needed = sum(result[k]["bytes"] for k in tiers)
        count = sum(result[k]["files"] for k in tiers)
        require(count > 0, "No files in scope")
        stage = None
        if output is not None:
            _budget(needed, budget)
        _preflight(recipe, groups, tiers, caches, donor)
        if output is not None:
            _room(output, needed)
            tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix=".ke-restore-", dir=output.parent))
            stage = Path(tmp) / "edition"
            stage.mkdir()
        seen = _apply(archive, recipe, groups, caches, scope, donor, stage)
        require(seen == selected, "Missing required items")
        result.update(scope=scope, selected_files=count, selected_bytes=needed, inputs_verified=True,
                      all_verified=scope == "all", all_inputs_without_donor=scope == "all" and donor is None,
                      direct_source=("donor" if donor else "cache")
                      if scope == "all" else None)
        if stage is not None:
            for h in sorted(selected):
                for entry in groups[h]:
                    require(ke._check_file(stage, entry) is None, "Failed output readback: " + entry["path"])
            # The parent and all inputs must be private, quiescent, and on a local filesystem.
            stage.rename(ke._checked(output, new=True))
            result["output_verified"] = True
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("plan", "pack", "inspect", "check", "restore"))
    parser.add_argument("inventory", type=Path, help="Existing external ke-integrity-v1 inventory")
    parser.add_argument("--sha256", required=True, help="Trusted inventory digest")
    parser.add_argument("--plan", type=Path, help="ke_plan.py JSON")
    parser.add_argument("--plan-sha256", help="Trusted plan digest")
    parser.add_argument("--direct-min-bytes", type=int, help="Default 8 MiB")
    parser.add_argument("--archive-id", action="append", default=[], help="One locked package ID, repeat as needed")
    parser.add_argument("--cache", action="append", type=Path, default=[], help="Directory of <sha256>.asset files")
    parser.add_argument("--root", type=Path, help="Intact edition, for pack only")
    parser.add_argument("--out", type=Path, help="New file for pack or new directory for restore")
    parser.add_argument("--budget-bytes", type=int, help="Logical retained or restored bytes")
    parser.add_argument("--keep", type=Path, help="Archive created by pack")
    parser.add_argument("--keep-sha256", help="Trusted digest of the entire archive")
    parser.add_argument("--scope", choices=("stored", "base", "all"))
    parser.add_argument("--direct-root", type=Path, help="Instead of direct cache objects, read the corresponding "
                        "files from this donor edition. Does not supply the archives.")
    a = parser.parse_args(argv)
    try:
        writing = a.action in ("pack", "restore")
        require((a.out is not None) == writing and (a.budget_bytes is not None) == writing,
                "Use both --out and --budget-bytes for pack or restore only")
        if a.action in ("plan", "pack"):
            require(a.plan is not None and a.plan_sha256 and
                    not any(x is not None for x in (a.keep, a.keep_sha256, a.direct_root, a.scope)),
                    "Specify --plan and --plan-sha256 without keep, donor or scope")
            require((a.root is not None) == writing, "Only pack requires --root")
            result = make(a.inventory, a.sha256, a.plan, a.plan_sha256, caches=a.cache, archives=a.archive_id,
                          min_bytes=a.direct_min_bytes if a.direct_min_bytes is not None else MIN_DIRECT,
                          root=a.root, output=a.out, budget=a.budget_bytes)
        else:
            require(a.keep is not None and a.keep_sha256 and not a.archive_id and
                    not any(x is not None for x in (a.plan, a.plan_sha256, a.direct_min_bytes, a.root)),
                    "Specify --keep and --keep-sha256 without packing options")
            require((a.scope is None) == (a.action == "inspect"), "Use --scope for check and restore only")
            result = use(a.inventory, a.sha256, a.keep, a.keep_sha256, caches=a.cache,
                         donor=a.direct_root, scope=a.scope, output=a.out, budget=a.budget_bytes)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, BadZipFile, EOFError,
            RuntimeError, OverflowError) as error:
        parser.error(str(error))
    print(json.dumps(dict(action=a.action, **result), indent=2))


if __name__ == "__main__":
    main()
