# Linux Data Recovery Professional v0.1.6

## New: Formatted Partition scan (old NTFS under ext4)

For a partition that was NTFS (Windows) and was formatted to another
filesystem, e.g. ext4. Quick Scan reads the new empty filesystem and
Deep Scan carves contiguous data only, so fragmented files came back
corrupted or as low-quality thumbnails.

- Searches the raw partition **read-only** for surviving old NTFS MFT
  `FILE` records (strict fixup/attribute validation — no guessing).
- Reads name, exact size, original folder (where directory records
  survive) and the **fragment map**; rebuilds fragmented files
  byte-for-byte when the data was not overwritten after formatting.
- **Confidence label** per file: High (complete fragment map),
  Medium (gaps), Low (fragments outside the partition, or
  NTFS-compressed/encrypted — listed but refused, never garbled).
- Recovery goes only to a **different drive**, is fsynced and
  verified on disk at its exact path before success (v0.1.5 gate).
- Resident small files, extension records, sparse runs and
  multi-segment data handled. Fragment maps persist in sessions.

**Protect the partition:** write nothing onto it and never recover
onto it — writes can overwrite the old records this scan needs.

Honest limits: if formatting or later writes overwrote the old MFT
or the file data, original quality is gone and no scan can invent
it. Proven on a synthetic fragmented file under a fake ext4 header;
real-partition confirmation is the next step.

## Install

Mint/Ubuntu/Debian: `sudo apt install ./linux-data-recovery-professional_0.1.6_amd64.deb`
then `pkexec linux-data-recovery`. AppImage and portable builds need
the external tools on the host (see README). MIT licence; bundled
PySide6/Qt under LGPL-3.0. Fully offline; sources opened read-only.
