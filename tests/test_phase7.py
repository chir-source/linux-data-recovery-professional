"""Phase 7 tests: previews, filters, and the Recovery Results page.

Previews are built from real files on a real ext4 image (deleted via
debugfs rm, so the preview reads through the own ext4 reader), and
verified against known content — never assumed.
"""
import io
import os
import struct
import sys
import zipfile
import zlib

import pytest

sys.path.insert(0, str(__file__.rsplit("/", 1)[0]))

from fixtures.build_deep_scan_image import _png_1x1, build_deep_scan_image
from fixtures.build_test_images import build_ext4_image


def _jpeg_1x1() -> bytes:
    """Minimal JPEG with a real SOF0 segment (1×1). The carver fixture's
    JPEG has no SOF0 (SOI + APP0 + zeros + EOI), so it cannot carry
    dimensions; the preview's JPEG walker needs a real one."""
    return (
        b"\xff\xd8"  # SOI
        b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"  # APP0
        b"\xff\xdb\x00\x43" + b"\x00" * 65  # DQT
        + b"\xff\xc0\x00\x11\x08\x00\x01\x00\x01\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"  # SOF0
        + b"\xff\xd9"  # EOI
    )

from app.core.filters import FileFilter, apply_filter, file_type_group, sort_files
from app.core.preview import _docx_text, _pdf_text, preview_file
from app.core.quickscan import quick_scan_deleted
from app.core.sessions import FoundFile, SessionStore

pytestmark = pytest.mark.integration


def _minimal_docx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml",
                    '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                    '<Default Extension="xml" ContentType="application/xml"/>'
                    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                    "</Types>")
        zf.writestr("word/document.xml", xml)
    return buf.getvalue()


def _minimal_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    compressed = zlib.compress(stream)
    parts = [
        b"%PDF-1.4\n",
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        b"4 0 obj\n<< /Length " + str(len(compressed)).encode() + b" /Filter /FlateDecode >>\nstream\n"
        + compressed + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        b"trailer\n<< /Root 1 0 R >>\n%%EOF\n",
    ]
    return b"".join(parts)


def _preview_image(tmp_path):
    """ext4 image with one deleted file of each previewable kind."""
    img = tmp_path / "prev.img"
    png = _png_1x1()
    jpg = _jpeg_1x1()
    files = {
        "notes.txt": "Hello preview\nSecond line\n".encode()
                      + "বাংলা লেখা\n".encode(),
        "photo.png": png,
        "photo.jpg": jpg,
        "report.docx": _minimal_docx(["First paragraph.", "Second paragraph."]),
        "paper.pdf": _minimal_pdf("Hello PDF preview"),
        "random.bin": os.urandom(500),
    }
    build_ext4_image(img, files, deleted=list(files))
    return img, files


def test_text_preview_shows_unicode(tmp_path):
    img, _files = _preview_image(tmp_path)
    found = {f.name: f for f in quick_scan_deleted(str(img))}
    preview = preview_file(str(img), found["notes.txt"])
    assert preview.kind == "text"
    assert "Hello preview" in (preview.text or "")
    assert "বাংলা" in (preview.text or "")


def test_image_preview_dimensions(tmp_path):
    img, _files = _preview_image(tmp_path)
    found = {f.name: f for f in quick_scan_deleted(str(img))}
    png = preview_file(str(img), found["photo.png"])
    assert png.kind == "image" and png.format == "png"
    assert png.width == 1 and png.height == 1
    assert png.data[:8] == b"\x89PNG\r\n\x1a\n"
    jpg = preview_file(str(img), found["photo.jpg"])
    assert jpg.kind == "image" and jpg.format == "jpeg"
    assert jpg.width == 1 and jpg.height == 1


