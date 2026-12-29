"""Phase 3 tests: recovery reports state verified results honestly."""

import json
import tempfile
from pathlib import Path

from app.core.report import build_report_data, write_recovery_report
from app.core.sessions import FoundFile, SessionStore


def _session_and_files(tmp):
    store = SessionStore(Path(tmp) / "sessions.db")
    session = store.create_session("quick", "/tmp/test.img", "image", "quick")
    files = [
        FoundFile(path="/a.txt", name="a.txt", size=10, deleted=True,
                  status="successfully recovered", sha256="deadbeef"),
        FoundFile(path="/b.txt", name="b.txt", size=20, deleted=True, status="failed"),
    ]
    store.close()
    return session, files


def test_report_counts_match_statuses():
    with tempfile.TemporaryDirectory() as tmp:
        session, files = _session_and_files(tmp)
        data = build_report_data(session, files, "/tmp/out")
        assert data["summary"]["successfully_recovered"] == 1
        assert data["summary"]["failed"] == 1
        assert data["summary"]["total_selected"] == 2
        assert data["files"][0]["sha256"] == "deadbeef"


def test_report_files_are_written(tmp_path):
    session, files = _session_and_files(str(tmp_path))
    dest = tmp_path / "out"
    paths = write_recovery_report(session, files, str(dest))
    assert len(paths) == 2
    txt = (dest / "recovery-report.txt").read_text()
    assert "Successfully recovered (verified on disk): 1" in txt
    assert "Failed: 1" in txt
    assert "a.txt" in txt
    data = json.loads((dest / "recovery-report.json").read_text())
    assert data["source"] == "/tmp/test.img"
