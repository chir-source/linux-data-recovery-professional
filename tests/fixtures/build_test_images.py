"""Build deterministic test disk images (used by the integration tests).

Each builder takes a dict of ``{relative_path: bytes}`` plus a list of
paths to delete, and returns a manifest of what was deleted (with sizes
and SHA-256 hashes) so tests can verify recovery byte-for-byte.

No loop devices and no mounting are needed:
- FAT32: mkfs.vfat + mtools (mcopy/mmd/mdel).
- ext4: mke2fs -d (populate from a directory) + debugfs rm.
- NTFS: mkntfs + ntfscp. Deleting an NTFS file needs a mount/FUSE,
  which this environment lacks, so Phase 5 "deletes" by clearing the
  MFT record's in-use flag (and, for the fragmented fixture, the
  file's $Bitmap bits) — exactly the on-disk state a real deletion
  leaves for the MFT record and the data runs.

Images are small (32–64 MiB) and live in the test's tmp dir.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path


def _run(*args, **kwargs):
    result = subprocess.run(args, capture_output=True, text=True, timeout=120, **kwargs)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed: {result.stderr.strip()}")
    return result


def _manifest(files: dict[str, bytes], deleted: list[str]) -> dict:
    return {
        "deleted": {
            p: {"size": len(files[p]), "sha256": hashlib.sha256(files[p]).hexdigest()}
            for p in deleted
        },
        "live": {
            p: {"size": len(files[p]), "sha256": hashlib.sha256(files[p]).hexdigest()}
            for p in files
            if p not in deleted
        },
    }


def build_fat32_image(path: Path, files: dict[str, bytes], deleted: list[str]) -> dict:
    for tool in ("mkfs.vfat", "mcopy", "mmd", "mdel"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"{tool} not installed")
    with open(path, "wb") as fh:
        fh.truncate(64 * 1024 * 1024)
    _run("mkfs.vfat", "-F", "32", "-n", "TESTFAT", str(path))
    created_dirs: set[str] = set()
    for rel in files:
        parent = str(Path(rel).parent)
        if parent != "." and parent not in created_dirs:
            _run("mmd", "-i", str(path), f"::/{parent}")
            created_dirs.add(parent)
        src = path.parent / ("fat-src-" + Path(rel).name)
        src.write_bytes(files[rel])
        _run("mcopy", "-i", str(path), str(src), f"::/{rel}")
        src.unlink()
    for rel in deleted:
        _run("mdel", "-i", str(path), f"::/{rel}")
    return _manifest(files, deleted)


def build_ext4_image(path: Path, files: dict[str, bytes], deleted: list[str]) -> dict:
    for tool in ("mke2fs", "debugfs"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"{tool} not installed")
    src_dir = path.parent / "ext4-src"
    for rel, data in files.items():
        target = src_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    _run("mke2fs", "-q", "-t", "ext4", "-d", str(src_dir), "-L", "TESTEXT4", str(path), "64M")
    for rel in deleted:
        _run("debugfs", "-w", "-R", f"rm /{rel}", str(path))
    shutil.rmtree(src_dir)
    return _manifest(files, deleted)


def build_ntfs_image(path: Path, files: dict[str, bytes],
                     deleted: list[str] | None = None) -> dict:
    """NTFS image; ``deleted`` files are 'deleted' by clearing the MFT
    record's in-use flag (offset 22, bit 0x0001). The directory index
    entry survives, so ``fls`` shows the file twice (stale directory
    line + $OrphanFiles line) — see quickscan._merge_ntfs_orphans.
    A real Windows deletion also removes the index entry; the orphan
    line is what remains, and it is what the tests assert on.
    """
    for tool in ("mkntfs", "ntfscp", "fls"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"{tool} not installed")
    with open(path, "wb") as fh:
        fh.truncate(64 * 1024 * 1024)
    _run("mkntfs", "-Q", "-F", "-L", "TESTNTFS", str(path))
    for rel, data in files.items():
        if "/" in rel:
            raise ValueError("NTFS fixture files must be at the root")
        src = path.parent / ("ntfs-src-" + Path(rel).name)
        src.write_bytes(data)
        _run("ntfscp", str(path), str(src), rel)
        src.unlink()
    for rel in (deleted or []):
        _ntfs_patch_delete(path, rel)
    return _manifest(files, deleted or [])


def _ntfs_boot(path: Path):
    import struct

    with open(path, "rb") as fh:
        boot = fh.read(512)
    bps = struct.unpack_from("<H", boot, 11)[0]
    spc = boot[13]
    mft_lcn = struct.unpack_from("<Q", boot, 48)[0]
    rec_clusters = struct.unpack_from("<b", boot, 64)[0]
    rec_size = 1 << (-rec_clusters) if rec_clusters < 0 else rec_clusters * bps * spc
    return bps, spc, mft_lcn, rec_size


def _ntfs_inode(path: Path, name: str) -> str:
    out = _run("fls", "-r", "-p", str(path)).stdout
    for line in out.splitlines():
        if line.rstrip().endswith(name):
            return line.split(":")[0].split()[-1]
    raise ValueError(f"{name} not found in fls output")


def _ntfs_patch_delete(path: Path, name: str) -> None:
    """Clear the MFT in-use flag for one file (simulated deletion)."""
    import struct

    bps, spc, mft_lcn, rec_size = _ntfs_boot(path)
    cluster = bps * spc
    entry_no = int(_ntfs_inode(path, name).split("-")[0])
    rec_off = mft_lcn * cluster + entry_no * rec_size
    with open(path, "r+b") as fh:
        fh.seek(rec_off)
        rec = bytearray(fh.read(rec_size))
        assert rec[:4] == b"FILE", f"MFT record {entry_no} is not FILE"
        flags = struct.unpack_from("<H", rec, 22)[0]
        struct.pack_into("<H", rec, 22, flags & ~0x0001)
        fh.seek(rec_off)
        fh.write(rec)


def _ntfs_data_clusters(path: Path, name: str) -> list[int]:
    """Cluster numbers of a file's $DATA runs, from ``istat``.

    NTFS istat prints the run list as bare number lines under the
    ``Type: $DATA ... Non-Resident`` attribute; each number is one
    cluster (verified: count x cluster size == file size).
    """
    inode = _ntfs_inode(path, name)
    out = _run("istat", str(path), inode).stdout
    clusters: list[int] = []
    in_data = False
    for line in out.splitlines():
        if line.startswith("Type:"):
            in_data = "$DATA" in line and "Non-Resident" in line
            continue
        if in_data:
            parts = line.split()
            if parts and all(p.isdigit() for p in parts):
                clusters += [int(p) for p in parts]
    return clusters


def _ntfs_clear_bitmap(path: Path, clusters: list[int]) -> None:
    """Clear $Bitmap bits for clusters (as a real delete does)."""
    import struct

    bps, spc, _mft_lcn, _rec_size = _ntfs_boot(path)
    cluster_size = bps * spc
    bmp_clusters = _ntfs_data_clusters(path, "$Bitmap")
    bmp_off = bmp_clusters[0] * cluster_size
    with open(path, "r+b") as fh:
        fh.seek(bmp_off)
        bitmap = bytearray(fh.read(len(bmp_clusters) * cluster_size))
        for c in clusters:
            bitmap[c // 8] &= ~(1 << (c % 8))
        fh.seek(bmp_off)
        fh.write(bitmap)


def build_ntfs_fragmented_image(path: Path, target: bytes) -> dict:
    """NTFS image with a fragmented deleted file.

    Writes A/B/C/D (10 MiB each), patch-deletes B and D (MFT flag +
    $Bitmap bits), then writes TARGET (25 MiB). No single free run fits
    TARGET, so it must span B's hole, D's hole and the tail — verified
    via istat (the builder raises if TARGET comes out contiguous).
    """
    for tool in ("mkntfs", "ntfscp", "fls", "istat"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"{tool} not installed")
    import os

    with open(path, "wb") as fh:
        fh.truncate(64 * 1024 * 1024)
    _run("mkntfs", "-Q", "-F", "-L", "TESTNTFS", str(path))
    files: dict[str, bytes] = {}
    for name in ("a.bin", "b.bin", "c.bin", "d.bin"):
        data = os.urandom(10 * 1024 * 1024)
        files[name] = data
        src = path.parent / ("ntfs-src-" + name)
        src.write_bytes(data)
        _run("ntfscp", str(path), str(src), name)
        src.unlink()
    for name in ("b.bin", "d.bin"):
        _ntfs_clear_bitmap(path, _ntfs_data_clusters(path, name))
        _ntfs_patch_delete(path, name)
    src = path.parent / "ntfs-src-target.bin"
    src.write_bytes(target)
    _run("ntfscp", str(path), str(src), "target.bin")
    src.unlink()
    clusters = _ntfs_data_clusters(path, "target.bin")
    gaps = sum(1 for a, b in zip(clusters, clusters[1:]) if b != a + 1)
    if gaps == 0:
        raise RuntimeError("fragmented NTFS fixture came out contiguous")
    _ntfs_patch_delete(path, "target.bin")
    manifest = _manifest({**files, "target.bin": target}, ["target.bin"])
    manifest["target_clusters"] = clusters
    manifest["target_gaps"] = gaps
    return manifest


def build_fragmented_fat32_image(path: Path, reuse_first_cluster: bool = False) -> dict:
    """FAT32 image with a fragmented deleted file (and, optionally,
    its first cluster reused by another file).

    mtools always allocates a file contiguously, so the fragmented file
    is crafted by hand: data clusters 3, 4 and 8 (clusters 5-6 belong
    to a live file, 7 to a subdirectory), FAT chain 3->4->8->EOC, root
    directory entry with first cluster 3. It is then deleted with
    ``mdel`` (which zeroes the chain and marks the entry 0xE5). With
    ``reuse_first_cluster``, a 1-cluster file is written into the
    pre-made subdirectory afterwards, so its data takes cluster 3 while
    its directory entry goes elsewhere and the deleted file's entry
    survives.
    """
    import struct

    for tool in ("mkfs.vfat", "mcopy", "mmd", "mdel", "fls"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"{tool} not installed")
    # 64 MiB with 512-byte clusters: ~129k clusters, above FAT32's
    # 65525 minimum (TSK refuses smaller FAT32 images — 1 KiB clusters
    # leave only ~65k after the FATs and reserved area, just short).
    # /tmp here is a 512 MB tmpfs, so a 512 MiB image is not affordable.
    with open(path, "wb") as fh:
        fh.truncate(64 * 1024 * 1024)
    _run("mkfs.vfat", "-F", "32", "-s", "1", "-n", "TESTFAT", str(path))
    # Live blocker file B (2 clusters: 5, 6) and subdir (cluster 7,
    # created before A is deleted so it does not take cluster 3, and so
    # its entry does not later reuse the deleted file's slot). A is
    # written first so B lands on 5, 6, then deleted to free 3, 4 for
    # the fragmented file — the contiguous read from 3 must hit B's
    # allocated cluster 5, or the test cannot tell a wrong read apart.
    src = path.parent / "fat-src-a.bin"
    src.write_bytes(b"A" * 1024)
    _run("mcopy", "-i", str(path), str(src), "::a.bin")
    src.unlink()
    src = path.parent / "fat-src-b.bin"
    b_data = b"B" * 1024
    src.write_bytes(b_data)
    _run("mcopy", "-i", str(path), str(src), "::b.bin")
    src.unlink()
    _run("mmd", "-i", str(path), "::sub")
    _run("mdel", "-i", str(path), "::a.bin")
    # Craft fragmented file F: clusters 3, 4, 8; distinct patterns.
    f_data = b"F0" * 256 + b"F1" * 256 + b"F2" * 256
    chunks = [f_data[i * 512:(i + 1) * 512] for i in range(3)]
    clusters = [3, 4, 8]
    with open(path, "r+b") as fh:
        boot = fh.read(512)
        bps = struct.unpack_from("<H", boot, 11)[0]
        spc = boot[13]
        reserved = struct.unpack_from("<H", boot, 14)[0]
        fat_size = struct.unpack_from("<I", boot, 36)[0]
        cluster_size = bps * spc
        data_off = (reserved + 2 * fat_size) * bps
        fat_off = reserved * bps

        def cluster_off(c: int) -> int:
            return data_off + (c - 2) * cluster_size

        for cluster, chunk in zip(clusters, chunks):
            fh.seek(cluster_off(cluster))
            fh.write(chunk)
        # FAT chain 3 -> 4 -> 8 -> EOC.
        fh.seek(fat_off)
        fat = bytearray(fh.read(fat_size * bps))
        for cluster, nxt in ((3, 4), (4, 8), (8, 0x0FFFFFFF)):
            struct.pack_into("<I", fat, cluster * 4, nxt)
        fh.seek(fat_off)
        fh.write(fat)
        # Second FAT copy too.
        fh.seek(fat_off + fat_size * bps)
        fh.write(fat)
        # Root directory entry in the first free (0x00) slot.
        fh.seek(cluster_off(2))
        root = fh.read(cluster_size)
        slot = next(i for i in range(0, len(root), 32) if root[i] == 0x00)
        entry = bytearray(32)
        entry[0:11] = b"F       BIN"
        entry[11] = 0x20  # archive
        struct.pack_into("<H", entry, 26, 3)  # first cluster
        struct.pack_into("<I", entry, 28, len(f_data))
        fh.seek(cluster_off(2) + slot)
        fh.write(entry)
    _run("mdel", "-i", str(path), "::f.bin")
    if reuse_first_cluster:
        # Craft D directly into cluster 3 (F's first cluster): mtools
        # allocates from the FSInfo next-free hint, which does not point
        # at 3, so mcopy would take a different cluster and the test
        # would not exercise first-cluster reuse. D's entry goes in
        # /sub, so F's own directory entry survives.
        import struct as _struct

        with open(path, "r+b") as fh:
            boot = fh.read(512)
            bps = _struct.unpack_from("<H", boot, 11)[0]
            spc = boot[13]
            reserved = _struct.unpack_from("<H", boot, 14)[0]
            fat_size = _struct.unpack_from("<I", boot, 36)[0]
            cluster_size = bps * spc
            data_off = (reserved + 2 * fat_size) * bps
            fat_off = reserved * bps

            def cluster_off(c: int) -> int:
                return data_off + (c - 2) * cluster_size

            fh.seek(cluster_off(3))
            fh.write(b"D" * cluster_size)
            for copy in range(2):
                fh.seek(fat_off + copy * fat_size * bps)
                fat = bytearray(fh.read(fat_size * bps))
                _struct.pack_into("<I", fat, 3 * 4, 0x0FFFFFFF)
                fh.seek(fat_off + copy * fat_size * bps)
                fh.write(fat)
            # /sub's first cluster, from its root directory entry.
            fh.seek(cluster_off(2))
            root = fh.read(cluster_size)
            sub_cluster = next(
                _struct.unpack_from("<H", root, i + 26)[0]
                for i in range(0, len(root), 32)
                if root[i:i + 1] == b"S" and root[i + 11] & 0x10
            )
            fh.seek(cluster_off(sub_cluster))
            subdir = fh.read(cluster_size)
            slot = next(i for i in range(0, len(subdir), 32)
                        if subdir[i] == 0x00)
            entry = bytearray(32)
            entry[0:11] = b"D       BIN"
            entry[11] = 0x20
            _struct.pack_into("<H", entry, 26, 3)
            _struct.pack_into("<I", entry, 28, cluster_size)
            fh.seek(cluster_off(sub_cluster) + slot)
            fh.write(entry)
    return {
        "deleted": {
            "f.bin": {"size": len(f_data),
                      "sha256": hashlib.sha256(f_data).hexdigest(),
                      "first_cluster": 3, "clusters": clusters},
        },
        "live": {"b.bin": {"size": len(b_data),
                           "sha256": hashlib.sha256(b_data).hexdigest()}},
        "reuse_first_cluster": reuse_first_cluster,
    }
