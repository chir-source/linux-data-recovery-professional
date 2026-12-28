"""Partition Recovery page (Phase 6).

Read-only: detect the partition table that is there (MBR or GPT,
with backup-GPT fallback), cross-check it with ``mmls``, and scan
the disk for lost partitions by filesystem signature. Nothing on
this page writes to the disk — restoring a partition table is not
implemented in Phase 6; the page reports what it finds so the user
can decide, and exports a report.
"""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.devices import enumerate_devices, human_size
from ..core.logging_config import get_logger
from ..core.partitions import Partition, detect_table, run_mmls, scan_signatures
from ..core.safe_reader import source_warnings
from .file_dialogs import choose_open_file, choose_save_file

log = get_logger(__name__)


class SignatureScanWorker(QThread):
    progress = Signal(int)
    done = Signal(list)
    failed = Signal(str)

    def __init__(self, source: str):
        super().__init__()
        self.source = source

    def run(self) -> None:
        try:
            def on_progress(scanned: int, total: int) -> None:
                if total > 0:
                    self.progress.emit(int(scanned * 100 / total))

            found = scan_signatures(self.source, progress=on_progress)
            self.done.emit(found)
        except Exception as exc:
            self.failed.emit(str(exc))


class PartitionPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.source: str | None = None
        self.table_parts: list[Partition] = []
        self.lost_parts: list[Partition] = []
        self.worker: SignatureScanWorker | None = None

        layout = QVBoxLayout(self)
        heading = QLabel("Partition Recovery")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        sub = QLabel(
            "Detect lost partitions and damaged partition tables. "
            "This page is read-only: it never writes a partition table. "
            "It reports what it finds — current table, and partitions "
            "found by filesystem signature — so you can decide what to do."
        )
        sub.setWordWrap(True)
        sub.setObjectName("subheading")
        layout.addWidget(sub)

        source_box = QGroupBox("Source disk")
        source_layout = QHBoxLayout(source_box)
        self.source_label = QLabel("No source selected.")
        self.source_label.setWordWrap(True)
        source_layout.addWidget(self.source_label, stretch=1)
        pick_device = QPushButton("Choose disk…")
        pick_device.clicked.connect(self._pick_disk)
        source_layout.addWidget(pick_device)
        pick_image = QPushButton("Choose disk image…")
        pick_image.clicked.connect(self._pick_image)
        source_layout.addWidget(pick_image)
        layout.addWidget(source_box)

        self.warn_label = QLabel("")
        self.warn_label.setWordWrap(True)
        self.warn_label.setObjectName("warning")
        layout.addWidget(self.warn_label)

        self.table_label = QLabel("Current partition table: —")
        layout.addWidget(self.table_label)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["#", "Start (sector)", "End (sector)", "Size", "Type / name"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.table)

        actions = QHBoxLayout()
        self.scan_button = QPushButton("Scan for lost partitions")
        self.scan_button.setEnabled(False)
        self.scan_button.clicked.connect(self._start_scan)
        actions.addWidget(self.scan_button)
        self.export_button = QPushButton("Export report…")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self._export_report)
        actions.addWidget(self.export_button)
        actions.addStretch()
        layout.addLayout(actions)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status_label = QLabel("")
        layout.addWidget(self.status_label)

        self.lost_label = QLabel("Lost partitions found by signature: —")
        layout.addWidget(self.lost_label)
        self.lost_table = QTableWidget(0, 5)
        self.lost_table.setHorizontalHeaderLabels(
            ["#", "Start (sector)", "End (sector)", "Size", "Filesystem"]
        )
        self.lost_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.lost_table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.lost_table)

    # -- source --------------------------------------------------------
    def _pick_disk(self) -> None:
        from PySide6.QtWidgets import QDialog, QListWidget, QVBoxLayout, QDialogButtonBox

        dialog = QDialog(self)
        dialog.setWindowTitle("Choose a disk")
        dialog.resize(600, 300)
        vbox = QVBoxLayout(dialog)
        listing = QListWidget()
        for dev in enumerate_devices():
            listing.addItem(
                f"{dev.path}  —  {dev.model or dev.kind}  {human_size(dev.size)}"
                + ("  (system disk)" if dev.is_system else "")
                + ("  (mounted)" if dev.mountpoints else "")
            )
        vbox.addWidget(listing)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        vbox.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted and listing.currentItem():
            path = listing.currentItem().text().split("  —")[0].strip()
            self._set_source(path)

    def _pick_image(self) -> None:
        path = choose_open_file(
            self, "Choose a disk image", "Disk images (*.img *.dd *.iso *.bin);;All files (*)"
        )
        if path:
            self._set_source(path)

    def _set_source(self, path: str) -> None:
        self.source = path
        self.source_label.setText(f"Source: {path}")
        warnings = source_warnings(path)
        self.warn_label.setText("\n".join(warnings))
        self._detect_table()
        self.scan_button.setEnabled(True)
        self.export_button.setEnabled(True)
        log.info("Partition page source set: %s", path)

    # -- table detection ------------------------------------------------
    def _detect_table(self) -> None:
        if not self.source:
            return
        try:
            kind, parts, detail = detect_table(self.source)
        except Exception as exc:
            self.table_label.setText(f"Could not read the disk: {exc}")
            self.table.setRowCount(0)
            return
        self.table_parts = parts
        if kind == "none":
            self.table_label.setText(f"Current partition table: none found ({detail}).")
        else:
            mmls_parts = run_mmls(self.source)
            agree = (
                "mmls agrees"
                if [(p.start_lba, p.end_lba) for p in mmls_parts]
                == [(p.start_lba, p.end_lba) for p in parts]
                else "mmls differs or is unavailable"
            )
            self.table_label.setText(
                f"Current partition table: {kind.upper()} ({detail}) — {agree}."
            )
        self.table.setRowCount(len(parts))
        for row, p in enumerate(parts):
            self.table.setItem(row, 0, QTableWidgetItem(str(p.index)))
            self.table.setItem(row, 1, QTableWidgetItem(str(p.start_lba)))
            self.table.setItem(row, 2, QTableWidgetItem(str(p.end_lba)))
            self.table.setItem(row, 3, QTableWidgetItem(human_size(p.size_bytes)))
            label = p.type_label + (f" — {p.name}" if p.name else "")
            self.table.setItem(row, 4, QTableWidgetItem(label))

    # -- signature scan --------------------------------------------------
    def _start_scan(self) -> None:
        if not self.source:
            return
        warnings = source_warnings(self.source)
        if warnings:
            answer = QMessageBox.warning(
                self, "Source has risks",
                "\n\n".join(warnings)
                + "\n\nScanning is read-only. Continue?",
                QMessageBox.Ok | QMessageBox.Cancel,
            )
            if answer != QMessageBox.Ok:
                return
        self.scan_button.setEnabled(False)
        self.progress.setValue(0)
        self.progress.show()
        self.status_label.setText("Scanning for filesystem signatures…")
        self.worker = SignatureScanWorker(self.source)
        self.worker.progress.connect(self.progress.setValue)
        self.worker.done.connect(self._scan_done)
        self.worker.failed.connect(self._scan_failed)
        self.worker.start()

    def _scan_done(self, found: list[Partition]) -> None:
        self.progress.hide()
        self.scan_button.setEnabled(True)
        self.lost_parts = found
        self.lost_table.setRowCount(len(found))
        for row, p in enumerate(found):
            self.lost_table.setItem(row, 0, QTableWidgetItem(str(p.index)))
            self.lost_table.setItem(row, 1, QTableWidgetItem(str(p.start_lba)))
            self.lost_table.setItem(row, 2, QTableWidgetItem(str(p.end_lba)))
            self.lost_table.setItem(row, 3, QTableWidgetItem(human_size(p.size_bytes)))
            self.lost_table.setItem(row, 4, QTableWidgetItem(p.fs_kind))
        if found:
            self.lost_label.setText(
                f"Lost partitions found by signature: {len(found)}.")
            self.status_label.setText(
                f"Scan complete: {len(found)} partition(s) found by signature. "
                "Nothing was written to the disk.")
        else:
            self.lost_label.setText("Lost partitions found by signature: none.")
            self.status_label.setText("Scan complete: no lost partitions found.")
        log.info("Partition signature scan found %d partition(s)", len(found))

    def _scan_failed(self, message: str) -> None:
        self.progress.hide()
        self.scan_button.setEnabled(True)
        self.status_label.setText(f"Scan failed: {message}")

    # -- report ----------------------------------------------------------
    def _export_report(self) -> None:
        if not self.source:
            return
        path = choose_save_file(
            self, "Save partition report",
            "Text files (*.txt);;All files (*)", "partition-report.txt",
        )
        if not path:
            return
        lines = [
            "Linux Data Recovery Professional — Partition Report",
            f"Source: {self.source}",
            "",
            "Current partition table:",
        ]
        if self.table_parts:
            for p in self.table_parts:
                lines.append(
                    f"  #{p.index}  sectors {p.start_lba}–{p.end_lba}  "
                    f"({human_size(p.size_bytes)})  {p.type_label}"
                    + (f"  {p.name}" if p.name else ""))
        else:
            lines.append("  (none found)")
        lines.append("")
        lines.append("Partitions found by filesystem signature:")
        if self.lost_parts:
            for p in self.lost_parts:
                lines.append(
                    f"  #{p.index}  sectors {p.start_lba}–{p.end_lba}  "
                    f"({human_size(p.size_bytes)})  {p.fs_kind}")
        else:
            lines.append("  (none — no scan run, or nothing found)")
        lines.append("")
        lines.append("This report is read-only. No partition table was written.")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            self.status_label.setText(f"Report written to {path}.")
        except OSError as exc:
            QMessageBox.warning(self, "Could not write report", str(exc))
