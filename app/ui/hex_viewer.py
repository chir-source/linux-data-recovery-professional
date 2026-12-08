"""Hex viewer dialog (Phase 8).

Shows the bytes of a file (or any readable window) as hex + ASCII,
paged 512 bytes at a time. Read-only — it never writes, never
executes, and never follows a path. The caller supplies a
``read_window(offset, length)`` function and the total size of the
window it is willing to show.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
)

PAGE_SIZE = 512


def hex_dump(data: bytes, base_offset: int = 0) -> str:
    """Classic hex + ASCII dump, 16 bytes per line."""
    lines = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        hexs = " ".join(f"{b:02x}" for b in chunk)
        asci = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{base_offset + i:08x}  {hexs:<47}  {asci}")
    return "\n".join(lines)


class HexViewerDialog(QDialog):
    def __init__(self, parent, title: str, read_window, total_size: int,
                 note: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(720, 480)
        self._read_window = read_window
        self._total = total_size
        self._offset = 0

        layout = QVBoxLayout(self)
        if note:
            note_label = QLabel(note)
            note_label.setWordWrap(True)
            layout.addWidget(note_label)
        self.info_label = QLabel("")
        layout.addWidget(self.info_label)
        self.view = QTextEdit()
        self.view.setReadOnly(True)
        self.view.setFontFamily("monospace")
        layout.addWidget(self.view)

        nav = QHBoxLayout()
        self.prev_button = QPushButton("← Previous 512 B")
        self.prev_button.clicked.connect(self._prev_page)
        nav.addWidget(self.prev_button)
        self.next_button = QPushButton("Next 512 B →")
        self.next_button.clicked.connect(self._next_page)
        nav.addWidget(self.next_button)
        nav.addWidget(QLabel("Go to offset:"))
        self.offset_spin = QSpinBox()
        self.offset_spin.setRange(0, max(total_size - 1, 0))
        self.offset_spin.setSingleStep(PAGE_SIZE)
        nav.addWidget(self.offset_spin)
        go = QPushButton("Go")
        go.clicked.connect(self._go_to)
        nav.addWidget(go)
        nav.addStretch()
        layout.addLayout(nav)

        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        layout.addWidget(close)
        self._show_page()

    def _show_page(self) -> None:
        data = self._read_window(self._offset, PAGE_SIZE)
        self.view.setPlainText(hex_dump(data, self._offset))
        end = min(self._offset + len(data), self._total)
        self.info_label.setText(
            f"Bytes {self._offset}–{end} of {self._total}.")
        self.prev_button.setEnabled(self._offset > 0)
        self.next_button.setEnabled(self._offset + PAGE_SIZE < self._total)

    def _prev_page(self) -> None:
        self._offset = max(0, self._offset - PAGE_SIZE)
        self._show_page()

    def _next_page(self) -> None:
        if self._offset + PAGE_SIZE < self._total:
            self._offset += PAGE_SIZE
            self._show_page()

    def _go_to(self) -> None:
        self._offset = (self.offset_spin.value() // PAGE_SIZE) * PAGE_SIZE
        self._show_page()
