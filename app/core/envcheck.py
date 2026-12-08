"""Environment self-check.

Runs at startup and reports, honestly, what is present and what is
missing: Python, PySide6, the Rust scanner binary, and the external
recovery tools (smartmontools, TestDisk/PhotoRec, Sleuth Kit, ntfs-3g,
ddrescue, e2fsprogs, util-linux). A missing tool disables the features
that need it — it never fails silently and never fakes a result.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# (display name, command, version args, what needs it)
EXTERNAL_TOOLS: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    ("smartctl", "smartctl", ("--version",), "SMART health (Phase 8)"),
    ("testdisk", "testdisk", ("--version",), "Partition recovery (Phase 6)"),
    ("photorec", "photorec", ("--version",), "File carving fallback (Phase 4)"),
    ("fls (Sleuth Kit)", "fls", ("-V",), "Quick scan — deleted metadata (Phase 3)"),
    ("icat (Sleuth Kit)", "icat", ("-V",), "Quick scan — file content (Phase 3)"),
    ("mmls (Sleuth Kit)", "mmls", ("-V",), "Partition listing (Phase 6)"),
    ("ddrescue", "ddrescue", ("--version",), "Imaging damaged media (Phase 8)"),
    ("ntfs-3g", "ntfs-3g", ("--help",), "NTFS access (Phase 5)"),
    ("debugfs", "debugfs", ("-V",), "ext filesystem inspection (Phase 6)"),
    ("dumpe2fs", "dumpe2fs", ("-V",), "ext filesystem inspection (Phase 6)"),
    ("blkid", "blkid", ("--version",), "Filesystem identification (Phase 2)"),
    ("lsblk", "lsblk", ("--version",), "Device enumeration (Phase 2)"),
)


@dataclass
class ToolStatus:
    name: str
    found: bool
    version: str
    needed_for: str


@dataclass
class EnvReport:
    python_version: str
    pyside6_version: str | None
    platform: str
    scanner_path: Path | None
    scanner_version: str | None
    tools: list[ToolStatus]

    @property
    def missing_tools(self) -> list[ToolStatus]:
        return [t for t in self.tools if not t.found]

    @property
    def all_tools_present(self) -> bool:
        return not self.missing_tools


def _tool_version(command: str, args: tuple[str, ...]) -> str:
    try:
        result = subprocess.run(
            [command, *args], capture_output=True, text=True, timeout=10
        )
        output = (result.stdout or result.stderr or "").strip()
        return output.splitlines()[0] if output else "installed (version unknown)"
    except (OSError, subprocess.SubprocessError):
        return ""


def check_tool(name: str, command: str, args: tuple[str, ...], needed_for: str) -> ToolStatus:
    path = shutil.which(command)
    if path is None:
        return ToolStatus(name=name, found=False, version="", needed_for=needed_for)
    return ToolStatus(
        name=name, found=True, version=_tool_version(command, args), needed_for=needed_for
    )


def scanner_binary_path() -> Path | None:
    """Locate a built ldr-scanner binary, if one exists."""
    candidates = [
        PROJECT_ROOT / "scanner" / "target" / "release" / "ldr-scanner",
        PROJECT_ROOT / "scanner" / "target" / "debug" / "ldr-scanner",
        # Installed layout: the scanner sits next to the app package,
        # whether that is /usr/lib/... (the .deb) or $APPDIR/usr/lib/...
        # (the AppImage).
        PROJECT_ROOT / "ldr-scanner",
        Path("/usr/lib/linux-data-recovery-professional/ldr-scanner"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    found = shutil.which("ldr-scanner")
    return Path(found) if found else None


def scanner_version(binary: Path | None) -> str | None:
    if binary is None:
        return None
    try:
        result = subprocess.run(
            [str(binary), "--version"], capture_output=True, text=True, timeout=10
        )
        return result.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def run_env_check() -> EnvReport:
    try:
        import PySide6

        pyside_version: str | None = PySide6.__version__
    except ImportError:
        pyside_version = None

    binary = scanner_binary_path()
    tools = [check_tool(name, cmd, args, needed) for name, cmd, args, needed in EXTERNAL_TOOLS]
    return EnvReport(
        python_version=sys.version.split()[0],
        pyside6_version=pyside_version,
        platform=f"{platform.system()} {platform.release()} ({platform.machine()})",
        scanner_path=binary,
        scanner_version=scanner_version(binary),
        tools=tools,
    )
