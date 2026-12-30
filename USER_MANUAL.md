# Linux Data Recovery Professional — User Manual

Version 0.1.6 — for Linux Mint 22+ (also works on Ubuntu 24.04 and other
Debian-based systems).

## What this program does

Linux Data Recovery Professional recovers deleted files from disks and
disk images: FAT12/16/32, exFAT, NTFS and ext2/3/4. It can also image a
disk before you work on it, inspect a drive's SMART health, and find
duplicate files in a folder.

It is a real recovery tool, not a demonstration. But it is not magic:
a file whose data has been overwritten, TRIMmed from an SSD, or lost to
physical damage cannot be brought back by software. The program tells
you what it found, how confident it is, and what it could not recover —
it never claims a file is recoverable until the recovery has actually
been tested.

## Safety rules — read this first

1. **The source is always opened read-only.** Scanning never writes to
   the disk or image you are recovering from.
2. **Never recover files back onto the source device.** Always choose a
   different disk (or a different partition) as the destination. The
   program refuses to recover into the source image's own folder, and
   warns you about mounted and system devices.
3. **Image a failing drive first.** If a drive is clicking, very slow,
   or reporting SMART errors, use **Disk Imaging** (built-in imager or
   GNU ddrescue) to copy it to a healthy disk, then scan the *image*.
   Repeated scanning of a dying drive can finish it off. If the drive
   has physical damage, consider professional hardware recovery.
4. **Never run the program on the disk you booted from** while the
   system is running on it — the operating system writes to it
   constantly, which can overwrite the very data you want back. Boot
   from a live USB and recover from there, or remove the disk and
   attach it to another machine.
5. **Recovered files are never executed.** Previews show text, images
   and document text only. Open a recovered file only after you have
   checked what it is.
6. **Stop using the affected disk immediately** after data loss. Every
   write — including browsing, downloads and updates — can overwrite
   deleted files.

## Installation

Install the `.deb` package:

```
sudo apt install ./linux-data-recovery-professional_0.1.5_amd64.deb
```

`apt` installs the external tools the program uses (The Sleuth Kit,
TestDisk/PhotoRec, ntfs-3g, smartmontools, GNU ddrescue, dosfstools,
exfatprogs, mtools) automatically. The program itself needs no network
connection, before or after installation.

Launch it from the applications menu (**Linux Data Recovery
Professional**) or from a terminal:

```
linux-data-recovery
```

### Raw disks and permissions

Disk images can always be scanned as a normal user. Raw disks
(`/dev/sda`, `/dev/nvme0n1`, …) are usually readable only by root, so
the program will report *Permission denied* for them. It never raises
its own privileges silently. To scan a raw disk, run it explicitly
with elevated privileges — `pkexec` will ask you to confirm first:

```
pkexec linux-data-recovery
```

## The ten sections

### Dashboard

Environment check (Python, PySide6, scanner, and the 12 external
tools), detected devices, and your saved sessions. If a tool is
missing here, re-install the package or run
`packaging/install-deps.sh` from the source tree.

### Storage Devices

Lists every disk and partition: model, serial, size, filesystem,
mount state, and whether it is the system disk. Select a device to see
its partitions and SMART summary. **SMART details…** shows the full
attribute table (and NVMe health data) with a warning when a
pre-failure attribute is at or below its threshold. **Filesystem
details…** shows the filesystem's own metadata (superblock / boot
sector): block size, block and inode counts, FAT geometry, NTFS MFT
location. Both views are read-only.

### Quick Scan

The first thing to try for a recently deleted file. Pick a device,
partition or disk image; the program identifies the filesystem and
lists deleted files it can still see in the filesystem's own records.

- Results show the filename, folder, size, date and status. FAT
  deleted files lose their first character (`_ote.txt`) — the program
  shows the name as found and never guesses the missing letter.
- Select files, choose a destination on a **different** device, and
  click **Recover selected**. A report is written next to the
  recovered files.
