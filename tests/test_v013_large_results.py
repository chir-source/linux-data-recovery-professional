"""v0.1.3 regression: Deep Scan not responding at 13,680 files.

Root causes fixed: per-row checkbox widgets + table items, Pause
joining the reader thread on the GUI thread, progress queueing behind
file events, and per-flush COUNT(*) over the session.
"""

from __future__ import annotations

import time

from app.core.sessions import FoundFile, SessionStore


def _file(n: int) -> FoundFile:
    return FoundFile(
        path=f"/carved/{n:012d}.txt", name=f"{n:012d}.txt",
        inode=str(n), size=100, is_dir=False, deleted=True,
        status="signature found",
    )


def test_100k_results_drain_bounded_and_model_virtualised(qapp):
    from PySide6.QtWidgets import QTableView

    from app.ui.deepscan_page import DRAIN_MAX_EVENTS, DeepScanPage

    page = DeepScanPage()
    try:
        assert isinstance(page.table, QTableView)
        total = 100_000
        for i in range(total):
            page._events.put(("file", _file(i)))
        page._pending_progress = (4_300_000_000, 300_000_000_000, 1, 1)
        ticks = 0
        worst = 0.0
        while not page._events.empty():
            start = time.monotonic()
            page._drain_events()
            worst = max(worst, time.monotonic() - start)
            ticks += 1
            assert len(page.found) <= ticks * DRAIN_MAX_EVENTS
        assert len(page.found) == total
        assert page.model.rowCount() == total
        # No tick may monopolise the GUI thread (old code built a
        # checkbox widget + 5 items per row inside the tick).
        assert worst < 0.05, f"slowest drain tick {worst:.3f}s"
        # Progress rendered despite the file backlog.
        assert page._last_progress is not None
        # Select all/none + selected are plain-bool O(n), no widgets.
        assert page.model.checked_count == total
        page._set_all_checked(False)
        assert page._selected_files() == []
        page._set_all_checked(True)
        assert len(page._selected_files()) == total
    finally:
        page.close()


def test_pause_does_not_block_gui_thread(qapp):
    from app.ui.deepscan_page import DeepScanPage

    page = DeepScanPage()
    try:
        class SlowClient:
            def pause(self):
                time.sleep(1.0)
                return 12345

        page.client = SlowClient()  # type: ignore[assignment]
        page._scanning = True
        start = time.monotonic()
        page._pause_scan()
        assert time.monotonic() - start < 0.2  # returned immediately
        assert not page.pause_button.isEnabled()
        deadline = time.time() + 5
        while page._terminal is None and time.time() < deadline:
            time.sleep(0.05)
        page._drain_events()
        assert page.checkpoint == 12345
        assert page.resume_button.isEnabled()
    finally:
        page.close()


def test_bulk_store_insert_dedupe_and_count(tmp_path):
    store = SessionStore(db_path=tmp_path / "s.db")
    session = store.create_session("big", "/dev/null", "partition", "deep")
    files = [_file(i) for i in range(20_000)]
    start = time.monotonic()
    assert store.add_found_files(session.id, files) == 20_000
    # Re-adding the same batch (resume re-emit) adds nothing.
    assert store.add_found_files(session.id, files) == 0
    assert store.add_found_files(session.id, [_file(20_000)]) == 1
    elapsed = time.monotonic() - start
    assert elapsed < 10, f"bulk insert too slow: {elapsed:.1f}s"
    assert store.get_session(session.id).files_found == 20_001
    store.close()
