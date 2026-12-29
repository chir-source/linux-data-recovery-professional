"""v0.1.5 regression: verified recovery + ignore-by-size.

v0.1.4 said recovery succeeded but no file was in ~/RecoveredFiles
or /root: success came from the intended byte count with no
post-write check, chown guessed candidate paths, and the completion
message/report showed counts without exact paths. These tests pin
the fix: exact path + verified bytes, missing/mismatch/zero-byte
unknown is a loud failure, chown of the exact file and its parents,
reports with exact paths, and the size filter (presets/custom,
skip counts, enforced at recovery).
"""

import json
import os
from pathlib import Path

import pytest

from app.core.deepscan import recover_carved
from app.core.filters import KB, MB, SIZE_PRESETS, SizeFilter, partition_by_size
from app.core.ownership import chown_recovered
from app.core.report import build_report_data, write_recovery_report
from app.core.sessions import FoundFile, SessionStore
from app.core.verified_write import reverify_result, verify_recovered_file
from app.ui.recovery_completion import build_completion_text, completion_counts
from app.ui.recovery_worker import RecoverWorker


def _found(name="a.txt", size=5, **kw):
    return FoundFile(path=f"/docs/{name}", name=name, size=size, **kw)


# -- verify_recovered_file ------------------------------------------------

def test_verify_success_exact_path_and_bytes(tmp_path):
    dest = tmp_path / "docs" / "a.txt"
    dest.parent.mkdir()
    dest.write_bytes(b"hello")
    result = verify_recovered_file(_found(), dest, 5, 5)
    assert result.status == "successfully recovered"
    assert result.recovered_path == str(dest)
    assert result.verified_bytes == 5


def test_verify_missing_file_is_loud_failure(tmp_path):
    dest = tmp_path / "docs" / "a.txt"
    result = verify_recovered_file(_found(), dest, 5, 5)
    assert result.status == "failed"
    assert result.verified_bytes is None
    assert result.recovered_path == str(dest)
    assert "VERIFICATION FAILED" in result.notes
    assert str(dest) in result.notes


def test_verify_size_mismatch_is_failure(tmp_path):
    dest = tmp_path / "a.txt"
    dest.write_bytes(b"hi")  # 2 on disk, writer claimed 5
    result = verify_recovered_file(_found(), dest, 5, 5)
    assert result.status == "failed"
    assert "VERIFICATION FAILED" in result.notes


def test_verify_more_than_expected_is_failure(tmp_path):
    dest = tmp_path / "a.txt"
    dest.write_bytes(b"hello world")
    result = verify_recovered_file(_found(size=5), dest, 11, 5)
    assert result.status == "failed"


def test_verify_zero_byte_unknown_expected_is_failure(tmp_path):
    dest = tmp_path / "a.txt"
    dest.write_bytes(b"")
    result = verify_recovered_file(_found(size=None), dest, 0, None)
    assert result.status == "failed"
    assert "zero bytes" in result.notes


def test_verify_zero_byte_positive_expected_is_failure(tmp_path):
    dest = tmp_path / "a.txt"
    dest.write_bytes(b"")
    assert verify_recovered_file(_found(size=5), dest, 0, 5).status == "failed"


def test_verify_genuinely_empty_file_succeeds(tmp_path):
    dest = tmp_path / "empty.txt"
    dest.write_bytes(b"")
    result = verify_recovered_file(_found("empty.txt", 0), dest, 0, 0)
    assert result.status == "successfully recovered"
    assert result.verified_bytes == 0


def test_verify_partial_keeps_verified_bytes(tmp_path):
    dest = tmp_path / "a.txt"
    dest.write_bytes(b"hel")
    result = verify_recovered_file(_found(size=5), dest, 3, 5)
    assert result.status == "partially recoverable"
    assert result.verified_bytes == 3


def test_verify_symlink_destination_is_failure(tmp_path):
    real = tmp_path / "real.txt"
    real.write_bytes(b"hello")
    link = tmp_path / "a.txt"
    link.symlink_to(real)
    assert verify_recovered_file(_found(), link, 5, 5).status == "failed"


def test_reverify_downgrades_success_without_file(tmp_path):
    found = _found(status="successfully recovered",
                   recovered_path=str(tmp_path / "gone.txt"),
                   verified_bytes=5)
    assert reverify_result(found).status == "failed"


def test_reverify_downgrades_success_without_path():
    found = _found(status="successfully recovered", verified_bytes=5)
    result = reverify_result(found)
    assert result.status == "failed"
    assert "VERIFICATION FAILED" in result.notes


def test_reverify_keeps_partial_partial(tmp_path):
    dest = tmp_path / "a.txt"
    dest.write_bytes(b"hel")
    found = _found(size=5, status="partially recoverable",
                   recovered_path=str(dest), verified_bytes=3)
    result = reverify_result(found)
    assert result.status == "partially recoverable"
    assert result.verified_bytes == 3


