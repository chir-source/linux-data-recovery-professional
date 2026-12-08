"""Phase 5 tests: NTFS, FAT32 and exFAT recovery improvements.

Every test here is an integration test (marked ``integration``): it
builds a real filesystem image, deletes files the way that filesystem
deletes them, and verifies recovery byte-for-byte — or verifies that
the recovery honestly reports partial/failed when the data is gone.
"""
import hashlib
import os
import sys

import pytest

sys.path.insert(0, str(__file__.rsplit("/", 1)[0]))

from fixtures.build_exfat_image import build_exfat_image
from fixtures.build_test_images import (
    build_fat32_image,
    build_fragmented_fat32_image,
    build_ntfs_fragmented_image,
    build_ntfs_image,
)

from app.core.quickscan import (
    _merge_ntfs_orphans,
    parse_fls_line,
    quick_scan_deleted,
    recover_files,
)

pytestmark = pytest.mark.integration


def _recover_all(source, dest):
    found = quick_scan_deleted(source)
    return found, recover_files(source, found, dest)


# ---------------------------------------------------------------- NTFS


def test_ntfs_parse_orphan_and_stale_directory_lines():
    orphan = parse_fls_line(
        "-/r * 64-128-2:\t$OrphanFiles/small.txt\t2026-12-08 02:44:28 (Asia)\t"
        "2026-12-08 02:44:28 (Asia)\t2026-12-08 02:44:28 (Asia)\t"
        "2026-12-08 02:44:28 (Asia)\t250\t0\t48", "ntfs")
    assert orphan is not None and orphan.deleted
    assert orphan.path == "/$OrphanFiles/small.txt"
    assert orphan.inode == "64-128-2"
    assert orphan.size == 250
    stale = parse_fls_line(
        "r/- 64:\tsmall.txt\t0000-00-00 00:00:00 (UTC)\t0000-00-00 00:00:00 (UTC)\t"
        "0000-00-00 00:00:00 (UTC)\t0000-00-00 00:00:00 (UTC)\t0\t0\t0", "ntfs")
    assert stale is not None and stale.deleted  # type2 '-' means deleted
    assert stale.size is None  # stale entries carry no metadata
    # Empty unused MFT records are not files.
    assert parse_fls_line("-/r * 16:\t$OrphanFiles/OrphanFile-16", "ntfs") is None
    # Metadata files are still skipped.
    assert parse_fls_line("r/r 0-128-1:\t$MFT", "ntfs") is None


def test_ntfs_merge_prefers_original_path_with_orphan_metadata():
    orphan = parse_fls_line(
        "-/r * 65-128-2:\t$OrphanFiles/big.bin\t2026-12-08 02:44:28 (Asia)\t"
        "2026-12-08 02:44:28 (Asia)\t2026-12-08 02:44:28 (Asia)\t"
        "2026-12-08 02:44:28 (Asia)\t204800\t0\t48", "ntfs")
    stale = parse_fls_line("r/- 65:\tbig.bin", "ntfs")
    merged = _merge_ntfs_orphans([stale, orphan])
    assert len(merged) == 1
    assert merged[0].path == "/big.bin"
    assert merged[0].inode == "65-128-2"
    assert merged[0].size == 204800


def test_ntfs_deleted_resident_and_nonresident_recover(tmp_path):
    img = tmp_path / "nt.img"
    small = b"NTFS small resident file\n" * 10
    big = os.urandom(200 * 1024)
    manifest = build_ntfs_image(
        img, {"small.txt": small, "big.bin": big},
        deleted=["small.txt", "big.bin"])
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    assert {f.path for f in found} == {"/small.txt", "/big.bin"}
    by_path = {r.path: r for r in results}
    assert by_path["/small.txt"].status == "successfully recovered"
    assert by_path["/small.txt"].sha256 == manifest["deleted"]["small.txt"]["sha256"]
    assert by_path["/big.bin"].status == "successfully recovered"
    assert by_path["/big.bin"].sha256 == manifest["deleted"]["big.bin"]["sha256"]


def test_ntfs_deleted_fragmented_file_recovers(tmp_path):
    img = tmp_path / "ntfrag.img"
    target = os.urandom(25 * 1024 * 1024)
    manifest = build_ntfs_fragmented_image(img, target)
    assert manifest["target_gaps"] >= 1  # the fixture really fragmented it
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    # b.bin and d.bin were deleted too (to make the holes); target.bin
    # is the fragmented one whose runs must survive deletion.
    by_path = {r.path: r for r in results}
    assert "/target.bin" in by_path
    assert by_path["/target.bin"].status == "successfully recovered"
    assert by_path["/target.bin"].sha256 == manifest["deleted"]["target.bin"]["sha256"]


# ---------------------------------------------------------------- FAT32


def test_fat32_contiguous_deleted_still_recovers(tmp_path):
    """Regression: the Phase 3 case, now through the own FAT reader."""
    img = tmp_path / "fat.img"
    files = {"docs/note.txt": b"hello fat\n" * 100, "data.bin": os.urandom(9000)}
    manifest = build_fat32_image(img, files, deleted=["docs/note.txt", "data.bin"])
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    by_path = {r.path: r for r in results}
    assert by_path["/docs/_ote.txt"].status == "successfully recovered"
    assert by_path["/docs/_ote.txt"].sha256 == manifest["deleted"]["docs/note.txt"]["sha256"]
    assert by_path["/_ata.bin"].status == "successfully recovered"
    assert by_path["/_ata.bin"].sha256 == manifest["deleted"]["data.bin"]["sha256"]


