"""Logging setup.

Logs go to ``~/.local/share/linux-data-recovery/logs/app.log`` and to the
console. Nothing sensitive (device contents, file contents, credentials)
is ever logged — only operations, paths of devices/images, and errors.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

APP_DIR = Path(os.environ.get("LDR_DATA_DIR", Path.home() / ".local" / "share" / "linux-data-recovery"))
LOG_DIR = APP_DIR / "logs"
LOG_FILE = LOG_DIR / "app.log"

_logger: logging.Logger | None = None


def data_dir() -> Path:
    return APP_DIR


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure the application logger (idempotent)."""
    global _logger
    if _logger is not None:
        return _logger

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("linux_data_recovery")
    logger.setLevel(level)
    logger.propagate = False

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    file_handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    _logger = logger
    return logger


def get_logger(name: str = "linux_data_recovery") -> logging.Logger:
    return logging.getLogger(name)
