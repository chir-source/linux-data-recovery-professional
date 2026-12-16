#!/bin/bash
# Render packaging/icon.svg to the 16–256 px PNGs the .deb needs.
# The PNGs are build artefacts (not committed); the SVG is the source.
# Needs a Python with PySide6 QtSvg — the project venv, or the
# vendored tree (packaging/vendor) after vendor-pyside6.sh has run.
set -e
cd "$(dirname "$0")/.."
mkdir -p packaging/icons

if [ -x .venv/bin/python ]; then
    PYTHON=.venv/bin/python
    export PYTHONPATH=
elif [ -d packaging/vendor/PySide6 ]; then
    PYTHON=python3
    export PYTHONPATH="$PWD/packaging/vendor"
else
    echo "No PySide6 available: run packaging/install-deps.sh (venv) or packaging/vendor-pyside6.sh first." >&2
    exit 1
fi

QT_QPA_PLATFORM=offscreen "$PYTHON" - <<'EOF'
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtGui import QImage, QPainter
from PySide6.QtCore import QSize
from pathlib import Path

src = Path("packaging/icon.svg")
for size in (16, 32, 48, 64, 128, 256):
    img = QImage(QSize(size, size), QImage.Format_ARGB32)
    img.fill(0)
    painter = QPainter(img)
    QSvgRenderer(str(src)).render(painter)
    painter.end()
    out = Path(f"packaging/icons/{size}x{size}.png")
    img.save(str(out))
    print(f"{out} ({size}x{size})")
EOF
