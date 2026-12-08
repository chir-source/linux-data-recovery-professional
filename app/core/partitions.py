"""Partition tables and lost-partition detection.

Two read-only jobs:

1. Parse the partition table that is there (MBR, or GPT with backup
   fallback) and cross-check it with TSK ``mmls``.
2. Find partitions whose table is gone: scan the disk at sector
   boundaries for filesystem signatures (ext4, FAT, NTFS, exFAT) and
   size each candidate from that filesystem's own metadata.

Nothing in this module writes to the disk. Restoring a partition
table is a deliberate, explicitly confirmed user action, not part of
Phase 6 — this module only finds and reports.

Signature-scan false positives, and how they are handled (verified
2026-12-08 on real images):
- A FAT32 volume keeps a backup boot sector 6 sectors after the real
  one, and NTFS keeps one at the volume's last sector; both look
  exactly like a partition start. An ext4 volume keeps backup
  superblocks inside the volume, also with the magic.
- Rule: sort candidates by start sector and drop any candidate whose
  start falls inside an already-kept candidate's range. The real
  partition start always comes first, so its backups are dropped.
  A genuine second partition never starts inside another partition's
  claimed size on a well-formed disk.
"""

from __future__ import annotations

import struct
import subprocess
import uuid
import zlib
from dataclasses import dataclass, field

from .safe_reader import SafeReader

SECTOR = 512

# GPT type GUIDs (stored mixed-endian; use bytes_le).
GPT_TYPE_NAMES = {
    uuid.UUID("0FC63DAF-8483-4772-8E79-3D69D8477DE4"): "Linux filesystem",
    uuid.UUID("EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"): "Microsoft basic data",
    uuid.UUID("C12A7328-F81F-11D2-BA4B-00A0C93EC93B"): "EFI System",
    uuid.UUID("0657FD6D-A4AB-43C4-84E5-0933C84B4F4F"): "Linux swap",
    uuid.UUID("933AC7E1-2EB4-4F13-B844-0E14E2AEF915"): "Linux home",
}

MBR_TYPE_NAMES = {
    0x00: "Empty",
    0x01: "FAT12",
    0x04: "FAT16",
    0x05: "Extended",
    0x06: "FAT16",
    0x07: "NTFS / exFAT",
    0x0B: "FAT32 (CHS)",
    0x0C: "FAT32 (LBA)",
    0x0E: "FAT16 (LBA)",
    0x0F: "Extended (LBA)",
    0x82: "Linux swap",
    0x83: "Linux",
    0xEE: "GPT protective",
    0xEF: "EFI System",
}


@dataclass
class Partition:
    """One partition, from a table or from a signature scan."""
    index: int
    start_lba: int
    end_lba: int
    kind: str  # "gpt", "mbr", or "signature"
    fs_kind: str = ""  # "ext4", "fat32", "ntfs", "exfat", "" if unknown
    name: str = ""
    type_label: str = ""
    source: str = "table"  # "table" or "signature"
    notes: str = ""

    @property
    def size_bytes(self) -> int:
        return (self.end_lba - self.start_lba + 1) * SECTOR

    @property
    def size_sectors(self) -> int:
        return self.end_lba - self.start_lba + 1


class PartitionError(Exception):
    """The partition table cannot be read or is corrupt."""


# ------------------------------------------------------------------ MBR


def parse_mbr(data: bytes) -> list[Partition]:
    """Parse a 512-byte MBR sector. Raises PartitionError if the boot
    signature (0x55AA) is missing."""
    if len(data) < SECTOR or data[510:512] != b"\x55\xaa":
        raise PartitionError("No MBR boot signature (0x55AA) at sector 0")
    parts: list[Partition] = []
    for i in range(4):
        off = 446 + i * 16
        entry = data[off:off + 16]
        ptype = entry[4]
        first = struct.unpack_from("<I", entry, 8)[0]
        count = struct.unpack_from("<I", entry, 12)[0]
        if ptype == 0x00 or count == 0:
            continue
        parts.append(Partition(
            index=i + 1,
            start_lba=first,
            end_lba=first + count - 1,
            kind="mbr",
            fs_kind="",
            name="",
            type_label=MBR_TYPE_NAMES.get(ptype, f"Type 0x{ptype:02X}"),
            notes="Bootable" if entry[0] == 0x80 else "",
        ))
    return parts


def is_protective_mbr(data: bytes) -> bool:
    """True when sector 0 is a GPT protective MBR (type 0xEE entry)."""
    try:
        parts = parse_mbr(data)
    except PartitionError:
        return False
    return any(p.type_label == "GPT protective" for p in parts)


# ------------------------------------------------------------------ GPT


def _gpt_crc_ok(header: bytes) -> bool:
    if len(header) < 92 or header[0:8] != b"EFI PART":
        return False
    stored = struct.unpack_from("<I", header, 16)[0]
    size = struct.unpack_from("<I", header, 12)[0]
    if size < 92 or size > len(header):
        return False
    zeroed = bytearray(header[:size])
    struct.pack_into("<I", zeroed, 16, 0)
    return zlib.crc32(bytes(zeroed)) & 0xFFFFFFFF == stored


