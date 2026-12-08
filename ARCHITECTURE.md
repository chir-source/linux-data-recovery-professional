# Linux Data Recovery Professional — Architecture

**Status:** Draft for approval — Phase 0 / Phase 1 planning only. No recovery code written yet.
**Target:** Linux Mint 22+ (Ubuntu 24.04 base), Cinnamon, x86_64, offline-first.
**Date:** 2026-12-07
**Author:** Muse (assistant to Sathi)

## 1. Environment actually inspected (2026-12-07, this VM)

This VM is **not** Linux Mint. It is the closest available dev stand-in:

| Item | Found here | Target (Mint 22 PC) | Implication |
|---|---|---|---|
| OS | Ubuntu 24.04.5 LTS, kernel 7.0.0-44-generic, x86_64 | Linux Mint 22.x (Ubuntu 24.04 base) | Same package base, same glibc / Qt stack. Final acceptance test **must** be on real Mint 22, not this VM. |
| CPU | 4 vCPU | Intel Core i3 (6th-gen, 2 cores) | Design for 2 cores; test with CPU throttling. |
| RAM | 7.7 GiB (7.1 GiB used at check time) | 4 GiB | **Design budget is 4 GiB.** Never load a disk into RAM. Chunked reads, streaming results, bounded caches. Test under a 4 GiB limit. |
| Disk free | 129 GiB free in `/home/hatch` (150 GiB volume) | Unknown / smaller | Enough for test images (1–8 GiB loop images). Never test on a real system disk. |
| Python | 3.12.3, pip 24.0, `venv` module present, sqlite3 3.45.1 | Python 3.12 (Mint 22) | Good. Use a venv, pin deps. |
| PySide6 / PyQt6 | **Not installed** | Not installed by default | Installable: `pip download PySide6` reached PyPI in this VM (6.12.1 metadata fetched). Install in venv in Phase 1 and verify import + a blank window. System package `python3-pyside6.*` is the Mint-preferred route for the .deb — verify with `apt-cache` after `apt update`. |
| Rust | **Not installed** (`rustc`/`cargo` not found) | Not installed by default | Install via rustup (`https://sh.rustup.rs` reachable, HTTP 200). Rustup is the only sane route on Mint — apt's Rust is usually stale. This is a **build-time** dependency only; end users do not need Rust. |
| C/C++ | gcc/g++ 13.3.0, cmake 3.28.3, make 4.3 | Same toolchain family | Available as fallback / for C helpers. No clang installed. |
| FS tools present | `debugfs`, `dumpe2fs`, `blkid`, `lsblk`, `losetup`, `dd`, `file`, `udevadm` | Varies | ext2/3/4 inspection is available now. |
| FS tools missing | `smartctl`, `ntfs-3g`, `testdisk`/`photorec`, The Sleuth Kit (`fls`, `icat`, `mmls`), `ddrescue`, `xxd`/`hexdump`, `udisksctl` | Installable via apt | These are Phase 2–3 dependencies. `apt-cache policy` returned nothing here — apt lists are stale/empty in this VM; run `apt update` (with user approval) before trusting any apt result. |
| Internet | Available in this VM (PyPI, rustup reachable) | Target app must work **offline** | Internet is allowed for *building* (deps, toolchain). Runtime recovery must not need it. |

**Bottom line:** the toolchain is installable, nothing here blocks Phase 1, and no recovery claim can be made until the tools above are installed and tested on disposable images.

## 2. Design principles

1. **Safety before recovery.** Read-only source access is a design invariant, not a UI warning. Every read path goes through one `SafeReader` layer (see §4).
2. **Image first, scan second.** The recommended workflow is: create a read-only disk image (or work on a copy) → scan the image. Direct device scanning is supported but always warns on mounted / system devices.
3. **No fake results.** A file is only "recoverable" after bytes were actually read and verified. UI states are strictly: `metadata found` / `signature found` / `partially recoverable` / `successfully recovered` / `failed` — never a simulated scan or invented file list.
4. **Crash isolation.** The scanner runs as a separate process. If it crashes on a corrupt filesystem, the UI survives and the session can resume.
5. **Bounded memory.** Chunked reads (1–4 MiB), streaming results to SQLite, no in-memory file list for a whole disk. Target: < 800 MiB RSS during a deep scan on a 4 GiB machine.
6. **Modular, testable.** Filesystem parsers, carver, device layer, UI and session store are separate modules with separate tests. A parser can be replaced without touching the UI.
7. **Use proven tools where they exist; write our own only where they don't.** Re-implementing NTFS or ext4 from scratch in Phase 1 is how this project fails. See §5.

