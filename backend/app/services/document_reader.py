"""
Read the text of an invoice document, whatever its form.

    image upload (JPG/PNG/TIFF)  -> image_to_pdf(): one PDF page per image,
                                    downscaled to ~200 dpi A4, EXIF rotation fixed
    read_document(pdf_bytes), page by page:
        1. PDF text layer          (digital PDFs: exact, instant)
        2. Tesseract OCR           (scans/photos: 300 dpi render, word confidence)
        3. vision model, optional  (pages whose OCR confidence is too low)

Each page records which method produced its text, so the clerk and the
approver know how far to trust the extracted values.
"""
import io
import re
from dataclasses import dataclass, field

import pymupdf
from PIL import Image, ImageFilter, ImageOps

from app.core.config import settings
from app.services.image_cleanup import deskew, remove_lines

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
_IMAGE_SIGNATURES = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"II*\x00", b"MM\x00*")

# A page "has text" when it carries at least this many letters/digits
MIN_PAGE_CHARS = 40
# A4 at ~200 dpi: enough for OCR, small enough for the 1 MB storage limit
MAX_IMAGE_PIXELS_LONG_SIDE = 2400
A4_WIDTH_PT, A4_HEIGHT_PT = 595, 842
JPEG_QUALITY = 80


class DocumentReadError(Exception):
    pass


@dataclass
class PageText:
    page: int
    source: str                    # text_layer | ocr | vision | none
    text: str
    confidence: float | None = None
    note: str | None = None


@dataclass
class DocumentText:
    pages: list[PageText] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.pages if p.text).strip()

    @property
    def source(self) -> str:
        sources = {p.source for p in self.pages if p.text}
        if not sources:
            return "none"
        return sources.pop() if len(sources) == 1 else "mixed"

    @property
    def confidence(self) -> float | None:
        """Mean confidence of the non-text-layer pages (None when all digital)."""
        values = [p.confidence for p in self.pages if p.text and p.confidence is not None]
        return round(sum(values) / len(values), 2) if values else None

    def details(self) -> dict:
        return {"pages": [{"page": p.page, "source": p.source, "confidence": p.confidence,
                           "chars": len(p.text), "note": p.note} for p in self.pages]}


def is_image(raw: bytes) -> bool:
    return raw.startswith(_IMAGE_SIGNATURES)


def useful_chars(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9]", text or ""))


# ------------------------------------------------------------------
# Images -> PDF
# ------------------------------------------------------------------
def image_to_pdf(raw: bytes) -> bytes:
    """Convert a photo/scan (all frames of a TIFF) into a PDF, one page per image."""
    try:
        image = Image.open(io.BytesIO(raw))
        frames = []
        for index in range(getattr(image, "n_frames", 1)):
            image.seek(index)
            frame = ImageOps.exif_transpose(image.copy()).convert("RGB")
            frame.thumbnail((MAX_IMAGE_PIXELS_LONG_SIDE, MAX_IMAGE_PIXELS_LONG_SIDE))
            frames.append(frame)
    except Exception as e:
        raise DocumentReadError(f"The image could not be read: {type(e).__name__}") from None

    doc = pymupdf.open()
    for frame in frames:
        buffer = io.BytesIO()
        frame.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        # Fit the image on an A4 page in its own orientation
        landscape = frame.width > frame.height
        width, height = (A4_HEIGHT_PT, A4_WIDTH_PT) if landscape else (A4_WIDTH_PT, A4_HEIGHT_PT)
        page = doc.new_page(width=width, height=height)
        page.insert_image(page.rect, stream=buffer.getvalue(), keep_proportion=True)
    doc.set_metadata({"producer": "InvoiceProcessing image import", "creator": "InvoiceProcessing"})
    data = doc.tobytes(garbage=4, deflate=True)
    doc.close()
    return data


def image_metadata(raw: bytes) -> dict:
    """EXIF facts of an uploaded image (for authenticity checks)."""
    try:
        image = Image.open(io.BytesIO(raw))
        exif = image.getexif()
        software = exif.get(0x0131)  # Software
        modified = exif.get(0x0132)  # DateTime
        return {"format": image.format, "width": image.width, "height": image.height,
                "software": str(software) if software else None,
                "modified": str(modified) if modified else None}
    except Exception:
        return {}


