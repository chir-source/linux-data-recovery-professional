"""Filesystem metadata viewer (Phase 8).

Read-only: parse the on-disk metadata of the filesystem on a source
(superblock / boot sector / BPB) and return it as display rows. This
is the "what is this filesystem, exactly?" view — it never writes
anything and never repairs anything.
"""

from __future__ import annotations

import struct

from .filesystems import blkid_type, identify_source
from .logging_config import get_logger
from .safe_reader import SafeReader

log = get_logger(__name__)

EXT4_FEATURE_COMPAT = {
    0x0001: "dir prealloc",
    0x0002: "imagic inodes",
    0x0004: "has journal",
    0x0008: "ext attributes",
    0x0010: "resize inode",
    0x0020: "dir index",
}
EXT4_FEATURE_INCOMPAT = {
    0x0001: "compression",
    0x0002: "filetype",
    0x0004: "needs recovery",
    0x0008: "journal device",
    0x0010: "meta block groups",
    0x0040: "extents",
    0x0080: "64-bit",
    0x0100: "MMP",
    0x0200: "flex block groups",
    0x0400: "EA in inode",
    0x1000: "dir data",
}


def describe_filesystem(source: str) -> list[tuple[str, str]]:
    """Return [(label, value), ...] rows describing the filesystem."""
    info = identify_source(source)
    rows: list[tuple[str, str]] = [
        ("Filesystem", info.display_name),
        ("Label", info.label or "—"),
        ("Total size", f"{info.total_size} bytes" if info.total_size else "—"),
        ("blkid", blkid_type(source) or "—"),
    ]
    try:
        with SafeReader(source).open() as reader:
            header = reader.read_at(0, 4096)
    except Exception as exc:
        rows.append(("Metadata", f"could not be read: {exc}"))
        return rows
    kind = info.kind
    try:
        if kind.startswith("ext"):
            rows += _ext_rows(header)
        elif kind.startswith("fat"):
            rows += _fat_rows(header)
        elif kind == "exfat":
            rows += _exfat_rows(header)
        elif kind == "ntfs":
            rows += _ntfs_rows(header)
        else:
            rows.append(("Metadata", "Unknown filesystem — no metadata parser."))
    except (struct.error, IndexError, ValueError) as exc:
        rows.append(("Metadata", f"could not be parsed: {exc}"))
    return rows


def _ext_rows(header: bytes) -> list[tuple[str, str]]:
    sb = header[1024:]
    blocks_count = struct.unpack_from("<I", sb, 4)[0]
    blocks_high = struct.unpack_from("<I", sb, 336)[0]
    blocks_count |= blocks_high << 32
    free_blocks = struct.unpack_from("<I", sb, 12)[0]
    free_inodes = struct.unpack_from("<I", sb, 16)[0]
    inodes_count = struct.unpack_from("<I", sb, 0)[0]
    log_block_size = struct.unpack_from("<I", sb, 24)[0]
    block_size = 1024 << log_block_size
    blocks_per_group = struct.unpack_from("<I", sb, 32)[0]
    inodes_per_group = struct.unpack_from("<I", sb, 40)[0]
    inode_size = struct.unpack_from("<H", sb, 88)[0] or 128
    journal_inum = struct.unpack_from("<I", sb, 224)[0]
    feature_compat = struct.unpack_from("<I", sb, 92)[0]
    feature_incompat = struct.unpack_from("<I", sb, 96)[0]
    compat_features = [name for bit, name in EXT4_FEATURE_COMPAT.items()
                       if feature_compat & bit]
    incompat_features = [name for bit, name in EXT4_FEATURE_INCOMPAT.items()
                         if feature_incompat & bit]
    has_journal = bool(feature_compat & 0x0004) or journal_inum != 0
    return [
        ("Block size", f"{block_size} bytes"),
        ("Blocks", f"{blocks_count} ({free_blocks} free)"),
        ("Inodes", f"{inodes_count} ({free_inodes} free)"),
        ("Blocks per group", str(blocks_per_group)),
        ("Inodes per group", str(inodes_per_group)),
        ("Inode size", f"{inode_size} bytes"),
        ("Journal", f"yes (inode {journal_inum})" if has_journal else "no"),
        ("Compat features", ", ".join(compat_features) if compat_features else "none"),
        ("Incompat features", ", ".join(incompat_features) if incompat_features else "none"),
    ]


