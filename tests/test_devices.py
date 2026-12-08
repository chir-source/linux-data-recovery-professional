"""Phase 2 tests: device enumeration, mounts, system disk, SMART parsing."""

import json

import pytest

from app.core.devices import (
    Mount,
    get_smart,
    human_size,
    parse_lsblk,
    parse_mounts,
    parse_smart_json,
    system_device_paths,
)

LSBLK_SAMPLE = {
    "blockdevices": [
        {
            "name": "sda", "path": "/dev/sda", "size": 1000204886016,
            "model": "Test SSD", "serial": "ABC123", "tran": "sata",
            "rota": False, "rm": False, "type": "disk",
            "mountpoint": None, "fstype": None,
            "children": [
                {"name": "sda1", "path": "/dev/sda1", "size": 524288000,
                 "fstype": "vfat", "mountpoint": "/boot/efi", "uuid": "EFI-UUID"},
                {"name": "sda2", "path": "/dev/sda2", "size": 999680000000,
                 "fstype": "ext4", "mountpoint": "/", "uuid": "ROOT-UUID"},
            ],
        },
        {
            "name": "sdb", "path": "/dev/sdb", "size": 16000000000,
            "model": "USB Stick", "serial": "USB1", "tran": "usb",
            "rota": False, "rm": True, "type": "disk",
            "mountpoint": None, "fstype": None,
            "children": [
                {"name": "sdb1", "path": "/dev/sdb1", "size": 16000000000,
                 "fstype": "exfat", "mountpoint": None},
            ],
        },
    ]
}

MOUNTS_SAMPLE = "/dev/sda2 / ext4 rw,relatime 0 0\n/dev/sda1 /boot/efi vfat rw 0 0\n"


def test_parse_lsblk_builds_devices_and_partitions():
    mounts = parse_mounts(MOUNTS_SAMPLE)
    devices = parse_lsblk(LSBLK_SAMPLE, mounts)
    assert len(devices) == 2
    sda, sdb = devices
    assert sda.model == "Test SSD"
    assert sda.size == 1000204886016
    assert len(sda.partitions) == 2
    assert sda.partitions[1].fstype == "ext4"
    assert sda.partitions[1].mountpoint == "/"
    assert sda.is_mounted is True
    assert sda.is_system is True
    assert sda.media_type == "SSD"
    assert sdb.media_type == "USB SSD"
    assert sdb.removable is True
    assert sdb.is_system is False
    assert sdb.is_mounted is False
    assert sdb.filesystems == "exfat"


def test_parse_lsblk_uses_proc_mounts_when_lsblk_mountpoint_blank():
    # sdb1 has no mountpoint in lsblk; /proc/mounts says it is mounted.
    mounts = parse_mounts(MOUNTS_SAMPLE + "/dev/sdb1 /media/usb exfat rw 0 0\n")
    devices = parse_lsblk(LSBLK_SAMPLE, mounts)
    sdb = devices[1]
    assert sdb.partitions[0].mountpoint == "/media/usb"
    assert sdb.is_mounted is True


def test_parse_mounts_unescapes_spaces():
    mounts = parse_mounts("/dev/sdb1 /media/My\\040Drive exfat rw 0 0\n")
    assert mounts[0].mountpoint == "/media/My Drive"
    assert parse_mounts("") == []
    assert parse_mounts("garbage line\n") == []


def test_system_device_paths_from_mounts():
    mounts = parse_mounts(MOUNTS_SAMPLE)
    assert system_device_paths(mounts) == {"/dev/sda2", "/dev/sda1"}


def test_human_size():
    assert human_size(0) == "0 B"
    assert human_size(512) == "512 B"
    assert human_size(1024) == "1.0 KiB"
    assert human_size(1536) == "1.5 KiB"
    assert human_size(1073741824) == "1.0 GiB"
    assert human_size(-1) == "—"


SMART_OK = {
    "model_name": "Test SSD",
    "serial_number": "ABC123",
    "smart_status": {"passed": True},
    "temperature": {"current": 34},
    "ata_smart_attributes": {"table": [
        {"name": "Power_On_Hours", "raw": {"value": 1234}},
    ]},
    "messages": [],
}


def test_parse_smart_json_healthy():
    info = parse_smart_json(SMART_OK)
    assert info.available is True
    assert info.healthy is True
    assert info.temperature_c == 34
    assert info.power_on_hours == 1234
    assert "PASSED" in info.summary


def test_parse_smart_json_failed():
    data = dict(SMART_OK, smart_status={"passed": False})
    info = parse_smart_json(data)
    assert info.healthy is False
    assert "FAILED" in info.summary


def test_get_smart_without_smartctl(monkeypatch):
    monkeypatch.setattr("app.core.devices.shutil.which", lambda _name: None)
    info = get_smart("/dev/sda")
    assert info.available is False
    assert "not installed" in info.detail


def test_get_smart_tolerates_garbage_output(monkeypatch, tmp_path):
    fake = tmp_path / "smartctl"
    fake.write_text("#!/bin/sh\necho 'not json'\n")
    fake.chmod(0o755)
    monkeypatch.setattr("app.core.devices.shutil.which", lambda _name: str(fake))
    info = get_smart("/dev/sda")
    assert info.available is False
