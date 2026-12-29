"""Recovery Results page (Phase 7).

Browse the files a scan found, filter and search them, preview one
without executing it, and recover the selected ones to a different
device. Files come from the session store (Quick Scan and Deep Scan
both save their results there); pick a session to browse it.

Preview is read-only and bounded (see app.core.preview): text and
documents show extracted text, images show a thumbnail rendered from
the file's own bytes by QImage, and binary files show a hex dump.
Nothing is ever executed.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QHeaderView,
    QTableView,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..core.devices import human_size
from ..core.deepscan import recover_carved_files
from ..core.filters import (
    ALL_STATUSES,
    TYPE_GROUPS,
    FileFilter,
    FilterResult,
    apply_filter,
    file_type_group,
    sort_files,
)
from ..core.report import write_recovery_report
from ..core.logging_config import get_logger
from ..core.preview import preview_file
from ..core.safe_reader import validate_destination
from ..core.sessions import FoundFile, Session, SessionStore
from .file_dialogs import choose_directory, choose_recovery_destination
from .found_file_model import FoundFileTableModel
from .recovery_completion import completion_counts, show_recovery_completion
from .recovery_worker import RecoverWorker
from .size_filter_widget import SizeFilterWidget

log = get_logger(__name__)


def _fmt_date(mtime: int | None) -> str:
    if mtime is None:
        return "—"
    return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")


class ResultsPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.store = SessionStore()
        self.session: Session | None = None
        self.all_files: list[FoundFile] = []
        self.shown: list[FoundFile] = []
        self.recover_worker: RecoverWorker | None = None

        layout = QVBoxLayout(self)
        heading = QLabel("Recovery Results")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        sub = QLabel(
            "Browse what your scans found, filter it, preview a file "
            "without opening it, and recover the ones you want — to a "
            "different device than the one they came from."
        )
        sub.setWordWrap(True)
        sub.setObjectName("subheading")
        layout.addWidget(sub)

        # -- session picker ------------------------------------------
        session_row = QHBoxLayout()
        session_row.addWidget(QLabel("Session:"))
        self.session_combo = QComboBox()
        self.session_combo.currentIndexChanged.connect(self._on_session_changed)
        session_row.addWidget(self.session_combo, stretch=1)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("secondary")
        self.refresh_button.clicked.connect(self.refresh)
        session_row.addWidget(self.refresh_button)
        layout.addLayout(session_row)

        # -- filters ---------------------------------------------------
        filters_box = QGroupBox("Filter")
        filters_layout = QHBoxLayout(filters_box)
        self.type_combo = QComboBox()
        self.type_combo.addItem("All types")
        self.type_combo.addItems(list(TYPE_GROUPS.keys()) + ["Other"])
        self.type_combo.currentTextChanged.connect(self._apply_filters)
        filters_layout.addWidget(QLabel("Type:"))
        filters_layout.addWidget(self.type_combo)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search by name…")
        self.search_edit.textChanged.connect(self._apply_filters)
        filters_layout.addWidget(self.search_edit, stretch=1)
        self.status_combo = QComboBox()
        self.status_combo.addItem("All statuses")
        self.status_combo.addItems(ALL_STATUSES)
        self.status_combo.currentTextChanged.connect(self._apply_filters)
        filters_layout.addWidget(QLabel("Status:"))
        filters_layout.addWidget(self.status_combo)
        self.deleted_combo = QComboBox()
        self.deleted_combo.addItems(["All files", "Deleted only", "Live only"])
        self.deleted_combo.currentTextChanged.connect(self._apply_filters)
        filters_layout.addWidget(self.deleted_combo)
        layout.addWidget(filters_box)

        # Ignore-by-size: presets + custom KB/MB, persisted and
        # shared with Quick/Deep Scan; also enforced at recovery.
        self.size_filter_widget = SizeFilterWidget()
        self.size_filter_widget.changed.connect(self._apply_filters)
        layout.addWidget(self.size_filter_widget)

        size_row = QHBoxLayout()
        self.date_check = QCheckBox("Date from")
        self.date_check.stateChanged.connect(self._apply_filters)
        size_row.addWidget(self.date_check)
        self.date_from = QDateEdit()
        self.date_from.setCalendarPopup(True)
        self.date_from.dateChanged.connect(self._apply_filters)
        size_row.addWidget(self.date_from)
        size_row.addWidget(QLabel("to"))
        self.date_to = QDateEdit()
        self.date_to.setCalendarPopup(True)
        self.date_to.dateChanged.connect(self._apply_filters)
        size_row.addWidget(self.date_to)
        self.sort_combo = QComboBox()
        self.sort_combo.addItems(["Name", "Size", "Date", "Status"])
        self.sort_combo.currentTextChanged.connect(self._apply_filters)
        size_row.addWidget(QLabel("Sort:"))
        size_row.addWidget(self.sort_combo)
        size_row.addStretch()
        layout.addLayout(size_row)

        self.count_label = QLabel("")
        layout.addWidget(self.count_label)

        # -- results table ---------------------------------------------
        # Virtualised model/view (see found_file_model): reopening a
        # 100k-file Deep Scan session must not build 700k items.
        self.model = FoundFileTableModel([
            ("Filename", lambda f: f.name),
            ("Folder", lambda f: f.path.rsplit("/", 1)[0] or "/"),
            ("Size", lambda f: human_size(f.size)
             if f.size is not None else "—"),
            ("Date", lambda f: _fmt_date(f.mtime)),
            ("Status", lambda f: f.status),
            ("Type", lambda f: file_type_group(f)),
        ], checked_default=False, parent=self)
        self.model.dataChanged.connect(
            lambda *_: self._update_recover_button())
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setEditTriggers(QTableView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setColumnWidth(0, 32)
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.Stretch)
        self.table.selectionModel().selectionChanged.connect(
            lambda *_: self._on_selection_changed())
        layout.addWidget(self.table, stretch=1)

        select_row = QHBoxLayout()
        select_all = QPushButton("Select all")
        select_all.setObjectName("secondary")
        select_all.clicked.connect(lambda: self._set_all_checked(True))
        select_row.addWidget(select_all)
        select_none = QPushButton("Select none")
        select_none.setObjectName("secondary")
        select_none.clicked.connect(lambda: self._set_all_checked(False))
        select_row.addWidget(select_none)
        self.hex_button = QPushButton("View hex…")
        self.hex_button.setObjectName("secondary")
        self.hex_button.clicked.connect(self._view_hex)
        select_row.addWidget(self.hex_button)
        self.dupes_button = QPushButton("Find duplicates…")
        self.dupes_button.setObjectName("secondary")
        self.dupes_button.clicked.connect(self._find_duplicates)
        select_row.addWidget(self.dupes_button)
        select_row.addStretch()
        self.recover_button = QPushButton("Recover selected…")
        self.recover_button.setEnabled(False)
        self.recover_button.clicked.connect(self._recover_selected)
        select_row.addWidget(self.recover_button)
        layout.addLayout(select_row)
        recover_row = QHBoxLayout()
        self.recover_progress = QProgressBar()
        self.recover_progress.hide()
        recover_row.addWidget(self.recover_progress, stretch=1)
        self.recover_cancel = QPushButton("Cancel recovery")
        self.recover_cancel.setObjectName("secondary")
        self.recover_cancel.setEnabled(False)
        self.recover_cancel.clicked.connect(self._cancel_recovery)
        recover_row.addWidget(self.recover_cancel)
        layout.addLayout(recover_row)
        self.recover_status = QLabel("")
        layout.addWidget(self.recover_status)

        # -- preview ----------------------------------------------------
        preview_box = QGroupBox("Preview")
        preview_layout = QVBoxLayout(preview_box)
        self.preview_info = QLabel("Select a file to preview it.")
        self.preview_info.setWordWrap(True)
        preview_layout.addWidget(self.preview_info)
        self.preview_image = QLabel()
        self.preview_image.setAlignment(Qt.AlignCenter)
        self.preview_image.hide()
        preview_layout.addWidget(self.preview_image)
        self.preview_text = QTextEdit()
        self.preview_text.setReadOnly(True)
        self.preview_text.setMaximumHeight(220)
        preview_layout.addWidget(self.preview_text)
        layout.addWidget(preview_box)

        self.refresh()

    # -- sessions ------------------------------------------------------
    def refresh(self) -> None:
        sessions = self.store.list_sessions()
        current_id = self.session.id if self.session else None
        self.session_combo.blockSignals(True)
        self.session_combo.clear()
        for s in sessions:
            self.session_combo.addItem(
                f"#{s.id}  {s.name}  [{s.status}, {s.files_found} file(s)]", s.id)
        self.session_combo.blockSignals(False)
        if sessions:
            idx = 0
            if current_id is not None:
                for i, s in enumerate(sessions):
                    if s.id == current_id:
                        idx = i
                        break
            self.session_combo.setCurrentIndex(idx)
            self._load_session(sessions[idx])
        else:
            self.session = None
            self.all_files = []
            self._apply_filters()

    def _on_session_changed(self, index: int) -> None:
        if index < 0:
            return
        session_id = self.session_combo.itemData(index)
        session = self.store.get_session(session_id)
        if session is not None:
            self._load_session(session)

    def select_session(self, session_id: int) -> None:
        """Load a session by id (used by the History page's Open action)."""
        self.refresh()
        for index in range(self.session_combo.count()):
            if self.session_combo.itemData(index) == session_id:
                self.session_combo.setCurrentIndex(index)
                return

    def _load_session(self, session: Session) -> None:
        self.session = session
        self.all_files = self.store.list_found_files(session.id)
        self._apply_filters()
        log.info("Results page loaded session #%d (%d files)",
                 session.id, len(self.all_files))

    # -- filters --------------------------------------------------------
    def _current_filter(self) -> FileFilter:
        type_group = self.type_combo.currentText()
        if type_group == "All types":
            type_group = None
        status = self.status_combo.currentText()
        statuses = set() if status == "All statuses" else {status}
        deleted = self.deleted_combo.currentText()
        deleted_only = {"Deleted only": True, "Live only": False}.get(deleted)
        size_filter = self.size_filter_widget.size_filter()
        date_from = date_to = None
        if self.date_check.isChecked():
            start = datetime.combine(self.date_from.date().toPython(),
                                     datetime.min.time())
            end = datetime.combine(self.date_to.date().toPython(),
                                   datetime.max.time())
            date_from, date_to = int(start.timestamp()), int(end.timestamp())
        return FileFilter(
            type_group=type_group,
            name_contains=self.search_edit.text().strip() or None,
            min_size=size_filter.min_bytes,
            max_size=size_filter.max_bytes,
            date_from=date_from,
            date_to=date_to,
            statuses=statuses,
            deleted_only=deleted_only,
        )

    def _apply_filters(self) -> None:
        result: FilterResult = apply_filter(self.all_files, self._current_filter())
        sort_key = self.sort_combo.currentText().lower()
        self.shown = sort_files(result.files, sort_key)
        self.model.set_files(self.shown)
        hidden = []
        # Count only — browsing must not mutate file statuses.
        size_filter = self.size_filter_widget.size_filter()
        size_skipped = sum(
            1 for f in self.all_files
            if not f.is_dir and size_filter.skip_reason(f.size))
        if size_skipped:
            hidden.append(f"{size_skipped} ignored by the size filter")
        if result.hidden_no_size:
            hidden.append(f"{result.hidden_no_size} hidden (no size recorded)")
        if result.hidden_no_date:
            hidden.append(f"{result.hidden_no_date} hidden (no date recorded)")
        self.count_label.setText(
            f"Showing {len(self.shown)} of {result.total} file(s)"
            + (f" — {'; '.join(hidden)}" if hidden else ""))
        self._update_recover_button()

    def _set_all_checked(self, checked: bool) -> None:
        self.model.set_all_checked(checked)
        self._update_recover_button()

    def _update_recover_button(self) -> None:
        self.recover_button.setEnabled(
            self.model.checked_count > 0 and self.session is not None)

    def _selected_files(self) -> list[FoundFile]:
        return self.model.selected_files()

    # -- preview --------------------------------------------------------
    def _on_selection_changed(self) -> None:
        selected = self.table.selectionModel().selectedRows()
        if not selected or self.session is None:
            return
        row = selected[0].row()
        found = self.shown[row]
        try:
            preview = preview_file(self.session.source_path, found)
        except Exception as exc:
            self.preview_info.setText(f"Preview failed: {exc}")
            self.preview_text.setPlainText("")
            self.preview_image.hide()
            return
        bits = []
        if preview.format:
            bits.append(f"Format: {preview.format}")
        if preview.width is not None and preview.height is not None:
            bits.append(f"Dimensions: {preview.width} × {preview.height}")
        bits.append(f"Read: {human_size(preview.bytes_read)}"
                    + (" (truncated)" if preview.truncated else ""))
        if preview.note:
            bits.append(preview.note)
        self.preview_info.setText("  •  ".join(bits))
        if preview.kind == "image" and preview.data:
            image = QImage.fromData(preview.data)
            if not image.isNull():
                pixmap = QPixmap.fromImage(image)
                self.preview_image.setPixmap(
                    pixmap.scaled(480, 300, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                self.preview_image.show()
                self.preview_text.setPlainText("")
                return
            self.preview_info.setText(
                self.preview_info.text()
                + "  •  Thumbnail could not be rendered from the bytes read.")
        self.preview_image.hide()
        self.preview_text.setPlainText(preview.text or "")

    # -- hex viewer + duplicates ------------------------------------------
    def _view_hex(self) -> None:
        """Show the first 64 KiB of the selected file as hex + ASCII."""
        from ..core.preview import read_found_head
        from .hex_viewer import HexViewerDialog

        selected = self.table.selectionModel().selectedRows()
        if not selected or self.session is None:
            QMessageBox.information(self, "View hex", "Select a file first.")
            return
        found = self.shown[selected[0].row()]
        try:
            data, _truncated, note = read_found_head(
                self.session.source_path, found, 64 * 1024)
        except Exception as exc:
            QMessageBox.warning(self, "View hex", f"Could not read the file: {exc}")
            return
        if note is not None and not data:
            QMessageBox.information(self, "View hex", note)
            return
        total = min(found.size or len(data), len(data))
        dialog = HexViewerDialog(
            self, f"Hex — {found.name}",
            lambda off, length: data[off:off + length], total,
            note=(f"Showing the first {total} bytes of this file. "
                  "Read-only; nothing here executes or writes."))
        dialog.exec()

    def _find_duplicates(self) -> None:
        """Find identical files inside a folder (usually the recovery
        destination) and report the groups."""
        from PySide6.QtCore import QThread, Signal

        from ..core.duplicates import find_duplicates

        folder = choose_directory(self, "Find duplicates in folder")
        if not folder:
            return

        class DupWorker(QThread):
            done = Signal(object)
            failed = Signal(str)

            def run(self) -> None:
                try:
                    self.done.emit(find_duplicates(folder))
                except Exception as exc:
                    self.failed.emit(str(exc))

        self._dup_worker = DupWorker()
        self._dup_worker.done.connect(self._dupes_done)
        self._dup_worker.failed.connect(
            lambda msg: QMessageBox.warning(self, "Find duplicates", msg))
        self._dup_worker.start()

    def _dupes_done(self, result) -> None:
        from ..core.devices import human_size
        from PySide6.QtWidgets import QDialog, QTextEdit

        if not result.groups:
            QMessageBox.information(
                self, "Find duplicates",
                f"No duplicates found in {result.files_scanned} file(s).")
            return
        wasted = sum(g.wasted_bytes for g in result.groups)
        lines = [
            f"{len(result.groups)} duplicate group(s) in "
            f"{result.files_scanned} file(s) — "
            f"{human_size(wasted)} could be freed by keeping one copy each.",
            "",
        ]
        for group in result.groups:
            lines.append(
                f"{human_size(group.size)} × {group.count} — "
                f"sha256 {group.sha256[:16]}…")
            lines.extend(f"  {p}" for p in group.paths)
            lines.append("")
        dialog = QDialog(self)
        dialog.setWindowTitle("Duplicate files")
        dialog.resize(700, 400)
        vbox = QVBoxLayout(dialog)
        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n".join(lines))
        vbox.addWidget(text)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        vbox.addWidget(close)
        dialog.exec()

    # -- recovery --------------------------------------------------------
    def _recover_selected(self) -> None:
        if self.session is None:
            return
        files = self._selected_files()
        if not files:
            return
        size_filter = self.size_filter_widget.valid_or_warn(self)
        if size_filter is None:
            return
        dest = choose_recovery_destination(self, self.session.source_path)
        if not dest:
            return
        dest = str(Path(dest).expanduser().absolute())
        errors = validate_destination(self.session.source_path, dest)
        if errors:
            QMessageBox.warning(self, "Unsafe destination", "\n".join(errors))
            return
        self.recover_button.setEnabled(False)
        self.recover_progress.setRange(0, len(files))
        self.recover_progress.setValue(0)
        self.recover_progress.show()
        self.recover_cancel.setEnabled(True)
        self.recover_status.setText(
            f"Recovering {len(files)} file(s) to {dest}…")
        # Deep Scan sessions hold carved byte spans: they must go
        # through carved recovery, not icat. Quick sessions use the
        # filesystem readers.
        recover_fn = (recover_carved_files
                      if self.session.scan_type == "deep" else None)
        self.recover_worker = RecoverWorker(
            self.session.source_path, files, dest,
            recover_fn=recover_fn, size_filter=size_filter)
        self.recover_worker.progress.connect(self._recover_progress)
        self.recover_worker.done.connect(
            lambda r: self._recover_done(r, dest))
        self.recover_worker.failed.connect(self._recover_failed)
        self.recover_worker.start()

    def _recover_progress(self, done: int, total: int, name: str) -> None:
        self.recover_progress.setValue(done)
        self.recover_status.setText(f"Recovering {done} of {total}: {name}")

    def _cancel_recovery(self) -> None:
        if self.recover_worker is not None and self.recover_worker.isRunning():
            self.recover_worker.cancel()
            self.recover_cancel.setEnabled(False)
            self.recover_status.setText("Cancelling recovery…")

    def _recover_done(self, results: list[FoundFile], dest: str) -> None:
        self.recover_progress.hide()
        self.recover_cancel.setEnabled(False)
        if self.session is None:
            return
        cancelled = bool(self.recover_worker and self.recover_worker.cancelled)
        for f in results:
            self.store.update_found_file_status(
                self.session.id, f.path, f.status, f.sha256,
                f.recovered_path, f.verified_bytes)
        report_paths = None
        report_error = None
        try:
            report_paths = write_recovery_report(self.session, results, dest)
        except OSError as exc:
            report_error = str(exc)
        counts = completion_counts(results)
        self.recover_status.setText(
            f"Recovery finished: {counts['recovered']} recovered and "
            f"verified, {counts['partial']} partial, {counts['failed']} "
            f"failed, {counts['skipped']} skipped by size filter. "
            f"Destination folder (exact): {dest}"
            + (f" Report error: {report_error}" if report_error else ""))
        self._load_session(self.session)
        self._update_recover_button()
        show_recovery_completion(self, results, dest, report_paths,
                                 cancelled=cancelled,
                                 report_error=report_error)

    def _recover_failed(self, message: str) -> None:
        self.recover_progress.hide()
        self.recover_cancel.setEnabled(False)
        QMessageBox.warning(self, "Recovery failed", message)
        self._update_recover_button()
