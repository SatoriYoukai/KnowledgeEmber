"""Check only this unpacked KE starter. Never execute, import or download a package."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import stat

LIMIT = 1_000_000


def require(ok, message):
    if not ok:
        raise ValueError(message)


def regular(path, directory=False):
    info = path.lstat()
    require(not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400),
            "Links are not supported")
    if directory:
        require(stat.S_ISDIR(info.st_mode), "Use an ordinary directory")
    else:
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= LIMIT,
                "Expected small standalone files")
    return info


def checksum(path, budget):
    n = regular(path).st_size
    require(n <= budget, "Starter exceeds size limit")
    with path.open("rb") as f:
        data = f.read(n+1)
    require(len(data) == n, "File size changed during verification")
    return sha256(data).hexdigest(), n


def inspect(root, pin=None):
    root = Path(root).absolute()
    require(root != Path(root.anchor) and not root.drive.startswith("\\") and ".." not in root.parts,
            "Use a dedicated local directory")
    for parent in (*reversed(root.parents), root):
        regular(parent, directory=True)
    require(root.resolve(strict=True) == root, "Unexpected directory alias")
    sums = root / "SHA256SUMS"
    require(regular(sums).st_size <= 32_768, "Unexpected checksum file length")
    with sums.open("rb") as f:
        raw = f.read(32_769)
    fingerprint = sha256(raw).hexdigest()
    if pin is not None:
        require(re.fullmatch(r"[0-9a-fA-F]{64}", pin) and pin.lower() == fingerprint, "External pin mismatch")
    paths = {}
    dirs = {""}
    for line in raw.decode("utf8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([\w.\-/]+)", line)
        require(match, "Invalid checksum line")
        h, key = match.groups()
        parts = key.split("/")
        require(len(parts) <= 12 and len(key) <= 160 and
                all(p and not p.endswith(".") and not re.fullmatch(
                    r"(?:AUX|NUL|CON|PRN|LPT[0-9]|COM[0-9])(?:\..*)?", p, re.I) for p in parts),
                "Unexpected path")
        require(key not in paths and key != sums.name, "Duplicate file")
        paths[key] = h
        dirs.update("/".join(parts[:j]) for j in range(1, len(parts)))
        require(len(paths) <= 110 and len(dirs) <= 80, "Unexpected starter layout")
    require({"AGENTS.md", "check.py", "routes.json", "index.html"} <= paths.keys(),
            "Missing navigation files")
    canonical = "".join(f"{value}  {name}\n" for name, value in sorted(paths.items())).encode("utf8")
    require(raw == canonical, "Unexpected list order or line endings")
    pending, found, seen, total = [root], set(), set(), len(raw)
    while pending:
        folder = pending.pop()
        regular(folder, directory=True)
        for path in folder.iterdir():
            key = path.relative_to(root).as_posix()
            require(key.casefold() not in seen, "Duplicate normalized path")
            seen.add(key.casefold())
            if key == sums.name:
                continue
            if key in dirs:
                regular(path, directory=True)
                pending.append(path)
            else:
                require(key in paths, "Unexpected file or directory. Use an empty receipt directory.")
                h, n = checksum(path, LIMIT-total)
                require(h == paths[key], "Changed file: " + key)
                total += n
                found.add(key)
    require(found == paths.keys(), "Missing file")
    require(checksum(sums, LIMIT)[0] == fingerprint, "Checksum list changed")
    return dict(ok=True, files=len(found)+1, bytes=total, sha256sums=fingerprint,
                external_pin_checked=pin is not None, checked_downloaded_assets=False)


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--sha256", help="An independent trusted SHA-256 of SHA256SUMS, not the outer ZIP")
    a = p.parse_args()
    try:
        print(json.dumps(inspect(Path(__file__).absolute().parent, a.sha256)))
    except (OSError, ValueError) as error:
        p.error(str(error))


if __name__ == "__main__":
    main()
