"""Main window: sidebar navigation + stacked pages.

Sections: Dashboard, Storage Devices, Quick Scan, Deep Scan, Partition
Recovery, Disk Imaging, Recovery Results, Recovery History, Settings,
About. Only Dashboard, History, Settings and About are functional in
Phase 1; the rest are honest placeholders (see pages.py).
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core.devices import enumerate_devices
from ..core.envcheck import EnvReport, run_env_check
from ..core.logging_config import LOG_FILE, get_logger
from ..core.sessions import SessionStore
from .deepscan_page import DeepScanPage
from .formatted_page import FormattedPage
from .devices_page import DevicesPage
from .imaging_page import ImagingPage
from .pages import PLACEHOLDERS, placeholder_page
from .partitions_page import PartitionPage
from .quickscan_page import QuickScanPage
from .results_page import ResultsPage
from .themes import THEMES

NAV_ITEMS: list[tuple[str, str]] = [
    ("dashboard", "Dashboard"),
    ("devices", "Storage Devices"),
    ("quick", "Quick Scan"),
    ("deep", "Deep Scan"),
    ("formatted", "Formatted Partition"),
    ("partition", "Partition Recovery"),
    ("imaging", "Disk Imaging"),
    ("results", "Recovery Results"),
    ("history", "Recovery History"),
    ("settings", "Settings"),
    ("about", "About"),
]


class MainWindow(QMainWindow):
    def __init__(self, env: EnvReport | None = None) -> None:
        super().__init__()
        self.log = get_logger()
        self.env = env or run_env_check()
        self.settings = QSettings("LinuxDataRecovery", "LinuxDataRecoveryProfessional")
        self.store = SessionStore()
        self.setWindowTitle("Linux Data Recovery Professional")
        self.resize(1100, 700)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)

        self.nav = QListWidget()
        self.nav.setFixedWidth(200)
        for key, label in NAV_ITEMS:
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, key)
            self.nav.addItem(item)
        self.nav.currentRowChanged.connect(self._on_nav_changed)
        layout.addWidget(self.nav)

        self.stack = QStackedWidget()
        self._pages: dict[str, QWidget] = {}
        for key, _label in NAV_ITEMS:
            if key in PLACEHOLDERS:
                page = placeholder_page(key)
            elif key == "devices":
                page = DevicesPage()
            elif key == "quick":
                page = QuickScanPage()
            elif key == "deep":
                page = DeepScanPage()
            elif key == "formatted":
                page = FormattedPage()
            elif key == "partition":
                page = PartitionPage()
            elif key == "imaging":
                page = ImagingPage()
            elif key == "results":
                page = ResultsPage()
            elif key == "dashboard":
                page = self._dashboard_page()
            elif key == "history":
                page = self._history_page()
            elif key == "settings":
                page = self._settings_page()
            elif key == "about":
                page = self._about_page()
            else:  # pragma: no cover - nav keys are exhaustive
                page = QWidget()
            self._pages[key] = page
            self.stack.addWidget(page)
        layout.addWidget(self.stack, stretch=1)

        self.setCentralWidget(central)
        self.apply_theme(self.settings.value("theme", "dark"))
        self.nav.setCurrentRow(0)
        self.log.info("Main window opened (version %s)", __version__)

    # -- theme ---------------------------------------------------------
    def apply_theme(self, theme: str) -> None:
        if theme not in THEMES:
            theme = "dark"
        self.setStyleSheet(THEMES[theme])
        self.settings.setValue("theme", theme)

    # -- navigation ----------------------------------------------------
    def _on_nav_changed(self, row: int) -> None:
        if row < 0:
            return
        key = self.nav.item(row).data(Qt.UserRole)
        if key == "history":
            self._refresh_history()
        if key == "results":
            self._pages[key].refresh()
        self.stack.setCurrentWidget(self._pages[key])

    # -- pages ---------------------------------------------------------
    def _dashboard_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        heading = QLabel("Dashboard")
        heading.setObjectName("heading")
        sub = QLabel(
            "Linux Data Recovery Professional — all ten sections are "
            "real: quick and deep scan, partition recovery, disk "
            "imaging, results, history, and the environment check below."
        )
        sub.setWordWrap(True)
        sub.setObjectName("subheading")
        layout.addWidget(heading)
        layout.addWidget(sub)

        warn = QLabel(
            "Safety: source devices are always accessed read-only. "
            "Never recover files back onto the device they came from."
        )
        warn.setObjectName("warning")
        warn.setWordWrap(True)
        layout.addWidget(warn)

        env_box = QGroupBox("Environment check")
        env_layout = QVBoxLayout(env_box)
        try:
            device_count = len(enumerate_devices())
            device_line = f"Storage devices detected: {device_count} (see Storage Devices)."
        except Exception:
            device_line = "Storage devices detected: unknown (enumeration failed)."
        info = QLabel(
            device_line + "\n"
            f"Python {self.env.python_version}  •  "
            f"PySide6 {self.env.pyside6_version or 'missing'}  •  "
            f"{self.env.platform}\n"
            f"Scanner: {self.env.scanner_version or 'not built yet — Phase 1 builds it'}\n"
            f"External tools missing: "
            f"{len(self.env.missing_tools)} of {len(self.env.tools)}"
            + (
                f" ({', '.join(t.name for t in self.env.missing_tools)})"
                if self.env.missing_tools
                else " (none)"
            )
        )
        info.setWordWrap(True)
        env_layout.addWidget(info)
        self.env_table = QTableWidget(len(self.env.tools), 3)
        self.env_table.setHorizontalHeaderLabels(["Tool", "Status", "Version / needed for"])
        for row, tool in enumerate(self.env.tools):
            self.env_table.setItem(row, 0, QTableWidgetItem(tool.name))
            self.env_table.setItem(row, 1, QTableWidgetItem("Found" if tool.found else "Missing"))
            detail = tool.version or tool.needed_for
            self.env_table.setItem(row, 2, QTableWidgetItem(detail))
        self.env_table.resizeColumnsToContents()
        env_layout.addWidget(self.env_table)
        layout.addWidget(env_box)

        sessions_box = QGroupBox("Recent recovery sessions")
        sessions_layout = QVBoxLayout(sessions_box)
        sessions = self.store.list_sessions()
        self.dashboard_sessions = QLabel(
            f"{len(sessions)} session(s) saved."
            if sessions
            else "No sessions yet. Sessions are created when a scan starts (Phase 3)."
        )
        sessions_layout.addWidget(self.dashboard_sessions)
        layout.addWidget(sessions_box)
        layout.addStretch()
        return page

    def _history_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = QLabel("Recovery History")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        sub = QLabel(
            "Every scan is saved as a session. Open one to browse its "
            "files in Recovery Results, or delete it when you no longer "
            "need it. Deleting a session deletes its found-file list, "
            "not any recovered files."
        )
        sub.setWordWrap(True)
        sub.setObjectName("subheading")
        layout.addWidget(sub)
        self.history_table = QTableWidget(0, 6)
        self.history_table.setHorizontalHeaderLabels(
            ["#", "Session", "Scan", "Source", "Status", "Files found"]
        )
        self.history_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.history_table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.history_table)
        actions = QHBoxLayout()
        self.history_open = QPushButton("Open in Recovery Results")
        self.history_open.clicked.connect(self._history_open_selected)
        actions.addWidget(self.history_open)
        self.history_delete = QPushButton("Delete session")
        self.history_delete.setObjectName("secondary")
        self.history_delete.clicked.connect(self._history_delete_selected)
        actions.addWidget(self.history_delete)
        actions.addStretch()
        layout.addLayout(actions)
        self._refresh_history()
        return page

    def _refresh_history(self) -> None:
        from datetime import datetime

        sessions = self.store.list_sessions()
        self.history_table.setRowCount(len(sessions))
        for row, s in enumerate(sessions):
            values = [
                str(s.id),
                f"{s.name} ({datetime.fromtimestamp(s.created_at).strftime('%Y-%m-%d %H:%M')})",
                s.scan_type,
                s.source_path,
                s.status,
                str(s.files_found),
            ]
            for col, value in enumerate(values):
                self.history_table.setItem(row, col, QTableWidgetItem(value))
        self.history_table.resizeColumnsToContents()
        if hasattr(self, "dashboard_sessions"):
            self.dashboard_sessions.setText(f"{len(sessions)} session(s) saved.")

    def _history_selected_id(self) -> int | None:
        selected = self.history_table.selectedItems()
        if not selected:
            return None
        try:
            return int(selected[0].text())
        except ValueError:
            return None

    def _history_open_selected(self) -> None:
        session_id = self._history_selected_id()
        if session_id is None:
            return
        results_page = self._pages["results"]
        results_page.select_session(session_id)
        self.nav.setCurrentRow(7)  # Recovery Results

    def _history_delete_selected(self) -> None:
        from PySide6.QtWidgets import QMessageBox

        session_id = self._history_selected_id()
        if session_id is None:
            return
        answer = QMessageBox.question(
            self, "Delete session",
            f"Delete session #{session_id} and its found-file list? "
            "Recovered files on disk are not touched.",
            QMessageBox.Yes | QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.store.delete_session(session_id)
        self._refresh_history()

    def _settings_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = QLabel("Settings")
        heading.setObjectName("heading")
        layout.addWidget(heading)

        theme_box = QGroupBox("Appearance")
        theme_layout = QHBoxLayout(theme_box)
        theme_layout.addWidget(QLabel("Theme:"))
        self.theme_combo = QComboBox()
        self.theme_combo.addItems(["dark", "light"])
        self.theme_combo.setCurrentText(self.settings.value("theme", "dark"))
        self.theme_combo.currentTextChanged.connect(self.apply_theme)
        theme_layout.addWidget(self.theme_combo)
        theme_layout.addStretch()
        layout.addWidget(theme_box)

        log_box = QGroupBox("Diagnostics")
        log_layout = QVBoxLayout(log_box)
        log_layout.addWidget(QLabel(f"Log file: {LOG_FILE}"))
        open_log = QPushButton("Show recent log")
        open_log.setObjectName("secondary")
        open_log.clicked.connect(self._show_log)
        log_layout.addWidget(open_log)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(200)
        log_layout.addWidget(self.log_view)
        layout.addWidget(log_box)
        layout.addStretch()
        return page

    def _show_log(self) -> None:
        try:
            text = Path(LOG_FILE).read_text(encoding="utf-8")[-4000:]
        except OSError as exc:
            text = f"Could not read log file: {exc}"
        self.log_view.setPlainText(text)

    def _about_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = QLabel("About")
        heading.setObjectName("heading")
        info = QLabel(
            f"Linux Data Recovery Professional  v{__version__}\n\n"
            "Professional deleted-file recovery for Linux Mint 22+.\n"
            "Python + PySide6 UI, Rust scanning core, SQLite sessions.\n"
            "Offline-first. Copyright © 2026 Sathi Patra, MIT licence.\n"
            "Bundled PySide6/Qt libraries are used under the "
            "LGPL-3.0 licence and can be replaced with your own build.\n\n"
            "Quick scan (FAT/exFAT/NTFS/ext4), deep scan and file "
            "carving, formatted-partition scan (old NTFS records "
            "under a new filesystem), partition recovery, disk imaging (built-in and "
            "ddrescue), SMART details, filesystem metadata, hex viewer, "
            "duplicate detection, preview and filters, session history.\n\n"
            "Sources are opened read-only. Recovered files are never "
            "written to the source device."
        )
        info.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(info)
        layout.addStretch()
        return page

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        logging.getLogger("linux_data_recovery").info("Main window closed")
        self.store.close()
        super().closeEvent(event)
