"""Quick scan: recover recently deleted files from filesystem metadata.

Backend: The Sleuth Kit (``fls`` to list, ``icat`` to read content).
This is the hybrid strategy from ARCHITECTURE.md — TSK is proven, and
our own parsers (Phase 5–6) will be added where it is thin.

What ``fls`` output actually looks like (verified 2026-12-08 on real
ext4 and FAT32 images — see DEVELOPMENT_STATUS.md):
- ``r/r 13:\\tdocs/keep.txt`` — live regular file, inode 13.
- ``r/r * 14:\\tdocs/report.txt`` — deleted file (the ``*``).
- ``d/d 12:\\tdocs`` — directory. ``V/V`` / ``v/v`` entries are virtual
  (``$OrphanFiles``, ``$MBR``, ``$FAT1`` …) and are skipped.
- FAT deleted files lose their first character: ``_ote.txt`` (0xE5).
  The UI must say so; the name is shown as found, never guessed.
- NTFS inodes look like ``64-128-2`` (MFT entry-type-id) and must be
  passed to ``icat`` verbatim as a string. A bare MFT number (``64``)
  also works — TSK defaults to the first data attribute.
- ``fls -l`` appends tab-separated mtime, atime, ctime, crtime, size,
  uid, gid after the path.
- NTFS deleted files (verified 2026-12-08, Phase 5, by clearing the
  MFT in-use flag): ``fls`` shows them twice — a stale directory line
  (``r/- 65: big.bin``, no ``*``, size 0, zero timestamps) and an
  orphan line (``-/r * 65-128-2: $OrphanFiles/big.bin``, real size and
  timestamps). A real Windows deletion removes the directory entry, so
  only the orphan line remains; both forms are handled and merged.
  ``OrphanFile-<n>`` entries are empty unused MFT records, not files,
  and are skipped.

Recovery is verified, never assumed: ``icat`` output is streamed to the
destination, hashed, and its byte count compared with the size ``fls``
reported. Only a full match becomes 'successfully recovered'.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from .filesystems import identify_source
from .logging_config import get_logger
from .safe_reader import validate_destination
from .sessions import FoundFile
from .verified_write import fsync_stream, verify_recovered_file

log = get_logger(__name__)

# e.g. "r/r * 14:\tdocs/report.txt\t2026-12-07 23:21:34 (Asia)\t…\t32\t0\t0"
FLS_LINE_RE = re.compile(
    r"^(?P<type1>.)/(?P<type2>.)\s+(?P<deleted>\*\s+)?(?P<inode>\S+):\t(?P<rest>.*)$"
)

# Entries that are not real user files.
VIRTUAL_TYPES = {"v", "V"}
METADATA_PREFIXES = ("$",)
VOLUME_LABEL_SUFFIX = "(Volume Label Entry)"


class QuickScanError(Exception):
    """Quick scan cannot run (missing tool, unreadable source, …)."""


ORPHAN_FILE_RE = re.compile(r"^OrphanFile-\d+$")


def parse_fls_line(line: str, fs_kind: str = "") -> FoundFile | None:
    """Parse one ``fls -r -p -l`` output line. Returns None to skip."""
    match = FLS_LINE_RE.match(line.rstrip("\n"))
    if not match:
        return None
    type1 = match.group("type1")
    type2 = match.group("type2")
    if type1 in VIRTUAL_TYPES:
        return None
    inode = match.group("inode")
    # Deleted if fls marks it with `*`, or if the type is unknown (`-`):
    # on NTFS a deleted file's stale directory entry shows as `r/-`
    # with no `*` (see module docstring).
    deleted = bool(match.group("deleted")) or type2 == "-"
    rest = match.group("rest")
    fields = rest.split("\t")
    raw_path = fields[0]
    name = raw_path.rsplit("/", 1)[-1]
    # Metadata files ($MFT, $Bitmap, ...) are skipped — but a deleted
    # user file listed under $OrphanFiles/ is real and must be kept.
    if name.startswith(METADATA_PREFIXES):
        return None
    if ORPHAN_FILE_RE.match(name):
        return None  # empty unused MFT record, not a file
    if raw_path.endswith(VOLUME_LABEL_SUFFIX):
        return None
    size = None
    if len(fields) >= 6:
        try:
            size = int(fields[5])
        except ValueError:
            size = None
    # fls -l appends mtime, atime, ctime, crtime, size, uid, gid after
    # the path; the mtime looks like "2026-12-07 23:21:34 (Asia)" and
    # is in local time. It is the date filter's source (Phase 7).
    mtime: int | None = None
    if len(fields) >= 2:
        try:
            mtime = int(time.mktime(datetime.strptime(
                fields[1][:19], "%Y-%m-%d %H:%M:%S").timetuple()))
        except (ValueError, OverflowError):
            mtime = None
    if type2 == "-":
        # A stale directory entry carries no reliable metadata (size 0,
        # zero timestamps). The orphan line, when present, has the real
        # size; size is unknown until the merge in quick_scan_deleted.
        size = None
    path = "/" + raw_path.strip("/")
    notes = None
    if deleted and fs_kind.startswith("fat") and name.startswith("_"):
        notes = (
            "First character of the original filename is lost — FAT marks "
            "deleted names with 0xE5, shown here as '_'. The file content "
            "is unaffected."
        )
    return FoundFile(
        path=path,
        name=name,
        inode=inode,
        size=size,
        is_dir=(type1 == "d"),
        deleted=deleted,
        status="metadata found",
        notes=notes,
        mtime=mtime,
    )


def run_fls(
    source: str,
    offset: int = 0,
    cancel: threading.Event | None = None,
):
    """Yield FoundFile objects from ``fls -r -p -l`` (deleted and live).

    Streams output line by line so a large filesystem never loads all
    results into memory at once. Raises QuickScanError if ``fls`` is
    missing or fails.
    """
    fls = shutil.which("fls")
    if fls is None:
        raise QuickScanError(
            "The Sleuth Kit (fls) is not installed. Run "
            "packaging/install-deps.sh to install it."
        )
    cmd = [fls, "-r", "-p", "-l"]
    if offset:
        cmd += ["-o", str(offset)]
    cmd.append(source)
    log.info("Running quick scan: %s", " ".join(cmd))
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
    except OSError as exc:
        raise QuickScanError(f"Could not start fls: {exc}") from exc
    fs_kind = ""
    try:
        info = identify_source(source)
        fs_kind = info.kind
    except Exception as exc:  # identification is advisory; fls still runs
        log.warning("Filesystem identification failed (%s); continuing anyway", exc)
    assert proc.stdout is not None
    for line in proc.stdout:
        if cancel is not None and cancel.is_set():
            proc.terminate()
            log.info("Quick scan cancelled by user")
            break
        found = parse_fls_line(line, fs_kind)
        if found is not None:
            yield found
    proc.wait()
    if proc.returncode not in (0, None) and not (cancel and cancel.is_set()):
        stderr = proc.stderr.read().strip() if proc.stderr else ""
        raise QuickScanError(f"fls failed (exit {proc.returncode}): {stderr}")


def _merge_ntfs_orphans(files: list[FoundFile]) -> list[FoundFile]:
    """Merge the two ``fls`` lines for one deleted NTFS file.

    ``fls`` lists a deleted NTFS file twice when its directory entry
    survives: a stale directory line (original path, bare MFT number,
    no size) and an orphan line (``/$OrphanFiles/name``, full inode,
    real size). Merge them into one entry: original path, full inode,
    real size. An orphan-only file (a real Windows deletion) is kept
    as-is, with a note that its original folder is unknown.
    """
    by_entry: dict[str, FoundFile] = {}
    order: list[str] = []
    for f in files:
        # NTFS inodes are "MFT-TYPE-ID"; the MFT entry number is the key.
        key = f.inode.split("-")[0] if f.inode and "-" in f.inode else (f.inode or f.path)
        if key not in by_entry:
            by_entry[key] = f
            order.append(key)
            continue
        existing = by_entry[key]
        pair = [existing, f]
        orphans = [x for x in pair if x.path.startswith("/$OrphanFiles/")]
        directories = [x for x in pair if not x.path.startswith("/$OrphanFiles/")]
        orphan = orphans[0] if orphans else None
        directory = directories[0] if directories else None
        if orphan is not None and directory is not None:
            merged = FoundFile(
                path=directory.path,
                name=directory.name,
                inode=orphan.inode,
                size=orphan.size,
                is_dir=False,
                deleted=True,
                status="metadata found",
                notes=(
                    "Found via $OrphanFiles after deletion; original folder "
                    "was " + (directory.path.rsplit("/", 1)[0] or "/") + "."
                ),
            )
            by_entry[key] = merged
        # Otherwise keep the first entry (both lines are the same file).
    merged_list = [by_entry[k] for k in order]
    for f in merged_list:
        if f.path.startswith("/$OrphanFiles/") and not f.notes:
            f.notes = (
                "Original folder unknown — found via $OrphanFiles; the file "
                "was deleted and its directory entry is gone."
            )
    return merged_list


def quick_scan_deleted(source: str, offset: int = 0) -> list[FoundFile]:
    """Run a quick scan and return only the deleted files found.

    For ext4 the own scanner (``app.core.ext4_scan``) is unioned in:
    it finds files ``fls`` misses — directory-slack entries whose
    inode still holds extents, inodes with no directory entry left,
    and journal copies of inodes the live table lost. Deduplicated by
    inode number; the ``fls`` entry wins when both find the same file.
    """
    found = [f for f in run_fls(source, offset) if f.deleted and not f.is_dir]
    found = _merge_ntfs_orphans(found)
    try:
        fs_kind = identify_source(source).kind
    except Exception:
        fs_kind = ""
    if fs_kind.startswith("ext"):
        try:
            from .ext4_scan import Ext4Volume

            with Ext4Volume(source) as vol:
                own = vol.find_deleted()
        except Exception as exc:
            log.warning("Own ext4 scan failed (%s); using fls results only", exc)
            own = []
        seen = {f.inode for f in found if f.inode}
        for entry in own:
            if entry.inode not in seen:
                found.append(entry)
                seen.add(entry.inode)
    return found


def _safe_dest_path(dest_root: str, found_path: str) -> Path:
    """Destination path for a found file, with traversal rejected.

    A ``..`` component can only come from a corrupt or malicious
    filesystem entry; it is rejected, not silently stripped (stripping
    would land the file somewhere the user did not expect).
    """
    raw_parts = Path(found_path).parts
    if ".." in raw_parts:
        raise QuickScanError(f"Unsafe file path from scan: {found_path!r}")
    parts = [p for p in raw_parts if p not in ("/", ".")]
    if not parts:
        raise QuickScanError(f"Unsafe file path from scan: {found_path!r}")
    return Path(dest_root).joinpath(*parts)


def recover_file(
    source: str,
    found: FoundFile,
    dest_root: str,
    chunk_size: int = 1024 * 1024,
    cancel_event=None,
) -> FoundFile:
    """Recover one file to ``dest_root`` (structure preserved).

    Deleted FAT and exFAT files go through the app's own readers
    (``app.core.fat`` / ``app.core.exfat_scan``): ``icat`` reads a
    deleted file contiguously and can silently return another file's
    data when clusters were reused or the file was fragmented. Deleted
    ext4 files go through ``app.core.ext4_scan``: ``icat`` follows a
    zeroed extent tree to nothing, returns a reused inode's new data,
    and never checks the block bitmap. Live files, and anything else,
    use ``icat``.

    Returns the FoundFile with its status updated: 'successfully
    recovered' (bytes match the expected size), 'partially recoverable'
    (some bytes, fewer than expected), or 'failed' (nothing recovered).
    Directories are skipped — they are recreated as folders by the caller.
    """
    if found.is_dir or found.inode is None:
        return found
    if found.recovery_meta:
        # v0.1.6 formatted NTFS: rebuild from the fragment map.
        # Must win over the current-filesystem dispatch below — the
        # partition is ext4 now, and the ext4 reader knows nothing
        # about the old NTFS records.
        from .ntfs_formatted import recover_formatted_ntfs

        return recover_formatted_ntfs(
            source, found, dest_root, cancel_event=cancel_event)
    if found.deleted:
        try:
            fs_kind = identify_source(source).kind
        except Exception:
            fs_kind = ""
        if fs_kind.startswith("fat"):
            from .fat import recover_fat_deleted

            return recover_fat_deleted(source, found, dest_root)
        if fs_kind == "exfat":
            from .exfat_scan import recover_exfat_deleted

            return recover_exfat_deleted(source, found, dest_root)
        if fs_kind.startswith("ext"):
            from .ext4_scan import recover_ext4_deleted

            return recover_ext4_deleted(source, found, dest_root)
    errors = validate_destination(source, dest_root)
    if errors:
        raise QuickScanError("; ".join(errors))
    icat = shutil.which("icat")
    if icat is None:
        raise QuickScanError("The Sleuth Kit (icat) is not installed.")
    dest = _safe_dest_path(dest_root, found.path)
    found.recovered_path = str(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise QuickScanError(
            f"Destination file already exists, not overwritten: {dest}")

    hasher = hashlib.sha256()
    written = 0
    try:
        proc = subprocess.Popen(
            [icat, source, str(found.inode)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        assert proc.stdout is not None
        with open(dest, "wb") as out:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    proc.kill()
                    proc.communicate()
                    out.close()
                    dest.unlink(missing_ok=True)
                    found.status = "failed"
                    found.verified_bytes = None
                    found.notes = (found.notes or "") + " Cancelled by user."
                    return found
                chunk = proc.stdout.read(chunk_size)
                if not chunk:
                    break
                hasher.update(chunk)
                out.write(chunk)
                written += len(chunk)
            fsync_stream(out)
        _, stderr = proc.communicate()
    except OSError as exc:
        raise QuickScanError(f"Could not run icat: {exc}") from exc

    if proc.returncode != 0:
        found.notes = ((found.notes or "")
                       + f" icat exited with code {proc.returncode}: "
                       + stderr.decode(errors="replace").strip()).strip()
        log.warning("icat exit %s for %s (%d bytes written)",
                    proc.returncode, found.path, written)
    found.sha256 = hasher.hexdigest() if written else None
    # Never trust the streamed count alone: verify the exact file on
    # disk (exists, regular, size == written == expected). A zero-byte
    # or mismatched result is a loud failure, not a success.
    return verify_recovered_file(found, dest, written, found.size)


def recover_files(
    source: str, files: list[FoundFile], dest_root: str,
    progress=None, cancel_event=None,
) -> list[FoundFile]:
    """Recover several files; one failure never stops the rest.

    ``progress(done, total, name)`` is called after each file and
    ``cancel_event`` (a threading.Event) stops the batch between
    files; files not reached are simply not in the results."""
    results: list[FoundFile] = []
    total = len(files)
    for index, found in enumerate(files):
        if cancel_event is not None and cancel_event.is_set():
            break
        if found.is_dir:
            # Recreate the folder so recovered files keep their structure.
            _safe_dest_path(dest_root, found.path).mkdir(parents=True, exist_ok=True)
            continue
        try:
            results.append(recover_file(source, found, dest_root,
                                        cancel_event=cancel_event))
        except QuickScanError as exc:
            found.status = "failed"
            found.verified_bytes = None
            found.notes = ((found.notes or "") + f" {exc}").strip()
            log.warning("Recovery failed for %s: %s", found.path, exc)
            results.append(found)
        if progress is not None:
            progress(index + 1, total, found.name)
    return results
