# Changelog

All notable changes to Linux Data Recovery Professional are documented here.
The format follows Keep a Changelog; versioning is semantic (MAJOR.MINOR.PATCH).

## [0.1.6] — 2026-12-30

### Added
- **Formatted Partition scan** for a partition that was NTFS
  (Windows) and was formatted to another filesystem (e.g. ext4).
  Quick Scan reads the new empty filesystem and Deep Scan carves
  contiguous data only, so fragmented files came back corrupted.
  The new scan searches the raw partition read-only for surviving
  old NTFS MFT `FILE` records (strict update-sequence fixup and
  attribute validation), reads name, exact size and the data-run
  fragment map, reconstructs the original folder where directory
  records survive, and labels each candidate High/Medium/Low
  confidence. Recovery follows the fragment map to a **different
  drive** and is fsynced and verified on disk at its exact path
  before success. Resident (in-record) small files, extension
  records, sparse runs and multi-segment data are handled;
  NTFS-compressed/encrypted files are listed but refused loudly
  rather than written as garbage. Fragment maps persist in the
  session store, so Recovery Results can recover them later.
  Synthetic proof: fragmented file under a fake ext4 header
  rebuilt byte-for-byte. Real-partition confirmation is next;
  nothing guarantees the old metadata survived formatting.

## [0.1.5] — 2026-12-29

### Fixed
- Recovery could report success with no file in the destination
  folder (seen on a real Mint PC: nothing in `~/RecoveredFiles` or
  `/root`). Success came from the intended byte count with no
  post-write check, ownership was applied to guessed candidate
  paths, and the completion message and report showed counts
  without exact paths. Now every recovery path (carved Deep Scan,
  Quick Scan/icat, FAT, exFAT, ext4, Recovery Results) records the
  exact destination path, fsyncs, then verifies on disk that the
  file exists, is a regular file, and its size matches the written
  and expected bytes. Missing, mismatched, or zero-byte results
  (unless the original was genuinely empty) are a loud failure,
  never a success; the worker re-verifies every result as a final
  gate. The exact recovered file and its parent folders up to the
  destination are handed to the invoking user. The completion
  dialog and `recovery-report.txt`/`.json` show the exact
  destination folder, each file's exact path and verified bytes,
  and an Open folder button; verification failures are shown as an
  error, not success. Recovery Results now also writes a report
  and uses carved recovery for Deep Scan sessions.

### Added
- Ignore-by-size filter on Quick Scan, Deep Scan and Recovery
  Results: presets (ignore under 10 KB / 100 KB / 1 MB / 10 MB,
  ignore over 10 MB / 100 MB / 1 GB, 100 KB–10 MB) or a custom
  minimum/maximum in KB/MB, remembered between runs. Outside-range
  files are counted as skipped in scan results and are never
  written during recovery (enforced again at write time). A raw
  Deep Scan still reads the whole source — a carved file's size is
  only known once found — so the filter ignores results; it cannot
  skip disk regions.

## [0.1.4] — 2026-12-28

