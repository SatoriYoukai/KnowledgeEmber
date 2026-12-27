"""Utilities for atomic filesystem operations resilient to transient USB drive disconnects."""

import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time


# WinErrors 2/3 (FILE_NOT_FOUND / PATH_NOT_FOUND) are ONLY transient when an explicit removable-drive
# anchor's volume root has vanished; hardware disconnect errors are always considered transient.
USB_HARD_DISCONNECT_WINERRORS = {21, 55, 64, 433, 1117}
USB_PATH_MISSING_WINERRORS = {2, 3}
USB_TRANSIENT_WINERRORS = USB_HARD_DISCONNECT_WINERRORS | USB_PATH_MISSING_WINERRORS
USB_TRANSIENT_ERRNOS = {errno.EIO}

# Directories that must NEVER be deleted or overwritten by sync_tree, even if callers pass custom excludes.
PROTECTED_DIRS = frozenset({
    ".git", ".ke",
    "__pycache__",
    ".ke-harness",
    ".vs",
    "user",
    "user-data",
    "logs",
    "log",
    "work",
})


def is_transient_usb_error(error: BaseException, anchor: Path | None = None) -> bool:
    """Return True only for OS-level I/O / missing-device errors caused by USB remounts.

    When anchor is None, ordinary FileNotFoundError (winerror 2/3) immediately returns False
    so missing local files fail fast instead of retrying for 25+ seconds.
    """
    if not isinstance(error, OSError):
        return False
    winerr = getattr(error, "winerror", None)
    if winerr in USB_PATH_MISSING_WINERRORS:
        if anchor is None:
            return False
        try:
            anchor_root = Path(anchor.anchor) if anchor.anchor else anchor
            return not anchor_root.exists()
        except OSError:
            return True
    if winerr in USB_HARD_DISCONNECT_WINERRORS:
        return True
    if error.errno in USB_TRANSIENT_ERRNOS:
        return True
    return False


def wait_for_drive(anchor: Path, timeout_sec: float = 90.0, poll_sec: float = 1.5) -> None:
    """Wait up to timeout_sec for the removable drive anchor directory to become reachable."""
    deadline = time.monotonic() + timeout_sec
    drive_root = Path(anchor.anchor) if anchor.anchor else anchor
    while True:
        try:
            if drive_root.exists() and anchor.exists():
                return
        except OSError:
            pass
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Removable drive anchor did not recover within {timeout_sec:.0f}s: {anchor}")
        time.sleep(poll_sec)


