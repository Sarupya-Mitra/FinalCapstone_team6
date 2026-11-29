"""
Deterministic facts read straight from the invoice document text.

Bank details, tax ids and email addresses are parsed with regular
expressions here instead of by the LLM, so banking data never leaves
the server (the extraction prompt redacts it too).
"""
import re

import pymupdf

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_BANK_LINE = re.compile(r"\b(bank|account|a/c|acct|iban)\b", re.I)
_DIGIT_RUN = re.compile(r"(?<![\w-])\d[\d \-]{4,}\d(?![\w-])")
_TAX = re.compile(
    r"\b(?:tax\s*id|gstin|gst\s*no|vat\s*(?:no|number|id)?|tin)\b\s*[:#.]?\s*([A-Z0-9][A-Z0-9\-/]{3,})",
    re.I,
)
_PO = re.compile(
    r"\b(?:p\.?o\.?|purchase\s+order)\s*(?:no\.?|number|#|ref(?:erence)?)?\s*[:#.]?\s*\n?\s*([A-Z]{1,5}[-/]?[A-Z0-9][A-Z0-9/\-]{2,})",
    re.I,
)


def extract_text(pdf_bytes: bytes | None) -> str:
    if not pdf_bytes:
        return ""
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            return "\n".join(page.get_text() for page in doc)
    except Exception:
        return ""


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def parse_document_facts(text: str) -> dict:
    """Facts printed on the document: emails, bank accounts, tax ids, PO refs."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]

    bank_accounts = []
    for i, line in enumerate(lines):
        if not _BANK_LINE.search(line):
            continue
        # The number may sit on the label line or on the next line
        window = line + " " + (lines[i + 1] if i + 1 < len(lines) else "")
        for iban in _IBAN.findall(window):
            bank_accounts.append(iban)
        for run in _DIGIT_RUN.findall(window):
            digits = _digits(run)
            if 6 <= len(digits) <= 34:
                bank_accounts.append(digits)

    joined = "\n".join(lines)
    return {
        "emails": sorted({m.group(0).lower() for m in _EMAIL.finditer(joined)}),
        "email_domains": sorted({m.group(1).lower() for m in _EMAIL.finditer(joined)}),
        "bank_accounts": list(dict.fromkeys(bank_accounts)),
        "tax_ids": list(dict.fromkeys(m.group(1).upper() for m in _TAX.finditer(joined))),
        "po_references": list(dict.fromkeys(m.group(1).upper() for m in _PO.finditer(joined))),
        "header_lines": lines[:4],
    }


def mask_account(number: str) -> str:
    digits = re.sub(r"[^A-Za-z0-9]", "", number)
    return f"••••{digits[-4:]}" if len(digits) >= 4 else "••••"
