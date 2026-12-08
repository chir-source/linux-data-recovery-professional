"""Build exFAT test images without mounting.

No userspace tool here writes files into exFAT (no mtools equivalent,
no loop/FUSE), so this module is a minimal exFAT writer: it starts
from a ``mkfs.exfat`` volume and adds files by hand — data clusters,
FAT chain, allocation bitmap, and a directory entry set (file 0x85,
stream 0xC0, name 0xC1). Deleted files are written with inactive
entry types (0x05/0x40/0x41) and their bitmap bits cleared, exactly
as a real deletion leaves them: the FAT chain is left intact.

Only root-directory files are supported (enough for Phase 5); the
writer is a test fixture, not a filesystem driver.
"""

from __future__ import annotations

import hashlib
import os
import struct
import subprocess
from pathlib import Path

ENTRY_FILE = 0x85
ENTRY_STREAM = 0xC0
ENTRY_NAME = 0xC1
ENTRY_FILE_DELETED = 0x05
ENTRY_STREAM_DELETED = 0x40
ENTRY_NAME_DELETED = 0x41


def _checksum16(data: bytes) -> int:
    """exFAT entry-set checksum (rotate-right + add, 16-bit)."""
    checksum = 0
    for b in data:
        checksum = ((checksum >> 1) | ((checksum & 1) << 15)) + b
        checksum &= 0xFFFF
    return checksum


def _name_hash(name_utf16: bytes) -> int:
    """exFAT filename hash over the upcased UTF-16LE name.

    The hash iterates over the raw BYTES of the UTF-16LE name, not the
    16-bit code units — hashing units gives a value fsck.exfat rejects
    (verified 2026-12-08: only the byte-wise hash reports clean).
    """
    h = 0
    for b in name_utf16:
        h = ((h >> 1) | ((h & 1) << 15)) + b
        h &= 0xFFFF
    return h


