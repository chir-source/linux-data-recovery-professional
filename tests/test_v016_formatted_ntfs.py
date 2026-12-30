"""v0.1.6: old NTFS MFT records under a new (ext4) filesystem.

Synthetic image: ext4-ish header at the start, surviving NTFS FILE
records later, and a fragmented file whose fragments are scattered.
Recovery must rebuild it byte-for-byte to a different folder and
verify on disk; compressed data must be refused, not garbled.
"""

from __future__ import annotations

import hashlib
import struct

from app.core.ntfs_formatted import (
    confidence_of,
    decode_runlist,
    parse_mft_record,
    recover_formatted_files,
    scan_formatted_ntfs,
)
from app.core.sessions import SessionStore

CLUSTER = 4096
RECORD = 1024


def _attr(attr_type: int, value: bytes, name: str = "") -> bytes:
    name_b = name.encode("utf-16-le")
    header = 24
    name_off = header
    value_off = header + len(name_b)
    value_off = (value_off + 7) & ~7
    total = (value_off + len(value) + 7) & ~7
    buf = bytearray(total)
    struct.pack_into("<I", buf, 0, attr_type)
    struct.pack_into("<I", buf, 4, total)
    buf[8] = 0
    buf[9] = len(name)
    struct.pack_into("<H", buf, 10, name_off if name else 0)
    struct.pack_into("<I", buf, 16, len(value))
    struct.pack_into("<H", buf, 20, value_off)
    buf[name_off:name_off + len(name_b)] = name_b
    buf[value_off:value_off + len(value)] = value
    return bytes(buf)


def _filename_attr(name: str, parent: int, real_size: int) -> bytes:
    name_b = name.encode("utf-16-le")
    value = bytearray(66 + len(name_b))
    struct.pack_into("<Q", value, 0, parent)
    struct.pack_into("<Q", value, 40, real_size)
    struct.pack_into("<Q", value, 48, real_size)
    value[64] = len(name)
    value[65] = 1  # Win32 namespace
    value[66:] = name_b
    return _attr(0x30, bytes(value))


