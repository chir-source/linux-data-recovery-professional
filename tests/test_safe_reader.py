"""Phase 2 tests: SafeReader (read-only) and destination guard."""

import hashlib
import os
import time

import pytest

from app.core.devices import Mount
from app.core.safe_reader import (
    NeedsConfirmationError,
    SafeReader,
    SafeReaderError,
    source_warnings,
    validate_destination,
)

FAKE_MOUNTS = [
    Mount("/dev/sda1", "/", "ext4"),
    Mount("/dev/sda2", "/home", "ext4"),
    Mount("/dev/sdb1", "/media/usb", "exfat"),
]
FAKE_SYSTEM = {"/dev/sda1", "/dev/sda2"}


def _make_image(path, size=3 * 1024 * 1024):
    data = bytes(range(256)) * (size // 256)
    path.write_bytes(data)
    return data


def test_read_at_and_chunks_match_file(tmp_path):
    image = tmp_path / "test.img"
    data = _make_image(image)
    with SafeReader(str(image), mounts=[], system_devices=set()) as reader:
        assert reader.size == len(data)
        assert reader.read_at(0, 10) == data[:10]
        assert reader.read_at(len(data) - 5, 10) == data[-5:]
        assert reader.read_at(len(data), 10) == b""
        chunks = b"".join(chunk for _off, chunk in reader.read_chunks(chunk_size=1024 * 1024))
        assert chunks == data
        assert hashlib.sha256(chunks).hexdigest() == hashlib.sha256(data).hexdigest()


def test_reader_is_read_only(tmp_path):
    image = tmp_path / "test.img"
    _make_image(image)
    mtime_before = image.stat().st_mtime_ns
    with SafeReader(str(image), mounts=[], system_devices=set()) as reader:
        with pytest.raises(OSError):
            os.write(reader._fd, b"x")
        reader.read_at(0, 100)
    assert image.stat().st_mtime_ns == mtime_before


def test_open_nonexistent_and_directory(tmp_path):
    with pytest.raises(SafeReaderError):
        SafeReader(str(tmp_path / "nope.img"), mounts=[], system_devices=set()).open()
    with pytest.raises(SafeReaderError):
        SafeReader(str(tmp_path), mounts=[], system_devices=set()).open()


def test_mounted_source_needs_confirmation(tmp_path):
    image = tmp_path / "test.img"
    _make_image(image)
    mounts = [Mount(str(image), "/media/test", "vfat")]
    with pytest.raises(NeedsConfirmationError) as excinfo:
        SafeReader(str(image), mounts=mounts, system_devices=set())
    assert any("mounted" in w for w in excinfo.value.warnings)
    # With explicit confirmation it opens.
    with SafeReader(str(image), confirm_mounted=True, mounts=mounts, system_devices=set()) as r:
        assert r.size == 3 * 1024 * 1024


def test_system_source_needs_confirmation():
    warnings = source_warnings("/dev/sda1", FAKE_MOUNTS, FAKE_SYSTEM)
    assert any("running system" in w for w in warnings)
    with pytest.raises(NeedsConfirmationError):
        SafeReader("/dev/sda1", mounts=FAKE_MOUNTS, system_devices=FAKE_SYSTEM)
    # Mounted but non-system device: only the mounted warning, no system one.
    warnings = source_warnings("/dev/sdb1", FAKE_MOUNTS, FAKE_SYSTEM)
    assert any("mounted" in w for w in warnings)
    assert not any("running system" in w for w in warnings)
    # Unmounted, non-system device: no warnings.
    assert source_warnings("/dev/sdc1", FAKE_MOUNTS, FAKE_SYSTEM) == []


def test_validate_destination_image_source(tmp_path):
    image = tmp_path / "source.img"
    _make_image(image, size=1024)
    # Same file as destination: refused.
    assert validate_destination(str(image), str(image), mounts=[]) != []
    # The image's own folder: refused (a recovered file could overwrite it).
    assert validate_destination(str(image), str(tmp_path), mounts=[]) != []
    # A new subfolder next to the image: allowed (it does not exist yet).
    assert validate_destination(str(image), str(tmp_path / "out"), mounts=[]) == []
    # Different folder: allowed.
    other = tmp_path / "recovered"
    other.mkdir()
    assert validate_destination(str(image), str(other), mounts=[]) == []
    # Destination whose parent is missing: refused.
    assert validate_destination(str(image), str(tmp_path / "missing" / "deep"), mounts=[]) != []
    # Missing source: refused.
    assert validate_destination(str(tmp_path / "gone.img"), str(other), mounts=[]) != []


def test_validate_destination_same_partition_refused(tmp_path):
    # Block-device logic is exercised on a real loop device in the
    # integration test; here we check the pure mount-matching helper
    # through a destination whose device cannot be determined.
    from app.core.safe_reader import _device_holding_path

    assert _device_holding_path("/media/usb/out", FAKE_MOUNTS) == "/dev/sdb1"
    assert _device_holding_path("/home/user/out", FAKE_MOUNTS) == "/dev/sda2"
    # "/" matches everything not mounted elsewhere (the root device holds it).
    assert _device_holding_path("/nowhere/out", FAKE_MOUNTS) == "/dev/sda1"
    assert _device_holding_path("/nowhere/out", []) is None