## 3. Technology decision (proposed — needs your approval)

| Layer | Proposed choice | Why | Alternative |
|---|---|---|---|
| UI + orchestration | **Python 3.12 + PySide6 6.x** | As specified. Qt Widgets (not QML) — lower RAM, better on i3/integrated graphics, easier dark/light theming with QSS. | PyQt6 — same code shape, different licence. PySide6 (LGPL) is friendlier for a .deb. |
| Performance core (scanner / carver) | **Rust, as a separate CLI binary `ldr-scanner`** | Memory safety without GC, fast byte scanning, good crates (`memmap2` is *not* used for whole-disk mapping — chunked `read` instead), single static-ish binary for packaging. | C++ — equally fast, but more memory-safety risk in parsers that handle hostile/corrupt input. C++ is the fallback if Rust proves unworkable on Mint. |
| Python ↔ Rust interface | **NDJSON over stdout + a control pipe, no FFI** | No PyO3 build complexity, no GIL issues, crash isolation, pause/resume/cancel are just process signals + a checkpoint file. Python spawns `ldr-scanner scan --source … --session …` and reads one JSON object per found file / progress event. | PyO3 extension — faster per-call, but a segfault in the parser kills the whole app and the build is fragile. Rejected for v1. |
| Session / metadata store | **SQLite (stdlib `sqlite3`), WAL mode** | Already present (3.45.1). One DB per session: scan checkpoints, found files, hashes, recovery log. Survives interruption; resume = reopen DB + last checkpoint. | — |
| Device enumeration | `lsblk --json`, `blkid`, `/sys/block/*`, `/proc/mounts`, `udev` | No new dependency, matches what Mint ships. SMART via `smartctl` (smartmontools) only when installed; UI shows "not available" otherwise. | udisks2 / D-Bus — nicer, but adds a daemon dependency and privilege surface. Defer to Phase 8. |
| Filesystem parsing | **Hybrid: proven external tools + own Rust parsers** (see §5) | Fastest route to *real* recovery, with our own parsers added where tools are unmaintained or insufficient. | Pure own parsers — honest but 3–4× the work and the highest bug risk. Pure external tools — fast but we inherit their limits and can't fix them. |
| Packaging | **.deb first, AppImage second** | Mint users expect a .deb + desktop launcher. AppImage is a stretch goal (PySide6 + Rust binary in one image is doable but large). | Flatpak — sandboxed access to block devices is painful. Not for v1. |
| Privileges | **No silent sudo. Ever.** Block-device reads need either root or the `disk` group. v1 model: app runs as the user; privileged operations (raw device open, SMART on some devices) go through a single explicit `pkexec` prompt per operation, with the exact command shown first. Image-file scanning needs no privileges at all. | Least privilege, auditable, matches the spec's safety rules. | Running the whole app as root — rejected: a bug then has root + write access to every disk. |

### Decisions awaiting your approval (do not proceed past Phase 1 without these)

1. **Rust core (separate binary, NDJSON) vs C++** — recommended: Rust.
2. **Hybrid parser strategy** (external tools + own Rust parsers) vs pure own parsers.
3. **.deb first, AppImage second.**
4. **pkexec-per-operation privilege model** (vs asking the user to add themselves to the `disk` group — also possible, but a persistent privilege change).
5. **Python venv for development** (isolated, reproducible) vs system packages only.

## 4. Module map