def _default_anchor() -> Path | None:
    env_anchor = os.environ.get("KE_DRIVE_ANCHOR", "").strip()
    return Path(env_anchor) if env_anchor else None


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def resilient_call(fn, *args, retries: int = 6, anchor: Path | None = None, **kwargs):
    """Execute fn cleanly, retrying only on genuine removable-drive disconnect errors."""
    if anchor is None:
        anchor = _default_anchor()
    attempt = 0
    while True:
        try:
            return fn(*args, **kwargs)
        except OSError as error:
            if attempt >= retries or not is_transient_usb_error(error, anchor):
                raise
            attempt += 1
            delay = min(10.0, 0.5 * (2 ** (attempt - 1)))
            print(
                f"[resilient_io] Transient USB I/O error ({error}); waiting for {anchor} (attempt {attempt}/{retries})...",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(delay)
            if anchor is not None:
                wait_for_drive(anchor, timeout_sec=90.0)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def checked(path):
    """Inspect the original spelling before resolving any ancestor, even a dangling junction."""
    path = Path(path).absolute()
    if ".." in path.parts:
        raise ValueError("Parent traversal is not supported")
    for part in (*reversed(path.parents), path):
        try:
            st = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Unsafe link or junction: {part}")
    return path


def atomic_write_bytes(target: Path, data: bytes, anchor: Path | None = None, *, replace=True) -> bool:
    target = checked(target)

    def write():
        checked(target).parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and target.stat().st_size == len(data) and target.read_bytes() == data:
            return False
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
                tmp = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            checked(target)
            if replace:
                os.replace(tmp, target)
            elif os.name == "nt":
                tmp.rename(target)  # Windows rename fails if a new entry appeared.
            else:
                os.link(tmp, target)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        return True

    return resilient_call(write, anchor=anchor)


def sync_tree(source: Path, destination: Path, exclude_dirs=None, *, delete_stale=False,
              managed_files=None, source_manifest=None, manifest_sha256=None, handoff_id=None) -> dict:
    """For replacement/pruning supply both the old managed paths and an independently
    pinned JSON object {"handoff_id": "...", "files": {"path": "sha256", ...}}.
    The manifest is external to the source. Plain copies are create-only.
    """
    src, dst = checked(source), checked(destination)
    if not src.is_dir() or (dst.exists() and not dst.is_dir()):
        raise ValueError("Expected source and destination directories")
    src, dst = src.resolve(), dst.resolve()
    if not src.name or not dst.name or src.is_relative_to(dst) or dst.is_relative_to(src):
        raise ValueError("Root or overlapping directories")
    excludes = PROTECTED_DIRS | {d.casefold() for d in exclude_dirs or ()}

    def eligible(rel):
        return not any(p.casefold() in excludes or p.lower().endswith((".partial", ".part", ".lock", ".tmp"))
                       for p in rel.parts)

    managed = {}
    for name in managed_files or ():
        text = str(name).replace("\\", "/")
        if ":" in text or any(p in ("", ".", "..") or p.endswith((".", " ")) for p in text.split("/")):
            raise ValueError("Invalid managed path")
        rel = Path(text)
        if eligible(rel):
            managed[text.casefold()] = rel
    if delete_stale and not managed:
        raise ValueError("A nonempty managed set is required for deletion")

    def inventory():
        result = {}
        stack = [src]
        while stack:
            for path in checked(stack.pop()).iterdir():
                rel = path.relative_to(src)
                if not eligible(rel):
                    continue
                if checked(path).is_dir():
                    stack.append(path)
                elif path.is_file():
                    key = rel.as_posix()
                    if key.casefold() in result:
                        raise ValueError("Case collision")
                    result[key.casefold()] = (key, hashlib.sha256(path.read_bytes()).hexdigest())
                else:
                    raise ValueError("Not a regular file")
        return result

    files = inventory()
    if not files:
        raise ValueError("Empty source")
    overwrite = set()
    for key, (name, checksum) in files.items():
        target = checked(dst / name)
        if target.exists():
            if key not in managed or not target.is_file():
                raise ValueError(f"Refusing unmanaged overwrite: {name}")
            overwrite.add(key)
    if delete_stale or overwrite or source_manifest is not None:
        if not handoff_id or not source_manifest or not manifest_sha256:
            raise ValueError("Missing trusted source manifest or handoff identity")
        raw = checked(source_manifest).read_bytes()
        if (hashlib.sha256(raw).hexdigest() != manifest_sha256 or
                json.loads(raw) != {"handoff_id": handoff_id, "files": dict(files.values())}):
            raise ValueError("Incorrect handoff, file set or content")
    stale = [checked(dst / managed[k]) for k in managed.keys() - files.keys()] if delete_stale else []
    anchor = dst.parent if dst.drive.upper() not in ("", os.environ.get("SystemDrive", "C:").upper()) else None
    copied = removed = 0
    for key, (name, checksum) in files.items():
        data = checked(src / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != checksum:
            raise ValueError("Source changed during copy")
        copied += atomic_write_bytes(dst / name, data, anchor=anchor, replace=key in overwrite)
    if stale:
        if inventory() != files or any(hashlib.sha256(checked(dst / name).read_bytes()).hexdigest() != digest
                                      for name, digest in files.values()):
            raise ValueError("Handoff changed before deletion")
        for path in stale:
            if checked(path).is_file():
                resilient_call(lambda: checked(path).unlink(), anchor=anchor)
                removed += 1
    return dict(copied=copied, skipped=len(files)-copied, removed=removed, source_file_count=len(files))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sync", nargs=2, metavar=("SOURCE", "DEST"), help="Atomically sync SOURCE tree to DEST (non-destructive by default).")
    parser.add_argument("--delete-stale", action="store_true", help="Remove stale files listed in --managed-manifest (protected dirs always preserved).")
    parser.add_argument("--managed-manifest", type=Path, help="JSON file containing a list of managed relative paths (or {'files': [{'path': ...}]}).")
    parser.add_argument("--source-manifest", type=Path)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--handoff-id")
    args = parser.parse_args()
    if args.sync:
        managed = None
        if args.managed_manifest:
            raw = json.loads(checked(args.managed_manifest).read_text(encoding="utf-8"))
            if isinstance(raw, list):
                managed = [str(x) for x in raw]
            elif isinstance(raw, dict) and isinstance(raw.get("files"), list):
                managed = [str(x["path"] if isinstance(x, dict) else x) for x in raw["files"]]
            else:
                raise ValueError(f"Unrecognized managed manifest format: {args.managed_manifest}")
        report = sync_tree(
            Path(args.sync[0]),
            Path(args.sync[1]),
            delete_stale=args.delete_stale,
            managed_files=managed, source_manifest=args.source_manifest,
            manifest_sha256=args.manifest_sha256, handoff_id=args.handoff_id,
        )
        print(
            f"Synced {args.sync[0]} -> {args.sync[1]}: "
            f"copied={report['copied']} skipped={report['skipped']} removed={report['removed']}"
        )
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
