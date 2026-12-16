#!/bin/bash
# Build the AppImage for Linux Data Recovery Professional.
#
# Usage: packaging/build-appimage.sh [--out DIR]
# Output: Linux-Data-Recovery-Professional-<version>-x86_64.AppImage
#
# The AppImage bundles the app, the vendored PySide6 and the Rust
# scanner — the same tree as the .deb. It does NOT bundle the external
# tools (sleuthkit, testdisk, ntfs-3g, smartmontools, ddrescue, ...):
# those must be installed on the host system, and the Dashboard shows
# which are missing. On Debian/Ubuntu/Mint, `sudo apt install
# sleuthkit testdisk ntfs-3g smartmontools gddrescue dosfstools
# exfatprogs mtools` provides them.
#
# Needs appimagetool (downloaded once to /tmp/appimagetool.AppImage,
# or set APPIMAGETOOL to its path) and squashfs-tools (mksquashfs).
set -e
cd "$(dirname "$0")/.."
PROJECT_ROOT="$PWD"
VERSION="0.1.1"
OUT_DIR="${1:-$PROJECT_ROOT/packaging}"
APPIMAGETOOL="${APPIMAGETOOL:-/tmp/appimagetool.AppImage}"

# --- stage the same tree as the .deb --------------------------------------
bash packaging/build-deb.sh "$OUT_DIR" >/dev/null
APPDIR="$PROJECT_ROOT/packaging/AppDir"
rm -rf "$APPDIR"
# cp -r, not cp -a: preserving the staging tree's ownership fails in
# this environment (setgid dirs) and aborts the build.
cp -r packaging/deb-root "$APPDIR"
rm -rf "$APPDIR/DEBIAN"
find "$APPDIR" -type d -exec chmod 755 {} +
find "$APPDIR" -type f -exec chmod 644 {} +
chmod 755 "$APPDIR/usr/bin/linux-data-recovery" \
         "$APPDIR/usr/lib/linux-data-recovery-professional/ldr-scanner"

# AppRun: everything is relative to $APPDIR, so the AppImage works
# wherever it is run from.
cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
# Linux Data Recovery Professional — AppImage entry point.
# Under pkexec the display variables are stripped for security, so Qt
# cannot open a window; restore them from the invoking user so that
# `pkexec ./Linux-Data-Recovery-Professional-*.AppImage` works too.
if [ -z "$DISPLAY" ] && [ -n "$PKEXEC_UID" ]; then
    DISPLAY=:0
    export DISPLAY
    _home=$(getent passwd "$PKEXEC_UID" | cut -d: -f6)
    if [ -n "$_home" ] && [ -f "$_home/.Xauthority" ]; then
        XAUTHORITY="$_home/.Xauthority"
        export XAUTHORITY
    fi
fi
HERE="$(dirname "$(readlink -f "$0")")"
PYTHONPATH="$HERE/usr/lib/linux-data-recovery-professional/vendor:$HERE/usr/lib/linux-data-recovery-professional${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec /usr/bin/python3 -m app.main "$@"
EOF
chmod 755 "$APPDIR/AppRun"

# Desktop file + icon at the AppDir root (appimagetool requirement).
cp packaging/linux-data-recovery.desktop "$APPDIR/"
cp packaging/icons/256x256.png "$APPDIR/linux-data-recovery.png"
ln -sf linux-data-recovery.png "$APPDIR/.DirIcon"
# appimagetool requires everything readable by others (this workspace
# defaults to 0660); a+rX is its own suggested fix.
chmod -R a+rX "$APPDIR"

# --- build -----------------------------------------------------------------
if [ ! -x "$APPIMAGETOOL" ]; then
    echo "appimagetool not found at $APPIMAGETOOL" >&2
    echo "Download it: curl -L -o /tmp/appimagetool.AppImage https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage && chmod +x /tmp/appimagetool.AppImage" >&2
    exit 1
fi
mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/Linux-Data-Recovery-Professional-${VERSION}-x86_64.AppImage"
rm -f "$OUT"
ARCH=x86_64 "$APPIMAGETOOL" "$APPDIR" "$OUT"
echo "Built: $OUT ($(du -h "$OUT" | cut -f1))"
