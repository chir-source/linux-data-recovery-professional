"""Quick Scan page (Phase 3).

Pick a partition or a disk-image file, identify its filesystem, scan
for deleted files with The Sleuth Kit (``fls``), and recover selected
files with ``icat`` — verified byte-for-byte against the size ``fls``
reported. Scanning runs in a worker thread so the UI stays responsive;
Cancel stops the scan. Mounted/system sources show their warnings and
need an explicit OK before scanning starts.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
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

from pathlib import Path

from ..core.devices import enumerate_devices, human_size
from ..core.filters import SizeFilter, partition_by_size
from ..core.filesystems import blkid_type, identify_source
from ..core.logging_config import get_logger
from ..core.quickscan import QuickScanError, quick_scan_deleted, recover_files
from ..core.report import write_recovery_report
from ..core.safe_reader import source_warnings, validate_destination
from ..core.sessions import FoundFile, SessionStore
from .file_dialogs import choose_open_file, choose_recovery_destination
from .recovery_completion import completion_counts, show_recovery_completion
from .recovery_worker import RecoverWorker
from .size_filter_widget import SizeFilterWidget

log = get_logger(__name__)


class ScanWorker(QThread):
    batch = Signal(list, list)  # kept, skipped-by-size
    finished_ok = Signal()
    failed = Signal(str)

    def __init__(self, source: str, size_filter: SizeFilter | None = None):
        super().__init__()
        self.source = source
        self.size_filter = size_filter
        self.cancel = threading.Event()

    def run(self) -> None:
        try:
            found = quick_scan_deleted(self.source)
            kept, skipped = partition_by_size(found, self.size_filter)
            if not self.cancel.is_set():
                self.batch.emit(kept, skipped)
            self.finished_ok.emit()
        except (QuickScanError, ValueError) as exc:
            self.failed.emit(str(exc))


class QuickScanPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.store = SessionStore()
        self.session_id: int | None = None
        self.source: str | None = None
        self.found: list[FoundFile] = []
        self.worker: ScanWorker | None = None
        self.recover_worker: RecoverWorker | None = None
        self.skipped_count = 0

        layout = QVBoxLayout(self)
        heading = QLabel("Quick Scan")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        sub = QLabel(
            "Recover recently deleted files from filesystem metadata "
            "(FAT/exFAT/NTFS/ext4). Original filenames and folders are kept "
            "wherever metadata survives — except on FAT, where a deleted "
            "file's first character is lost and shown as '_'."
        )
        sub.setWordWrap(True)
        sub.setObjectName("subheading")
        layout.addWidget(sub)

        source_box = QGroupBox("Source")
        source_layout = QHBoxLayout(source_box)
        self.source_label = QLabel("No source selected.")
        self.source_label.setWordWrap(True)
        source_layout.addWidget(self.source_label, stretch=1)
        pick_device = QPushButton("Choose partition…")
        pick_device.clicked.connect(self._pick_partition)
        source_layout.addWidget(pick_device)
        pick_image = QPushButton("Choose disk image…")
        pick_image.clicked.connect(self._pick_image)
        source_layout.addWidget(pick_image)
        layout.addWidget(source_box)

        self.fs_label = QLabel("")
        self.fs_label.setWordWrap(True)
        layout.addWidget(self.fs_label)
        self.warn_label = QLabel("")
        self.warn_label.setWordWrap(True)
        self.warn_label.setObjectName("warning")
        layout.addWidget(self.warn_label)

        actions = QHBoxLayout()
        self.scan_button = QPushButton("Start Quick Scan")
        self.scan_button.setEnabled(False)
        self.scan_button.clicked.connect(self._start_scan)
        actions.addWidget(self.scan_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("secondary")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel_scan)
        actions.addWidget(self.cancel_button)
        actions.addStretch()
        layout.addLayout(actions)

        self.size_filter_widget = SizeFilterWidget()
        layout.addWidget(self.size_filter_widget)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)  # indeterminate while scanning
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status_label = QLabel("")
        layout.addWidget(self.status_label)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["", "Filename", "Original folder", "Format", "Size", "Recovery possibility"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.table)

        select_row = QHBoxLayout()
        select_all = QPushButton("Select all")
        select_all.setObjectName("secondary")
        select_all.clicked.connect(lambda: self._set_all_checked(True))
        select_row.addWidget(select_all)
        select_none = QPushButton("Select none")
        select_none.setObjectName("secondary")
        select_none.clicked.connect(lambda: self._set_all_checked(False))
        select_row.addWidget(select_none)
        select_row.addStretch()
        self.recover_button = QPushButton("Recover selected…")
        self.recover_button.setEnabled(False)
        self.recover_button.clicked.connect(self._recover_selected)
        select_row.addWidget(self.recover_button)
        layout.addLayout(select_row)

    # -- source --------------------------------------------------------
    def _pick_partition(self) -> None:
        from PySide6.QtWidgets import QDialog, QListWidget, QVBoxLayout, QDialogButtonBox

        dialog = QDialog(self)
        dialog.setWindowTitle("Choose a partition")
        dialog.resize(600, 300)
        vbox = QVBoxLayout(dialog)
        listing = QListWidget()
        for dev in enumerate_devices():
            for part in dev.partitions:
                listing.addItem(
                    f"{part.path}  —  {part.fstype or 'unknown fs'}  "
                    f"{human_size(part.size)}"
                    + (f"  (mounted at {part.mountpoint})" if part.mountpoint else "")
                )
            if not dev.partitions and dev.kind in ("disk", "loop"):
                listing.addItem(f"{dev.path}  —  whole device, {human_size(dev.size)}")
        vbox.addWidget(listing)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        vbox.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted and listing.currentItem():
            path = listing.currentItem().text().split("  —")[0].strip()
            self._set_source(path, "partition")

    def _pick_image(self) -> None:
        path = choose_open_file(
            self, "Choose a disk image", "Disk images (*.img *.dd *.iso *.bin);;All files (*)"
        )
        if path:
            self._set_source(path, "image")

    def _set_source(self, path: str, kind: str) -> None:
        self.source = path
        self.source_label.setText(f"Source: {path} ({kind})")
        try:
            info = identify_source(path)
            blkid = blkid_type(path)
            agree = f" (blkid agrees: {blkid})" if blkid else " (blkid found nothing)"
            self.fs_label.setText(
                f"Filesystem: {info.display_name}"
                + (f" — {info.label}" if info.label else "")
                + (f" — {human_size(info.total_size)}" if info.total_size else "")
                + agree
            )
            self.scan_button.setEnabled(info.is_known)
            if not info.is_known:
                self.status_label.setText(
                    "No recognised filesystem on this source — quick scan is unavailable."
                )
        except Exception as exc:
            self.fs_label.setText(f"Could not identify the filesystem: {exc}")
            self.scan_button.setEnabled(False)
        warnings = source_warnings(path) if kind == "partition" else []
        self.warn_label.setText("\n".join(warnings))
        log.info("Quick scan source set: %s (%s)", path, kind)

    # -- scan ----------------------------------------------------------
    def _start_scan(self) -> None:
        if not self.source:
            return
        size_filter = self.size_filter_widget.valid_or_warn(self)
        if size_filter is None:
            return
        warnings = source_warnings(self.source)
        if warnings:
            answer = QMessageBox.warning(
                self, "Source has risks",
                "\n\n".join(warnings)
                + "\n\nScanning is read-only, but the results may change "
                  "while the filesystem is live. Continue?",
                QMessageBox.Ok | QMessageBox.Cancel,
            )
            if answer != QMessageBox.Ok:
                return
        session = self.store.create_session(
            f"Quick scan {self.source}", self.source, "partition", "quick"
        )
        self.session_id = session.id
        self.found = []
        self.table.setRowCount(0)
        self.scan_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.recover_button.setEnabled(False)
        self.progress.show()
        self.status_label.setText("Scanning for deleted files…")
        self.skipped_count = 0
        self.worker = ScanWorker(self.source, size_filter)
        self.worker.batch.connect(self._on_batch)
        self.worker.finished_ok.connect(self._on_scan_finished)
        self.worker.failed.connect(self._on_scan_failed)
        self.worker.start()

    def _cancel_scan(self) -> None:
        if self.recover_worker is not None and self.recover_worker.isRunning():
            self.recover_worker.cancel()
            self.status_label.setText("Cancelling recovery…")
            return
        if self.worker is not None:
            self.worker.cancel.set()
            self.status_label.setText("Cancelling…")

    def _on_batch(self, found: list[FoundFile],
                  skipped: list[FoundFile]) -> None:
        self.found = found
        self.skipped_count = len(skipped)
        if self.session_id is not None:
            # Store everything found; the size filter only ignores
            # files for display/recovery, it does not erase the scan.
            self.store.add_found_files(self.session_id, found + skipped)
        self._fill_table()

    def _on_scan_finished(self) -> None:
        self.progress.hide()
        self.cancel_button.setEnabled(False)
        self.scan_button.setEnabled(True)
        self.status_label.setText(
            f"Scan complete: {len(self.found)} deleted file(s) shown, "
            f"{self.skipped_count} ignored by the size filter."
            + (" Select the files to recover." if self.found else "")
        )
        self.recover_button.setEnabled(bool(self.found))
        if self.session_id is not None:
            self.store.set_status(self.session_id, "completed")

    def _on_scan_failed(self, message: str) -> None:
        self.progress.hide()
        self.cancel_button.setEnabled(False)
        self.scan_button.setEnabled(True)
        self.status_label.setText(f"Scan failed: {message}")
        if self.session_id is not None:
            self.store.set_status(self.session_id, "failed")

    # -- results -------------------------------------------------------
    def _fill_table(self) -> None:
        self.table.setRowCount(len(self.found))
        for row, f in enumerate(self.found):
            checkbox = QCheckBox()
            checkbox.setChecked(True)
            self.table.setCellWidget(row, 0, checkbox)
            folder, _, name = f.path.rpartition("/")
            self.table.setItem(row, 1, QTableWidgetItem(name))
            self.table.setItem(row, 2, QTableWidgetItem(folder or "/"))
            ext = name.rsplit(".", 1)[-1].upper() if "." in name else "—"
            self.table.setItem(row, 3, QTableWidgetItem(ext))
            self.table.setItem(
                row, 4, QTableWidgetItem(human_size(f.size) if f.size is not None else "—")
            )
            item = QTableWidgetItem(f.status)
            if f.notes:
                item.setToolTip(f.notes)
            self.table.setItem(row, 5, item)
        self.table.resizeColumnsToContents()

    def _set_all_checked(self, checked: bool) -> None:
        for row in range(self.table.rowCount()):
            widget = self.table.cellWidget(row, 0)
            if isinstance(widget, QCheckBox):
                widget.setChecked(checked)

    def _selected_files(self) -> list[FoundFile]:
        selected = []
        for row, f in enumerate(self.found):
            widget = self.table.cellWidget(row, 0)
            if isinstance(widget, QCheckBox) and widget.isChecked():
                selected.append(f)
        return selected

    # -- recovery ------------------------------------------------------
    def _recover_selected(self) -> None:
        selected = self._selected_files()
        if not selected or not self.source:
            return
        size_filter = self.size_filter_widget.valid_or_warn(self)
        if size_filter is None:
            return
        dest = choose_recovery_destination(self, self.source)
        if not dest:
            return
        dest = str(Path(dest).expanduser().absolute())
        errors = validate_destination(self.source, dest)
        if errors:
            QMessageBox.critical(self, "Unsafe destination", "\n".join(errors))
            return
        self.recover_button.setEnabled(False)
        self.status_label.setText(f"Recovering {len(selected)} file(s) to {dest}…")
        self.progress.setRange(0, len(selected))
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_button.setEnabled(True)
        self.recover_worker = RecoverWorker(
            self.source, selected, dest, size_filter=size_filter)
        self.recover_worker.progress.connect(self._on_recover_progress)
        self.recover_worker.done.connect(lambda r: self._on_recovered(r, dest))
        self.recover_worker.failed.connect(self._on_scan_failed)
        self.recover_worker.start()

    def _on_recover_progress(self, done: int, total: int, name: str) -> None:
        self.progress.setValue(done)
        self.status_label.setText(f"Recovering {done} of {total}: {name}")

    def _on_recovered(self, results: list[FoundFile], dest: str) -> None:
        self.progress.hide()
        self.progress.setRange(0, 0)
        self.cancel_button.setEnabled(False)
        self.recover_button.setEnabled(True)
        report_paths = None
        report_error = None
        if self.session_id is not None:
            for f in results:
                self.store.update_found_file_status(
                    self.session_id, f.path, f.status, f.sha256,
                    f.recovered_path, f.verified_bytes
                )
            session = self.store.get_session(self.session_id)
            if session is not None:
                try:
                    report_paths = write_recovery_report(session, results, dest)
                except OSError as exc:
                    report_error = str(exc)
        counts = completion_counts(results)
        self.status_label.setText(
            f"Recovery finished: {counts['recovered']} recovered and "
            f"verified, {counts['partial']} partial, {counts['failed']} "
            f"failed, {counts['skipped']} skipped by size filter. "
            f"Destination folder (exact): {dest}"
            + (f" Report error: {report_error}" if report_error else "")
        )
        by_path = {f.path: f for f in results}
        self.found = [by_path.get(f.path, f) for f in self.found]
        self._fill_table()
        show_recovery_completion(self, results, dest, report_paths,
                                 report_error=report_error)
