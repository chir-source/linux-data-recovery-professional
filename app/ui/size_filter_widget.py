"""Ignore-by-size filter widget (v0.1.5), shared by all pages.

Presets plus a custom minimum/maximum in KB or MB (1 KB = 1024
bytes, matching the rest of the app). The choice is persisted in
QSettings so Quick Scan, Deep Scan and Recovery Results share it
across restarts. Files outside the range are ignored: hidden from
scan results with a skipped count, and never written during
recovery (the worker enforces it again at write time).
"""

from __future__ import annotations

from PySide6.QtCore import QSettings, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QWidget,
)

from ..core.filters import KB, MB, SIZE_PRESETS, SizeFilter

SETTINGS_ORG = "LinuxDataRecovery"
SETTINGS_APP = "LinuxDataRecoveryProfessional"
UNITS = {"KB": KB, "MB": MB}


class SizeFilterWidget(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = QSettings(SETTINGS_ORG, SETTINGS_APP)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel("Ignore by size:"))
        self.preset_combo = QComboBox()
        self.preset_combo.addItems([label for label, _, _ in SIZE_PRESETS])
        self.preset_combo.setToolTip(
            "Files outside the chosen size range are ignored: they are "
            "counted as skipped in scan results and are not written "
            "during recovery.")
        layout.addWidget(self.preset_combo)
        layout.addWidget(QLabel("Keep from"))
        self.min_spin = QSpinBox()
        self.min_spin.setRange(0, 1_000_000)
        self.min_spin.setSpecialValueText("any")
        layout.addWidget(self.min_spin)
        self.min_unit = QComboBox()
        self.min_unit.addItems(list(UNITS))
        layout.addWidget(self.min_unit)
        layout.addWidget(QLabel("to"))
        self.max_spin = QSpinBox()
        self.max_spin.setRange(0, 1_000_000)
        self.max_spin.setSpecialValueText("any")
        layout.addWidget(self.max_spin)
        self.max_unit = QComboBox()
        self.max_unit.addItems(list(UNITS))
        layout.addWidget(self.max_unit)
        self.error_label = QLabel("")
        self.error_label.setObjectName("warning")
        layout.addWidget(self.error_label)
        layout.addStretch()

        self._load()
        self.preset_combo.currentIndexChanged.connect(self._on_preset)
        for widget in (self.min_spin, self.max_spin):
            widget.valueChanged.connect(self._on_custom)
        for widget in (self.min_unit, self.max_unit):
            widget.currentTextChanged.connect(self._on_custom)
        self._refresh_error()

    # -- persistence ---------------------------------------------------
    def _load(self) -> None:
        preset = int(self.settings.value("size_filter/preset", 0))
        preset = max(0, min(preset, len(SIZE_PRESETS) - 1))
        self.preset_combo.setCurrentIndex(preset)
        self.min_spin.setValue(int(self.settings.value("size_filter/min_value", 0)))
        self.max_spin.setValue(int(self.settings.value("size_filter/max_value", 0)))
        self.min_unit.setCurrentText(
            str(self.settings.value("size_filter/min_unit", "KB")))
        self.max_unit.setCurrentText(
            str(self.settings.value("size_filter/max_unit", "MB")))
        custom = SIZE_PRESETS[preset][0].startswith("Custom")
        self._set_custom_enabled(custom)

    def _save(self) -> None:
        self.settings.setValue("size_filter/preset",
                               self.preset_combo.currentIndex())
        self.settings.setValue("size_filter/min_value", self.min_spin.value())
        self.settings.setValue("size_filter/max_value", self.max_spin.value())
        self.settings.setValue("size_filter/min_unit", self.min_unit.currentText())
        self.settings.setValue("size_filter/max_unit", self.max_unit.currentText())
        self.settings.sync()

    # -- behaviour -------------------------------------------------------
    def _set_custom_enabled(self, enabled: bool) -> None:
        for widget in (self.min_spin, self.min_unit,
                       self.max_spin, self.max_unit):
            widget.setEnabled(enabled)

    def _on_preset(self, index: int) -> None:
        label, min_bytes, max_bytes = SIZE_PRESETS[index]
        custom = label.startswith("Custom")
        self._set_custom_enabled(custom)
        if not custom:
            # Reflect the preset in the (disabled) custom fields so
            # the exact bounds are visible, not hidden behind a label.
            self._show_bound(self.min_spin, self.min_unit, min_bytes)
            self._show_bound(self.max_spin, self.max_unit, max_bytes)
        self._save()
        self._refresh_error()
        self.changed.emit()

    @staticmethod
    def _show_bound(spin: QSpinBox, unit: QComboBox,
                    value: int | None) -> None:
        if not value:
            spin.setValue(0)
        elif value % MB == 0:
            unit.setCurrentText("MB")
            spin.setValue(value // MB)
        else:
            unit.setCurrentText("KB")
            spin.setValue(value // KB)

    def _on_custom(self, *_args) -> None:
        if not SIZE_PRESETS[self.preset_combo.currentIndex()][0].startswith("Custom"):
            return
        self._save()
        self._refresh_error()
        self.changed.emit()

    def _refresh_error(self) -> None:
        self.error_label.setText(self.size_filter().validate() or "")

    def size_filter(self) -> SizeFilter:
        label, min_bytes, max_bytes = SIZE_PRESETS[
            self.preset_combo.currentIndex()]
        if label.startswith("Custom"):
            min_bytes = (self.min_spin.value()
                         * UNITS[self.min_unit.currentText()]
                         if self.min_spin.value() else None)
            max_bytes = (self.max_spin.value()
                         * UNITS[self.max_unit.currentText()]
                         if self.max_spin.value() else None)
        return SizeFilter(min_bytes=min_bytes, max_bytes=max_bytes)

    def valid_or_warn(self, parent) -> SizeFilter | None:
        """The filter, or None after warning the user it is invalid."""
        from PySide6.QtWidgets import QMessageBox

        size_filter = self.size_filter()
        error = size_filter.validate()
        if error:
            QMessageBox.warning(parent, "Size filter", error)
            return None
        return size_filter
