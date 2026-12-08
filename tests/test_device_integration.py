"""Phase 2 integration tests: real loop device, real lsblk, real reads.

These need root and a working losetup, so they skip (rather than fail)
anywhere that is unavailable. They never touch the system disk: the only
device used is a loop device backed by a temporary image file created
in this test, detached again in teardown.
"""

import os
import shutil
import subprocess

import pytest

from app.core.devices import enumerate_devices, get_smart
from app.core.safe_reader import SafeReader, validate_destination

pytestmark = pytest.mark.integration

NEEDS_ROOT = pytest.mark.skipif(
    os.geteuid() != 0 or shutil.which("losetup") is None,
    reason="needs root + losetup",
)


def _run(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=60)


@pytest.fixture
def fat_loop(tmp_path):
    """A 32 MiB FAT32 filesystem on a loop device. Yields its /dev path."""
    image = tmp_path / "fat32.img"
    with open(image, "wb") as fh:
        fh.truncate(32 * 1024 * 1024)
    if _run("mkfs.vfat", "-F", "32", str(image)).returncode != 0:
        pytest.skip("mkfs.vfat failed")
    result = _run("losetup", "--find", "--show", str(image))
    if result.returncode != 0:
        pytest.skip(f"losetup failed: {result.stderr.strip()}")
    loop = result.stdout.strip()
    try:
        yield loop
    finally:
        _run("losetup", "-d", loop)


@NEEDS_ROOT
def test_loop_device_is_enumerated_and_readable(fat_loop):
    devices = enumerate_devices()
    paths = [d.path for d in devices]
    assert fat_loop in paths, f"{fat_loop} not in {paths}"
    dev = next(d for d in devices if d.path == fat_loop)
    assert dev.size == 32 * 1024 * 1024
    assert dev.kind == "loop"

    with SafeReader(fat_loop) as reader:
        assert reader.size == 32 * 1024 * 1024
        # FAT boot sector ends with the 0x55AA signature.
        assert reader.read_at(510, 2) == b"\x55\xaa"
        total = sum(len(chunk) for _off, chunk in reader.read_chunks())
        assert total == reader.size


@NEEDS_ROOT
def test_destination_on_loop_device_is_refused(fat_loop, tmp_path):
    mountpoint = tmp_path / "mnt"
    mountpoint.mkdir()
    mounted = _run("mount", "-o", "ro", fat_loop, str(mountpoint)).returncode == 0
    try:
        if not mounted:
            pytest.skip("could not mount loop device in this environment")
        errors = validate_destination(fat_loop, str(mountpoint / "recovered"))
        assert errors, "recovery onto the source device must be refused"
        assert any("source device" in e for e in errors)
        other = tmp_path / "elsewhere"
        other.mkdir()
        assert validate_destination(fat_loop, str(other)) == []
    finally:
        if mounted:
            _run("umount", str(mountpoint))


@NEEDS_ROOT
def test_smart_on_loop_device_does_not_crash(fat_loop):
    info = get_smart(fat_loop)
    # Loop devices have no SMART; the call must report that, not raise.
    assert info.available is False


def _find_spare_unmounted_disk():
    """A real, unmounted, non-system disk with no partitions, if one exists.

    Used only for read-only probing (size + first sector). Never mounted,
    never written to. The /dev node must actually exist: in sandboxed
    environments lsblk can list disks whose nodes are not present, and
    those are skipped, not probed.
    """
    for dev in enumerate_devices():
        if (
            dev.kind == "disk"
            and not dev.is_system
            and not dev.is_mounted
            and not dev.partitions
            and os.path.exists(dev.path)
        ):
            return dev
    return None


def test_real_unmounted_disk_is_readable_read_only():
    """End-to-end block-device read on real hardware (no loop device needed)."""
    dev = _find_spare_unmounted_disk()
    if dev is None:
        pytest.skip("no spare unmounted disk in this environment")
    with SafeReader(dev.path) as reader:
        assert reader.size == dev.size
        assert reader.size > 0
        first = reader.read_at(0, 512)
        assert len(first) == 512


def test_enumerate_devices_lists_real_disks():
    from app.core.devices import system_device_paths

    devices = enumerate_devices()
    assert len(devices) >= 1
    for dev in devices:
        assert dev.path.startswith("/dev/")
        assert dev.size > 0
    # The system disk must be flagged when it can be identified. In
    # sandboxed environments (overlay root, no /sys entry for the root
    # filesystem) no system block device is identifiable, and then no
    # device may be flagged — the two must agree, either way.
    system_paths = system_device_paths()
    if system_paths:
        assert any(d.is_system for d in devices), "no device flagged as system disk"
    else:
        assert not any(d.is_system for d in devices)
