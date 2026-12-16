# Linux Data Recovery Professional 0.1.1 — real-partition Deep Scan fix

Professional deleted-file recovery for Linux Mint 22+, fully offline.
Sources are always opened read-only; recovered files are never written
back onto the source device.

## What was broken in 0.1.0

On the first real Linux Mint install, **Deep Scan of a real partition
completed instantly and found no files**. The Rust scanner took the
source length from `metadata().len()`, which is **0 for block
devices**, so it scanned zero bytes and reported success. Disk-image
scans were unaffected, which is why image-based testing missed it.

Also, `pkexec linux-data-recovery` failed to open a window ("could not
connect to display") because pkexec strips `DISPLAY`/`XAUTHORITY`.

## Fixed in 0.1.1

- The scanner now asks the kernel for the source size (seek to end),
  which returns the device size for block devices and the file size
  for images. Regression tests cover the size reporting and a full
  synthetic-image carve.
- The `.deb` launcher, the AppImage and the portable launcher restore
  `DISPLAY`/`XAUTHORITY` from the invoking user under pkexec, so plain
  `pkexec linux-data-recovery` opens the window.

## Which file should I download?

| File | For |
|---|---|
| `linux-data-recovery-professional_0.1.1_amd64.deb` | **Linux Mint / Ubuntu / Debian (recommended)** — installs the app and the external tools it needs |
| `Linux-Data-Recovery-Professional-0.1.1-x86_64.AppImage` | Any x86_64 Linux, no install — external tools must already be on the host |
| `linux-data-recovery-professional-0.1.1-linux-x86_64.tar.gz` | Portable — unpack and run `./linux-data-recovery`; needs host Python 3.10+ and the external tools |
| `linux-data-recovery-professional-0.1.1-source.zip` | Source code |
| `linux-data-recovery-professional-SHA256SUMS-0.1.1.txt` | Checksums for all of the above |

## Install / upgrade

```sh
sudo apt install ./linux-data-recovery-professional_0.1.1_amd64.deb
linux-data-recovery
```

Installing over 0.1.0 upgrades in place; your sessions and settings
in `~/.local/share/linux-data-recovery/` are kept.

AppImage:

```sh
chmod +x Linux-Data-Recovery-Professional-0.1.1-x86_64.AppImage
./Linux-Data-Recovery-Professional-0.1.1-x86_64.AppImage
```

The AppImage and portable builds bundle the app, the Rust scanner and
a trimmed PySide6, but **not** Python itself and **not** the external
tools (The Sleuth Kit, TestDisk/PhotoRec, ntfs-3g, smartmontools, GNU
ddrescue, dosfstools, exfatprogs, mtools). On Debian/Ubuntu/Mint:

```sh
sudo apt install sleuthkit testdisk ntfs-3g smartmontools gddrescue dosfstools exfatprogs mtools
```

The Dashboard shows which tools are missing.

## Scanning a raw disk

Disk images scan as a normal user. Raw disks (`/dev/sda`,
`/dev/nvme0n1`, …) are usually readable only by root; the app never
raises its own privileges silently. Launch it explicitly with:

```sh
pkexec linux-data-recovery
```

and confirm the prompt. **Always recover files to a different disk
than the source** — the app refuses to recover onto the source
device, and warns about mounted and system devices. If a drive is
failing, image it first (built-in imager or GNU ddrescue) and scan
the image.

## Honest limits

- The fixed real-partition Deep Scan has **not yet been re-confirmed
  on the Mint PC** where the bug was found; it is verified by
  regression tests and synthetic-image carves. If it still finds
  nothing on a real partition, please report it.
- Per-operation pkexec (elevating only the privileged read) is **not**
  in 0.1.1: launching with pkexec runs the whole app elevated, chosen
  explicitly by you.
- SSD TRIM, overwritten sectors and physical damage can make deleted
  files unrecoverable; the app reports confidence per file and never
  claims a file is recoverable until its bytes are read back and
  hash-verified.
- ext4 deleted-inode recovery is genuinely limited (inodes are often
  zeroed). Btrfs/XFS, RAID and encrypted volumes are out of scope.

## Licence

MIT — Copyright © 2026 Sathi Patra. Bundled PySide6/Qt under
LGPL-3.0. External tools keep their own licences and are installed as
system packages. No network, no telemetry.
