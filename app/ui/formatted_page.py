"""Formatted Partition page (v0.1.6).

For a partition that was NTFS (Windows) and has been formatted to
another filesystem (ext4): Quick Scan reads the new empty filesystem
and Deep Scan carves contiguous data only, so fragmented files come
back corrupted. This scan searches the raw partition read-only for
surviving old NTFS MFT records and rebuilds files from their
fragment maps, with a confidence label per file. Recovery must go
to a different drive and is verified on disk before success.
"""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..core.devices import enumerate_devices, human_size
from ..core.filters import SizeFilter, partition_by_size
from ..core.logging_config import get_logger
from ..core.ntfs_formatted import (
    FormattedScanError,
    confidence_of,
    recover_formatted_files,
    scan_formatted_ntfs,
)
from ..core.report import write_recovery_report
from ..core.safe_reader import source_warnings, validate_destination
from ..core.sessions import FoundFile, SessionStore
from .file_dialogs import choose_open_file, choose_recovery_destination
from .found_file_model import FoundFileTableModel
from .recovery_completion import completion_counts, show_recovery_completion
from .recovery_worker import RecoverWorker
from .size_filter_widget import SizeFilterWidget

log = get_logger(__name__)


class FormattedScanWorker(QThread):
    progress = Signal(int, int, int)  # bytes done, total, records
    batch = Signal(list, list)        # kept, skipped-by-size
    finished_ok = Signal()
    failed = Signal(str)

    def __init__(self, source: str, size_filter: SizeFilter | None = None):
        super().__init__()
        self.source = source
        self.size_filter = size_filter
        self.cancel = threading.Event()
        self._last_pct = -1

    def run(self) -> None:
        def report(done: int, total: int, records: int) -> None:
            pct = int(done * 100 / total) if total else 100
            if pct != self._last_pct:  # at most 101 GUI updates
                self._last_pct = pct
                self.progress.emit(done, total, records)

        try:
            found = scan_formatted_ntfs(
                self.source, progress=report, cancel_event=self.cancel)
            kept, skipped = partition_by_size(found, self.size_filter)
            if not self.cancel.is_set():
                self.batch.emit(kept, skipped)
            self.finished_ok.emit()
        except (FormattedScanError, OSError, ValueError) as exc:
            self.failed.emit(str(exc))


class FormattedPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.store = SessionStore()
        self.session_id: int | None = None
        self.source: str | None = None
        self.worker: FormattedScanWorker | None = None
        self.recover_worker: RecoverWorker | None = None
        self.skipped_count = 0

        layout = QVBoxLayout(self)
        heading = QLabel("Formatted Partition")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        sub = QLabel(
            "For a partition that was NTFS (Windows) and was formatted "
            "to another filesystem, e.g. ext4. This searches the raw "
            "partition read-only for surviving old NTFS records and "
            "rebuilds fragmented files from their fragment maps — "
            "original quality when the data was not overwritten. "
            "Write nothing onto the formatted partition, and recover "
            "only to a different drive."
        )
        sub.setWordWrap(True)
        sub.setObjectName("subheading")
        layout.addWidget(sub)

        source_box = QGroupBox("Formatted partition (was NTFS)")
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

        self.warn_label = QLabel("")
        self.warn_label.setWordWrap(True)
        self.warn_label.setObjectName("warning")
        layout.addWidget(self.warn_label)

        actions = QHBoxLayout()
        self.scan_button = QPushButton("Start Formatted Partition Scan")
        self.scan_button.setEnabled(False)
        self.scan_button.clicked.connect(self._start_scan)
        actions.addWidget(self.scan_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("secondary")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel)
        actions.addWidget(self.cancel_button)
        actions.addStretch()
        layout.addLayout(actions)

        self.size_filter_widget = SizeFilterWidget()
        layout.addWidget(self.size_filter_widget)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.model = FoundFileTableModel([
            ("Filename", lambda f: f.name),
            ("Original folder", lambda f: f.path.rpartition("/")[0] or "/"),
            ("Size", lambda f: human_size(f.size) if f.size is not None else "—"),
            ("Confidence", confidence_of),
            ("Status", lambda f: f.status),
        ])
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        layout.addWidget(self.table)

        select_row = QHBoxLayout()
        select_all = QPushButton("Select all")
        select_all.setObjectName("secondary")
        select_all.clicked.connect(lambda: self.model.set_all_checked(True))
        select_row.addWidget(select_all)
        select_none = QPushButton("Select none")
        select_none.setObjectName("secondary")
        select_none.clicked.connect(lambda: self.model.set_all_checked(False))
        select_row.addWidget(select_none)
        select_row.addStretch()
        self.recover_button = QPushButton("Recover selected to another drive…")
        self.recover_button.setEnabled(False)
        self.recover_button.clicked.connect(self._recover_selected)
        select_row.addWidget(self.recover_button)
        layout.addLayout(select_row)

    # -- source --------------------------------------------------------
    def _pick_partition(self) -> None:
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QListWidget

        dialog = QDialog(self)
        dialog.setWindowTitle("Choose the formatted partition")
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
            self._set_source(listing.currentItem().text().split("  —")[0].strip())

    def _pick_image(self) -> None:
        path = choose_open_file(
            self, "Choose a disk image",
            "Disk images (*.img *.dd *.iso *.bin);;All files (*)")
        if path:
            self._set_source(path)

    def _set_source(self, path: str) -> None:
        self.source = path
        self.source_label.setText(f"Source: {path}")
        self.scan_button.setEnabled(True)
        warnings = source_warnings(path)
        self.warn_label.setText("\n".join(warnings))
        log.info("Formatted scan source set: %s", path)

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
                + "\n\nScanning is read-only. Do not write anything onto "
                  "this partition. Continue?",
                QMessageBox.Ok | QMessageBox.Cancel)
            if answer != QMessageBox.Ok:
                return
        session = self.store.create_session(
            f"Formatted NTFS scan {self.source}", self.source,
            "partition", "formatted-ntfs")
        self.session_id = session.id
        self.model.clear()
        self.scan_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.recover_button.setEnabled(False)
        self.progress.setValue(0)
        self.progress.show()
        self.status_label.setText(
            "Searching for old NTFS records… a large partition takes "
            "a few minutes. Nothing is written to it.")
        self.skipped_count = 0
        self.worker = FormattedScanWorker(self.source, size_filter)
        self.worker.progress.connect(self._on_progress)
        self.worker.batch.connect(self._on_batch)
        self.worker.finished_ok.connect(self._on_scan_finished)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _cancel(self) -> None:
        if self.recover_worker is not None and self.recover_worker.isRunning():
            self.recover_worker.cancel()
            self.status_label.setText("Cancelling recovery…")
        elif self.worker is not None:
            self.worker.cancel.set()
            self.status_label.setText("Cancelling…")

    def _on_progress(self, done: int, total: int, records: int) -> None:
        self.progress.setValue(int(done * 100 / total) if total else 100)
        self.status_label.setText(
            f"Searching old NTFS records: {human_size(done)} of "
            f"{human_size(total)} read, {records} record(s) found so far…")

    def _on_batch(self, found: list[FoundFile], skipped: list[FoundFile]) -> None:
        self.skipped_count = len(skipped)
        if self.session_id is not None:
            self.store.add_found_files(self.session_id, found + skipped)
        self.model.set_files(found)

    def _on_scan_finished(self) -> None:
        self.progress.hide()
        self.cancel_button.setEnabled(False)
        self.scan_button.setEnabled(True)
        count = len(self.model.files)
        self.status_label.setText(
            f"Scan complete: {count} old NTFS file(s) shown, "
            f"{self.skipped_count} ignored by the size filter."
            + (" Select files and recover to a different drive."
               if count else
               " No surviving NTFS records with data were found — the "
               "old metadata may have been overwritten. Deep Scan "
               "carving is the remaining option."))
        self.recover_button.setEnabled(bool(count))
        if self.session_id is not None:
            self.store.set_status(self.session_id, "completed")

    def _on_failed(self, message: str) -> None:
        self.progress.hide()
        self.cancel_button.setEnabled(False)
        self.scan_button.setEnabled(True)
        self.status_label.setText(f"Failed: {message}")
        if self.session_id is not None:
            self.store.set_status(self.session_id, "failed")

    # -- recovery ------------------------------------------------------
    def _recover_selected(self) -> None:
        selected = self.model.selected_files()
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
            QMessageBox.critical(
                self, "Unsafe destination",
                "\n".join(errors)
                + "\n\nRecovered files must go to a different drive — "
                  "never onto the formatted partition.")
            return
        self.recover_button.setEnabled(False)
        self.status_label.setText(f"Recovering {len(selected)} file(s) to {dest}…")
        self.progress.setRange(0, len(selected))
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_button.setEnabled(True)
        self.recover_worker = RecoverWorker(
            self.source, selected, dest,
            recover_fn=recover_formatted_files, size_filter=size_filter)
        self.recover_worker.progress.connect(self._on_recover_progress)
        self.recover_worker.done.connect(lambda r: self._on_recovered(r, dest))
        self.recover_worker.failed.connect(self._on_failed)
        self.recover_worker.start()

    def _on_recover_progress(self, done: int, total: int, name: str) -> None:
        self.progress.setValue(done)
        self.status_label.setText(f"Recovering {done} of {total}: {name}")

    def _on_recovered(self, results: list[FoundFile], dest: str) -> None:
        self.progress.hide()
        self.progress.setRange(0, 100)
        self.cancel_button.setEnabled(False)
        self.recover_button.setEnabled(True)
        report_paths = None
        report_error = None
        if self.session_id is not None:
            for f in results:
                self.store.update_found_file_status(
                    self.session_id, f.path, f.status, f.sha256,
                    f.recovered_path, f.verified_bytes)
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
            + (f" Report error: {report_error}" if report_error else ""))
        by_path = {f.path: f for f in results}
        self.model.set_files(
            [by_path.get(f.path, f) for f in self.model.files])
        show_recovery_completion(self, results, dest, report_paths,
                                 report_error=report_error)
