"""Detail dialogs (Phase 8): SMART attributes and filesystem metadata.

Both are read-only views of data the app already knows how to read.
SMART comes from ``smartctl --json`` (see app.core.devices); the
filesystem metadata comes from the on-disk superblock / boot sector
(see app.core.fsinfo). Neither dialog writes anything.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..core.devices import SmartInfo
from ..core.fsinfo import describe_filesystem


class SmartDetailsDialog(QDialog):
    def __init__(self, parent, device_path: str, smart: SmartInfo) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"SMART details — {device_path}")
        self.resize(640, 420)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"SMART health: {smart.summary}"))
        if smart.model:
            layout.addWidget(QLabel(
                f"Model: {smart.model}  •  Serial: {smart.serial or 'unknown'}"))
        table = QTableWidget(0, 4)
        table.setHorizontalHeaderLabels(["Attribute", "Value", "Worst", "Raw / threshold"])
        if smart.attributes:
            table.setRowCount(len(smart.attributes))
            for row, attr in enumerate(smart.attributes):
                table.setItem(row, 0, QTableWidgetItem(attr.name))
                table.setItem(row, 1, QTableWidgetItem(attr.value))
                table.setItem(row, 2, QTableWidgetItem(attr.worst or "—"))
                raw = attr.raw or "—"
                thresh = attr.threshold
                table.setItem(row, 3, QTableWidgetItem(
                    f"{raw}" + (f"  (threshold {thresh})" if thresh else "")))
        else:
            layout.addWidget(QLabel(
                "No attribute table reported for this device "
                "(smartctl gave health only)."))
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.resizeColumnsToContents()
        layout.addWidget(table)
        if any(a.failing for a in smart.attributes):
            warn = QLabel("WARNING: one or more pre-failure attributes are "
                          "at or below their threshold. Image this device "
                          "before scanning it, and consider professional "
                          "recovery for a failing drive.")
            warn.setObjectName("warning")
            warn.setWordWrap(True)
            layout.addWidget(warn)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        layout.addWidget(close)


class FsInfoDialog(QDialog):
    def __init__(self, parent, source: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Filesystem details — {source}")
        self.resize(560, 420)
        layout = QVBoxLayout(self)
        rows = describe_filesystem(source)
        table = QTableWidget(len(rows), 2)
        table.setHorizontalHeaderLabels(["Field", "Value"])
        for row, (label, value) in enumerate(rows):
            table.setItem(row, 0, QTableWidgetItem(label))
            table.setItem(row, 1, QTableWidgetItem(value))
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.resizeColumnsToContents()
        layout.addWidget(table)
        layout.addWidget(QLabel(
            "Read-only view of the filesystem's own metadata. "
            "Nothing here repairs or changes the filesystem."))
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        layout.addWidget(close)
