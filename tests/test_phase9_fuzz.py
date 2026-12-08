"""Phase 9 parser fuzzing: corrupt images must never crash the app.

Each parser gets seeded mutations of a real image (bit flips, random
bytes, truncation) plus pure random data. The contract is strict:
- header classifiers return a result (never raise);
- volume parsers raise only their own typed error (or ValueError);
- text/hex extractors return None/False (never raise);
- the Rust carver exits 0 and emits valid NDJSON on any input.

A struct.error, IndexError or hang on corrupt input is a bug, not an
acceptable outcome — the fuzz run below would have failed on it.
"""
import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(__file__.rsplit("/", 1)[0]))

from fixtures.build_deep_scan_image import build_deep_scan_image
from fixtures.build_exfat_image import build_exfat_image
from fixtures.build_test_images import (
    build_ext4_image,
    build_fat32_image,
    build_ntfs_image,
)

from app.core.exfat_scan import ExfatVolume
from app.core.ext4_scan import Ext4Error, Ext4Volume
from app.core.fat import FatVolume, parse_bpb
from app.core.filesystems import identify_from_bytes, identify_source
from app.core.fsinfo import describe_filesystem
from app.core.partitions import (
    PartitionError,
    detect_table,
    parse_gpt,
    parse_mbr,
    scan_signatures,
)
from app.core.preview import _docx_text, _image_dimensions, _is_text, _pdf_text
from app.core.quickscan import parse_fls_line

pytestmark = pytest.mark.integration

MUTATIONS_PER_TARGET = 12


def _mutate(path: Path, rng: random.Random) -> None:
    """Apply 1-8 random corruptions to the first 8 MiB of ``path``,
    or truncate it (1 in 6 chance)."""
    data = bytearray(path.read_bytes())
    if rng.random() < 1 / 6:
        path.write_bytes(bytes(data[: rng.randrange(512, len(data))]))
        return
    limit = min(len(data), 8 * 1024 * 1024)
    for _ in range(rng.randrange(1, 9)):
        off = rng.randrange(0, limit)
        n = rng.randrange(1, 17)
        data[off:off + n] = os.urandom(n)
    path.write_bytes(bytes(data))


def _scanner_bin() -> str:
    return str(Path(__file__).resolve().parents[1]
               / "scanner" / "target" / "release" / "ldr-scanner")


# ---------------------------------------------------------------- header parsers


@pytest.mark.parametrize("seed", range(20))
def test_fuzz_header_parsers_never_raise(seed):
    rng = random.Random(10_000 + seed)
    data = os.urandom(rng.randrange(0, 8192))
    assert identify_from_bytes(data).kind in (
        "fat12", "fat16", "fat32", "exfat", "ntfs",
        "ext2", "ext3", "ext4", "unknown")
    assert parse_bpb(data) is None or hasattr(parse_bpb(data), "fat_type")
    assert _image_dimensions(data) is None or isinstance(_image_dimensions(data), tuple)
    assert _docx_text(data) is None or isinstance(_docx_text(data), str)
    assert _pdf_text(data) is None or isinstance(_pdf_text(data), str)
    assert isinstance(_is_text(data), bool)
    assert parse_fls_line(data.decode("utf-8", errors="replace")) is None or True


def test_fuzz_fls_lines(tmp_path):
    rng = random.Random(42)
    lines = [
        "r/r 12:\tfile.txt",
        "r/r * 12:\t_deleted",
        "d/d 2:\t.",
        "r/r 64-128-2:\t$OrphanFiles/x.txt",
        "\x00\x01\x02 binary \xff\xfe",
        "r/r not-a-number:\tweird",
        "r/r 999999999999999999999999:\tbig",
        "x/y 1:\tnope",
        "",
        "r/r 5:\t" + "A" * 5000,
    ]
    for _ in range(30):
        lines.append("".join(rng.choice("abcXYZ012\t/:*. -\n\x00\xff") for _ in range(rng.randrange(0, 120))))
    for line in lines:
        parse_fls_line(line)  # must never raise


# ---------------------------------------------------------------- volume parsers