```
linux-data-recovery-professional/
├── app/                        # Python + PySide6 (UI + orchestration)
│   ├── main.py                 # entry point, single-instance guard
│   ├── ui/                     # Qt Widgets: Dashboard, Devices, Scans,
│   │                           #   Partition, Imaging, Results, History,
│   │                           #   Settings, About — dark/light QSS themes
│   ├── core/
│   │   ├── safe_reader.py      # THE safety layer: O_RDONLY opens only,
│   │   │                       #   mount check, source/destination guard
│   │   ├── devices.py          # lsblk/blkid/sysfs enumeration, SMART wrapper
│   │   ├── sessions.py         # SQLite session store, checkpoints, resume
│   │   ├── scanner_client.py   # spawns ldr-scanner, parses NDJSON, pause/resume
│   │   ├── recovery.py         # destination validation, copy with hash verify,
│   │   │                       #   report generation, duplicate detection
│   │   └── preview.py          # image/text/doc preview — never executes files
│   ├── scanner/                # Rust core (cargo workspace)
│   │   ├── src/
│   │   │   ├── main.rs         # CLI: scan / carve / identify / image
│   │   │   ├── reader.rs       # chunked read-only reader, 1–4 MiB chunks
│   │   │   ├── fat.rs exfat.rs ntfs.rs ext.rs   # metadata parsers (staged)
│   │   │   ├── carver.rs       # signature scan, headers/footers, validation
│   │   │   ├── signatures.rs   # file-signature table (JPG/PNG/MP4/PDF/DOCX/…)
│   │   │   └── partition.rs    # MBR/GPT scan, FS signature detection
│   │   └── Cargo.toml
│   ├── imaging/                # dd-style image creation (chunked, hashed, resumable)
│   └── tools/                  # wrappers for external tools (TSK, PhotoRec,
│                               #   debugfs, smartctl) — each validates its
│                               #   tool's presence, version and output
├── tests/
│   ├── fixtures/               # synthetic files (NOT real user data)
│   ├── images/                 # generated test disk images (built, never committed
│   │                           #   if large; build script + checksums instead)
│   └── test_*.py / scanner tests (cargo test)
├── packaging/
│   ├── debian/                 # .deb control, rules, desktop file, icon
│   ├── appimage/               # AppImage recipe (Phase 10)
│   └── install.sh / install-deps.sh / launch.sh
├── docs/
│   ├── USER_MANUAL.md
│   ├── LIMITATIONS.md          # TRIM, overwrite, fragmentation, physical damage
│   └── TESTING.md
├── ARCHITECTURE.md             # this file
├── DEVELOPMENT_STATUS.md       # phase log — updated at the end of every phase
├── README.md  LICENSE  CHANGELOG.md
└── .gitignore
```

### Data flow (one scan)

```
User picks device/image
  → SafeReader checks: mounted? system disk? source == destination?
  → Session created in SQLite (checkpoint = byte offset, 0)
  → Python spawns ldr-scanner (read-only fd) as a child process
  → Scanner streams NDJSON: {progress} / {file_found} / {checkpoint}
  → Python writes results to SQLite, updates UI (throttled, not per-file)
  → Pause = SIGSTOP + checkpoint flush; Resume = restart from checkpoint
  → User selects files → recovery.py copies to a *different* device,
    verifies SHA-256, writes a report, never touches the source
```

### Safety invariants (enforced in code, tested in Phase 9)

- Source opened `O_RDONLY` only, in one place (`SafeReader` / Rust `reader.rs`). No other module opens a device.
- Destination must be on a different block device (or a different image file) from the source; same-device recovery is refused, not just warned.
- No format / partition / repair / `fsck` command is ever issued automatically. Partition "reconstruction" in the UI means *showing* a reconstructed layout for the user to apply manually with their own tools — it never writes a partition table.
- No recovered file is ever executed. Preview renders images/text through Qt decoders only; documents are previewed as extracted text/metadata, not opened in their native app.
- No overwrite of an existing destination file without an explicit per-file confirmation.
- Interrupted scans leave the session DB consistent (WAL + checkpoint after every chunk batch); resume never re-scans from zero.

## 5. Existing open-source libraries and tools to use (investigated, not yet installed)

