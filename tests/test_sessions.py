"""Phase 1 tests: SQLite session store round-trip."""

import tempfile
from pathlib import Path

from app.core.sessions import SessionStore


def test_create_get_reopen_round_trip():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "sessions.db"
        store = SessionStore(db)
        session = store.create_session("test-scan", "/tmp/test.img", "image", "quick")
        assert session.id == 1
        assert session.status == "created"
        assert session.checkpoint_offset == 0
        store.update_checkpoint(session.id, 4096, files_found=3)
        store.set_status(session.id, "paused")
        store.close()

        # Reopen: the session must survive a close/reopen (resume depends on it).
        reopened = SessionStore(db)
        again = reopened.get_session(session.id)
        assert again is not None
        assert again.checkpoint_offset == 4096
        assert again.files_found == 3
        assert again.status == "paused"
        assert len(reopened.list_sessions()) == 1
        reopened.close()


def test_get_missing_session_returns_none():
    with tempfile.TemporaryDirectory() as tmp:
        store = SessionStore(Path(tmp) / "sessions.db")
        assert store.get_session(999) is None
        assert store.list_sessions() == []
        store.close()


def test_found_files_round_trip_and_no_duplicates():
    from app.core.sessions import FoundFile

    with tempfile.TemporaryDirectory() as tmp:
        store = SessionStore(Path(tmp) / "sessions.db")
        session = store.create_session("quick", "/tmp/test.img", "image", "quick")
        files = [
            FoundFile(path="/docs/report.txt", name="report.txt", inode=12, size=100, deleted=True),
            FoundFile(path="/photos/img.jpg", name="img.jpg", inode=13, size=2048, deleted=True),
        ]
        assert store.add_found_files(session.id, files) == 2
        # Re-adding the same files stores no duplicates.
        assert store.add_found_files(session.id, files) == 0
        listed = store.list_found_files(session.id)
        assert len(listed) == 2
        assert listed[0].path == "/docs/report.txt"
        assert listed[0].status == "metadata found"
        assert store.get_session(session.id).files_found == 2
        store.update_found_file_status(
            session.id, "/docs/report.txt", "successfully recovered", sha256="abc"
        )
        updated = store.list_found_files(session.id)
        assert updated[0].status == "successfully recovered"
        assert updated[0].sha256 == "abc"
        store.close()
