"""File previews (Phase 7): text, image, and document previews of
found files — without ever executing them.

Safety rules:
- Preview reads are bounded (default 256 KiB for text/documents,
  8 MiB for images) and read-only; the file is never executed, and
  no preview code follows a path, opens a document in an external
  program, or renders HTML/script content.
- Deleted files are read through the same own readers as recovery
  (FAT/exFAT/ext4), so a preview cannot silently show another file's
  data: a reused first cluster/block means "cannot preview".
- Carved files are read by byte offset through SafeReader.
- Everything else goes through ``icat`` with the output cut off at
  the byte limit (the process is killed once enough bytes are read).

What a preview returns: a ``Preview`` with a kind, the text to show
(for text/documents), image dimensions (for images — the UI renders
the thumbnail from ``data`` with QImage), and a note explaining any
limit (truncated, too large, binary, no preview).
"""

from __future__ import annotations

import io
import re
import struct
import subprocess
import zipfile
import zlib
from dataclasses import dataclass

from .filesystems import identify_source
from .logging_config import get_logger
from .safe_reader import SafeReader
from .sessions import FoundFile

log = get_logger(__name__)

TEXT_MAX_BYTES = 256 * 1024
IMAGE_MAX_BYTES = 8 * 1024 * 1024
PREVIEW_TEXT_CHARS = 4000

# Extensions grouped for the filter UI (see filters.py for the same map).
IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "bmp", "tiff", "tif", "cr2", "webp"}
DOCUMENT_EXTS = {"pdf", "doc", "docx", "odt", "rtf", "xls", "xlsx", "ppt", "pptx"}


@dataclass
class Preview:
    kind: str  # "text", "image", "document", "binary", "empty", "unsupported"
    text: str | None = None  # text to display (text/document/binary hex)
    format: str | None = None  # "png", "docx", "pdf", ...
    width: int | None = None
    height: int | None = None
    data: bytes = b""  # the bytes read (bounded); the UI renders images from these
    bytes_read: int = 0
    truncated: bool = False
    note: str | None = None


def _is_text(data: bytes) -> bool:
    """True when the bytes look like text (no NUL, few control chars)."""
    if not data:
        return False
    if b"\x00" in data[:4096]:
        return False
    sample = data[:4096]
    controls = sum(1 for b in sample if b < 9 or (13 < b < 32))
    return controls / max(len(sample), 1) < 0.01


def _text_preview(data: bytes) -> str:
    text = data.decode("utf-8", errors="replace")
    if len(text) > PREVIEW_TEXT_CHARS:
        return text[:PREVIEW_TEXT_CHARS]
    return text


def _image_dimensions(data: bytes) -> tuple[str, int | None, int | None] | None:
    """(format, width, height) from image headers, or None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, h = struct.unpack_from(">II", data, 16)
        return "png", w, h
    if data[:3] == b"\xff\xd8\xff":
        # Walk JPEG markers to the first SOF (0xC0–0xCF except 0xC4/0xC8/0xCC).
        off = 2
        while off + 9 < len(data):
            if data[off] != 0xFF:
                break
            marker = data[off + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                          0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack_from(">HH", data, off + 5)
                return "jpeg", w, h
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                off += 2
                continue
            seg_len = struct.unpack_from(">H", data, off + 2)[0]
            if seg_len < 2:
                break
            off += 2 + seg_len
        return "jpeg", None, None
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        w, h = struct.unpack_from("<HH", data, 6)
        return "gif", w, h
    if data[:2] == b"BM" and len(data) >= 26:
        header_size = struct.unpack_from("<I", data, 14)[0]
        if header_size >= 40:
            w, h = struct.unpack_from("<ii", data, 18)
            return "bmp", abs(w), abs(h)
        return "bmp", None, None
    if data[:2] in (b"II", b"MM") and data[2:4] == b"\x2a\x00" or data[:2] == b"MM" and data[2:4] == b"\x00\x2a":
        endian = "<" if data[:2] == b"II" else ">"
        ifd_off = struct.unpack_from(endian + "I", data, 4)[0]
        if 8 <= ifd_off < len(data) - 2:
            count = struct.unpack_from(endian + "H", data, ifd_off)[0]
            width = height = None
            for i in range(count):
                eoff = ifd_off + 2 + i * 12
                if eoff + 12 > len(data):
                    break
                tag, _typ, _cnt, val = struct.unpack_from(endian + "HHII", data, eoff)
                if tag == 256:
                    width = val
                elif tag == 257:
                    height = val
            return "tiff", width, height
    return None


def _docx_text(data: bytes, limit: int = PREVIEW_TEXT_CHARS) -> str | None:
    """Plain text of a DOCX (word/document.xml), or None."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
    except (KeyError, zipfile.BadZipFile, ValueError, OSError):
        return None
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<[^>]+>", "", xml)
    text = re.sub(r"\n{3,}", "\n\n", xml).strip()
    return text[:limit] if text else None