| Tool / library | What it gives us | Licence | Role in this project | Risk |
|---|---|---|---|---|
| **The Sleuth Kit** (`fls`, `icat`, `mmls`, `blkstat`) | Deleted-file metadata + content recovery for FAT/exFAT/NTFS/ext2-4, partition listing | IBM Public / CPL | Phase 3–6: quick-scan backend for NTFS/FAT/ext, wrapped and output-validated | Must be installed via apt; output parsing must be strict — a corrupt FS can produce garbage lines. |
| **TestDisk / PhotoRec** | Partition-table recovery, signature carving (400+ formats) | GPL-2.0 | Phase 4–5: reference implementation + fallback carver; compare our carver's recall against PhotoRec on the same test images | GPL — calling it as an external binary is fine; copying its code into our tree is not. |
| **ntfs-3g / libntfs-3g** | NTFS read access, MFT inspection (`ntfsinfo`, `ntfsls`) | GPL-2.0 / LGPL | Phase 5: NTFS metadata where TSK is thin | Same GPL-boundary rule as above. |
| **extundelete / ext4magic** | ext3/4 deleted-file recovery via journal | GPL-2.0 | Investigate only | Both are effectively unmaintained (extundelete last release ~2013). Do **not** depend on them; use `debugfs` + own ext4 parser instead. |
| **e2fsprogs** (`debugfs`, `dumpe2fs`) | ext filesystem inspection, already installed here | GPL-2.0 | Phase 6: ext4 directory/inode inspection | Read-only use only; never `e2fsck -y`. |
| **smartmontools** (`smartctl`) | SMART health | GPL-2.0 | Phase 8: device health panel | Absent on some systems — UI must degrade gracefully. |
| **gddrescue** (`ddrescue`) | Best-effort imaging of failing drives, with a logfile for resume | GPL-3.0 | Phase 8: imaging backend for damaged media | Slow on healthy media vs plain `dd`; use only when errors occur. |
| **util-linux** (`blkid`, `lsblk`, `losetup`) | Device/FS identification, loop devices for tests | GPL-2.0 | Phase 2 + all testing | Already present. |
| **Rust crates (candidate)** — `memchr`, `sha2`, `rusqlite` (scanner-side, if needed), `clap`, `serde_json` | Fast scanning, hashing, CLI/JSON | MIT/Apache-2.0 | Phase 4 scanner core | Vet each crate's maintenance before adding; pin versions in `Cargo.lock`. |
| **Python libs** — PySide6, stdlib only otherwise | UI + orchestration | LGPL / PSF | Phase 1–2 | Avoid adding heavy Python deps; every dep is a packaging liability on Mint. |

**What we will NOT use:** any closed-source recovery engine, any "recovery" library that writes to the source, any tool that requires a cloud account.

## 6. Filesystem support — staged, honest

| Filesystem | Quick scan (metadata) | Deep scan / carving | Target phase | Notes |
|---|---|---|---|---|
| FAT16/FAT32 | Yes | Yes | 3, 5 | Directory entries survive deletion (first byte `0xE5`); simplest first parser. |
| exFAT | Yes | Yes | 3, 5 | No journal; deleted entries are harder — carving matters more. |
| NTFS | Yes (MFT) | Yes | 3, 5 | MFT records survive until reused; resident vs non-resident data; the hard one. |
| ext4 | Yes (directory + journal) | Yes | 6 | Extents, journal replay, deleted inodes zeroed — recovery is genuinely limited; document it. |
| ext3/ext2 | Where practical | Yes | 6 | ext2 has no journal; ext3 journal helps. |
| Btrfs / XFS | Investigate only | Investigate only | After v1 | Copy-on-write (Btrfs) changes the whole model. **Do not claim support until implemented and tested.** |

## 7. Performance budget (4 GiB / i3 target)

- Chunk size: 1 MiB for HDD, 4 MiB for SSD/NVMe (tunable in Settings).
- Scanner RSS target: < 500 MiB; UI + Python: < 300 MiB. Total < 800 MiB.
- Results stream to SQLite in batches of 500; UI refreshes at most 4×/second.
- Carving uses a two-pass approach: fast signature scan (memchr-style) first, validation only on candidates — never a full parse per sector.
- Deep scan of a 1 TB HDD will take hours; the UI must show honest ETA from measured throughput (bytes/s over the last 60 s), and pause/resume must work at any point.
- No full-disk `mmap`. No loading an image into RAM.

## 8. Testing strategy (applies from Phase 2 on)

