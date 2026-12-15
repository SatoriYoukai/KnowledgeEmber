"""Reassemble the KE v0.2 paper text sheet without a checkout, third-party library or network."""
import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import stat


BOOK_SHA256 = "44c817f7aeaffeb91789612ec4054ac78e18d229afe687be2d291e50ad283623"
LENGTHS = (1024, 975, 651, 1018, 973, 788, 820, 943, 842, 995, 932)
COUNT = len(LENGTHS)
WIDTH = max(LENGTHS)
DIGESTS = ("FEC317964F1E", "551763730C2D", "71A924F38D87", "4C6493D85631", "038550F4A7EE",
           "A0AD106C14EA", "CD024E38E63D", "6BA558DBFB20", "124B4A1FD3A0", "EC01EBA754EF",
           "4B746BAA244F")
PARITY_PIN = "3B0B04E4B066"
END = b"END KE2"


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _xor(parts):
    p = bytearray(WIDTH)
    for part in parts:
        for i, b in enumerate(part):
            p[i] ^= b
    return bytes(p)


def _header(i):
    pin = DIGESTS[i-1] if i <= COUNT else PARITY_PIN
    return f"KE2/{i:02}/{BOOK_SHA256[:8].upper()}/{pin}".encode("ascii")


def _valid(i, data):
    expected = DIGESTS[i-1] if i <= COUNT else PARITY_PIN
    length = LENGTHS[i-1] if i <= COUNT else WIDTH
    return len(data) == length and sha256(data).hexdigest().upper().startswith(expected)


def encode(book):
    _require(sha256(book).hexdigest() == BOOK_SHA256, "Only the pinned, blank v0.2 handbook can be encoded.")
    parts, offset = [], 0
    for i, n in enumerate(LENGTHS, 1):
        part = book[offset:offset+n]
        part.decode("utf8")
        _require(_valid(i, part) and part.endswith(b"\n"), "Invalid cut point")
        parts.append(part)
        offset += n
    code = _xor(parts)
    _require(offset == len(book) and _valid(COUNT+1, code), "Invalid parity constant")
    frames = [_header(i) + b"\n" + b + END for i, b in enumerate(parts, 1)]
    frames.append(_header(COUNT+1) + b"/" + base64.b32encode(code).rstrip(b"="))
    return frames


def _read_frame(index, raw):
    _require(isinstance(raw, bytes) and len(raw) <= 4096, "Frame too long")
    raw = raw.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n").strip(b"\r\n")
    head = _header(index)
    if index <= COUNT:
        _require(raw.startswith(head + b"\n") and raw.endswith(END), "Missing text frame markers")
        data = raw[len(head)+1:-len(END)]
        data.decode("utf8")
    else:
        _require(raw.startswith(head + b"/"), "Missing parity marker")
        encoded = raw[len(head)+1:]
        data = base64.b32decode(encoded + b"="*(-len(encoded) % 8))
        _require(base64.b32encode(data).rstrip(b"=") == encoded, "Noncanonical parity")
    _require(_valid(index, data), "Frame check failed")
    return data


def recover(frames):
    """Use only fixed frame numbers. A single absent or unreadable frame is an erasure."""
    _require(all(type(i) is int and 1 <= i <= COUNT+1 for i in frames), "Unknown frame number")
    valid = {}
    for i, data in frames.items():
        try:
            valid[i] = _read_frame(i, data)
        except ValueError:
            pass
    missing = [i for i in range(1, COUNT+2) if i not in valid]
    _require(len(missing) <= 1, "Rescan these frames. At least 11 must be valid: " +
             ", ".join(f"{x:02}" for x in missing))
    rebuilt = None
    if missing and missing[0] <= COUNT:
        rebuilt = missing[0]
        restored = _xor(valid.values())
        _require(not any(restored[LENGTHS[rebuilt-1]:]), "Nonzero padding after repair")
        valid[rebuilt] = restored[:LENGTHS[rebuilt-1]]
        _require(_valid(rebuilt, valid[rebuilt]), "Could not repair frame")
    book = b"".join(valid[i] for i in range(1, COUNT+1))
    _require(sha256(book).hexdigest() == BOOK_SHA256, "Full handbook SHA-256 mismatch")
    return book, dict(valid_frames=COUNT+1-len(missing), unavailable=missing, repaired=rebuilt,
                      bytes=len(book), sha256=BOOK_SHA256)


def _plain(path, *, new=False, directory=False):
    path = Path(path)
    _require(not path.drive or (path.root and not path.drive.startswith("\\")), "Use local files")
    _require(".." not in path.parts, "No parent components")
    path = path.absolute()
    _require(path != Path(path.anchor), "Choose a dedicated directory")
    here = Path(path.anchor)
    for part in path.parts[1:]:
        _require(":" not in part and not part.endswith((" ", ".")), "Unexpected path component")
        here /= part
        if here == path and new:
            _require(not os.path.lexists(here), "Destination already exists")
            break
        info = here.lstat()
        _require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
                 "No links or reparse points")
        if here != path or directory:
            _require(stat.S_ISDIR(info.st_mode), "Expected a directory")
        else:
            _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Expected an ordinary file")
    _require(not path.is_reserved() and path.resolve() == path, "Unexpected path alias")
    return path


def from_folder(folder, out=None):
    root = _plain(folder, directory=True)
    frames = {}
    for i in range(1, COUNT+2):
        try:
            source = _plain(root / f"{i:02}.txt")
        except FileNotFoundError:
            continue
        with source.open("rb") as f:
            frames[i] = f.read(4097)
    book, status = recover(frames)
    if out is not None:
        target = _plain(out, new=True)
        _require(not target.is_relative_to(root) and target.suffix.lower() == ".txt",
                 "Choose a new .txt file outside the scan folder")
        with target.open("xb") as f:
            _require(f.write(book) == len(book), "Short write")
            f.flush()
            os.fsync(f.fileno())
        with _plain(target).open("rb") as f:
            _require(f.read(len(book)+1) == book, "Readback failed")
    return dict(status, written_and_verified=out is not None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("folder", type=Path, help="UTF-8 files 01.txt to 12.txt. One can be absent.")
    parser.add_argument("--out", type=Path, help="New .txt outside the scan directory. Omit for a check only.")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(from_folder(args.folder, args.out)))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