def _pdf_text(data: bytes, limit: int = PREVIEW_TEXT_CHARS) -> str | None:
    """Best-effort text from a PDF: decompress FlateDecode streams and
    pull out (...) Tj and [...] TJ strings. Encrypted or unusual PDFs
    return None (honest: no preview, not a wrong one)."""
    texts: list[str] = []
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", data, re.S):
        raw = match.group(1)
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            pass  # not a Flate stream; try the raw bytes as-is
        for string in re.finditer(rb"\((?:[^()\\]|\\.)*\)", raw):
            try:
                text = string.group(0)[1:-1].decode("latin-1")
            except UnicodeDecodeError:
                continue
            text = text.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\")
            texts.append(text)
        if sum(len(t) for t in texts) >= limit:
            break
    joined = " ".join(texts).strip()
    return joined[:limit] if joined else None


def _hex_dump(data: bytes, lines: int = 8) -> str:
    out = []
    for i in range(0, min(len(data), lines * 16), 16):
        chunk = data[i:i + 16]
        hexs = " ".join(f"{b:02x}" for b in chunk)
        asci = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        out.append(f"{i:08x}  {hexs:<47}  {asci}")
    return "\n".join(out)


# ------------------------------------------------------------------ reading


def read_found_head(source: str, found: FoundFile,
                    max_bytes: int = TEXT_MAX_BYTES) -> tuple[bytes, bool, str | None]:
    """Read at most ``max_bytes`` of a found file's content, through
    the same reader recovery would use. Returns (data, truncated, note).

    ``note`` explains why the preview could not be read (reused
    cluster/block, missing entry, …) instead of returning wrong bytes.
    """
    # Carved files: byte offset is the inode.
    if found.path.startswith("/carved/"):
        try:
            offset = int(found.inode) if found.inode else 0
        except ValueError:
            return b"", False, "Carved file has no valid offset."
        size = found.size or max_bytes
        with SafeReader(source).open() as reader:
            data = reader.read_at(offset, min(size, max_bytes))
        return data, size > max_bytes, None
    if found.deleted:
        try:
            fs_kind = identify_source(source).kind
        except Exception:
            fs_kind = ""
        if fs_kind.startswith("fat"):
            return _read_fat_head(source, found, max_bytes)
        if fs_kind == "exfat":
            return _read_exfat_head(source, found, max_bytes)
        if fs_kind.startswith("ext"):
            return _read_ext4_head(source, found, max_bytes)
    # Live files and anything else: icat, cut off at the limit.
    import shutil

    icat = shutil.which("icat")
    if icat is None or found.inode is None:
        return b"", False, "Cannot read this file (icat missing or no inode)."
    proc = subprocess.Popen([icat, source, str(found.inode)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None
    data = proc.stdout.read(max_bytes + 1)
    proc.kill()
    proc.wait()
    truncated = len(data) > max_bytes
    return data[:max_bytes], truncated, None


def _read_fat_head(source: str, found: FoundFile, max_bytes: int):
    from .fat import FatVolume

    try:
        vol = FatVolume(source)
    except Exception as exc:
        return b"", False, f"Cannot read: {exc}"
    try:
        entry = vol.find_deleted_entry(found.name, found.size)
        if entry is None:
            return b"", False, "Directory entry is gone; the first cluster is unknown."
        first_cluster, entry_size = entry
        if first_cluster < 2:
            return b"", False, "First cluster unknown."
        # Trim to the file's real size: a whole cluster holds slack
        # past the end of the file, and that slack is not the file.
        limit = min(entry_size, max_bytes)
        data = bytearray()
        cluster = first_cluster
        while len(data) < limit and cluster >= 2:
            if vol.fat_entry(cluster) != 0:
                return bytes(data), False, (
                    "Stopped: cluster already reused by another file.")
            data += vol.read_cluster(cluster)
            cluster += 1  # contiguous assumption (see fat.py)
        return bytes(data[:limit]), entry_size > max_bytes, None
    except Exception as exc:
        return b"", False, f"Cannot read: {exc}"
    finally:
        vol.close()


def _read_exfat_head(source: str, found: FoundFile, max_bytes: int):
    from .exfat_scan import ExfatVolume

    try:
        vol = ExfatVolume(source)
    except Exception as exc:
        return b"", False, f"Cannot read: {exc}"
    try:
        entry = vol.find_deleted_entry(found.name)
        if entry is None:
            return b"", False, "Directory entry is gone; the first cluster is unknown."
        first_cluster = entry["first_cluster"]
        no_fat_chain = entry["no_fat_chain"]
        if first_cluster < 2:
            return b"", False, "First cluster unknown."
        limit = min(entry["size"], max_bytes)
        data = bytearray()
        cluster = first_cluster
        seen: set[int] = set()
        while len(data) < limit and cluster >= 2 and cluster not in seen:
            seen.add(cluster)
            if not vol.is_free(cluster):
                return bytes(data), False, (
                    "Stopped: cluster already reused by another file.")
            data += vol._read_cluster(cluster)
            if no_fat_chain:
                cluster += 1
            else:
                nxt = vol.fat_entry(cluster)
                if nxt >= 0xFFFFFFF8:
                    break
                cluster = nxt
        return bytes(data[:limit]), entry["size"] > max_bytes, None
    except Exception as exc:
        return b"", False, f"Cannot read: {exc}"
    finally:
        vol.close()


def _read_ext4_head(source: str, found: FoundFile, max_bytes: int):
    from .ext4_scan import Ext4Volume

    try:
        ino = int(found.inode) if found.inode else 0
    except ValueError:
        return b"", False, "Invalid inode number."
    try:
        with Ext4Volume(source) as vol:
            live = vol.read_inode(ino)
            inode = live
            if live.links > 0:
                return b"", False, "Inode was reused by a live file."
            if not live.has_data:
                journal_inodes, _dirs = vol.scan_journal()
                jinode = journal_inodes.get(ino)
                if jinode is None or not jinode.has_data:
                    return b"", False, (
                        "Inode's extent tree was zeroed and no journal copy exists.")
                inode = jinode
            # Trim to the file's real size: a whole block holds slack
            # past the end of the file, and that slack is not the file.
            limit = min(inode.size, max_bytes)
            data = bytearray()
            for _logical, physical, length in sorted(inode.extents):
                for block_no in range(physical, physical + length):
                    if len(data) >= limit:
                        break
                    if not vol.block_is_free(block_no):
                        return bytes(data), False, (
                            "Stopped: data block already reused by another file.")
                    data += vol.read_block(block_no)
                if len(data) >= limit:
                    break
            return bytes(data[:limit]), inode.size > max_bytes, None
    except Exception as exc:
        return b"", False, f"Cannot read: {exc}"


# ------------------------------------------------------------------ preview


def preview_file(source: str, found: FoundFile) -> Preview:
    """Build a preview of one found file. Never executes anything."""
    ext = found.name.rsplit(".", 1)[-1].lower() if "." in found.name else ""
    max_bytes = IMAGE_MAX_BYTES if ext in IMAGE_EXTS else TEXT_MAX_BYTES
    data, truncated, note = read_found_head(source, found, max_bytes)
    if note is not None and not data:
        return Preview(kind="unsupported", data=b"", note=note)
    if not data:
        return Preview(kind="empty", data=b"", note="File is empty.")
    dims = _image_dimensions(data)
    if dims is not None:
        fmt, w, h = dims
        return Preview(kind="image", format=fmt, width=w, height=h,
                       data=data, bytes_read=len(data), truncated=truncated,
                       note=note)
    if data[:2] == b"PK" and ext in DOCUMENT_EXTS:
        text = _docx_text(data)
        if text:
            return Preview(kind="document", format="docx", text=text,
                           data=data, bytes_read=len(data), truncated=truncated,
                           note=note)
        return Preview(kind="binary", format="docx", data=data,
                       bytes_read=len(data), truncated=truncated,
                       note=(note or "Could not extract text from this document."))
    if data[:5] == b"%PDF-" and ext == "pdf":
        text = _pdf_text(data)
        if text:
            return Preview(kind="document", format="pdf", text=text,
                           data=data, bytes_read=len(data), truncated=truncated,
                           note=note)
        return Preview(kind="binary", format="pdf", data=data,
                       bytes_read=len(data), truncated=truncated,
                       note=(note or "Could not extract text from this PDF."))
    if _is_text(data):
        text = _text_preview(data)
        return Preview(kind="text", text=text, data=data,
                       bytes_read=len(data), truncated=truncated, note=note)
    return Preview(kind="binary", text=_hex_dump(data), data=data,
                   bytes_read=len(data), truncated=truncated,
                   note=(note or "Binary file — showing the first bytes as hex."))