- Statuses mean what they say: *successfully recovered* (the file was
  closed, fsynced and then verified on disk at its exact destination
  path — it exists and its size matches), *partially recoverable*
  (verified bytes on disk, fewer than expected), *failed* (nothing
  usable, or verification failed — the dialog and report name the
  exact path checked), *skipped (size filter)* (ignored by size, not
  written).
- When recovery finishes, a dialog shows the exact destination
  folder, each recovered file's exact path and verified byte count,
  and an **Open folder** button. The same details are in
  `recovery-report.txt` / `recovery-report.json` in that folder. If
  anything failed verification, the dialog is an error, not a
  success message.

### Formatted Partition

For a partition that **was NTFS (Windows) and was formatted** to
another filesystem, e.g. ext4. Quick Scan reads the new empty
filesystem, so it cannot find pre-format files; Deep Scan carves
contiguous data only, so fragmented photos/videos come back
corrupted or as thumbnails. This scan searches the raw partition
read-only for surviving old NTFS records and rebuilds each file
from its fragment map, so a fragmented file can return at original
quality — if its data was not overwritten after formatting. Each
file shows a confidence label (High/Medium/Low). **Write nothing
onto the formatted partition** (every write can overwrite the old
records), and recover only to a **different drive**; the program
refuses the source device. NTFS-compressed/encrypted files are
listed but cannot be rebuilt by this version.

### Deep Scan

When Quick Scan finds nothing, or the filesystem itself is damaged.
Deep Scan ignores the filesystem and searches the raw bytes for file
signatures (JPEG, PNG, GIF, BMP, TIFF, MP4, MP3, WAV, PDF, ZIP, DOCX,
DOC, RAR, 7z and more). Choose the formats you care about, start the
scan, and pause/resume as needed — progress is saved, so a paused
scan continues where it stopped. Found files are named by their byte
offset (`/carved/000000123456.jpg`) because the original name is gone.

Confidence: *high* means the file's size was determined from its own
structure; *low* means the size is an estimate (capped at the next
file or at 64 MiB) and the recovered file may contain trailing data.
Always open and check a low-confidence file.

### Ignoring files by size

Quick Scan, Deep Scan and Recovery Results share an **Ignore by
size** filter: presets (ignore under 10 KB / 100 KB / 1 MB / 10 MB,
ignore over 10 MB / 100 MB / 1 GB, or keep only 100 KB–10 MB) or a
custom minimum/maximum in KB/MB (1 KB = 1024 bytes). The choice is
remembered between runs. Files outside the range are counted as
skipped in the scan results and are never written during recovery —
the filter is enforced again when files are written, and the
completion dialog/report show how many were skipped. Note: a Deep
Scan still has to read the whole source, because a carved file's
size is only known once it is found; the filter ignores results, it
does not make the scan skip parts of the disk. Files whose size is
unknown are skipped while a size filter is active, and the count
says so.

### Partition Recovery

For a disk whose partition table is damaged or missing. The program
reads the current table (GPT primary, GPT backup, or MBR) and shows
whether `mmls` agrees with it. **Scan for lost partitions** searches
the disk for filesystem signatures and lists the partitions it finds,
with start/end sectors and filesystem. This view is read-only — it
never writes a partition table. Export the report and use it to guide
a manual repair, or scan the found partitions as images.

### Disk Imaging

Copy a disk or partition to an image file *before* scanning a damaged
drive. Two methods:

- **Built-in imager** — fast, chunked, and safe. A failed chunk is
  retried sector by sector; bad sectors become zeros in the image and
  are listed in the bad-sector map.
- **GNU ddrescue** — better for damaged media: it retries bad areas
  and writes a `.map` file describing what was recovered.

After imaging, **Verify image** compares the image with the source;
a source sector that could not be read counts as verified when the
image holds zeros there. The image is always the full size of the
source, so offsets match, and you can scan the image in Quick Scan or
Deep Scan instead of the original drive.

