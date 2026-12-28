"""Disk Imaging page (Phase 8).

Create a read-only forensic-style image of a disk or partition, so
recovery can work on the image instead of the (possibly failing)
original. Two methods: the built-in imager (zero-fills bad sectors
and records them) and GNU ddrescue (best for damaged media — it
retries bad areas and writes a mapfile). After imaging, the image can
be verified against the source and then used as a source in Quick
Scan / Deep Scan. Nothing here writes to the source.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.devices import enumerate_devices, human_size
from ..core.imaging import (
    ImageResult,
    ImagingError,
    VerifyResult,
    create_image,
    create_image_ddrescue,
    verify_image,
)
from ..core.logging_config import get_logger
from ..core.safe_reader import source_warnings
from .file_dialogs import choose_save_file

log = get_logger(__name__)


class _BaseImageWorker(QThread):
    progress = Signal(int, int)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, source: str, dest: str):
        super().__init__()
        self.source = source
        self.dest = dest
        self.cancel = threading.Event()

    def _on_progress(self, written: int, total: int) -> None:
        self.progress.emit(written, total)


class ImageWorker(_BaseImageWorker):
    def run(self) -> None:
        try:
            self.done.emit(create_image(
                self.source, self.dest,
                progress=self._on_progress, cancel=self.cancel))
        except ImagingError as exc:
            self.failed.emit(str(exc))


class DdrescueWorker(_BaseImageWorker):
    def run(self) -> None:
        try:
            self.done.emit(create_image_ddrescue(
                self.source, self.dest,
                progress=self._on_progress, cancel=self.cancel))
        except ImagingError as exc:
            self.failed.emit(str(exc))


class VerifyWorker(QThread):
    progress = Signal(int, int)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, source: str, image: str):
        super().__init__()
        self.source = source
        self.image = image
        self.cancel = threading.Event()

    def run(self) -> None:
        try:
            self.done.emit(verify_image(
                self.source, self.image,
                progress=lambda w, t: self.progress.emit(w, t),
                cancel=self.cancel))
        except Exception as exc:
            self.failed.emit(str(exc))


class ImagingPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.source: str | None = None
        self.dest: str | None = None
        self.result: ImageResult | None = None
        self.worker: QThread | None = None

        layout = QVBoxLayout(self)
        heading = QLabel("Disk Imaging")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        sub = QLabel(
            "Image a disk or partition before recovering from it — "
            "especially a failing one. The image is a byte-for-byte copy "
            "(bad sectors become zeros and are listed), so recovery can "
            "work on the image instead of the original. The source is "
            "always read-only; the image goes to a different device."
        )
        sub.setWordWrap(True)
        sub.setObjectName("subheading")
        layout.addWidget(sub)

        source_box = QGroupBox("Source")
        source_layout = QHBoxLayout(source_box)
        self.source_label = QLabel("No source selected.")
        self.source_label.setWordWrap(True)
        source_layout.addWidget(self.source_label, stretch=1)
        pick_disk = QPushButton("Choose disk / partition…")
        pick_disk.clicked.connect(self._pick_disk)
        source_layout.addWidget(pick_disk)
        layout.addWidget(source_box)

        dest_box = QGroupBox("Image destination")
        dest_layout = QHBoxLayout(dest_box)
        self.dest_label = QLabel("No destination selected.")
        self.dest_label.setWordWrap(True)
        dest_layout.addWidget(self.dest_label, stretch=1)
        pick_dest = QPushButton("Choose image file…")
        pick_dest.clicked.connect(self._pick_dest)
        dest_layout.addWidget(pick_dest)
        layout.addWidget(dest_box)

        method_box = QGroupBox("Method")
        method_layout = QVBoxLayout(method_box)
        self.method_imager = QRadioButton(
            "Built-in imager — reads the source in 1 MiB chunks; a chunk "
            "that fails is retried sector by sector, bad sectors become "
            "zeros and are listed in the report.")
        self.method_imager.setChecked(True)
        method_layout.addWidget(self.method_imager)
        self.method_ddrescue = QRadioButton(
            "GNU ddrescue — best for damaged media; retries bad areas "
            "several times and writes a mapfile next to the image "
            "(.map). Requires ddrescue (gddrescue) to be installed.")
        method_layout.addWidget(self.method_ddrescue)
        layout.addWidget(method_box)

        self.warn_label = QLabel("")
        self.warn_label.setWordWrap(True)
        self.warn_label.setObjectName("warning")
        layout.addWidget(self.warn_label)

        actions = QHBoxLayout()
        self.start_button = QPushButton("Start imaging")
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self._start_imaging)
        actions.addWidget(self.start_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("secondary")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel)
        actions.addWidget(self.cancel_button)
        self.verify_button = QPushButton("Verify image")
        self.verify_button.setEnabled(False)
        self.verify_button.clicked.connect(self._start_verify)
        actions.addWidget(self.verify_button)
        actions.addStretch()
        layout.addLayout(actions)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status_label = QLabel("")
        layout.addWidget(self.status_label)

        self.result_label = QLabel("")
        self.result_label.setWordWrap(True)
        layout.addWidget(self.result_label)
        self.bad_table = QTableWidget(0, 2)
        self.bad_table.setHorizontalHeaderLabels(["Bad area offset", "Length"])
        self.bad_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.bad_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.bad_table.hide()
        layout.addWidget(self.bad_table)

    # -- source / destination -------------------------------------------
    def _pick_disk(self) -> None:
        from PySide6.QtWidgets import QDialog, QListWidget, QVBoxLayout, QDialogButtonBox

        dialog = QDialog(self)
        dialog.setWindowTitle("Choose a disk or partition to image")
        dialog.resize(600, 300)
        vbox = QVBoxLayout(dialog)
        listing = QListWidget()
        for dev in enumerate_devices():
            listing.addItem(
                f"{dev.path}  —  {dev.model or dev.kind}  {human_size(dev.size)}"
                + ("  (system disk)" if dev.is_system else "")
                + ("  (mounted)" if dev.mountpoints else "")
            )
            for part in dev.partitions:
                listing.addItem(
                    f"{part.path}  —  partition, {part.fstype or 'unknown fs'}  "
                    f"{human_size(part.size)}"
                    + (f"  (mounted at {part.mountpoint})" if part.mountpoint else "")
                )
        vbox.addWidget(listing)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        vbox.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted and listing.currentItem():
            path = listing.currentItem().text().split("  —")[0].strip()
            self._set_source(path)

    def _pick_dest(self) -> None:
        path = choose_save_file(
            self, "Save disk image as",
            "Disk images (*.img *.dd *.bin);;All files (*)", "disk.img")
        if path:
            self.dest = path
            self.dest_label.setText(f"Image file: {path}")
            self._update_start_button()

    def _set_source(self, path: str) -> None:
        self.source = path
        self.source_label.setText(f"Source: {path}")
        warnings = source_warnings(path)
        self.warn_label.setText("\n".join(warnings))
        self._update_start_button()
        log.info("Imaging source set: %s", path)

    def _update_start_button(self) -> None:
        self.start_button.setEnabled(bool(self.source and self.dest))

    # -- imaging ---------------------------------------------------------
    def _start_imaging(self) -> None:
        if not self.source or not self.dest:
            return
        warnings = source_warnings(self.source)
        if warnings:
            answer = QMessageBox.warning(
                self, "Source has risks",
                "\n\n".join(warnings)
                + "\n\nImaging is read-only. Continue?",
                QMessageBox.Ok | QMessageBox.Cancel,
            )
            if answer != QMessageBox.Ok:
                return
        import os

        if os.path.exists(self.dest):
            answer = QMessageBox.warning(
                self, "Destination exists",
                f"{self.dest} already exists. Overwrite it?",
                QMessageBox.Ok | QMessageBox.Cancel,
            )
            if answer != QMessageBox.Ok:
                return
            os.remove(self.dest)
        self.result = None
        self.result_label.setText("")
        self.bad_table.hide()
        self.bad_table.setRowCount(0)
        self.verify_button.setEnabled(False)
        self.start_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.progress.setValue(0)
        self.progress.show()
        self.status_label.setText("Imaging…")
        worker_cls = DdrescueWorker if self.method_ddrescue.isChecked() else ImageWorker
        self.worker = worker_cls(self.source, self.dest)
        self.worker.progress.connect(self._on_progress)
        self.worker.done.connect(self._imaging_done)
        self.worker.failed.connect(self._imaging_failed)
        self.worker.start()

    def _on_progress(self, written: int, total: int) -> None:
        if total > 0:
            self.progress.setValue(int(written * 100 / total))
            self.status_label.setText(
                f"Imaging… {human_size(written)} of {human_size(total)}")

    def _imaging_done(self, result: ImageResult) -> None:
        self.progress.hide()
        self.cancel_button.setEnabled(False)
        self.start_button.setEnabled(True)
        self.result = result
        self.verify_button.setEnabled(True)
        lines = [
            f"Imaging finished in {result.duration_s:.1f} s "
            f"({result.method}): {human_size(result.bytes_written)} written.",
            f"SHA-256: {result.sha256}",
        ]
        if result.bad_ranges:
            lines.append(
                f"{len(result.bad_ranges)} bad area(s), "
                f"{human_size(result.bad_bytes)} unreadable — written as zeros.")
        else:
            lines.append("No bad sectors found.")
        if not result.complete:
            lines.append("Imaging was cancelled — the image is partial.")
        lines.append(
            "You can now scan this image in Quick Scan or Deep Scan "
            "instead of the original device.")
        self.result_label.setText("\n".join(lines))
        self.status_label.setText("Imaging finished.")
        if result.bad_ranges:
            self.bad_table.setRowCount(len(result.bad_ranges))
            for row, r in enumerate(result.bad_ranges):
                self.bad_table.setItem(row, 0, QTableWidgetItem(str(r.offset)))
                self.bad_table.setItem(row, 1, QTableWidgetItem(human_size(r.length)))
            self.bad_table.show()
        log.info("Imaging done: %s (%d bytes, %d bad)",
                 result.dest_path, result.bytes_written, result.bad_bytes)

    def _imaging_failed(self, message: str) -> None:
        self.progress.hide()
        self.cancel_button.setEnabled(False)
        self.start_button.setEnabled(True)
        self.status_label.setText(f"Imaging failed: {message}")

    def _cancel(self) -> None:
        if self.worker is not None and hasattr(self.worker, "cancel"):
            self.worker.cancel.set()
            self.status_label.setText("Cancelling…")

    # -- verification ------------------------------------------------------
    def _start_verify(self) -> None:
        if not self.source or not self.result:
            return
        self.verify_button.setEnabled(False)
        self.progress.setValue(0)
        self.progress.show()
        self.status_label.setText("Verifying image against the source…")
        self.worker = VerifyWorker(self.source, self.result.dest_path)
        self.worker.progress.connect(self._on_progress)
        self.worker.done.connect(self._verify_done)
        self.worker.failed.connect(self._imaging_failed)
        self.worker.start()

    def _verify_done(self, result: VerifyResult) -> None:
        self.progress.hide()
        self.verify_button.setEnabled(True)
        if result.match:
            text = "Verification passed: the image matches the source."
            if result.bad_areas_verified:
                text += (f" ({human_size(result.bad_areas_verified)} of "
                         "unreadable source areas verified as zeros in the image.)")
        else:
            text = (f"Verification FAILED: {len(result.mismatches)} area(s) differ "
                    "between the source and the image.")
        self.status_label.setText(text)
        log.info("Image verification: match=%s", result.match)
