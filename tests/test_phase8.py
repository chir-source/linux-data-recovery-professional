"""Phase 8 tests: disk imaging, ddrescue, verification, filesystem
metadata, SMART parsing, duplicates, hex viewer, history.
"""
import hashlib
import os
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(__file__.rsplit("/", 1)[0]))

from fixtures.build_test_images import (
    build_ext4_image,
    build_fat32_image,
    build_ntfs_image,
)
from fixtures.build_exfat_image import build_exfat_image

from app.core import imaging
from app.core.devices import parse_smart_json
from app.core.duplicates import find_duplicates
from app.core.fsinfo import describe_filesystem
from app.core.imaging import (
    ImagingError,
    _parse_ddrescue_mapfile,
    _parse_ddrescue_progress,
    create_image,
    create_image_ddrescue,
    verify_image,
)
from app.core.safe_reader import SafeReader
from app.core.sessions import SessionStore

pytestmark = pytest.mark.integration


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _src_and_dest(tmp_path, name="src.img", size_mb=4):
    src_dir = tmp_path / "src"
    out_dir = tmp_path / "out"
    src_dir.mkdir()
    out_dir.mkdir()
    src = src_dir / name
    build_ext4_image(src, {"a.txt": b"imaging test\n" * 100}, deleted=[])
    return src, out_dir / "image.img"


# ---------------------------------------------------------------- imaging


def test_create_image_byte_for_byte(tmp_path):
    src, dest = _src_and_dest(tmp_path)
    result = create_image(str(src), str(dest))
    assert result.complete
    assert result.bytes_written == src.stat().st_size
    assert result.bad_ranges == []
    assert result.sha256 == _sha256(src)
    assert dest.read_bytes() == src.read_bytes()


def test_create_image_refuses_existing_dest(tmp_path):
    src, dest = _src_and_dest(tmp_path)
    dest.write_bytes(b"existing")
    with pytest.raises(ImagingError, match="already exists"):
        create_image(str(src), str(dest))


def test_create_image_salvages_bad_sectors(tmp_path, monkeypatch):
    """A source that fails to read one 512 B sector: the imager keeps
    the good sectors, writes zeros for the bad one, and records it."""
    src, dest = _src_and_dest(tmp_path)
    bad_off = 2 * 1024 * 1024  # 2 MiB in
    original_read_at = SafeReader.read_at

    def failing_read_at(self, offset, length):
        if offset <= bad_off < offset + length:
            raise OSError("simulated read error")
        return original_read_at(self, offset, length)

    monkeypatch.setattr(SafeReader, "read_at", failing_read_at)
    result = create_image(str(src), str(dest))
    assert result.complete
    assert len(result.bad_ranges) == 1
    assert result.bad_ranges[0].offset == bad_off
    assert result.bad_ranges[0].length == 512
    assert result.bad_bytes == 512
    data = dest.read_bytes()
    assert data[bad_off:bad_off + 512] == bytes(512)
    assert data[:bad_off] == src.read_bytes()[:bad_off]
    assert data[bad_off + 512:] == src.read_bytes()[bad_off + 512:]


def test_create_image_cancel(tmp_path):
    src, dest = _src_and_dest(tmp_path)
    cancel = threading.Event()
    cancel.set()  # cancel immediately: nothing (or almost nothing) written
    result = create_image(str(src), str(dest), cancel=cancel)
    assert not result.complete
    assert result.bytes_written < result.bytes_total


def test_verify_image_match_and_mismatch(tmp_path):
    src, dest = _src_and_dest(tmp_path)
    create_image(str(src), str(dest))
    result = verify_image(str(src), str(dest))
    assert result.match
    assert result.source_sha256 == result.image_sha256 == _sha256(src)
    assert result.mismatches == []
    # Tamper with one byte in the image.
    with open(dest, "r+b") as f:
        f.seek(1000)
        f.write(b"\xFF")
    result = verify_image(str(src), str(dest))
    assert not result.match
    assert len(result.mismatches) == 1
    assert result.mismatches[0].offset == 0  # chunk-granular (1 MiB chunk)