def test_fat32_fragmented_deleted_is_partial_not_wrong(tmp_path):
    """A fragmented deleted FAT file: icat would return full size with
    another file's bytes in the middle. The own reader stops at the
    first allocated cluster and reports partial — never wrong data."""
    img = tmp_path / "fatfrag.img"
    manifest = build_fragmented_fat32_image(img)
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    # Two deleted files share the name pattern: A ("_.bin", the file
    # deleted to free clusters 3-4) and F ("_.BIN", the fragmented one).
    by_path = {r.path: r for r in results}
    assert "/_.BIN" in by_path
    result = by_path["/_.BIN"]
    assert result.status == "partially recoverable"
    recovered = (tmp_path / "out" / "_.BIN").read_bytes()
    assert len(recovered) == 1024  # two free clusters, then B's cluster
    f_data = b"F0" * 256 + b"F1" * 256 + b"F2" * 256
    assert recovered == f_data[:1024]
    assert b"B" not in recovered
    assert "fragmented" in (result.notes or "").lower()


def test_fat32_first_cluster_reused_is_failed_not_wrong(tmp_path):
    """The deleted file's first cluster now belongs to another file:
    recovery must fail with nothing written, not return that file's data."""
    img = tmp_path / "fatreuse.img"
    build_fragmented_fat32_image(img, reuse_first_cluster=True)
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    by_path = {r.path: r for r in results}
    assert "/_.BIN" in by_path
    assert by_path["/_.BIN"].status == "failed"
    assert not (tmp_path / "out" / "_.BIN").exists()
    assert "reused" in (by_path["/_.BIN"].notes or "").lower()


# ---------------------------------------------------------------- exFAT


def test_exfat_deleted_contiguous_recovers(tmp_path):
    img = tmp_path / "ex.img"
    data = b"exFAT deleted contiguous\n" * 20
    build_exfat_image(img, files=[{"name": "keep.txt", "data": b"live\n" * 10}],
                      deleted=[{"name": "gone.txt", "data": data}])
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    assert [f.path for f in found] == ["/GONE.TXT"]
    assert results[0].status == "successfully recovered"
    assert results[0].sha256 == hashlib.sha256(data).hexdigest()


def test_exfat_deleted_fragmented_recovers(tmp_path):
    """The case TSK gets wrong: a deleted fragmented exFAT file comes
    back from icat at full size with a neighbouring file's data in the
    middle. The own scanner follows the FAT chain and recovers it
    byte-for-byte."""
    img = tmp_path / "exfrag.img"
    frag = b"F0" * 2048 + b"F1" * 2048 + b"F2" * 2048
    build_exfat_image(
        img, files=[{"name": "keep.txt", "data": b"K" * 100}],
        deleted=[{"name": "frag.bin", "data": frag, "fragmented": True},
                 {"name": "gone.txt", "data": b"G" * 500}])
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    by_path = {r.path: r for r in results}
    assert by_path["/FRAG.BIN"].status == "successfully recovered"
    assert by_path["/FRAG.BIN"].sha256 == hashlib.sha256(frag).hexdigest()
    assert by_path["/GONE.TXT"].status == "successfully recovered"
    assert by_path["/GONE.TXT"].sha256 == hashlib.sha256(b"G" * 500).hexdigest()


def test_exfat_first_cluster_reused_is_failed(tmp_path):
    img = tmp_path / "exreuse.img"
    frag = b"F0" * 2048 + b"F1" * 2048 + b"F2" * 2048
    manifest = build_exfat_image(
        img, files=[{"name": "keep.txt", "data": b"K" * 100}],
        deleted=[{"name": "frag.bin", "data": frag, "fragmented": True}])
    # A new live file takes the deleted file's first cluster, exactly
    # as a real exFAT allocator would (bitmap says it is free).
    from fixtures.build_exfat_image import ExfatImage

    first = manifest["deleted"]["frag.bin"]["first_cluster"]
    volume = ExfatImage(img)
    try:
        volume.add_file("new.bin", b"N" * 4096, clusters=[first])
    finally:
        volume.close()
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    assert [f.path for f in found] == ["/FRAG.BIN"]
    assert results[0].status == "failed"
    assert not (tmp_path / "out" / "FRAG.BIN").exists()
    assert "reused" in (results[0].notes or "").lower()


def test_exfat_live_fragmented_still_recovers_via_icat(tmp_path):
    """Regression: a live fragmented exFAT file still recovers through
    icat (TSK follows the chain for live files)."""
    img = tmp_path / "exlive.img"
    frag = b"F0" * 2048 + b"F1" * 2048 + b"F2" * 2048
    build_exfat_image(img, files=[{"name": "frag.bin", "data": frag, "fragmented": True}])
    found = quick_scan_deleted(str(img))
    assert found == []
    from app.core.quickscan import run_fls, recover_files as _recover

    live = [f for f in run_fls(str(img)) if f.path == "/FRAG.BIN"]
    assert len(live) == 1
    results = _recover(str(img), live, str(tmp_path / "out"))
    assert results[0].status == "successfully recovered"
    assert results[0].sha256 == hashlib.sha256(frag).hexdigest()