def test_image_bytes_render_with_qimage(qapp, tmp_path):
    """The bytes the preview returns are a real image: QImage (what
    the UI uses for thumbnails) loads them."""
    from PySide6.QtGui import QImage

    img, _files = _preview_image(tmp_path)
    found = {f.name: f for f in quick_scan_deleted(str(img))}
    preview = preview_file(str(img), found["photo.png"])
    image = QImage.fromData(preview.data)
    assert not image.isNull()
    assert image.width() == 1 and image.height() == 1


def test_document_previews_extract_text(tmp_path):
    img, _files = _preview_image(tmp_path)
    found = {f.name: f for f in quick_scan_deleted(str(img))}
    docx = preview_file(str(img), found["report.docx"])
    assert docx.kind == "document" and docx.format == "docx"
    assert "First paragraph." in (docx.text or "")
    assert "Second paragraph." in (docx.text or "")
    pdf = preview_file(str(img), found["paper.pdf"])
    assert pdf.kind == "document" and pdf.format == "pdf"
    assert "Hello PDF preview" in (pdf.text or "")


def test_binary_preview_is_hex_not_executed(tmp_path):
    img, _files = _preview_image(tmp_path)
    found = {f.name: f for f in quick_scan_deleted(str(img))}
    preview = preview_file(str(img), found["random.bin"])
    assert preview.kind == "binary"
    assert preview.text is not None
    assert preview.text.startswith("00000000")


def test_docx_and_pdf_extractors_directly():
    assert _docx_text(_minimal_docx(["Alpha.", "Beta."])) == "Alpha.\nBeta."
    assert _pdf_text(_minimal_pdf("Direct PDF")) == "Direct PDF"
    assert _docx_text(b"not a zip") is None
    assert _pdf_text(b"%PDF-1.4\nno streams here\n%%EOF") is None


def test_carved_file_preview_reads_by_offset(tmp_path):
    img = tmp_path / "deep.img"
    manifest = build_deep_scan_image(img)
    png = manifest["png"]
    found = FoundFile(path=f"/carved/{png['offset']:012d}.png",
                      name=f"{png['offset']:012d}.png",
                      inode=str(png["offset"]), size=png["size"], deleted=True,
                      status="signature found")
    preview = preview_file(str(img), found)
    assert preview.kind == "image" and preview.format == "png"
    assert preview.width == 1 and preview.height == 1


def test_preview_of_reused_block_refuses(tmp_path):
    """A deleted file whose first data block is now allocated: the
    preview says so instead of showing another file's bytes."""
    from fixtures.build_ext4_image import mark_ext4_blocks_allocated

    img = tmp_path / "reuse.img"
    build_ext4_image(img, {"victim.txt": b"secret text\n" * 10, "keep.txt": b"k\n"},
                     deleted=["victim.txt"])
    mark_ext4_blocks_allocated(img, "victim.txt")
    found = {f.name: f for f in quick_scan_deleted(str(img))}
    preview = preview_file(str(img), found["victim.txt"])
    assert preview.kind == "unsupported"
    assert "reused" in (preview.note or "").lower()
    assert not preview.data


# ---------------------------------------------------------------- filters


def _sample_files():
    return [
        FoundFile(path="/a.jpg", name="a.jpg", size=100_000, mtime=1_700_000_000,
                  status="metadata found", deleted=True),
        FoundFile(path="/b.png", name="b.png", size=2_000_000, mtime=1_700_100_000,
                  status="signature found", deleted=True),
        FoundFile(path="/c.pdf", name="c.pdf", size=500_000, mtime=1_700_200_000,
                  status="successfully recovered", deleted=False),
        FoundFile(path="/d.txt", name="d.txt", size=None, mtime=None,
                  status="failed", deleted=True),
        FoundFile(path="/e.mp3", name="e.mp3", size=3_000_000, mtime=1_700_300_000,
                  status="metadata found", deleted=True),
    ]


def test_filter_by_type_group():
    files = _sample_files()
    assert [f.name for f in apply_filter(files, FileFilter(type_group="Images")).files] == ["a.jpg", "b.png"]
    assert [f.name for f in apply_filter(files, FileFilter(type_group="Documents")).files] == ["c.pdf", "d.txt"]
    assert [f.name for f in apply_filter(files, FileFilter(type_group="Audio")).files] == ["e.mp3"]


