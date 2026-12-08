"""Storage device enumeration and health information.

Sources, in order of trust:
- ``lsblk --json`` for devices, partitions, sizes, models, transports.
- ``/proc/mounts`` for mount status (never trust lsblk's mountpoint alone).
- ``/sys/dev/block`` for mapping a filesystem's major:minor to its device
  (used to identify the system disk, including under overlay / dm).
- ``smartctl --json`` for SMART health, when available.

Nothing in this module writes to any device. SMART is queried read-only
(``smartctl -i -H -A`` performs no destructive operation). A device that
does not support SMART (loop devices, many virtual disks) reports
``smart_available=False`` instead of failing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .logging_config import get_logger

log = get_logger(__name__)

LSBLK_FIELDS = "NAME,PATH,SIZE,MODEL,SERIAL,TRAN,ROTA,RM,TYPE,MOUNTPOINT,FSTYPE,UUID,LABEL,PARTUUID,RO"


@dataclass
class Mount:
    device: str
    mountpoint: str
    fstype: str
    options: str = ""


@dataclass
class Partition:
    name: str
    path: str
    size: int
    fstype: str | None = None
    mountpoint: str | None = None
    uuid: str | None = None
    label: str | None = None
    partuuid: str | None = None

    @property
    def is_mounted(self) -> bool:
        return bool(self.mountpoint)


@dataclass
class SmartAttribute:
    """One SMART attribute (ATA) or health-log value (NVMe)."""

    name: str
    value: str
    worst: str | None = None
    threshold: str | None = None
    raw: str | None = None
    failing: bool = False


@dataclass
class SmartInfo:
    available: bool
    healthy: bool | None = None
    model: str | None = None
    serial: str | None = None
    temperature_c: int | None = None
    power_on_hours: int | None = None
    detail: str = ""
    # Full attribute table (Phase 8 detail view). Empty when smartctl
    # gave no attributes (e.g. a device that only reports health).
    attributes: list[SmartAttribute] = field(default_factory=list)

    @property
    def summary(self) -> str:
        if not self.available:
            return f"SMART not available: {self.detail or 'unsupported device'}"
        if self.healthy is None:
            return f"SMART status unknown ({self.detail})".strip()
        status = "PASSED" if self.healthy else "FAILED — consider professional recovery"
        extra = []
        if self.temperature_c is not None:
            extra.append(f"{self.temperature_c} °C")
        if self.power_on_hours is not None:
            extra.append(f"{self.power_on_hours} h powered on")
        return status + (f" ({', '.join(extra)})" if extra else "")


@dataclass
class Device:
    name: str
    path: str
    size: int
    model: str | None = None
    serial: str | None = None
    transport: str | None = None  # sata, usb, nvme, virtio, …
    removable: bool = False
    rotational: bool | None = None  # True = HDD, False = SSD/flash, None = unknown
    kind: str = "disk"  # disk, loop, part, rom, …
    readonly: bool = False
    partitions: list[Partition] = field(default_factory=list)
    smart: SmartInfo | None = None
    is_system: bool = False

    @property
    def mountpoints(self) -> list[str]:
        return [p.mountpoint for p in self.partitions if p.mountpoint]

    @property
    def is_mounted(self) -> bool:
        return bool(self.mountpoints)

    @property
    def filesystems(self) -> str:
        fs = sorted({p.fstype for p in self.partitions if p.fstype})
        return ", ".join(fs) if fs else "—"

    @property
    def media_type(self) -> str:
        if self.kind == "loop":
            return "Loop / image"
        if self.transport == "nvme":
            return "NVMe SSD"
        if self.transport == "usb":
            return "USB SSD" if self.rotational is False else "USB HDD"
        if self.rotational is True:
            return "HDD"
        if self.rotational is False:
            return "SSD"
        return self.kind.upper()


def human_size(size: int) -> str:
    """Format a byte count the way a user expects (1024-based)."""
    if size < 0:
        return "—"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"  # pragma: no cover


# ---------------------------------------------------------------- mounts

def _unescape_mount_field(value: str) -> str:
    return value.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\\\", "\\")


def parse_mounts(text: str) -> list[Mount]:
    mounts: list[Mount] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        mounts.append(
            Mount(
                device=_unescape_mount_field(parts[0]),
                mountpoint=_unescape_mount_field(parts[1]),
                fstype=parts[2],
                options=parts[3] if len(parts) > 3 else "",
            )
        )
    return mounts


def get_mounts(mounts_path: str = "/proc/mounts") -> list[Mount]:
    try:
        return parse_mounts(Path(mounts_path).read_text(encoding="utf-8"))
    except OSError as exc:
        log.warning("Could not read %s: %s", mounts_path, exc)
        return []


def _device_for_dev_t(major: int, minor: int) -> str | None:
    """Map a (major, minor) device number to a /dev path via /sys."""
    link = Path(f"/sys/dev/block/{major}:{minor}")
    try:
        target = os.readlink(link)
    except OSError:
        return None
    # target looks like ../../block/vda/vda1 or ../../devices/.../block/sda
    match = re.search(r"block/([^/]+)$", target)
    if not match:
        return None
    return f"/dev/{match.group(1)}"


def system_device_paths(mounts: list[Mount] | None = None) -> set[str]:
    """Device paths holding the running system (/, /home, /boot, /boot/efi).

    Handles plain devices, device-mapper and overlay mounts: for overlay
    the source is not a device, so the major:minor of the mountpoint's
    filesystem is resolved through /sys instead.
    """
    mounts = mounts if mounts is not None else get_mounts()
    system_mounts = {"/", "/home", "/boot", "/boot/efi", "/var"}
    devices: set[str] = set()
    by_mountpoint = {m.mountpoint: m for m in mounts}
    for point in system_mounts:
        mount = by_mountpoint.get(point)
        if mount is None:
            continue
        source = mount.device
        if source.startswith("/dev/"):
            # Strip overlay-style suffixes such as "[/path]" if present.
            devices.add(source.split("[")[0])
            continue
        # Non-device source (overlay, tmpfs, …): resolve via st_dev.
        try:
            st = os.stat(point)
            dev_path = _device_for_dev_t(os.major(st.st_dev), os.minor(st.st_dev))
        except OSError:
            dev_path = None
        if dev_path:
            devices.add(dev_path)
    return devices


# ---------------------------------------------------------------- lsblk

def _partition_from_lsblk(node: dict) -> Partition:
    return Partition(
        name=node.get("name", ""),
        path=node.get("path") or f"/dev/{node.get('name', '')}",
        size=int(node.get("size") or 0),
        fstype=node.get("fstype"),
        mountpoint=node.get("mountpoint"),
        uuid=node.get("uuid"),
        label=node.get("label"),
        partuuid=node.get("partuuid"),
    )


def parse_lsblk(data: dict, mounts: list[Mount] | None = None) -> list[Device]:
    """Build Device objects from ``lsblk --json`` output.

    Mount status is taken from /proc/mounts where lsblk leaves it blank:
    a partition is mounted if any mount entry names its device path.
    """
    mounts = mounts if mounts is not None else get_mounts()
    mounted_by_device = {m.device: m.mountpoint for m in mounts}
    system_devices = system_device_paths(mounts)

    devices: list[Device] = []
    for node in data.get("blockdevices", []):
        kind = node.get("type", "disk")
        partitions: list[Partition] = []
        for child in node.get("children") or []:
            part = _partition_from_lsblk(child)
            if not part.mountpoint:
                part.mountpoint = mounted_by_device.get(part.path)
            partitions.append(part)
        # A top-level entry can itself be a partition (e.g. dm devices).
        path = node.get("path") or f"/dev/{node.get('name', '')}"
        device = Device(
            name=node.get("name", ""),
            path=path,
            size=int(node.get("size") or 0),
            model=node.get("model"),
            serial=node.get("serial"),
            transport=node.get("tran"),
            removable=bool(node.get("rm")),
            rotational=node.get("rota"),
            kind=kind,
            readonly=bool(node.get("ro")),
            partitions=partitions,
        )
        # The device itself is the system disk if it, or any of its
        # partitions, holds the system — compare both the device path and
        # the partition paths, and the parent disk of a system partition.
        device_paths = {path, *(p.path for p in partitions)}
        device.is_system = bool(device_paths & system_devices) or any(
            _parent_disk(p.path) in system_devices for p in partitions
        )
        # A partition-type entry that is itself mounted counts as mounted.
        if kind == "part" and not partitions:
            mp = node.get("mountpoint") or mounted_by_device.get(path)
            if mp:
                partitions.append(
                    Partition(name=device.name, path=path, size=device.size,
                              fstype=node.get("fstype"), mountpoint=mp)
                )
                device.partitions = partitions
        devices.append(device)
    return devices


def _parent_disk(partition_path: str) -> str:
    """e.g. /dev/sda1 -> /dev/sda, /dev/nvme0n1p2 -> /dev/nvme0n1, /dev/vdc1 -> /dev/vdc."""
    match = re.match(r"^(.*?)(?:p?\d+)$", partition_path)
    return match.group(1) if match else partition_path


def enumerate_devices() -> list[Device]:
    """List all block devices. Returns [] (and logs) if lsblk fails."""
    lsblk = shutil.which("lsblk")
    if lsblk is None:
        log.error("lsblk not found — cannot enumerate devices")
        return []
    try:
        result = subprocess.run(
            [lsblk, "--json", "--bytes", "--output", LSBLK_FIELDS],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.error("lsblk failed: %s", exc)
        return []
    if result.returncode != 0:
        log.error("lsblk exited %s: %s", result.returncode, result.stderr.strip())
        return []
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        log.error("lsblk output was not valid JSON: %s", exc)
        return []
    return parse_lsblk(data)


# ---------------------------------------------------------------- SMART

def parse_smart_json(data: dict) -> SmartInfo:
    """Parse ``smartctl --json=c -i -H -A`` output (tolerant of partial data)."""
    messages = data.get("messages") or []
    detail = "; ".join(m.get("string", "") for m in messages if m.get("string"))
    status = (data.get("smart_status") or {}).get("passed")
    device_info = data.get("device") or {}
    info = SmartInfo(
        available=True,
        healthy=status,
        model=(data.get("model_name") or device_info.get("model_name")),
        serial=data.get("serial_number"),
        detail=detail,
    )
    temp = data.get("temperature") or {}
    if isinstance(temp.get("current"), int):
        info.temperature_c = temp["current"]
    for attr in data.get("ata_smart_attributes", {}).get("table", []) or []:
        raw = attr.get("raw") or {}
        raw_value = raw.get("value")
        if attr.get("name") == "Power_On_Hours" and isinstance(raw_value, int):
            info.power_on_hours = raw_value
        info.attributes.append(SmartAttribute(
            name=str(attr.get("name", "?")),
            value=str(attr.get("value", "—")),
            worst=str(attr.get("worst", "—")),
            threshold=str(attr.get("thresh", "—")),
            raw=str(raw_value) if raw_value is not None else "—",
            failing=bool(attr.get("flags", {}).get("prefailure") and
                         isinstance(attr.get("value"), int) and
                         isinstance(attr.get("thresh"), int) and
                         attr["value"] <= attr["thresh"]),
        ))
    # NVMe devices report a health log instead of ATA attributes.
    nvme = data.get("nvme_smart_health_log") or {}
    for key, label in (
        ("percentage_used", "Percentage used"),
        ("media_errors", "Media errors"),
        ("data_units_read", "Data units read"),
        ("data_units_written", "Data units written"),
        ("host_reads", "Host reads"),
        ("host_writes", "Host writes"),
        ("power_cycles", "Power cycles"),
        ("unsafe_shutdowns", "Unsafe shutdowns"),
    ):
        if key in nvme:
            info.attributes.append(SmartAttribute(
                name=label, value=str(nvme[key])))
    return info


def get_smart(path: str, timeout: int = 15) -> SmartInfo:
    """Query SMART health for one device. Never raises for a bad device."""
    smartctl = shutil.which("smartctl")
    if smartctl is None:
        return SmartInfo(available=False, detail="smartctl not installed (smartmontools)")
    try:
        result = subprocess.run(
            [smartctl, "--json=c", "-i", "-H", "-A", path],
            capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return SmartInfo(available=False, detail=f"smartctl failed: {exc}")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return SmartInfo(available=False, detail="smartctl returned unparsable output")
    if not data.get("smart_support", {}).get("available", True):
        return SmartInfo(available=False, detail="SMART not supported by this device")
    return parse_smart_json(data)
