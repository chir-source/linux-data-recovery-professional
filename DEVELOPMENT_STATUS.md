# DEVELOPMENT_STATUS.md — Linux Data Recovery Professional

> Updated at the end of every phase. Nothing here is claimed until it is
> implemented **and** tested. See `ARCHITECTURE.md` for the design.

**Project:** Linux Data Recovery Professional
**Target:** Linux Mint 22+, Cinnamon, x86_64, offline-first
**Current phase:** Phase 10 — complete (2026-12-08). **v0.1.0 released.**
All ten phases of the roadmap are done.
**Last updated:** 2026-12-08

## Current status

| Area | Status | Evidence |
|---|---|---|
| Architecture document | ✅ Complete | `ARCHITECTURE.md` (2026-12-07) |
| Environment inspection | ✅ Done | This VM: Ubuntu 24.04.5, Python 3.12.3, gcc/g++ 13.3, cmake 3.28, 129 GiB free, 7.7 GiB RAM. See ARCHITECTURE §1. |
| PySide6 | ✅ Installed | PySide6 6.9.2 in `.venv` (pip), import + QtWidgets verified. |
| Rust toolchain | ✅ Installed | rustc/cargo 1.100.1 via rustup (stable, minimal profile). |
| External recovery tools | ✅ Installed | smartctl 7.4, PhotoRec/TestDisk 7.1, Sleuth Kit 4.12.1, ntfs-3g 2022.10.3, ddrescue 1.27 — env check now reports 0 of 12 tools missing. |
| UI skeleton | ✅ Done | Main window, 10 nav sections, dark/light themes, env-check table, session history, diagnostics log view. Verified headless (offscreen) + in a network namespace (offline launch). |
| Session store | ✅ Done | SQLite WAL store; create → checkpoint → close → reopen round-trip tested. |
| `ldr-scanner` skeleton | ✅ Done | Rust 0.1.0, `--version`/`--help` work, `scan` refused with exit 2. `cargo test` 1 passed. |
| Tests | ✅ Green | `pytest` **165 passed, 4 skipped**; `cargo test` **9 passed** (2026-12-08, Phase 10). The 4 skips are the loop-device / spare-disk environment skips from Phase 2. |
| Device detection | ✅ Done | `app/core/devices.py` (lsblk/blkid/sysfs, mounts, system-disk, SMART); real Devices page lists 5 devices / 169.8 GiB in this VM. |
| Safe read-only access | ✅ Done | `app/core/safe_reader.py` (O_RDONLY, mount/system confirmation, destination guard); 26 pytest passed, 4 env-skipped. |
| Quick scan | ✅ Done | `app/core/quickscan.py` (fls/icat) + real Quick Scan page; FAT32 + ext4 deleted files recovered byte-for-byte (SHA-256 verified) on test images. NTFS live files recovered; NTFS *deleted* files verified in Phase 5; ext4 deleted files now go through the own reader with bitmap checks + journal fallback (Phase 6). |
| Deep scan | ✅ Done | Rust `ldr-scanner carve` (NDJSON) + `app/core/deepscan.py` + real Deep Scan page; 15/15 files carved at exact offsets/sizes on a synthetic raw image, 14/15 byte-for-byte. Pause/resume via 1 MiB checkpoints, no duplicates. |
| NTFS recovery | ✅ Done | Phase 5: MFT in-use-flag deletion + `$OrphanFiles` merging; resident (250 B) and non-resident (200 KiB) deleted files recovered byte-for-byte; fragmented deleted NTFS file (25 MiB, verified fragmented via istat) recovered byte-for-byte via `icat` following MFT runs. |
| FAT32 recovery | ✅ Done | Phase 5: own FAT reader (`app/core/fat.py`) — deleted files recovered only from still-free clusters; fragmented deleted file returns 1024/1536 bytes as "partially recoverable" instead of `icat`'s silently-wrong full file; first-cluster-reused file fails with nothing written. |
| exFAT recovery | ✅ Done | Phase 5: own exFAT reader (`app/core/exfat_scan.py`) follows the FAT chain deletion leaves intact — deleted fragmented file recovered byte-for-byte where `icat` returned full size with a neighbour's data in the middle; first-cluster-reused file fails with nothing written. |
| ext4 recovery | ✅ Done | Phase 6: own ext4 reader (`app/core/ext4_scan.py`) — directory-slack scan, inode-table scan, jbd2 journal recovery, block-bitmap verification. Kernel-deleted files (extent tree zeroed) recover byte-for-byte from a journaled copy; reused blocks/inodes are refused, not silently wrong. |
| Partition recovery | ✅ Done | Phase 6: own MBR/GPT parser (`app/core/partitions.py`, backup-GPT fallback, mmls cross-check) + filesystem-signature lost-partition scan + real Partition Recovery page (read-only, exportable report). |
| ext4 / partition recovery | ❌ Not started | Phase 6. |
| Preview / filters / recovery | ✅ Done | Phase 7: text/image/DOCX/PDF previews (bounded, never executes), type/name/size/date/status filters, and the real Recovery Results page (session picker, preview pane, recover selected to a validated destination). |
| Imaging / SMART / advanced | ✅ Done | Phase 8: built-in imager + ddrescue path with bad-sector map and SHA-256, image verification, SMART detail view, filesystem metadata view, hex viewer, duplicate detection, session history (open/delete). |
| Performance / security testing | ✅ Done | Phase 9: budget verified (carver 43 MB/s, 3.3 MiB RSS; imaging 118 MB/s; 10k-file session in 0.09 s), interruption/resume tested (scanner SIGKILL + resume, imaging cancel, quick-scan cancel), safety suite (source byte-identical after a full scan+recovery cycle, traversal rejected, preview never executes, no sudo/shell/network in code), parser fuzzing on corrupt images (no crashes). |
| Packaging (.deb / AppImage) | ✅ Done | Phase 10: .deb (24 MB) and AppImage (30 MB) built; .deb installed with apt on this VM and the installed app verified headless and under Xvfb; AppImage extracted and its AppRun verified headless. |
| Recovery accuracy | — No measurement yet | No test images built yet. No file has been recovered by this project. |

**Honest summary:** Phase 1 is a launchable foundation, not a recovery tool.
No recovery functionality exists yet, and no recovery claim is made.

## Phase log

