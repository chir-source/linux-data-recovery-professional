"""Safe, read-only access to source devices and disk images.

This is the ONE place in the application that opens a source. Rules:

- Sources are opened ``O_RDONLY`` only. There is no write path here.
- A mounted source or a system-disk source requires explicit confirmation
  from the caller (the UI asks the user first). Without it, opening raises
  :class:`NeedsConfirmationError` and nothing is read.
- ``validate_destination`` refuses recovery onto the source device: the
  destination must live on a different block device (or, for an image
  source, must not be the source file itself).

All checks are testable without real hardware: mounts and the system
device set can be injected, which is how the test suite exercises them.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import stat
from pathlib import Path

from .devices import Mount, get_mounts, system_device_paths
from .logging_config import get_logger

log = get_logger(__name__)

# Linux ioctl: _IOR(0x12, 114, u64) — get device size in bytes.
BLKGETSIZE64 = 0x80081272

CHUNK_SIZE = 1024 * 1024  # 1 MiB default read chunk


class SafeReaderError(Exception):
    """The source cannot be opened safely."""


class NeedsConfirmationError(SafeReaderError):
    """Opening needs explicit user confirmation (mounted / system disk)."""

    def __init__(self, warnings: list[str]):
        super().__init__("; ".join(warnings))
        self.warnings = warnings


def _is_block_device(path: Path) -> bool:
    try:
        return stat.S_ISBLK(path.stat().st_mode)
    except OSError:
        return False


def _is_regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except OSError:
        return False


def _block_device_size(fd: int) -> int:
    import array

    buf = array.array("Q", [0])
    fcntl.ioctl(fd, BLKGETSIZE64, buf, True)
    return int(buf[0])


def source_warnings(
    path: str,
    mounts: list[Mount] | None = None,
    system_devices: set[str] | None = None,
) -> list[str]:
    """Human-readable risks for opening ``path`` (empty = no known risk)."""
    warnings: list[str] = []
    mounts = mounts if mounts is not None else get_mounts()
    system_devices = system_devices if system_devices is not None else system_device_paths(mounts)
    real = str(Path(path).resolve())
    mounted = {m.device: m.mountpoint for m in mounts}
    if real in mounted:
        warnings.append(
            f"{real} is mounted at {mounted[real]}. The system may write to it "
            "while scanning; image it first if the data matters."
        )
    # A whole disk whose partition is mounted is also live, in effect.
    for device, mountpoint in mounted.items():
        if device != real and _parent_disk(device) == real:
            warnings.append(
                f"{real} has a mounted partition {device} ({mountpoint})."
            )
    if real in system_devices:
        warnings.append(
            f"{real} holds the running system. Scanning it is allowed, but "
            "never recover files back onto it and never write to it."
        )
    return warnings


def _parent_disk(partition_path: str) -> str:
    """e.g. /dev/sda1 -> /dev/sda, /dev/nvme0n1p2 -> /dev/nvme0n1."""
    import re

    match = re.match(r"^(.*?)(?:p?\d+)$", partition_path)
    return match.group(1) if match else partition_path


def _device_holding_path(path: str, mounts: list[Mount]) -> str | None:
    """Block device backing the filesystem that contains ``path``."""
    target = str(Path(path).resolve())
    best: Mount | None = None
    for mount in mounts:
        mp = mount.mountpoint
        if (target == mp or target.startswith(mp.rstrip("/") + "/")) and (
            best is None or len(mp) > len(best.mountpoint)
        ):
            best = mount
    return best.device if best else None


def validate_destination(
    source_path: str,
    dest_path: str,
    mounts: list[Mount] | None = None,
) -> list[str]:
    """Return a list of problems with recovering to ``dest_path``.

    ``dest_path`` is the destination *directory* (the recovery root);
    it need not exist yet — it is created on recovery — but its parent
    must exist. Empty list = destination is acceptable. Problems are
    errors, not warnings: the caller must refuse the recovery when any
    are present.
    """
    mounts = mounts if mounts is not None else get_mounts()
    errors: list[str] = []
    source = Path(source_path).resolve()
    dest = Path(dest_path).resolve()

    if not source.exists():
        errors.append(f"Source does not exist: {source}")
        return errors
    dest_parent = dest
    if not dest_parent.exists() and not dest_parent.parent.exists():
        errors.append(f"Destination folder cannot be created: {dest_parent}")
        return errors
    if dest_parent.exists() and not dest_parent.is_dir():
        errors.append(f"Destination is not a folder: {dest_parent}")
        return errors
    if dest == source or (dest.exists() and dest.samefile(source)):
        errors.append("Destination is the source itself. Choose another location.")
        return errors

    if _is_block_device(source):
        # Destination must be on a different block device.
        dest_device = _device_holding_path(str(dest_parent), mounts)
        source_str = str(source)
        if dest_device is None:
            errors.append("Could not determine which device holds the destination.")
        elif dest_device == source_str or _parent_disk(dest_device) == source_str:
            # Same partition, or the source is the whole disk holding it.
            # A different partition on the same disk is allowed.
            errors.append(
                f"Destination is on the source device ({dest_device}). "
                "Recover to a different device or partition."
            )
    else:
        # Image-file source: recovering into the same folder as the image
        # risks overwriting it if a recovered file shares its name.
        if dest_parent == source.parent:
            errors.append(
                "Destination is the same folder as the source image. "
                "Recover to a different folder."
            )
    # Free-space check on the nearest existing ancestor (the destination
    # itself may not exist yet).
    space_path = dest_parent
    while not space_path.exists():
        space_path = space_path.parent
    free = shutil.disk_usage(str(space_path)).free
    if free < 1024 * 1024:
        errors.append(f"Destination has less than 1 MiB free ({free} bytes).")
    return errors


class SafeReader:
    """Read-only reader for a block device or disk-image file."""

    def __init__(
        self,
        path: str,
        *,
        confirm_mounted: bool = False,
        confirm_system: bool = False,
        mounts: list[Mount] | None = None,
        system_devices: set[str] | None = None,
    ):
        self.path = str(Path(path).resolve())
        self._fd: int | None = None
        self._size: int | None = None
        mounts = mounts if mounts is not None else get_mounts()
        system_devices = (
            system_devices if system_devices is not None else system_device_paths(mounts)
        )
        self.warnings = source_warnings(self.path, mounts, system_devices)
        mounted_warning = any("is mounted" in w or "part of mounted" in w for w in self.warnings)
        system_warning = any("holds the running system" in w for w in self.warnings)
        if mounted_warning and not confirm_mounted:
            raise NeedsConfirmationError(self.warnings)
        if system_warning and not confirm_system:
            raise NeedsConfirmationError(self.warnings)

    def open(self) -> "SafeReader":
        target = Path(self.path)
        if not target.exists():
            raise SafeReaderError(f"Source does not exist: {self.path}")
        if target.is_dir():
            raise SafeReaderError(f"Source is a directory, not a device or image: {self.path}")
        if not (_is_block_device(target) or _is_regular_file(target)):
            raise SafeReaderError(
                f"Source is neither a block device nor a regular file: {self.path}"
            )
        # O_RDONLY only. O_CLOEXEC so the fd never leaks to a child process.
        try:
            self._fd = os.open(self.path, os.O_RDONLY | os.O_CLOEXEC)
        except PermissionError as exc:
            # Raw disks are usually readable only by root. The app never
            # escalates on its own; the user must choose to run it with
            # elevated privileges (pkexec asks first), or scan an image.
            raise SafeReaderError(
                f"Permission denied reading {self.path}. Raw disks usually "
                "need elevated access: run the app with "
                "`pkexec linux-data-recovery` (you will be asked to "
                "confirm), or image the disk first and scan the image "
                "instead."
            ) from exc
        try:
            if _is_block_device(target):
                self._size = _block_device_size(self._fd)
            else:
                self._size = os.fstat(self._fd).st_size
        except OSError as exc:
            os.close(self._fd)
            self._fd = None
            raise SafeReaderError(f"Could not determine size of {self.path}: {exc}") from exc
        log.info("Opened read-only source %s (%d bytes)", self.path, self._size)
        return self

    @property
    def size(self) -> int:
        if self._size is None:
            raise SafeReaderError("Reader is not open")
        return self._size

    @property
    def is_open(self) -> bool:
        return self._fd is not None

    def read_at(self, offset: int, length: int) -> bytes:
        """Read ``length`` bytes at ``offset``. Short read at EOF is normal."""
        if self._fd is None:
            raise SafeReaderError("Reader is not open")
        if offset < 0 or length < 0:
            raise ValueError("offset and length must be >= 0")
        if offset >= self._size:
            return b""
        return os.pread(self._fd, min(length, self._size - offset), offset)

    def read_chunks(self, chunk_size: int = CHUNK_SIZE, start: int = 0):
        """Yield (offset, bytes) chunks from ``start`` to EOF (bounded memory)."""
        offset = start
        while offset < self.size:
            data = self.read_at(offset, chunk_size)
            if not data:
                break
            yield offset, data
            offset += len(data)

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
            log.info("Closed source %s", self.path)

    def __enter__(self) -> "SafeReader":
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()
