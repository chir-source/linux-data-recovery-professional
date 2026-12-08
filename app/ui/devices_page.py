"""Storage Devices page (Phase 2).

Lists real block devices from ``lsblk`` with model, capacity, type,
transport, filesystem, mount status and system-disk marking. Selecting a
device shows its partitions and SMART health (queried on selection only,
because smartctl can be slow). Warnings are shown for mounted and
system devices — scanning them is possible, but the user is told the
risk first. Nothing here writes to a device.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..core.devices import Device, enumerate_devices, get_smart, human_size
from ..core.logging_config import get_logger

log = get_logger(__name__)


class DevicesPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.devices: list[Device] = []
        layout = QVBoxLayout(self)

        heading = QLabel("Storage Devices")
        heading.setObjectName("heading")
        layout.addWidget(heading)

        sub = QLabel(
            "All access from this application is read-only. Mounted and system "
            "devices are marked — image them first if the data matters, and "
            "never recover files back onto the device they came from."
        )
        sub.setWordWrap(True)
        sub.setObjectName("subheading")
        layout.addWidget(sub)

        toolbar = QHBoxLayout()
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh)
        toolbar.addWidget(refresh)
        self.status_label = QLabel("")
        toolbar.addWidget(self.status_label)
        toolbar.addStretch()
        layout.addLayout(toolbar)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["Device", "Model", "Capacity", "Type", "Transport",
             "Filesystem", "Mounted", "System disk"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.currentCellChanged.connect(self._on_selected)
        layout.addWidget(self.table)

        details_box = QGroupBox("Selected device")
        details_layout = QVBoxLayout(details_box)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(220)
        details_layout.addWidget(self.details)
        details_buttons = QHBoxLayout()
        self.smart_button = QPushButton("SMART details…")
        self.smart_button.setObjectName("secondary")
        self.smart_button.clicked.connect(self._show_smart_details)
        details_buttons.addWidget(self.smart_button)
        self.fsinfo_button = QPushButton("Filesystem details…")
        self.fsinfo_button.setObjectName("secondary")
        self.fsinfo_button.clicked.connect(self._show_fsinfo)
        details_buttons.addWidget(self.fsinfo_button)
        details_buttons.addStretch()
        details_layout.addLayout(details_buttons)
        layout.addWidget(details_box)

        self.refresh()

    def refresh(self) -> None:
        self.devices = enumerate_devices()
        self.table.setRowCount(len(self.devices))
        for row, dev in enumerate(self.devices):
            values = [
                dev.path,
                dev.model or "—",
                human_size(dev.size),
                dev.media_type,
                dev.transport or "—",
                dev.filesystems,
                ", ".join(dev.mountpoints) if dev.is_mounted else "No",
                "Yes — do not write to it" if dev.is_system else "No",
            ]
            for col, value in enumerate(values):
                self.table.setItem(row, col, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        total = sum(d.size for d in self.devices)
        self.status_label.setText(
            f"{len(self.devices)} device(s), {human_size(total)} total."
        )
        log.info("Device list refreshed: %d device(s)", len(self.devices))
        if self.devices:
            self.table.selectRow(0)
            self._show_details(self.devices[0])
        else:
            self.details.setPlainText("No block devices found (lsblk failed or returned nothing).")

    def _on_selected(self, row: int, _col: int, _prev_row: int, _prev_col: int) -> None:
        if 0 <= row < len(self.devices):
            self._show_details(self.devices[row])

    def _show_details(self, dev: Device) -> None:
        lines = [
            f"Path: {dev.path}",
            f"Model: {dev.model or 'unknown'}",
            f"Serial: {dev.serial or 'unknown'}",
            f"Capacity: {human_size(dev.size)}",
            f"Type: {dev.media_type} (transport: {dev.transport or 'unknown'}, "
            f"{'removable' if dev.removable else 'internal'}, "
            f"{'HDD' if dev.rotational else 'SSD/flash' if dev.rotational is False else 'rotation unknown'})",
            f"Read-only device: {'yes' if dev.readonly else 'no'}",
            "",
            "Partitions:",
        ]
        if dev.partitions:
            for part in dev.partitions:
                lines.append(
                    f"  {part.path}  {human_size(part.size)}  "
                    f"{part.fstype or 'unknown fs'}  "
                    f"mounted at {part.mountpoint}" if part.mountpoint else
                    f"  {part.path}  {human_size(part.size)}  {part.fstype or 'unknown fs'}  not mounted"
                )
        else:
            lines.append("  (no partitions — whole-disk device or unpartitioned media)")
        if dev.is_system:
            lines.append("")
            lines.append("WARNING: this device holds the running system.")
        if dev.is_mounted:
            lines.append("WARNING: this device is mounted. Scanning a live filesystem "
                         "can give changing results; image it first if the data matters.")
        lines.append("")
        smart = get_smart(dev.path)
        lines.append(f"SMART health: {smart.summary}")
        if smart.model:
            lines.append(f"SMART model: {smart.model} (serial {smart.serial or 'unknown'})")
        self.details.setPlainText("\n".join(lines))
        self._current_device = dev
        self._current_smart = smart

    def _selected_device(self) -> Device | None:
        row = self.table.currentRow()
        if 0 <= row < len(self.devices):
            return self.devices[row]
        return None

    def _show_smart_details(self) -> None:
        from .details_dialogs import SmartDetailsDialog

        dev = self._selected_device()
        if dev is None:
            return
        # Reuse the SMART data shown in the details pane when it is for
        # this device; otherwise query it fresh.
        current = getattr(self, "_current_device", None)
        if current is not None and current.path == dev.path:
            smart = self._current_smart
        else:
            smart = get_smart(dev.path)
        SmartDetailsDialog(self, dev.path, smart).exec()

    def _show_fsinfo(self) -> None:
        from .details_dialogs import FsInfoDialog

        dev = self._selected_device()
        if dev is None:
            return
        # Filesystem details need a partition (or a whole-disk image);
        # use the first partition, or the device itself if unpartitioned.
        source = dev.partitions[0].path if dev.partitions else dev.path
        FsInfoDialog(self, source).exec()