def _parse_gpt_entries(reader: SafeReader, entries_lba: int, count: int,
                       size: int, entries_crc: int) -> list[Partition] | None:
    if count <= 0 or size < 128 or count * size > 16 * 1024 * 1024:
        return None
    raw = reader.read_at(entries_lba * SECTOR, count * size)
    if len(raw) < count * size:
        return None
    if zlib.crc32(raw) & 0xFFFFFFFF != entries_crc:
        return None  # entries CRC mismatch — do not trust this table
    parts: list[Partition] = []
    for i in range(count):
        entry = raw[i * size:(i + 1) * size]
        type_guid = uuid.UUID(bytes_le=entry[0:16])
        if type_guid.int == 0:
            continue
        first = struct.unpack_from("<Q", entry, 32)[0]
        last = struct.unpack_from("<Q", entry, 40)[0]
        if first == 0 and last == 0:
            continue
        name_raw = entry[56:128]
        try:
            name = name_raw.decode("utf-16-le").split("\x00")[0]
        except UnicodeDecodeError:
            name = ""
        parts.append(Partition(
            index=i + 1,
            start_lba=first,
            end_lba=last,
            kind="gpt",
            fs_kind="",
            name=name,
            type_label=GPT_TYPE_NAMES.get(type_guid, str(type_guid)),
        ))
    return parts


def parse_gpt(source: str) -> tuple[list[Partition], str]:
    """Parse the GPT on ``source``. Returns (partitions, which_table).

    ``which_table`` is "primary", "backup" (primary corrupt, backup
    used), or "" when no usable GPT exists. Raises PartitionError only
    when the disk cannot be read at all.
    """
    with SafeReader(source).open() as reader:
        total_sectors = reader.size // SECTOR
        if total_sectors < 2:
            return [], ""
        header = reader.read_at(SECTOR, SECTOR)
        if _gpt_crc_ok(header):
            entries_lba = struct.unpack_from("<Q", header, 72)[0]
            count = struct.unpack_from("<I", header, 80)[0]
            size = struct.unpack_from("<I", header, 84)[0]
            entries_crc = struct.unpack_from("<I", header, 88)[0]
            parts = _parse_gpt_entries(reader, entries_lba, count, size, entries_crc)
            if parts is not None:
                return parts, "primary"
        # Primary corrupt or missing — try the backup header (last LBA).
        backup = reader.read_at((total_sectors - 1) * SECTOR, SECTOR)
        if _gpt_crc_ok(backup):
            entries_lba = struct.unpack_from("<Q", backup, 72)[0]
            count = struct.unpack_from("<I", backup, 80)[0]
            size = struct.unpack_from("<I", backup, 84)[0]
            entries_crc = struct.unpack_from("<I", backup, 88)[0]
            parts = _parse_gpt_entries(reader, entries_lba, count, size, entries_crc)
            if parts is not None:
                return parts, "backup"
        return [], ""


def detect_table(source: str) -> tuple[str, list[Partition], str]:
    """Detect the partition table: ("gpt"|"mbr"|"none", partitions, detail).

    ``detail`` names which GPT copy was used, or why no table was found.
    """
    with SafeReader(source).open() as reader:
        sector0 = reader.read_at(0, SECTOR)
    if len(sector0) < SECTOR:
        return "none", [], "Disk is empty or unreadable"
    if is_protective_mbr(sector0):
        parts, which = parse_gpt(source)
        if parts:
            return "gpt", parts, f"GPT ({which} header)"
        return "none", [], "Protective MBR present but no usable GPT header"
    try:
        parts = parse_mbr(sector0)
    except PartitionError:
        return "none", [], "No MBR signature and no GPT"
    if not parts:
        return "none", [], "MBR signature present but no partitions defined"
    return "mbr", parts, "MBR"


# ------------------------------------------------------------------ mmls