- **All tests use disposable images + loop devices.** Never the dev machine's system disk. Test images are built by script: `mkfs.vfat` / `mke2fs` / `mkntfs` on a file, mount via loop, copy synthetic files, delete some, unmount, snapshot the image.
- Synthetic corpus: known files of each supported type, known sizes, known hashes; a manifest records what was deleted and where.
- Recovery accuracy = (bytes correctly recovered with matching SHA-256) / (bytes deleted). Report per filesystem, per file type. Publish the numbers in `DEVELOPMENT_STATUS.md` — including the failures.
- Interruption tests: kill the scanner mid-scan, resume, verify no duplicate results and no missing checkpoint range.
- Safety tests: attempt recovery to the source device (must refuse), attempt scan of a mounted system partition (must warn + require confirmation), attempt overwrite of an existing file (must ask).
- CI: `pytest` + `cargo test` on every phase. No phase is "done" until its tests pass on a clean venv.

## 9. Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| SSD TRIM zeroes deleted blocks | Files unrecoverable even though metadata survives | Detect SSD + TRIM (via `lsblk --discard` / SMART); warn *before* scanning that TRIM'd files are likely gone; never promise recovery. |
| Overwritten / fragmented files | Partial or corrupt recovery | Confidence indicator per file (contiguous + hash-verified = high; fragmented / no footer = low); report honestly. |
| User scans a mounted, live filesystem | Scan results change mid-scan; worse, the OS may write to it | Warn on mounted sources; recommend imaging first; open read-only regardless. |
| Running as root by habit | A bug could write to any disk | Never run the whole app as root; pkexec only for the single device-open operation; test as a normal user. |
| Corrupt filesystem crashes a parser | Lost scan, lost session | Scanner is a separate process; parsers are fuzz-tested on corrupt images in Phase 9; session DB survives. |
| Scope creep (Btrfs/XFS, RAID, encrypted volumes) | v1 never ships | Explicitly deferred; LUKS/BitLocker volumes are out of scope for v1 (documented, not silently attempted). |
| PySide6 packaging size / .deb deps | Install fails on Mint | .deb depends on system Qt where possible; AppImage only if .deb proves painful. Test install on a clean Mint 22 VM in Phase 10. |
| GPL boundary (TSK/PhotoRec/ntfs-3g) | Licence violation if code is copied in | Call them as external binaries; keep our code under our own licence; document the boundary in README. |
| Physical damage | Repeated scans worsen a failing drive | Detect SMART pre-fail / read errors → stop, recommend professional hardware recovery and `ddrescue` imaging once, not repeated scans. |

## 10. Phased roadmap (summary — detail in DEVELOPMENT_STATUS.md)

| Phase | Focus | Exit criteria |
|---|---|---|
| 1 | Architecture, environment detection, UI foundation | This doc approved; venv + PySide6 + Rust toolchain installed and verified; app skeleton launches with navigation + dark/light themes; no recovery code yet. |
| 2 | Device detection + safe read-only access | Real devices listed (lsblk/blkid); mount + system-disk warnings; SafeReader unit tests pass; imaging of a test image works. |
| 3 | FS identification + quick recovery | FAT/exFAT/NTFS/ext4 identified; deleted metadata found on test images; filenames + folders preserved where metadata survives. |
| 4 | Deep scan + file carving | Sector-by-sector scan, signature carving for the listed types, progress/ETA, pause/resume via SQLite checkpoints, no duplicates. |
| 5 | NTFS / FAT32 / exFAT improvements | MFT + FAT-chain recovery, fragmented-file handling, accuracy measured per FS. |
| 6 | ext4 recovery + partition analysis | ext4 directory/journal recovery; MBR/GPT lost-partition detection; never writes partition tables. |
| 7 | Preview, filters, recovery management | Image/text/doc preview (no execution), filters, selection, destination safety, reports. |
| 8 | Imaging, SMART, advanced tools | Disk imaging (+ddrescue path), SMART panel, hex viewer, metadata viewer, duplicate detection, session history. |
| 9 | Performance + security testing | 4 GiB / i3 budget verified; interruption/resume, safety and error-handling suites pass; fuzzing of parsers on corrupt images. |
| 10 | Packaging + docs + release | .deb (+AppImage if feasible), desktop file, icon, install/launch scripts, README/LICENSE/CHANGELOG/USER_MANUAL, clean-Mint install test. |

**Rule from the brief, kept:** at the end of each phase, run all relevant tests, fix what fails, update `DEVELOPMENT_STATUS.md`, back up before major changes, and do not proceed until the phase is verified.
