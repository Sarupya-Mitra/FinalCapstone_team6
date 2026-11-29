"""Tests for reading scans and photos: image import, OCR, vision fallback."""
import io

import pymupdf
import pytest
from PIL import Image

from agent import vision
from agent.tools.authenticity import check_authenticity
from app.services import document_reader as dr
from app.services.pdf_storage import compress_pdf

INVOICE_TEXT = "Bright Office Supplies\nInvoice Number: BRI-301\nTotal: 13,980.00\nPO Number: PO-2026-0102"


def _text_pdf(text=INVOICE_TEXT):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), text, fontsize=14)
    data = doc.tobytes()
    doc.close()
    return data


def _image_only_pdf(text=INVOICE_TEXT, dpi=200):
    """A 'scan': the text is only pixels, there is no text layer."""
    with pymupdf.open(stream=_text_pdf(text), filetype="pdf") as src:
        png = src[0].get_pixmap(dpi=dpi).tobytes("png")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, stream=png)
    data = doc.tobytes()
    doc.close()
    return data


def _photo(fmt="JPEG", size=(1200, 1600), exif=None):
    with pymupdf.open(stream=_text_pdf(), filetype="pdf") as src:
        img = Image.open(io.BytesIO(src[0].get_pixmap(dpi=150).tobytes("png"))).convert("RGB")
    img = img.resize(size)
    buf = io.BytesIO()
    img.save(buf, format=fmt, **({"exif": exif.tobytes()} if exif else {}))
    return buf.getvalue()


needs_tesseract = pytest.mark.skipif(not dr.ocr_available(), reason="Tesseract is not installed")


# ---------------------------------------------------------------- images -> PDF

def test_signature_detection():
    assert dr.is_image(_photo("JPEG")) and dr.is_image(_photo("PNG"))
    assert not dr.is_image(b"%PDF-1.7") and not dr.is_image(b"hello")


def test_large_photo_becomes_a_small_one_page_pdf():
    pdf = dr.image_to_pdf(_photo(size=(4000, 5300)))
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        assert doc.page_count == 1
        image = doc.extract_image(doc[0].get_images()[0][0])
        assert max(image["width"], image["height"]) <= dr.MAX_IMAGE_PIXELS_LONG_SIDE
    assert len(compress_pdf(pdf).data) <= 1024 * 1024


def test_exif_rotation_is_applied():
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways
    pdf = dr.image_to_pdf(_photo(size=(1600, 1200), exif=exif))
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        page = doc[0]
        assert page.rect.height > page.rect.width  # upright portrait page


def test_multi_frame_tiff_gives_one_page_per_frame():
    frames = [Image.new("RGB", (800, 1100), "white") for _ in range(2)]
    buf = io.BytesIO()
    frames[0].save(buf, format="TIFF", save_all=True, append_images=frames[1:])
    with pymupdf.open(stream=dr.image_to_pdf(buf.getvalue()), filetype="pdf") as doc:
        assert doc.page_count == 2


def test_broken_image_is_rejected():
    with pytest.raises(dr.DocumentReadError):
        dr.image_to_pdf(b"\xff\xd8\xff" + b"garbage")


def test_image_duplicates_are_keyed_on_the_uploaded_image():
    photo = _photo()
    a = compress_pdf(dr.image_to_pdf(photo), source_sha256="abc")
    assert a.sha256 == "abc"


# ---------------------------------------------------------------- reading order

def test_text_layer_is_used_without_ocr(monkeypatch):
    monkeypatch.setattr(dr, "ocr_page", lambda page: pytest.fail("OCR must not run"))
    doc = dr.read_document(_text_pdf())
    assert doc.source == "text_layer" and doc.confidence is None
    assert "BRI-301" in doc.text


def test_trusted_ocr_is_used_for_scans(monkeypatch):
    monkeypatch.setattr(dr, "ocr_available", lambda: True)
    monkeypatch.setattr(dr, "ocr_page", lambda page: (INVOICE_TEXT, 92.5))
    doc = dr.read_document(_image_only_pdf(), vision=lambda png: pytest.fail("no vision needed"))
    assert (doc.source, doc.confidence) == ("ocr", 92.5)


