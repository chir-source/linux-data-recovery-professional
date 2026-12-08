"""Build a synthetic raw disk image for deep-scan (carving) tests.

The image contains real, well-formed files at known offsets, separated
by random filler — like deleted files sitting in unallocated space.
Each builder makes a file the carver should recover at exactly its
embedded size; the manifest records offset/size/SHA-256 for every file
so tests can verify byte-for-byte recovery.

No loop device or mounting is needed: the image is just bytes.
"""

from __future__ import annotations

import hashlib
import io
import os
import struct
import wave
import zipfile
import zlib
from pathlib import Path

CHUNK = 1024 * 1024  # scanner chunk size — one file straddles it on purpose


def _png_1x1() -> bytes:
    def chunk(typ: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + typ + data
        return c + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    raw = b"\x00\xff\x00\x00"  # filter 0 + one red pixel
    idat = zlib.compress(raw)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", idat)
        + chunk(b"IEND", b"")
    )


def _jpeg() -> bytes:
    # SOI + APP0 (JFIF) + zero payload + EOI. Not a decodable photo —
    # carving only needs the header/footer pair — but the header is a
    # genuine JPEG header (FFD8 FFE0).
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + b"\x00" * 1000 + b"\xff\xd9"


def _gif() -> bytes:
    return (
        b"GIF89a"
        + struct.pack("<HHBBB", 1, 1, 0x80, 0, 0)  # logical screen descriptor
        + b"\x00\x00\x00\xff\xff\xff"  # global colour table (2 entries)
        + b"\x2c" + struct.pack("<HHHHB", 0, 0, 1, 1, 0)  # image descriptor
        + b"\x02"  # LZW minimum code size
        + b"\x02\x4c\x01"  # one data sub-block
        + b"\x00"  # block terminator
        + b"\x3b"  # trailer
    )


def _bmp() -> bytes:
    pixels = b"\x00" * 300
    size = 54 + len(pixels)
    return (
        b"BM" + struct.pack("<IHHI", size, 0, 0, 54)
        + struct.pack("<IiiHHIIiiII", 40, 10, 10, 1, 24, 0, len(pixels), 2835, 2835, 0, 0)
        + pixels
    )


def _wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 8000)
    return buf.getvalue()


def _mp3() -> bytes:
    # MPEG-1 Layer III, 128 kbps, 44100 Hz: frame length 417 bytes.
    frame = b"\xff\xfb\x90\x00" + b"\x00" * 413
    return frame * 5


def _pdf() -> bytes:
    return (
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Count 0 >>\nendobj\n"
        b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"
    )


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("hello.txt", b"Hello from a zip file\n")
        z.writestr("data.bin", bytes(range(100)))
    return buf.getvalue()


def _docx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "[Content_Types].xml",
            b'<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            b'<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            b"</Types>",
        )
        z.writestr("word/document.xml", b'<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Hi</w:t></w:r></w:p></w:body></w:document>')
    return buf.getvalue()


def _mp4() -> bytes:
    ftyp = struct.pack(">I", 24) + b"ftyp" + b"isom" + struct.pack(">I", 0) + b"isomiso2"
    free = struct.pack(">I", 16) + b"free" + b"\x00" * 8
    mdat = struct.pack(">I", 508) + b"mdat" + b"\x00" * 500
    return ftyp + free + mdat


def _tiff() -> bytes:
    strip = b"\xAB" * 100
    strip_offset = 8 + 2 + 2 * 12 + 4  # header + IFD count + 2 entries + next
    ifd = struct.pack("<H", 2)
    ifd += struct.pack("<HHII", 273, 4, 1, strip_offset)  # StripOffsets
    ifd += struct.pack("<HHII", 279, 4, 1, len(strip))  # StripByteCounts
    ifd += struct.pack("<I", 0)  # next IFD
    return b"II*\x00" + struct.pack("<I", 8) + ifd + strip


def _7z() -> bytes:
    header = b"7z\xbc\xaf\x27\x1c" + bytes([0, 4]) + b"\x00" * 4
    header += struct.pack("<Q", 0) + struct.pack("<Q", 20) + b"\x00" * 4
    assert len(header) == 32
    return header + b"\x00" * 20


def _rar() -> bytes:
    return b"Rar!\x1a\x07\x00" + b"\x00" * 200


def _txt() -> bytes:
    line = b"The quick brown fox jumps over the lazy dog. 0123456789. "
    return (line * 12) + b"\n"  # 600+ printable bytes


def build_deep_scan_image(path: str | Path, seed: int = 42) -> dict:
    """Write the image; return {format_id: {offset, size, sha256}}."""
    path = Path(path)
    files: list[tuple[str, bytes]] = [
        ("png", _png_1x1()),
        ("jpg", _jpeg()),
        ("gif", _gif()),
        ("bmp", _bmp()),
        ("wav", _wav()),
        ("mp3", _mp3()),
        ("pdf", _pdf()),
        ("zip", _zip()),
        ("docx", _docx()),
        ("mp4", _mp4()),
        ("tiff", _tiff()),
        ("7z", _7z()),
        ("rar", _rar()),
        ("jpg-boundary", _jpeg()),  # placed to straddle the 1 MiB chunk edge
        ("txt", _txt()),
    ]
    manifest: dict[str, dict] = {}
    with open(path, "wb") as out:
        pos = 0

        def gap(n: int) -> None:
            nonlocal pos
            out.write(os.urandom(n))
            pos += n

        def put(fmt: str, data: bytes) -> None:
            nonlocal pos
            manifest[fmt] = {
                "offset": pos,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            out.write(data)
            pos += len(data)

        gap(1234)
        for fmt, data in files:
            if fmt == "rar":
                put(fmt, data)
                # The next real file after the RAR is the boundary JPEG;
                # the RAR's carved size is cut there (cap-next-signature).
                gap(997)
                continue
            if fmt == "jpg-boundary":
                # Header starts 2 bytes before the 1 MiB boundary.
                target = CHUNK - 2
                if pos < target:
                    gap(target - pos)
                manifest["jpg-boundary"] = {
                    "offset": pos,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
                out.write(data)
                pos += len(data)
                continue
            if fmt == "txt":
                # A text run has no end marker — it ends at the first
                # non-printable byte. Pin both ends with a NUL byte so
                # the carved run is exactly the embedded file; without
                # this the run bleeds into adjacent printable filler.
                out.write(b"\x00")
                pos += 1
                put(fmt, data)
                out.write(b"\x00")
                pos += 1
                gap(500 + (pos % 997))
                continue
            put(fmt, data)
            gap(500 + (pos % 997))
        gap(4096)
    # The RAR is capped at the next signature (the boundary JPEG).
    manifest["rar"]["size"] = manifest["jpg-boundary"]["offset"] - manifest["rar"]["offset"]
    return manifest
