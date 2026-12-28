"""File dialogs that cannot freeze under pkexec.

v0.1.3 froze the whole app when "Recover selected…" opened the
destination picker on a real Mint PC. The app runs as root under
pkexec, and Qt's *native* file dialog goes through the xdg-desktop
portal / D-Bus session of the invoking user — a session root cannot
talk to — so the dialog never appeared and the window stopped
responding.

Every dialog in the app therefore uses Qt's built-in (non-native)
dialog, which needs no portal, no D-Bus and no session bus. The
recovery destination additionally offers a pre-chosen default folder
in the invoking user's home, so recovery works in one click even
without opening a picker at all.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from ..core.ownership import default_recovery_dir, invoking_user
from ..core.safe_reader import validate_destination

NON_NATIVE = QFileDialog.DontUseNativeDialog


def _start_dir() -> str:
    user = invoking_user()
    home = user[2] if user else Path.home()
    return str(home) if home.is_dir() else "/"


def make_directory_dialog(parent: QWidget, title: str,
                          start: str | None = None) -> QFileDialog:
    dialog = QFileDialog(parent, title, start or _start_dir())
    dialog.setOptions(NON_NATIVE | QFileDialog.ShowDirsOnly
                      | QFileDialog.DontResolveSymlinks)
    dialog.setFileMode(QFileDialog.Directory)
    dialog.setAcceptMode(QFileDialog.AcceptOpen)
    return dialog


def choose_directory(parent: QWidget, title: str,
                     start: str | None = None) -> str:
    dialog = make_directory_dialog(parent, title, start)
    if dialog.exec() == QFileDialog.Accepted:
        selected = dialog.selectedFiles()
        return selected[0] if selected else ""
    return ""


def choose_open_file(parent: QWidget, title: str, name_filter: str) -> str:
    dialog = QFileDialog(parent, title, _start_dir(), name_filter)
    dialog.setOptions(NON_NATIVE | QFileDialog.DontResolveSymlinks)
    dialog.setFileMode(QFileDialog.ExistingFile)
    dialog.setAcceptMode(QFileDialog.AcceptOpen)
    if dialog.exec() == QFileDialog.Accepted:
        selected = dialog.selectedFiles()
        return selected[0] if selected else ""
    return ""


def choose_save_file(parent: QWidget, title: str, name_filter: str,
                     suggested_name: str = "") -> str:
    start = str(Path(_start_dir()) / suggested_name) if suggested_name else _start_dir()
    dialog = QFileDialog(parent, title, start, name_filter)
    dialog.setOptions(NON_NATIVE | QFileDialog.DontResolveSymlinks)
    dialog.setFileMode(QFileDialog.AnyFile)
    dialog.setAcceptMode(QFileDialog.AcceptSave)
    if dialog.exec() == QFileDialog.Accepted:
        selected = dialog.selectedFiles()
        return selected[0] if selected else ""
    return ""


def choose_recovery_destination(parent: QWidget, source: str) -> str:
    """One-click default folder, or the non-native picker.

    Returns "" when the user cancels. The default is only offered
    when it passes the same destination safety checks as a picked
    folder (never back onto the source device)."""
    default = default_recovery_dir()
    if not validate_destination(source, str(default)):
        box = QMessageBox(parent)
        box.setWindowTitle("Recovery destination")
        box.setText(f"Recover to:\n{default}")
        box.setInformativeText(
            "This folder is in your home directory, on a different "
            "device than the source. It will be created if needed.")
        use_default = box.addButton("Use this folder", QMessageBox.AcceptRole)
        choose_other = box.addButton("Choose another…", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(use_default)
        box.exec()
        clicked = box.clickedButton()
        if clicked is use_default:
            return str(default)
        if clicked is not choose_other:
            return ""
    return choose_directory(parent, "Choose recovery destination")