### Recovery Results

Browse everything found across your sessions. Filter by file type,
name, size, date, status, or deleted/live; sort by name, size, date or
status. Select a file to preview it (text, images, DOCX and PDF text
are shown read-only — nothing is executed). **View hex…** shows the
first 64 KiB as hex + ASCII. **Find duplicates…** finds identical
files (same size + SHA-256) in a folder, usually your recovery
destination, and reports how much space keeping one copy of each
would free.

### Recovery History

Every scan session, with its type, source, status and files found.
**Open in Recovery Results** jumps to that session; **Delete session**
removes the session and its found-file list (never the recovered files
themselves).

### Settings

Theme (dark/light). More settings are planned; the program keeps its
defaults safe.

### About

Version and a summary of what the program can do.

## What the program cannot do (honest limits)

- **SSD TRIM:** when a file is deleted on a TRIM-enabled SSD, the
  drive may erase its blocks immediately. Those bytes are gone; no
  software can recover them.
- **Overwritten data:** a deleted file whose clusters/blocks were
  reused by new data comes back partial, wrong, or not at all. The
  program refuses to return another file's data silently — it reports
  *partially recoverable* or *failed* instead.
- **Fragmented deleted FAT files:** deleting a FAT file erases its
  cluster chain, so if the file was fragmented the program can only
  recover its first contiguous run and says so.
- **Encrypted volumes** (LUKS, BitLocker) and **RAID** are out of
  scope for v0.1.5.
- **Btrfs and XFS** are not supported yet.
- **htree (indexed) ext4 directories** are not parsed; files in
  very large directories may be found only by inode scan or deep scan.
- **NTFS alternate data streams** are not recovered.
- **Journal recovery** only works for recently deleted ext4 files,
  until the journal wraps.
- **The hex viewer** shows the first 64 KiB of a file only.
- **SMART** on virtual/loop devices reports "unknown" — the program
  says so instead of inventing values.

## Troubleshooting

- **"Permission denied" on a disk:** see *Raw disks and permissions*
  above. Or image the disk from a live USB and scan the image.
- **"Tool not found" on the Dashboard:** install the package again
  with `apt` (it pulls the tools in as dependencies), or run
  `packaging/install-deps.sh`.
- **A scan finds nothing:** try Deep Scan — Quick Scan needs the
  filesystem's own records, which may be gone. If Deep Scan also
  finds nothing, the data was probably overwritten or TRIMmed.
- **A recovered file is the wrong size or won't open:** check its
  status. *Partially recoverable* and low-confidence carved files are
  honest about being incomplete — try imaging the drive and scanning
  the image, or try a different scan type.
- **Recovery says failed / verification failed:** the dialog and
  `recovery-report.txt` name the exact destination path that was
  checked and why it failed (missing, wrong size, or zero bytes).
  Nothing at that path should be relied on. Check the destination
  device has space and is writable, then recover again to a
  different folder.
- **The program is slow on a large disk:** that is normal for deep
  scans (tens of MB/s). Quick Scan on an intact filesystem is fast.
  The program uses bounded memory (about 20 MiB for imaging, a few
  MiB for the scanner) and runs on 4 GiB RAM.

## Uninstalling

```
sudo apt remove linux-data-recovery-professional
```

Sessions and logs live in `~/.local/share/linux-data-recovery/` and
are left behind; delete that folder if you want them gone too.

## Licence

The program's own code is MIT-licensed (Copyright © 2026 Sathi
Patra; see the LICENSE file). The bundled PySide6/Qt libraries are
used under the LGPL-3.0 licence and can be replaced with your own
build. The external tools it calls
(The Sleuth Kit, TestDisk/PhotoRec, ntfs-3g, smartmontools, GNU
ddrescue, dosfstools, exfatprogs, mtools) keep their own licences;
their binaries are installed as system packages, not copied into this
program.