def _runlist(runs: list[tuple[int | None, int]]) -> bytes:
    out = bytearray()
    lcn = 0
    for target, length in runs:
        len_b = length.to_bytes((length.bit_length() + 7) // 8 or 1, "little")
        if target is None:
            out.append(len(len_b))
            out += len_b
        else:
            delta = target - lcn
            lcn = target
            for size in range(1, 9):
                try:
                    off_b = delta.to_bytes(size, "little", signed=True)
                    break
                except OverflowError:
                    continue
            out.append((len(off_b) << 4) | len(len_b))
            out += len_b + off_b
    out.append(0)
    return bytes(out)


def _data_attr(runs, real_size, flags=0, start_vcn=0):
    total_clusters = sum(length for _l, length in runs)
    run_b = _runlist(runs)
    header = 64
    total = (header + len(run_b) + 7) & ~7
    buf = bytearray(total)
    struct.pack_into("<I", buf, 0, 0x80)
    struct.pack_into("<I", buf, 4, total)
    buf[8] = 1  # non-resident
    struct.pack_into("<H", buf, 12, flags)
    struct.pack_into("<Q", buf, 16, start_vcn)
    struct.pack_into("<Q", buf, 24, start_vcn + total_clusters - 1)
    struct.pack_into("<H", buf, 32, header)
    struct.pack_into("<Q", buf, 40, total_clusters * CLUSTER)
    struct.pack_into("<Q", buf, 48, real_size)
    struct.pack_into("<Q", buf, 56, real_size)
    buf[header:header + len(run_b)] = run_b
    return bytes(buf)


def _record(number, attrs, *, in_use=True, is_dir=False, base_ref=0, seq=1):
    buf = bytearray(RECORD)
    buf[0:4] = b"FILE"
    usa_off = 48
    struct.pack_into("<H", buf, 4, usa_off)
    struct.pack_into("<H", buf, 6, RECORD // 512 + 1)
    struct.pack_into("<H", buf, 16, seq)
    attr_off = 56
    struct.pack_into("<H", buf, 20, attr_off)
    struct.pack_into("<H", buf, 22, (1 if in_use else 0) | (2 if is_dir else 0))
    pos = attr_off
    for attr in attrs:
        buf[pos:pos + len(attr)] = attr
        pos += len(attr)
    struct.pack_into("<I", buf, pos, 0xFFFFFFFF)
    pos += 8
    struct.pack_into("<I", buf, 24, pos)       # used
    struct.pack_into("<I", buf, 28, RECORD)    # allocated
    struct.pack_into("<Q", buf, 32, base_ref)
    struct.pack_into("<I", buf, 44, number)
    # Fixup: save sector tails into USA, stamp sequence word.
    struct.pack_into("<H", buf, usa_off, 0xBEEF)
    for i in (1, 2):
        end = i * 512 - 2
        buf[usa_off + i * 2:usa_off + i * 2 + 2] = buf[end:end + 2]
        struct.pack_into("<H", buf, end, 0xBEEF)
    return bytes(buf)


def _image(tmp_path):
    """64 MiB image: ext4 header, old MFT records, fragmented data."""
    size = 64 * 1024 * 1024
    img = bytearray(size)
    # ext4 superblock magic at 1024+56, as after formatting to ext4.
    struct.pack_into("<H", img, 1024 + 56, 0xEF53)
    # Fragmented photo: 3 fragments, 100_000 bytes.
    photo = bytes((i * 7) % 256 for i in range(100_000))
    runs = [(2000, 10), (500, 10), (9000, 5)]  # clusters, scattered
    offset = 0
    for lcn, length in runs:
        chunk = photo[offset:offset + length * CLUSTER]
        img[lcn * CLUSTER:lcn * CLUSTER + len(chunk)] = chunk
        offset += len(chunk)
    small = b"hello resident world"
    records = [
        _record(5, [_filename_attr(".", 5, 0)], is_dir=True),
        _record(40, [_filename_attr("Photos", 5, 0)], is_dir=True),
        _record(64, [_filename_attr("photo.jpg", 40, len(photo)),
                     _data_attr(runs, len(photo))]),
        _record(65, [_filename_attr("note.txt", 40, len(small)),
                     _attr(0x80, small)]),
        _record(66, [_filename_attr("packed.zip", 5, 8192),
                     _data_attr([(3000, 2)], 8192, flags=0x0001)]),
        _record(67, [_filename_attr("gone.bin", 5, 8192),
                     _data_attr([(10**7, 2)], 8192)], in_use=False),
        _record(68, [_filename_attr("$MFT", 5, 8192),
                     _data_attr([(100, 2)], 8192)]),
    ]
    mft_at = 4 * 1024 * 1024
    for i, record in enumerate(records):
        img[mft_at + i * RECORD:mft_at + (i + 1) * RECORD] = record
    path = tmp_path / "formatted.img"
    path.write_bytes(bytes(img))
    return path, photo, small


def test_decode_runlist_sparse_and_negative_delta():
    runs = decode_runlist(_runlist([(100, 4), (None, 2), (50, 3)]))
    assert runs == [(100, 4), (None, 2), (50, 3)]
    assert decode_runlist(b"\x11\x01") is None  # truncated


def test_parse_rejects_bad_fixup():
    record = bytearray(_record(64, [_filename_attr("a.txt", 5, 1),
                                    _attr(0x80, b"x")]))
    record[510:512] = b"\x00\x00"  # break sector fixup stamp
    assert parse_mft_record(bytes(record), 0) is None


def test_scan_finds_old_files_with_confidence(tmp_path):
    path, photo, _small = _image(tmp_path)
    found = scan_formatted_ntfs(str(path))
    by_name = {f.name: f for f in found}
    assert set(by_name) == {"photo.jpg", "note.txt", "packed.zip", "gone.bin"}
    assert by_name["photo.jpg"].path == "/Formatted NTFS/Photos/photo.jpg"
    assert by_name["photo.jpg"].size == len(photo)
    assert confidence_of(by_name["photo.jpg"]) == "High"
    assert confidence_of(by_name["note.txt"]) == "High"
    assert confidence_of(by_name["packed.zip"]) == "Low"
    assert confidence_of(by_name["gone.bin"]) == "Low"
    assert by_name["gone.bin"].deleted is True


def test_fragmented_recovery_byte_for_byte_verified(tmp_path):
    path, photo, small = _image(tmp_path)
    found = scan_formatted_ntfs(str(path))
    dest = tmp_path / "recovered"
    results = recover_formatted_files(str(path), found, str(dest))
    by_name = {f.name: f for f in results}
    photo_f = by_name["photo.jpg"]
    assert photo_f.status == "successfully recovered"
    assert photo_f.verified_bytes == len(photo)
    assert photo_f.sha256 == hashlib.sha256(photo).hexdigest()
    assert (dest / "Formatted NTFS" / "Photos" / "photo.jpg").read_bytes() == photo
    assert (dest / "Formatted NTFS" / "Photos" / "note.txt").read_bytes() == small
    # Compressed: refused loudly, no garbage file.
    assert by_name["packed.zip"].status == "failed"
    assert not (dest / "Formatted NTFS" / "packed.zip").exists()
    # Out-of-bounds fragments: never a false success.
    assert by_name["gone.bin"].status in ("failed", "partially recoverable")
    assert by_name["gone.bin"].status != "successfully recovered"


def test_recovery_refuses_destination_on_source(tmp_path):
    path, _photo, _small = _image(tmp_path)
    found = scan_formatted_ntfs(str(path))
    results = recover_formatted_files(str(path), found[:1], str(path))
    assert results[0].status == "failed"


def test_recovery_meta_survives_session_store(tmp_path):
    path, photo, _small = _image(tmp_path)
    found = scan_formatted_ntfs(str(path))
    store = SessionStore(tmp_path / "sessions.db")
    session = store.create_session("fmt", str(path), "image", "formatted-ntfs")
    store.add_found_files(session.id, found)
    loaded = store.list_found_files(session.id)
    assert all(f.recovery_meta for f in loaded)
    dest = tmp_path / "out"
    results = recover_formatted_files(
        str(path), [f for f in loaded if f.name == "photo.jpg"], str(dest))
    assert results[0].status == "successfully recovered"
    assert results[0].verified_bytes == len(photo)
    store.close()