def test_verify_image_bad_area_is_zeros(tmp_path, monkeypatch):
    """Source unreadable in one sector, image has zeros there: the
    verification passes and reports the verified bad area."""
    src, dest = _src_and_dest(tmp_path)
    bad_off = 1024 * 512
    original_read_at = SafeReader.read_at

    def failing_read_at(self, offset, length):
        if offset <= bad_off < offset + length:
            raise OSError("simulated read error")
        return original_read_at(self, offset, length)

    monkeypatch.setattr(SafeReader, "read_at", failing_read_at)
    create_image(str(src), str(dest))
    result = verify_image(str(src), str(dest))
    assert result.match
    assert result.bad_areas_verified == 512
    assert result.mismatches == []


def test_ddrescue_mapfile_parsing(tmp_path):
    mapfile = tmp_path / "test.map"
    mapfile.write_text(
        "# Mapfile. Created by GNU ddrescue version 1.27\n"
        "# Command line: ddrescue -d -f -r3 /dev/x /tmp/y /tmp/y.map\n"
        "# Start time:   2026-12-08 10:00:00\n"
        "# Current time: 2026-12-08 10:00:01\n"
        "# Copying non-tried blocks... Pass 1 (forwards)\n"
        "# current_pos  current_status  current_pass\n"
        "0x00000000  0x00100000  +\n"
        "0x00100000  0x00000200  -\n"
        "0x00100200  0x00000E00  +\n"
        "0x00200000  0x00001000  ?\n"
    )
    bad = _parse_ddrescue_mapfile(str(mapfile))
    assert len(bad) == 2
    assert bad[0].offset == 0x100000 and bad[0].length == 0x200
    assert bad[1].offset == 0x200000 and bad[1].length == 0x1000


def test_ddrescue_progress_parsing():
    assert _parse_ddrescue_progress(
        "rescued:  12345 kB,  errsize:    0 B,  current rate:   1234 kB/s") == 12_345_000
    assert _parse_ddrescue_progress(
        "rescued:   123 MB,  errsize:  512 B,  average rate:  123 MB/s") == 123_000_000
    assert _parse_ddrescue_progress("ipos:    12345 kB, non-trimmed:    0 B") is None


def test_ddrescue_images_a_file(tmp_path):
    src, dest = _src_and_dest(tmp_path)
    result = create_image_ddrescue(str(src), str(dest))
    assert result.complete
    assert result.method == "ddrescue"
    assert result.bad_ranges == []
    assert dest.read_bytes() == src.read_bytes()
    assert Path(str(dest) + ".map").exists()


# ---------------------------------------------------------------- fsinfo


def _rows_dict(source: str) -> dict:
    return dict(describe_filesystem(source))


def test_fsinfo_ext4(tmp_path):
    img = tmp_path / "e.img"
    build_ext4_image(img, {"a.txt": b"x"}, deleted=[])
    rows = _rows_dict(str(img))
    assert rows["Filesystem"].startswith("ext4")
    assert rows["Block size"] == "4096 bytes"
    assert rows["Inodes"].startswith("16384")
    assert rows["Journal"] == "yes (inode 8)"
    assert "has journal" in rows["Compat features"]
    assert "extents" in rows["Incompat features"]


def test_fsinfo_fat32(tmp_path):
    img = tmp_path / "f.img"
    build_fat32_image(img, {"a.txt": b"x"}, deleted=[])
    rows = _rows_dict(str(img))
    assert rows["Filesystem"].startswith("FAT32")
    assert rows["Bytes per sector"] == "512"
    assert rows["FAT copies"] == "2"


def test_fsinfo_ntfs(tmp_path):
    img = tmp_path / "n.img"
    build_ntfs_image(img, {"a.txt": b"x"}, deleted=[])
    rows = _rows_dict(str(img))
    assert rows["Filesystem"].startswith("NTFS")
    assert rows["Bytes per sector"] == "512"
    assert rows["MFT record size"] == "1024 bytes"


