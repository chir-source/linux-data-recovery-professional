"""Own exFAT reader for deleted-file recovery (Phase 5).

Why this exists: TSK reads a deleted exFAT file contiguously from its
first cluster, ignoring the FAT chain — verified 2026-12-08. A live
fragmented exFAT file comes back from ``icat`` byte-for-byte, but the
same file deleted comes back at full size with the middle chunk
belonging to another file (a neighbouring file's data in place of the
fragment). Byte-count checks cannot catch it: the size matches, the
content does not.

exFAT deletion is kinder than FAT's: it marks the directory entries
inactive (0x05/0x40/0x41) and clears the allocation bitmap, but leaves
the FAT chain intact. So a deleted fragmented file is recoverable by
following its chain — provided each cluster is still free in the
bitmap. This module does exactly that, and stops at the first
allocated cluster, so reused data is never returned as the file's.

Only deleted files go through here; live exFAT files keep using
``icat`` (their chain is followed correctly by TSK).
"""

from __future__ import annotations

import hashlib
import struct

from .safe_reader import SafeReader, validate_destination
from .sessions import FoundFile
from .verified_write import fsync_stream, verify_recovered_file

ENTRY_FILE = 0x85
ENTRY_STREAM = 0xC0
ENTRY_NAME = 0xC1
ENTRY_FILE_DELETED = 0x05
ENTRY_STREAM_DELETED = 0x40
ENTRY_NAME_DELETED = 0x41
ENTRY_BITMAP = 0x81
ENTRY_UPCASE = 0x82
NO_FAT_CHAIN = 0x02
ATTR_DIRECTORY = 0x10