def test_low_confidence_ocr_falls_back_to_vision(monkeypatch):
    monkeypatch.setattr(dr, "ocr_available", lambda: True)
    monkeypatch.setattr(dr, "ocr_page", lambda page: ("Br1ght 0ff1ce ~~ Inv0ice BR1-3O1 tota1 ..." * 2, 38.0))
    calls = []

    def fake_vision(png):
        calls.append(png[:8])
        return INVOICE_TEXT

    doc = dr.read_document(_image_only_pdf(), vision=fake_vision)
    assert doc.source == "vision" and calls == [b"\x89PNG\r\n\x1a\n"]
    assert "vision model" in doc.pages[0].note


def test_low_confidence_ocr_is_kept_and_flagged_without_vision(monkeypatch):
    monkeypatch.setattr(dr, "ocr_available", lambda: True)
    monkeypatch.setattr(dr, "ocr_page", lambda page: ("Br1ght 0ff1ce Inv0ice BR1-3O1 tota1 13,98O.OO PO-2O26", 38.0))
    doc = dr.read_document(_image_only_pdf(), vision=None)
    assert doc.source == "ocr" and doc.confidence == 38.0
    assert doc.pages[0].note.startswith("Low OCR confidence")


def test_vision_failure_keeps_the_ocr_text(monkeypatch):
    monkeypatch.setattr(dr, "ocr_available", lambda: True)
    monkeypatch.setattr(dr, "ocr_page", lambda page: ("Br1ght 0ff1ce Inv0ice BR1-3O1 tota1 13,98O.OO PO-2O26", 38.0))

    def broken(png):
        raise TimeoutError("vision model timed out")

    doc = dr.read_document(_image_only_pdf(), vision=broken)
    assert doc.source == "ocr" and "Vision fallback failed" in doc.pages[0].note


def test_unreadable_page_reports_none(monkeypatch):
    monkeypatch.setattr(dr, "ocr_available", lambda: False)
    doc = dr.read_document(_image_only_pdf())
    assert doc.source == "none" and doc.text == ""
    assert doc.pages[0].note == "OCR unavailable"


def test_vision_page_limit(monkeypatch):
    monkeypatch.setattr(dr.settings, "VISION_MAX_PAGES", 1)
    monkeypatch.setattr(dr, "ocr_available", lambda: True)
    monkeypatch.setattr(dr, "ocr_page", lambda page: ("", None))
    two_pages = pymupdf.open()
    for _ in range(2):
        with pymupdf.open(stream=_image_only_pdf(), filetype="pdf") as one:
            two_pages.insert_pdf(one)
    calls = []
    doc = dr.read_document(two_pages.tobytes(), vision=lambda png: calls.append(1) or INVOICE_TEXT)
    assert len(calls) == 1 and [p.source for p in doc.pages] == ["vision", "none"]
    assert doc.source == "vision"


@needs_tesseract
def test_real_tesseract_reads_a_scan():
    doc = dr.read_document(_image_only_pdf(dpi=200))
    assert doc.source == "ocr" and doc.confidence >= 80
    assert "BRI-301" in doc.text and "PO-2026-0102" in doc.text


# ---------------------------------------------------------------- vision request

def test_vision_sends_the_page_as_an_image_part(monkeypatch):
    captured = {}

    def fake_chat(messages, max_tokens, step_name, model=None):
        captured.update(messages=messages, step=step_name, model=model)
        return "transcribed"

    monkeypatch.setattr(vision, "chat_completion", fake_chat)
    monkeypatch.setattr(vision.settings, "VISION_MODEL", "qwen2.5vl:3b")
    assert vision.transcribe_page(b"\x89PNGdata") == "transcribed"
    parts = captured["messages"][0]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert captured["step"] == "vision_transcribe" and captured["model"] == "qwen2.5vl:3b"


