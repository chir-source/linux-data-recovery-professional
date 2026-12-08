"""Disk imaging (Phase 8): create a read-only forensic-style image of
a device or partition, with a bad-sector map and SHA-256.

Two methods:
- Built-in imager (``create_image``): chunked read through SafeReader.
  A chunk that fails to read is retried sector by sector (512 B); good
  sectors are kept, bad sectors are written as zeros and recorded in
  the bad-sector map. The image is always the full size of the source,
  so offsets in the image match offsets on the source.
- ddrescue (``create_image_ddrescue``): the standard tool for damaged
  media. It retries bad areas itself and writes a mapfile; the app
  parses that mapfile for the bad-sector report. Requires ddrescue
  (gddrescue) to be installed.

``verify_image`` re-reads source and image and compares them chunk by
chunk. A source sector that cannot be read is expected to be zeros in
the image (the imager zero-filled it); that counts as verified, not as
a mismatch — the report says so.

Safety: the source is opened read-only (SafeReader). The destination
must not be on the source device (``validate_destination``) and must
not already exist (the page asks before overwriting; the core refuses).
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .logging_config import get_logger
from .safe_reader import SafeReader, validate_destination

log = get_logger(__name__)

SECTOR_SIZE = 512
CHUNK_SIZE = 1024 * 1024  # 1 MiB


class ImagingError(Exception):
    """Imaging failed (not a bad sector — those are recorded, not fatal)."""


@dataclass
class BadRange:
    offset: int
    length: int

    def __str__(self) -> str:
        return f"offset {self.offset} ({self.length} bytes)"


@dataclass
class ImageResult:
    dest_path: str
    bytes_written: int
    bytes_total: int
    bad_ranges: list[BadRange] = field(default_factory=list)
    sha256: str = ""
    method: str = "imager"
    duration_s: float = 0.0

    @property
    def bad_bytes(self) -> int:
        return sum(r.length for r in self.bad_ranges)

    @property
    def complete(self) -> bool:
        return self.bytes_written == self.bytes_total


@dataclass
class VerifyResult:
    match: bool
    source_sha256: str
    image_sha256: str
    mismatches: list[BadRange] = field(default_factory=list)
    bad_areas_verified: int = 0  # bytes the source could not read that are zeros in the image


def _merge_ranges(ranges: list[BadRange]) -> list[BadRange]:
    """Merge adjacent/overlapping bad ranges, sorted by offset."""
    merged: list[BadRange] = []
    for r in sorted(ranges, key=lambda x: x.offset):
        if merged and r.offset <= merged[-1].offset + merged[-1].length:
            last = merged[-1]
            end = max(last.offset + last.length, r.offset + r.length)
            last.length = end - last.offset
        else:
            merged.append(BadRange(r.offset, r.length))
    return merged


def create_image(
    source: str,
    dest: str,
    chunk_size: int = CHUNK_SIZE,
    progress: object = None,
    cancel: threading.Event | None = None,
) -> ImageResult:
    """Image ``source`` to ``dest`` with the built-in imager.

    ``progress`` is called as ``progress(bytes_written, bytes_total)``.
    ``cancel`` (a threading.Event) stops the imaging cleanly; the
    partial image is left on disk and the result reports it.
    """
    dest_path = Path(dest)
    if dest_path.exists():
        raise ImagingError(f"Destination already exists: {dest}")
    errors = validate_destination(source, str(dest_path.parent))
    if errors:
        raise ImagingError("; ".join(errors))
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    started = time.time()
    bad: list[BadRange] = []
    hasher = hashlib.sha256()
    written = 0
    total = 0
    with SafeReader(source).open() as reader:
        total = reader.size
        with open(dest_path, "wb") as out:
            offset = 0
            while offset < total:
                if cancel is not None and cancel.is_set():
                    log.info("Imaging cancelled at %d/%d bytes", offset, total)
                    break
                want = min(chunk_size, total - offset)
                try:
                    data = reader.read_at(offset, want)
                except OSError:
                    data = None
                if data is None or len(data) < want:
                    # Retry sector by sector; keep the good sectors.
                    data = bytearray()
                    for sector_off in range(offset, offset + want, SECTOR_SIZE):
                        sector_len = min(SECTOR_SIZE, offset + want - sector_off)
                        try:
                            sector = reader.read_at(sector_off, sector_len)
                        except OSError:
                            sector = b""
                        if len(sector) < sector_len:
                            bad.append(BadRange(sector_off, sector_len))
                            sector = bytes(sector_len)
                        data += sector
                    data = bytes(data)
                out.write(data)
                hasher.update(data)
                written += len(data)
                offset += len(data)
                if progress is not None:
                    progress(written, total)
    result = ImageResult(
        dest_path=str(dest_path), bytes_written=written, bytes_total=total,
        bad_ranges=_merge_ranges(bad), sha256=hasher.hexdigest(),
        method="imager", duration_s=time.time() - started,
    )
    log.info("Imaged %s -> %s (%d bytes, %d bad, sha256 %s)",
             source, dest, written, result.bad_bytes, result.sha256[:12])
    return result


def _parse_ddrescue_progress(line: str) -> int | None:
    """Rescued bytes from a ddrescue status line
    ('rescued:  12345 kB,  errsize: ...'), or None. The total size is
    known by the caller, not by this line."""
    match = re.search(r"rescued:\s+([\d.]+)\s*([kMGT]?B)", line)
    if not match:
        return None
    value, unit = float(match.group(1)), match.group(2)
    mult = {"B": 1, "kB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3, "TB": 1000 ** 4}
    return int(value * mult.get(unit, 1))


def _parse_ddrescue_mapfile(mapfile: str) -> list[BadRange]:
    """Bad ranges from a ddrescue mapfile: lines 'offset size status'
    where status is '-' (bad sector), '?' (non-tried), '*' (non-trimmed)
    or '/' (non-scraped). '+' (finished) is good."""
    bad: list[BadRange] = []
    try:
        text = Path(mapfile).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return bad
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 3:
            continue
        try:
            offset, size = int(parts[0], 0), int(parts[1], 0)
        except ValueError:
            continue
        if parts[2] in ("-", "?", "*", "/"):
            bad.append(BadRange(offset, size))
    return _merge_ranges(bad)


def create_image_ddrescue(
    source: str,
    dest: str,
    retries: int = 3,
    progress: object = None,
    cancel: threading.Event | None = None,
) -> ImageResult:
    """Image ``source`` to ``dest`` with GNU ddrescue (best for damaged
    media). Writes ``dest`` and a mapfile ``dest + ".map"``."""
    ddrescue = shutil.which("ddrescue")
    if ddrescue is None:
        raise ImagingError("ddrescue is not installed (package gddrescue).")
    dest_path = Path(dest)
    if dest_path.exists():
        raise ImagingError(f"Destination already exists: {dest}")
    errors = validate_destination(source, str(dest_path.parent))
    if errors:
        raise ImagingError("; ".join(errors))
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    mapfile = str(dest_path) + ".map"

    with SafeReader(source).open() as reader:
        total = reader.size
    started = time.time()
    cmd = [ddrescue, "-d", "-f", f"-r{retries}", "--force",
           source, str(dest_path), mapfile]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                break
            rescued = _parse_ddrescue_progress(line)
            if rescued is not None and progress is not None:
                progress(rescued, total)
    finally:
        proc.wait()
    if proc.returncode not in (0, 1) and not (cancel and cancel.is_set()):
        # ddrescue exits 1 when some areas could not be read — that is
        # a completed run with bad areas, not a failure.
        raise ImagingError(f"ddrescue exited with code {proc.returncode}.")
    hasher = hashlib.sha256()
    written = 0
    with open(dest_path, "rb") as f:
        while True:
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
            written += len(chunk)
    result = ImageResult(
        dest_path=str(dest_path), bytes_written=written, bytes_total=total,
        bad_ranges=_parse_ddrescue_mapfile(mapfile),
        sha256=hasher.hexdigest(), method="ddrescue",
        duration_s=time.time() - started,
    )
    log.info("ddrescue imaged %s -> %s (%d bytes, %d bad, sha256 %s)",
             source, dest, written, result.bad_bytes, result.sha256[:12])
    return result


def verify_image(
    source: str,
    image_path: str,
    chunk_size: int = CHUNK_SIZE,
    progress: object = None,
    cancel: threading.Event | None = None,
) -> VerifyResult:
    """Compare ``source`` and ``image_path`` chunk by chunk.

    A source chunk that cannot be read is verified when the matching
    image chunk is all zeros (the imager zero-filled it); it is a
    mismatch only when the image holds other bytes there."""
    source_hasher = hashlib.sha256()
    image_hasher = hashlib.sha256()
    mismatches: list[BadRange] = []
    bad_verified = 0
    with SafeReader(source).open() as src, open(image_path, "rb") as img:
        total = src.size
        offset = 0
        while offset < total:
            if cancel is not None and cancel.is_set():
                break
            want = min(chunk_size, total - offset)
            img_data = img.read(want)
            try:
                src_data = src.read_at(offset, want)
            except OSError:
                src_data = None
            if src_data is None:
                # The chunk failed as a whole, but usually only one
                # sector is bad: compare sector by sector so good
                # sectors still verify and only the bad ones are
                # checked for zeros.
                for sector_off in range(0, want, SECTOR_SIZE):
                    sector_len = min(SECTOR_SIZE, want - sector_off)
                    img_sector = img_data[sector_off:sector_off + sector_len]
                    try:
                        src_sector = src.read_at(offset + sector_off, sector_len)
                    except OSError:
                        src_sector = None
                    if src_sector is None:
                        # Source unreadable: the image must be zeros.
                        # Hash zeros for the source too, so the two
                        # hashes agree when the image is exactly what
                        # the imager wrote.
                        source_hasher.update(bytes(sector_len))
                        if img_sector == bytes(sector_len):
                            bad_verified += sector_len
                        else:
                            mismatches.append(
                                BadRange(offset + sector_off, sector_len))
                    else:
                        source_hasher.update(src_sector)
                        if src_sector != img_sector:
                            mismatches.append(
                                BadRange(offset + sector_off, sector_len))
                    image_hasher.update(img_sector)
                offset += want
                continue
            source_hasher.update(src_data)
            image_hasher.update(img_data)
            if src_data != img_data:
                mismatches.append(BadRange(offset, len(src_data)))
            offset += len(src_data)
            if progress is not None:
                progress(offset, total)
    return VerifyResult(
        match=not mismatches,
        source_sha256=source_hasher.hexdigest(),
        image_sha256=image_hasher.hexdigest(),
        mismatches=_merge_ranges(mismatches),
        bad_areas_verified=bad_verified,
    )