### Phase 0 — Planning (2026-12-07, complete)
- [x] Inspect dev environment (Python, Rust, C/C++, Qt, disk, RAM, tools)
- [x] Write `ARCHITECTURE.md` (stack, module map, safety invariants, tools, risks)
- [x] Write this file
- [x] User approved all recommendations on 2026-12-07 ("Everything as you
      recommend, license MIT"): Rust core, hybrid parsers, .deb first,
      pkexec privilege model, venv, MIT licence.

### Phase 1 — Architecture, environment detection, UI foundation
**✅ Complete 2026-12-07. Exit gate passed.**

What was actually done and verified:
- System deps installed via apt: `smartmontools testdisk sleuthkit ntfs-3g
  gddrescue e2fsprogs` + Qt runtime libs (smartctl 7.4, PhotoRec 7.1,
  Sleuth Kit 4.12.1, ddrescue 1.27).
- `.venv` created; PySide6 6.9.2 + pytest 8.3.4 installed (pinned in
  `requirements.txt`); import + QtWidgets verified.
- Rust 1.100.1 installed via rustup (stable, minimal profile);
  `scanner/` Cargo project built; `ldr-scanner --version` → `0.1.0`,
  `scan` refused with exit 2; `cargo test` 1 passed.
- App skeleton built: `app/main.py`, `app/core/` (logging, envcheck,
  sessions), `app/ui/` (main window, themes, placeholder pages).
  All 10 nav sections present; unimplemented sections show
  "Not yet implemented — Phase N", never fake data.
- Dark theme (default) + light theme, persisted via QSettings; toggle
  verified in tests.
- Environment self-check: 12 tools, now 0 missing; scanner detected
  (`ldr-scanner 0.1.0`).
- SQLite session store (WAL): create → checkpoint → close → reopen
  round-trip tested; `sessions.db` created on launch.
- Logging to `~/.local/share/linux-data-recovery/logs/app.log`,
  viewable in Settings → Diagnostics.
- `packaging/install-deps.sh`, `launch.sh`, MIT `LICENSE`, `CHANGELOG.md`,
  `.gitignore` added.
- Verification: `pytest` **9 passed**, `cargo test` **1 passed**;
  headless launch (offscreen) opened the main window; offline launch
  in a network namespace (`unshare -rn`) also opened it; no network
  calls exist in app code (grep verified).

Known Phase 1 notes:
- `apt-cache` was empty before `apt update` in this VM — noted, not a
  product issue.
- Launch shows a harmless Qt offscreen warning
  ("This plugin does not support propagateSizeHints()") — headless only.
- No backup taken before Phase 1 (nothing existed to back up); backups
  start from Phase 2 per the per-phase rule.

### Phase 2 — Storage device detection and safe read-only access
**✅ Complete 2026-12-08. Exit gate passed.**

What was actually done and verified:
- Backup taken first: `~/workspace/backups/ldr-phase1-2026-12-08.tar.gz`
  (plus the Phase 1 backup `phase1-complete-2026-12-07.tar.gz` found in
  the project tree and moved out to `~/workspace/backups/`).
- `app/core/devices.py`: `lsblk --json` enumeration (model, serial,
  transport, size, partitions, filesystem, removable, rotational),
  `/proc/mounts` parsing (with `\040` unescaping), system-disk detection
  via mount sources + `/sys/dev/block` major:minor resolution (handles
  overlay and device-mapper), `human_size`, SMART via
  `smartctl --json=c -i -H -A` with graceful "not available" for
  unsupported devices and missing smartctl.
- `app/core/safe_reader.py`: the single place that opens a source —
  `O_RDONLY | O_CLOEXEC` only, `BLKGETSIZE64` size for block devices,
  `pread`-based `read_at` / chunked `read_chunks` (bounded memory),
  `NeedsConfirmationError` for mounted or system sources until the
  caller confirms, and `validate_destination` refusing recovery onto
  the source device (same partition, or the whole disk holding it;
  a different partition on the same disk is allowed; image sources
  must not recover into their own folder).
- Real Storage Devices page (`app/ui/devices_page.py`): refreshable
  table, per-device details (partitions, mount status, SMART summary,
  mounted/system warnings). Dashboard now shows the detected device
  count. Verified headless: 5 devices, 169.8 GiB total in this VM.
- Tests: `pytest` **26 passed, 4 skipped**; `cargo test` 1 passed.
  Unit tests cover lsblk/mounts/system-disk/SMART parsing (fixtures),
  SafeReader reads/hashes/read-only enforcement (write attempt raises,
  mtime unchanged), confirmation rules and the destination guard.

Environment limits found during Phase 2 (honest, not hidden):
- **The VM was replaced between Phase 1 and Phase 2**: apt-installed
  packages (smartmontools, testdisk, sleuthkit, …) were gone — only
  `~` persists. They were reinstalled (`apt update` + install, now
  also `dosfstools`/`exfatprogs` for `mkfs.vfat`/`mkfs.exfat`/`mkntfs`),
  and Phase 1 was re-verified first (pytest 9 passed, cargo 1 passed).
  Lesson recorded: after any VM replacement, re-run
  `packaging/install-deps.sh` before trusting the environment check.
  The .deb (Phase 10) must declare these tools as dependencies so end
  users never hit this.
- **No loop devices in this VM**: no loop kernel module, no `/dev/loop*`
  nodes, `mknod` not permitted — so the three loop-image integration
  tests *skip* here (reported as skipped, not passed). They will run
  on a real Mint PC / VM where loop works.
- **No `/dev` nodes for the virtio disks** in this sandbox (lsblk lists
  vda/vdb/vdc, but the nodes do not exist), so the spare-disk read test
  also skips here.
- **System disk not identifiable here**: root is an overlay with
  `st_dev` 0:42 and no `/sys/dev/block` entry, so `system_device_paths()`
  correctly returns empty and no device is flagged system. The test
  asserts the two agree. On a real Mint install the system disk will
  be identified and flagged.

### Phase 3 — Filesystem identification and quick recovery
**✅ Complete 2026-12-08. Exit gate passed.**

What was actually done and verified:
- Backup taken first: `~/workspace/backups/ldr-phase2-2026-12-08.tar.gz`.
- `app/core/filesystems.py`: pure-Python identification of FAT12/16/32,
  exFAT, NTFS and ext2/3/4 from boot sectors / superblocks, plus a
  `blkid` cross-check. Unit-tested against synthetic headers built
  byte-by-byte in the tests.
- Session store extended with a `found_files` table (`add_found_files`
  with duplicate suppression, `list_found_files`,
  `update_found_file_status`) and `app/core/report.py` writing
  `recovery-report.txt` + `.json` that only claim success for verified
  files. Both tested.
- `app/core/quickscan.py`: TSK wrapper. `fls` output format was learned
  empirically on real images (deleted = `*` after the inode, `-l`
  gives size as the 6th tab field, `V/v` entries and volume labels are
  skipped, NTFS inodes are `MFT-TYPE-ID` strings passed verbatim to
  `icat`). `recover_file` streams `icat` output, hashes it, and only
  reports 'successfully recovered' when the byte count matches `fls`'s
  size; otherwise 'partially recoverable' or 'failed'.
- Real Quick Scan page (`app/ui/quickscan_page.py`): partition/image
  picker, filesystem identification with blkid agreement, mounted/
  system warnings with explicit OK before scanning, worker-thread scan
  with Cancel, results table (checkbox, filename, folder, format, size,
  recovery possibility, FAT first-character note as tooltip), and
  recovery to a validated destination with a written report.
- Test images built without loop/mount: FAT32 via mkfs.vfat + mtools,
  ext4 via mke2fs -d + debugfs rm, NTFS via mkntfs + ntfscp.
- **Measured recovery:** FAT32 deleted files (`docs/note.txt`,
  `data.bin`) and ext4 deleted file (`docs/report.txt`) recovered
  byte-for-byte, SHA-256 matching the originals. NTFS live files
  recovered the same way. Headless end-to-end UI test: Quick Scan page
  identifies an ext4 image and finds its deleted file.
- Tests: `pytest` **43 passed, 4 skipped**; `cargo test` 1 passed;
  headless launch + full UI flow verified.
- Two real bugs found by the tests and fixed: (1) `validate_destination`
  treated a not-yet-existing destination folder as its parent, wrongly
  refusing valid destinations; (2) its free-space check crashed
  (`FileNotFoundError`) on a not-yet-existing folder — it now checks
  the nearest existing ancestor.

Approval / environment note: the reinstall approval timed out in the
previous turn and was not retried; on the next check the tools were
present again (env check: 0 of 12 missing) and `mtools` then installed
cleanly, so Phase 3 proceeded. The timeout is recorded, not hidden.

Honest limits found in Phase 3 (not hidden):
- **FAT deleted files lose their first character** (`_ote.txt` for
  `note.txt`) — 0xE5. Shown as found, never guessed; the UI tooltip
  explains it.
- **NTFS deleted-file recovery is NOT yet tested.** Deleting an NTFS
  file needs a mount or FUSE, and this VM has neither (no loop module,
  no /dev/fuse). NTFS in Phase 3 covers identification, live listing
  and live `icat` recovery only. Deleted-NTFS testing moves to Phase 5
  on a real Mint machine.
- **exFAT deleted recovery is NOT yet tested** either — identification
  only in Phase 3 (no userspace tool here populates an exFAT image
  without mounting). It is covered by the same Phase 5 fixture work.

### Phase 4 — Deep scanning and file carving
**✅ Complete 2026-12-08. Exit gate passed.**

What was actually done and verified:
- Backup taken first: `~/workspace/backups/ldr-phase3-2026-12-08.tar.gz`.
- Rust carver (`scanner/src/signatures.rs`, `scanner/src/carver.rs`,
  `scanner/src/main.rs`, `carve` subcommand): sector-by-sector scan in
  1 MiB chunks with a 64-byte overlap so signatures split across a
  chunk boundary are still found; size by header field (WAV/AVI/BMP/7z),
  footer search (JPEG/GIF/PDF), structure walk (PNG chunks, MP4 boxes,
  ZIP EOCD + central-directory classification into zip/docx/xlsx/pptx,
  TIFF IFD strip extents, MP3 frame walk), or a 64 MiB cap (FLAC/MKV/
  RAR/DOC and TIFF fallback) cut at the next *strong* signature.
  Streams NDJSON: progress (rate + ETA), checkpoints every 1 MiB,
  file lines, done. Reads the source only.
- False-positive guards, each found by testing, not assumed: JPEG
  requires a valid marker byte after SOI; WAV/AVI require WAVE/AVI at
  offset 8; BMP requires zero reserved bytes and a sane data offset;
  MP3 requires three consecutive valid frames; cap termination ignores
  2-byte magics (BMP/MP3 sync occur by chance ~once per 64 KiB of
  random data); the ZIP classifier reads only up to the end of the
  central directory (it first misread the *next* file's names and
  called a plain ZIP a DOCX).
- Python client (`app/core/deepscan.py`): spawns the scanner, parses
  NDJSON, pause = terminate at the last checkpoint, resume = restart
  there, checkpoints persisted to the session row, duplicates
  suppressed by the store's UNIQUE + INSERT OR IGNORE, carved files
  recovered through SafeReader and hash-verified.
- Real Deep Scan page (`app/ui/deepscan_page.py`): partition/image
  picker, file-type checkboxes, progress + throughput + ETA, Pause/
  Resume, results table, validated recovery + written report.
- Test image (`tests/fixtures/build_deep_scan_image.py`): 15 real,
  well-formed files at known offsets in random filler, one JPEG
  straddling the 1 MiB chunk edge, a RAR capped at the next signature.
- **Measured recall: 15/15 files found at exact offsets and sizes**
  (PNG, JPEG ×2, GIF, BMP, WAV, MP3, PDF, ZIP, DOCX, MP4, TIFF, 7z,
  RAR, TXT). **14/15 recovered byte-for-byte (SHA-256)** — the RAR is
  cap-sized by design, so its span includes filler up to the next
  signature and its hash cannot match; it is flagged low-confidence
  with the size marked as an estimate. Pause/resume test on a 129 MiB
  image: same session holds exactly 15 unique files after pause +
  resume. Headless end-to-end UI test: Deep Scan page finds all 15.
- Tests: `pytest` **49 passed, 4 skipped**; `cargo test` **8 passed**;
  headless launch + full UI flow verified.
- Two real bugs found by tests and fixed: (1) the session store was
  not thread-safe — the scanner's reader thread crashed writing found
  files (now `check_same_thread=False` + a lock on every method);
  (2) the Deep Scan page touched widgets from the reader thread,
  which deadlocked Qt once (the suite hung for 4+ minutes with no CPU
  use) — callbacks now only enqueue events and a QTimer drains them on
  the GUI thread. A text run also had to be closed when the scanner
  jumps past a found file, or it merged with the next file; and the
  TXT fixture now pins both ends with NUL bytes, since a run otherwise
  bleeds into adjacent printable filler (observed: 686 vs 685 bytes).

Environment note: the VM was replaced again at the start of Phase 4
and the runtime's own package restore (`apt-get update`, PID 853) sat
stuck for 10+ minutes with zero CPU. The tools were restored instead
from the surviving local apt cache (`dpkg -i /var/cache/apt/archives/
*.deb`: sleuthkit, testdisk, smartmontools, ntfs-3g, mtools, ddrescue,
libegl1, …) — the replay's own script says the cache survives reboots
and it skips already-installed packages, so this duplicates nothing.
If the replay later finishes, it should find everything already in
place. `install-deps.sh` still needs re-running after a replacement
when the cache does not cover a package (Qt libs beyond libegl1 were
not in the cache this time).

Honest limits found in Phase 4 (not hidden):
- **Cap-sized formats (FLAC, MKV, RAR, old DOC, TIFF fallback) are
  estimates.** The recovered file includes everything up to the next
  strong signature or the 64 MiB cap, so it can contain trailing junk.
  The UI says so (low confidence + "size is an estimate").
- **PhotoRec comparison was not completed.** PhotoRec 7.1's batch
  mode (`/cmd ... partition_none,options,mode_ext2,search`) drops to
  its interactive partition screen in this VM and recovers nothing
  without a TTY, in two attempts. The carver's own recall is measured
  precisely above; the PhotoRec comparison moves to manual testing on
  a real Mint machine.
- **TXT carving finds printable runs, not files.** A run's end is the
  first non-printable byte, so a TXT next to other printable data can
  merge with it; low confidence by design.
- Resume works within a session and across restarts (checkpoint in the
  session row), but the page does not yet offer "resume this session"
  from the History page — that is Phase 7/8 work.

### Phase 5 — NTFS, FAT32 and exFAT recovery improvements
**✅ Complete 2026-12-08. Exit gate passed.**

What was actually done and verified:
- Backup taken first: `~/workspace/backups/ldr-phase4-2026-12-08.tar.gz`.
- `ldr-scanner` version bumped 0.1.0 → 0.2.0 (the Phase 4 carver was
  already in the binary; the version string was stale).
- **NTFS deleted files** (`app/core/quickscan.py`): a deleted NTFS
  file shows up twice in `fls` — a stale directory line (`r/-`,
  size 0, zero timestamps) and an `$OrphanFiles` line (real size,
  real inode). The parser now keeps `$OrphanFiles/<real-name>` (it
  used to skip anything starting with `$`), treats `type2 == "-"` as
  deleted, skips empty `OrphanFile-<n>` records, and
  `_merge_ntfs_orphans` merges the two lines into one file with the
  original path and the orphan's metadata. Deletion was simulated by
  clearing the MFT record's in-use flag (bit 0x0001 at offset 22) —
  the exact on-disk state a real deletion leaves for the MFT record;
  a real Windows deletion also removes the directory index entry, so
  the production case is orphan-only, which the merge handles too.
  **Measured:** resident (250 B) and non-resident (200 KiB) deleted
  files recovered byte-for-byte, SHA-256 verified. A 25 MiB file was
  forced fragmented (B and D holes + a 25 MiB TARGET that must span
  them; fragmentation verified via `istat` — the run-list numbers are
  cluster numbers, count × cluster size == file size, which took one
  correction to establish) and recovered byte-for-byte via `icat`
  following the MFT data runs.
- **FAT32 deleted files** (`app/core/fat.py`): `icat` reads a deleted
  FAT file contiguously and trusts the byte count — but deletion zeroes
  the FAT chain, so a fragmented deleted file silently returns another
  file's bytes, and a reused first cluster returns another file's data
  entirely (both observed in experiments). The own reader parses the
  BPB, reads the FAT, finds the deleted 8.3 entry (first character
  wild-carded, matched by name **and** size — two deleted files can
  share a name pattern), and reads only clusters whose FAT entry is
  still 0, stopping at the first allocated cluster. **Measured:** a
  hand-crafted fragmented deleted file (clusters 3, 4, 8; B live on
  5, 6) returns 1024/1536 bytes as "partially recoverable" with no
  B bytes; a file whose first cluster was reused fails with nothing
  written and a clear note; a normal contiguous deleted file still
  recovers byte-for-byte.
- **exFAT deleted files** (`app/core/exfat_scan.py` + a minimal exFAT
  writer, `tests/fixtures/build_exfat_image.py`): TSK lists deleted
  exFAT files but `icat` reads them contiguously, ignoring the FAT
  chain — a deleted fragmented file came back at full size with a
  neighbouring file's data in the middle (proven with distinct
  per-chunk patterns). The own reader parses the boot sector (fields
  are shifted by the 53-byte MustBeZero area — the first builder
  version used wrong offsets), follows the FAT chain when NoFatChain
  is clear, and checks every cluster against the allocation bitmap
  before reading it. **Measured:** deleted contiguous and deleted
  fragmented files recovered byte-for-byte; a file whose first cluster
  was reused fails with nothing written. Live fragmented exFAT files
  still recover through `icat` (TSK follows the chain for live files).
