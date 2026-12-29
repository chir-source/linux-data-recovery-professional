"""Phase 9 safety + interruption/resume tests.

The safety invariants from the original brief, verified rather than
asserted in prose: the source is never written, recovery never lands
on the source device, destinations cannot be escaped, previews never
execute, and no code path uses sudo, a shell, or the network.
"""
import hashlib
import os
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(__file__.rsplit("/", 1)[0]))

from fixtures.build_deep_scan_image import build_deep_scan_image
from fixtures.build_test_images import build_ext4_image

from app.core.deepscan import DeepScanClient, run_carve_sync
from app.core.preview import preview_file
from app.core.quickscan import QuickScanError, quick_scan_deleted, recover_file, run_fls
from app.core.safe_reader import SafeReader, validate_destination
from app.core.sessions import FoundFile, SessionStore

pytestmark = pytest.mark.integration


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------- source safety


def test_source_unchanged_after_full_scan_and_recovery(tmp_path):
    """Quick scan + deep scan + preview + recovery must not modify the
    source image by even one byte."""
    img = tmp_path / "src.img"
    build_ext4_image(
        img,
        {"doc.txt": b"hello\n" * 100, "photo.png": bytes.fromhex(
            "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
            "0000000c4944415478da6360000000020001e221bc330000000049454e44ae426082")},
        deleted=["doc.txt", "photo.png"],
    )
    before = _sha256(img)
    mtime_before = img.stat().st_mtime_ns
    found = quick_scan_deleted(str(img))
    assert len(found) == 2
    dest = tmp_path / "out"
    dest.mkdir()
    for f in found:
        recover_file(str(img), f, str(dest))
        preview_file(str(img), f)
    deep_img = tmp_path / "deep.img"
    build_deep_scan_image(deep_img)
    run_carve_sync(str(deep_img))
    assert _sha256(img) == before
    assert img.stat().st_mtime_ns == mtime_before


def test_safe_reader_is_read_only(tmp_path):
    img = tmp_path / "r.img"
    img.write_bytes(b"abc" * 100)
    with SafeReader(str(img)).open() as reader:
        fd = reader._fd
        assert fd is not None
        with pytest.raises(OSError):
            os.write(fd, b"evil")
    assert img.read_bytes() == b"abc" * 100


def test_validate_destination_refuses_source_folder(tmp_path):
    src = tmp_path / "src.img"
    src.write_bytes(b"x" * 100)
    # Recovering into the source image's own folder is refused.
    assert validate_destination(str(src), str(tmp_path))
    # A sibling folder is fine.
    out = tmp_path / "out"
    assert validate_destination(str(src), str(out)) == []


def test_recovery_refuses_traversal_and_overwrite(tmp_path):
    img = tmp_path / "src.img"
    build_ext4_image(img, {"a.txt": b"data"}, deleted=["a.txt"])
    found = quick_scan_deleted(str(img))
    assert len(found) == 1
    dest = tmp_path / "out"
    dest.mkdir()
    evil = FoundFile(path="/../escape.txt", name="../escape.txt", size=4,
                     inode=found[0].inode, deleted=True, status="metadata found")
    with pytest.raises(QuickScanError):
        recover_file(str(img), evil, str(dest))
    assert not (tmp_path / "escape.txt").exists()
    # Overwriting an existing recovered file is refused.
    recover_file(str(img), found[0], str(dest))
    assert (dest / "a.txt").read_bytes() == b"data"
    with pytest.raises(QuickScanError):
        recover_file(str(img), found[0], str(dest))


def test_preview_never_executes(tmp_path):
    """A script that would create a marker file if executed must only
    ever be shown as text."""
    marker = tmp_path / "EXECUTED"
    script = f"#!/bin/sh\ntouch {marker}\n".encode()
    img = tmp_path / "s.img"
    build_ext4_image(img, {"run.sh": script, "run.py": script}, deleted=["run.sh", "run.py"])
    found = {f.name: f for f in quick_scan_deleted(str(img))}
    for name in ("run.sh", "run.py"):
        preview = preview_file(str(img), found[name])
        assert preview.kind == "text"
        assert "touch" in (preview.text or "")
    assert not marker.exists()


