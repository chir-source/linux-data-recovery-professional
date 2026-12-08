"""Phase 6 tests: ext4 deleted-file recovery and partition analysis.

Every test is an integration test (marked ``integration``): real
filesystem/disk images, real deletions, byte-for-byte verification —
or an honest partial/failed result when the data is gone.
"""
import hashlib
import os
import sys

import pytest

sys.path.insert(0, str(__file__.rsplit("/", 1)[0]))

from fixtures.build_disk_image import build_gpt_disk, build_mbr_disk
from fixtures.build_ext4_image import (
    build_ext4_journal_image,
    destroy_ext4_dir_entry,
    mark_ext4_blocks_allocated,
    zero_ext4_inode_extents,
)
from fixtures.build_test_images import build_ext4_image

from app.core.ext4_scan import Ext4Volume, recover_ext4_deleted
from app.core.partitions import (
    detect_table,
    parse_gpt,
    parse_mbr,
    run_mmls,
    scan_signatures,
)
from app.core.quickscan import quick_scan_deleted, recover_files

pytestmark = pytest.mark.integration


def _recover_all(source, dest):
    found = quick_scan_deleted(source)
    return found, recover_files(source, found, dest)


# ---------------------------------------------------------------- ext4


def test_ext4_deleted_debugfs_style_recovers(tmp_path):
    """The Phase 3 case, now through the own ext4 reader (bitmap
    checked, inode-reuse checked)."""
    img = tmp_path / "ext.img"
    files = {"docs/report.txt": b"ext4 report\n" * 100,
             "data.bin": os.urandom(9000)}
    manifest = build_ext4_image(img, files, deleted=["docs/report.txt", "data.bin"])
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    by_path = {r.path: r for r in results}
    assert by_path["/docs/report.txt"].status == "successfully recovered"
    assert by_path["/docs/report.txt"].sha256 == manifest["deleted"]["docs/report.txt"]["sha256"]
    assert by_path["/data.bin"].status == "successfully recovered"
    assert by_path["/data.bin"].sha256 == manifest["deleted"]["data.bin"]["sha256"]


def test_ext4_kernel_deleted_recovers_from_journal(tmp_path):
    """A real kernel delete zeroes the inode's extent tree — fls/icat
    alone find nothing. The crafted journal holds the pre-delete
    inode and directory block, and the file recovers byte-for-byte."""
    img = tmp_path / "extj.img"
    data = b"journal rescue\n" * 200
    big = os.urandom(100 * 1024)
    manifest = build_ext4_journal_image(
        img, {"gone.txt": data, "big.bin": big}, deleted=["gone.txt", "big.bin"])
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    by_path = {r.path: r for r in results}
    assert by_path["/gone.txt"].status == "successfully recovered"
    assert by_path["/gone.txt"].sha256 == manifest["deleted"]["gone.txt"]["sha256"]
    assert by_path["/big.bin"].status == "successfully recovered"
    assert by_path["/big.bin"].sha256 == manifest["deleted"]["big.bin"]["sha256"]
    assert "journal" in (by_path["/gone.txt"].notes or "").lower()


def test_ext4_zeroed_inode_without_journal_is_failed(tmp_path):
    """Extent tree zeroed and no journal copy: the file is listed
    (its name survives in directory slack) but recovery fails with a
    clear note — never an empty or wrong file."""
    img = tmp_path / "extz.img"
    files = {"lost.txt": b"gone for good\n" * 50, "keep.txt": b"keep\n" * 10}
    build_ext4_image(img, files, deleted=["lost.txt"])
    zero_ext4_inode_extents(img, "lost.txt")
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    by_path = {r.path: r for r in results}
    assert "/lost.txt" in by_path
    assert by_path["/lost.txt"].status == "failed"
    assert not (tmp_path / "out" / "lost.txt").exists()
    assert "journal" in (by_path["/lost.txt"].notes or "").lower()


