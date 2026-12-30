"""SQLite recovery-session store.

One database holds all sessions. A session records what was scanned,
where the scan got to (``checkpoint_offset`` — the byte offset to resume
from), and its status. This is the foundation for pause/resume in
Phase 4; in Phase 1 it only proves create → close → reopen works.

The database lives under the app data dir (see ``logging_config``) so a
crash or a closed window never loses the session list.
"""

from __future__ import annotations

import functools
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .logging_config import data_dir


def _locked(method):
    """Run a store method under the instance lock.

    The deep-scan reader thread writes found files while the UI thread
    reads sessions, so every database access must be serialised and the
    connection must allow cross-thread use.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    source_path TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'image',
    scan_type TEXT NOT NULL DEFAULT 'quick',
    status TEXT NOT NULL DEFAULT 'created',
    checkpoint_offset INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER,
    files_found INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS found_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    inode INTEGER,
    size INTEGER,
    is_dir INTEGER NOT NULL DEFAULT 0,
    deleted INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'metadata found',
    sha256 TEXT,
    mtime INTEGER,
    UNIQUE(session_id, path, inode)
);
"""


@dataclass
class Session:
    id: int
    name: str
    source_path: str
    source_type: str
    scan_type: str
    status: str
    checkpoint_offset: int
    total_bytes: int | None
    files_found: int
    created_at: int
    updated_at: int


@dataclass
class FoundFile:
    """One file found by a scan.

    ``status`` is one of the honest states from the spec: 'metadata found',
    'signature found', 'partially recoverable', 'successfully recovered',
    'failed'. It is only set to 'successfully recovered' after bytes were
    read back and verified.
    """

    path: str
    name: str
    # Inode as a string: ext/FAT use plain numbers ("14"), NTFS uses
    # "MFT-TYPE-ID" ("64-128-2") and must be passed to icat verbatim.
    inode: str | None = None
    size: int | None = None
    is_dir: bool = False
    deleted: bool = False
    status: str = "metadata found"
    sha256: str | None = None
    # In-memory note only (not stored in the DB), e.g. the FAT first-
    # character warning. Shown in the UI next to the file.
    notes: str | None = None
    # Modification time as a Unix timestamp (local time), when the
    # scanner reported one (fls -l does; the own FAT/exFAT/ext4
    # readers and the carver do not — yet). Used by date filters.
    mtime: int | None = None
    # Exact destination path written during recovery and the byte
    # count verified on disk after close+fsync (v0.1.5). A file is
    # only 'successfully recovered' when verified_bytes matches the
    # expected size at recovered_path; see app.core.verified_write.
    recovered_path: str | None = None
    verified_bytes: int | None = None
    # JSON recovery recipe for scans whose data cannot be re-read by
    # inode alone (v0.1.6 formatted NTFS: fragment map / resident
    # bytes). Persisted so Recovery Results can recover later.
    recovery_meta: str | None = None
    id: int | None = None
    session_id: int | None = None