- `recover_file` dispatches deleted FAT/exFAT files to the own
  readers; live files and all other filesystems keep the `icat` path.
- Tests: new `tests/test_phase5.py` (11 tests) plus fixture builders
  (`build_ntfs_image` with `deleted`, `build_ntfs_fragmented_image`,
  `build_fragmented_fat32_image`, `build_exfat_image` with
  `files_after_deleted`); full suite `pytest` **60 passed, 4 skipped**,
  `cargo test` **8 passed**; headless launch verified.
- Two real bugs found by the tests and fixed: (1) the exFAT fixture
  builder allocated later files into an earlier deleted file's clusters
  (the bitmap says they are free, but the builder must reserve them —
  now tracked, with an explicit `clusters` override for the deliberate
  reuse case); (2) two deleted FAT files can share a name pattern
  (`_.bin` vs `_.BIN`, first character lost), so the FAT reader now
  matches by name **and** size.

Environment note: `/tmp` in this VM is a 512 MB tmpfs and it filled
up during Phase 5 (old pytest dirs + experiment images) — `mkfs.vfat`
then failed with "failed whilst writing reserved sector". Cleaned up
and the FAT fixture now uses a 64 MiB image with 512-byte clusters
(~129k clusters, above FAT32's 65,525 minimum) instead of a 512 MiB
image. Test images must stay small; the NTFS fragmented fixture is
the biggest at ~65 MB of real data.

Honest limits found in Phase 5 (not hidden):
- **A fragmented deleted FAT file beyond the first free run is
  unknowable from the FAT alone.** Deletion zeroes the chain, so if
  the contiguous free run contains other deleted data, the reader
  cannot prove those clusters belonged to the file. The recovery note
  says the file is assumed contiguous and fragmentation cannot be
  ruled out; the reader stops at the first allocated cluster, so it
  never returns a *live* file's bytes, but a free cluster's stale
  contents could still be wrong. This is a FAT limitation, not a bug
  to hide.
- **FAT long filenames are not reconstructed** — matching is by 8.3
  name with the first character wild-carded, and the reader searches
  the root directory plus one level of live subdirectories.
- **NTFS alternate data streams are not recovered** (out of scope).
- **exFAT subdirectory fixtures are not built yet** — the reader
  recurses into live subdirectories, but only root-directory files
  are tested.
- The NTFS "deletion" is a simulated MFT-flag clear, not a real
  Windows delete (which also removes the index entry and clears
  `$Bitmap` bits — the fragmented fixture clears bitmap bits too).
  The orphan-only production case is handled, but a real deleted
  NTFS volume on a Mint machine remains the final proof.

### Phase 6 — ext4 recovery and partition analysis
**✅ Complete 2026-12-08. Exit gate passed.**

What was actually done and verified:
- Backup taken first: `~/workspace/backups/ldr-phase5-2026-12-08.tar.gz`.
- **ext4 deleted files** (`app/core/ext4_scan.py`): the own reader
  parses the superblock, group descriptors, inode table and extent
  trees (depth 0 + one index level) directly. Discovery combines
  three sources `fls` does not fully cover: (1) directory-slack scan
  — deleted entries survive under the previous entry's rec_len until
  overwritten (verified: a new file's entry overwrote an older
  deleted entry in the slack); (2) inode-table scan — finds files
  whose directory entry is gone entirely (name reported as
  `<inode N>`); (3) jbd2 journal scan — parses the journal superblock,
  descriptor tags and data blocks, and recovers intact pre-delete
  inode copies and directory entries. Recovery checks every data
  block against the block bitmap and stops at the first allocated
  block; an inode reused by a live file is refused, never read.
  **Measured:** debugfs-deleted files recover byte-for-byte;
  kernel-deleted files (extent tree zeroed by hand, blocks freed —
  the exact on-disk state a real delete leaves) recover byte-for-byte
  from a hand-crafted journal transaction; a file whose blocks were
  marked allocated stops instead of returning another file's data;
  a file whose inode was reused is not listed at all; a file whose
  directory entry was wiped is found by inode scan and recovers
  byte-for-byte. A zeroed inode with no journal copy is listed and
  fails with a clear note, never an empty file.
- **Partitions** (`app/core/partitions.py`): own MBR parser and GPT
  parser (header + entries CRC checks, backup-GPT fallback when the
  primary header is corrupt), `mmls` cross-check, and a sector-by-
  sector signature scan (ext4 magic, FAT, NTFS, exFAT) that sizes
  each candidate from the filesystem's own metadata. Dedup drops
  backup boot sectors / backup superblocks (earliest start wins, plus
  the NTFS backup boot sector at the first sector *after* the volume).
  **Measured:** hand-written GPT and MBR disks (no partitioning tool
  is installed in this VM) parse identically to `mmls`; backup GPT
  is used when the primary header is zeroed; after wiping both tables
  the signature scan finds exactly the 2 real partitions on each
  disk, with correct starts and sizes, and no false positives.
- Real Partition Recovery page (`app/ui/partitions_page.py`): disk/
  image picker, current-table display with mmls agreement, worker-
  thread signature scan with progress, results table, exportable
  text report. Read-only — no partition-table writing exists in
  Phase 6.
- Tests: new `tests/test_phase6.py` (15 tests) plus fixture builders
  (`tests/fixtures/build_disk_image.py` for hand-written GPT/MBR,
  `tests/fixtures/build_ext4_image.py` for kernel-delete simulation
  and journal crafting); full suite `pytest` **76 passed, 4 skipped**,
  `cargo test` **8 passed**; headless launch + Partition page flow
  verified.
- Two real bugs found by the tests and fixed: (1) the ext4
  superblock's journal-inode field is at offset 224, not 208 (208
  is the journal UUID) — the reader and the fixture both read the
  UUID's first bytes as an inode number; (2) the signature-scan dedup
  missed the NTFS backup boot sector because it sits one sector
  *after* the volume, not inside it.

