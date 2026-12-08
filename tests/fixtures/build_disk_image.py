"""Build disk images with MBR/GPT partition tables (no partitioning
tool is installed in this VM, so the tables are written by hand).

Also used by the Phase 6 partition tests: a disk image whose table is
then zeroed to simulate a lost partition table.
"""
import struct
import subprocess
import uuid
import zlib
from pathlib import Path

SECTOR = 512

LINUX_FS_GUID = uuid.UUID("0FC63DAF-8483-4772-8E79-3D69D8477DE4")
MS_BASIC_GUID = uuid.UUID("EBD0A0A2-B9E5-4433-87C0-68B6B72699C7")
ESP_GUID = uuid.UUID("C12A7328-F81F-11D2-BA4B-00A0C93EC93B")

MBR_TYPE_BY_GUID = {
    LINUX_FS_GUID: 0x83,
    MS_BASIC_GUID: 0x0C,
    ESP_GUID: 0xEF,
}


def _gpt_header(my_lba, alt_lba, first_usable, last_usable, entries_lba,
                entries_count, entries_size, entries_crc, disk_guid):
    h = bytearray(92)
    h[0:8] = b"EFI PART"
    struct.pack_into("<I", h, 8, 0x00010000)  # revision 1.0
    struct.pack_into("<I", h, 12, 92)  # header size
    struct.pack_into("<I", h, 16, 0)  # CRC32 (filled below)
    struct.pack_into("<I", h, 20, 0)  # reserved
    struct.pack_into("<Q", h, 24, my_lba)
    struct.pack_into("<Q", h, 32, alt_lba)
    struct.pack_into("<Q", h, 40, first_usable)
    struct.pack_into("<Q", h, 48, last_usable)
    h[56:72] = disk_guid.bytes_le
    struct.pack_into("<Q", h, 72, entries_lba)
    struct.pack_into("<I", h, 80, entries_count)
    struct.pack_into("<I", h, 84, entries_size)
    struct.pack_into("<I", h, 88, entries_crc)
    struct.pack_into("<I", h, 16, zlib.crc32(bytes(h)) & 0xFFFFFFFF)
    return bytes(h)


def _gpt_entry(type_guid, first_lba, last_lba, name):
    e = bytearray(128)
    e[0:16] = type_guid.bytes_le
    e[16:32] = uuid.uuid4().bytes_le
    struct.pack_into("<Q", e, 32, first_lba)
    struct.pack_into("<Q", e, 40, last_lba)
    struct.pack_into("<Q", e, 48, 0)  # attributes
    e[56:128] = name.encode("utf-16-le")[:72].ljust(72, b"\x00")
    return bytes(e)


def write_gpt(path, partitions, disk_guid=None):
    """Write a GPT onto an existing image file.

    ``partitions``: list of (type_guid, first_lba, last_lba, name).
    The image is padded to a whole number of sectors if needed.
    """
    path = Path(path)
    size = path.stat().st_size
    total_sectors = (size + SECTOR - 1) // SECTOR
    if size % SECTOR:
        with open(path, "ab") as f:
            f.truncate(total_sectors * SECTOR)
    last_lba = total_sectors - 1
    disk_guid = disk_guid or uuid.uuid4()
    entries = b"".join(_gpt_entry(*p) for p in partitions)
    entries = entries.ljust(128 * 128, b"\x00")
    entries_crc = zlib.crc32(entries) & 0xFFFFFFFF
    primary = _gpt_header(1, last_lba, 34, last_lba - 33, 2, 128, 128,
                          entries_crc, disk_guid)
    backup = _gpt_header(last_lba, 1, 34, last_lba - 33, last_lba - 32,
                         128, 128, entries_crc, disk_guid)
    with open(path, "r+b") as f:
        # Protective MBR.
        mbr = bytearray(SECTOR)
        mbr[510:512] = b"\x55\xaa"
        struct.pack_into("<B", mbr, 446 + 4, 0xEE)
        struct.pack_into("<I", mbr, 446 + 8, 1)
        struct.pack_into("<I", mbr, 446 + 12, min(last_lba, 0xFFFFFFFF))
        f.seek(0)
        f.write(mbr)
        f.seek(SECTOR)
        f.write(primary)
        f.seek(2 * SECTOR)
        f.write(entries)
        f.seek((last_lba - 32) * SECTOR)
        f.write(entries)
        f.seek(last_lba * SECTOR)
        f.write(backup)


def write_mbr(path, partitions):
    """Write a classic MBR. ``partitions``: list of (type_byte,
    first_lba, sector_count). At most 4 entries; the rest are zero."""
    path = Path(path)
    mbr = bytearray(SECTOR)
    mbr[510:512] = b"\x55\xaa"
    for i, (ptype, first, count) in enumerate(partitions[:4]):
        off = 446 + i * 16
        mbr[off + 4] = ptype
        struct.pack_into("<I", mbr, off + 8, first)
        struct.pack_into("<I", mbr, off + 12, count)
    with open(path, "r+b") as f:
        f.seek(0)
        f.write(mbr)


def _run(*args):
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed: {r.stderr.strip()}")


def build_gpt_disk(path, size_mb=64):
    """64 MiB GPT disk: p1 ext4 (2048..29999), p2 FAT32 (32000..60000).

    Small on purpose: /tmp here is a 512 MB tmpfs and the filesystems
    hold real data. Returns {"partitions": {name: (first, last, kind)}}.
    """
    path = Path(path)
    with open(path, "wb") as f:
        f.truncate(size_mb * 1024 * 1024)
    write_gpt(path, [
        (LINUX_FS_GUID, 2048, 29999, "rootfs"),
        (MS_BASIC_GUID, 32000, 60000, "data"),
    ])
    p1 = path.parent / "gpt-p1.img"
    with open(p1, "wb") as f:
        f.truncate((29999 - 2048 + 1) * SECTOR)
    _run("mke2fs", "-t", "ext4", "-F", "-q", str(p1))
    p2 = path.parent / "gpt-p2.img"
    with open(p2, "wb") as f:
        f.truncate((60000 - 32000 + 1) * SECTOR)
    _run("mkfs.vfat", "-F", "32", "-n", "DATA", str(p2))
    with open(path, "r+b") as f:
        for src, seek in ((p1, 2048), (p2, 32000)):
            f.seek(seek * SECTOR)
            f.write(src.read_bytes())
            src.unlink()
    return {"partitions": {
        "rootfs": (2048, 29999, "ext4"),
        "data": (32000, 60000, "fat32"),
    }}


def build_mbr_disk(path, size_mb=64):
    """64 MiB MBR disk: p1 ext4 (2048..29999), p2 NTFS (32000..60000)."""
    path = Path(path)
    with open(path, "wb") as f:
        f.truncate(size_mb * 1024 * 1024)
    write_mbr(path, [(0x83, 2048, 27952), (0x07, 32000, 28001)])
    p1 = path.parent / "mbr-p1.img"
    with open(p1, "wb") as f:
        f.truncate(27952 * SECTOR)
    _run("mke2fs", "-t", "ext4", "-F", "-q", str(p1))
    p2 = path.parent / "mbr-p2.img"
    with open(p2, "wb") as f:
        f.truncate(28001 * SECTOR)
    _run("mkntfs", "-Q", "-F", "-L", "DATA", str(p2))
    with open(path, "r+b") as f:
        for src, seek in ((p1, 2048), (p2, 32000)):
            f.seek(seek * SECTOR)
            f.write(src.read_bytes())
            src.unlink()
    return {"partitions": {
        "p1": (2048, 29999, "ext4"),
        "p2": (32000, 60000, "ntfs"),
    }}
