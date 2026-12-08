"""Filesystem identification from boot sectors / superblocks.

Pure parsing — no external tools, no writes, no mounts. The parser reads
the first bytes of a source (via SafeReader) and identifies FAT12/16/32,
exFAT, NTFS and ext2/3/4 from their on-disk signatures, following the
standard layout of each format's boot sector / superblock.

``blkid`` is used only as a cross-check (see ``blkid_type``); our own
parser is the primary identification, so the result is testable on
synthetic headers and does not depend on blkid's database.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
from dataclasses import dataclass, field

from .logging_config import get_logger
from .safe_reader import SafeReader

log = get_logger(__name__)

EXT_MAGIC = 0xEF53
# ext superblock feature flags (incompat)
# The journal flag lives in s_feature_compat (superblock offset 92),
# not in s_feature_incompat: incompat 0x0004 is RECOVER (the journal
# needs replaying), which is only set on a dirty volume. A clean ext3
# has compat 0x0004 and incompat 0x0002 (filetype) only — reading the
# journal from incompat mislabels clean ext3 as ext2. (Found by the
# Phase 8 fsinfo test, 2026-12-08.)
EXT_COMPAT_HAS_JOURNAL = 0x0004
EXT_INCOMPAT_EXTENTS = 0x0040


@dataclass
class FilesystemInfo:
    kind: str  # fat12, fat16, fat32, exfat, ntfs, ext2, ext3, ext4, unknown
    label: str | None = None
    sector_size: int | None = None
    cluster_size: int | None = None
    total_size: int | None = None
    details: dict = field(default_factory=dict)

    @property
    def is_known(self) -> bool:
        return self.kind != "unknown"

    @property
    def display_name(self) -> str:
        names = {
            "fat12": "FAT12", "fat16": "FAT16", "fat32": "FAT32",
            "exfat": "exFAT", "ntfs": "NTFS",
            "ext2": "ext2", "ext3": "ext3", "ext4": "ext4",
        }
        return names.get(self.kind, "Unknown / no filesystem")


def _u16(data: bytes, off: int) -> int:
    return struct.unpack_from("<H", data, off)[0]


def _u32(data: bytes, off: int) -> int:
    return struct.unpack_from("<I", data, off)[0]


def _u64(data: bytes, off: int) -> int:
    return struct.unpack_from("<Q", data, off)[0]


def _parse_fat(data: bytes) -> FilesystemInfo | None:
    """FAT12/16/32 from the BIOS Parameter Block. Returns None if not FAT."""
    if len(data) < 512:
        return None
    bytes_per_sector = _u16(data, 11)
    if bytes_per_sector not in (512, 1024, 2048, 4096):
        return None
    sectors_per_cluster = data[13]
    if sectors_per_cluster == 0 or (sectors_per_cluster & (sectors_per_cluster - 1)) != 0:
        return None
    reserved = _u16(data, 14)
    fats = data[16]
    if fats == 0 or reserved == 0:
        return None
    root_entries = _u16(data, 17)
    total16 = _u16(data, 19)
    total32 = _u32(data, 32)
    total_sectors = total16 or total32
    fat_size16 = _u16(data, 22)
    fat_size32 = _u32(data, 36)
    fat_size = fat_size16 or fat_size32
    if total_sectors == 0 or fat_size == 0:
        return None
    # Cluster count decides the FAT type (the standard algorithm).
    root_sectors = ((root_entries * 32) + (bytes_per_sector - 1)) // bytes_per_sector
    data_sectors = total_sectors - (reserved + fats * fat_size + root_sectors)
    clusters = data_sectors // sectors_per_cluster
    if clusters < 4085:
        kind = "fat12"
    elif clusters < 65525:
        kind = "fat16"
    else:
        kind = "fat32"
    # The type string at offset 82 (FAT12/16) or 82 (FAT32) confirms it.
    type_string = data[82:90].decode("ascii", "replace").strip()
    if type_string in ("FAT12", "FAT16", "FAT32"):
        kind = type_string.lower()
    label = None
    if kind == "fat32":
        label = data[71:82].decode("ascii", "replace").strip() or None
    else:
        label = data[43:54].decode("ascii", "replace").strip() or None
    return FilesystemInfo(
        kind=kind,
        label=label,
        sector_size=bytes_per_sector,
        cluster_size=bytes_per_sector * sectors_per_cluster,
        total_size=total_sectors * bytes_per_sector,
        details={"clusters": clusters, "sectors_per_cluster": sectors_per_cluster},
    )


def _parse_exfat(data: bytes) -> FilesystemInfo | None:
    if len(data) < 512 or data[3:11] != b"EXFAT   ":
        return None
    sector_shift = data[108]
    cluster_shift = data[109]
    if sector_shift < 9 or sector_shift > 12 or cluster_shift > 25:
        return None
    sector_size = 1 << sector_shift
    cluster_size = sector_size << cluster_shift
    total_sectors = _u64(data, 72)
    label = None
    return FilesystemInfo(
        kind="exfat",
        label=label,
        sector_size=sector_size,
        cluster_size=cluster_size,
        total_size=total_sectors * sector_size if total_sectors else None,
        details={"sector_shift": sector_shift, "cluster_shift": cluster_shift},
    )


def _parse_ntfs(data: bytes) -> FilesystemInfo | None:
    if len(data) < 512 or data[3:11] != b"NTFS    ":
        return None
    bytes_per_sector = _u16(data, 11)
    sectors_per_cluster = data[13]
    if bytes_per_sector == 0 or sectors_per_cluster == 0:
        return None
    total_sectors = _u64(data, 40)
    mft_lcn = _u64(data, 48)
    return FilesystemInfo(
        kind="ntfs",
        sector_size=bytes_per_sector,
        cluster_size=bytes_per_sector * sectors_per_cluster,
        total_size=total_sectors * bytes_per_sector if total_sectors else None,
        details={"mft_lcn": mft_lcn, "total_sectors": total_sectors},
    )


def _parse_ext(data: bytes) -> FilesystemInfo | None:
    """ext2/3/4: superblock lives at byte offset 1024."""
    if len(data) < 1024 + 1024:
        return None
    sb = data[1024:]
    if _u16(sb, 56) != EXT_MAGIC:
        return None
    blocks_count = _u32(sb, 4)
    log_block_size = _u32(sb, 24)
    block_size = 1024 << log_block_size
    # s_feature_compat is at superblock offset 0x5C (92);
    # s_feature_incompat is at superblock offset 0x60 (96).
    compat = _u32(sb, 92)
    incompat = _u32(sb, 96)
    has_journal = bool(compat & EXT_COMPAT_HAS_JOURNAL)
    has_extents = bool(incompat & EXT_INCOMPAT_EXTENTS)
    if has_extents:
        kind = "ext4"
    elif has_journal:
        kind = "ext3"
    else:
        kind = "ext2"
    label = sb[120:136].split(b"\x00")[0].decode("utf-8", "replace") or None
    return FilesystemInfo(
        kind=kind,
        label=label,
        sector_size=None,
        cluster_size=block_size,
        total_size=blocks_count * block_size,
        details={
            "block_size": block_size,
            "blocks_count": blocks_count,
            "has_journal": has_journal,
            "has_extents": has_extents,
        },
    )


def identify_from_bytes(header: bytes) -> FilesystemInfo:
    """Identify a filesystem from the first bytes of a source.

    ``header`` should be at least 2048 bytes (ext needs the superblock
    at offset 1024). Shorter input can still identify FAT/exFAT/NTFS.
    """
    for parser in (_parse_exfat, _parse_ntfs, _parse_fat, _parse_ext):
        try:
            result = parser(header)
        except (struct.error, IndexError):
            result = None
        if result is not None:
            return result
    has_mbr_sig = len(header) >= 512 and header[510:512] == b"\x55\xaa"
    return FilesystemInfo(
        kind="unknown",
        details={"mbr_signature": has_mbr_sig},
    )


def identify_source(path: str, **reader_kwargs) -> FilesystemInfo:
    """Identify the filesystem on a device or image file (read-only)."""
    with SafeReader(path, **reader_kwargs) as reader:
        header = reader.read_at(0, 4096)
    return identify_from_bytes(header)


def blkid_type(path: str) -> str | None:
    """Cross-check via blkid (None if blkid is missing or finds nothing)."""
    blkid = shutil.which("blkid")
    if blkid is None:
        return None
    try:
        result = subprocess.run(
            [blkid, "-p", "-o", "value", "-s", "TYPE", path],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    return value or None
