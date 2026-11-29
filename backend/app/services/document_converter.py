"""
Turn any supported invoice upload into a PDF, so storage, viewing, OCR and
extraction work the same way for every format.

    PDF                              -> as is
    JPG / PNG / TIFF / BMP / GIF / WEBP -> image_to_pdf()  (one page per image)
    DOCX / ODT / XLSX                -> HTML (tables kept) -> PDF with PyMuPDF Story
    RTF / TXT / CSV / HTML           -> HTML               -> PDF with PyMuPDF Story

The format is decided from the file's bytes (magic numbers, zip contents),
never from the extension alone. The generated PDFs carry a real text layer,
so extraction never needs OCR for office or text files.

Legacy binary Word/Excel files (.doc/.xls) are not supported: they are
rejected with a message asking for DOCX/XLSX or PDF.
"""
import csv
import hashlib
import html
import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import PurePath

import pymupdf

from app.services.document_reader import DocumentReadError, image_to_pdf

PDF_EXTENSIONS = {".pdf"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".webp"}
OFFICE_EXTENSIONS = {".docx", ".odt", ".xlsx"}
TEXT_EXTENSIONS = {".txt", ".csv", ".html", ".htm", ".rtf"}
LEGACY_EXTENSIONS = {".doc", ".xls"}
SUPPORTED_EXTENSIONS = PDF_EXTENSIONS | IMAGE_EXTENSIONS | OFFICE_EXTENSIONS | TEXT_EXTENSIONS

SUPPORTED_FORMATS_LABEL = "PDF, images (JPG, PNG, TIFF, BMP, GIF, WEBP), DOCX, ODT, XLSX, RTF, TXT, CSV or HTML"

MIME_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".tif": "image/tiff", ".tiff": "image/tiff", ".bmp": "image/bmp",
    ".gif": "image/gif", ".webp": "image/webp",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".rtf": "application/rtf", ".txt": "text/plain", ".csv": "text/csv",
    ".html": "text/html", ".htm": "text/html",
}

# A zip (DOCX/ODT/XLSX) may not expand to more than this: guards against zip bombs
MAX_UNZIPPED_BYTES = 60 * 1024 * 1024
# Converted documents longer than this are cut (an invoice is a few pages)
MAX_RENDERED_PAGES = 30
MAX_SHEET_ROWS = 2000

_IMAGE_SIGNATURES = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"II*\x00", b"MM\x00*", b"GIF87a", b"GIF89a")
_OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

_CSS = """
* { font-family: sans-serif; font-size: 10pt; }
h1, h2, h3 { font-size: 12pt; font-weight: bold; margin: 6pt 0 4pt 0; }
p { margin: 0 0 4pt 0; }
pre { font-family: monospace; font-size: 9pt; white-space: pre-wrap; }
table { border-collapse: collapse; width: 100%; margin: 4pt 0 8pt 0; }
td, th { border: 0.5pt solid #888; padding: 2pt 4pt; vertical-align: top; }
th { font-weight: bold; }
"""


@dataclass(frozen=True)
class ConvertedDocument:
    pdf_bytes: bytes
    source_type: str        # pdf | image | document | text   (invoices.source_type)
    mime_type: str          # of the ORIGINAL upload
    sha256: str             # of the ORIGINAL upload (duplicate detection)
    detected_extension: str


def file_extension(filename: str) -> str:
    return PurePath(filename or "").suffix.lower()


def check_extension(filename: str) -> str:
    """The lower-case extension, or DocumentReadError if the type is not supported."""
    extension = file_extension(filename)
    if extension in LEGACY_EXTENSIONS:
        raise DocumentReadError(
            f"Old binary {extension.upper()[1:]} files are not supported. "
            "Save the file as DOCX/XLSX or PDF and upload it again."
        )
    if extension not in SUPPORTED_EXTENSIONS:
        raise DocumentReadError(f"Unsupported file type. Upload {SUPPORTED_FORMATS_LABEL}.")
    return extension


# ------------------------------------------------------------------
# Format detection from the bytes
# ------------------------------------------------------------------
def _zip_kind(raw: bytes) -> str | None:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_UNZIPPED_BYTES:
                raise DocumentReadError("The document expands to an unreasonable size and was rejected.")
            names = set(archive.namelist())
            if "word/document.xml" in names:
                return ".docx"
            if "xl/workbook.xml" in names:
                return ".xlsx"
            if "mimetype" in names and archive.read("mimetype").strip() == b"application/vnd.oasis.opendocument.text":
                return ".odt"
    except zipfile.BadZipFile:
        return None
    return None


