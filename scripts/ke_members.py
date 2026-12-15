"""Read pinned runtime archives by content. Never interpret member names as local paths."""

import gzip
import hashlib
import io
from itertools import pairwise
import os
from pathlib import Path
import posixpath
import stat
import tarfile
import unicodedata
import zipfile
import zlib

if __package__:
    from .ke_integrity import _checked, _hash
else:
    from ke_integrity import _checked, _hash


CHUNK = 1024 * 1024
MAX_ARCHIVE = 2 * 1024**3
MAX_MEMBER = 2 * 1024**3
MAX_TOTAL = 4 * 1024**3
MAX_MEMBERS = 8192
MAX_DIRECTORY = 2 * 1024**2
MAX_TAR_METADATA = 16 * 1024**2


def _blocks(reader, size):
    remaining = size
    while remaining:
        expected = min(remaining, CHUNK)
        chunk = reader.read(expected)
        if len(chunk) != expected:
            raise ValueError("Unexpected end of archive or member.")
        remaining -= len(chunk)
        yield chunk
    if reader.read(1):
        raise ValueError("Undeclared archive or member bytes.")


def _digest(reader, size, hashes=None):
    digest = hashlib.sha256()
    for block in _blocks(reader, size):
        digest.update(block)
        if hashes is not None:
            hashes.append(hashlib.sha256(block).digest())
    return digest.hexdigest()


class _Replay(io.RawIOBase):
    """Validate each block against the first pass before releasing any of it."""

    def __init__(self, reader, size, hashes):
        self.blocks = zip(_blocks(reader, size), hashes, strict=True)
        self.pending = b""

    def readable(self):
        return True

    def readinto(self, buffer):
        if not self.pending:
            pair = next(self.blocks, None)
            if pair is None:
                return 0
            block, expected = pair
            if hashlib.sha256(block).digest() != expected:
                raise ValueError("Member changed during replay.")
            self.pending = memoryview(block)
        length = min(len(buffer), len(self.pending))
        buffer[:length] = self.pending[:length]
        self.pending = self.pending[length:]
        return length


class _ZipSource:
    """Cap the central directory read before ZipFile builds its in-memory index."""

    def __init__(self, stream, size):
        self.seek, self.tell, self.seekable = stream.seek, stream.tell, stream.seekable
        self.stream, self.size = stream, size

    def read(self, length=-1):
        if (self.size - self.tell() if length < 0 else length) > MAX_DIRECTORY:
            raise ValueError("ZIP directory exceeds the metadata limit.")
        return self.stream.read(length)


def _zip(stream, size, visit):
    with zipfile.ZipFile(_ZipSource(stream, size)) as archive:
        if len(archive.infolist()) > MAX_MEMBERS:
            raise ValueError("Too many ZIP entries.")
        offsets = set()
        for entry in archive.infolist():
            if entry.header_offset < 0 or entry.header_offset in offsets:
                raise ValueError("Invalid or reused ZIP local header.")
            offsets.add(entry.header_offset)
            directory = entry.is_dir()
            mode = stat.S_IFMT(entry.external_attr >> 16)
            # A zero type is common in ZIPs made with Windows or Python tools.
            # DOS 0x400 is a reparse point and 0x08 is a volume label.
            if (mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                    or entry.external_attr & 0x408 or (entry.external_attr & 0x10 and not directory)
                    or entry.flag_bits & 1 or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or (entry.compress_type == zipfile.ZIP_STORED and entry.file_size != entry.compress_size)):
                raise ValueError("Unsupported ZIP entry, link or encryption.")
            visit(entry.orig_filename, entry.file_size, directory, lambda: archive.open(entry))


class _TarHeader(tarfile.TarInfo):
    @classmethod
    def fromtarfile(cls, archive):
        # PAX and GNU extensions recursively fetch the following header before
        # control returns to the member loop. Limit this work independently.
        depth = getattr(archive, "_ke_depth", 0)
        if depth >= 3:
            raise ValueError("Nested TAR metadata.")
        archive._ke_depth = depth + 1
        try:
            return super().fromtarfile(archive)
        finally:
            archive._ke_depth = depth

    def _proc_gnusparse_10(self, *args, **kwargs):
        # GNU sparse 1.0 reads the extent map from the payload before yield.
        raise ValueError("Unsupported sparse TAR entry.")

    @classmethod
    def frombuf(cls, buf, encoding, errors):
        # TarFile may silently treat a broken header after a good member as EOF.
        try:
            info = super().frombuf(buf, encoding, errors)
        except tarfile.EOFHeaderError:
            raise
        except tarfile.HeaderError as error:
            raise ValueError("Invalid or truncated TAR header.") from error
        if info.type in (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.GNUTYPE_LONGNAME):
            if not 0 <= info.size <= 16 * 1024:
                raise ValueError("Oversized TAR metadata.")
        elif info.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE):
            raise ValueError("Unsupported TAR entry or link.")
        return info