# -- carved recovery end to end --------------------------------------------

def test_carved_recovery_records_exact_path(tmp_path):
    source = tmp_path / "img.dd"
    source.write_bytes(b"hello world")
    found = FoundFile(path="/carved/000000000000.txt", name="000000000000.txt",
                      inode="0", size=11, status="signature found")
    dest = tmp_path / "out"
    dest.mkdir()
    result = recover_carved(str(source), found, str(dest))
    assert result.status == "successfully recovered"
    assert result.recovered_path == str(dest / "000000000000.txt")
    assert result.verified_bytes == 11
    assert Path(result.recovered_path).read_bytes() == b"hello world"


def test_carved_zero_size_is_not_success(tmp_path):
    source = tmp_path / "img.dd"
    source.write_bytes(b"hello")
    found = FoundFile(path="/carved/x.txt", name="x.txt", inode="0",
                      size=0, status="signature found")
    dest = tmp_path / "out"
    dest.mkdir()
    assert recover_carved(str(source), found, str(dest)).status == "failed"


# -- worker gate + size filter at recovery ---------------------------------

def _run_worker(qapp, worker):
    done, failed = [], []
    worker.done.connect(done.append)
    worker.failed.connect(failed.append)
    worker.start()
    assert worker.wait(10000)
    qapp.processEvents()
    assert not failed, failed
    return done[0]


def test_worker_downgrades_lying_recovery_fn(qapp, tmp_path):
    """A recovery path claiming success with no file must fail."""
    def lying(source, files, dest, progress=None, cancel_event=None):
        for f in files:
            f.status = "successfully recovered"  # writes nothing
        return files

    worker = RecoverWorker("src", [_found()], str(tmp_path / "out"),
                           recover_fn=lying)
    results = _run_worker(qapp, worker)
    assert results[0].status == "failed"
    assert "VERIFICATION FAILED" in results[0].notes


def test_worker_applies_size_filter_and_counts_skipped(qapp, tmp_path):
    source = tmp_path / "img.dd"
    source.write_bytes(b"x" * 2048)
    small = FoundFile(path="/carved/small.txt", name="small.txt",
                      inode="0", size=10, status="signature found")
    big = FoundFile(path="/carved/big.txt", name="big.txt",
                    inode="0", size=2048, status="signature found")
    from app.core.deepscan import recover_carved_files
    dest = tmp_path / "out"
    worker = RecoverWorker(str(source), [small, big], str(dest),
                           recover_fn=recover_carved_files,
                           size_filter=SizeFilter(min_bytes=100 * KB))
    results = _run_worker(qapp, worker)
    counts = completion_counts(results)
    assert counts["skipped"] == 2  # both under 100 KB: nothing written
    assert counts["recovered"] == 0
    assert not (dest / "small.txt").exists()
    assert not (dest / "big.txt").exists()


def test_worker_recovers_kept_and_skips_rest(qapp, tmp_path):
    source = tmp_path / "img.dd"
    source.write_bytes(b"x" * 2048)
    keep = FoundFile(path="/carved/keep.txt", name="keep.txt",
                     inode="0", size=2048, status="signature found")
    skip = FoundFile(path="/carved/skip.txt", name="skip.txt",
                     inode="0", size=10, status="signature found")
    from app.core.deepscan import recover_carved_files
    dest = tmp_path / "out"
    worker = RecoverWorker(str(source), [keep, skip], str(dest),
                           recover_fn=recover_carved_files,
                           size_filter=SizeFilter(min_bytes=1024))
    results = _run_worker(qapp, worker)
    counts = completion_counts(results)
    assert counts == {"recovered": 1, "partial": 0, "failed": 0, "skipped": 1}
    kept = [f for f in results if f.status == "successfully recovered"][0]
    assert kept.recovered_path == str(dest / "keep.txt")
    assert kept.verified_bytes == 2048


# -- size filter core --------------------------------------------------------

def test_size_filter_bounds_and_unknown():
    filt = SizeFilter(min_bytes=100, max_bytes=1000)
    assert filt.skip_reason(99) is not None
    assert filt.skip_reason(100) is None
    assert filt.skip_reason(1000) is None
    assert filt.skip_reason(1001) is not None
    assert filt.skip_reason(None) is not None
    assert SizeFilter().skip_reason(None) is None


def test_size_filter_invalid_range():
    assert SizeFilter(1000, 100).validate() is not None
    with pytest.raises(ValueError):
        partition_by_size([_found()], SizeFilter(1000, 100))


def test_partition_by_size_marks_skipped_keeps_dirs():
    files = [_found("s.txt", 10), _found("b.txt", 5000),
             FoundFile(path="/docs", name="docs", is_dir=True)]
    kept, skipped = partition_by_size(files, SizeFilter(min_bytes=100))
    assert [f.name for f in kept] == ["b.txt", "docs"]
    assert [f.name for f in skipped] == ["s.txt"]
    assert skipped[0].status == "skipped (size filter)"
    assert "size filter" in skipped[0].notes


