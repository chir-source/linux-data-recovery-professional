# Linux Data Recovery Professional

Professional deleted-file recovery for Linux Mint 22+, offline-first.

**Status: v0.1.6 (2026-12-30).** v0.1.6 adds the Formatted Partition scan: for a partition that was NTFS (Windows) and was formatted to another filesystem (e.g. ext4), it searches the raw partition read-only for surviving old NTFS MFT records and rebuilds fragmented files from their fragment maps, with a High/Medium/Low confidence label per file and verified recovery to a different drive. Quick Scan cannot do this (it reads the new empty filesystem) and Deep Scan carves contiguous data only, which corrupts fragmented files. v0.1.5 makes recovery prove itself: every recovered file is fsynced and verified on disk at its exact destination path before it is called a success (missing/mismatched/zero-byte results fail loudly), the completion dialog and reports show exact paths and verified bytes with an Open folder button, and a new ignore-by-size filter (presets or custom KB/MB range, remembered) skips outside-range files in scan results and recovery. v0.1.4 fixed the app freezing when choosing a recovery destination under pkexec; v0.1.3 fixed Deep Scan not responding with many results; v0.1.2 fixed Deep Scan
appearing stuck inside one chunk on large partitions (false file
headers each re-searched up to 512 MiB for a non-existent end
marker) and the whole window hanging during a scan. v0.1.1 fixed
Deep Scan of a real partition completing instantly with no files
and `pkexec linux-data-recovery` failing to open a window. Install the `.deb`
(`linux-data-recovery-professional_0.1.6_amd64.deb`, Mint/Ubuntu/
Debian) or run the AppImage
(`Linux-Data-Recovery-Professional-0.1.6-x86_64.AppImage`) or the
portable tarball. Quick scan, deep scan, formatted-partition scan, partition recovery, imaging,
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
sudo apt install ./linux-data-recovery-professional_0.1.6_amd64.deb
linux-data-recovery
```

Which file should I download?

| File | For |
|---|---|
| `linux-data-recovery-professional_0.1.6_amd64.deb` | Linux Mint / Ubuntu / Debian — installs the app **and** the external tools it needs |
| `Linux-Data-Recovery-Professional-0.1.6-x86_64.AppImage` | Any x86_64 Linux — no install; external tools must already be on the host |
| `linux-data-recovery-professional-0.1.6-linux-x86_64.tar.gz` | Portable — unpack and run `./linux-data-recovery`; needs host Python 3.10+ and the external tools |
| `linux-data-recovery-professional-0.1.6-source.zip` | Source code |
| `linux-data-recovery-professional-SHA256SUMS-0.1.6.txt` | Checksums for all of the above |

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

v0.1.6 is a real, working recovery application, verified on test
images and on an Ubuntu 24.04 install (Mint 22's base). Real Mint PC
use found the v0.1.2–v0.1.5 bugs above, including a v0.1.4 recovery
that reported success with no file in the destination folder; the
v0.1.5 on-disk verification and exact-path reporting are the fix,
and their confirmation on that machine (recover, then open the exact
folder shown) is the next proof. Real deleted-NTFS volume testing on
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
confirm the v0.1.6 Formatted Partition scan on the real formatted
partition (old NTFS under ext4) on the Mint PC, real deleted-NTFS
volume proof, and per-operation pkexec (elevating only the
privileged read, not the whole app — not in v0.1.6, which runs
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