def test_no_sudo_shell_or_network_in_app_code():
    """The app never shells out to sudo/pkexec, never uses a shell,
    and never touches the network. User-facing *guidance* that names
    pkexec (safe_reader.py tells the user how to run the app with
    elevated privileges themselves) is allowed — string literals are
    stripped before scanning, so only executable code is checked.
    Qt's ``dialog.exec()`` / ``app.exec()`` are method calls, not
    Python's ``exec()`` builtin — the regex excludes ``.exec(``."""
    import io
    import re
    import tokenize

    root = Path(__file__).resolve().parents[1] / "app"
    banned_substrings = ("sudo", "pkexec", "socket", "urllib", "requests",
                         "http.client", "shell=True", "os.system")
    banned_calls = [re.compile(r"(?<![\w.])eval\s*\("),
                    re.compile(r"(?<![\w.])exec\s*\(")]
    offenders = []
    for py in root.rglob("*.py"):
        # Blank out every string literal (docstrings included) and
        # comment with the real tokenizer, preserving line numbers —
        # a line regex cannot tell a docstring mentioning pkexec
        # from code invoking it.
        source = py.read_text(encoding="utf-8")
        lines = source.splitlines()
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type in (tokenize.STRING, tokenize.COMMENT):
                for row in range(tok.start[0], tok.end[0] + 1):
                    line = lines[row - 1]
                    start = tok.start[1] if row == tok.start[0] else 0
                    end = tok.end[1] if row == tok.end[0] else len(line)
                    lines[row - 1] = line[:start] + " " * (end - start) + line[end:]
        for lineno, code in enumerate(lines, 1):
            for token in banned_substrings:
                if token in code:
                    offenders.append(f"{py.relative_to(root)}:{lineno}: {token}")
            for pattern in banned_calls:
                if pattern.search(code):
                    offenders.append(
                        f"{py.relative_to(root)}:{lineno}: {pattern.pattern}")
    assert offenders == []
    # The guidance itself must still be there: the user has to be told.
    assert "pkexec linux-data-recovery" in (
        root / "core" / "safe_reader.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------- interruption


def test_deep_scan_survives_killed_scanner_and_resumes(tmp_path):
    """SIGKILL the scanner mid-carve (as a crash would), then resume
    from the persisted checkpoint: no file is lost or duplicated."""
    img = tmp_path / "deep.img"
    build_deep_scan_image(img)
    # Pad to 129 MiB so the scan runs long enough to kill mid-way.
    with open(img, "ab") as f:
        f.write(b"\x00" * (128 * 1024 * 1024))
    store = SessionStore(tmp_path / "s.db")
    session = store.create_session("kill test", str(img), "image", "deep")
    client = DeepScanClient(str(img), session_id=session.id, store=store)
    seen: list[FoundFile] = []
    client.on_file = seen.append
    client.start()
    time.sleep(0.3)
    assert client.proc is not None
    client.proc.kill()  # the crash
    client.wait()
    checkpoint = store.get_session(session.id).checkpoint_offset
    assert checkpoint >= 0
    # Resume from the checkpoint into the same session.
    resumed: list[FoundFile] = []
    client2 = DeepScanClient(str(img), session_id=session.id, store=store)
    client2.on_file = resumed.append
    client2.start(start_offset=checkpoint)
    client2.wait()
    full, _ = run_carve_sync(str(img))
    union = {f.path for f in seen} | {f.path for f in resumed}
    assert union == {f.path for f in full}
    # The session store holds exactly the full set, deduplicated.
    stored = store.list_found_files(session.id)
    assert {f.path for f in stored} == {f.path for f in full}
    store.close()


def test_imaging_cancel_leaves_partial_image(tmp_path):
    from app.core.imaging import create_image

    src = tmp_path / "src" / "big.raw"
    src.parent.mkdir()
    src.write_bytes(os.urandom(64 * 1024 * 1024))
    dest = tmp_path / "out" / "big.img"
    dest.parent.mkdir()
    cancel = threading.Event()
    result_holder: list = []

    def run():
        result_holder.append(create_image(str(src), str(dest), cancel=cancel))

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.05)
    cancel.set()
    thread.join()
    result = result_holder[0]
    assert not result.complete
    assert 0 < result.bytes_written < result.bytes_total
    assert dest.stat().st_size == result.bytes_written


def test_quick_scan_cancel_stops_fls(tmp_path):
    img = tmp_path / "q.img"
    build_ext4_image(img, {"a.txt": b"x"}, deleted=["a.txt"])
    cancel = threading.Event()
    cancel.set()  # already cancelled before starting
    started = time.time()
    found = list(run_fls(str(img), cancel=cancel))
    assert time.time() - started < 10
    assert found == []