def test_ext4_blocks_reused_is_partial_not_wrong(tmp_path):
    """The deleted file's inode still points at its blocks, but the
    block bitmap says they belong to another file now: recovery stops
    instead of returning the new file's data."""
    img = tmp_path / "extr.img"
    data = os.urandom(20000)
    build_ext4_image(img, {"victim.bin": data, "keep.txt": b"k\n" * 5},
                     deleted=["victim.bin"])
    mark_ext4_blocks_allocated(img, "victim.bin")
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    by_path = {r.path: r for r in results}
    assert by_path["/victim.bin"].status in ("partially recoverable", "failed")
    if (tmp_path / "out" / "victim.bin").exists():
        # Whatever was written must be a prefix of the original, never
        # another file's bytes — and it cannot be the full file.
        got = (tmp_path / "out" / "victim.bin").read_bytes()
        assert len(got) < len(data)
        assert data.startswith(got)


def test_ext4_inode_reused_is_not_listed(tmp_path):
    """A new file takes the deleted file's inode number: the deleted
    file must not be listed as recoverable (icat on that inode would
    return the new file's data)."""
    img = tmp_path / "extreuse.img"
    build_ext4_image(img, {"old.txt": b"old\n" * 20, "keep.txt": b"k\n" * 5},
                     deleted=["old.txt"])
    # debugfs write reuses the lowest free inode — the deleted file's.
    import subprocess

    new = tmp_path / "newdata.bin"
    new.write_bytes(b"new file\n" * 20)
    subprocess.run(["debugfs", "-w", "-R", f"write {new} /new.txt", str(img)],
                   check=True, capture_output=True)
    found = quick_scan_deleted(str(img))
    assert all(f.path != "/old.txt" for f in found)


def test_ext4_dir_entry_destroyed_found_by_inode_scan(tmp_path):
    """The directory entry is wiped entirely: the file is still found
    by the inode-table scan, with its name unknown."""
    img = tmp_path / "extorphan.img"
    data = os.urandom(8000)
    build_ext4_image(img, {"orphan.bin": data, "keep.txt": b"k\n" * 5},
                     deleted=["orphan.bin"])
    destroy_ext4_dir_entry(img, "orphan.bin")
    found, results = _recover_all(str(img), str(tmp_path / "out"))
    inode_files = [f for f in found if f.name.startswith("<inode")]
    assert len(inode_files) == 1
    result = [r for r in results if r.name.startswith("<inode")][0]
    assert result.status == "successfully recovered"
    assert result.sha256 == hashlib.sha256(data).hexdigest()


def test_ext4_volume_parses_and_classifies(tmp_path):
    img = tmp_path / "extc.img"
    build_ext4_image(img, {"a.txt": b"a\n" * 10, "b.txt": b"b\n" * 10},
                     deleted=["a.txt"])
    with Ext4Volume(str(img)) as vol:
        assert vol.block_size == 4096
        assert vol.inodes_count > 0
        inodes = {i.number: i for i in vol.iter_inodes()}
        deleted = [i for i in inodes.values() if i.deleted]
        assert len(deleted) == 1
        assert deleted[0].has_data  # debugfs rm leaves the extents


# ---------------------------------------------------------------- partitions


def test_gpt_parse_matches_mmls(tmp_path):
    img = tmp_path / "gpt.img"
    manifest = build_gpt_disk(img)
    parts, which = parse_gpt(str(img))
    assert which == "primary"
    assert len(parts) == 2
    by_name = {p.name: p for p in parts}
    assert by_name["rootfs"].start_lba == 2048
    assert by_name["rootfs"].end_lba == 29999
    assert by_name["data"].start_lba == 32000
    assert by_name["data"].end_lba == 60000
    assert "Linux" in by_name["rootfs"].type_label
    mmls_parts = run_mmls(str(img))
    assert [(p.start_lba, p.end_lba) for p in mmls_parts] == [
        (p.start_lba, p.end_lba) for p in parts]


def test_gpt_backup_used_when_primary_corrupt(tmp_path):
    img = tmp_path / "gptb.img"
    build_gpt_disk(img)
    with open(img, "r+b") as f:
        f.seek(512)
        f.write(b"\x00" * 512)  # destroy the primary header only
    parts, which = parse_gpt(str(img))
    assert which == "backup"
    assert len(parts) == 2
    assert parts[0].name == "rootfs"