def test_fsinfo_exfat(tmp_path):
    img = tmp_path / "x.img"
    build_exfat_image(img, [{"name": "a.txt", "data": b"x"}])
    rows = _rows_dict(str(img))
    assert rows["Filesystem"].startswith("exFAT")
    assert rows["Bytes per sector"] == "512"
    assert rows["Root directory cluster"] == "5"


def test_fsinfo_unknown(tmp_path):
    img = tmp_path / "u.img"
    img.write_bytes(os.urandom(4096))
    rows = _rows_dict(str(img))
    assert rows["Filesystem"] == "Unknown / no filesystem"


def test_ext_journal_flag_comes_from_compat(tmp_path):
    """Regression (Phase 8): the journal flag is a COMPAT feature
    (superblock offset 92), not incompat 0x0004 (which is RECOVER).
    A clean ext3 must be labelled ext3, not ext2."""
    from app.core.filesystems import identify_from_bytes

    img = tmp_path / "e3.img"
    build_ext4_image(img, {"a.txt": b"x"}, deleted=[])
    data = bytearray(img.read_bytes())
    # Turn the ext4 image into an ext3: clear the extents bit
    # (incompat 0x0040) and keep the journal (compat 0x0004).
    incompat = int.from_bytes(data[1120:1124], "little") & ~0x0040
    data[1120:1124] = incompat.to_bytes(4, "little")
    info = identify_from_bytes(bytes(data[:4096]))
    assert info.kind == "ext3"
    assert info.details["has_journal"] is True
    assert info.details["has_extents"] is False
    # And the unmodified image is ext4.
    info4 = identify_from_bytes(img.read_bytes()[:4096])
    assert info4.kind == "ext4"


# ---------------------------------------------------------------- SMART


def test_parse_smart_json_ata():
    data = {
        "device": {"name": "/dev/sda", "type": "sat"},
        "model_name": "Test HDD",
        "serial_number": "WD-1234",
        "smart_status": {"passed": True},
        "temperature": {"current": 41},
        "ata_smart_attributes": {"table": [
            {"name": "Power_On_Hours", "value": 100, "worst": 100,
             "thresh": 0, "raw": {"value": 1234}, "flags": {"prefailure": False}},
            {"name": "Reallocated_Sector_Ct", "value": 100, "worst": 100,
             "thresh": 36, "raw": {"value": 0}, "flags": {"prefailure": True}},
            {"name": "Current_Pending_Sector", "value": 1, "worst": 1,
             "thresh": 0, "raw": {"value": 5}, "flags": {"prefailure": True}},
        ]},
    }
    info = parse_smart_json(data)
    assert info.available and info.healthy is True
    assert info.temperature_c == 41
    assert info.power_on_hours == 1234
    assert len(info.attributes) == 3
    pending = [a for a in info.attributes if a.name == "Current_Pending_Sector"][0]
    assert pending.raw == "5"
    assert pending.failing is False  # value 1 > thresh 0


def test_parse_smart_json_nvme():
    data = {
        "device": {"name": "/dev/nvme0n1", "type": "nvme"},
        "model_name": "Test NVMe",
        "serial_number": "NVME-1",
        "smart_status": {"passed": True},
        "temperature": {"current": 38},
        "nvme_smart_health_log": {
            "percentage_used": 12,
            "media_errors": 0,
            "data_units_read": 123456,
            "data_units_written": 654321,
        },
    }
    info = parse_smart_json(data)
    assert info.available and info.healthy is True
    assert info.temperature_c == 38
    names = [a.name for a in info.attributes]
    assert "Percentage used" in names and "Media errors" in names


def test_parse_smart_json_failing():
    data = {
        "smart_status": {"passed": False},
        "ata_smart_attributes": {"table": [
            {"name": "Reallocated_Sector_Ct", "value": 10, "worst": 10,
             "thresh": 36, "raw": {"value": 999}, "flags": {"prefailure": True}},
        ]},
    }
    info = parse_smart_json(data)
    assert info.healthy is False
    assert info.attributes[0].failing is True


