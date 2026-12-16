"""Phase 10 packaging tests: the .deb and the AppImage.

These tests build the real artifacts (into a temp dir) and inspect
them, rather than trusting the build scripts. The install test itself
(installing the .deb with apt and running /usr/bin/linux-data-recovery
headless and under Xvfb) was done by hand on this VM and is recorded
in DEVELOPMENT_STATUS.md — it needs root and the apt cache, so it is
not part of the suite.
"""
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(__file__.rsplit("/", 1)[0]))

pytestmark = pytest.mark.integration

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
from app import __version__  # noqa: E402


def _run(cmd, cwd=None, timeout=180):
    return subprocess.run(cmd, cwd=cwd or PROJECT_ROOT, capture_output=True,
                          text=True, timeout=timeout)


def _wait_for_marker(proc: subprocess.Popen, marker: str, timeout=30) -> str:
    """Wait until ``marker`` appears in the process output, then kill
    it. The app runs until closed; the marker proves it opened."""
    import threading

    lines: list[str] = []

    def _drain():
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line)
            if marker in line:
                return

    thread = threading.Thread(target=_drain, daemon=True)
    thread.start()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if any(marker in line for line in lines):
            proc.terminate()
            proc.wait(timeout=10)
            return "".join(lines)
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    proc.kill()
    proc.wait(timeout=10)
    raise AssertionError(f"marker {marker!r} not seen; output:\n{''.join(lines)[:2000]}")


# ------------------------------------------------------------------ the .deb


def test_deb_builds_and_has_expected_contents(tmp_path):
    out = _run(["bash", "packaging/build-deb.sh", str(tmp_path)])
    assert out.returncode == 0, out.stderr[-2000:]
    deb = tmp_path / f"linux-data-recovery-professional_{__version__}_amd64.deb"
    assert deb.exists()
    info = _run(["dpkg-deb", "--info", str(deb)]).stdout
    assert "Package: linux-data-recovery-professional" in info
    assert f"Version: {__version__}" in info
    assert "Architecture: amd64" in info
    # The tools are real dependencies; PySide6 is vendored, not depended
    # on (no python3-pyside6 package exists in Ubuntu 24.04 / Mint 22).
    assert "python3-pyside6" not in info
    for dep in ("sleuthkit", "testdisk", "ntfs-3g", "smartmontools",
                "gddrescue", "libgl1", "libegl1"):
        assert dep in info, f"missing dependency {dep}"
    contents = _run(["dpkg-deb", "--contents", str(deb)]).stdout
    for path in (
        "./usr/bin/linux-data-recovery",
        "./usr/lib/linux-data-recovery-professional/app/main.py",
        "./usr/lib/linux-data-recovery-professional/ldr-scanner",
        "./usr/lib/linux-data-recovery-professional/vendor/PySide6/QtCore.abi3.so",
        "./usr/share/applications/linux-data-recovery.desktop",
        "./usr/share/icons/hicolor/256x256/apps/linux-data-recovery.png",
        "./usr/share/doc/linux-data-recovery-professional/USER_MANUAL.md",
        "./usr/share/doc/linux-data-recovery-professional/changelog.gz",
    ):
        assert path in contents, f"missing from .deb: {path}"
    assert ".venv" not in contents
    assert "__pycache__" not in contents
    assert "tests/" not in contents


def test_desktop_file_is_valid():
    text = (PROJECT_ROOT / "packaging" / "linux-data-recovery.desktop").read_text()
    fields = dict(re.findall(r"^([A-Za-z]+)=(.*)$", text, re.MULTILINE))
    assert fields["Type"] == "Application"
    assert fields["Name"] == "Linux Data Recovery Professional"
    assert fields["Exec"] == "linux-data-recovery"
    assert fields["Icon"] == "linux-data-recovery"
    assert "Terminal" in fields and fields["Terminal"] == "false"
    assert "Utility" in fields["Categories"]


