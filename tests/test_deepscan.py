"""Deep scan (carving) tests — Phase 4.

The scanner is the Rust ``ldr-scanner carve`` binary; these tests drive
it through the Python client on a synthetic raw image built by
``tests/fixtures/build_deep_scan_image.py`` (real files at known offsets
in random filler, one JPEG straddling the 1 MiB chunk boundary).
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

import pytest

from app.core.deepscan import (
    DeepScanClient,
    DeepScanError,
    recover_carved,
    run_carve_sync,
)
from app.core.envcheck import scanner_binary_path
from fixtures.build_deep_scan_image import build_deep_scan_image

pytestmark = pytest.mark.integration


def _needs_scanner():
    if scanner_binary_path() is None:
        pytest.skip("ldr-scanner binary not built")


def test_carve_finds_all_formats_at_exact_offsets(tmp_path):
    _needs_scanner()
    image = tmp_path / "deep.img"
    manifest = build_deep_scan_image(image)
    found, stats = run_carve_sync(str(image))
    assert stats["files_found"] == 15
    assert len(found) == 15
    for fmt, info in manifest.items():
        ext = "jpg" if fmt.startswith("jpg") else fmt
        matches = [
            f for f in found
            if f.path.endswith("." + ext) and int(f.inode) == info["offset"]
        ]
        assert matches, f"{fmt} at offset {info['offset']} not found"
        assert matches[0].size == info["size"], f"{fmt} size wrong"
        assert matches[0].status == "signature found"


def test_carve_resume_finds_rest_without_duplicates(tmp_path):
    _needs_scanner()
    image = tmp_path / "deep.img"
    manifest = build_deep_scan_image(image)
    full, _ = run_carve_sync(str(image))
    # Resume from the middle of the image: only the boundary JPEG and
    # the TXT file live past 600000, and neither may be reported twice.
    resumed, _ = run_carve_sync(str(image), start_offset=600_000)
    assert {f.path for f in resumed} == {
        f.path for f in full if int(f.inode) >= 600_000
    }
    assert len({f.path for f in full + resumed}) == len(full)


def test_carve_format_filter(tmp_path):
    _needs_scanner()
    image = tmp_path / "deep.img"
    build_deep_scan_image(image)
    found, _ = run_carve_sync(str(image), formats=["png"])
    assert len(found) == 1
    assert found[0].path.endswith(".png")


def test_recover_carved_byte_for_byte(tmp_path):
    _needs_scanner()
    image = tmp_path / "deep.img"
    manifest = build_deep_scan_image(image)
    found, _ = run_carve_sync(str(image))
    dest = tmp_path / "recovered"
    for f in found:
        result = recover_carved(str(image), f, str(dest))
        assert result.status == "successfully recovered", f.name
        data = (dest / result.name).read_bytes()
        # The RAR is cap-sized: its span includes filler up to the next
        # signature, so its hash cannot match the embedded file. Every
        # other format is sized exactly and must match byte-for-byte.
        if result.name.endswith(".rar"):
            assert len(data) == f.size
            assert data[:7] == b"Rar!\x1a\x07\x00"
            continue
        want = next(
            info["sha256"] for info in manifest.values()
            if info["offset"] == int(f.inode)
        )
        assert hashlib.sha256(data).hexdigest() == want, f.name


def test_deep_scan_pause_and_resume(tmp_path):
    """Pause mid-scan on a large image, resume into the same session.

    A resumed scan restarts from the last 1 MiB checkpoint, so it may
    re-emit files found just before the pause — the session store must
    hold each file exactly once (UNIQUE + INSERT OR IGNORE).
    """
    _needs_scanner()
    from app.core.sessions import SessionStore

    image = tmp_path / "big.img"
    manifest = build_deep_scan_image(image)
    # Pad the image so the scan takes long enough to pause mid-way:
    # 128 MiB of zeros after the test files.
    with open(image, "ab") as out:
        out.write(b"\x00" * (128 * 1024 * 1024))
    store = SessionStore(db_path=tmp_path / "sessions.db")
    session = store.create_session("pause test", str(image), "image", "deep")
    client = DeepScanClient(str(image), session_id=session.id, store=store)
    got: list = []
    client.on_file = got.append
    errors: list[str] = []
    client.on_error = errors.append
    client.start()
    time.sleep(0.15)
    checkpoint = client.pause()
    assert not errors
    assert checkpoint <= image.stat().st_size
    client2 = DeepScanClient(str(image), session_id=session.id, store=store)
    got2: list = []
    client2.on_file = got2.append
    client2.on_error = errors.append
    client2.start(start_offset=checkpoint)
    client2.wait(timeout=30)
    assert not errors
    all_found = {f.path for f in got + got2}
    expected = {f"/carved/{info['offset']:012d}.{('jpg' if fmt.startswith('jpg') else fmt)}"
                for fmt, info in manifest.items()}
    assert all_found == expected
    stored = store.list_found_files(session.id)
    assert len(stored) == 15
    assert len({f.path for f in stored}) == 15  # no duplicates in the store
    assert store.get_session(session.id).checkpoint_offset >= checkpoint


def test_deep_scan_page_finds_files(qapp, tmp_path):
    """The real Deep Scan page, driven headlessly, finds carved files."""
    _needs_scanner()
    from PySide6.QtWidgets import QApplication

    from app.ui.deepscan_page import DeepScanPage

    image = tmp_path / "deep.img"
    build_deep_scan_image(image)
    page = DeepScanPage()
    try:
        assert not page.scan_button.isEnabled()
        page._set_source(str(image), "image")
        assert page.scan_button.isEnabled()
        page._start_scan()
        deadline = time.time() + 30
        while page.client is not None and page.client.running and time.time() < deadline:
            QApplication.processEvents()
            time.sleep(0.05)
        # The process may exit before its reader thread enqueues the
        # final lines: join the reader thread first (all events are then
        # in the queue), then drain on this thread.
        if page.client is not None:
            page.client.wait(timeout=10)
        page._drain_events()
        QApplication.processEvents()
        assert len(page.found) == 15
        assert "15 file(s) found" in page.status_label.text()
        assert page.table.rowCount() == 15
    finally:
        if page.client is not None and page.client.running:
            page.client.pause()
        page.close()