# ---------------------------------------------------------------- duplicates


def test_find_duplicates(tmp_path):
    root = tmp_path / "recovered"
    root.mkdir()
    (root / "a.txt").write_bytes(b"same content\n" * 10)
    (root / "b.txt").write_bytes(b"same content\n" * 10)
    (root / "c.txt").write_bytes(b"different content\n" * 10)
    (root / "sub").mkdir()
    (root / "sub" / "d.txt").write_bytes(b"same content\n" * 10)
    (root / "empty1").write_bytes(b"")
    (root / "empty2").write_bytes(b"")
    result = find_duplicates(str(root))
    assert result.files_scanned == 6
    assert len(result.groups) == 2
    big = result.groups[0]
    assert big.count == 3
    assert big.wasted_bytes == big.size * 2
    assert {Path(p).name for p in big.paths} == {"a.txt", "b.txt", "d.txt"}
    empty = result.groups[1]
    assert empty.size == 0 and empty.count == 2


def test_find_duplicates_no_duplicates(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    (root / "a").write_bytes(b"one")
    (root / "b").write_bytes(b"two")
    result = find_duplicates(str(root))
    assert result.groups == [] and result.files_scanned == 2


# ---------------------------------------------------------------- UI


def test_hex_viewer_shows_bytes(qapp):
    from app.ui.hex_viewer import HexViewerDialog, hex_dump

    data = bytes(range(256))
    assert hex_dump(data[:16]).startswith("00000000  00 01 02 03")
    dialog = HexViewerDialog(None, "Hex test",
                             lambda off, length: data[off:off + length],
                             len(data))
    assert "00 01 02 03" in dialog.view.toPlainText()
    dialog.next_button.click()
    assert "Bytes 512" not in dialog.info_label.text()
    assert dialog.info_label.text().startswith("Bytes 0–256")
    dialog.close()


def test_history_delete_session(tmp_path):
    store = SessionStore(tmp_path / "h.db")
    s1 = store.create_session("scan one", "/tmp/a.img", "image", "quick")
    s2 = store.create_session("scan two", "/tmp/b.img", "image", "deep")
    from app.core.sessions import FoundFile

    store.add_found_files(s1.id, [FoundFile(path="/x.txt", name="x.txt")])
    assert len(store.list_sessions()) == 2
    store.delete_session(s1.id)
    remaining = store.list_sessions()
    assert len(remaining) == 1 and remaining[0].id == s2.id
    assert store.list_found_files(s1.id) == []
    store.close()


def test_imaging_page_images_a_file(qapp, tmp_path):
    """Headless UI: the Imaging page images a test file and reports
    its SHA-256 and zero bad sectors."""
    from PySide6.QtWidgets import QApplication

    from app.ui.imaging_page import ImagingPage

    src, dest = _src_and_dest(tmp_path)
    page = ImagingPage()
    page._set_source(str(src))
    page.dest = str(dest)
    page.dest_label.setText(f"Image file: {dest}")
    page._update_start_button()
    assert page.start_button.isEnabled()
    page._start_imaging()
    assert page.worker is not None
    page.worker.wait()
    # The worker's done signal is queued to the GUI thread; deliver it.
    QApplication.processEvents()
    assert page.result is not None
    assert page.result.complete
    assert page.result.bad_ranges == []
    assert "No bad sectors found." in page.result_label.text()
    assert "SHA-256:" in page.result_label.text()
    assert page.verify_button.isEnabled()
    page.close()


def test_imaging_page_is_real(qapp):
    """Phase 8: the Disk Imaging nav entry opens the real page."""
    from app.ui.imaging_page import ImagingPage
    from app.ui.main_window import MainWindow

    window = MainWindow()
    try:
        window.nav.setCurrentRow(5)  # Disk Imaging
        assert isinstance(window.stack.currentWidget(), ImagingPage)
    finally:
        window.close()
