"""v0.1.4 regression: Recover destination picker froze the app.

Root causes on the real Mint PC (pkexec/root): Qt's native file
dialog talks to the invoking user's xdg-desktop portal/D-Bus
session, which root cannot reach; and Deep Scan recovery copied
files synchronously on the GUI thread with no progress/cancel.
"""

import os
import pwd
import threading
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QWidget

from app.core.deepscan import recover_carved, recover_carved_files
from app.core.ownership import default_recovery_dir, invoking_user
from app.core.quickscan import recover_files
from app.core.sessions import FoundFile
from app.ui.file_dialogs import make_directory_dialog
from app.ui.recovery_worker import RecoverWorker


def test_directory_dialog_is_non_native(qapp):
    parent = QWidget()
    dialog = make_directory_dialog(parent, "Choose")
    assert dialog.options() & QFileDialog.DontUseNativeDialog
    assert dialog.fileMode() == QFileDialog.Directory


def test_no_native_static_dialogs_anywhere():
    ui = Path(__file__).resolve().parents[1] / "app" / "ui"
    for path in ui.glob("*.py"):
        text = path.read_text()
        assert "QFileDialog.get" not in text, path.name


def test_default_destination_is_invoking_users_home():
    me = pwd.getpwuid(os.getuid())
    if me.pw_uid == 0:
        return
    env = {"PKEXEC_UID": str(me.pw_uid)}
    assert invoking_user(env)[2] == Path(me.pw_dir)
    assert default_recovery_dir(env) == Path(me.pw_dir) / "RecoveredFiles"


def _carved(tmp_path, name="a.txt", data=b"hello world"):
    source = tmp_path / "img.dd"
    source.write_bytes(data)
    found = FoundFile(path=f"/{name}", name=name, inode=0,
                      size=len(data), status="signature found")
    return str(source), found


def test_carved_batch_progress_and_cancel(tmp_path):
    source, found = _carved(tmp_path)
    dest = tmp_path / "out"
    dest.mkdir()
    seen = []
    results = recover_carved_files(
        source, [found], str(dest),
        progress=lambda d, t, n: seen.append((d, t, n)))
    assert results[0].status == "successfully recovered"
    assert seen == [(1, 1, "a.txt")]
    assert (dest / "a.txt").read_bytes() == b"hello world"

    source, found = _carved(tmp_path, "b.txt")
    cancel = threading.Event()
    cancel.set()
    assert recover_carved_files(source, [found], str(dest),
                                 cancel_event=cancel) == []


def test_carved_cancel_mid_copy_removes_partial(tmp_path):
    source, found = _carved(tmp_path, "big.bin", b"x" * 300000)
    dest = tmp_path / "out"
    dest.mkdir()
    cancel = threading.Event()
    cancel.set()
    result = recover_carved(source, found, str(dest), cancel_event=cancel)
    assert result.status == "failed"
    assert "Cancelled" in result.notes
    assert not (dest / "big.bin").exists()


def test_recover_files_cancel_between_files(tmp_path):
    cancel = threading.Event()
    cancel.set()
    found = FoundFile(path="/x.txt", name="x.txt", inode=1, size=1)
    assert recover_files(str(tmp_path / "nope"), [found], str(tmp_path),
                         cancel_event=cancel) == []


def test_worker_runs_off_gui_thread_with_progress(qapp, tmp_path):
    source, found = _carved(tmp_path)
    dest = tmp_path / "out"
    worker = RecoverWorker(source, [found], str(dest),
                           recover_fn=recover_carved_files)
    progress, done = [], []
    worker.progress.connect(lambda d, t, n: progress.append((d, t)))
    worker.done.connect(done.append)
    worker.start()
    assert worker.wait(10000)
    qapp.processEvents()
    assert done and done[0][0].status == "successfully recovered"
    assert progress and progress[-1] == (1, 1)
    assert (dest / "a.txt").exists()  # dest created by worker
