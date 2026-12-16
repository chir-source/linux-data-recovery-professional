#!/bin/bash
# Install development dependencies for Linux Data Recovery Professional.
#
# !!! This script runs `apt-get` and `rustup` and therefore needs privileges.
# !!! Run it yourself, read it first, and never pipe it to a shell blindly.
# !!! It never runs silently with sudo — you invoke it, you see the prompts.
#
# Usage:  ./packaging/install-deps.sh
# Requires: a Debian/Ubuntu-based system (Linux Mint 22 / Ubuntu 24.04).
set -e
cd "$(dirname "$0")/.."

echo "== 1. System packages (apt) =="
sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
    python3-venv python3-pip \
    smartmontools testdisk sleuthkit ntfs-3g gddrescue e2fsprogs \
    dosfstools exfatprogs mtools \
    libgl1 libegl1 libxkbcommon0 libdbus-1-3 libfontconfig1

echo "== 2. Python venv =="
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

echo "== 3. Rust toolchain (rustup, stable) =="
if ! command -v cargo >/dev/null 2>&1; then
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
    # shellcheck disable=SC1091
    . "$HOME/.cargo/env"
fi

echo "== 4. Build the scanner skeleton =="
(cd scanner && cargo build)

echo "Done. Verify with:  ./launch.sh   and   .venv/bin/python -m pytest -q"
