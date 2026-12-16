# Linux Data Recovery Professional 0.1.2 — Deep Scan stall fix

Professional deleted-file recovery for Linux Mint 22+, fully offline.
Sources are always opened read-only; recovered files are never written
back onto the source device.

## What was broken in 0.1.1

On a real 279 GiB Linux Mint partition, **Deep Scan froze at
41.0 MiB for about 30 minutes and the whole window hung** — nothing
was clickable, Pause included.

Two causes:

- Inside compressed data there are thousands of false file headers
  (for example ZIP or PDF signatures that are not real files). For
  every one, the scanner searched up to 512 MiB forward for an end
  marker that does not exist — re-reading the same bytes thousands
  of times. The scan was working, but so slowly it looked frozen.
- The window rebuilt its entire results table for every found file
  and processed an unbounded queue of scanner events, so with many
  results the interface stopped responding entirely.

## Fixed in 0.1.2

- Forward searches are now remembered: one search serves every
  overlapping candidate instead of repeating it. Candidate headers
  are validated before any expensive search, and structure walks
  are bounded. On synthetic images that reproduced the stall
  (dense false ZIP/PDF headers), scanning went from a few dozen
  candidates in 15 seconds to completing 128 MiB in a few seconds.
- The window stays responsive during a scan: events are processed
  in small batches, results rows are added incrementally, and
  session-database writes are batched. Pause works again.
- Progress shows decimal percent (for example 0.01%) and elapsed
  time, updating every second, so early progress on a huge
  partition no longer looks frozen at 0%.

If you paused or force-stopped the stuck 0.1.1 scan, your checkpoint
(about 41 MiB) is saved in the session database. After upgrading,
start Deep Scan again — or Resume where offered — and it continues
without re-reporting files already found.

## Which file should I download?

| File | For |
|---|---|
| `linux-data-recovery-professional_0.1.2_amd64.deb` | **Linux Mint / Ubuntu / Debian (recommended)** — installs the app and the external tools it needs |
| `Linux-Data-Recovery-Professional-0.1.2-x86_64.AppImage` | Any x86_64 Linux, no install — external tools must already be on the host |
| `linux-data-recovery-professional-0.1.2-linux-x86_64.tar.gz` | Portable — unpack and run `./linux-data-recovery`; needs host Python 3.10+ and the external tools |
| `linux-data-recovery-professional-0.1.2-source.zip` | Source code |
| `linux-data-recovery-professional-SHA256SUMS-0.1.2.txt` | Checksums for all of the above |

## Install / upgrade

```sh
sudo apt install ./linux-data-recovery-professional_0.1.2_amd64.deb
linux-data-recovery
```

Installing over 0.1.1 upgrades in place; your sessions, checkpoints
and settings in `~/.local/share/linux-data-recovery/` are kept.

AppImage:

```sh
chmod +x Linux-Data-Recovery-Professional-0.1.2-x86_64.AppImage
./Linux-Data-Recovery-Professional-0.1.2-x86_64.AppImage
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

- A full Deep Scan of a 279 GiB partition still takes roughly
  **two hours at hard-disk speed** — it reads every sector. The
  percent and elapsed time now show it is moving, and Pause/Resume
  works, but it is not fast.
- A complete real-partition Deep Scan has **not yet been confirmed
  on the Mint PC** where the stall was found; the fix is verified
  by regression tests and synthetic stall images that reproduced
  the hang. Please report the result either way.
- Per-operation pkexec (elevating only the privileged read) is
  **not** in 0.1.2: launching with pkexec runs the whole app
  elevated, chosen explicitly by you.
- SSD TRIM, overwritten sectors and physical damage can make
  deleted files unrecoverable; the app reports confidence per file
  and never claims a file is recoverable until its bytes are read
  back and hash-verified.
- ext4 deleted-inode recovery is genuinely limited (inodes are
  often zeroed). Btrfs/XFS, RAID and encrypted volumes are out of
  scope.

## Licence

MIT — Copyright © 2026 Sathi Patra. Bundled PySide6/Qt under
LGPL-3.0. External tools keep their own licences and are installed as
system packages. No network, no telemetry.
