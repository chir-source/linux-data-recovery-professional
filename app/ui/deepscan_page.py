"""Deep Scan page (Phase 4).

Sector-by-sector carving with the Rust ``ldr-scanner`` core: pick a
partition or disk image, choose the file types to look for, and scan.
Progress shows throughput and ETA; Pause stops at the last 1 MiB
checkpoint and Resume continues from it, so a paused scan never
re-reports files it already found. Results are carved byte spans —
high confidence when the size came from the format itself (footer,
header size, structure walk), low confidence when it is a cap estimate.

Threading: the scanner client's callbacks run on its reader thread and
must never touch widgets. They push events onto a queue; a QTimer on
the GUI thread drains it. Touching widgets from the reader thread
deadlocks Qt (seen once as a hung test run).
"""

from __future__ import annotations

import queue
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QHeaderView,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from pathlib import Path

from ..core.deepscan import DeepScanClient, FORMAT_EXTENSIONS, recover_carved_files
from ..core.filters import partition_by_size
from ..core.devices import enumerate_devices, human_size
from ..core.filesystems import blkid_type, identify_source
from ..core.logging_config import get_logger
from ..core.quickscan import QuickScanError
from ..core.report import write_recovery_report
from ..core.safe_reader import source_warnings, validate_destination
from ..core.sessions import FoundFile, SessionStore
from .file_dialogs import choose_open_file, choose_recovery_destination
from .found_file_model import FoundFileTableModel
from .recovery_completion import completion_counts, show_recovery_completion
from .recovery_worker import RecoverWorker
from .size_filter_widget import SizeFilterWidget

log = get_logger(__name__)

# GUI-thread drain budget per timer tick. The old unbounded drain
# plus a full table rebuild per found file saturated the GUI thread
# when a scan found thousands of files: the whole window hung and
# even Pause was unclickable (v0.1.1, real Mint PC). Events beyond
# the budget wait for the next tick (100 ms later); progress and
# checkpoint events coalesce to the latest in each batch.
DRAIN_MAX_EVENTS = 250
DRAIN_BUDGET_SECONDS = 0.005


def format_scan_status(offset: int, total: int, rate: int, eta: int,
                       found: int, elapsed_seconds: float) -> str:
    """Progress line with decimal percent, so the first minutes of a
    huge partition do not sit at a frozen-looking 0%."""
    percent = (offset * 100.0 / total) if total else 0.0
    elapsed = int(elapsed_seconds)
    return (
        f"Scanning {human_size(offset)} of {human_size(total)} "
        f"({percent:.2f}%) — {human_size(rate)}/s, "
        f"about {eta // 60}m {eta % 60}s left, "
        f"elapsed {elapsed // 60}m {elapsed % 60:02d}s. "
        f"{found} file(s) found."
    )


FORMAT_GROUPS: list[tuple[str, list[str]]] = [
    ("Images", ["jpg", "png", "gif", "bmp", "tiff", "cr2"]),
    ("Video", ["mp4", "mov", "avi", "mkv"]),
    ("Audio", ["mp3", "wav", "flac"]),
    ("Documents", ["pdf", "doc", "docx", "xlsx", "pptx", "txt"]),
    ("Archives", ["zip", "rar", "7z"]),
]


class DeepScanPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.store = SessionStore()
        self.session_id: int | None = None
        self.source: str | None = None
        self.found: list[FoundFile] = []
        self._found_paths: set[str] = set()
        self.client: DeepScanClient | None = None
        self.recover_worker: RecoverWorker | None = None
        self.checkpoint = 0
        self.total = 0
        self.skipped_count = 0
        self._scanning = False
        self._scan_started_at = 0.0
        self._last_progress: tuple[int, int, int, int] | None = None
        # Events from the scanner's reader thread; drained on the GUI
        # thread by a timer (never touch widgets from that thread).
        self._events: queue.Queue = queue.Queue()
        # Progress/checkpoint/terminal coalesce into slots (latest
        # wins) instead of queueing behind thousands of file events,
        # so progress and Pause stay live during a result flood.
        self._pending_progress: tuple[int, int, int, int] | None = None
        self._pending_checkpoint: int | None = None
        self._terminal: tuple[str, object] | None = None
        self._drain_timer = QTimer(self)
        self._drain_timer.timeout.connect(self._drain_events)
        self._drain_timer.start(100)
        # 1 s heartbeat: keeps the elapsed time ticking (and the page
        # visibly alive) even while the scanner is inside one chunk.
        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.timeout.connect(self._heartbeat)
        self._heartbeat_timer.start(1000)

        layout = QVBoxLayout(self)
        heading = QLabel("Deep Scan")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        sub = QLabel(
            "Scan the whole device sector by sector for file signatures, "
            "even where the filesystem is gone. Files are found by their "
            "contents, so original filenames are lost — recovered files "
            "are named by their byte offset. Low-confidence results have "
            "an estimated size; check the file after recovery."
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

        formats_box = QGroupBox("File types to carve")
        formats_layout = QHBoxLayout(formats_box)
        self.format_boxes: dict[str, QCheckBox] = {}
        for group, formats in FORMAT_GROUPS:
            col = QVBoxLayout()
            col.addWidget(QLabel(group))
            for fmt in formats:
                box = QCheckBox(f"{fmt.upper()} (.{FORMAT_EXTENSIONS[fmt]})")
                box.setChecked(True)
                self.format_boxes[fmt] = box
                col.addWidget(box)
            formats_layout.addLayout(col)
        formats_layout.addStretch()
        layout.addWidget(formats_box)

        self.size_filter_widget = SizeFilterWidget()
        layout.addWidget(self.size_filter_widget)

        actions = QHBoxLayout()
        self.scan_button = QPushButton("Start Deep Scan")
        self.scan_button.setEnabled(False)
        self.scan_button.clicked.connect(self._start_scan)
        actions.addWidget(self.scan_button)
        self.pause_button = QPushButton("Pause")
        self.pause_button.setObjectName("secondary")
        self.pause_button.setEnabled(False)
        self.pause_button.clicked.connect(self._pause_scan)
        actions.addWidget(self.pause_button)
        self.resume_button = QPushButton("Resume")
        self.resume_button.setObjectName("secondary")
        self.resume_button.setEnabled(False)
        self.resume_button.clicked.connect(self._resume_scan)
        actions.addWidget(self.resume_button)
        actions.addStretch()
        layout.addLayout(actions)

        self.progress = QProgressBar()
        # Permille x10 so early progress on a huge partition moves.
        self.progress.setRange(0, 10000)
        self.progress.setValue(0)
        layout.addWidget(self.progress)
        self.status_label = QLabel("")
        layout.addWidget(self.status_label)

        # Virtualised model/view: only visible rows are rendered, no
        # per-row widgets/items (the v0.1.2 not-responding cause).
        self.model = FoundFileTableModel([
            ("Filename", lambda f: f.name),
            ("Offset", lambda f: str(int(f.inode)) if f.inode else "—"),
            ("Format", lambda f: f.name.rsplit(".", 1)[-1].upper()
             if "." in f.name else "—"),
            ("Size", lambda f: human_size(f.size)
             if f.size is not None else "—"),
            ("Confidence / method", lambda f: f.status),
        ], checked_default=True, parent=self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setEditTriggers(QTableView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setColumnWidth(0, 32)
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.Stretch)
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
            self.fs_label.setText(
                f"Filesystem: {info.display_name}"
                + (f" — {info.label}" if info.label else "")
                + (f" — {human_size(info.total_size)}" if info.total_size else "")
                + (f" (blkid: {blkid})" if blkid else " (blkid found nothing — deep scan does not need a filesystem)")
            )
        except Exception as exc:
            self.fs_label.setText(f"Could not identify the filesystem: {exc} — deep scan does not need one.")
        warnings = source_warnings(path) if kind == "partition" else []
        self.warn_label.setText("\n".join(warnings))
        self.scan_button.setEnabled(True)
        log.info("Deep scan source set: %s (%s)", path, kind)

    def _selected_formats(self) -> list[str]:
        return [fmt for fmt, box in self.format_boxes.items() if box.isChecked()]

    # -- scan ----------------------------------------------------------
    def _start_scan(self) -> None:
        if not self.source:
            return
        if self.size_filter_widget.valid_or_warn(self) is None:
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
        formats = self._selected_formats()
        if not formats:
            QMessageBox.information(self, "No file types", "Tick at least one file type to carve.")
            return
        session = self.store.create_session(
            f"Deep scan {self.source}", self.source, "partition", "deep"
        )
        self.session_id = session.id
        self.found = []
        self.skipped_count = 0
        self._found_paths = set()
        self.checkpoint = 0
        self.model.clear()
        self._run_scan(start_offset=0, formats=formats)

    def _resume_scan(self) -> None:
        if not self.source:
            return
        self._run_scan(start_offset=self.checkpoint, formats=self._selected_formats())

    def _run_scan(self, start_offset: int, formats: list[str]) -> None:
        assert self.source is not None
        self._scanning = True
        self._scan_started_at = time.monotonic()
        self._last_progress = None
        self.scan_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.pause_button.setEnabled(True)
        self.recover_button.setEnabled(False)
        self.status_label.setText(
            f"Deep scanning from byte {start_offset}…" if start_offset else "Deep scanning…"
        )
        self.client = DeepScanClient(self.source, session_id=self.session_id)
        # Callbacks run on the reader thread: only enqueue, never touch
        # widgets. _drain_events (GUI thread) applies them.
        self.client.on_file = lambda f: self._events.put(("file", f))
        self._pending_progress = None
        self._pending_checkpoint = None
        self._terminal = None
        self.client.on_progress = lambda o, t, r, e: setattr(
            self, "_pending_progress", (o, t, r, e))
        self.client.on_checkpoint = lambda o: setattr(
            self, "_pending_checkpoint", o)
        self.client.on_done = lambda n, b: setattr(
            self, "_terminal", ("done", (n, b)))
        self.client.on_error = lambda m: setattr(
            self, "_terminal", ("error", m))
        try:
            self.client.start(start_offset=start_offset, formats=formats)
        except Exception as exc:
            self._on_error(str(exc))

    def _pause_scan(self) -> None:
        """Pause without blocking the GUI thread.

        client.pause() joins the reader thread (up to 10 s); calling
        it here froze the window and Pause itself looked dead.
        Terminate now, join/flush on a helper thread, and apply the
        result via the terminal slot once queued files are drained.
        """
        if self.recover_worker is not None and self.recover_worker.isRunning():
            self.recover_worker.cancel()
            self.pause_button.setEnabled(False)
            self.status_label.setText("Cancelling recovery…")
            return
        if self.client is None or not self._scanning:
            return
        self._scanning = False
        self.pause_button.setEnabled(False)
        self.status_label.setText("Pausing…")
        client = self.client

        def finish_pause() -> None:
            checkpoint = client.pause()
            self._terminal = ("paused", checkpoint)

        threading.Thread(target=finish_pause, daemon=True).start()

    def _on_paused(self, checkpoint: int) -> None:
        self.checkpoint = checkpoint
        self.resume_button.setEnabled(True)
        self.scan_button.setEnabled(True)
        self.recover_button.setEnabled(bool(self.found))
        self.status_label.setText(
            f"Paused at byte {checkpoint} ({human_size(checkpoint)}). "
            f"{len(self.found)} file(s) found so far — Resume continues from here."
        )
        if self.session_id is not None:
            self.store.set_status(self.session_id, "paused")
        log.info("Deep scan paused at checkpoint %d", checkpoint)

    def _drain_events(self) -> None:
        """Apply queued found files on the GUI thread, bounded.

        At most DRAIN_MAX_EVENTS files or DRAIN_BUDGET_SECONDS per
        tick; the rest wait 100 ms. Progress/checkpoint come from
        coalescing slots, so they render every tick even while a
        file backlog drains. Terminal events apply only once the
        file queue is empty, so no found file is lost.
        """
        deadline = time.monotonic() + DRAIN_BUDGET_SECONDS
        files: list[FoundFile] = []
        for _ in range(DRAIN_MAX_EVENTS):
            try:
                kind, payload = self._events.get_nowait()
            except queue.Empty:
                break
            if kind == "file":
                files.append(payload)
            if time.monotonic() >= deadline:
                break
        if files:
            self._on_files_batch(files)
        if self._pending_checkpoint is not None:
            self._on_checkpoint(self._pending_checkpoint)
            self._pending_checkpoint = None
        if self._pending_progress is not None and self._terminal is None:
            self._on_progress(*self._pending_progress)
            self._pending_progress = None
        if self._terminal is not None and self._events.empty():
            kind, payload = self._terminal
            self._terminal = None
            if kind == "done":
                self._on_done(*payload)  # type: ignore[arg-type]
            elif kind == "paused":
                self._on_paused(payload)  # type: ignore[arg-type]
            else:
                self._on_error(payload)  # type: ignore[arg-type]

    def _on_files_batch(self, batch: list[FoundFile]) -> None:
        # A resumed scan re-emits files found before the pause (it
        # restarts from the last checkpoint, up to 1 MiB back). The
        # session store dedupes them; the table must too — with a set,
        # not an O(n) scan per file.
        new = [f for f in batch if f.path not in self._found_paths]
        if not new:
            return
        for f in new:
            self._found_paths.add(f.path)
        # Ignore-by-size on scan results: outside-range carved files
        # are counted as skipped and not shown/selectable. The raw
        # scan still reads the whole source (a carved size is only
        # known once found) and the session store keeps every find.
        try:
            kept, skipped = partition_by_size(
                new, self.size_filter_widget.size_filter())
        except ValueError:
            kept, skipped = new, []
        self.skipped_count += len(skipped)
        if kept:
            self.found.extend(kept)
            self.model.append_files(kept)

    def _on_file(self, found: FoundFile) -> None:
        self._on_files_batch([found])

    def _heartbeat(self) -> None:
        if self._scanning and self._last_progress is not None:
            self._render_progress()

    def _render_progress(self) -> None:
        assert self._last_progress is not None
        offset, total, rate, eta = self._last_progress
        self.total = total
        if total:
            self.progress.setValue(int(offset * 10000 / total))
        self.status_label.setText(format_scan_status(
            offset, total, rate, eta, len(self.found),
            time.monotonic() - self._scan_started_at,
        ))

    def _on_progress(self, offset: int, total: int, rate: int, eta: int) -> None:
        self._last_progress = (offset, total, rate, eta)
        self._render_progress()

    def _on_checkpoint(self, offset: int) -> None:
        self.checkpoint = offset

    def _on_done(self, files_found: int, bytes_scanned: int) -> None:
        self._scanning = False
        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.scan_button.setEnabled(True)
        self.progress.setValue(10000)
        self.status_label.setText(
            f"Deep scan complete: {len(self.found)} file(s) shown, "
            f"{self.skipped_count} ignored by the size filter, in "
            f"{human_size(bytes_scanned)} scanned. Select the files to recover."
        )
        self.recover_button.setEnabled(bool(self.found))
        if self.session_id is not None:
            self.store.set_status(self.session_id, "completed")

    def _on_error(self, message: str) -> None:
        self._scanning = False
        self.pause_button.setEnabled(False)
        self.scan_button.setEnabled(True)
        self.status_label.setText(f"Deep scan failed: {message}")
        if self.session_id is not None:
            self.store.set_status(self.session_id, "failed")

    # -- results -------------------------------------------------------
    def _fill_table(self) -> None:
        """Reset the model — only after recovery, never per file."""
        self._found_paths = {f.path for f in self.found}
        self.model.set_files(self.found)

    def _set_all_checked(self, checked: bool) -> None:
        self.model.set_all_checked(checked)

    def _selected_files(self) -> list[FoundFile]:
        return self.model.selected_files()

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
        # Copy on a worker thread with progress + cancel: doing this
        # in the button handler froze the window for the whole copy.
        self.recover_button.setEnabled(False)
        self.pause_button.setText("Cancel recovery")
        self.pause_button.setEnabled(True)
        self.progress.setRange(0, len(selected))
        self.progress.setValue(0)
        self.status_label.setText(
            f"Recovering {len(selected)} file(s) to {dest}…")
        self.recover_worker = RecoverWorker(
            self.source, selected, dest, recover_fn=recover_carved_files,
            size_filter=size_filter)
        self.recover_worker.progress.connect(self._on_recover_progress)
        self.recover_worker.done.connect(
            lambda r: self._on_recovered(r, dest))
        self.recover_worker.failed.connect(self._on_recover_failed)
        self.recover_worker.start()

    def _on_recover_progress(self, done: int, total: int, name: str) -> None:
        self.progress.setValue(done)
        self.status_label.setText(f"Recovering {done} of {total}: {name}")

    def _on_recover_failed(self, message: str) -> None:
        self._finish_recovery_ui()
        self.status_label.setText(f"Recovery failed: {message}")

    def _finish_recovery_ui(self) -> None:
        self.pause_button.setText("Pause")
        self.pause_button.setEnabled(False)
        self.progress.setRange(0, 10000)
        self.progress.setValue(0)
        self.recover_button.setEnabled(bool(self.found))

    def _on_recovered(self, results: list[FoundFile], dest: str) -> None:
        cancelled = bool(self.recover_worker and self.recover_worker.cancelled)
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
        self._finish_recovery_ui()
        self.status_label.setText(
            ("Recovery cancelled. " if cancelled else "Recovery finished: ")
            + f"{counts['recovered']} recovered and verified, "
            f"{counts['partial']} partial, {counts['failed']} failed, "
            f"{counts['skipped']} skipped by size filter. "
            f"Destination folder (exact): {dest}"
            + (f" Report error: {report_error}" if report_error else "")
        )
        # Merge statuses back without dropping unrecovered results.
        by_path = {f.path: f for f in results}
        self.found = [by_path.get(f.path, f) for f in self.found]
        self._fill_table()
        self.recover_button.setEnabled(bool(self.found))
        show_recovery_completion(self, results, dest, report_paths,
                                 cancelled=cancelled,
                                 report_error=report_error)
