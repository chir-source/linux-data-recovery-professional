# Linux Data Recovery Professional v0.1.0 — First release

Professional deleted-file recovery for Linux Mint 22+, offline-first.

## Install

**Debian / Ubuntu / Linux Mint (recommended):**

```sh
sudo apt install ./linux-data-recovery-professional_0.1.0_amd64.deb
linux-data-recovery
```

**AppImage** (other Linux distributions — the external tools must be
installed on the host; see below):

```sh
chmod +x Linux-Data-Recovery-Professional-0.1.0-x86_64.AppImage
./Linux-Data-Recovery-Professional-0.1.0-x86_64.AppImage
```

The external tools the program uses (The Sleuth Kit, TestDisk/PhotoRec,
ntfs-3g, smartmontools, GNU ddrescue, dosfstools, exfatprogs, mtools)
are installed automatically as dependencies of the `.deb`. For the
AppImage, install them yourself:

```sh
sudo apt install sleuthkit testdisk ntfs-3g smartmontools gddrescue dosfstools exfatprogs mtools
```

## What's in v0.1.0

- **Quick Scan** — deleted files from FAT12/16/32, exFAT, NTFS and
  ext2/3/4, using the filesystem's own records (own FAT, exFAT and
  ext4 readers; NTFS via `$OrphanFiles` + stale-directory merging).
- **Deep Scan** — file carving by the Rust `ldr-scanner` core (JPEG,
  PNG, GIF, BMP, TIFF, MP4, MP3, WAV, PDF, ZIP, DOCX, DOC, RAR, 7z
  and more), with pause/resume from a saved checkpoint.
- **Partition Recovery** — MBR/GPT parsing with backup-GPT fallback
  and a lost-partition signature scan (read-only, never writes a
  partition table).
- **Disk Imaging** — built-in chunked imager with sector-level salvage
  and bad-sector map, plus a GNU ddrescue wrapper; sector-granular
  verification.
- **SMART details, filesystem metadata, hex viewer, duplicate
  detection, preview and filters, session history.**

## Safety

- Sources are always opened read-only. Recovered files are never
  written back onto the source device.
- Recovered files are never executed; previews are read-only.
- Raw disks usually need elevated access — run with
  `pkexec linux-data-recovery` (you are asked to confirm first).

## Measured performance (dev VM)

- Deep scan of 256 MiB: ~6 s at ~3 MiB RAM. Imaging: ~118 MB/s.
- Quick scan of 200 files: 0.32 s. 10,000 found files in the session
  store: 0.09 s.

## Honest limits

- A file whose data was overwritten, TRIMmed from an SSD, or lost to
  physical damage cannot be recovered by software; the program says
  so instead of claiming success.
- Encrypted volumes (LUKS, BitLocker) and RAID are out of scope.
- Btrfs and XFS are not supported yet; htree (indexed) ext4
  directories are not parsed; NTFS alternate data streams are not
  recovered.
- Tested on Ubuntu 24.04 (Mint 22's base) and on test images — the
  first run on a real Linux Mint 22 desktop is still to be done.

Full details: `USER_MANUAL.md` in the repository, and
`CHANGELOG.md` for the phase-by-phase history.

MIT licence. External tools keep their own licences.