def _tgz(stream, visit):
    # GzipFile bounds decompression per read and verifies the gzip trailer at EOF.
    with gzip.GzipFile(fileobj=stream, mode="rb") as raw:
        with tarfile.open(fileobj=raw, mode="r:", tarinfo=_TarHeader) as archive:
            total = 0
            for entry in archive:
                if (entry.sparse is not None or entry.linkname
                        or archive.offset != entry.offset_data + ((entry.size + 511) // 512) * 512
                        or entry.offset_data - total > MAX_TAR_METADATA):
                    raise ValueError("Sparse, linked or oversized TAR metadata.")
                visit(entry.name, entry.size, entry.isdir(), lambda: archive.extractfile(entry))
                total += entry.size
            # Only zero padding may follow the first end marker. Consume through
            # gzip EOF so a bad trailer cannot pass just because a match was early.
            while block := raw.read(CHUNK):
                if raw.tell() - total > MAX_TAR_METADATA or block.count(0) != len(block):
                    raise ValueError("Excessive padding or trailing TAR data.")


def _walk(stream, size, kind, wanted, emit, hits=None):
    names = {}
    total = 0
    sizes = set(wanted.values())
    pending = None
    if hits is None:
        hits = {}
    else:
        pending = {name: digest for digest, (name, _) in hits.items()}

    def visit(name, length, directory, opener):
        nonlocal total
        if not name or "\x00" in name or len(name) > 4096:
            raise ValueError("Invalid archive member name.")
        # Only a comparison key. Preserve the original spelling for provenance.
        key = posixpath.normpath(unicodedata.normalize("NFC", name).replace("\\", "/")).casefold()
        if key in names:
            raise ValueError("Ambiguous archive member name.")
        names[key] = directory
        total += length
        if (len(names) > MAX_MEMBERS or not 0 <= length <= MAX_MEMBER
                or total > MAX_TOTAL or (directory and length)):
            raise ValueError("Invalid member size or archive budget exceeded.")
        if directory:
            return
        if pending is None:
            if length in sizes:
                hashes = [] if emit is not None else None
                with opener() as reader:
                    digest = _digest(reader, length, hashes)
                if wanted.get(digest) == length:
                    hits.setdefault(digest, (name, hashes))
        elif name in pending:
            digest = pending.pop(name)
            if length != wanted[digest]:
                raise ValueError("Member changed before replay.")
            with opener() as reader:
                replay = _Replay(reader, length, hits[digest][1])
                with io.BufferedReader(replay) as checked:
                    emit(digest, checked)
                    if checked.read(1):
                        raise ValueError("Incomplete read during replay.")

    stream.seek(0)
    try:
        if kind == "zip":
            _zip(stream, size, visit)
        else:
            _tgz(stream, visit)
    except (zipfile.BadZipFile, tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError) as error:
        raise ValueError("Invalid or truncated archive.") from error
    if pending:
        raise ValueError("Member missing during replay.")
    for prefix, other in pairwise(sorted(key + "/" for key in names)):
        if other.startswith(prefix) and not names[prefix[:-1]]:
            raise ValueError("File used as an archive directory.")
    return hits


def scan(path: Path, sha256: str, size: int, kind: str, wanted: dict[str, int], emit=None) -> dict[str, str]:
    """Return first matching original names. Missing digests are omitted.

    Use immutable, local, independently pinned inputs. emit(digest, reader) must
    exhaust the reader synchronously. Discard staged output on any exception.
    """
    if kind not in ("zip", "tgz") or type(size) is not int or not 0 < size <= MAX_ARCHIVE:
        raise ValueError("Invalid archive kind or size.")
    pin = _hash(sha256)
    if not isinstance(wanted, dict) or any(
            _hash(digest) != digest or type(length) is not int or length < 0
            for digest, length in wanted.items()):
        raise ValueError("Expected lowercase SHA-256 keys and nonnegative byte counts.")
    wanted = wanted.copy()
    path = _checked(path)
    with path.open("rb") as stream:
        def stamp():
            info = os.fstat(stream.fileno())
            if (info.st_size != size or info.st_nlink != 1 or not stat.S_ISREG(info.st_mode)
                    or not os.path.samestat(info, path.lstat())):
                raise ValueError("Archive size, identity or type mismatch.")
            return info.st_mtime_ns, info.st_ctime_ns

        before = stamp()
        if _digest(stream, size) != pin or stamp() != before:
            raise ValueError("Archive SHA-256 mismatch or source changed.")
        hits = _walk(stream, size, kind, wanted, emit)
        if stamp() != before:
            raise ValueError("Archive changed while scanning.")
        if emit is not None and hits:
            _walk(stream, size, kind, wanted, emit, hits)
            if stamp() != before:
                raise ValueError("Archive changed during replay.")
    return {digest: name for digest, (name, _) in hits.items()}
