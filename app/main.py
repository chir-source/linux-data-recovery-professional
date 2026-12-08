"""Entry point: Linux Data Recovery Professional.

Usage:
    python -m app.main            # from the project root, in the venv
    ./launch.sh
"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from . import __version__
from .core.envcheck import run_env_check
from .core.logging_config import setup_logging
from .ui.main_window import MainWindow


def main(argv: list[str] | None = None) -> int:
    log = setup_logging()
    log.info("Linux Data Recovery Professional v%s starting", __version__)
    env = run_env_check()
    if env.missing_tools:
        missing = ", ".join(t.name for t in env.missing_tools)
        log.warning("External tools missing: %s", missing)
    if env.scanner_version is None:
        log.warning("ldr-scanner binary not built yet")

    app = QApplication(list(argv if argv is not None else sys.argv))
    app.setApplicationName("Linux Data Recovery Professional")
    app.setApplicationVersion(__version__)
    window = MainWindow(env=env)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