def test_mbr_parse_matches_mmls(tmp_path):
    img = tmp_path / "mbr.img"
    build_mbr_disk(img)
    kind, parts, detail = detect_table(str(img))
    assert kind == "mbr"
    assert len(parts) == 2
    assert parts[0].start_lba == 2048 and parts[0].end_lba == 29999
    assert parts[1].start_lba == 32000 and parts[1].end_lba == 60000
    assert "Linux" in parts[0].type_label
    mmls_parts = run_mmls(str(img))
    assert [(p.start_lba, p.end_lba) for p in mmls_parts] == [
        (p.start_lba, p.end_lba) for p in parts]


def test_detect_table_on_gpt_disk(tmp_path):
    img = tmp_path / "gpt2.img"
    build_gpt_disk(img)
    kind, parts, detail = detect_table(str(img))
    assert kind == "gpt"
    assert len(parts) == 2
    assert "primary" in detail


def _wipe_tables(path):
    """Zero the MBR and both GPT copies (primary + backup)."""
    import struct

    with open(path, "r+b") as f:
        f.seek(0)
        f.write(b"\x00" * 512)
        total = (f.seek(0, 2)) // 512
        f.seek(512)
        f.write(b"\x00" * (33 * 512))
        f.seek((total - 33) * 512)
        f.write(b"\x00" * (33 * 512))


def test_lost_partitions_found_by_signature_gpt(tmp_path):
    img = tmp_path / "gptlost.img"
    build_gpt_disk(img)
    _wipe_tables(img)
    kind, parts, detail = detect_table(str(img))
    assert kind == "none" and parts == []
    found = scan_signatures(str(img))
    assert len(found) == 2
    by_kind = {p.fs_kind: p for p in found}
    assert by_kind["ext4"].start_lba == 2048
    assert by_kind["ext4"].end_lba == 29999  # size from the superblock
    assert by_kind["fat32"].start_lba == 32000
    assert by_kind["fat32"].end_lba == 59999  # FS is 1 sector shy of the partition
    # No false positives from the FAT32 backup boot sector.
    assert all(p.fs_kind != "fat32" or p.start_lba == 32000 for p in found)


def test_lost_partitions_found_by_signature_mbr(tmp_path):
    img = tmp_path / "mbrlost.img"
    build_mbr_disk(img)
    _wipe_tables(img)
    found = scan_signatures(str(img))
    assert len(found) == 2
    by_kind = {p.fs_kind: p for p in found}
    assert by_kind["ext4"].start_lba == 2048
    assert by_kind["ntfs"].start_lba == 32000
    # No false positive from the NTFS backup boot sector at the end.
    assert all(p.fs_kind != "ntfs" or p.start_lba == 32000 for p in found)


def test_parse_mbr_rejects_bad_signature(tmp_path):
    img = tmp_path / "bad.img"
    img.write_bytes(b"\x00" * 1024)
    from app.core.partitions import PartitionError

    with pytest.raises(PartitionError):
        parse_mbr(img.read_bytes())


# ---------------------------------------------------------------- UI


def test_partition_page_finds_table_and_lost(tmp_path, qapp):
    """Headless UI: the Partition page shows the GPT table for an
    intact disk, and finds both partitions by signature after the
    table is wiped."""
    from app.ui.partitions_page import PartitionPage

    img = tmp_path / "gptui.img"
    build_gpt_disk(img)
    page = PartitionPage()
    page._set_source(str(img))
    assert page.table.rowCount() == 2
    assert "GPT" in page.table_label.text()
    assert "agrees" in page.table_label.text()
    _wipe_tables(img)
    page._set_source(str(img))
    assert page.table.rowCount() == 0
    assert "none found" in page.table_label.text()
    page._start_scan()
    assert page.worker is not None
    page.worker.wait()
    # The worker's done signal is queued to the GUI thread; call the
    # handler directly with its result for the headless check.
    from app.core.partitions import scan_signatures

    page._scan_done(scan_signatures(str(img)))
    assert page.lost_table.rowCount() == 2
    assert "2 partition(s) found" in page.status_label.text()
