"""Utilities for atomic filesystem operations resilient to transient USB drive disconnects."""

import argparse
import errno
import hashlib
import os
from pathlib import Path
import sys
import time


USB_TRANSIENT_WINERRORS = {2, 3, 21, 55, 64, 433, 1117}
USB_TRANSIENT_ERRNOS = {errno.EIO}


def is_transient_usb_error(error: BaseException, anchor: Path | None = None) -> bool:
    """Return True only for OS-level I/O / missing-device errors caused by USB remounts."""
    if not isinstance(error, OSError):
        return False
    winerr = getattr(error, "winerror", None)
    if winerr in USB_TRANSIENT_WINERRORS:
        if winerr in (2, 3) and anchor is not None:
            try:
                return not Path(anchor.anchor).exists()
            except OSError:
                return True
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


def resilient_call(fn, *args, retries: int = 6, anchor: Path | None = Path(r"E:\KnowledgeEmber"), **kwargs):
    """Execute fn cleanly, retrying only on genuine removable-drive disconnect errors."""
    attempt = 0
    while True:
        try:
            return fn(*args, **kwargs)
        except OSError as error:
            if attempt >= retries or not is_transient_usb_error(error, anchor):
                raise
            attempt += 1
            delay = min(10.0, 0.5 * (2 ** (attempt - 1)))
            print(f"[resilient_io] Transient USB I/O error ({error}); waiting for {anchor} (attempt {attempt}/{retries})...",
                  file=sys.stderr, flush=True)
            time.sleep(delay)
            if anchor is not None:
                wait_for_drive(anchor, timeout_sec=90.0)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write_bytes(target: Path, data: bytes, anchor: Path | None = None) -> bool:
    """Atomically write data to target via same-directory temp file + fsync + os.replace. Returns True if updated."""
    target = Path(target)
    if anchor is None and target.drive.upper() not in ("", os.environ.get("SystemDrive", "C:").upper()):
        anchor = target.parent

    def _op():
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file():
            try:
                if target.stat().st_size == len(data) and target.read_bytes() == data:
                    return False
            except OSError:
                pass
        tmp = target.with_name(f".{target.name}.{os.getpid()}.ke-sync.tmp")
        try:
            with tmp.open("wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        return True

    return resilient_call(_op, anchor=anchor)


def sync_tree(source: Path, destination: Path, exclude_dirs: set[str] | None = None) -> dict:
    """Mirror regular files from source into destination atomically without leaving partial files."""
    source = Path(source).resolve()
    destination = Path(destination).resolve()
    excludes = {d.casefold() for d in (exclude_dirs or {".git", "__pycache__", ".ke-harness", ".vs"})}
    anchor = destination.parent if destination.drive.upper() not in ("", os.environ.get("SystemDrive", "C:").upper()) else None
    copied = 0
    skipped = 0
    for item in sorted(source.rglob("*")):
        rel = item.relative_to(source)
        if any(part.casefold() in excludes for part in rel.parts):
            continue
        if any(part.endswith((".partial", ".part", ".lock")) for part in rel.parts):
            continue
        if item.is_dir():
            continue
        if not item.is_file():
            continue
        target = destination / rel
        data = item.read_bytes()
        if atomic_write_bytes(target, data, anchor=anchor):
            copied += 1
        else:
            skipped += 1
    # Clean stale managed files in destination that no longer exist in source
    removed = 0
    if destination.exists():
        for existing in sorted(destination.rglob("*"), reverse=True):
            rel = existing.relative_to(destination)
            if any(part.casefold() in excludes for part in rel.parts):
                continue
            counterpart = source / rel
            if existing.is_file() and not counterpart.is_file():
                resilient_call(existing.unlink, anchor=anchor)
                removed += 1
            elif existing.is_dir() and not counterpart.is_dir():
                try:
                    resilient_call(existing.rmdir, anchor=anchor)
                except OSError:
                    pass
    return {"copied": copied, "skipped": skipped, "removed": removed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sync", nargs=2, metavar=("SOURCE", "DEST"), help="Atomically sync SOURCE tree to DEST.")
    args = parser.parse_args()
    if args.sync:
        report = sync_tree(Path(args.sync[0]), Path(args.sync[1]))
        print(f"Synced {args.sync[0]} -> {args.sync[1]}: copied={report['copied']} skipped={report['skipped']} removed={report['removed']}")
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
