#!/bin/bash
# Vendor a trimmed PySide6 into packaging/vendor/ for the .deb.
#
# Why: Ubuntu 24.04 (and therefore Linux Mint 22) ships no
# python3-pyside6 apt package — PySide6 is pip-only there. The .deb
# therefore bundles the Qt bindings it needs instead of depending on
# a package that does not exist. Only the modules the app imports
# (QtCore, QtGui, QtWidgets) and the Qt libraries they link are
# copied; WebEngine, QML, translations and the other unused Qt
# modules are left out (the full wheel is ~666 MB; the trimmed tree
# is ~60 MB).
#
# Usage: packaging/vendor-pyside6.sh
# Input:  the project .venv (PySide6 6.9.2, pinned in requirements.txt)
# Output: packaging/vendor/{PySide6,shiboken6}/
set -e
cd "$(dirname "$0")/.."
VENV=".venv/lib/python3.12/site-packages"
VENDOR="packaging/vendor"

if [ ! -d "$VENV/PySide6" ]; then
    echo "PySide6 not found in $VENV — run packaging/install-deps.sh first." >&2
    exit 1
fi

rm -rf "$VENDOR"
mkdir -p "$VENDOR/PySide6/Qt/lib" "$VENDOR/PySide6/Qt/plugins/platforms" \
         "$VENDOR/PySide6/Qt/plugins/imageformats" \
         "$VENDOR/PySide6/Qt/plugins/platformthemes" \
         "$VENDOR/PySide6/Qt/plugins/xcbglintegrations"

SRC="$VENV/PySide6"
# Python package: the three modules the app imports, plus package init
# and the binding runtime library the modules link against.
cp "$SRC/__init__.py" "$VENDOR/PySide6/"
cp "$SRC/QtCore.abi3.so" "$SRC/QtGui.abi3.so" "$SRC/QtWidgets.abi3.so" \
   "$VENDOR/PySide6/"
cp "$SRC/libpyside6.abi3.so.6.9" "$VENDOR/PySide6/"
# shiboken6 is the binding runtime PySide6 needs (no caches).
cp -r "$VENV/shiboken6" "$VENDOR/shiboken6"
find "$VENDOR/shiboken6" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
find "$VENDOR" -name "*.pyc" -delete

# Qt C++ libraries these modules link (determined with ldd; the vendored
# libs carry an $ORIGIN rpath, so they find each other without
# LD_LIBRARY_PATH). Copy the versioned files and their .so symlinks.
# ICU is bundled by the wheel (the system ships a different ICU major),
# so it is vendored too.
for lib in libQt6Core libQt6Gui libQt6Widgets libQt6DBus libQt6OpenGL \
           libQt6Network libQt6Concurrent libQt6XcbQpa \
           libicudata libicui18n libicuuc; do
    cp "$SRC/Qt/lib/${lib}.so"* "$VENDOR/PySide6/Qt/lib/" 2>/dev/null || true
    cp -d "$SRC/Qt/lib/${lib}.so" "$VENDOR/PySide6/Qt/lib/" 2>/dev/null || true
done

# Qt platform + image plugins the app needs (xcb for X11/Cinnamon,
# imageformats for JPEG/GIF preview; PNG is built into QtGui).
# offscreen/minimal are included too: the .deb must be testable
# headless, and the app's own test suite runs offscreen.
cp "$SRC/Qt/plugins/platforms/libqxcb.so" \
   "$SRC/Qt/plugins/platforms/libqoffscreen.so" \
   "$SRC/Qt/plugins/platforms/libqminimal.so" \
   "$VENDOR/PySide6/Qt/plugins/platforms/"
cp "$SRC/Qt/plugins/imageformats/libqjpeg.so" \
   "$SRC/Qt/plugins/imageformats/libqgif.so" \
   "$SRC/Qt/plugins/imageformats/libqico.so" \
   "$VENDOR/PySide6/Qt/plugins/imageformats/" 2>/dev/null || true
cp "$SRC/Qt/plugins/platformthemes/libqxdgdesktopportal.so" \
   "$VENDOR/PySide6/Qt/plugins/platformthemes/" 2>/dev/null || true
cp "$SRC/Qt/plugins/xcbglintegrations/libqxcb-glx-integration.so" \
   "$VENDOR/PySide6/Qt/plugins/xcbglintegrations/" 2>/dev/null || true

echo "Vendored PySide6: $(du -sh "$VENDOR" | cut -f1)"
find "$VENDOR" -type f | sort
