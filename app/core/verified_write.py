"""Post-write verification for recovered files (v0.1.5).

v0.1.4 could report "successfully recovered" from the byte count it
*intended* to write, without ever checking that the file exists on
disk afterwards — and the completion message showed only counts, so
a user whose recovered file was not in the destination folder had no
exact path to check. Every recovery path (carved Deep Scan, Quick
Scan/icat, FAT, exFAT, ext4, Recovery Results) now funnels through
:func:`verify_recovered_file` after the output file is closed:

- the destination is fsynced (file before close via
  :func:`fsync_stream`, parent directory after close, best effort);
- the exact destination path must exist and be a regular file
  (a symlink or directory there is a failure, not a success);
- its on-disk size must equal the bytes written, and for a full
  recovery must equal the expected size;
- a zero-byte result is only a success when the expected size is
  known to be exactly 0 — zero bytes with an unknown/positive
  expected size is a loud failure, never a success;
- a short-but-present file (some verified bytes, fewer than
  expected) is 'partially recoverable' with the verified count.

Anything else becomes 'failed' with a VERIFICATION FAILED note that
names the exact path, so the UI and the report can show it plainly
instead of a success count.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from .logging_config import get_logger
from .sessions import FoundFile

log = get_logger(__name__)


def fsync_stream(out) -> None:
    """Flush + fsync an open binary stream before it is closed."""
    out.flush()
    os.fsync(out.fileno())


def _fsync_dir(path: Path) -> None:
    """Best-effort fsync of a directory so the new name is durable."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _fail(found: FoundFile, dest: Path, reason: str) -> FoundFile:
    found.status = "failed"
    found.recovered_path = str(dest)
    found.verified_bytes = None
    found.notes = ((found.notes or "")
                   + f" VERIFICATION FAILED: {reason} "
                     f"Exact destination path checked: {dest}.").strip()
    log.warning("Recovery verification failed for %s: %s (path %s)",
                found.path, reason, dest)
    return found


def verify_recovered_file(found: FoundFile, dest: str | Path,
                          written: int,
                          expected: int | None) -> FoundFile:
    """Verify a just-written recovered file on disk and set its status.

    ``written`` is the byte count the writer produced; ``expected``
    is the size the scan/metadata promised (``None`` when unknown).
    Sets ``found.recovered_path`` always, ``found.verified_bytes``
    only when the on-disk size was confirmed, and ``found.status``
    to 'successfully recovered', 'partially recoverable' or 'failed'.
    """
    dest = Path(dest)
    found.recovered_path = str(dest)
    found.verified_bytes = None
    _fsync_dir(dest.parent)
    try:
        info = os.lstat(dest)
    except FileNotFoundError:
        return _fail(found, dest,
                     "the recovered file does not exist on disk after "
                     "writing, so nothing was recovered to show you.")
    except OSError as exc:
        return _fail(found, dest,
                     f"the recovered file could not be checked on disk ({exc}).")
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return _fail(found, dest,
                     "the destination is not a regular file.")
    on_disk = info.st_size
    if on_disk != written:
        return _fail(
            found, dest,
            f"on-disk size is {on_disk} bytes but {written} bytes were "
            "written; the file on disk does not match what was recovered.")
    if expected is not None and written > expected:
        return _fail(
            found, dest,
            f"recovered {written} bytes but the expected size is "
            f"{expected} bytes; refusing to call a size mismatch a success.")
    if written == 0 and expected != 0:
        # Covers expected=None (unknown) and expected>0: an empty file
        # is not a recovery. Only a genuinely empty original
        # (expected == 0) may succeed at zero bytes. Remove the empty
        # placeholder so no misleading zero-byte file is left behind;
        # the failure note still names the exact path checked.
        dest.unlink(missing_ok=True)
        return _fail(
            found, dest,
            "zero bytes were recovered"
            + (f" but {expected} bytes were expected."
               if expected else " and the expected size is unknown."))
    found.verified_bytes = on_disk
    if expected is not None and written < expected:
        found.status = "partially recoverable"
        log.warning("Partial recovery verified for %s: %d of %d bytes at %s",
                    found.path, written, expected, dest)
    else:
        found.status = "successfully recovered"
        log.info("Recovered and verified %s: %d bytes at %s",
                 found.path, on_disk, dest)
    return found


def reverify_result(found: FoundFile) -> FoundFile:
    """Second gate, run by the recovery worker over every result.

    A result claiming success/partial must carry an exact recovered
    path and a verified byte count that still matches the file on
    disk. Anything else is downgraded to 'failed' — this is the
    guard that makes a success-without-a-file impossible even if a
    recovery path forgets to verify.
    """
    if found.status not in ("successfully recovered", "partially recoverable"):
        return found
    if not found.recovered_path:
        found.status = "failed"
        found.verified_bytes = None
        found.notes = ((found.notes or "")
                       + " VERIFICATION FAILED: recovery reported success "
                         "but no exact destination path was recorded.").strip()
        log.warning("Downgraded unverified success for %s (no path)", found.path)
        return found
    if found.verified_bytes is None:
        return _fail(found, Path(found.recovered_path),
                     "recovery reported success without a verified byte count.")
    if found.verified_bytes == 0 and found.size != 0:
        return _fail(found, Path(found.recovered_path),
                     "zero verified bytes for a file whose expected size "
                     "is not known to be zero.")
    expected = found.size if found.status == "successfully recovered" else None
    # Re-stat: the file must still be there, regular, same size.
    # For a partial result the verified count is the expectation.
    check_expected = expected if expected is not None else found.verified_bytes
    was_partial = found.status == "partially recoverable"
    result = verify_recovered_file(found, found.recovered_path,
                                   found.verified_bytes, check_expected)
    if was_partial and result.status == "successfully recovered":
        # The verified partial bytes are intact; it is still partial
        # against the original expected size.
        result.status = "partially recoverable"
    return result
