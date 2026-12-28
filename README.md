# Linux Data Recovery Professional

Professional deleted-file recovery for Linux Mint 22+, offline-first.

**Status: v0.1.4 released (2026-12-28).** v0.1.4 fixes the app freezing when choosing a recovery destination under pkexec (non-native dialogs, one-click default folder, background recovery with progress/cancel); v0.1.3 fixed Deep Scan not responding with many results; v0.1.2 fixed Deep Scan
appearing stuck inside one chunk on large partitions (false file
headers each re-searched up to 512 MiB for a non-existent end
marker) and the whole window hanging during a scan. v0.1.1 fixed
Deep Scan of a real partition completing instantly with no files
and `pkexec linux-data-recovery` failing to open a window. Install the `.deb`
(`linux-data-recovery-professional_0.1.4_amd64.deb`, Mint/Ubuntu/
Debian) or run the AppImage
(`Linux-Data-Recovery-Professional-0.1.4-x86_64.AppImage`) or the
portable tarball. Quick scan, deep scan, partition recovery, imaging,
SMART, preview, filters and history all work; the source is always
opened read-only and the app works fully offline.**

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
sudo apt install ./linux-data-recovery-professional_0.1.4_amd64.deb
linux-data-recovery
```

Which file should I download?

| File | For |
|---|---|
| `linux-data-recovery-professional_0.1.4_amd64.deb` | Linux Mint / Ubuntu / Debian — installs the app **and** the external tools it needs |
| `Linux-Data-Recovery-Professional-0.1.4-x86_64.AppImage` | Any x86_64 Linux — no install; external tools must already be on the host |
| `linux-data-recovery-professional-0.1.4-linux-x86_64.tar.gz` | Portable — unpack and run `./linux-data-recovery`; needs host Python 3.10+ and the external tools |
| `linux-data-recovery-professional-0.1.4-source.zip` | Source code |
| `linux-data-recovery-professional-SHA256SUMS-0.1.4.txt` | Checksums for all of the above |

The AppImage and portable builds bundle the app, the Rust scanner and
a trimmed PySide6, but **not** the external tools (The Sleuth Kit,
TestDisk/PhotoRec, ntfs-3g, smartmontools, GNU ddrescue, dosfstools,
exfatprogs, mtools) and not Python itself. On Debian/Ubuntu/Mint:
`sudo apt install sleuthkit testdisk ntfs-3g smartmontools gddrescue
dosfstools exfatprogs mtools`. The Dashboard shows which tools are
missing. Full instructions, safety rules and honest limits:
[USER_MANUAL.md](USER_MANUAL.md).

To scan a raw disk (not an image), launch with
`pkexec linux-data-recovery` and confirm the prompt — raw disks are
usually readable only by root. **Always recover files to a different
disk than the source.**

## What it is not yet

v0.1.4 is a real, working recovery application, verified on test
images and on an Ubuntu 24.04 install (Mint 22's base). v0.1.0 was
installed on a real Linux Mint PC, which is how the two v0.1.4 bugs
above were found; the fixed real-partition Deep Scan has not yet been
re-confirmed on that machine, and real deleted-NTFS volume testing on
Mint remains the final proof for NTFS. Testing here used disposable
disk images and loop devices only, never a real system disk.

## Run it (development)

```bash
./packaging/install-deps.sh   # first time only — read it first, it uses sudo/apt
./launch.sh
```

Tests: `.venv/bin/python -m pytest -q` and `cargo test --manifest-path scanner/Cargo.toml`

## What is next

The ten-phase roadmap is complete. The natural next steps, in order:
confirm a complete v0.1.4 real-partition Deep Scan on the Mint PC, real
deleted-NTFS volume proof, and per-operation pkexec (elevating only
the privileged read, not the whole app — not in v0.1.4, which runs
the whole app under pkexec when you launch it that way). See
`DEVELOPMENT_STATUS.md` for the phase log.

## Note for developers

System packages installed by `install-deps.sh` do **not** survive a VM
replacement — only `~` persists. After a fresh VM, re-run
`packaging/install-deps.sh` and re-run the tests before trusting the
environment check.

## Licence

MIT — Copyright © 2026 Sathi Patra. See [LICENSE](LICENSE).
Bundled PySide6/Qt libraries are used under LGPL-3.0 and can be
replaced with your own build. The external tools the app calls (The
Sleuth Kit, TestDisk/PhotoRec, ntfs-3g, smartmontools, GNU ddrescue,
dosfstools, exfatprogs, mtools) keep their own licences (mostly GPL);
their binaries are installed as system packages, not copied into this
program. All code and text in this repository is original. The app
makes no network connections and has no telemetry.