def test_filter_by_name_and_size():
    files = _sample_files()
    assert [f.name for f in apply_filter(files, FileFilter(name_contains="B")).files] == ["b.png"]
    result = apply_filter(files, FileFilter(min_size=400_000, max_size=2_500_000))
    assert [f.name for f in result.files] == ["b.png", "c.pdf"]
    # The file with no size is hidden by a size filter, and counted.
    result = apply_filter(files, FileFilter(min_size=1))
    assert result.hidden_no_size == 1
    assert "d.txt" not in [f.name for f in result.files]


def test_filter_by_date_and_status():
    files = _sample_files()
    result = apply_filter(files, FileFilter(date_from=1_700_100_000, date_to=1_700_250_000))
    assert [f.name for f in result.files] == ["b.png", "c.pdf"]
    assert result.hidden_no_date == 1  # d.txt has no mtime
    result = apply_filter(files, FileFilter(statuses={"failed"}))
    assert [f.name for f in result.files] == ["d.txt"]
    result = apply_filter(files, FileFilter(deleted_only=True))
    assert [f.name for f in result.files] == ["a.jpg", "b.png", "d.txt", "e.mp3"]
    result = apply_filter(files, FileFilter(deleted_only=False))
    assert [f.name for f in result.files] == ["c.pdf"]


def test_sort_files():
    files = _sample_files()
    # Files with no size/date sort last on that key (ascending).
    assert [f.name for f in sort_files(files, "size")] == ["a.jpg", "c.pdf", "b.png", "e.mp3", "d.txt"]
    assert [f.name for f in sort_files(files, "date")] == ["a.jpg", "b.png", "c.pdf", "e.mp3", "d.txt"]
    assert [f.name for f in sort_files(files, "name")] == ["a.jpg", "b.png", "c.pdf", "d.txt", "e.mp3"]
    assert [f.name for f in sort_files(files, "size", reverse=True)] == ["d.txt", "e.mp3", "b.png", "c.pdf", "a.jpg"]


def test_file_type_group():
    assert file_type_group(FoundFile(path="/x.jpg", name="x.jpg")) == "Images"
    assert file_type_group(FoundFile(path="/x.xyz", name="x.xyz")) == "Other"


def test_mtime_round_trips_through_store(tmp_path):
    store = SessionStore(tmp_path / "s.db")
    session = store.create_session("t", "/tmp/x.img", "image", "quick")
    store.add_found_files(session.id, _sample_files())
    loaded = store.list_found_files(session.id)
    by_name = {f.name: f for f in loaded}
    assert by_name["a.jpg"].mtime == 1_700_000_000
    assert by_name["d.txt"].mtime is None
    store.close()


# ---------------------------------------------------------------- UI


def test_results_page_filters_and_previews(qapp, tmp_path):
    """Headless UI: the Results page loads a session, filters it, and
    previews a text file without executing anything."""
    from app.ui.results_page import ResultsPage

    img, _files = _preview_image(tmp_path)
    store = SessionStore(tmp_path / "ui.db")
    session = store.create_session("Quick scan", str(img), "image", "quick")
    found = quick_scan_deleted(str(img))
    store.add_found_files(session.id, found)
    store.close()

    page = ResultsPage()
    # Point the page at the test database instead of the app default.
    page.store = SessionStore(tmp_path / "ui.db")
    page.refresh()
    assert page.table.rowCount() == 6
    assert "6 of 6" in page.count_label.text()
    page.type_combo.setCurrentText("Images")
    assert page.table.rowCount() == 2
    page.type_combo.setCurrentText("All types")
    page.search_edit.setText("notes")
    assert page.table.rowCount() == 1
    assert page.shown[0].name == "notes.txt"
    page.search_edit.setText("")
    page.table.selectRow(0)
    assert "Hello preview" in page.preview_text.toPlainText()
    page.close()