def _fat_rows(header: bytes) -> list[tuple[str, str]]:
    bytes_per_sector = struct.unpack_from("<H", header, 11)[0]
    sectors_per_cluster = header[13]
    reserved = struct.unpack_from("<H", header, 14)[0]
    fat_count = header[16]
    total_sectors = struct.unpack_from("<H", header, 19)[0] or struct.unpack_from("<I", header, 32)[0]
    fat_size = struct.unpack_from("<H", header, 22)[0] or struct.unpack_from("<I", header, 36)[0]
    label = header[43:54].decode("ascii", errors="replace").strip()
    if len(header) > 82:
        label32 = header[71:82].decode("ascii", errors="replace").strip()
        if label32:
            label = label32
    return [
        ("Bytes per sector", str(bytes_per_sector)),
        ("Sectors per cluster", str(sectors_per_cluster)),
        ("Cluster size", f"{bytes_per_sector * sectors_per_cluster} bytes"),
        ("Reserved sectors", str(reserved)),
        ("FAT copies", str(fat_count)),
        ("FAT size", f"{fat_size} sectors"),
        ("Total sectors", str(total_sectors)),
        ("Volume label", label or "—"),
    ]


def _exfat_rows(header: bytes) -> list[tuple[str, str]]:
    bytes_per_sector = 1 << header[108]
    sectors_per_cluster = 1 << header[109]
    volume_length = struct.unpack_from("<Q", header, 72)[0]
    fat_offset = struct.unpack_from("<I", header, 80)[0]
    fat_length = struct.unpack_from("<I", header, 84)[0]
    heap_offset = struct.unpack_from("<I", header, 88)[0]
    cluster_count = struct.unpack_from("<I", header, 92)[0]
    root_cluster = struct.unpack_from("<I", header, 96)[0]
    serial = struct.unpack_from("<I", header, 100)[0]
    return [
        ("Bytes per sector", str(bytes_per_sector)),
        ("Sectors per cluster", str(sectors_per_cluster)),
        ("Cluster size", f"{bytes_per_sector * sectors_per_cluster} bytes"),
        ("Volume length", f"{volume_length} sectors"),
        ("FAT offset", f"{fat_offset} sectors"),
        ("FAT length", f"{fat_length} sectors"),
        ("Cluster heap offset", f"{heap_offset} sectors"),
        ("Clusters", str(cluster_count)),
        ("Root directory cluster", str(root_cluster)),
        ("Volume serial", f"{serial:08X}"),
    ]


def _ntfs_rows(header: bytes) -> list[tuple[str, str]]:
    bytes_per_sector = struct.unpack_from("<H", header, 11)[0]
    sectors_per_cluster = header[13]
    total_sectors = struct.unpack_from("<Q", header, 40)[0]
    mft_lcn = struct.unpack_from("<Q", header, 48)[0]
    mftmirr_lcn = struct.unpack_from("<Q", header, 56)[0]
    clusters_per_mft_record = struct.unpack_from("<b", header, 64)[0]
    if clusters_per_mft_record < 0:
        mft_record_size = 1 << -clusters_per_mft_record
    else:
        mft_record_size = clusters_per_mft_record * bytes_per_sector * sectors_per_cluster
    serial = struct.unpack_from("<Q", header, 72)[0]
    return [
        ("Bytes per sector", str(bytes_per_sector)),
        ("Sectors per cluster", str(sectors_per_cluster)),
        ("Cluster size", f"{bytes_per_sector * sectors_per_cluster} bytes"),
        ("Total sectors", str(total_sectors)),
        ("MFT start (LCN)", str(mft_lcn)),
        ("MFT mirror (LCN)", str(mftmirr_lcn)),
        ("MFT record size", f"{mft_record_size} bytes"),
        ("Volume serial", f"{serial:016X}"),
    ]
