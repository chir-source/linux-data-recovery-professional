"""Phase 3 tests: fls parsing (recorded real output) + real recovery.

The parse tests use lines copied from actual ``fls`` runs made during
development (ext4 + FAT32 + NTFS images, 2026-12-08). The integration
tests build fresh images, delete files, scan, recover and verify
byte-for-byte — they skip when the needed tools are unavailable.
"""

import hashlib
import shutil

import pytest

from app.core.filesystems import identify_source
from app.core.quickscan import parse_fls_line, quick_scan_deleted, recover_files
from fixtures.build_test_images import (
    build_ext4_image,
    build_fat32_image,
    build_ntfs_image,
)

pytestmark = pytest.mark.integration


def test_parse_fls_live_and_deleted_ext4():
    live = parse_fls_line("r/r 13:\tdocs/keep.txt\t2026-12-07 23:21:34 (Asia)\t2026-12-07 23:21:34 (Asia)\t2026-12-07 23:21:34 (Asia)\t2026-12-07 23:21:34 (Asia)\t8\t0\t0", "ext4")
    assert live is not None
    assert live.path == "/docs/keep.txt" and live.name == "keep.txt"
    assert live.inode == "13" and live.size == 8
    assert live.deleted is False and live.is_dir is False

    deleted = parse_fls_line("r/r * 14:\tdocs/report.txt\t2026-12-07 23:21:34 (Asia)\t2026-12-07 23:21:34 (Asia)\t2026-12-07 23:21:34 (Asia)\t2026-12-07 23:21:34 (Asia)\t32\t0\t0", "ext4")
    assert deleted is not None
    assert deleted.deleted is True and deleted.size == 32
    assert deleted.notes is None  # ext4 keeps the full name


def test_parse_fls_directory_and_virtual_entries_skipped():
    assert parse_fls_line("d/d 12:\tdocs", "ext4").is_dir is True
    assert parse_fls_line("V/V 16385:\t$OrphanFiles", "ext4") is None
    assert parse_fls_line("v/v 2064355:\t$MBR", "fat32") is None
    assert parse_fls_line("r/r 3:\tTESTFAT     (Volume Label Entry)", "fat32") is None
    assert parse_fls_line("not a fls line at all", "ext4") is None
    assert parse_fls_line("", "ext4") is None


def test_parse_fls_fat_deleted_first_character_lost():
    found = parse_fls_line("r/r * 4:\t_ote.txt\t2026-12-07 23:22:02 (Asia)\t2026-12-07 00:00:00 (Asia)\t0000-00-00 00:00:00 (UTC)\t2026-12-07 23:22:02 (Asia)\t34\t0\t0", "fat32")
    assert found is not None
    assert found.name == "_ote.txt"  # shown as found — never guessed
    assert found.notes is not None and "0xE5" in found.notes


def test_parse_fls_ntfs_inode_format():
    found = parse_fls_line("r/r 64-128-2:\thello.txt", "ntfs")
    assert found is not None
    assert found.inode == "64-128-2"  # passed to icat verbatim
    assert parse_fls_line("r/r 4-128-1:\t$AttrDef", "ntfs") is None


def _needs(*tools):
    missing = [t for t in tools if shutil.which(t) is None]
    return pytest.mark.skipif(bool(missing), reason=f"missing tools: {', '.join(missing)}")


FAT_FILES = {
    "docs/note.txt": b"FAT deleted file content\nLine two\n",
    "docs/keep.txt": b"FAT keep me\n",
    "data.bin": bytes(range(256)) * 12,
}
EXT_FILES = {
    "docs/report.txt": b"Hello deleted world\nSecond line\n",
    "docs/keep.txt": b"KEEP ME\n",
    "photos/img.bin": bytes(range(256)) * 20,
}