class SessionStore:
    """A SQLite-backed store for recovery sessions."""

    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or (data_dir() / "sessions.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(SCHEMA)
        # Migration: databases created before Phase 7 have no mtime.
        cols = [row[1] for row in self._conn.execute(
            "PRAGMA table_info(found_files)").fetchall()]
        if "mtime" not in cols:
            self._conn.execute("ALTER TABLE found_files ADD COLUMN mtime INTEGER")
        if "recovered_path" not in cols:
            self._conn.execute(
                "ALTER TABLE found_files ADD COLUMN recovered_path TEXT")
        if "verified_bytes" not in cols:
            self._conn.execute(
                "ALTER TABLE found_files ADD COLUMN verified_bytes INTEGER")
        if "recovery_meta" not in cols:
            self._conn.execute(
                "ALTER TABLE found_files ADD COLUMN recovery_meta TEXT")
        self._conn.commit()

    @_locked
    def create_session(
        self, name: str, source_path: str, source_type: str = "image", scan_type: str = "quick"
    ) -> Session:
        now = int(time.time())
        cur = self._conn.execute(
            "INSERT INTO sessions (name, source_path, source_type, scan_type, status,"
            " checkpoint_offset, created_at, updated_at) VALUES (?, ?, ?, ?, 'created', 0, ?, ?)",
            (name, source_path, source_type, scan_type, now, now),
        )
        self._conn.commit()
        return self.get_session(cur.lastrowid)  # type: ignore[arg-type]

    @_locked
    def get_session(self, session_id: int) -> Session | None:
        row = self._conn.execute(
            "SELECT * FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return Session(*row) if row else None

    @_locked
    def list_sessions(self) -> list[Session]:
        rows = self._conn.execute(
            "SELECT * FROM sessions ORDER BY created_at DESC"
        ).fetchall()
        return [Session(*row) for row in rows]

    @_locked
    def update_checkpoint(self, session_id: int, offset: int, files_found: int | None = None) -> None:
        if files_found is None:
            self._conn.execute(
                "UPDATE sessions SET checkpoint_offset = ?, updated_at = ? WHERE id = ?",
                (offset, int(time.time()), session_id),
            )
        else:
            self._conn.execute(
                "UPDATE sessions SET checkpoint_offset = ?, files_found = ?, updated_at = ?"
                " WHERE id = ?",
                (offset, files_found, int(time.time()), session_id),
            )
        self._conn.commit()

    @_locked
    def set_status(self, session_id: int, status: str) -> None:
        self._conn.execute(
            "UPDATE sessions SET status = ?, updated_at = ? WHERE id = ?",
            (status, int(time.time()), session_id),
        )
        self._conn.commit()

    @_locked
    def add_found_files(self, session_id: int, files: list[FoundFile]) -> int:
        """Store found files. Duplicates (same session/path/inode) are ignored.

        Returns the number of newly stored rows. Also refreshes the
        session's files_found count.
        """
        before = self._conn.total_changes
        self._conn.executemany(
            "INSERT OR IGNORE INTO found_files"
            " (session_id, path, name, inode, size, is_dir, deleted, status,"
            " sha256, mtime, recovered_path, verified_bytes, recovery_meta)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(session_id, f.path, f.name,
              str(f.inode) if f.inode is not None else None, f.size,
              1 if f.is_dir else 0, 1 if f.deleted else 0, f.status,
              f.sha256, f.mtime, f.recovered_path, f.verified_bytes,
              f.recovery_meta)
             for f in files],
        )
        added = self._conn.total_changes - before
        # Incremental count: a COUNT(*) over a 100k-row session on
        # every 500-file flush was pure overhead.
        self._conn.execute(
            "UPDATE sessions SET files_found = files_found + ?,"
            " updated_at = ? WHERE id = ?",
            (added, int(time.time()), session_id),
        )
        self._conn.commit()
        return added

    @_locked
    def list_found_files(self, session_id: int) -> list[FoundFile]:
        rows = self._conn.execute(
            "SELECT id, session_id, path, name, inode, size, is_dir, deleted,"
            " status, sha256, mtime, recovered_path, verified_bytes, recovery_meta"
            " FROM found_files WHERE session_id = ? ORDER BY path",
            (session_id,),
        ).fetchall()
        return [
            FoundFile(
                id=row[0], session_id=row[1], path=row[2], name=row[3],
                inode=str(row[4]) if row[4] is not None else None,
                size=row[5], is_dir=bool(row[6]),
                deleted=bool(row[7]), status=row[8], sha256=row[9],
                mtime=row[10], recovered_path=row[11],
                verified_bytes=row[12], recovery_meta=row[13],
            )
            for row in rows
        ]

    @_locked
    def update_found_file_status(
        self, session_id: int, path: str, status: str,
        sha256: str | None = None, recovered_path: str | None = None,
        verified_bytes: int | None = None,
    ) -> None:
        self._conn.execute(
            "UPDATE found_files SET status = ?, sha256 = ?,"
            " recovered_path = ?, verified_bytes = ?"
            " WHERE session_id = ? AND path = ?",
            (status, sha256, recovered_path, verified_bytes,
             session_id, path),
        )
        self._conn.commit()

    @_locked
    def delete_session(self, session_id: int) -> None:
        """Delete a session and its found files (Phase 8 history)."""
        self._conn.execute(
            "DELETE FROM found_files WHERE session_id = ?", (session_id,))
        self._conn.execute(
            "DELETE FROM sessions WHERE id = ?", (session_id,))
        self._conn.commit()

    @_locked
    def close(self) -> None:
        self._conn.close()