Environment note: `/tmp` filled up again during Phase 6 (pytest
keeps the last 3 runs' tmp dirs; the suite now creates ~300 MB of
test images). The fix is to run pytest with `TMPDIR` pointing at a
directory on the home disk (created at
`~/workspace/linux-data-recovery-professional/.pytest-tmp`) — the
directory must exist, or Python silently falls back to `/tmp`.
The 512 MB tmpfs limit is a VM constraint, not a product issue, and
is recorded here so it is not re-discovered.

Honest limits found in Phase 6 (not hidden):
- **htree (indexed) directories are not parsed.** A directory with
  the EXT4_INDEX_FL flag is logged and skipped; most small
  directories are linear, but a large directory on a real system
  will use htree. This is the biggest remaining ext4 gap.
- **Journal checksums are not verified** (the crafted fixture
  journal has none); a corrupt journal block is skipped, never
  trusted blindly. A real kernel journal carries CRC32C checksums
  that this reader ignores.
- Only the transaction range from the journal superblock's
  start/sequence is scanned; once the journal wraps, older
  transactions are gone for good — journal recovery only works for
  recently deleted files.
- Extent trees deeper than one index level are capped (depth 5);
  a very large, heavily fragmented file could exceed this.
- The NTFS backup-boot-sector dedup assumes two adjacent,
  identical-size NTFS partitions do not exist; if they did, the
  second would be dropped as a backup. A corner case, recorded.