def _decode_text(raw: bytes) -> str | None:
    """Text content of a plain-text file, or None if it is binary."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            return None
    if b"\x00" in raw[:4096]:
        return None
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def detect_format(raw: bytes, extension: str) -> str:
    """The real format of `raw` as an extension, checked against the claimed one."""
    if raw.startswith(b"%PDF-"):
        actual = ".pdf"
    elif (raw.startswith(_IMAGE_SIGNATURES) or (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")
          or (raw[:2] == b"BM" and raw[6:10] == b"\x00\x00\x00\x00")):  # BMP: reserved bytes are 0
        actual = "image"
    elif raw.startswith(_OLE_SIGNATURE):
        raise DocumentReadError(
            "This is an old binary Word/Excel file (.doc/.xls), which is not supported. "
            "Save it as DOCX/XLSX or PDF and upload it again."
        )
    elif raw.startswith(b"PK\x03\x04"):
        actual = _zip_kind(raw)
        if actual is None:
            raise DocumentReadError("The archive is not a DOCX, ODT or XLSX document.")
    elif raw.lstrip()[:5] == b"{\\rtf":
        actual = ".rtf"
    elif _decode_text(raw) is not None:
        actual = "text"
    else:
        actual = None

    if actual == "image" and extension in IMAGE_EXTENSIONS:
        return extension
    if actual == "text" and extension in {".txt", ".csv", ".html", ".htm"}:
        return extension
    if actual == extension:
        return extension
    raise DocumentReadError(
        f"The file content does not match its {extension or 'missing'} extension "
        f"(it looks like {_describe(actual)})."
    )


def _describe(kind: str | None) -> str:
    return {None: "an unknown binary file", "image": "an image", "text": "a plain-text file"}.get(
        kind, f"a {kind[1:].upper()} file" if kind else "an unknown file"
    )


# ------------------------------------------------------------------
# Readers -> HTML
# ------------------------------------------------------------------
def _esc(value) -> str:
    return html.escape("" if value is None else str(value))


def _table_html(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    body = "".join("<tr>" + "".join(f"<td>{_esc(cell)}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table>{body}</table>"


def docx_to_html(raw: bytes) -> str:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = docx.Document(io.BytesIO(raw))
    parts = []

    def header_footer(section_part) -> None:
        for paragraph in section_part.paragraphs:
            if paragraph.text.strip():
                parts.append(f"<p>{_esc(paragraph.text)}</p>")
        for table in section_part.tables:
            parts.append(_table_html([[cell.text for cell in row.cells] for row in table.rows]))

    for section in document.sections[:1]:
        header_footer(section.header)

    # Body in document order: paragraphs and tables interleaved
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if text:
                heading = (paragraph.style.name or "").lower().startswith(("heading", "title"))
                parts.append(f"<h2>{_esc(text)}</h2>" if heading else f"<p>{_esc(text)}</p>")
        elif tag == "tbl":
            table = Table(child, document)
            parts.append(_table_html([[cell.text for cell in row.cells] for row in table.rows]))

    for section in document.sections[:1]:
        header_footer(section.footer)
    return "".join(parts)


def odt_to_html(raw: bytes) -> str:
    from odf import teletype
    from odf.opendocument import load
    from odf.table import Table, TableCell, TableRow
    from odf.text import H, P

    document = load(io.BytesIO(raw))
    parts = []

    def walk(node) -> None:
        for child in node.childNodes:
            qname = getattr(child, "qname", None)
            if qname == Table().qname:
                rows = []
                for row in child.getElementsByType(TableRow):
                    rows.append([teletype.extractText(cell) for cell in row.getElementsByType(TableCell)])
                parts.append(_table_html(rows))
            elif qname in (P().qname, H().qname):
                text = teletype.extractText(child).strip()
                if text:
                    tag = "h2" if qname == H().qname else "p"
                    parts.append(f"<{tag}>{_esc(text)}</{tag}>")
            elif getattr(child, "childNodes", None):
                walk(child)

    walk(document.text)
    return "".join(parts)


def xlsx_to_html(raw: bytes) -> str:
    import openpyxl

    workbook = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    parts = []
    try:
        for sheet in workbook.worksheets:
            rows = []
            for row in sheet.iter_rows(values_only=True):
                if len(rows) >= MAX_SHEET_ROWS:
                    break
                cells = ["" if value is None else _cell(value) for value in row]
                if any(cell.strip() for cell in cells):
                    rows.append(cells)
            if rows:
                width = max(len(r) for r in rows)
                # Drop columns that are empty in every row
                keep = [i for i in range(width) if any(i < len(r) and r[i].strip() for r in rows)]
                rows = [[r[i] if i < len(r) else "" for i in keep] for r in rows]
                parts.append(f"<h2>{_esc(sheet.title)}</h2>" + _table_html(rows))
    finally:
        workbook.close()
    return "".join(parts)


def _cell(value) -> str:
    if hasattr(value, "isoformat"):
        return value.isoformat()[:10] if getattr(value, "hour", 0) == 0 else value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def rtf_to_html(raw: bytes) -> str:
    from striprtf.striprtf import rtf_to_text

    text = rtf_to_text(raw.decode("latin-1", errors="replace"), errors="ignore")
    return f"<pre>{_esc(text)}</pre>"


def csv_to_html(text: str) -> str:
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = [row for row in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in row)]
    return _table_html(rows[:MAX_SHEET_ROWS])


_DROP_BLOCKS = re.compile(r"<(script|style|head|iframe|object|embed|svg)\b.*?</\1\s*>", re.I | re.S)
_DROP_TAGS = re.compile(r"<(img|link|meta|base|input|source|video|audio)\b[^>]*>", re.I)
_EVENT_ATTRS = re.compile(r"\s(on\w+|style|src|href)\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)


def html_to_safe_html(text: str) -> str:
    """Keep the HTML's structure (tables, paragraphs) but nothing active or external."""
    text = _DROP_BLOCKS.sub("", text)
    text = _DROP_TAGS.sub("", text)
    return _EVENT_ATTRS.sub("", text)


