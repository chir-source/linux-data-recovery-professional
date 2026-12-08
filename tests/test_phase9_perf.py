"""Phase 9 performance tests: the 4 GiB RAM / i3 budget, verified.

Every measurement runs the work in a subprocess and samples its peak
RSS from /proc/<pid>/status (VmHWM) while it runs, so the numbers are
the work's own memory, not pytest's. Throughput bounds are deliberately
lenient (the dev VM is shared and loaded); the point is to record the
measured numbers and prove the design stays chunked and bounded.
"""
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(__file__.rsplit("/", 1)[0]))

from fixtures.build_deep_scan_image import _png_1x1
from fixtures.build_test_images import build_ext4_image

pytestmark = pytest.mark.integration

# The product's performance budget (ARCHITECTURE.md): the app must run
# on 4 GiB RAM / i3. These are the per-operation ceilings we verify.
SCANNER_PEAK_RSS_MB = 128
APP_PEAK_RSS_MB = 512
MIN_CARVE_MB_S = 20
MIN_IMAGE_MB_S = 20


def _measure(cmd: list[str]) -> tuple[float, int]:
    """Run ``cmd``; return (wall seconds, peak RSS bytes)."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    peak = 0
    started = time.time()
    assert proc.pid is not None
    while proc.poll() is None:
        try:
            status = Path(f"/proc/{proc.pid}/status").read_text()
            for line in status.splitlines():
                if line.startswith("VmHWM:"):
                    peak = max(peak, int(line.split()[1]) * 1024)
        except (OSError, ValueError, IndexError):
            pass
        time.sleep(0.05)
    wall = time.time() - started
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} exited {proc.returncode}")
    return wall, peak


def _big_raw_image(path: Path, size_mb: int = 256, seed: int = 7) -> dict:
    """256 MiB of random data with 10 real PNGs at scattered offsets.
    Random data is the worst case for the carver: it must scan
    everything and reject false signatures."""
    import random

    rng = random.Random(seed)
    png = _png_1x1()
    offsets = sorted(rng.sample(range(1024, size_mb * 1024 * 1024 - 1024), 10))
    with open(path, "wb") as f:
        written = 0
        total = size_mb * 1024 * 1024
        chunk = 1024 * 1024
        while written < total:
            want = min(chunk, total - written)
            f.write(os.urandom(want))
            written += want
        for off in offsets:
            f.seek(off)
            f.write(png)
    return {"png_offsets": offsets, "png_size": len(png), "size": total}


def _scanner_bin() -> str:
    root = Path(__file__).resolve().parents[1]
    return str(root / "scanner" / "target" / "release" / "ldr-scanner")


def test_carver_throughput_and_memory(tmp_path):
    img = tmp_path / "big.raw"
    manifest = _big_raw_image(img)
    wall, peak = _measure([_scanner_bin(), "carve", "--source", str(img)])
    mb_s = manifest["size"] / 1024 / 1024 / wall
    print(f"\ncarver: {manifest['size'] / 1024 / 1024:.0f} MiB in {wall:.1f} s "
          f"({mb_s:.0f} MB/s), peak RSS {peak / 1024 / 1024:.1f} MiB")
    assert mb_s >= MIN_CARVE_MB_S
    assert peak <= SCANNER_PEAK_RSS_MB * 1024 * 1024


def test_carver_finds_embedded_files_in_big_image(tmp_path):
    img = tmp_path / "big.raw"
    manifest = _big_raw_image(img)
    from app.core.deepscan import run_carve_sync

    started = time.time()
    files, stats = run_carve_sync(str(img), formats=["png"])
    wall = time.time() - started
    found_offsets = sorted(int(f.inode) for f in files)
    assert found_offsets == manifest["png_offsets"]
    print(f"\ndeep scan (python client): {wall:.1f} s for "
          f"{manifest['size'] / 1024 / 1024:.0f} MiB, {len(files)} PNGs found")


def test_imaging_throughput_and_memory(tmp_path):
    img = tmp_path / "src" / "big.raw"
    img.parent.mkdir()
    manifest = _big_raw_image(img)
    dest = tmp_path / "out" / "big.img"
    dest.parent.mkdir()
    driver = tmp_path / "image_driver.py"
    driver.write_text(
        "import sys\n"
        "sys.path.insert(0, '.')\n"
        "from app.core.imaging import create_image\n"
        f"create_image({str(img)!r}, {str(dest)!r})\n"
    )
    wall, peak = _measure([sys.executable, str(driver)])
    mb_s = manifest["size"] / 1024 / 1024 / wall
    print(f"\nimaging: {manifest['size'] / 1024 / 1024:.0f} MiB in {wall:.1f} s "
          f"({mb_s:.0f} MB/s), peak RSS {peak / 1024 / 1024:.1f} MiB")
    assert dest.stat().st_size == manifest["size"]
    assert mb_s >= MIN_IMAGE_MB_S
    assert peak <= APP_PEAK_RSS_MB * 1024 * 1024


def test_quick_scan_many_files(tmp_path):
    """ext4 image with 200 files, 50 deleted: quick scan stays fast."""
    src_dir = tmp_path / "many-src"
    src_dir.mkdir()
    for i in range(200):
        (src_dir / f"file{i:03d}.txt").write_bytes(b"x" * (i % 100 + 1) * 10)
    img = tmp_path / "many.img"
    deleted = [f"file{i:03d}.txt" for i in range(0, 200, 4)]
    files = {f"file{i:03d}.txt": b"x" * (i % 100 + 1) * 10 for i in range(200)}
    build_ext4_image(img, files, deleted=deleted)
    from app.core.quickscan import quick_scan_deleted

    started = time.time()
    found = quick_scan_deleted(str(img))
    wall = time.time() - started
    print(f"\nquick scan: {len(found)} deleted files in {wall:.2f} s")
    assert len(found) == 50
    assert wall < 30


def test_session_store_10k_files(tmp_path):
    from app.core.sessions import FoundFile, SessionStore

    store = SessionStore(tmp_path / "big.db")
    session = store.create_session("perf", "/tmp/big.img", "image", "quick")
    files = [
        FoundFile(path=f"/dir/file{i:05d}.txt", name=f"file{i:05d}.txt",
                  size=i * 10, inode=str(i), deleted=True,
                  status="metadata found")
        for i in range(10_000)
    ]
    started = time.time()
    store.add_found_files(session.id, files)
    insert_s = time.time() - started
    started = time.time()
    listed = store.list_found_files(session.id)
    list_s = time.time() - started
    store.close()
    print(f"\nsession store: 10k files inserted in {insert_s:.2f} s, "
          f"listed in {list_s:.2f} s, db {Path(tmp_path / 'big.db').stat().st_size / 1024:.0f} KiB")
    assert len(listed) == 10_000
    assert insert_s < 10
    assert list_s < 2