def test_icons_are_valid_pngs():
    for size in (16, 32, 48, 64, 128, 256):
        path = PROJECT_ROOT / "packaging" / "icons" / f"{size}x{size}.png"
        data = path.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
        width, height = struct.unpack(">II", data[16:24])
        assert (width, height) == (size, size)


def test_vendor_tree_is_trimmed():
    vendor = PROJECT_ROOT / "packaging" / "vendor"
    assert (vendor / "PySide6" / "QtCore.abi3.so").exists()
    assert (vendor / "PySide6" / "QtGui.abi3.so").exists()
    assert (vendor / "PySide6" / "QtWidgets.abi3.so").exists()
    # The full wheel is ~666 MB; the trimmed tree must stay small.
    total = sum(p.stat().st_size for p in vendor.rglob("*") if p.is_file())
    assert total < 120 * 1024 * 1024, f"vendor tree {total / 1024 / 1024:.0f} MiB"
    # Unused Qt modules must not be bundled.
    assert not (vendor / "PySide6" / "Qt" / "lib" / "libQt6WebEngineCore.so.6").exists()
    assert not (vendor / "PySide6" / "Qt" / "qml").exists()
    assert not (vendor / "PySide6" / "Qt" / "translations").exists()


def test_installed_layout_scanner_lookup(tmp_path, monkeypatch):
    """The scanner is found next to the app package (the .deb and the
    AppImage layout), not only in the dev tree."""
    from app.core import envcheck

    fake_root = tmp_path / "lib"
    fake_root.mkdir()
    fake_scanner = fake_root / "ldr-scanner"
    fake_scanner.write_bytes(b"fake")
    monkeypatch.setattr(envcheck, "PROJECT_ROOT", fake_root)
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert envcheck.scanner_binary_path() == fake_scanner


def test_safe_reader_permission_error_explains_pkexec(tmp_path, monkeypatch):
    """A PermissionError opening a source must tell the user how to
    proceed (pkexec, or scan an image) — never fail silently."""
    from unittest import mock

    from app.core.safe_reader import SafeReader, SafeReaderError

    source = tmp_path / "disk.img"
    source.write_bytes(b"x" * 1024)
    with mock.patch("os.open", side_effect=PermissionError(13, "denied")):
        with pytest.raises(SafeReaderError) as excinfo:
            SafeReader(str(source)).open()
    assert "pkexec linux-data-recovery" in str(excinfo.value)
    assert "Permission denied" in str(excinfo.value)


# ---------------------------------------------------------------- AppImage


def test_appimage_builds_extracts_and_runs(tmp_path):
    appimage = PROJECT_ROOT / "packaging" / \
        f"Linux-Data-Recovery-Professional-{__version__}-x86_64.AppImage"
    assert appimage.exists(), "build it first: packaging/build-appimage.sh"
    assert appimage.stat().st_size > 10 * 1024 * 1024
    out = _run([str(appimage), "--appimage-extract"], cwd=tmp_path, timeout=120)
    assert out.returncode == 0, out.stderr[-1000:]
    app_run = tmp_path / "squashfs-root" / "AppRun"
    assert app_run.exists()
    assert (tmp_path / "squashfs-root" / "usr" / "lib" /
            "linux-data-recovery-professional" / "ldr-scanner").exists()
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.Popen(
        [str(app_run)], cwd=tmp_path, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    output = _wait_for_marker(proc, "Main window opened")
    assert f"version {__version__}" in output


def test_launchers_restore_display_under_pkexec():
    """pkexec strips DISPLAY/XAUTHORITY; both the .deb launcher and the
    AppImage AppRun must restore them from the invoking user, or
    `pkexec linux-data-recovery` cannot open a window (v0.1.0 bug)."""
    for script in ("packaging/build-deb.sh", "packaging/build-appimage.sh"):
        text = (PROJECT_ROOT / script).read_text()
        assert "PKEXEC_UID" in text, f"{script}: no pkexec display restore"
        assert "XAUTHORITY" in text, f"{script}: XAUTHORITY not restored"
        assert "DISPLAY=:0" in text, f"{script}: DISPLAY not restored"