### Fixed
- App froze when choosing a recovery destination on a real Mint PC.
  The app runs as root under pkexec and Qt's native file dialog talks
  to the invoking user's xdg-desktop portal/D-Bus session, which root
  cannot reach. All file dialogs now use Qt's built-in non-native
  dialog, and recovery offers a one-click default folder
  (`~/RecoveredFiles` in the invoking user's home).
- Deep Scan recovery copied files synchronously on the GUI thread.
  Recovery now runs in a background worker with progress and Cancel
  on Deep Scan, Quick Scan and Recovery Results.
- Recovered files and reports are handed back to the invoking user
  instead of staying owned by root.

## [0.1.3] — 2026-12-28

### Fixed
- Deep Scan window stopped responding on a real 279 GiB Mint
  partition at 1.56% with 13,680 files found. Every result row
  created a checkbox widget plus five table items (~82,000 objects),
  so layout/paint saturated the GUI thread. Deep Scan and Recovery
  Results now use a virtualised model/view that only renders
  visible rows; 100,000+ results stay responsive.
- Pause blocked the GUI thread while joining the scanner reader;
  it now pauses in the background and the window stays live.
- Progress/checkpoint updates no longer queue behind thousands of
  file events (coalescing slots, latest wins); file draining is
  bounded to 250 files / 5 ms per tick.
- Session-database writes use bulk inserts in larger batches and
  no longer run a COUNT(*) over the whole session per flush.

## [0.1.2] — 2026-12-16

### Fixed
- Deep Scan could appear stuck inside one chunk for a very long
  time (found on a real 279 GiB Mint partition: frozen at 41.0 MiB
  for 30 minutes). In a region full of false file headers — for
  example ZIP/PDF signatures inside compressed data — every
  candidate re-searched up to 512 MiB forward for an end marker
  that does not exist, thousands of times over the same bytes.
  Forward searches are now memoised (one search serves every
  overlapping candidate), candidate headers are validated before
  any expensive search (ZIP local header, PDF version, PNG IHDR,
  FLAC STREAMINFO, OLE2, EBML DocType, GIF dimensions), structure
  walks are bounded, and needle searching is faster.
- The whole window could hang during Deep Scan, Pause included:
  the GUI drained an unbounded event queue and rebuilt the entire
  results table for every found file. Draining is now budgeted
  per tick with progress coalescing, table rows append
  incrementally, and session-database writes are batched.
- Progress now shows decimal percent and elapsed time, and keeps
  updating at least once a second, so early progress on a huge
  partition no longer looks frozen at 0%.

## [0.1.1] — 2026-12-12 (released 2026-12-16)

### Fixed
- Deep scan of a real partition completed instantly and found no
  files. The Rust scanner took the source length from
  `metadata().len()`, which is 0 for block devices, so it read
  nothing. It now seeks to the end of the source, which returns the
  device size for block devices and the file size for images. Found
  on the first real Linux Mint install (v0.1.0); image-file scans
  were unaffected, which is why testing missed it.
- `pkexec linux-data-recovery` failed to open a window ("could not
  connect to display") because pkexec strips DISPLAY/XAUTHORITY.
  The .deb launcher, AppImage and portable launcher now restore them
  from the invoking user.

### Added
- Portable tarball build (`packaging/build-portable.sh`).
- PySide6/Qt LGPL-3.0 notice in the About page and README licence
  section.

### Changed
- Dev-only pytest pin raised 8.3.4 → 9.0.3 (PYSEC-2026-1845;
  pip-audit clean afterwards).

## [0.1.0] — 2026-12-08

First release. All ten phases of the roadmap are complete.

### Added — Phase 10 (2026-12-08): packaging, documentation and release
- `.deb` package (`packaging/build-deb.sh`): installs the app, the
  launcher, a desktop file, icons and docs; external tools are
  declared as dependencies. Verified by installing with apt on
  Ubuntu 24.04 (Mint 22's base) and running the installed app
  headless and under Xvfb.
- AppImage (`packaging/build-appimage.sh`): the same tree as the
  .deb, verified by extraction + running the extracted AppRun.
- Trimmed vendored PySide6 (`packaging/vendor-pyside6.sh`): Ubuntu
  24.04 / Mint 22 ship no python3-pyside6 package, so the bindings
  are bundled — 83 MB instead of the full 666 MB wheel.
- Hand-drawn icon (SVG + 16–256 px PNGs).
- USER_MANUAL.md: safety rules, install, permissions, all ten
  sections, honest limits, troubleshooting, uninstall.
- A PermissionError opening a source now explains how to proceed
  (`pkexec linux-data-recovery`, or scan an image).

### Fixed — Phase 10 (2026-12-08)
- Stale Dashboard/About wording ("Phase 1 foundation", "No scanning
  or recovery yet") now describes v0.1.0.

## [Unreleased]

### Added — Phase 9 (2026-12-08): performance and security testing
- Performance measurements (`tests/test_phase9_perf.py`): carver
  256 MiB in ~6 s at 3.3 MiB peak RSS, imaging ~118 MB/s, quick scan
  of 200 files in 0.32 s, 10,000 found files in the session store in
  0.09 s.
- Interruption/resume tests (`tests/test_phase9_safety.py`): scanner
  SIGKILL mid-carve + resume from checkpoint, imaging cancel,
  quick-scan cancel.
- Safety suite: source byte-identical after a full scan+recovery
  cycle, destination guards, traversal rejection, preview never
  executes, no sudo/shell/network in app code.
- Parser fuzzing (`tests/test_phase9_fuzz.py`): seeded mutations of
  real FAT32/exFAT/ext4/partition images and random data through all
  parsers and the carver — no crashes, no hangs.

### Fixed — Phase 9 (2026-12-08)
- Carver was 6.3 MB/s: `identify_at` compared all 24 signatures at
  every byte. It now dispatches on the first byte — 40.4 s → 5.6 s
  on the same 256 MiB image. Release `opt-level` 2 → 3.
- `_safe_dest_path` silently stripped `..` from recovered paths
  instead of rejecting them; it now raises `QuickScanError`.

### Added — Phase 8 (2026-12-08): disk imaging, SMART and advanced tools
- Disk imaging (`app/core/imaging.py` + Disk Imaging page): built-in
  imager (sector-level salvage, bad-sector map, SHA-256) and a
  GNU ddrescue path with mapfile parsing; image verification that
  treats zero-filled bad sectors as verified, not mismatched.
- SMART detail view (full ATA attribute table + NVMe health log)
  and filesystem metadata view (superblock / boot sector / BPB).
- Hex viewer (first 64 KiB of a file, paged, read-only) and
  duplicate detection (same size + SHA-256) from the Results page.
- Session history is now a table with Open in Results and Delete.
- 24 new tests in `tests/test_phase8.py`.

### Fixed — Phase 8 (2026-12-08)
- The ext journal flag is a COMPAT feature (superblock offset 92),
  not incompat 0x0004 (which is RECOVER). A clean ext3 was
  mislabelled ext2. Fixed in `filesystems.py` and `fsinfo.py`, with
  a regression test.

### Added — Phase 7 (2026-12-08): preview, filters and recovery management
- Previews (`app/core/preview.py`): bounded, read-only text/image/
  DOCX/PDF previews that never execute a file; deleted files are
  read through the same own readers as recovery, so a preview can
  never show another file's data.
- Filters (`app/core/filters.py`): type group, name search, size and
  date ranges, status, deleted/live — shared by the UI and tests.
  Files without a recorded size/date are counted when hidden.
- `fls` modification times are now parsed and stored
  (`FoundFile.mtime`) so date filters work.
- Real Recovery Results page: session picker, live filters, preview
  pane (thumbnail or text), select all/none, recover selected to a
  validated destination.
- 15 new tests in `tests/test_phase7.py`.

### Added — Phase 6 (2026-12-08): ext4 recovery and partition analysis
- Own ext4 reader (`app/core/ext4_scan.py`): directory-slack scan,
  inode-table scan, and jbd2 journal recovery; block-bitmap
  verification on every data block and inode-reuse refusal, so a
  deleted file never silently returns another file's data.
  Kernel-deleted files (extent tree zeroed) recover byte-for-byte
  from journaled pre-delete copies (SHA-256 verified).
- Own MBR/GPT parser (`app/core/partitions.py`) with backup-GPT
  fallback and `mmls` cross-check, plus a filesystem-signature
  lost-partition scan (ext4/FAT/NTFS/exFAT, sized from each
  filesystem's own metadata, backup boot sectors deduplicated).
- Real Partition Recovery page: current-table display, worker-thread
  lost-partition scan with progress, exportable report. Read-only —
  no partition-table writing.
- Fixture builders for hand-written GPT/MBR disks and for
  kernel-delete simulation plus hand-crafted jbd2 journals;
  15 new tests in `tests/test_phase6.py`.

### Added — Phase 5 (2026-12-08): NTFS, FAT32 and exFAT recovery improvements
- NTFS deleted files: `$OrphanFiles` discovery + stale-directory merging
  in the quick scan; resident, non-resident and fragmented deleted files
  recovered byte-for-byte (SHA-256 verified) on MFT-flag-patched images.
- Own FAT reader (`app/core/fat.py`): deleted FAT files recovered only
  from still-free clusters — fragmented files report partial instead of
  returning another file's bytes, reused first clusters fail cleanly.
- Own exFAT reader (`app/core/exfat_scan.py`): follows the FAT chain a
  deletion leaves intact (TSK `icat` reads deleted fragmented exFAT
  files contiguously and returns wrong data) and checks the allocation
  bitmap per cluster; deleted contiguous/fragmented files byte-for-byte.
- Minimal exFAT image writer fixture (`tests/fixtures/build_exfat_image.py`)
  and NTFS/FAT fragmented + cluster-reuse fixture builders; 11 new tests
  in `tests/test_phase5.py`.
- `ldr-scanner` version 0.2.0 (corrects the stale 0.1.0 string).

### Added — Phase 4 (2026-12-08): deep scanning and file carving
- Rust `ldr-scanner carve`: sector-by-sector signature carving with NDJSON
  output (progress with rate/ETA, 1 MiB checkpoints, file lines, done).
  Sizes from header fields, footer search, or structure walks (PNG chunks,
  MP4 boxes, ZIP EOCD + Office classification, TIFF IFD, MP3 frames);
  cap-based sizes for FLAC/MKV/RAR/DOC, cut at the next strong signature.
- Python deep-scan client with pause/resume (checkpoint persisted in the
  session), duplicate suppression, and hash-verified carved recovery.
- Real Deep Scan page: file-type selection, progress/ETA, Pause/Resume,
  results table, validated recovery with a written report.
- Thread-safe session store (the scanner's reader thread writes found
  files); Deep Scan page drains scanner events on the GUI thread.

### Added — Phase 3 (2026-12-08): filesystem identification and quick recovery
- Pure-Python filesystem identification (FAT12/16/32, exFAT, NTFS,
  ext2/3/4) with a `blkid` cross-check.
- TSK quick scan (`fls`/`icat`): FAT32 + ext4 deleted files recovered
  byte-for-byte (SHA-256 verified); NTFS live files recovered.
- Real Quick Scan page and recovery reports (text + JSON).

### Added — Phase 2 (2026-12-08): device detection and safe read-only access
- Device enumeration (lsblk/blkid/sysfs, mounts, system-disk, SMART) and
  a real Storage Devices page; SafeReader (O_RDONLY, mount/system
  confirmation, destination guard).

### Not yet implemented
- htree (indexed) ext4 directories are not parsed yet. Real
  deleted-NTFS volume testing on a Mint machine remains the final
  proof for NTFS. Per-operation pkexec is not in v0.1.0 (raw-disk
  access means running the whole app with `pkexec`, chosen
  explicitly by the user).

## [0.1.0] — 2026-12-07 — Phase 1: foundation

### Added
- Project architecture (`ARCHITECTURE.md`) and phase log (`DEVELOPMENT_STATUS.md`).
- PySide6 application skeleton: main window with all 10 navigation sections
  (Dashboard, Storage Devices, Quick Scan, Deep Scan, Partition Recovery,
  Disk Imaging, Recovery Results, Recovery History, Settings, About).
- Dark theme (default) and light theme, persisted in Settings.
- Startup environment self-check: Python, PySide6, `ldr-scanner` binary,
  and 12 external tools (smartctl, testdisk, photorec, Sleuth Kit, ddrescue,
  ntfs-3g, debugfs/dumpe2fs, blkid, lsblk) with found/missing status.
- SQLite session store (WAL mode) with create/get/list/checkpoint/status
  and a verified create → close → reopen round-trip.
- Logging to `~/.local/share/linux-data-recovery/logs/app.log`, viewable
  from Settings → Diagnostics.
- Rust skeleton binary `ldr-scanner` 0.1.0 (`--version` / `--help`; scanning
  deliberately refused until Phases 3–4).
- Dev setup: `packaging/install-deps.sh`, `launch.sh`, pinned
  `requirements.txt`, `.gitignore`, MIT licence.

### Not yet implemented
- Everything else in the roadmap (see the Unreleased section above).