def _fuzz_volume(tmp_path, base_builder, open_fn, allowed_errors, use_fn=None):
    """Build a real image, mutate it 12 ways, and open/parse each copy.
    Only ``allowed_errors`` may be raised."""
    rng = random.Random(99)
    base = tmp_path / "base.img"
    base_builder(base)
    for i in range(MUTATIONS_PER_TARGET):
        copy = tmp_path / f"m{i}.img"
        shutil.copy(base, copy)
        _mutate(copy, rng)
        vol = None
        try:
            vol = open_fn(str(copy))
            if use_fn is not None:
                use_fn(vol)
        except allowed_errors:
            pass
        finally:
            # Close the volume if it opened (its SafeReader holds an fd).
            if vol is not None:
                try:
                    vol.close()
                except Exception:
                    pass
            if copy.exists():
                copy.unlink()


def test_fuzz_fat_volume(tmp_path):
    _fuzz_volume(
        tmp_path,
        lambda p: build_fat32_image(p, {"a.txt": b"hello"}, deleted=["a.txt"]),
        FatVolume, (ValueError,),
        use_fn=lambda v: v.find_deleted_entry("_.txt", 5),
    )


def test_fuzz_exfat_volume(tmp_path):
    _fuzz_volume(
        tmp_path,
        lambda p: build_exfat_image(
            p, [{"name": "keep.txt", "data": b"keep"}],
            deleted=[{"name": "a.txt", "data": b"hello"}]),
        ExfatVolume, (ValueError,),
        use_fn=lambda v: v.find_deleted_entry("A.TXT"),
    )


def test_fuzz_ext4_volume(tmp_path):
    def _use(vol: Ext4Volume):
        vol.find_deleted()

    _fuzz_volume(
        tmp_path,
        lambda p: build_ext4_image(p, {"a.txt": b"hello"}, deleted=["a.txt"]),
        Ext4Volume, (Ext4Error, ValueError, OSError),
        use_fn=_use,
    )


def test_fuzz_partitions(tmp_path):
    rng = random.Random(7)
    base = tmp_path / "disk.img"
    build_ext4_image(base, {"a.txt": b"x"}, deleted=[])
    for i in range(MUTATIONS_PER_TARGET):
        copy = tmp_path / f"p{i}.img"
        shutil.copy(base, copy)
        _mutate(copy, rng)
        data = copy.read_bytes()
        try:
            parse_mbr(data[:512])
        except PartitionError:
            pass
        try:
            parse_gpt(str(copy))
        except PartitionError:
            pass
        # detect_table / scan_signatures must never raise at all.
        kind, parts, detail = detect_table(str(copy))
        assert kind in ("gpt", "mbr", "none")
        found = scan_signatures(str(copy))
        assert isinstance(found, list)
        copy.unlink()


def test_fuzz_describe_filesystem(tmp_path):
    rng = random.Random(5)
    base = tmp_path / "base.img"
    build_ext4_image(base, {"a.txt": b"x"}, deleted=[])
    for i in range(8):
        copy = tmp_path / f"d{i}.img"
        shutil.copy(base, copy)
        _mutate(copy, rng)
        rows = describe_filesystem(str(copy))  # must never raise
        assert isinstance(rows, list) and rows
        copy.unlink()


# ---------------------------------------------------------------- carver


def test_fuzz_carver_random_data(tmp_path):
    rng = random.Random(1234)
    img = tmp_path / "rand.raw"
    img.write_bytes(os.urandom(8 * 1024 * 1024))
    result = subprocess.run(
        [_scanner_bin(), "carve", "--source", str(img)],
        capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[:500]
    for line in result.stdout.splitlines():
        json.loads(line)  # every line is valid NDJSON
    done = [json.loads(l) for l in result.stdout.splitlines()
            if json.loads(l).get("type") == "done"]
    assert len(done) == 1


def test_fuzz_carver_mutated_fixture(tmp_path):
    rng = random.Random(77)
    img = tmp_path / "mut.raw"
    build_deep_scan_image(img)
    _mutate(img, rng)
    result = subprocess.run(
        [_scanner_bin(), "carve", "--source", str(img)],
        capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[:500]
    for line in result.stdout.splitlines():
        parsed = json.loads(line)
        assert parsed["type"] in ("progress", "checkpoint", "file", "done", "error")