def test_size_presets_sane():
    for label, lo, hi in SIZE_PRESETS:
        assert SizeFilter(lo, hi).validate() is None, label
    assert ("Ignore files under 1 MB", MB, None) in SIZE_PRESETS


# -- chown exact file + parents ----------------------------------------------

def test_chown_recovered_walks_to_dest_root_only(tmp_path, monkeypatch):
    dest = tmp_path / "RecoveredFiles"
    nested = dest / "docs" / "sub"
    nested.mkdir(parents=True)
    target = nested / "a.txt"
    target.write_bytes(b"hello")
    chowned = []
    monkeypatch.setattr("app.core.ownership.chown_to_invoking",
                        lambda p, environ=None: chowned.append(Path(p)))
    chown_recovered(target, dest)
    assert chowned == [target, nested, dest / "docs", dest]
    assert tmp_path not in chowned  # never above the destination


# -- report + completion text --------------------------------------------------

def _session(tmp_path):
    store = SessionStore(tmp_path / "sessions.db")
    session = store.create_session("deep", "/tmp/img.dd", "image", "deep")
    store.close()
    return session


def test_report_has_exact_paths_verified_and_skipped(tmp_path):
    dest = tmp_path / "out"
    dest.mkdir()
    recovered_file = dest / "a.txt"
    recovered_file.write_bytes(b"hello")
    files = [
        _found(status="successfully recovered",
               recovered_path=str(recovered_file), verified_bytes=5),
        _found("b.txt", 10, status="skipped (size filter)"),
        _found("c.txt", 10, status="failed",
               recovered_path=str(dest / "c.txt")),
    ]
    paths = write_recovery_report(_session(tmp_path), files, str(dest))
    txt = paths[0].read_text()
    assert f"Destination folder (exact): {dest}" in txt
    assert f"recovered to: {recovered_file}  (verified 5 bytes on disk)" in txt
    assert "Skipped by size filter (not written): 1" in txt
    assert "NOT VERIFIED" in txt
    data = json.loads(paths[1].read_text())
    assert data["summary"]["skipped_size_filter"] == 1
    assert data["files"][0]["recovered_path"] == str(recovered_file)
    assert data["files"][0]["verified_bytes"] == 5
    # Report files themselves exist with the size build_report_data implies.
    assert all(p.is_file() and p.stat().st_size > 0 for p in paths)


def test_completion_text_shows_paths_and_failures(tmp_path):
    dest = tmp_path / "out"
    results = [
        _found(status="successfully recovered",
               recovered_path=str(dest / "a.txt"), verified_bytes=5),
        _found("c.txt", 10, status="failed",
               recovered_path=str(dest / "c.txt"),
               notes="VERIFICATION FAILED: missing"),
    ]
    text = build_completion_text(results, str(dest),
                                 [dest / "recovery-report.txt"])
    assert f"Destination folder (exact): {dest}" in text
    assert f"{dest / 'a.txt'} — 5 bytes" in text
    assert "FAILED — these files were NOT recovered" in text
    assert "VERIFICATION FAILED" in text


# -- sessions persistence -------------------------------------------------------

def test_session_store_persists_recovered_path(tmp_path):
    store = SessionStore(tmp_path / "sessions.db")
    session = store.create_session("quick", "/tmp/img.dd", "image", "quick")
    store.add_found_files(session.id, [_found()])
    store.update_found_file_status(
        session.id, "/docs/a.txt", "successfully recovered", "abc",
        "/home/user/RecoveredFiles/docs/a.txt", 5)
    loaded = store.list_found_files(session.id)
    store.close()
    assert loaded[0].recovered_path == "/home/user/RecoveredFiles/docs/a.txt"
    assert loaded[0].verified_bytes == 5


def test_size_filter_widget_presets_and_custom(qapp):
    from app.ui.size_filter_widget import SizeFilterWidget

    widget = SizeFilterWidget()
    try:
        labels = [label for label, _, _ in SIZE_PRESETS]
        widget.preset_combo.setCurrentIndex(labels.index("Ignore files under 1 MB"))
        assert widget.size_filter() == SizeFilter(min_bytes=MB)
        widget.preset_combo.setCurrentIndex(labels.index("Custom…"))
        widget.min_spin.setValue(50)
        widget.min_unit.setCurrentText("KB")
        widget.max_spin.setValue(2)
        widget.max_unit.setCurrentText("MB")
        assert widget.size_filter() == SizeFilter(50 * KB, 2 * MB)
        widget.min_spin.setValue(5000)  # 5000 KB > 2 MB: invalid, shown
        assert widget.size_filter().validate() is not None
        assert widget.error_label.text() != ""
    finally:
        # Restore the no-limit default so the test leaves no setting
        # behind for the real app/user.
        widget.preset_combo.setCurrentIndex(0)
        widget.min_spin.setValue(0)
        widget.max_spin.setValue(0)
        widget._save()
