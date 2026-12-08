"""Phase 3 tests: filesystem identification from synthetic headers.

The headers here are built byte-by-byte in the test, so the parser is
verified against the documented on-disk layout — not against a tool's
opinion. Real-image identification is covered by the integration tests
once the mkfs tools are available.
"""

import struct

from app.core.filesystems import identify_from_bytes


def _fat32_header() -> bytearray:
    h = bytearray(512)
    h[0:3] = b"\xeb\x58\x90"
    h[3:11] = b"MSDOS5.0"
    struct.pack_into("<H", h, 11, 512)      # bytes per sector
    h[13] = 8                                # sectors per cluster
    struct.pack_into("<H", h, 14, 32)       # reserved sectors
    h[16] = 2                                # FATs
    struct.pack_into("<H", h, 17, 0)        # root entries (FAT32: 0)
    struct.pack_into("<H", h, 19, 0)        # total16
    h[21] = 0xF8                             # media
    struct.pack_into("<H", h, 22, 0)        # FAT size16
    struct.pack_into("<I", h, 32, 2_000_000)  # total32 sectors
    struct.pack_into("<I", h, 36, 15_000)   # FAT size32
    h[82:90] = b"FAT32   "
    h[71:82] = b"TESTVOL    "
    h[510:512] = b"\x55\xaa"
    return h


def _exfat_header() -> bytearray:
    h = bytearray(512)
    h[0:3] = b"\xeb\x76\x90"
    h[3:11] = b"EXFAT   "
    h[108] = 9    # 512-byte sectors
    h[109] = 3    # 8 sectors per cluster
    struct.pack_into("<Q", h, 72, 1_000_000)  # total sectors
    h[510:512] = b"\x55\xaa"
    return h


def _ntfs_header() -> bytearray:
    h = bytearray(512)
    h[0:3] = b"\xeb\x52\x90"
    h[3:11] = b"NTFS    "
    struct.pack_into("<H", h, 11, 512)
    h[13] = 8
    struct.pack_into("<Q", h, 40, 2_000_000)  # total sectors
    struct.pack_into("<Q", h, 48, 4)          # MFT LCN
    h[510:512] = b"\x55\xaa"
    return h


def _ext_header(*, journal: bool, extents: bool) -> bytearray:
    h = bytearray(2048)
    sb = 1024
    struct.pack_into("<I", h, sb + 4, 1_000_000)   # blocks count
    struct.pack_into("<I", h, sb + 24, 2)          # log block size -> 4096
    struct.pack_into("<H", h, sb + 56, 0xEF53)     # magic
    # The journal flag is a COMPAT feature (offset 92), not incompat:
    # incompat 0x0004 is RECOVER, set only on a dirty volume.
    compat = 0x0004 if journal else 0
    struct.pack_into("<I", h, sb + 92, compat)     # feature_compat
    incompat = 0x0040 if extents else 0
    struct.pack_into("<I", h, sb + 96, incompat)   # feature_incompat
    h[sb + 120:sb + 126] = b"ROOTFS"
    return h


def test_identify_fat32():
    info = identify_from_bytes(bytes(_fat32_header()))
    assert info.kind == "fat32"
    assert info.display_name == "FAT32"
    assert info.sector_size == 512
    assert info.cluster_size == 4096
    assert info.total_size == 2_000_000 * 512
    assert info.is_known


def test_identify_exfat():
    info = identify_from_bytes(bytes(_exfat_header()))
    assert info.kind == "exfat"
    assert info.cluster_size == 4096
    assert info.total_size == 1_000_000 * 512


def test_identify_ntfs():
    info = identify_from_bytes(bytes(_ntfs_header()))
    assert info.kind == "ntfs"
    assert info.details["mft_lcn"] == 4
    assert info.total_size == 2_000_000 * 512


def test_identify_ext_variants():
    assert identify_from_bytes(bytes(_ext_header(journal=False, extents=False))).kind == "ext2"
    assert identify_from_bytes(bytes(_ext_header(journal=True, extents=False))).kind == "ext3"
    assert identify_from_bytes(bytes(_ext_header(journal=True, extents=True))).kind == "ext4"
    ext4 = identify_from_bytes(bytes(_ext_header(journal=True, extents=True)))
    assert ext4.label == "ROOTFS"
    assert ext4.total_size == 1_000_000 * 4096


def test_identify_unknown_and_empty():
    assert identify_from_bytes(b"\x00" * 2048).kind == "unknown"
    assert identify_from_bytes(b"").kind == "unknown"
    assert identify_from_bytes(b"\x00" * 2048).is_known is False
    # Random bytes with an MBR signature are still unknown, but noted.
    h = bytearray(2048)
    h[510:512] = b"\x55\xaa"
    assert identify_from_bytes(bytes(h)).details["mbr_signature"] is True


def test_identify_source_reads_real_file(tmp_path):
    from app.core.filesystems import identify_source

    image = tmp_path / "fat32.img"
    image.write_bytes(bytes(_fat32_header()) + b"\x00" * 4096)
    assert identify_source(str(image)).kind == "fat32"