### Phase 7 — Preview, filters and recovery management
**✅ Complete 2026-12-08. Exit gate passed.**

What was actually done and verified:
- Backup taken first: `~/workspace/backups/ldr-phase6-2026-12-08.tar.gz`.
- **Preview** (`app/core/preview.py`): bounded, read-only, never
  executes. Text (UTF-8, including Bengali), images (PNG/JPEG/GIF/
  BMP/TIFF header dimensions; the UI renders the thumbnail from the
  preview bytes with QImage), DOCX (plain text from
  `word/document.xml`), PDF (best-effort text from FlateDecode
  streams), and a hex dump for anything else binary. Deleted files
  are read through the same own readers as recovery, so a preview
  cannot show another file's data: a reused first cluster/block
  reports "cannot preview" instead. Carved files are read by byte
  offset. **Measured:** a deleted text file's preview shows its
  content including Bengali; a deleted 1×1 PNG/JPEG preview reports
  1×1 dimensions and QImage renders the PNG bytes; DOCX paragraphs
  and FlateDecode PDF text extract correctly; a random binary file
  previews as hex; a deleted file whose first block was reused
  refuses to preview.
- **Filters** (`app/core/filters.py`): type group (Images/Documents/
  Audio/Video/Archives/Text/Other), name search, size range, date
  range, status, deleted/live — pure functions shared by UI and
  tests. Files with no recorded size/date are hidden by a size/date
  filter and the count says so; they are never silently dropped by a
  filter that does not apply to them. Sorting by name/size/date/
  status; files without a size/date sort last on that key.