def test_vision_reader_follows_the_setting(monkeypatch):
    monkeypatch.setattr(vision.settings, "VISION_ENABLED", False)
    assert vision.vision_reader() is None
    monkeypatch.setattr(vision.settings, "VISION_ENABLED", True)
    assert vision.vision_reader() is vision.transcribe_page


# ---------------------------------------------------------------- authenticity of photos

def test_photo_authenticity_uses_exif_not_our_pdf():
    exif = Image.Exif()
    exif[0x0131] = "Adobe Photoshop 25.0"
    check = check_authenticity({"original_image": _photo(exif=exif), "text_source": "ocr"})
    assert check.result == "warning" and "Photoshop" in check.details
    assert check.evidence["uploaded_as"] == "image"
    clean = check_authenticity({"original_image": _photo(), "text_source": "ocr"})
    assert clean.result == "pass"


def test_scanned_pdf_read_by_ocr_is_not_flagged_for_missing_text_layer():
    check = check_authenticity({"pdf_bytes": _image_only_pdf(), "text_source": "ocr"})
    assert "no text layer" not in check.details
    unread = check_authenticity({"pdf_bytes": _image_only_pdf(), "text_source": "none"})
    assert "could not be read" in unread.details


# ---------------------------------------------------------------- image clean-up

from app.services import image_cleanup as ic  # noqa: E402


def _table_image(angle=0.0):
    """A bordered one-row table, rendered like a scan."""
    doc = pymupdf.open()
    page = doc.new_page()
    for x0, x1, label in [(60, 260, "Keyboard"), (260, 330, "2"), (330, 440, "1,000.00"), (440, 550, "2,000.00")]:
        page.draw_rect(pymupdf.Rect(x0, 100, x1, 130), color=(0, 0, 0), width=1.2)
        page.insert_text((x0 + 6, 120), label, fontsize=12)
    png = page.get_pixmap(dpi=300, colorspace=pymupdf.csGRAY).tobytes("png")
    doc.close()
    img = Image.open(io.BytesIO(png)).convert("L")
    return img.rotate(angle, expand=True, fillcolor=255) if angle else img


def test_long_runs_matches_brute_force():
    import numpy as np

    def brute(mask, length):
        out = np.zeros_like(mask)
        for r in range(mask.shape[0]):
            x = 0
            while x < mask.shape[1]:
                if mask[r, x]:
                    s = x
                    while x < mask.shape[1] and mask[r, x]:
                        x += 1
                    if x - s >= length:
                        out[r, s:x] = True
                else:
                    x += 1
        return out

    rng = np.random.default_rng(3)
    for _ in range(200):
        m = rng.random((rng.integers(1, 5), rng.integers(1, 30))) < 0.7
        length = int(rng.integers(2, 10))
        assert np.array_equal(ic._long_runs(m, length), brute(m, length))


def test_deskew_recovers_a_tilt():
    angle = ic.skew_angle(_table_image(angle=2.5))
    assert abs(angle + 2.5) <= 0.3  # rotating back by about -2.5 degrees


def test_remove_lines_erases_borders_but_keeps_text():
    import numpy as np

    img = _table_image()
    cleaned = ic.remove_lines(img)
    ink_before, ink_after = ic.ink_mask(img).sum(), ic.ink_mask(cleaned).sum()
    assert ink_after < ink_before * 0.7  # the box lines (most of the ink) are gone
    assert ink_after > 0                  # the text is still there
    row = np.asarray(cleaned)[img.height // 2 - 2]
    assert (row < 128).sum() < img.width * 0.2  # no long dark rule across the page


@needs_tesseract
def test_bordered_table_row_is_read_in_one_line():
    import pytesseract

    for angle in (0.0, 2.2):
        img, _ = ic.deskew(_table_image(angle=angle))
        text = pytesseract.image_to_string(ic.remove_lines(img), config="--psm 6").replace(",", "")
        assert any(all(n in line for n in ("Keyboard", "2", "1000.00", "2000.00")) for line in text.splitlines()), text
