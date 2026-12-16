#!/bin/bash
# Build the .deb for Linux Data Recovery Professional.
#
# Usage: packaging/build-deb.sh [--out DIR]
# Output: linux-data-recovery-professional_<version>_amd64.deb
#
# The .deb installs the app under /usr/lib/linux-data-recovery-professional,
# the launcher /usr/bin/linux-data-recovery, a desktop file, icons and docs.
# External tools (sleuthkit, testdisk, ...) are declared as dependencies,
# not bundled. The app needs no network and never writes to the source.
set -e
cd "$(dirname "$0")/.."
PROJECT_ROOT="$PWD"
VERSION="0.1.1"
OUT_DIR="${1:-$PROJECT_ROOT/packaging}"
STAGE="$PROJECT_ROOT/packaging/deb-root"
LIBDIR="$STAGE/usr/lib/linux-data-recovery-professional"

# --- build the Rust scanner (release) if it is missing or stale ----------
if [ ! -x scanner/target/release/ldr-scanner ] || \
   [ scanner/src/carver.rs -nt scanner/target/release/ldr-scanner ] || \
   [ scanner/src/main.rs -nt scanner/target/release/ldr-scanner ] || \
   [ scanner/src/signatures.rs -nt scanner/target/release/ldr-scanner ] || \
   [ scanner/Cargo.toml -nt scanner/target/release/ldr-scanner ]; then
    echo "Building ldr-scanner (release)..."
    (cd scanner && cargo build --release --quiet)
fi

# --- stage the package tree ----------------------------------------------
rm -rf "$STAGE"
mkdir -p "$STAGE/DEBIAN"
mkdir -p "$LIBDIR"
mkdir -p "$STAGE/usr/bin"
mkdir -p "$STAGE/usr/share/applications"
mkdir -p "$STAGE/usr/share/doc/linux-data-recovery-professional"

# App code (no caches, no tests, no venv).
rsync -a --exclude __pycache__ --exclude "*.pyc" app/ "$LIBDIR/app/"
cp scanner/target/release/ldr-scanner "$LIBDIR/ldr-scanner"
chmod 755 "$LIBDIR/ldr-scanner"

# Vendored PySide6 (Ubuntu 24.04 / Mint 22 ship no python3-pyside6
# package, so the bindings the app needs are bundled; see
# packaging/vendor-pyside6.sh). The launcher puts it on PYTHONPATH.
bash packaging/vendor-pyside6.sh >/dev/null
rsync -a --exclude __pycache__ --exclude "*.pyc" packaging/vendor/ "$LIBDIR/vendor/"

# Launcher.
cat > "$STAGE/usr/bin/linux-data-recovery" <<'EOF'
#!/bin/sh
# Linux Data Recovery Professional — installed launcher.
# Uses the system Python 3 and the vendored PySide6 (see
# /usr/lib/linux-data-recovery-professional/vendor). No network needed.
# Under pkexec the display variables are stripped for security, so Qt
# cannot open a window; restore them from the invoking user so that
# `pkexec linux-data-recovery` works without manual env passing.
if [ -z "$DISPLAY" ] && [ -n "$PKEXEC_UID" ]; then
    DISPLAY=:0
    export DISPLAY
    _home=$(getent passwd "$PKEXEC_UID" | cut -d: -f6)
    if [ -n "$_home" ] && [ -f "$_home/.Xauthority" ]; then
        XAUTHORITY="$_home/.Xauthority"
        export XAUTHORITY
    fi
fi
PYTHONPATH=/usr/lib/linux-data-recovery-professional/vendor:/usr/lib/linux-data-recovery-professional${PYTHONPATH:+:$PYTHONPATH}
export PYTHONPATH
exec /usr/bin/python3 -m app.main "$@"
EOF
chmod 755 "$STAGE/usr/bin/linux-data-recovery"

# Desktop file and icons (PNGs are rendered from icon.svg if missing).
if [ ! -f packaging/icons/256x256.png ]; then
    echo "Rendering icons from packaging/icon.svg..."
    bash packaging/render-icons.sh
fi
cp packaging/linux-data-recovery.desktop "$STAGE/usr/share/applications/"
for size in 16 32 48 64 128 256; do
    dest="$STAGE/usr/share/icons/hicolor/${size}x${size}/apps"
    mkdir -p "$dest"
    cp "packaging/icons/${size}x${size}.png" "$dest/linux-data-recovery.png"
done

# Docs.
cp README.md "$STAGE/usr/share/doc/linux-data-recovery-professional/README.md"
cp USER_MANUAL.md "$STAGE/usr/share/doc/linux-data-recovery-professional/USER_MANUAL.md"
cp LICENSE "$STAGE/usr/share/doc/linux-data-recovery-professional/copyright"
gzip -9 -c packaging/debian-changelog \
    > "$STAGE/usr/share/doc/linux-data-recovery-professional/changelog.gz"

# --- control files ---------------------------------------------------------
cat > "$STAGE/DEBIAN/control" <<EOF
Package: linux-data-recovery-professional
Version: $VERSION
Section: utils
Priority: optional
Architecture: amd64
Maintainer: Sathi Patra
Depends: python3 (>= 3.10), sleuthkit, testdisk, ntfs-3g, smartmontools, gddrescue, dosfstools, exfatprogs, mtools, util-linux, e2fsprogs, libgl1, libglx-mesa0, libglvnd0, libegl1, libfontconfig1, libfreetype6, libglib2.0-0, libdbus-1-3, libx11-6, libx11-xcb1, libxau6, libxdmcp6, libxkbcommon0, libxkbcommon-x11-0, libpng16-16, libcap2, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-render-util0, libxcb-util1, libxcb-xkb1, libxcb-randr0, libxcb-shape0, libxcb-sync1, libxcb-xfixes0, libxcb-xinerama0
Description: Recover deleted files from FAT, exFAT, NTFS and ext4 drives
 Linux Data Recovery Professional recovers deleted files on Linux Mint 22+
 and other Debian-based systems: quick scan (filesystem metadata), deep
 scan (file carving), partition recovery, disk imaging (built-in and
 ddrescue), SMART details, preview, filters and session history.
 Sources are always opened read-only and recovered files are never written
 back onto the source device. The application works offline.
EOF

cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 755 "$STAGE/DEBIAN/postinst"

# --- permissions (dpkg-deb rejects setgid dirs from this workspace) -------
find "$STAGE" -type d -exec chmod 755 {} +
find "$STAGE" -type f -exec chmod 644 {} +
chmod 755 "$STAGE/DEBIAN/postinst" "$STAGE/usr/bin/linux-data-recovery" \
         "$LIBDIR/ldr-scanner"

# --- build -----------------------------------------------------------------
mkdir -p "$OUT_DIR"
DEB="$OUT_DIR/linux-data-recovery-professional_${VERSION}_amd64.deb"
dpkg-deb --build --root-owner-group "$STAGE" "$DEB"
echo "Built: $DEB ($(du -h "$DEB" | cut -f1))"
dpkg-deb --info "$DEB"