def run_mmls(source: str) -> list[Partition]:
    """Cross-check with TSK ``mmls``. Returns its partitions (or an
    empty list when mmls is missing or fails — the own parser is the
    authority, mmls is only agreement)."""
    import shutil

    mmls = shutil.which("mmls")
    if mmls is None:
        return []
    try:
        proc = subprocess.run([mmls, source], capture_output=True,
                              text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return []
    parts: list[Partition] = []
    for line in proc.stdout.splitlines():
        fields = line.split()
        if len(fields) < 6 or not fields[0].rstrip(":").isdigit():
            continue
        try:
            start = int(fields[2])
            end = int(fields[3])
        except ValueError:
            continue
        desc = " ".join(fields[5:])
        if desc in ("Meta", "Unallocated", "Safety Table", "GPT Header",
                    "Partition Table", "Primary Table (#0)"):
            continue
        parts.append(Partition(
            index=int(fields[0].rstrip(":")),
            start_lba=start,
            end_lba=end,
            kind="mmls",
            name=desc,
            type_label=desc,
            source="mmls",
        ))
    return parts


# ------------------------------------------------------------------ signatures


def _ext4_size(data: bytes) -> int | None:
    """Filesystem size in bytes from an ext superblock at ``data``'s
    start+1024, or None when it is not a plausible ext superblock."""
    if len(data) < 1082 or data[1080:1082] != b"\x53\xef":
        return None
    blocks_count = struct.unpack_from("<I", data, 1024 + 4)[0]
    log_block_size = struct.unpack_from("<I", data, 1024 + 24)[0]
    inodes_count = struct.unpack_from("<I", data, 1024 + 0)[0]
    if blocks_count == 0 or inodes_count == 0 or log_block_size > 6:
        return None
    return blocks_count * (1024 << log_block_size)


def _ntfs_size(data: bytes) -> int | None:
    if len(data) < 512 or data[3:11] != b"NTFS    ":
        return None
    bps = struct.unpack_from("<H", data, 11)[0]
    spc = data[13]
    total = struct.unpack_from("<Q", data, 40)[0]
    if bps not in (256, 512, 1024, 2048, 4096) or spc == 0 or total == 0:
        return None
    if data[510:512] != b"\x55\xaa":
        return None
    return total * bps


def _fat_size(data: bytes) -> tuple[str, int] | None:
    if len(data) < 512 or data[510:512] != b"\x55\xaa":
        return None
    bps = struct.unpack_from("<H", data, 11)[0]
    if bps not in (512, 1024, 2048, 4096):
        return None
    total16 = struct.unpack_from("<H", data, 19)[0]
    total32 = struct.unpack_from("<I", data, 32)[0]
    total = total32 or total16
    if total == 0:
        return None
    if data[82:90] == b"FAT32   ":
        return "fat32", total * bps
    if data[54:62] in (b"FAT12   ", b"FAT16   "):
        kind = "fat12" if data[54:60] == b"FAT12 " else "fat16"
        return kind, total * bps
    return None


def _exfat_size(data: bytes) -> int | None:
    if len(data) < 512 or data[3:11] != b"EXFAT   ":
        return None
    volume_length = struct.unpack_from("<Q", data, 72)[0]  # sectors
    bps_shift = data[108]
    if volume_length == 0 or bps_shift < 9 or bps_shift > 12:
        return None
    return volume_length * (1 << bps_shift)


def scan_signatures(source: str, chunk_sectors: int = 2048,
                    progress=None) -> list[Partition]:
    """Scan ``source`` sector by sector for filesystem signatures.

    Returns candidate partitions, deduplicated (earliest start wins
    when ranges overlap — see module docstring). ``progress`` is an
    optional callback(bytes_scanned, total_bytes).
    """
    found: list[Partition] = []
    with SafeReader(source).open() as reader:
        total = reader.size
        scanned = 0
        while scanned < total:
            want = min(chunk_sectors * SECTOR, total - scanned)
            chunk = reader.read_at(scanned, want)
            if not chunk:
                break
            for off in range(0, len(chunk) - 512 + 1, SECTOR):
                sector = chunk[off:off + 512]
                base = scanned + off
                kind: str | None = None
                size: int | None = None
                # ext4 needs a 1082-byte window past the sector start;
                # near a chunk edge, top it up with one small read.
                window = chunk[off:off + 2048]
                if len(window) < 1082:
                    window += reader.read_at(
                        scanned + len(chunk), 1082 - len(window))
                size = _ext4_size(window)
                if size is not None:
                    kind = "ext4"
                if kind is None:
                    size = _ntfs_size(sector)
                    if size is not None:
                        kind = "ntfs"
                if kind is None:
                    fat = _fat_size(sector)
                    if fat is not None:
                        kind, size = fat
                if kind is None:
                    size = _exfat_size(sector)
                    if size is not None:
                        kind = "exfat"
                if kind is not None and size:
                    start_lba = base // SECTOR
                    end_lba = start_lba + size // SECTOR - 1
                    if end_lba * SECTOR < total:
                        found.append(Partition(
                            index=len(found) + 1,
                            start_lba=start_lba,
                            end_lba=end_lba,
                            kind="signature",
                            fs_kind=kind,
                            type_label=f"{kind} (signature)",
                            source="signature",
                            notes="Found by filesystem signature; partition "
                                  "table is missing or does not list it.",
                        ))
            scanned += len(chunk)
            if progress is not None:
                progress(scanned, total)
    # Deduplicate: earliest start wins when ranges overlap (backup boot
    # sectors / backup superblocks live inside the real partition).
    # NTFS also keeps a backup boot sector at the first sector *after*
    # the volume, so a candidate of the same kind and size starting
    # exactly at a kept partition's end is dropped as that backup.
    found.sort(key=lambda p: p.start_lba)
    kept: list[Partition] = []
    for cand in found:
        duplicate = False
        for k in kept:
            if cand.start_lba <= k.end_lba:
                duplicate = True
                break
            if (cand.start_lba == k.end_lba + 1
                    and cand.fs_kind == k.fs_kind
                    and cand.size_sectors == k.size_sectors):
                duplicate = True
                break
        if duplicate:
            continue
        kept.append(cand)
    for i, p in enumerate(kept, 1):
        p.index = i
    return kept
