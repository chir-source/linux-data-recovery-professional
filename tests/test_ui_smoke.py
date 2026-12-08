"""Phase 1 smoke test: the main window opens with all 10 sections.

Runs headless (QT_QPA_PLATFORM=offscreen is set by conftest.py).
No recovery functionality is asserted here — there is none yet.
"""

from PySide6.QtWidgets import QApplication

from app.ui.main_window import NAV_ITEMS, MainWindow


def test_main_window_has_all_nav_sections(qapp):
    window = MainWindow()
    try:
        assert window.nav.count() == 10
        labels = [window.nav.item(i).text() for i in range(window.nav.count())]
        assert labels == [label for _, label in NAV_ITEMS]
        assert window.stack.count() == 10
    finally:
        window.close()


def test_theme_toggle_applies_light_and_dark(qapp):
    window = MainWindow()
    try:
        window.apply_theme("light")
        assert "background-color: #f5f5f5" in window.styleSheet()
        window.apply_theme("dark")
        assert "background-color: #1e1e2e" in window.styleSheet()
    finally:
        window.close()


def test_no_nav_section_is_a_placeholder(qapp):
    """Phase 8 built the last placeholder (Disk Imaging), so every nav
    section now opens a real page."""
    from PySide6.QtWidgets import QLabel

    from app.ui.pages import PLACEHOLDERS

    assert PLACEHOLDERS == {}
    window = MainWindow()
    try:
        for row in range(window.nav.count()):
            window.nav.setCurrentRow(row)
            page = window.stack.currentWidget()
            text = " ".join(label.text() for label in page.findChildren(QLabel))
            assert "Not yet implemented" not in text
    finally:
        window.close()


def test_partition_page_is_real(qapp):
    """Phase 6: the Partition Recovery nav entry opens the real page,
    not a placeholder."""
    from app.ui.partitions_page import PartitionPage

    window = MainWindow()
    try:
        window.nav.setCurrentRow(4)  # Partition Recovery
        assert isinstance(window.stack.currentWidget(), PartitionPage)
    finally:
        window.close()


def test_results_page_is_real(qapp):
    """Phase 7: the Recovery Results nav entry opens the real page,
    not a placeholder."""
    from app.ui.results_page import ResultsPage

    window = MainWindow()
    try:
        window.nav.setCurrentRow(6)  # Recovery Results
        assert isinstance(window.stack.currentWidget(), ResultsPage)
    finally:
        window.close()
