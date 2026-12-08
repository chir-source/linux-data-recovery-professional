"""Placeholder pages for features not yet implemented.

Every not-yet-implemented section shows an honest status — which phase
will build it and what it will do — and never fake data, fake results,
or a simulated scan.
"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

# (section title, description, phase that builds it)
# Phase 8 built the last placeholder (Disk Imaging), so this dict is
# empty for now. It stays: a future phase that adds a section should
# put its honest placeholder here instead of fake data.
PLACEHOLDERS: dict[str, tuple[str, str, str]] = {}


def placeholder_page(key: str) -> QWidget:
    title, description, phase = PLACEHOLDERS[key]
    page = QWidget()
    layout = QVBoxLayout(page)
    heading = QLabel(title)
    heading.setObjectName("heading")
    sub = QLabel(description)
    sub.setWordWrap(True)
    sub.setObjectName("subheading")
    status = QLabel(f"Not yet implemented — {phase}. This page shows no data until then.")
    status.setObjectName("warning")
    status.setWordWrap(True)
    layout.addWidget(heading)
    layout.addWidget(sub)
    layout.addWidget(status)
    layout.addStretch()
    return page
