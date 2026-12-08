# Linux Data Recovery Professional

Professional deleted-file recovery for Linux Mint 22+, offline-first.

**Status: v0.1.0 released (2026-12-08) — all ten phases complete.
Install the `.deb` (`packaging/linux-data-recovery-professional_0.1.0_amd64.deb`)
or run the AppImage (`packaging/Linux-Data-Recovery-Professional-0.1.0-x86_64.AppImage`).
Quick scan, deep scan, partition recovery, imaging, SMART, preview,
filters and history all work; performance and security are verified;
the source is always opened read-only.**

- Architecture and design decisions: [ARCHITECTURE.md](ARCHITECTURE.md)
- Phase log, exit gates and decisions needed: [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md)

## What this will be

Python 3 + PySide6 UI orchestrating a separate Rust scanner binary
(`ldr-scanner`), SQLite session store, read-only source access, and
hybrid filesystem recovery (proven external tools + own parsers) for
FAT/exFAT/NTFS/ext4, with file carving, partition detection, disk
imaging, SMART health and honest recovery reporting.

## Install

```
sudo apt install ./packaging/linux-data-recovery-professional_0.1.0_amd64.deb
linux-data-recovery
```

Or run the AppImage (needs the external tools installed on the host —
see `packaging/build-appimage.sh` for the `apt install` line). Full
instructions, safety rules and honest limits: [USER_MANUAL.md](USER_MANUAL.md).

## What it is not yet

v0.1.0 is a real, working recovery application, verified on test
images and on an Ubuntu 24.04 install (Mint 22's base). It has not
yet been run on a real Linux Mint 22 desktop, and real deleted-NTFS
volume testing on a Mint machine remains the final proof for NTFS.
Testing here used disposable disk images and loop devices only, never
a real system disk.

## Run it (development)

```bash
./packaging/install-deps.sh   # first time only — read it first, it uses sudo/apt
./launch.sh
```

Tests: `.venv/bin/python -m pytest -q` and `cargo test --manifest-path scanner/Cargo.toml`

## What is next

The ten-phase roadmap is complete. The natural next steps, in order:
real Linux Mint 22 install + first-run test, real deleted-NTFS volume
proof, and per-operation pkexec (elevating only the privileged read,
not the whole app). See `DEVELOPMENT_STATUS.md` for the phase log.

## Note for developers

System packages installed by `install-deps.sh` do **not** survive a VM
replacement — only `~` persists. After a fresh VM, re-run
`packaging/install-deps.sh` and re-run the tests before trusting the
environment check.
