"""Dark (default) and light themes, applied as Qt style sheets."""

DARK_QSS = """
QMainWindow, QWidget { background-color: #1e1e2e; color: #e0e0e0; font-size: 13px; }
QListWidget { background-color: #252536; border: none; outline: none; }
QListWidget::item { padding: 10px 12px; border-radius: 6px; }
QListWidget::item:selected { background-color: #3b82f6; color: #ffffff; }
QListWidget::item:hover { background-color: #2e2e44; }
QPushButton { background-color: #3b82f6; color: #ffffff; border: none;
    padding: 8px 16px; border-radius: 6px; }
QPushButton:hover { background-color: #2563eb; }
QPushButton:disabled { background-color: #3a3a4a; color: #888888; }
QPushButton#secondary { background-color: #2e2e44; color: #e0e0e0;
    border: 1px solid #444466; }
QTableWidget, QTableView, QTextEdit, QLineEdit, QComboBox {
    background-color: #252536; color: #e0e0e0;
    border: 1px solid #444466; border-radius: 4px; }
QHeaderView::section { background-color: #2e2e44; color: #e0e0e0;
    padding: 6px; border: none; }
QGroupBox { border: 1px solid #444466; border-radius: 6px;
    margin-top: 10px; padding-top: 10px; }
QGroupBox::title { color: #9ca3af; }
QLabel#heading { font-size: 20px; font-weight: bold; color: #ffffff; }
QLabel#subheading { color: #9ca3af; }
QLabel#warning { color: #f59e0b; }
QProgressBar { border: 1px solid #444466; border-radius: 4px;
    background-color: #252536; text-align: center; }
QProgressBar::chunk { background-color: #3b82f6; }
"""

LIGHT_QSS = """
QMainWindow, QWidget { background-color: #f5f5f5; color: #1f2937; font-size: 13px; }
QListWidget { background-color: #ffffff; border: none; outline: none; }
QListWidget::item { padding: 10px 12px; border-radius: 6px; }
QListWidget::item:selected { background-color: #3b82f6; color: #ffffff; }
QListWidget::item:hover { background-color: #e5e7eb; }
QPushButton { background-color: #3b82f6; color: #ffffff; border: none;
    padding: 8px 16px; border-radius: 6px; }
QPushButton:hover { background-color: #2563eb; }
QPushButton:disabled { background-color: #d1d5db; color: #6b7280; }
QPushButton#secondary { background-color: #ffffff; color: #1f2937;
    border: 1px solid #d1d5db; }
QTableWidget, QTableView, QTextEdit, QLineEdit, QComboBox {
    background-color: #ffffff; color: #1f2937;
    border: 1px solid #d1d5db; border-radius: 4px; }
QHeaderView::section { background-color: #e5e7eb; color: #1f2937;
    padding: 6px; border: none; }
QGroupBox { border: 1px solid #d1d5db; border-radius: 6px;
    margin-top: 10px; padding-top: 10px; }
QGroupBox::title { color: #6b7280; }
QLabel#heading { font-size: 20px; font-weight: bold; color: #111827; }
QLabel#subheading { color: #6b7280; }
QLabel#warning { color: #b45309; }
QProgressBar { border: 1px solid #d1d5db; border-radius: 4px;
    background-color: #ffffff; text-align: center; }
QProgressBar::chunk { background-color: #3b82f6; }
"""

THEMES = {"dark": DARK_QSS, "light": LIGHT_QSS}
