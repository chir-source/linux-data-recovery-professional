"""Virtualised table model for large found-file lists.

QTableWidget creates an item (and, in Deep Scan, a checkbox widget)
for every cell of every row. At 13,680 carved files that is ~82,000
objects; layout/paint/scroll then saturates the GUI thread and the
window stops responding (real Mint PC, v0.1.2). A QAbstractTableModel
behind QTableView only ever asks for the visible rows, so 100k+
results cost one lightweight FoundFile each and nothing per cell.
Check state lives in the model, not in per-row widgets.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

from ..core.sessions import FoundFile

Column = tuple[str, Callable[[FoundFile], str]]


class FoundFileTableModel(QAbstractTableModel):
    """Checkable found-file rows; column 0 is the checkbox."""

    def __init__(self, columns: list[Column], checked_default: bool = True,
                 parent=None):
        super().__init__(parent)
        self._columns = columns
        self._checked_default = checked_default
        self.files: list[FoundFile] = []
        self._checked: list[bool] = []
        self._checked_count = 0

    # -- Qt model interface -------------------------------------------
    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.files)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._columns) + 1

    def headerData(self, section, orientation, role=Qt.DisplayRole):  # noqa: N802
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return "" if section == 0 else self._columns[section - 1][0]
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.NoItemFlags
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if index.column() == 0:
            flags |= Qt.ItemIsUserCheckable
        return flags

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        if col == 0:
            if role == Qt.CheckStateRole:
                return Qt.Checked if self._checked[row] else Qt.Unchecked
            return None
        found = self.files[row]
        if role == Qt.DisplayRole:
            return self._columns[col - 1][1](found)
        if role == Qt.ToolTipRole and found.notes:
            return found.notes
        return None

    def setData(self, index, value, role=Qt.EditRole):  # noqa: N802
        if index.isValid() and index.column() == 0 and role == Qt.CheckStateRole:
            checked = value == Qt.Checked
            if self._checked[index.row()] != checked:
                self._checked[index.row()] = checked
                self._checked_count += 1 if checked else -1
                self.dataChanged.emit(index, index, [Qt.CheckStateRole])
            return True
        return False

    # -- bulk operations (all O(n) over plain bools, no widgets) -------
    def append_files(self, new: Iterable[FoundFile]) -> None:
        batch = list(new)
        if not batch:
            return
        first = len(self.files)
        self.beginInsertRows(QModelIndex(), first, first + len(batch) - 1)
        self.files.extend(batch)
        self._checked.extend([self._checked_default] * len(batch))
        if self._checked_default:
            self._checked_count += len(batch)
        self.endInsertRows()

    def set_files(self, files: Iterable[FoundFile]) -> None:
        self.beginResetModel()
        self.files = list(files)
        self._checked = [self._checked_default] * len(self.files)
        self._checked_count = len(self.files) if self._checked_default else 0
        self.endResetModel()

    def clear(self) -> None:
        self.set_files([])

    def set_all_checked(self, checked: bool) -> None:
        if not self.files:
            return
        self._checked = [checked] * len(self.files)
        self._checked_count = len(self.files) if checked else 0
        self.dataChanged.emit(
            self.index(0, 0), self.index(len(self.files) - 1, 0),
            [Qt.CheckStateRole],
        )

    @property
    def checked_count(self) -> int:
        return self._checked_count

    def selected_files(self) -> list[FoundFile]:
        return [f for f, c in zip(self.files, self._checked) if c]
