"""Read a pinned KE attachment list, then check selected files without executing them."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import stat
import sys

if __package__:
    from . import ke_integrity as fs
else:
    sys.path.insert(0, str(Path(__file__).absolute().parent))
    try:
        import ke_integrity as fs
    finally:
        sys.path.pop(0)


GROUPS = {"local": "", "recovery": "[独立纠错]/", "community": "[外置社区版]/", "build": "[另存构建件]/"}
HEADER = re.compile(r"智识火种 v0\.2　校验附表　[0-9]{4}-[0-9]{2}-[0-9]{2}")
ROW = re.compile(r"([a-fA-F0-9]{64}) {2,14}(0|[1-9][0-9]{0,11})  (\S.*)")
LIMIT = 2 * 1024 * 1024


def require(ok, message):
    if not ok:
        raise ValueError(message)


def records(table, pin):
    """Authenticate raw bytes, including line endings and any optional UTF-8 BOM."""
    source = fs._checked(table)
    expected = fs._hash(pin)
    size = source.stat().st_size
    require(0 < size <= LIMIT, "Unexpected attachment list size")
    with source.open("rb") as stream:
        raw = stream.read(size + 1)
    require(len(raw) == size and sha256(raw).hexdigest() == expected, "Attachment list SHA-256 mismatch")
    lines = raw.decode("utf-8-sig").replace("\r\n", "\n").removesuffix("\n").split("\n")
    if HEADER.fullmatch(lines[0]):
        require("" in lines and lines.index("") <= 16, "Missing end of attachment list header")
        last = lines.index("")
        require(all(not ROW.fullmatch(row) for row in lines[1:last]), "Data row in header")
        lines = lines[last + 1:]
    require(0 < len(lines) <= 8192, "Unexpected attachment count")
    groups = {name: {} for name in GROUPS}
    keys = {name: set() for name in GROUPS}
    total = 0
    for line in lines:
        match = ROW.fullmatch(line)
        require(match, "Invalid attachment row")
        digest, count, name = match.groups()
        group = "local"
        if name.startswith("["):
            group = next((k for k, prefix in GROUPS.items() if prefix and name.startswith(prefix)), None)
            require(group, "Unrecognized attachment group")
            name = name[len(GROUPS[group]):]
        key = fs._key(name)
        parts = key.split("/")
        require(len(name) <= 768 and name.isprintable() and len(parts) <= 24
                and all(p == p.strip() and p not in fs.MUTABLE | {".git", "__pycache__"} for p in parts),
                "Not a public attachment path")
        require(key not in keys[group], "Repeated attachment path")
        keys[group].add(key)
        total += int(count)
        require(total <= fs.MAX_BYTES, "Attachment list exceeds total size limit")
        groups[group][name] = (int(count), digest.lower())
    for paths in keys.values():
        for path in paths:
            parent = path
            while "/" in parent:
                parent = parent.rsplit("/", 1)[0]
                require(parent not in paths, "Attachment used as a directory")
    return groups


def closed_tree(root, names):
    """Check names and types before opening any listed file. Never report an extra name."""
    parents = set()
    for name in names:
        while "/" in name:
            name = name.rsplit("/", 1)[0]
            parents.add(name)
    pending = [root]
    seen = set()
    while pending:
        folder = pending.pop()
        for entry in folder.iterdir():
            rel = entry.relative_to(root).as_posix()
            require(rel in parents or rel in names, "Unlisted item in selection folder")
            info = fs._inspect(entry)
            if stat.S_ISDIR(info.st_mode):
                require(rel in parents, "Directory in place of a file")
                pending.append(entry)
            else:
                require(rel in names, "File in place of a directory")
                seen.add(rel)
    require(seen == names, "Missing item in selection folder")


def check(root, table, pin, *, group="local", files=None, exact=False):
    rows = records(table, pin).get(group)
    require(rows, "Group absent from attachment list")
    names = set(rows if files is None else files)
    require(names and names.issubset(rows) and (files is None or len(names) == len(files)),
            "Request listed relative names once each, with exact spelling")
    root = fs._checked(root, directory=True)
    if exact:
        fs._separate(root, fs._checked(table))
        closed_tree(root, names)
    total = 0
    for name in sorted(names):
        size, digest = rows[name]
        item = fs._checked(root / name)
        require(item.is_relative_to(root) and item.stat().st_size == size, "Wrong attachment length: " + name)
        calc = sha256()
        left = size
        with item.open("rb") as stream:
            while left:
                block = stream.read(min(left, 256 * 1024))
                require(block, "Short read: " + name)
                calc.update(block)
                left -= len(block)
            require(not stream.read(1), "Attachment grew: " + name)
        require(calc.hexdigest() == digest, "Attachment SHA-256 mismatch: " + name)
        total += size
    return dict(ok=True, scope="selected_attachments_only", group=group, listed=len(rows),
                checked=len(names), checked_bytes=total, exact_tree=exact, list_sha256=fs._hash(pin))


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--root", required=True, type=Path, help="Local folder for this group")
    p.add_argument("--list", required=True, dest="table", type=Path, help="KE-PINS.txt or compact list")
    p.add_argument("--sha256", required=True, help="Trusted SHA-256 of the attachment list")
    p.add_argument("--group", choices=tuple(GROUPS), default="local")
    p.add_argument("--file", action="append", dest="files", help="One exact relative name per flag, default whole group")
    p.add_argument("--exact", action="store_true", help="Require a separate selection folder with no other entries")
    args = p.parse_args()
    try:
        result = check(args.root, args.table, args.sha256, group=args.group, files=args.files, exact=args.exact)
    except (OSError, ValueError) as exc:
        p.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