# ------------------------------------------------------------------
# OCR
# ------------------------------------------------------------------
def _render(page, dpi: int) -> Image.Image:
    pixmap = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    return Image.open(io.BytesIO(pixmap.tobytes("png")))


def ocr_page(page) -> tuple[str, float | None]:
    """
    Tesseract OCR of one page: (text, mean word confidence 0-100).

    The page is straightened and its table borders are erased first
    (app/services/image_cleanup.py): Tesseract otherwise reads bordered
    tables cell by cell and loses quantities and whole rows.
    A low-confidence pass is retried on a de-speckled image (median filter,
    which removes scanner/fax noise) and the better of the two is kept.
    """
    image, _angle = deskew(_render(page, settings.OCR_DPI))
    image = remove_lines(image)
    text, confidence = _ocr_image(image)
    if (confidence or 0) < settings.OCR_MIN_CONFIDENCE:
        cleaned = image.filter(ImageFilter.MedianFilter(3))
        text2, confidence2 = _ocr_image(cleaned)
        if (confidence2 or 0) > (confidence or 0):
            return text2, confidence2
    return text, confidence


def _ocr_image(image: Image.Image) -> tuple[str, float | None]:
    import pytesseract

    if settings.TESSERACT_CMD:
        pytesseract.pytesseract.tesseract_cmd = settings.TESSERACT_CMD
    data = pytesseract.image_to_data(
        image, lang=settings.OCR_LANGUAGES, config="--psm 6 -c preserve_interword_spaces=1", output_type=pytesseract.Output.DICT
    )
    lines: dict[tuple, list[str]] = {}
    confidences = []
    for i, word in enumerate(data["text"]):
        word = (word or "").strip()
        conf = float(data["conf"][i])
        if not word or conf < 0:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)
        if re.search(r"[A-Za-z0-9]", word):
            confidences.append(conf)
    text = "\n".join(" ".join(words) for _, words in sorted(lines.items()))
    confidence = round(sum(confidences) / len(confidences), 2) if confidences else None
    return text, confidence


def ocr_available() -> bool:
    try:
        import pytesseract

        if settings.TESSERACT_CMD:
            pytesseract.pytesseract.tesseract_cmd = settings.TESSERACT_CMD
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


# ------------------------------------------------------------------
# Whole document
# ------------------------------------------------------------------
def read_document(pdf_bytes: bytes, vision=None) -> DocumentText:
    """
    Text of every page, choosing the best available method per page.
    `vision(page_png_bytes) -> str` is called for pages whose OCR is not
    trustworthy (see agent/vision.py); None = no vision fallback.
    """
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as e:
        raise DocumentReadError(f"Unable to read PDF: {e}") from None

    result = DocumentText()
    ocr_ok = settings.OCR_ENABLED and ocr_available()
    vision_pages = 0
    with doc:
        for number, page in enumerate(doc, start=1):
            layer = (page.get_text("text") or "").strip()
            if useful_chars(layer) >= MIN_PAGE_CHARS:
                result.pages.append(PageText(number, "text_layer", layer))
                continue

            ocr_text, confidence, note = "", None, None
            if ocr_ok:
                try:
                    ocr_text, confidence = ocr_page(page)
                except Exception as e:
                    note = f"OCR failed: {type(e).__name__}"
            else:
                note = "OCR unavailable"

            trusted = useful_chars(ocr_text) >= MIN_PAGE_CHARS and (confidence or 0) >= settings.OCR_MIN_CONFIDENCE
            if not trusted and vision is not None and vision_pages < settings.VISION_MAX_PAGES:
                vision_pages += 1
                try:
                    pixmap = page.get_pixmap(dpi=150)
                    transcript = (vision(pixmap.tobytes("png")) or "").strip()
                    if useful_chars(transcript) >= MIN_PAGE_CHARS:
                        result.pages.append(PageText(
                            number, "vision", transcript, None,
                            f"OCR confidence {confidence}; transcribed by a vision model",
                        ))
                        continue
                    note = "Vision model returned too little text"
                except Exception as e:
                    note = f"Vision fallback failed: {type(e).__name__}"

            if useful_chars(ocr_text) >= MIN_PAGE_CHARS:
                if not trusted:
                    note = note or f"Low OCR confidence ({confidence})"
                result.pages.append(PageText(number, "ocr", ocr_text, confidence, note))
            else:
                result.pages.append(PageText(number, "none", "", confidence, note or "No readable text"))
    return result
