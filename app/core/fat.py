"""Own FAT12/16/32 reader for deleted-file recovery (Phase 5).

Why this exists: ``icat`` reads a deleted FAT file by assuming it was
contiguous from its first cluster. That assumption is wrong for a
fragmented file, and worse, it silently returns *another file's* data
when a cluster was reused: verified 2026-12-08, a deleted 12 KiB file
whose first cluster was reused by a subdirectory came back from
``icat`` as 4 KiB of directory data, and a fragmented deleted file
whose clusters were freed came back at full size with the middle chunk
belonging to a live file. Byte-count checks cannot catch either case —
the size matches, the content does not.

This module reads the FAT itself and recovers only clusters that are
still free (FAT entry 0). The first allocated cluster stops the
recovery, so a reused cluster is never returned as the deleted file's
data. What it cannot know: whether a run of free clusters really
belonged to this file — deleting a file zeroes its FAT chain, so
fragmentation beyond a free run is unknowable from the FAT alone. The
recovery therefore reports honestly: bytes recovered, clusters
verified free, and a note that the file may have been fragmented.

Only deleted files go through here; live FAT files keep using ``icat``
(their chain is intact). Long filenames are not reconstructed — the
8.3 entry is matched by name with the first character wild-carded
(FAT marks deleted names 0xE5, shown as '_').
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass

from .safe_reader import SafeReader, validate_destination
from .sessions import FoundFile
from .verified_write import fsync_stream, verify_recovered_file

EOC_MIN = 0x0FFFFFF8  # end-of-chain marker (FAT32); FAT12/16 use smaller values


@dataclass
class FatInfo:
    kind: str  # fat12 / fat16 / fat32
    bytes_per_sector: int
    sectors_per_cluster: int
    cluster_size: int
    reserved_sectors: int
    fat_count: int
    fat_size_sectors: int
    fat_offset: int  # byte offset of the first FAT
    data_offset: int  # byte offset of cluster 2
    cluster_count: int
    root_dir_offset: int | None  # FAT12/16 only
    root_dir_entries: int


def parse_bpb(header: bytes) -> FatInfo | None:
    """Parse a FAT boot sector. Returns None if it is not a FAT volume."""
    if len(header) < 512:
        return None
    bps = struct.unpack_from("<H", header, 11)[0]
    if bps == 0 or bps % 512 != 0:
        return None
    spc = header[13]
    if spc == 0 or (spc & (spc - 1)) != 0:
        return None
    reserved = struct.unpack_from("<H", header, 14)[0]
    fats = header[16]
    if fats == 0:
        return None
    total16 = struct.unpack_from("<H", header, 19)[0]
    total32 = struct.unpack_from("<I", header, 32)[0]
    total_sectors = total16 or total32
    fat16 = struct.unpack_from("<H", header, 22)[0]
    fat32 = struct.unpack_from("<I", header, 36)[0]
    fat_size = fat16 or fat32
    if fat_size == 0 or total_sectors == 0:
        return None
    root_entries = struct.unpack_from("<H", header, 17)[0]
    root_sectors = (root_entries * 32 + bps - 1) // bps
    data_sectors = total_sectors - (reserved + fats * fat_size + root_sectors)
    cluster_count = data_sectors // spc
    if cluster_count < 4085:
        kind = "fat12"
    elif cluster_count < 65525:
        kind = "fat16"
    else:
        kind = "fat32"
    return FatInfo(
        kind=kind,
        bytes_per_sector=bps,
        sectors_per_cluster=spc,
        cluster_size=bps * spc,
        reserved_sectors=reserved,
        fat_count=fats,
        fat_size_sectors=fat_size,
        fat_offset=reserved * bps,
        data_offset=(reserved + fats * fat_size + root_sectors) * bps,
        cluster_count=cluster_count,
        root_dir_offset=(reserved + fats * fat_size) * bps if root_entries else None,
        root_dir_entries=root_entries,
    )


class FatVolume:
    """A FAT volume opened read-only through SafeReader."""

    def __init__(self, source: str):
        self.reader = SafeReader(source).open()
        header = self.reader.read_at(0, 512)
        info = parse_bpb(header)
        if info is None:
            raise ValueError("not a FAT filesystem")
        self.info = info
        fat_bytes = self.reader.read_at(
            info.fat_offset, info.fat_size_sectors * info.bytes_per_sector)
        self.fat = fat_bytes

    def close(self) -> None:
        self.reader.close()

    def fat_entry(self, cluster: int) -> int:
        """FAT entry for a cluster (0 = free, EOC = end of chain)."""
        if self.info.kind == "fat12":
            off = cluster + cluster // 2
            value = struct.unpack_from("<H", self.fat, off)[0]
            return (value >> 4) if cluster & 1 else (value & 0xFFF)
        if self.info.kind == "fat16":
            return struct.unpack_from("<H", self.fat, cluster * 2)[0]
        return struct.unpack_from("<I", self.fat, cluster * 4)[0] & 0x0FFFFFFF

    def is_eoc(self, entry: int) -> bool:
        if self.info.kind == "fat12":
            return entry >= 0xFF8
        if self.info.kind == "fat16":
            return entry >= 0xFFF8
        return entry >= 0x0FFFFFF8

    def cluster_offset(self, cluster: int) -> int:
        return self.info.data_offset + (cluster - 2) * self.info.cluster_size

    def read_cluster(self, cluster: int) -> bytes:
        return self.reader.read_at(self.cluster_offset(cluster), self.info.cluster_size)

    def _read_dir_bytes(self, first_cluster: int | None, size: int) -> bytes:
        if first_cluster is None:
            # FAT12/16 fixed root directory.
            assert self.info.root_dir_offset is not None
            return self.reader.read_at(self.info.root_dir_offset, size)
        # FAT32 root directory is a cluster chain; read it via the FAT.
        out = bytearray()
        cluster = first_cluster
        seen = set()
        while 2 <= cluster < self.info.cluster_count + 2 and cluster not in seen:
            seen.add(cluster)
            out += self.read_cluster(cluster)
            nxt = self.fat_entry(cluster)
            if self.is_eoc(nxt) or nxt == 0:
                break
            cluster = nxt
        return bytes(out)

    def find_deleted_entry(self, name: str, size: int | None = None) -> tuple[int, int] | None:
        """Find a deleted directory entry by name (and size, if given).

        ``name`` is the fls name (first character '_' for a deleted
        file). Returns (first_cluster, size), or None if the entry is
        gone (reused) or not found. Searches the root directory and
        one level of subdirectories. The size matters: two deleted
        files can share a name pattern (the first character is lost),
        so among name matches the one with the expected size wins.
        """
        want = name.upper()
        # Root directory first.
        root_size = (self.info.root_dir_entries * 32 if self.info.root_dir_offset is not None
                     else self.info.cluster_size)
        entries = self._scan_dir(self._read_dir_bytes(
            None if self.info.root_dir_offset is not None else self._root_cluster(),
            root_size), want, size)
        if entries is not None:
            return entries
        # Subdirectories (live ones only — a deleted file's parent may
        # itself be deleted, but that is out of scope for Phase 5).
        for sub in self._list_subdirs():
            data = self._read_dir_bytes(sub, self.info.cluster_size)
            entries = self._scan_dir(data, want, size)
            if entries is not None:
                return entries
        return None

    def _root_cluster(self) -> int:
        # FAT32 root directory first cluster, from the boot sector.
        header = self.reader.read_at(0, 512)
        return struct.unpack_from("<I", header, 44)[0]

    def _list_subdirs(self) -> list[int]:
        """First clusters of live subdirectories in the root directory."""
        root_size = (self.info.root_dir_entries * 32 if self.info.root_dir_offset is not None
                     else self.info.cluster_size)
        data = self._read_dir_bytes(
            None if self.info.root_dir_offset is not None else self._root_cluster(),
            root_size)
        subs: list[int] = []
        for i in range(0, len(data) - 31, 32):
            entry = data[i:i + 32]
            if entry[0] == 0x00:
                break
            if entry[0] in (0xE5,) or entry[11] == 0x0F:
                continue
            if entry[11] & 0x10 and entry[0] not in (0x2E,):  # directory
                first = struct.unpack_from("<H", entry, 26)[0]
                first |= struct.unpack_from("<H", entry, 20)[0] << 16
                if first >= 2:
                    subs.append(first)
        return subs

    def _scan_dir(self, data: bytes, want: str,
                  size: int | None = None) -> tuple[int, int] | None:
        fallback: tuple[int, int] | None = None
        for i in range(0, len(data) - 31, 32):
            entry = data[i:i + 32]
            if entry[0] == 0x00:
                break  # end of directory
            if entry[0] != 0xE5:
                continue  # only deleted entries
            if entry[11] == 0x0F:
                continue  # long-name entry, not the 8.3 entry
            # Byte 0 is 0xE5 (the deleted marker); the rest of the
            # 8.3 name follows in bytes 1..7, extension in bytes 8..10.
            base = ("?" + bytes(entry[1:8]).decode("ascii", errors="replace")).rstrip()
            ext = bytes(entry[8:11]).decode("ascii", errors="replace").rstrip()
            candidate = (base + ("." + ext if ext else "")).upper()
            # First character is lost (0xE5): compare from character 1.
            if len(candidate) == len(want) and candidate[1:] == want[1:]:
                first = struct.unpack_from("<H", entry, 26)[0]
                first |= struct.unpack_from("<H", entry, 20)[0] << 16
                entry_size = struct.unpack_from("<I", entry, 28)[0]
                if size is None or entry_size == size:
                    return first, entry_size
                if fallback is None:
                    fallback = (first, entry_size)
        return fallback


def recover_fat_deleted(source: str, found: FoundFile, dest_root: str) -> FoundFile:
    """Recover a deleted FAT file using only still-free clusters.

    Returns the FoundFile with its status set. Raises QuickScanError
    (imported lazily to avoid a cycle) for destination problems.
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
        vol = FatVolume(source)
    except (ValueError, OSError) as exc:
        found.status = "failed"
        found.notes = (found.notes or "") + f" FAT parse failed ({exc}); try icat instead."
        return found
    try:
        located = vol.find_deleted_entry(found.name, found.size)
        if located is None:
            found.status = "failed"
            found.notes = (
                (found.notes or "")
                + " Directory entry is gone (reused by another file); "
                "the file's first cluster is unknown, so it cannot be "
                "recovered safely."
            )
            return found
        first_cluster, dir_size = located
        expected = found.size if found.size is not None else dir_size
        if expected == 0:
            # Genuinely empty original: still write, fsync and verify
            # the exact zero-byte file on disk before calling it done.
            with open(dest, "wb") as out:
                fsync_stream(out)
            found.sha256 = hashlib.sha256(b"").hexdigest()
            return verify_recovered_file(found, dest, 0, 0)
        if first_cluster < 2:
            found.status = "failed"
            found.notes = (found.notes or "") + " File has no data clusters."
            return found
        hasher = hashlib.sha256()
        written = 0
        clusters_read = 0
        stopped_reason: str | None = None
        cluster = first_cluster
        with open(dest, "wb") as out:
            while written < expected:
                if vol.fat_entry(cluster) != 0:
                    # This cluster belongs to a live file now (or is the
                    # end of a chain) — its bytes are not this file's.
                    stopped_reason = (
                        f"cluster {cluster} is in use by another file"
                    )
                    break
                chunk = vol.read_cluster(cluster)
                take = min(len(chunk), expected - written)
                hasher.update(chunk[:take])
                out.write(chunk[:take])
                written += take
                clusters_read += 1
                cluster += 1  # contiguous assumption (see module docstring)
                if cluster >= vol.info.cluster_count + 2:
                    stopped_reason = "ran out of clusters"
                    break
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
                f"{stopped_reason}. The file may have been fragmented."
            )
        else:
            found.notes = (
                (found.notes or "")
                + " Recovered from still-free clusters; the file is "
                "assumed contiguous (deleting a file zeroes its FAT "
                "chain, so fragmentation cannot be ruled out)."
            )
        return verify_recovered_file(found, dest, written, expected)
    finally:
        vol.close()