- **`fls` mtime is now parsed and stored**: `FoundFile.mtime` (Unix
  timestamp, local time) from `fls -l`, persisted in the session
  store (with an `ALTER TABLE` migration for existing databases).
  It is the date filter's source; the own FAT/exFAT/ext4 readers
  and the carver do not report mtime yet, so their files have none.
- **Recovery Results page** (`app/ui/results_page.py`): session
  picker (most recent first), live filters, results table with
  checkbox/size/date/status/type, a preview pane (image thumbnail
  or text), select all/none, and Recover selected to a validated
  destination (refuses recovery onto the source device). Refreshes
  when navigated to. The last remaining placeholder is Disk Imaging.
- Tests: new `tests/test_phase7.py` (15 tests); full suite `pytest`
  **92 passed, 4 skipped**, `cargo test` **8 passed**; headless
  launch + headless Results-page flow verified (filter to Images
  shows 1 of 2; selecting a text file shows its content).

Two real bugs found by the tests and fixed:
1. The preview readers returned whole blocks/clusters, including
   slack past the end of the file — zeros in the slack made a text
   file look binary. All three readers (FAT/exFAT/ext4) now trim to
   the file's real size.
2. My hand-written test JPEG had no SOF0 segment (the carver
   fixture's JPEG has none either — SOI + APP0 + zeros + EOI), so no
   dimensions could be read from it. The test now builds a minimal
   JPEG with a real SOF0; the carver fixture was left alone.

Honest limits found in Phase 7 (not hidden):
- PDF text extraction is best-effort: encrypted PDFs, PDFs with
  custom encodings, and PDFs whose text is in images return no text
  (the preview says so rather than showing wrong text).
- DOCX preview extracts plain text only; tables/images/formatting
  are not shown.
- The carver fixture's JPEG has no SOF0, so a carved JPEG's preview
  shows its format but no dimensions (a real camera JPEG has SOF0
  and will show dimensions).
- The full test suite now takes ~2 minutes (each Phase 7 preview
  test builds a 64 MB ext4 image); this is a test-time cost, not a
  product issue.

### Phase 8 — Disk imaging, SMART monitoring and advanced tools
**✅ Complete 2026-12-08. Exit gate passed.**

What was actually done and verified:
- Backup taken first: `~/workspace/backups/ldr-phase7-2026-12-08.tar.gz`.
- **Disk imaging** (`app/core/imaging.py`): the built-in imager reads
  the source read-only in 1 MiB chunks through SafeReader; a chunk
  that fails is retried sector by sector (512 B), good sectors are
  kept, bad sectors become zeros and are recorded in the bad-sector
  map; the image is always the full source size, so offsets match.
  SHA-256 is computed while writing. `create_image_ddrescue` runs
  GNU ddrescue (best for damaged media — it retries bad areas and
  writes a `.map` file, which the app parses for the bad-sector
  report). `verify_image` compares source and image chunk by chunk;
  a source sector that cannot be read is verified when the image
  holds zeros there (sector-granular, so one bad sector does not
  fail the whole 1 MiB chunk). The destination must not be on the
  source device and must not already exist.
- **Disk Imaging page** (`app/ui/imaging_page.py`): source picker,
  destination picker, method choice (built-in vs ddrescue), progress
  with bytes/rate, cancel, bad-sector table, SHA-256, verify button,
  and the note that the image can now be scanned in Quick/Deep Scan.
  The last placeholder is gone — every nav section is a real page.
- **SMART details** (`app/core/devices.py`, `app/ui/details_dialogs.py`):
  the full attribute table is now parsed (ATA attributes with value/
  worst/threshold/raw, plus NVMe health-log values) and shown in a
  dialog from the Devices page, with a warning when a pre-failure
  attribute is at/below its threshold.
- **Filesystem metadata** (`app/core/fsinfo.py`): read-only view of
  the superblock / boot sector / BPB — ext block/inode counts and
  free counts, FAT geometry, exFAT layout, NTFS MFT location — from
  the Devices page ("Filesystem details…").
- **Hex viewer** (`app/ui/hex_viewer.py`): the first 64 KiB of a
  selected file as hex + ASCII, paged 512 B at a time, from the
  Results page. Read-only; nothing executes or writes.
- **Duplicate detection** (`app/core/duplicates.py`): identical files
  (same size + SHA-256, chunked hashing) inside a folder, usually
  the recovery destination, from the Results page; reports the groups
  and how much space keeping one copy each would free.
- **Session history** (`app/ui/main_window.py`): the History page is
  now a table (session, scan type, source, status, files found) with
  "Open in Recovery Results" and "Delete session" (deletes the
  session and its found-file list, never recovered files).
- Tests: new `tests/test_phase8.py` (24 tests); full suite `pytest`
  **116 passed, 4 skipped**, `cargo test` **8 passed**; headless
  launch + headless history open/delete + SMART dialog verified.

Two real bugs found by the tests and fixed:
1. **The ext journal flag is a COMPAT feature, not incompat.**
   `filesystems.py` read the journal from incompat 0x0004 — that bit
   is RECOVER (set only on a dirty volume), so a clean ext3 was
   labelled ext2. Fixed in `filesystems.py` (compat offset 92) and
   in `fsinfo.py`; the old test fixture encoded the wrong assumption
   and was corrected too. A regression test turns an ext4 image into
   an ext3 by clearing the extents bit and asserts the ext3 label.
2. **Image verification was chunk-granular.** One bad sector made the
   whole 1 MiB chunk "unreadable", so a correct image failed
   verification. `verify_image` now retries sector by sector inside
   a failed chunk.

Honest limits found in Phase 8 (not hidden):
- The built-in imager zero-fills bad sectors; the data in them is
  gone — ddrescue's retries are the better tool for a failing drive,
  and a physically failing drive should go to professional recovery
  rather than repeated scans.
- The hex viewer shows the first 64 KiB of a file only; arbitrary
  offsets into a found file are not yet supported.
- SMART on virtual/loop devices in this VM reports "unknown" — the
  dialog shows that honestly instead of inventing values.

### Phase 9 — Performance optimization and security testing
**✅ Complete 2026-12-08. Exit gate passed.**

What was actually done and verified:
- Backup taken first: `~/workspace/backups/ldr-phase8-2026-12-08.tar.gz`.
- **Performance budget, measured** (`tests/test_phase9_perf.py`):
  the work runs in a subprocess and its peak RSS is sampled from
  `/proc/<pid>/status` (VmHWM), so the numbers are the work's own
  memory, not pytest's. On this (shared, loaded) dev VM:
  - Deep scan of 256 MiB random data with 10 embedded PNGs:
    **5.9 s (43 MB/s), peak RSS 3.3 MiB** for the Rust carver;
    the Python client finishes the same scan in 5.5 s and finds
    all 10 PNGs at the right offsets.
  - Imaging 256 MiB: **2.2 s (118 MB/s), peak RSS 20.4 MiB**.
  - Quick scan of an ext4 image with 200 files (50 deleted):
    **0.32 s**.
  - Session store with 10,000 found files: insert **0.09 s**,
    list **0.06 s**, database 1,008 KiB.
  - All well inside the 4 GiB / i3 budget; the app's own peak RSS
    stays under 512 MiB by a wide margin.
- **Carver speedup (the real find of this phase).** The first
  measurement was 256 MiB in **40 s (6.3 MB/s)** — even for all-zero
  data. Cause: `identify_at` compared all 24 file signatures at
  every byte position. Fixed in `scanner/src/signatures.rs`: the
  identifier now dispatches on the first byte (one match instead of
  24 comparisons), with the check order inside each arm following
  the FORMATS table so priorities are unchanged. Release
  `opt-level` raised 2 → 3. Result: 40.4 s → **5.6 s** on the same
  image. A new Rust test asserts the dispatch agrees with the
  original table scan for every format's magic and for a spread of
  non-matching first bytes.
- **Interruption / resume** (`tests/test_phase9_safety.py`):
  - The scanner process is SIGKILLed mid-carve (as a crash would),
    then a new client resumes from the persisted checkpoint into
    the same session: the union of files equals a full uninterrupted
    scan, and the session store holds exactly that set, deduplicated.
  - Imaging cancelled mid-way leaves a partial image whose size is
    exactly the bytes written, and the result reports incomplete.
  - Quick scan with a pre-set cancel event returns immediately
    with no results.
- **Safety suite** (`tests/test_phase9_safety.py`):
  - The source image is **byte-identical (SHA-256 + mtime)** after
    a full cycle: quick scan, recovery of the found files, preview
    of each, and a deep scan.
  - SafeReader's fd is read-only: `os.write` on it raises.
  - Recovering into the source image's own folder is refused;
    a sibling folder is accepted.
  - A found file whose path contains `..` is refused (this caught a
    real bug — see below); recovering the same file twice is
    refused (no silent overwrite).
  - Previewing a shell/Python script that would create a marker
    file if executed shows it as text and the marker never appears.
  - A code scan of `app/` finds no `sudo`, `pkexec`, `socket`,
    `urllib`, `requests`, `http.client`, `shell=True`, `os.system`,
    or bare `eval(`/`exec(` (Qt's `dialog.exec()` is excluded by a
    lookbehind — it is a method call, not the builtin).
- **Parser fuzzing** (`tests/test_phase9_fuzz.py`): 20 random-input
  cases for the header parsers, 30+ malformed `fls` lines, 12 seeded
  mutations each of real FAT32 / exFAT / ext4 / partition images
  (bit flips, random bytes, truncation), plus the carver on 8 MiB of
  random data and on a mutated fixture image. Contract: header
  classifiers never raise; volume parsers raise only their own typed
  error; extractors return None/False; the carver exits 0 with valid
  NDJSON on any input. **No crashes, no hangs, no unexpected
  exceptions.**
- Tests: new `tests/test_phase9_perf.py` (5 tests),
  `tests/test_phase9_safety.py` (9 tests),
  `tests/test_phase9_fuzz.py` (28 tests); full suite `pytest`
  **158 passed, 4 skipped**, `cargo test` **9 passed**.

One real bug found by the tests and fixed:
- **`_safe_dest_path` silently stripped `..` instead of rejecting
  it.** A found path such as `/../escape.txt` was rewritten to
  `escape.txt` inside the destination — safe in outcome, but the
  docstring promised rejection and a corrupt entry should be loud,
  not silently renamed. It now raises `QuickScanError`.

Honest limits found in Phase 9 (not hidden):
- The performance numbers are from this dev VM (4 vCPU, 8 GiB,
  shared and loaded); a 6th-gen i3 with 4 GiB and a spinning disk
  will be slower on throughput, but the memory bounds (carver
  ~3 MiB, app ~20 MiB for imaging) are what the budget depends on,
  and those do not depend on CPU speed.
- Fuzzing covers the parsers and the carver, not `fls`/`icat`/
  `ddrescue` themselves (external tools with their own test suites).
- `pkexec` per-operation privilege escalation is still a Phase 10
  packaging item: the app itself never calls sudo, but raw-device
  access on a real Mint system may need it.

### Phase 10 — Packaging, documentation and final release
**✅ Complete 2026-12-08. v0.1.0 released. Exit gate passed.**

What was actually done and verified:
- Backup taken first: `~/workspace/backups/ldr-phase9-2026-12-08.tar.gz`.
- **The .deb** (`packaging/build-deb.sh` →
  `linux-data-recovery-professional_0.1.0_amd64.deb`, 24 MB):
  installs the app under `/usr/lib/linux-data-recovery-professional`,
  the launcher `/usr/bin/linux-data-recovery`, a desktop file, icons
  (16–256 px), and docs (README, USER_MANUAL, changelog, copyright).
  External tools are declared as dependencies, not bundled.
- **The key packaging finding: Ubuntu 24.04 / Mint 22 ship no
  `python3-pyside6` apt package** (PySide6 is pip-only there; only
  PySide2/Qt5 is packaged). The .deb therefore vendors a trimmed
  PySide6 (`packaging/vendor-pyside6.sh`): only QtCore/QtGui/
  QtWidgets and the Qt libraries they link — **83 MB instead of the
  full 666 MB wheel** (no WebEngine, QML, translations). The system
  libraries the vendored Qt needs (libGL, libEGL, fontconfig, xcb
  libs, …) are declared as dependencies; they were verified against
  `ldd` output and the Ubuntu package lists.
- **Install test (this VM, Ubuntu 24.04 = Mint 22's base):**
  `apt install ./...deb` succeeded with no missing dependencies.
  The installed app was then run headless (offscreen) **and** under
  Xvfb with the real xcb platform plugin, and its environment check
  reports the scanner at
  `/usr/lib/linux-data-recovery-professional/ldr-scanner` (v0.2.0)
  and **zero missing tools**. The xcb plugin was verified to load
  only after the xcb system libraries were installed — this VM is
  headless and had none of them.
- **The AppImage** (`packaging/build-appimage.sh` →
  `Linux-Data-Recovery-Professional-0.1.0-x86_64.AppImage`, 30 MB):
  the same tree as the .deb, built with appimagetool. It extracts
  cleanly and its AppRun opens the app headless. Direct execution
  needs FUSE, which this VM lacks, so the run was verified from the
  extracted tree instead. The AppImage does **not** bundle the
  external tools — they must be installed on the host (the Dashboard
  shows which are missing); on Debian/Ubuntu/Mint one `apt install`
  line provides them (documented in the script header and manual).
- **Icon:** hand-drawn SVG (hard drive + magnifying glass),
  rasterised to 16–256 px PNGs with QtSvg.
- **USER_MANUAL.md:** full user guide — safety rules first, install,
  raw-disk permissions (`pkexec linux-data-recovery`, with the
  program never escalating on its own), all ten sections, honest
  limits, troubleshooting, uninstall.
- **Permission guidance in the app:** a PermissionError opening a
  source now tells the user to run with `pkexec` or scan an image
  instead (`app/core/safe_reader.py`); `scanner_binary_path()` also
  looks next to the app package, which is what makes the AppImage
  layout work.
- **Stale wording fixed:** the Dashboard still said "Phase 1
  foundation" and About said "No scanning or recovery yet" — both
  now describe v0.1.0.
- Tests: new `tests/test_phase10.py` (7 tests: .deb contents and
  control fields, desktop file, icon PNGs, trimmed vendor tree,
  installed-layout scanner lookup, pkexec guidance, AppImage
  extract + run); full suite `pytest` **165 passed, 4 skipped**,
  `cargo test` **9 passed**.
- **GitHub:** public repo
  [chir-source/linux-data-recovery-professional](https://github.com/chir-source/linux-data-recovery-professional),
  created by Sathi on 2026-12-08 (renamed from the double-hyphen
  `linux-data--recovery-professional` before the push). v0.1.0 pushed
  as commit `d99cf344` (80 files, MIT licence, Sathi Patra). The
  connector cannot create repos (403), so repo creation and the
  rename were done by Sathi on GitHub; the code push used the
  connector's snapshot push. Icons are rendered at build time
  (`packaging/render-icons.sh`) so the repo stays text-only.

Honest limits found in Phase 10 (not hidden):
- The install test ran on Ubuntu 24.04, which is Mint 22's base —
  not on a real Linux Mint 22 desktop. The .deb should install the
  same way there, but the Cinnamon menu entry and the first run on
  real Mint hardware have not been seen.
- The AppImage was verified by extraction + running the extracted
  AppRun, not by executing the AppImage file itself (no FUSE in
  this VM).
- The AppImage needs the external tools installed on the host; it
  is a second-class citizen next to the .deb for that reason.
- Per-operation pkexec (elevating only the privileged read, not the
  whole app) was approved in the architecture but is not in v0.1.0:
  raw-disk access means running the whole app with `pkexec`, chosen
  explicitly by the user. That is the next hardening item, not a
  silent behaviour.

## v0.1.1 — 2026-12-16 release

Fixes from the first real Mint install of v0.1.0 (2026-12-11/12):
scanner source length via seek-to-end instead of `metadata().len()`
(0 for block devices — Deep Scan of a real partition read nothing),
and pkexec DISPLAY/XAUTHORITY restoration in the .deb launcher,
AppImage AppRun and portable launcher. Portable tarball added.
Verified 2026-12-16: `cargo test` 11 passed; Python suite 166 passed,
4 skipped (device-integration environment skips); pip-audit clean
after pytest 8.3.4 → 9.0.3; synthetic-image carve finds planted
files; .deb/AppImage/portable built and smoke-checked. Honest limit:
the fixed real-partition Deep Scan is **not yet re-confirmed on
Sathi's Mint PC**; per-operation pkexec remains unbuilt.

## v0.1.2 — 2026-12-16 release

Fixes from Sathi's first real-partition Deep Scan with v0.1.1
(2026-12-16): scan frozen at 41.0 MiB of 279.4 GiB for ~30 minutes
and the whole UI hung (Pause unclickable). Root causes reproduced
on synthetic images (dense false ZIP headers: 87 candidates in
15 s; dense PDF: 36 in 15 s; FLAC control completed): every
candidate re-ran an up-to-512 MiB forward footer/EOCD search over
the same bytes, and the GUI drained an unbounded queue while
rebuilding the results table per found file. Fixes: memoised
forward searches in the Rust carver, candidate header validation
(ZIP/PDF/PNG/FLAC/OLE2/EBML/GIF), bounded PNG/MP4 structure walks,
faster needle search, scanner progress heartbeat; bounded/
coalescing GUI drain, incremental table append with set dedupe,
batched session-store writes (100 files/1 s, checkpoints every
8 MiB + on pause/done), decimal-percent + elapsed progress with
1 s heartbeat. Stall images now complete in ~1-4 s. Honest
limits: a full 279 GiB Deep Scan still takes ~2 hours at HDD
speed; complete real-partition scan still unconfirmed on Mint;
per-operation pkexec remains unbuilt.

## Decisions — approved 2026-12-07

Sathi approved all recommendations ("Everything as you recommend,
license MIT"):

1. **Core language: Rust** (separate `ldr-scanner` binary, NDJSON to Python).
2. **Parser strategy: hybrid** (Sleuth Kit / PhotoRec / ntfs-3g + own Rust parsers).
3. **Packaging order: .deb first, AppImage second.**
4. **Privilege model: pkexec per privileged operation**, exact command
   shown first, never silent sudo.
5. **Dev environment: Python venv + pinned pip deps.**
6. **Licence: MIT** for our own code (external tools keep their licences).
7. **Still to confirm:** final acceptance testing on your Linux Mint 22 PC
   (this VM is Ubuntu 24.04 — close, but not Mint), and that test images /
   loop devices — never your real system disk — are acceptable for all testing.

## Known limitations (to be kept honest throughout)

- SSD TRIM can make deleted files unrecoverable even when metadata
  survives. The app will detect and warn; it will not promise otherwise.
- Overwritten sectors, heavy fragmentation and physical damage limit or
  prevent recovery. Confidence indicators + a written report will say so
  per file.
- ext4 deleted inodes are often zeroed; ext4 recovery is genuinely more
  limited than FAT/NTFS. This will be measured, not assumed.
- Btrfs / XFS, RAID and encrypted volumes (LUKS/BitLocker) are out of
  scope for v1.
- No file is "recoverable" until bytes are read back and hash-verified
  on a test image.

## Backups

Before any major change (phase boundaries, parser rewrites, packaging),
take a dated backup of the project directory.

- `backups/phase1-complete-2026-12-07.tar.gz` (3.7 MB, sha256 `c5591723…1bd`) — Phase 1 complete state, taken 2026-12-07 before Phase 2. Excludes `.venv`, `__pycache__`, `.pytest_cache` and the runtime `sessions.db`; verified by listing the archive contents.
