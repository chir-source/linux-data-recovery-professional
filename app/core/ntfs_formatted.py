"""Formatted-partition scan: old NTFS MFT records under a new filesystem.

When an NTFS partition is formatted to ext4 (the v0.1.6 case), Quick
Scan reads the *new* empty filesystem and Deep Scan carves contiguous
data only, so fragmented files come back corrupted. The old NTFS
Master File Table often survives outside the new ext4 structures:
each ``FILE`` record still holds the name, exact size and the data
run list — every fragment's location. This module scans the raw
source read-only for those records, validates them strictly (update
sequence fixup, attribute walk, run-list bounds), and rebuilds files
by following the fragment map.

Honesty rules, same as the rest of the app:
- A candidate is labelled with a confidence (High / Medium / Low)
  from how complete its fragment map is; content may still have been
  overwritten by the new filesystem, which only the recovered file
  itself can prove.
- Recovery writes only to a different device (validate_destination),
  streams through the fragment map, fsyncs, and is verified on disk
  at its exact path before it is called a success.
- NTFS-compressed or encrypted data is refused loudly rather than
  written out as garbage.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import struct
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .logging_config import get_logger
from .safe_reader import validate_destination
from .sessions import FoundFile
from .verified_write import fsync_stream, verify_recovered_file

log = get_logger(__name__)

CHUNK = 8 * 1024 * 1024
OVERLAP = 64 * 1024
CLUSTER_CANDIDATES = (4096, 512, 1024, 2048, 8192, 16384, 32768, 65536)
ATTR_STANDARD = 0x10
ATTR_FILENAME = 0x30
ATTR_DATA = 0x80
FLAG_IN_USE = 0x1
FLAG_DIRECTORY = 0x2
DATA_COMPRESSED = 0x0001
DATA_ENCRYPTED = 0x4000
# FILETIME epoch (1601) to Unix epoch offset, in 100 ns ticks.
_FILETIME_OFFSET = 116444736000000000


class FormattedScanError(Exception):
    """The formatted-partition scan/recovery cannot run safely."""


@dataclass
class DataSegment:
    start_vcn: int
    last_vcn: int
    runs: list[tuple[int | None, int]]  # (lcn or None=sparse, clusters)
    real_size: int
    allocated_size: int
    flags: int
    name: str = ""


@dataclass
class MftRecord:
    offset: int
    record_number: int | None
    sequence: int
    in_use: bool
    is_dir: bool
    base_ref: int  # low 48 bits; 0 = base record
    names: list[tuple[str, int, int]] = field(default_factory=list)  # name,parent,ns
    mtime: int | None = None
    resident: bytes | None = None
    resident_name: str = ""
    segments: list[DataSegment] = field(default_factory=list)
    data_flags: int = 0


def _u16(b: bytes, o: int) -> int:
    return struct.unpack_from("<H", b, o)[0]


def _u32(b: bytes, o: int) -> int:
    return struct.unpack_from("<I", b, o)[0]


def _u64(b: bytes, o: int) -> int:
    return struct.unpack_from("<Q", b, o)[0]


def _filetime(ticks: int) -> int | None:
    if not ticks:
        return None
    seconds = (ticks - _FILETIME_OFFSET) // 10_000_000
    if seconds < 0 or seconds > 4102444800:  # before 1970 / after 2100
        return None
    return int(seconds)


def decode_runlist(data: bytes) -> list[tuple[int | None, int]] | None:
    """Decode an NTFS data-run list. None = malformed."""
    runs: list[tuple[int | None, int]] = []
    pos = 0
    lcn = 0
    while pos < len(data):
        header = data[pos]
        pos += 1
        if header == 0:
            return runs
        len_bytes, off_bytes = header & 0x0F, header >> 4
        if len_bytes == 0 or len_bytes > 8 or off_bytes > 8:
            return None
        if pos + len_bytes + off_bytes > len(data):
            return None
        length = int.from_bytes(data[pos:pos + len_bytes], "little")
        pos += len_bytes
        if length == 0:
            return None
        if off_bytes == 0:
            runs.append((None, length))  # sparse hole
        else:
            delta = int.from_bytes(
                data[pos:pos + off_bytes], "little", signed=True)
            pos += off_bytes
            lcn += delta
            if lcn < 0:
                return None
            runs.append((lcn, length))
    return None  # no terminator


def parse_mft_record(raw: bytes, offset: int) -> MftRecord | None:
    """Parse one candidate FILE record; None unless strictly valid."""
    if len(raw) < 48 or raw[:4] != b"FILE":
        return None
    usa_off, usa_count = _u16(raw, 4), _u16(raw, 6)
    if usa_count < 2 or usa_count > 129:
        return None
    record_size = (usa_count - 1) * 512
    if record_size < 1024 or record_size > 65536:
        return None
    if len(raw) < record_size:
        return None
    allocated = _u32(raw, 28)
    used = _u32(raw, 24)
    if allocated != record_size or used < 48 or used > record_size:
        return None
    if usa_off + usa_count * 2 > record_size:
        return None
    # Update-sequence fixup: every sector must end with the sequence
    # number; the real last two bytes are stored in the USA.
    buf = bytearray(raw[:record_size])
    seq_word = bytes(buf[usa_off:usa_off + 2])
    for i in range(1, usa_count):
        sector_end = i * 512 - 2
        if bytes(buf[sector_end:sector_end + 2]) != seq_word:
            return None
        buf[sector_end:sector_end + 2] = buf[usa_off + i * 2:usa_off + i * 2 + 2]
    flags = _u16(buf, 22)
    record = MftRecord(
        offset=offset,
        record_number=_u32(buf, 44) if record_size >= 48 else None,
        sequence=_u16(buf, 16),
        in_use=bool(flags & FLAG_IN_USE),
        is_dir=bool(flags & FLAG_DIRECTORY),
        base_ref=_u64(buf, 32) & 0xFFFFFFFFFFFF,
    )
    pos = _u16(buf, 20)
    if pos < 40 or pos >= used:
        return None
    seen_filename = False
    while pos + 16 <= used:
        attr_type = _u32(buf, pos)
        if attr_type == 0xFFFFFFFF:
            break
        attr_len = _u32(buf, pos + 4)
        if attr_len < 24 or pos + attr_len > used or attr_len % 8:
            return None
        non_resident = buf[pos + 8]
        name_len = buf[pos + 9]
        name_off = _u16(buf, pos + 10)
        attr_flags = _u16(buf, pos + 12)
        attr_name = ""
        if name_len:
            if name_off + name_len * 2 > attr_len:
                return None
            try:
                attr_name = bytes(
                    buf[pos + name_off:pos + name_off + name_len * 2]
                ).decode("utf-16-le")
            except UnicodeDecodeError:
                return None
        if not non_resident:
            value_len = _u32(buf, pos + 16)
            value_off = _u16(buf, pos + 20)
            if value_off + value_len > attr_len:
                return None
            value = bytes(buf[pos + value_off:pos + value_off + value_len])
            if attr_type == ATTR_STANDARD and len(value) >= 16:
                record.mtime = _filetime(_u64(value, 8))  # modification
            elif attr_type == ATTR_FILENAME and len(value) >= 66:
                parent = _u64(value, 0) & 0xFFFFFFFFFFFF
                name_chars = value[64]
                namespace = value[65]
                if 66 + name_chars * 2 > len(value):
                    return None
                try:
                    name = value[66:66 + name_chars * 2].decode("utf-16-le")
                except UnicodeDecodeError:
                    return None
                if name and "/" not in name and "\\" not in name:
                    record.names.append((name, parent, namespace))
                    seen_filename = True
                    if record.mtime is None and len(value) >= 32:
                        record.mtime = _filetime(_u64(value, 16))
            elif attr_type == ATTR_DATA:
                # Prefer the unnamed stream; keep a named one only if
                # it is all there is.
                if not attr_name or record.resident is None:
                    record.resident = value
                    record.resident_name = attr_name
                    record.data_flags = attr_flags
        else:
            if attr_len < 64:
                return None
            start_vcn, last_vcn = _u64(buf, pos + 16), _u64(buf, pos + 24)
            run_off = _u16(buf, pos + 32)
            if run_off >= attr_len or last_vcn < start_vcn:
                return None
            runs = decode_runlist(bytes(buf[pos + run_off:pos + attr_len]))
            if runs is None:
                return None
            if sum(length for _lcn, length in runs) != last_vcn - start_vcn + 1:
                return None
            record.segments.append(DataSegment(
                start_vcn=start_vcn, last_vcn=last_vcn, runs=runs,
                real_size=_u64(buf, pos + 48),
                allocated_size=_u64(buf, pos + 40),
                flags=attr_flags, name=attr_name,
            ))
            if not attr_name:
                record.data_flags = attr_flags
        pos += attr_len
    # A usable candidate needs a name, or be an extension record whose
    # base record carries the name.
    if not seen_filename and record.base_ref == 0:
        return None
    return record


def _source_size(fd: int) -> int:
    try:
        return os.fstat(fd).st_size or _block_size(fd)
    except OSError:
        return _block_size(fd)


def _block_size(fd: int) -> int:
    import array
    import fcntl

    buf = array.array("Q", [0])
    fcntl.ioctl(fd, 0x80081272, buf, True)  # BLKGETSIZE64
    return int(buf[0])


def _infer_cluster_size(segments: list[DataSegment], source_size: int) -> int | None:
    """Pick the old NTFS cluster size that fits the fragment map.

    The allocated-size field is clusters × cluster size, which pins
    it down in almost every case; 4096 (the NTFS default for a
    partition this size) wins ties.
    """
    total_clusters = sum(
        length for seg in segments for _lcn, length in seg.runs)
    allocated = max((seg.allocated_size for seg in segments), default=0)
    real = max((seg.real_size for seg in segments), default=0)
    best: tuple[int, int] | None = None
    for cluster in CLUSTER_CANDIDATES:
        if total_clusters * cluster < real:
            continue
        score = 0
        if allocated and total_clusters * cluster == allocated:
            score += 4
        if real and total_clusters * cluster - real < cluster:
            score += 2
        if all(lcn is None or (lcn + length) * cluster <= source_size
               for seg in segments for lcn, length in seg.runs):
            score += 2
        if cluster == 4096:
            score += 1
        if best is None or score > best[0]:
            best = (score, cluster)
    return best[1] if best else None


def _best_name(record: MftRecord) -> tuple[str, int] | None:
    if not record.names:
        return None
    # Win32 (1) / Win32&DOS (3) names over POSIX (0) over DOS 8.3 (2).
    order = {1: 0, 3: 0, 0: 1, 2: 2}
    name, parent, _ns = sorted(
        record.names, key=lambda n: (order.get(n[2], 3), -len(n[0])))[0]
    return name, parent


def scan_formatted_ntfs(
    source: str,
    progress=None,
    cancel_event: threading.Event | None = None,
) -> list[FoundFile]:
    """Scan raw ``source`` read-only for surviving old NTFS records."""
    fd = os.open(source, os.O_RDONLY)
    try:
        source_size = _source_size(fd)
        if source_size <= 0:
            raise FormattedScanError(f"Could not determine the size of {source}.")
        records: list[MftRecord] = []
        seen_offsets: set[int] = set()
        pos = 0
        tail = b""
        while pos < source_size:
            if cancel_event is not None and cancel_event.is_set():
                log.info("Formatted-partition scan cancelled at %d", pos)
                break
            chunk = os.pread(fd, min(CHUNK, source_size - pos), pos)
            if not chunk:
                break
            data = tail + chunk
            base = pos - len(tail)
            start = 0
            while True:
                idx = data.find(b"FILE", start)
                if idx < 0:
                    break
                start = idx + 4
                offset = base + idx
                if offset in seen_offsets or offset < 0:
                    continue
                # Need the whole record; if it straddles the chunk,
                # read it directly (records are at most 64 KiB).
                raw = data[idx:idx + 65536]
                if len(raw) < 1024:
                    raw = os.pread(fd, 65536, offset)
                record = parse_mft_record(raw, offset)
                if record is not None:
                    seen_offsets.add(offset)
                    records.append(record)
            tail = data[-OVERLAP:]
            pos += len(chunk)
            if progress is not None:
                progress(min(pos, source_size), source_size, len(records))
    finally:
        os.close(fd)
    return _records_to_found(records, source_size)


def _records_to_found(records: list[MftRecord], source_size: int) -> list[FoundFile]:
    # Merge extension records into their base record.
    bases: dict[int, MftRecord] = {}
    for record in records:
        if record.base_ref == 0 and record.record_number is not None:
            old = bases.get(record.record_number)
            if old is None or (record.sequence, record.mtime or 0) >= (
                    old.sequence, old.mtime or 0):
                bases[record.record_number] = record
    for record in records:
        if record.base_ref and record.base_ref in bases:
            base = bases[record.base_ref]
            base.segments.extend(record.segments)
            if base.resident is None and record.resident is not None:
                base.resident = record.resident
                base.resident_name = record.resident_name
    # Directory names for path reconstruction.
    dir_names: dict[int, tuple[str, int]] = {}
    for number, record in bases.items():
        if record.is_dir:
            best = _best_name(record)
            if best:
                dir_names[number] = best

    def folder_for(parent: int) -> str:
        parts: list[str] = []
        seen: set[int] = set()
        while parent in dir_names and parent not in seen and len(parts) < 32:
            seen.add(parent)
            name, parent = dir_names[parent]
            if name in (".", ".."):
                break
            parts.append(name)
        return "/".join(reversed(parts))

    found: list[FoundFile] = []
    used_paths: set[str] = set()
    for number, record in sorted(bases.items()):
        if record.is_dir:
            continue
        best = _best_name(record)
        if best is None:
            continue
        name, parent = best
        if name.startswith("$"):
            continue  # NTFS metadata ($MFT, $Bitmap, …)
        segments = [s for s in record.segments if not s.name] or record.segments
        meta: dict = {
            "kind": "ntfs-formatted",
            "record": number,
            "sequence": record.sequence,
            "record_offset": record.offset,
        }
        if segments:
            segments = sorted(segments, key=lambda s: s.start_vcn)
            real_size = max(s.real_size for s in segments)
            cluster = _infer_cluster_size(segments, source_size)
            if cluster is None:
                continue
            runs = [run for seg in segments for run in seg.runs]
            covered = sum(length for _l, length in runs) * cluster
            in_bounds = all(
                lcn is None or (lcn + length) * cluster <= source_size
                for lcn, length in runs)
            contiguous_vcn = all(
                segments[i + 1].start_vcn == segments[i].last_vcn + 1
                for i in range(len(segments) - 1))
            flags = record.data_flags
            if flags & (DATA_COMPRESSED | DATA_ENCRYPTED):
                confidence = "Low"
                why = ("NTFS-compressed/encrypted data — this version "
                       "cannot rebuild it; listed so you know it existed")
            elif in_bounds and contiguous_vcn and covered >= real_size:
                confidence = "High"
                why = (f"complete fragment map ({len(runs)} fragment(s)); "
                       "content may still have been overwritten after "
                       "formatting")
            elif in_bounds:
                confidence = "Medium"
                why = "fragment map has gaps; recovery may be partial"
            else:
                confidence = "Low"
                why = "some fragments point outside the partition"
            meta.update({
                "cluster_size": cluster,
                "runs": [[lcn, length] for lcn, length in runs],
                "flags": flags,
                "confidence": confidence,
            })
            size: int | None = real_size
        elif record.resident is not None:
            size = len(record.resident)
            confidence = "High"
            why = "small file stored inside its MFT record itself"
            meta.update({
                "resident_b64": base64.b64encode(record.resident).decode(),
                "confidence": confidence,
            })
        else:
            continue  # name only, no data stream survives
        folder = folder_for(parent)
        path = f"/Formatted NTFS/{folder + '/' if folder else ''}{name}"
        if path in used_paths:
            path = f"/Formatted NTFS/{folder + '/' if folder else ''}" \
                   f"{name} (record {number})"
        used_paths.add(path)
        notes = (f"Old NTFS record {number} found under the current "
                 f"filesystem. Confidence: {confidence} — {why}. "
                 "Recover to a different drive; never onto this partition.")
        found.append(FoundFile(
            path=path, name=name, inode=str(number), size=size,
            is_dir=False, deleted=not record.in_use,
            status="metadata found", notes=notes, mtime=record.mtime,
            recovery_meta=json.dumps(meta),
        ))
    found.sort(key=lambda f: (f.path.lower(), f.inode or ""))
    log.info("Formatted NTFS scan: %d candidate file(s)", len(found))
    return found


def confidence_of(found: FoundFile) -> str:
    if found.recovery_meta:
        try:
            return str(json.loads(found.recovery_meta).get("confidence", ""))
        except (ValueError, AttributeError):
            return ""
    return ""


def recover_formatted_ntfs(
    source: str, found: FoundFile, dest_root: str, cancel_event=None,
) -> FoundFile:
    """Rebuild one file by following its old NTFS fragment map."""
    errors = validate_destination(source, dest_root)
    if errors:
        raise FormattedScanError("; ".join(errors))
    try:
        meta = json.loads(found.recovery_meta or "{}")
    except ValueError as exc:
        raise FormattedScanError(f"Unreadable recovery metadata: {exc}") from exc
    if meta.get("kind") != "ntfs-formatted":
        raise FormattedScanError("This file has no NTFS fragment map.")
    if meta.get("flags", 0) & (DATA_COMPRESSED | DATA_ENCRYPTED):
        found.status = "failed"
        found.verified_bytes = None
        found.notes = ((found.notes or "")
                       + " NTFS-compressed/encrypted: not rebuilt by "
                         "this version, nothing written.").strip()
        return found
    from .quickscan import _safe_dest_path

    dest = _safe_dest_path(dest_root, found.path)
    found.recovered_path = str(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() or dest.is_symlink():
        raise FormattedScanError(
            f"Destination file already exists, not overwritten: {dest}")
    expected = found.size
    hasher = hashlib.sha256()
    written = 0
    fd = os.open(source, os.O_RDONLY)
    try:
        with open(dest, "wb") as out:
            def emit(data: bytes) -> None:
                nonlocal written
                if expected is not None:
                    data = data[:max(0, expected - written)]
                if data:
                    out.write(data)
                    hasher.update(data)
                    written += len(data)

            if "resident_b64" in meta:
                emit(base64.b64decode(meta["resident_b64"]))
            else:
                cluster = int(meta["cluster_size"])
                for lcn, length in meta["runs"]:
                    if cancel_event is not None and cancel_event.is_set():
                        out.close()
                        dest.unlink(missing_ok=True)
                        found.status = "failed"
                        found.verified_bytes = None
                        found.notes = ((found.notes or "")
                                       + " Cancelled by user.").strip()
                        return found
                    remaining = int(length) * cluster
                    if lcn is None:
                        while remaining > 0:
                            step = min(remaining, CHUNK)
                            emit(b"\x00" * step)
                            remaining -= step
                        continue
                    offset = int(lcn) * cluster
                    while remaining > 0:
                        step = min(remaining, CHUNK)
                        data = os.pread(fd, step, offset)
                        if not data:
                            break  # past end of source: partial
                        emit(data)
                        offset += len(data)
                        remaining -= len(data)
                        if expected is not None and written >= expected:
                            break
                    if expected is not None and written >= expected:
                        break
            fsync_stream(out)
    finally:
        os.close(fd)
    found.sha256 = hasher.hexdigest() if written else None
    return verify_recovered_file(found, dest, written, expected)


def recover_formatted_files(
    source: str, files: list[FoundFile], dest_root: str,
    progress=None, cancel_event=None,
) -> list[FoundFile]:
    results: list[FoundFile] = []
    for index, found in enumerate(files):
        if cancel_event is not None and cancel_event.is_set():
            break
        try:
            results.append(recover_formatted_ntfs(
                source, found, dest_root, cancel_event=cancel_event))
        except FormattedScanError as exc:
            found.status = "failed"
            found.verified_bytes = None
            found.notes = ((found.notes or "") + f" {exc}").strip()
            results.append(found)
        if progress is not None:
            progress(index + 1, len(files), found.name)
    return results