class ExfatVolume:
    """An exFAT volume opened read-only through SafeReader."""

    def __init__(self, source: str):
        self.reader = SafeReader(source).open()
        boot = self.reader.read_at(0, 512)
        if boot[3:11] != b"EXFAT   ":
            raise ValueError("not an exFAT filesystem")
        # Boot-sector layout (the 53-byte MustBeZero at offset 11 shifts
        # the fields; the offsets below were verified against a real
        # mkfs.exfat volume, 2026-12-08).
        self.bytes_per_sector = 1 << boot[108]
        self.sectors_per_cluster = 1 << boot[109]
        self.cluster_size = self.bytes_per_sector * self.sectors_per_cluster
        self.fat_offset = struct.unpack_from("<I", boot, 80)[0] * self.bytes_per_sector
        fat_length = struct.unpack_from("<I", boot, 84)[0] * self.bytes_per_sector
        self.heap_offset = struct.unpack_from("<I", boot, 88)[0] * self.bytes_per_sector
        self.cluster_count = struct.unpack_from("<I", boot, 92)[0]
        self.root_cluster = struct.unpack_from("<I", boot, 96)[0]
        self.fat = self.reader.read_at(self.fat_offset, fat_length)
        self.bitmap = self._read_bitmap()

    def close(self) -> None:
        self.reader.close()

    def _read_bitmap(self) -> bytes:
        root = self._read_cluster(self.root_cluster)
        for i in range(0, len(root), 32):
            if root[i] == 0x00:
                break
            if root[i] == ENTRY_BITMAP:
                first = struct.unpack_from("<I", root, i + 20)[0]
                length = struct.unpack_from("<Q", root, i + 24)[0]
                return self._read_chain(first, length, no_fat_chain=False)
        raise ValueError("allocation bitmap not found")

    def _cluster_offset(self, cluster: int) -> int:
        return self.heap_offset + (cluster - 2) * self.cluster_size

    def fat_entry(self, cluster: int) -> int:
        return struct.unpack_from("<I", self.fat, cluster * 4)[0]

    def is_free(self, cluster: int) -> bool:
        """True if the allocation bitmap says this cluster is free."""
        bit = cluster - 2
        if bit < 0 or bit // 8 >= len(self.bitmap):
            return False
        return (self.bitmap[bit // 8] >> (bit % 8)) & 1 == 0

    def _read_cluster(self, cluster: int) -> bytes:
        return self.reader.read_at(self._cluster_offset(cluster), self.cluster_size)

    def _read_chain(self, first: int, length: int, no_fat_chain: bool) -> bytes:
        """Read a file's clusters: contiguous, or following the FAT."""
        out = bytearray()
        if no_fat_chain:
            cluster = first
            while len(out) < length:
                out += self._read_cluster(cluster)
                cluster += 1
            return bytes(out[:length])
        cluster = first
        seen = set()
        while 2 <= cluster < self.cluster_count + 2 and cluster not in seen:
            seen.add(cluster)
            out += self._read_cluster(cluster)
            if len(out) >= length:
                break
            nxt = self.fat_entry(cluster)
            if nxt >= 0xFFFFFFF8:
                break
            cluster = nxt
        return bytes(out[:length])

    def _iter_entries(self, data: bytes, depth: int):
        """Yield (file_entry, stream_entry, name) for one directory's bytes."""
        i = 0
        while i + 32 <= len(data):
            entry_type = data[i]
            if entry_type == 0x00:
                break
            if entry_type in (ENTRY_FILE, ENTRY_FILE_DELETED):
                secondary = data[i + 1]
                stream = data[i + 32:i + 64]
                if len(stream) < 32 or stream[0] not in (ENTRY_STREAM, ENTRY_STREAM_DELETED):
                    i += 32
                    continue
                name_parts = []
                for j in range(1, secondary):
                    name_entry = data[i + (j + 1) * 32:i + (j + 2) * 32]
                    if len(name_entry) < 32:
                        break
                    name_parts.append(name_entry[2:32])
                name = b"".join(name_parts).decode("utf-16-le", errors="replace")
                name = name.split("\x00")[0]
                yield data[i:i + 32], stream, name
                # Recurse into a live subdirectory (deleted ones cannot
                # be trusted to still point at a directory).
                attrs = struct.unpack_from("<H", data, i + 4)[0]
                if entry_type == ENTRY_FILE and attrs & ATTR_DIRECTORY and depth < 8:
                    sub_first = struct.unpack_from("<I", stream, 20)[0]
                    sub_no_chain = bool(stream[1] & NO_FAT_CHAIN)
                    sub_len = struct.unpack_from("<Q", stream, 24)[0]
                    if sub_first >= 2:
                        sub_data = self._read_chain(sub_first, sub_len, sub_no_chain)
                        yield from self._iter_entries(sub_data, depth + 1)
                i += (secondary + 1) * 32
            else:
                i += 32

    def find_deleted_entry(self, name: str) -> dict | None:
        """Find a deleted file's stream entry by name (case-insensitive)."""
        want = name.upper()
        root_data = self._read_chain(self.root_cluster, 1 << 62, no_fat_chain=False)
        for _file_entry, stream, entry_name in self._iter_entries(root_data, 0):
            if entry_name.upper() == want:
                return {
                    "first_cluster": struct.unpack_from("<I", stream, 20)[0],
                    "size": struct.unpack_from("<Q", stream, 24)[0],
                    "no_fat_chain": bool(stream[1] & NO_FAT_CHAIN),
                }
        return None


def recover_exfat_deleted(source: str, found: FoundFile, dest_root: str) -> FoundFile:
    """Recover a deleted exFAT file, following its FAT chain if needed.

    Only clusters still free in the allocation bitmap are read; the
    first allocated cluster stops the recovery.
    """
    from .quickscan import QuickScanError, _safe_dest_path

    errors = validate_destination(source, dest_root)
    if errors:
        raise QuickScanError("; ".join(errors))
    dest = _safe_dest_path(dest_root, found.path)
    found.recovered_path = str(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise QuickScanError(
            f"Destination file already exists, not overwritten: {dest}")

    try:
        vol = ExfatVolume(source)
    except (ValueError, OSError) as exc:
        found.status = "failed"
        found.notes = (found.notes or "") + f" exFAT parse failed ({exc})."
        return found
    try:
        entry = vol.find_deleted_entry(found.name)
        if entry is None:
            found.status = "failed"
            found.notes = (
                (found.notes or "")
                + " Directory entry is gone (reused by another file); "
                "the file's first cluster is unknown, so it cannot be "
                "recovered safely."
            )
            return found
        expected = found.size if found.size is not None else entry["size"]
        first = entry["first_cluster"]
        if expected == 0:
            # Genuinely empty original: still write, fsync and verify
            # the exact zero-byte file on disk before calling it done.
            with open(dest, "wb") as out:
                fsync_stream(out)
            found.sha256 = hashlib.sha256(b"").hexdigest()
            return verify_recovered_file(found, dest, 0, 0)
        if first < 2:
            found.status = "failed"
            found.notes = (found.notes or "") + " File has no data clusters."
            return found
        hasher = hashlib.sha256()
        written = 0
        clusters_read = 0
        stopped_reason: str | None = None
        cluster = first
        seen = set()
        with open(dest, "wb") as out:
            while written < expected:
                if cluster < 2 or cluster >= vol.cluster_count + 2 or cluster in seen:
                    stopped_reason = "the FAT chain ended unexpectedly"
                    break
                seen.add(cluster)
                if not vol.is_free(cluster):
                    stopped_reason = f"cluster {cluster} is in use by another file"
                    break
                chunk = vol._read_cluster(cluster)
                take = min(len(chunk), expected - written)
                hasher.update(chunk[:take])
                out.write(chunk[:take])
                written += take
                clusters_read += 1
                if entry["no_fat_chain"]:
                    cluster += 1
                else:
                    nxt = vol.fat_entry(cluster)
                    if nxt >= 0xFFFFFFF8:
                        if written < expected:
                            stopped_reason = "the FAT chain ended early"
                        break
                    cluster = nxt
            fsync_stream(out)
        found.sha256 = hasher.hexdigest() if written else None
        if written == 0:
            found.notes = (
                (found.notes or "")
                + f" First cluster was reused ({stopped_reason}); nothing "
                "of this file could be recovered without returning "
                "another file's data."
            )
        elif written < expected:
            found.notes = (
                (found.notes or "")
                + f" Recovered {written} of {expected} bytes from "
                f"{clusters_read} still-free cluster(s); stopped because "
                f"{stopped_reason}."
            )
        elif not entry["no_fat_chain"]:
            found.notes = (
                (found.notes or "")
                + " Recovered by following the file's FAT chain "
                "(which exFAT deletion leaves intact)."
            )
        return verify_recovered_file(found, dest, written, expected)
    finally:
        vol.close()
