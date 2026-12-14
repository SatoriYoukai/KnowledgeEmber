"""Read saved aria2 1.37.0 control-file progress without touching download data.

Format references are the release-1.37.0 versions of
src/DefaultBtProgressInfoFile.cc, src/Piece.h, src/a2functional.h and
src/bitfield.h. The _k literal multiplies by 1024.
Only network-order control format version 0001 is accepted.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import time


WORK = Path(__file__).resolve().parents[1] / ".ke"
DEFAULT_CONTROL = WORK / "staging/wiki/wikipedia_zh_all_maxi_2026-08.zim.aria2"
EXPECTED_TOTAL = 26_601_056_121
MAX_CONTROL_BYTES = 16 * 1024 * 1024
SUBBLOCK_BYTES = 16 * 1024  # Piece::BLOCK_LENGTH is 16_k.


def parse_control(data, expected_total):
    offset = 0

    def take(length):
        nonlocal offset
        if length < 0 or offset + length > len(data):
            raise ValueError("Truncated control file")
        result = data[offset:offset + length]
        offset += length
        return result

    def integer(fmt):
        return struct.unpack(fmt, take(struct.calcsize(fmt)))[0]

    version = integer(">H")
    if version != 1:
        raise ValueError("Only network-order control format 0001 is supported")
    extension = integer(">I")
    if extension & ~1:
        raise ValueError("Unknown control-file extension")
    info_hash_length = integer(">I")
    if info_hash_length not in (0, 20):
        raise ValueError("Unexpected info-hash length")
    take(info_hash_length)
    piece_length = integer(">I")
    total_length = integer(">Q")
    upload_length = integer(">Q")
    if not piece_length or total_length != expected_total or not total_length:
        raise ValueError("Piece length or expected total length is invalid")
    piece_count = (total_length + piece_length - 1) // piece_length
    bitfield_length = integer(">I")
    if bitfield_length != (piece_count + 7) // 8:
        raise ValueError("Main bitfield length does not match total length")
    bits = take(bitfield_length)
    completed_indices = [index for index in range(piece_count)
                         if bits[index // 8] & (0x80 >> (index % 8))]
    completed_bytes = sum(min(piece_length, total_length - index * piece_length)
                          for index in completed_indices)
    inflight_count = integer(">I")
    if inflight_count > piece_count:
        raise ValueError("Too many in-flight pieces")
    inflight = []
    seen = set()
    for _ in range(inflight_count):
        index = integer(">I")
        length = integer(">I")
        partial_bitfield_length = integer(">I")
        if index >= piece_count or index in seen:
            raise ValueError("Invalid or duplicate in-flight piece index")
        if bits[index // 8] & (0x80 >> (index % 8)):
            raise ValueError("In-flight piece also marked fully complete")
        if length != min(piece_length, total_length - index * piece_length):
            raise ValueError("In-flight piece length differs from its expected range")
        subblocks = (length + SUBBLOCK_BYTES - 1) // SUBBLOCK_BYTES
        if partial_bitfield_length != (subblocks + 7) // 8:
            raise ValueError("In-flight subblock bitmap has an invalid length")
        partial_bits = take(partial_bitfield_length)
        complete_blocks = [block for block in range(subblocks)
                           if partial_bits[block // 8] & (0x80 >> (block % 8))]
        partial_bytes = sum(min(SUBBLOCK_BYTES, length - block * SUBBLOCK_BYTES)
                            for block in complete_blocks)
        inflight.append({"piece_index": index, "piece_bytes": length,
                         "saved_complete_subblocks": len(complete_blocks),
                         "saved_complete_subblock_bytes": partial_bytes,
                         "not_recorded_complete_bytes": length - partial_bytes})
        seen.add(index)
    if offset != len(data):
        raise ValueError("Unexpected trailing control-file data")
    partial_bytes = sum(piece["saved_complete_subblock_bytes"] for piece in inflight)
    return {
        "format_version": version, "extension": extension,
        "info_hash_length": info_hash_length, "piece_length": piece_length,
        "total_length": total_length, "upload_length": upload_length,
        "piece_count": piece_count, "bitfield_bytes": bitfield_length,
        "saved_complete_pieces": len(completed_indices),
        "saved_complete_piece_bytes": completed_bytes,
        "saved_complete_piece_percent": completed_bytes / total_length * 100,
        "inflight_pieces": inflight,
        "inflight_saved_complete_subblock_bytes": partial_bytes,
        "saved_completed_bytes_lower_bound": completed_bytes + partial_bytes,
        "not_recorded_as_completed_bytes": total_length - completed_bytes - partial_bytes,
        "whole_file_sha256_status": "separate verification required",
    }


def file_identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def snapshot(path, expected_total):
    last_error = None
    for _ in range(5):
        try:
            before = path.stat()
            with path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                data = stream.read(MAX_CONTROL_BYTES + 1)
                after_read = os.fstat(stream.fileno())
            after = path.stat()
            if len(data) > MAX_CONTROL_BYTES:
                raise ValueError("Control file exceeds the metadata read limit")
            if not (file_identity(before) == file_identity(opened)
                    == file_identity(after_read) == file_identity(after)):
                raise ValueError("Control file was atomically replaced during the read")
            with path.open("rb") as stream:
                repeated = stream.read(MAX_CONTROL_BYTES + 1)
            if repeated != data or file_identity(path.stat()) != file_identity(after):
                raise ValueError("Control checkpoint changed during snapshot validation")
            result = parse_control(data, expected_total)
            result.update(
                available=True, control_file=str(path),
                observed_at_utc=datetime.now(timezone.utc).isoformat(),
                checkpoint_mtime_utc=datetime.fromtimestamp(after.st_mtime, timezone.utc).isoformat(),
                checkpoint_mtime_ns=after.st_mtime_ns,
                control_bytes=len(data), control_sha256=hashlib.sha256(data).hexdigest(),
            )
            return result
        except (OSError, ValueError) as error:
            last_error = error
            time.sleep(0.05)
    return {"available": False, "control_file": str(path),
            "observed_at_utc": datetime.now(timezone.utc).isoformat(),
            "reason": str(last_error), "download_complete": None,
            "whole_file_sha256_status": "separate verification required"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("control", nargs="?", type=Path, default=DEFAULT_CONTROL)
    parser.add_argument("--expected-bytes", type=int, default=EXPECTED_TOTAL)
    parser.add_argument("--interval", type=float, default=0,
                        help="Sample again after this many seconds to report checkpoint progress rate")
    args = parser.parse_args()
    if args.expected_bytes <= 0 or not math.isfinite(args.interval) or args.interval < 0:
        parser.error("Expected bytes must be positive and interval must be nonnegative")
    first = snapshot(args.control, args.expected_bytes)
    if not args.interval or not first["available"]:
        print(json.dumps(first, ensure_ascii=False, indent=2))
        return 0 if first["available"] else 2
    started = time.monotonic()
    time.sleep(args.interval)
    second = snapshot(args.control, args.expected_bytes)
    result = {"first": first, "second": second,
              "sample_interval_seconds": time.monotonic() - started,
              "rate_basis": "saved complete-piece bitmap progress excluding inflight subblocks"}
    if second["available"]:
        elapsed = (second["checkpoint_mtime_ns"] - first["checkpoint_mtime_ns"]) / 1e9
        delta = second["saved_complete_piece_bytes"] - first["saved_complete_piece_bytes"]
        result["saved_completed_delta_bytes"] = delta
        result["checkpoint_interval_seconds"] = elapsed
        result["checkpoint_average_progress_bytes_per_second"] = delta / elapsed if elapsed > 0 and delta >= 0 else None
        if delta < 0:
            result["rate_status"] = "saved_progress_regressed"
        else:
            result["rate_status"] = "new_checkpoint" if elapsed > 0 else "no_new_saved_checkpoint"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if second["available"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
