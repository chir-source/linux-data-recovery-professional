#!/bin/bash
# Build the portable tarball for Linux Data Recovery Professional.
#
# Usage: packaging/build-portable.sh [OUT_DIR]
# Output: linux-data-recovery-professional-<version>-linux-x86_64.tar.gz
#
# The tarball contains the app, the Rust scanner and a trimmed vendored
# PySide6 — the same tree as the .deb/AppImage. It does NOT bundle
# Python itself or the external tools (sleuthkit, testdisk, ntfs-3g,
# smartmontools, gddrescue, dosfstools, exfatprogs, mtools): the host
# needs Python 3.10+ and those tools installed; the Dashboard shows
# which are missing. Unpack anywhere and run ./linux-data-recovery.
set -e
cd "$(dirname "$0")/.."
PROJECT_ROOT="$PWD"
VERSION="0.1.1"
OUT_DIR="${1:-$PROJECT_ROOT/packaging}"
NAME="linux-data-recovery-professional-${VERSION}-linux-x86_64"
STAGE="$PROJECT_ROOT/packaging/portable-root"
ROOT="$STAGE/$NAME"

# Stage the same tree as the .deb (this also rebuilds the scanner if
# its sources changed, and refreshes packaging/deb-root).
bash packaging/build-deb.sh "$OUT_DIR" >/dev/null

rm -rf "$STAGE"
mkdir -p "$ROOT"
cp -r packaging/deb-root/usr/lib/linux-data-recovery-professional/. "$ROOT/"
cp README.md USER_MANUAL.md LICENSE CHANGELOG.md "$ROOT/"
cp packaging/linux-data-recovery.desktop "$ROOT/"
cp packaging/icons/256x256.png "$ROOT/linux-data-recovery.png"

# Launcher: everything relative to this folder. Under pkexec the
# display variables are stripped for security, so Qt cannot open a
# window; restore them from the invoking user (same fix as the .deb
# launcher and the AppImage AppRun).
cat > "$ROOT/linux-data-recovery" <<'EOF'
#!/bin/sh
# Linux Data Recovery Professional — portable launcher.
# Needs host Python 3.10+; PySide6 is vendored in ./vendor.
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
PYTHONPATH="$HERE/vendor:$HERE${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec /usr/bin/python3 -m app.main "$@"
EOF
chmod 755 "$ROOT/linux-data-recovery" "$ROOT/ldr-scanner"
find "$STAGE" -type d -exec chmod 755 {} +

mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/${NAME}.tar.gz"
rm -f "$OUT"
tar --owner=0 --group=0 --numeric-owner -czf "$OUT" -C "$STAGE" "$NAME"
echo "Built: $OUT ($(du -h "$OUT" | cut -f1))"
