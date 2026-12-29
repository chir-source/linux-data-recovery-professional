"""Deep scan client (Phase 4).

Runs the Rust ``ldr-scanner carve`` binary as a subprocess and parses
its NDJSON output. The scanner only reads the source; this module owns
pause/resume (stop the process, restart at the last checkpoint offset),
duplicate suppression (files are identified by byte offset and stored
with ``INSERT OR IGNORE``), and recovery of carved files (read the
reported byte span back through SafeReader and hash-verify it).
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
import time
from pathlib import Path

from .envcheck import scanner_binary_path
from .logging_config import get_logger
from .safe_reader import SafeReader, validate_destination
from .sessions import FoundFile, SessionStore
from .verified_write import fsync_stream, verify_recovered_file

log = get_logger(__name__)

# Format id -> file extension for carved files.
FORMAT_EXTENSIONS = {
    "jpg": "jpg", "png": "png", "gif": "gif", "bmp": "bmp",
    "tiff": "tiff", "cr2": "cr2", "mp4": "mp4", "mov": "mov",
    "mp3": "mp3", "wav": "wav", "avi": "avi", "flac": "flac",
    "pdf": "pdf", "zip": "zip", "docx": "docx", "xlsx": "xlsx",
    "pptx": "pptx", "rar": "rar", "7z": "7z", "doc": "doc",
    "mkv": "mkv", "txt": "txt",
}


class DeepScanError(Exception):
    """Raised when the deep scan cannot run or fails."""


def carved_path(offset: int, ext: str) -> str:
    """Synthetic path for a carved file, e.g. /carved/000000123456.jpg."""
    return f"/carved/{offset:012d}.{ext}"


def carved_file_from_json(obj: dict) -> FoundFile:
    ext = FORMAT_EXTENSIONS.get(obj.get("format", ""), obj.get("ext", "bin"))
    offset = int(obj["offset"])
    confidence = obj.get("confidence", "low")
    method = obj.get("method", "unknown")
    notes = f"Carved {obj.get('format', 'file')} via {method}; confidence {confidence}."
    if confidence == "low":
        notes += " Size is an estimate — verify the file after recovery."
    return FoundFile(
        path=carved_path(offset, ext),
        name=Path(carved_path(offset, ext)).name,
        inode=str(offset),
        size=int(obj["size"]),
        is_dir=False,
        deleted=True,
        status="signature found",
        notes=notes,
    )


class DeepScanClient:
    """Runs ldr-scanner carve and streams its NDJSON results.

    Callbacks (all optional, called from the reader thread):
    - on_file(FoundFile)
    - on_progress(offset, total, rate_bytes_per_sec, eta_seconds)
    - on_checkpoint(offset)
    - on_done(files_found, bytes_scanned)
    - on_error(message)
    """

    def __init__(self, source: str, session_id: int | None = None,
                 store: SessionStore | None = None):
        self.source = source
        self.session_id = session_id
        self.store = store if store is not None else (
            SessionStore() if session_id is not None else None
        )
        self.proc: subprocess.Popen | None = None
        self.reader_thread: threading.Thread | None = None
        self.checkpoint = 0
        self.files_found = 0
        self.on_file = None
        self.on_progress = None
        self.on_checkpoint = None
        self.on_done = None
        self.on_error = None
        # Batched session-store writes: committing SQLite per found
        # file (and per 1 MiB checkpoint) throttled the reader thread
        # and contended with the GUI thread's store connection when a
        # scan found thousands of files. Flush every 500 files or
        # 2 seconds, and always on done/error/pause; checkpoints are
        # persisted every 8 MiB and on flush, so a force-stop loses
        # at most a few MiB of resume progress.
        self._pending_files: list[FoundFile] = []
        self._last_flush = time.monotonic()
        self._persisted_checkpoint = 0
        self._store_lock = threading.Lock()

    def start(self, start_offset: int = 0, formats: list[str] | None = None,
              max_file_size: int = 512 * 1024 * 1024) -> None:
        binary = scanner_binary_path()
        if binary is None:
            raise DeepScanError("ldr-scanner binary not built — run `cargo build --release` in scanner/.")
        cmd = [
            str(binary), "carve", "--source", self.source,
            "--start", str(start_offset),
            "--max-file-size", str(max_file_size),
        ]
        if formats:
            cmd += ["--formats", ",".join(formats)]
        log.info("Deep scan starting: %s (offset %d)", " ".join(cmd), start_offset)
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
        )
        self.reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self.reader_thread.start()

    def _read_loop(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                log.warning("Deep scan: unparsable line: %r", line)
                continue
            kind = obj.get("type")
            if kind == "file":
                try:
                    found = carved_file_from_json(obj)
                except (KeyError, ValueError, TypeError) as exc:
                    log.warning("Deep scan: bad file line %r (%s)", line, exc)
                    continue
                self.files_found += 1
                if self.store is not None and self.session_id is not None:
                    with self._store_lock:
                        self._pending_files.append(found)
                    self._maybe_flush_store()
                if self.on_file:
                    self.on_file(found)
            elif kind == "progress":
                if self.on_progress:
                    self.on_progress(
                        int(obj.get("offset", 0)), int(obj.get("total", 0)),
                        int(obj.get("rate_bytes_per_sec", 0)), int(obj.get("eta_seconds", 0)),
                    )
            elif kind == "checkpoint":
                self.checkpoint = int(obj.get("offset", self.checkpoint))
                # Persist the resume point so a later run (even after
                # the app restarts) can continue from here — throttled
                # to every 8 MiB; _flush_store persists the exact
                # checkpoint on done/error/pause.
                if self.checkpoint - self._persisted_checkpoint >= 8 * 1024 * 1024:
                    self._flush_store()
                else:
                    self._maybe_flush_store()
                if self.on_checkpoint:
                    self.on_checkpoint(self.checkpoint)
            elif kind == "done":
                self._flush_store()
                if self.on_done:
                    self.on_done(int(obj.get("files_found", 0)), int(obj.get("bytes_scanned", 0)))
            elif kind == "error":
                self._flush_store()
                if self.on_error:
                    self.on_error(str(obj.get("message", "scanner error")))
        self._flush_store()
        rc = self.proc.wait()
        if rc not in (0, None) and rc != -15:  # -15 = terminated by pause
            err = (self.proc.stderr.read() if self.proc.stderr else "") or ""
            msg = err.strip() or f"ldr-scanner exited with code {rc}"
            if self.on_error:
                self.on_error(msg)

    def _maybe_flush_store(self) -> None:
        with self._store_lock:
            due = len(self._pending_files) >= 500 or (
                self._pending_files
                and time.monotonic() - self._last_flush >= 2.0
            )
        if due:
            self._flush_store()

    def _flush_store(self) -> None:
        """Write buffered found files + exact checkpoint to the store."""
        if self.store is None or self.session_id is None:
            return
        with self._store_lock:
            pending, self._pending_files = self._pending_files, []
            self._last_flush = time.monotonic()
        if pending:
            self.store.add_found_files(self.session_id, pending)
        if self.checkpoint != self._persisted_checkpoint:
            self.store.update_checkpoint(self.session_id, self.checkpoint)
            self._persisted_checkpoint = self.checkpoint

    def pause(self) -> int:
        """Stop the scan; returns the last checkpoint offset to resume from."""
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            log.info("Deep scan paused at checkpoint %d", self.checkpoint)
        if self.reader_thread is not None:
            self.reader_thread.join(timeout=10)
        self._flush_store()
        return self.checkpoint

    def wait(self, timeout: float | None = None) -> None:
        if self.reader_thread is not None:
            self.reader_thread.join(timeout=timeout)

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


def run_carve_sync(source: str, start_offset: int = 0,
                   formats: list[str] | None = None,
                   max_file_size: int = 512 * 1024 * 1024) -> tuple[list[FoundFile], dict]:
    """Run a whole carve synchronously; returns (files, stats). For tests
    and scripting — the UI uses DeepScanClient."""
    found: list[FoundFile] = []
    stats: dict = {}
    client = DeepScanClient(source)
    client.on_file = found.append
    client.on_done = lambda n, b: stats.update(files_found=n, bytes_scanned=b)
    client.on_checkpoint = lambda off: stats.update(checkpoint=off)
    errors: list[str] = []
    client.on_error = errors.append
    client.start(start_offset=start_offset, formats=formats, max_file_size=max_file_size)
    client.wait()
    if errors:
        raise DeepScanError("; ".join(errors))
    return found, stats


def recover_carved(source: str, found: FoundFile, dest_root: str, cancel_event=None) -> FoundFile:
    """Read the carved byte span back through SafeReader and write it to
    ``dest_root`` under its synthetic name, hash-verifying the result."""
    errors = validate_destination(source, dest_root)
    if errors:
        found.status = "failed"
        found.notes = (found.notes or "") + " " + "; ".join(errors)
        return found
    dest = Path(dest_root) / found.name
    found.recovered_path = str(dest)
    if dest.exists():
        found.status = "failed"
        found.verified_bytes = None
        found.notes = (found.notes or "") + f" Destination file already exists, not overwritten: {dest}."
        return found
    dest.parent.mkdir(parents=True, exist_ok=True)
    offset = int(found.inode) if found.inode is not None else 0
    expected = found.size or 0
    digest = hashlib.sha256()
    written = 0
    try:
        with SafeReader(source) as reader:
            with open(dest, "wb") as out:
                while written < expected:
                    if cancel_event is not None and cancel_event.is_set():
                        out.close()
                        dest.unlink(missing_ok=True)
                        found.status = "failed"
                        found.verified_bytes = None
                        found.notes = (found.notes or "") + " Cancelled by user."
                        return found
                    chunk = reader.read_at(offset + written, min(1024 * 1024, expected - written))
                    if not chunk:
                        break
                    out.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
                fsync_stream(out)
    except Exception as exc:  # noqa: BLE001 — report, don't crash the batch
        log.warning("Carved recovery failed for %s: %s", found.path, exc)
        if dest.exists():
            dest.unlink(missing_ok=True)
        found.status = "failed"
        found.verified_bytes = None
        found.notes = (found.notes or "") + f" Read failed: {exc}"
        return found
    found.sha256 = digest.hexdigest() if written else None
    if written and written < expected:
        found.notes = (found.notes or "") + f" Only {written} of {expected} bytes could be read."
    # Verify the exact file on disk; zero/missing/mismatched is failed.
    return verify_recovered_file(found, dest, written, expected or None)


def recover_carved_files(source: str, files: list[FoundFile], dest_root: str,
                         progress=None, cancel_event=None) -> list[FoundFile]:
    """Recover carved files as a batch (worker-thread friendly):
    progress after each file, cancel between files and chunks."""
    results: list[FoundFile] = []
    total = len(files)
    for index, found in enumerate(files):
        if cancel_event is not None and cancel_event.is_set():
            break
        try:
            results.append(recover_carved(source, found, dest_root,
                                          cancel_event=cancel_event))
        except Exception as exc:  # noqa: BLE001 — one file never stops the batch
            found.status = "failed"
            found.notes = (found.notes or "") + f" {exc}"
            results.append(found)
        if progress is not None:
            progress(index + 1, total, found.name)
    return results
