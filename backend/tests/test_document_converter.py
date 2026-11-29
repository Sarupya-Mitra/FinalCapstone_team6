"""Tests for app/services/document_converter.py: every supported format becomes a PDF."""
import io
import zipfile

import docx
import openpyxl
import pymupdf
import pytest
from PIL import Image

from app.services.document_converter import (
    MAX_UNZIPPED_BYTES, check_extension, convert_to_pdf, detect_format, html_to_safe_html,
)
from app.services.document_reader import DocumentReadError

INVOICE_TEXT = "ACME Supplies Ltd Invoice No INV-77 Total 1,250.00 GSTIN 29ABCDE1234F1Z5"


def _pdf_text(pdf_bytes: bytes) -> str:
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        return " ".join(page.get_text() for page in doc)


def _docx() -> bytes:
    document = docx.Document()
    document.add_heading("ACME Supplies Ltd", 1)
    document.add_paragraph("Invoice No INV-77")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Item", "Qty"
    table.cell(1, 0).text, table.cell(1, 1).text = "Printer paper", "5"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _xlsx() -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["Invoice", "INV-88"])
    sheet.append(["Item", "Qty", "Price"])
    sheet.append(["Pens", 10, 2.5])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _image(fmt: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (120, 80), "white").save(buffer, fmt)
    return buffer.getvalue()


@pytest.mark.parametrize("name, raw, source_type, expected", [
    ("a.docx", _docx(), "document", ["ACME Supplies Ltd", "INV-77", "Printer paper"]),
    ("a.xlsx", _xlsx(), "document", ["INV-88", "Pens"]),
    ("a.txt", INVOICE_TEXT.encode(), "text", ["INV-77", "29ABCDE1234F1Z5"]),
    ("a.csv", b"item;qty;price\nbolts;4;1.50\n", "text", ["bolts"]),
    ("a.rtf", rb"{\rtf1\ansi Invoice INV-5 total 250\par}", "document", ["INV-5"]),
    ("a.html", b"<table><tr><td>Invoice INV-9</td></tr></table>", "text", ["INV-9"]),
])
def test_office_and_text_files_become_pdfs_with_a_text_layer(name, raw, source_type, expected):
    converted = convert_to_pdf(raw, name)
    assert converted.pdf_bytes.startswith(b"%PDF-")
    assert converted.source_type == source_type
    text = _pdf_text(converted.pdf_bytes)
    for fragment in expected:
        assert fragment in text


@pytest.mark.parametrize("fmt, name", [("PNG", "a.png"), ("JPEG", "a.jpg"), ("BMP", "a.bmp"),
                                       ("GIF", "a.gif"), ("WEBP", "a.webp"), ("TIFF", "a.tiff")])
def test_images_become_pdfs(fmt, name):
    converted = convert_to_pdf(_image(fmt), name)
    assert converted.source_type == "image"
    assert converted.pdf_bytes.startswith(b"%PDF-")


def test_pdf_is_passed_through_with_hash_of_the_original(pdf_bytes):
    converted = convert_to_pdf(pdf_bytes, "invoice.PDF")
    assert converted.pdf_bytes == pdf_bytes
    assert converted.mime_type == "application/pdf"
    assert len(converted.sha256) == 64


@pytest.mark.parametrize("name", ["old.doc", "old.xls"])
def test_legacy_office_files_are_rejected_with_advice(name):
    with pytest.raises(DocumentReadError, match="DOCX/XLSX or PDF"):
        check_extension(name)


def test_legacy_ole_content_renamed_to_docx_is_rejected():
    with pytest.raises(DocumentReadError, match="old binary"):
        convert_to_pdf(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100, "renamed.docx")


@pytest.mark.parametrize("name, raw", [
    ("fake.pdf", b"just some text"),
    ("fake.png", b"%PDF-1.7 not an image"),
    ("fake.docx", b"plain text"),
])
def test_content_must_match_the_extension(name, raw):
    with pytest.raises(DocumentReadError, match="does not match"):
        convert_to_pdf(raw, name)


def test_text_starting_with_bm_is_not_mistaken_for_a_bitmap():
    assert detect_format(b"BMW parts invoice INV-1", ".txt") == ".txt"


@pytest.mark.parametrize("name", ["virus.exe", "noext", "archive.zip"])
def test_unsupported_extensions_are_rejected(name):
    with pytest.raises(DocumentReadError, match="Unsupported file type"):
        convert_to_pdf(b"data", name)


def test_empty_file_is_rejected():
    with pytest.raises(DocumentReadError, match="empty"):
        convert_to_pdf(b"", "a.txt")


def test_text_file_without_any_text_is_rejected():
    with pytest.raises(DocumentReadError, match="no readable text"):
        convert_to_pdf(b"   \n\n  ", "a.txt")


def test_zip_bomb_is_rejected():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"\x00" * (MAX_UNZIPPED_BYTES + 1))
    with pytest.raises(DocumentReadError, match="unreasonable size"):
        convert_to_pdf(buffer.getvalue(), "bomb.docx")


def test_html_is_stripped_of_scripts_images_and_links():
    cleaned = html_to_safe_html(
        '<script>alert(1)</script><p onclick="x()" style="a">Hi</p>'
        '<img src="http://evil/x.png"><a href="http://evil">link</a>'
    )
    assert "script" not in cleaned and "<img" not in cleaned
    assert "onclick" not in cleaned and "href" not in cleaned and "style" not in cleaned
    assert "Hi" in cleaned and "link" in cleaned