@_needs("fls", "icat", "mkfs.vfat", "mcopy", "mmd", "mdel")
def test_fat32_deleted_files_recovered_byte_for_byte(tmp_path):
    image = tmp_path / "fat32.img"
    manifest = build_fat32_image(image, FAT_FILES, deleted=["docs/note.txt", "data.bin"])
    assert identify_source(str(image)).kind == "fat32"

    found = quick_scan_deleted(str(image))
    by_path = {f.path: f for f in found}
    # FAT shows every deleted name with its first character lost.
    assert "/docs/_ote.txt" in by_path
    assert "/_ata.bin" in by_path
    assert by_path["/docs/_ote.txt"].size == len(FAT_FILES["docs/note.txt"])

    dest = tmp_path / "recovered"
    results = recover_files(str(image), found, str(dest))
    assert all(r.status == "successfully recovered" for r in results)
    for rel, info in manifest["deleted"].items():
        # Recovered name differs by the lost first character.
        parts = rel.split("/")
        parts[-1] = "_" + parts[-1][1:]
        recovered = dest.joinpath(*parts)
        data = recovered.read_bytes()
        assert len(data) == info["size"]
        assert hashlib.sha256(data).hexdigest() == info["sha256"]


@_needs("fls", "icat", "mke2fs", "debugfs")
def test_ext4_deleted_files_recovered_byte_for_byte(tmp_path):
    image = tmp_path / "ext4.img"
    manifest = build_ext4_image(image, EXT_FILES, deleted=["docs/report.txt"])
    assert identify_source(str(image)).kind == "ext4"

    found = quick_scan_deleted(str(image))
    assert [f.path for f in found] == ["/docs/report.txt"]
    assert found[0].size == len(EXT_FILES["docs/report.txt"])

    dest = tmp_path / "recovered"
    results = recover_files(str(image), found, str(dest))
    assert results[0].status == "successfully recovered"
    recovered = dest / "docs/report.txt"
    assert hashlib.sha256(recovered.read_bytes()).hexdigest() == manifest["deleted"]["docs/report.txt"]["sha256"]


@_needs("fls", "icat", "mkntfs", "ntfscp")
def test_ntfs_live_files_listed_and_recovered(tmp_path):
    image = tmp_path / "ntfs.img"
    files = {"hello.txt": b"NTFS hello file\n", "keep.txt": b"NTFS keep me\n"}
    build_ntfs_image(image, files)
    assert identify_source(str(image)).kind == "ntfs"

    # No files were deleted in this fixture, so a deleted-only scan is empty.
    assert quick_scan_deleted(str(image)) == []
    from app.core.quickscan import run_fls
    live = [f for f in run_fls(str(image)) if not f.deleted and not f.is_dir]
    assert {f.name for f in live} == {"hello.txt", "keep.txt"}
    dest = tmp_path / "recovered"
    results = recover_files(str(image), live, str(dest))
    assert all(r.status == "successfully recovered" for r in results)
    assert (dest / "hello.txt").read_bytes() == files["hello.txt"]


@_needs("fls", "icat", "mke2fs", "debugfs")
def test_quick_scan_page_finds_deleted_file(qapp, tmp_path):
    """The real Quick Scan page, driven headlessly, finds the deleted file."""
    import time

    from PySide6.QtWidgets import QApplication

    from app.ui.quickscan_page import QuickScanPage

    image = tmp_path / "ext4.img"
    build_ext4_image(image, EXT_FILES, deleted=["docs/report.txt"])
    page = QuickScanPage()
    try:
        assert not page.scan_button.isEnabled()
        page._set_source(str(image), "image")
        assert "ext4" in page.fs_label.text().lower()
        assert page.scan_button.isEnabled()
        page._start_scan()
        deadline = time.time() + 15
        while page.worker is not None and page.worker.isRunning() and time.time() < deadline:
            QApplication.processEvents()
            time.sleep(0.05)
        QApplication.processEvents()
        assert [f.path for f in page.found] == ["/docs/report.txt"]
        assert "1 deleted file(s) shown, 0 ignored by the size filter" in page.status_label.text()
    finally:
        page.close()