class ExfatImage:
    """A mkfs.exfat volume opened for hand-crafted file creation."""

    def __init__(self, path: Path):
        self.path = path
        self.f = open(path, "r+b")
        boot = self.f.read(512)
        assert boot[3:11] == b"EXFAT   ", "not an exFAT boot sector"
        self.bps = 1 << boot[108]
        self.spc = 1 << boot[109]
        self.cluster_size = self.bps * self.spc
        self.fat_off = struct.unpack_from("<I", boot, 80)[0] * self.bps
        self.fat_len = struct.unpack_from("<I", boot, 84)[0] * self.bps
        self.heap_off = struct.unpack_from("<I", boot, 88)[0] * self.bps
        self.cluster_count = struct.unpack_from("<I", boot, 92)[0]
        self.root_cluster = struct.unpack_from("<I", boot, 96)[0]
        self.f.seek(self.fat_off)
        self.fat = bytearray(self.f.read(self.fat_len))
        # Find the allocation bitmap's first cluster from the root dir.
        self.bitmap_cluster = self._find_system_file(0x81)
        self.bitmap = bytearray(self._read_cluster_chain(self.bitmap_cluster))
        # Clusters already handed to a file in this fixture (live or
        # deleted). The on-disk bitmap says a deleted file's clusters
        # are free, but a later fixture file must not silently take
        # them — that collision is a test of its own (see add_file's
        # ``clusters`` override).
        self._reserved: set[int] = set()

    def _cluster_offset(self, cluster: int) -> int:
        return self.heap_off + (cluster - 2) * self.cluster_size

    def _fat_entry(self, cluster: int) -> int:
        return struct.unpack_from("<I", self.fat, cluster * 4)[0]

    def _set_fat_entry(self, cluster: int, value: int) -> None:
        struct.pack_into("<I", self.fat, cluster * 4, value)

    def _bitmap_set(self, cluster: int, allocated: bool) -> None:
        bit = cluster - 2
        if allocated:
            self.bitmap[bit // 8] |= 1 << (bit % 8)
        else:
            self.bitmap[bit // 8] &= ~(1 << (bit % 8))

    def _read_cluster_chain(self, first: int) -> bytes:
        out = bytearray()
        cluster = first
        seen = set()
        while 2 <= cluster < self.cluster_count + 2 and cluster not in seen:
            seen.add(cluster)
            self.f.seek(self._cluster_offset(cluster))
            out += self.f.read(self.cluster_size)
            nxt = self._fat_entry(cluster)
            if nxt >= 0xFFFFFFF8:
                break
            cluster = nxt
        return bytes(out)

    def _find_system_file(self, entry_type: int) -> int:
        """First cluster of a root-dir system entry (bitmap 0x81, upcase 0x82).

        These are single 32-byte entries, NOT file entry sets: their own
        first cluster sits at offset 20 (reading the *next* entry's
        bytes as a stream entry once corrupted the upcase table).
        """
        root = self._read_cluster_chain(self.root_cluster)
        for i in range(0, len(root), 32):
            if root[i] == 0x00:
                break
            if root[i] == entry_type:
                return struct.unpack_from("<I", root, i + 20)[0]
        raise ValueError(f"system entry 0x{entry_type:02x} not found")

    def _free_clusters(self, count: int, fragmented: bool) -> list[int]:
        # exFAT allocates from the bitmap, not the FAT: a deleted file's
        # FAT chain survives deletion, so its clusters look busy in the
        # FAT while the bitmap correctly says free. _reserved keeps
        # fixture files from colliding with each other.
        free = [c for c in range(2, self.cluster_count + 2)
                if c not in self._reserved
                and not (self.bitmap[(c - 2) // 8] >> ((c - 2) % 8)) & 1]
        if fragmented:
            # Non-contiguous on purpose: every other free cluster.
            picked = free[::2][:count]
            if len(picked) < count:
                picked = free[:count]
            return picked
        for i in range(len(free) - count + 1):
            if free[i + count - 1] - free[i] == count - 1:
                return free[i:i + count]
        return free[:count]

    def _root_dir_slot(self, entries_needed: int) -> int:
        root = self._read_cluster_chain(self.root_cluster)
        for i in range(0, len(root) - entries_needed * 32 + 1, 32):
            if all(root[i + j * 32] == 0x00 for j in range(entries_needed)):
                return i
        raise ValueError("root directory is full")

    def add_file(self, name: str, data: bytes, *, deleted: bool = False,
                 fragmented: bool = False,
                 clusters: list[int] | None = None) -> dict:
        """Write one file (live or 'deleted') into the root directory.

        ``clusters`` forces exact clusters (used to simulate a new file
        reusing a deleted file's first cluster); otherwise clusters are
        allocated from the bitmap.
        """
        name_utf16 = name.upper().encode("utf-16-le")
        name_entries = (len(name_utf16) // 2 + 14) // 15
        clusters_needed = max(1, (len(data) + self.cluster_size - 1) // self.cluster_size)
        if clusters is None:
            clusters = self._free_clusters(clusters_needed, fragmented)
        if len(clusters) < clusters_needed:
            raise ValueError("not enough free clusters")
        clusters = clusters[:clusters_needed]
        self._reserved.update(clusters)
        # Data + FAT chain.
        for i, cluster in enumerate(clusters):
            chunk = data[i * self.cluster_size:(i + 1) * self.cluster_size]
            chunk = chunk + b"\x00" * (self.cluster_size - len(chunk))
            self.f.seek(self._cluster_offset(cluster))
            self.f.write(chunk)
            nxt = clusters[i + 1] if i + 1 < len(clusters) else 0xFFFFFFFF
            self._set_fat_entry(cluster, nxt)
            if not deleted:
                self._bitmap_set(cluster, True)
        # Directory entry set.
        secondary_count = 1 + name_entries
        file_entry = bytearray(32)
        file_entry[0] = ENTRY_FILE_DELETED if deleted else ENTRY_FILE
        file_entry[1] = secondary_count
        file_entry[4:6] = struct.pack("<H", 0x20)  # archive attribute
        # Valid DOS timestamps (2026-12-08 10:00:00): all-zero timestamps
        # made TSK skip the entries entirely.
        dos_time = ((2026 - 1980) << 25) | (12 << 21) | (8 << 16) | (10 << 11)
        struct.pack_into("<I", file_entry, 8, dos_time)   # created
        struct.pack_into("<I", file_entry, 12, dos_time)  # modified
        struct.pack_into("<I", file_entry, 16, dos_time)  # accessed
        stream_entry = bytearray(32)
        stream_entry[0] = ENTRY_STREAM_DELETED if deleted else ENTRY_STREAM
        # Flags: bit 1 set = no FAT chain (contiguous). Clear it when the
        # file was fragmented so the FAT chain is the authority.
        stream_entry[1] = 0x02 if not fragmented else 0x00
        stream_entry[3] = len(name)
        struct.pack_into("<H", stream_entry, 4, _name_hash(name_utf16))
        struct.pack_into("<Q", stream_entry, 8, len(data))   # valid length
        struct.pack_into("<I", stream_entry, 20, clusters[0])  # first cluster
        struct.pack_into("<Q", stream_entry, 24, len(data))  # data length
        name_bytes = bytearray()
        for i in range(name_entries):
            entry = bytearray(32)
            entry[0] = ENTRY_NAME_DELETED if deleted else ENTRY_NAME
            chunk = name_utf16[i * 30:(i + 1) * 30]
            entry[2:2 + len(chunk)] = chunk
            name_bytes += entry
        entry_set = bytes(file_entry) + bytes(stream_entry) + bytes(name_bytes)
        # Checksum over the set EXCLUDING the two checksum bytes
        # (fsck.exfat rejects the zeroed-field variant; TSK accepts both).
        fe = bytes(file_entry)
        struct.pack_into("<H", file_entry, 2,
                         _checksum16(fe[:2] + fe[4:] + bytes(stream_entry) + bytes(name_bytes)))
        entry_set = bytes(file_entry) + bytes(stream_entry) + bytes(name_bytes)
        slot = self._root_dir_slot(secondary_count + 1)
        self.f.seek(self._cluster_offset(self.root_cluster) + slot)
        self.f.write(entry_set)
        return {
            "name": name,
            "first_cluster": clusters[0],
            "clusters": clusters,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "deleted": deleted,
            "fragmented": fragmented,
        }

    def flush(self) -> None:
        """Write the FAT and bitmap back into the image."""
        self.f.seek(self.fat_off)
        self.f.write(self.fat)
        self.f.seek(self._cluster_offset(self.bitmap_cluster))
        self.f.write(self.bitmap)
        self.f.flush()

    def close(self) -> None:
        self.flush()
        self.f.close()


def build_exfat_image(path: str | Path, files: list[dict],
                      deleted: list[dict] | None = None,
                      files_after_deleted: list[dict] | None = None) -> dict:
    """Build an exFAT image with live and 'deleted' root-dir files.

    Each entry: {"name": str, "data": bytes, "fragmented": bool}.
    ``files_after_deleted`` are live files added after the deleted
    ones, so they reuse the deleted files' freed clusters (first-free
    allocation) — the cluster-reuse case. Returns a manifest:
    {"files": {name: info}, "deleted": {name: info}}.
    """
    path = Path(path)
    if path.exists():
        path.unlink()
    with open(path, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    subprocess.run(["mkfs.exfat", "-n", "TESTEX", str(path)],
                   check=True, capture_output=True)
    img = ExfatImage(path)
    manifest: dict = {"files": {}, "deleted": {}}
    try:
        for spec in files:
            info = img.add_file(spec["name"], spec["data"],
                                fragmented=spec.get("fragmented", False))
            manifest["files"][spec["name"]] = info
        for spec in deleted or []:
            info = img.add_file(spec["name"], spec["data"], deleted=True,
                                fragmented=spec.get("fragmented", False))
            manifest["deleted"][spec["name"]] = info
        for spec in files_after_deleted or []:
            info = img.add_file(spec["name"], spec["data"],
                                fragmented=spec.get("fragmented", False),
                                clusters=spec.get("clusters"))
            manifest["files"][spec["name"]] = info
    finally:
        img.close()
    return manifest


if __name__ == "__main__":
    import sys
    manifest = build_exfat_image(
        sys.argv[1] if len(sys.argv) > 1 else "/tmp/extest.img",
        files=[{"name": "keep.txt", "data": b"exFAT live file\n" * 10}],
        deleted=[
            {"name": "gone.txt", "data": b"exFAT deleted contiguous\n" * 20},
            {"name": "frag.bin", "data": os.urandom(3 * 4096), "fragmented": True},
        ],
    )
    print(manifest)