# ------------------------------------------------------------------
# HTML -> PDF
# ------------------------------------------------------------------
def html_to_pdf(body_html: str, title: str = "") -> bytes:
    if not re.search(r"[A-Za-z0-9]", re.sub(r"<[^>]+>", "", body_html)):
        raise DocumentReadError("The document contains no readable text.")
    story = pymupdf.Story(html=f"<body>{body_html}</body>", user_css=_CSS)
    buffer = io.BytesIO()
    writer = pymupdf.DocumentWriter(buffer)
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (36, 36, -36, -36)
    more, pages = 1, 0
    while more and pages < MAX_RENDERED_PAGES:
        device = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(device)
        writer.end_page()
        pages += 1
    writer.close()

    with pymupdf.open(stream=buffer.getvalue(), filetype="pdf") as doc:
        doc.set_metadata({"title": title[:200], "producer": "InvoiceProcessing document import",
                          "creator": "InvoiceProcessing"})
        return doc.tobytes(garbage=4, deflate=True)


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------
def convert_to_pdf(raw: bytes, filename: str) -> ConvertedDocument:
    """
    Validate `raw` and return it as a PDF plus what kind of upload it was.
    Raises DocumentReadError with a message fit to show the clerk.
    """
    if not raw:
        raise DocumentReadError("The file is empty.")
    extension = detect_format(raw, check_extension(filename))
    sha256 = hashlib.sha256(raw).hexdigest()
    mime_type = MIME_TYPES[extension]

    if extension == ".pdf":
        return ConvertedDocument(raw, "pdf", mime_type, sha256, extension)
    if extension in IMAGE_EXTENSIONS:
        return ConvertedDocument(image_to_pdf(raw), "image", mime_type, sha256, extension)

    title = PurePath(filename).stem
    try:
        if extension == ".docx":
            body, source_type = docx_to_html(raw), "document"
        elif extension == ".odt":
            body, source_type = odt_to_html(raw), "document"
        elif extension == ".xlsx":
            body, source_type = xlsx_to_html(raw), "document"
        elif extension == ".rtf":
            body, source_type = rtf_to_html(raw), "document"
        else:
            text = _decode_text(raw) or ""
            if extension == ".csv":
                body = csv_to_html(text)
            elif extension in (".html", ".htm"):
                body = html_to_safe_html(text)
            else:
                body = f"<pre>{_esc(text)}</pre>"
            source_type = "text"
    except DocumentReadError:
        raise
    except Exception as e:
        raise DocumentReadError(
            f"The {extension[1:].upper()} file could not be read ({type(e).__name__})."
        ) from None

    return ConvertedDocument(html_to_pdf(body, title), source_type, mime_type, sha256, extension)
