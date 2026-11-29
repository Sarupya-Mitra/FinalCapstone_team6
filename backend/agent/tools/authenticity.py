"""
check_authenticity(): signs that a PDF was edited or is not a plain invoice.

Works on the ORIGINAL upload (the compressed copy loses the edit history).
These are indicators for a human, not proof: a warning means "look closer".
"""
import re
from datetime import datetime, timedelta, timezone

import pymupdf

from agent.tools.common import Check, Findings
from agent.tools.rules import AUTH_MODIFIED_AFTER_HOURS, EDITING_TOOLS

_PDF_DATE = re.compile(r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([Z+\-])?(\d{2})?'?(\d{2})?")


def parse_pdf_date(value: str | None) -> datetime | None:
    """PDF dates look like D:20261103120000+05'30'."""
    m = _PDF_DATE.match(value or "")
    if not m:
        return None
    year, month, day, hour, minute, second, sign, tz_h, tz_m = m.groups()
    try:
        moment = datetime(int(year), int(month or 1), int(day or 1), int(hour or 0), int(minute or 0), int(second or 0))
    except ValueError:
        return None
    offset = timedelta(hours=int(tz_h or 0), minutes=int(tz_m or 0))
    if sign == "-":
        offset = -offset
    return moment.replace(tzinfo=timezone(offset))


def check_image_authenticity(ctx: dict, image: bytes) -> Check:
    """Photo/scan uploads: the PDF is our own conversion, so check the image."""
    from app.services.document_reader import image_metadata

    f = Findings("authenticity")
    meta = image_metadata(image)
    f.evidence = {"uploaded_as": "image", **meta, "text_read_by": ctx.get("text_source")}
    software = (meta.get("software") or "").lower()
    editor = next((t for t in EDITING_TOOLS if t in software), None)
    if editor:
        f.add("warning", f"The image was saved by an editing tool ({meta['software']}).")
    if not meta:
        f.add("warning", "The uploaded image could not be inspected.")
    return f.to_check("Uploaded as an image; no signs of editing in its metadata.")


def check_authenticity(ctx: dict) -> Check:
    if ctx.get("original_image"):
        return check_image_authenticity(ctx, ctx["original_image"])
    f = Findings("authenticity")
    pdf_bytes = ctx.get("pdf_bytes")
    if not pdf_bytes:
        f.add("warning", "The original document is not available for authenticity checks.")
        return f.to_check("")

    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception:
        f.add("fail", "The file could not be opened as a PDF.")
        return f.to_check("")

    with doc:
        meta = doc.metadata or {}
        producer = (meta.get("producer") or "").strip()
        creator = (meta.get("creator") or "").strip()
        created = parse_pdf_date(meta.get("creationDate"))
        modified = parse_pdf_date(meta.get("modDate"))
        versions = max(doc.version_count, pdf_bytes.count(b"%%EOF"))
        embedded = doc.embfile_count()
        has_js = b"/JavaScript" in pdf_bytes or b"/JS " in pdf_bytes or b"/JS(" in pdf_bytes
        page_count = doc.page_count
        has_text = any(page.get_text().strip() for page in doc)

    f.evidence = {
        "producer": producer or None,
        "creator": creator or None,
        "created": created.isoformat() if created else None,
        "modified": modified.isoformat() if modified else None,
        "versions": versions,
        "embedded_files": embedded,
        "javascript": has_js,
        "pages": page_count,
        "text_layer": has_text,
    }

    tools = f"{producer} {creator}".lower()
    editor = next((t for t in EDITING_TOOLS if t in tools), None)
    if editor:
        f.add("warning", f"The PDF was produced or saved with an editing tool ({producer or creator}).")
    if versions > 1:
        f.add("warning", f"The PDF was changed after it was first saved ({versions - 1} incremental update(s)).")
    if created and modified and modified - created > timedelta(hours=AUTH_MODIFIED_AFTER_HOURS):
        f.add("warning", f"The PDF was modified {(modified - created).days} day(s) after it was created.")
    if created and created > datetime.now(timezone.utc) + timedelta(days=1):
        f.add("warning", "The PDF's creation date is in the future.")
    if has_js:
        f.add("fail", "The PDF contains JavaScript, which an invoice never needs.")
    if embedded:
        f.add("warning", f"The PDF has {embedded} embedded file(s).")
    f.evidence["text_read_by"] = ctx.get("text_source")
    if not has_text and ctx.get("text_source") not in ("ocr", "vision", "mixed"):
        f.add("warning", "The PDF has no text layer and could not be read; figures could not be cross-checked.")

    return f.to_check("No signs of editing found in the PDF's metadata and structure.")
