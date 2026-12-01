"""
Invoice intake shared by the single upload (POST /invoices) and the
bulk-upload worker (app/services/bulk_upload.py):

    prepared = prepare_upload(raw, filename)        # any supported format -> compressed PDF
    invoice  = create_invoice(cursor, vendor_id, clerk_id, prepared)
    apply_extracted_fields(cursor, invoice_id, vendor_id, validated_result)

Everything is stored in the database (invoice_files + invoice_original_files);
nothing is written to disk.
"""
import json
import uuid
from dataclasses import dataclass

from fastapi import HTTPException
from pydantic import ValidationError

from app.core.config import MAX_FILE_SIZE
from app.schemas.invoice import InvoiceExtractionResult
from app.services.adjustments import replace_adjustments
from app.services.audit import audit_details
from app.services.document_converter import ConvertedDocument, convert_to_pdf
from app.services.document_reader import DocumentReadError
from app.services.pdf_storage import CompressedPdf, compress_pdf, store_original, upload_pdf
from app.services.procurement import apply_po_reference, auto_link_po_by_items

# invoices.file_path value for PDFs stored in the invoice_files table
DB_FILE_PREFIX = "db://invoice_files/"

INVOICE_COLUMNS = """
    invoice_id, vendor_id, invoice_number, invoice_date, due_date, currency,
    subtotal, tax_amount, total_amount, original_filename, file_size_bytes,
    status, is_verified, duplicate_of_invoice_id, uploaded_by_clerk_id,
    created_at, updated_at"""


@dataclass(frozen=True)
class PreparedUpload:
    filename: str
    raw: bytes
    converted: ConvertedDocument
    compressed: CompressedPdf


def read_limited(stream) -> bytes:
    """Read an upload stream, refusing anything over MAX_FILE_SIZE (HTTP 413)."""
    raw = stream.read(MAX_FILE_SIZE + 1)
    if len(raw) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="File size exceeds the limit")
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded File is empty")
    return raw


def prepare_upload(raw: bytes, filename: str) -> PreparedUpload:
    """
    Validate the upload, convert it to PDF and compress it.
    HTTP 400 for unsupported/unreadable files, 413 if it cannot fit in 1 MB.
    """
    try:
        converted = convert_to_pdf(raw, filename)
    except DocumentReadError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # Hash of the upload itself, so re-uploading the same photo/DOCX is caught
    compressed = compress_pdf(converted.pdf_bytes, source_sha256=converted.sha256)
    return PreparedUpload(filename, raw, converted, compressed)


def find_invoice_by_pdf_hash(cursor, sha256: str) -> dict | None:
    """Return the invoice that already holds a PDF with this SHA-256, if any.

    Checks both the original uploads and the compressed copies, since both
    record the hash of the original file.
    """
    cursor.execute(
        """
        SELECT i.invoice_id, i.invoice_number, i.status,
               i.original_filename, i.uploaded_by_clerk_id
        FROM invoices i
        WHERE i.invoice_id IN (
            SELECT invoice_id FROM invoice_original_files WHERE sha256 = %s
            UNION
            SELECT invoice_id FROM invoice_files WHERE sha256 = %s
        )
        ORDER BY i.invoice_id
        LIMIT 1
        """,
        (sha256, sha256)
    )
    row = cursor.fetchone()
    if row is None:
        return None
    columns = [d[0] for d in cursor.description]
    return dict(zip(columns, row))


def duplicate_pdf_error(existing: dict, clerk_id: int) -> HTTPException:
    """409 response for a PDF that was already uploaded."""
    return HTTPException(
        status_code=409,
        detail={
            "message": (
                f"This PDF has already been uploaded as invoice #{existing['invoice_id']}"
                f" ({existing['original_filename']}, status: {existing['status']})."
            ),
            "duplicate_invoice_id": existing["invoice_id"],
            "uploaded_by_you": existing["uploaded_by_clerk_id"] == clerk_id,
        },
    )


def create_invoice(cursor, vendor_id: int, clerk_id: int, prepared: PreparedUpload) -> dict:
    """
    Insert the invoice, its compressed PDF and its original file, in the
    caller's transaction. HTTP 409 if the same file was uploaded before.
    """
    # The advisory lock serialises concurrent uploads of the same file,
    # so two simultaneous uploads cannot both pass the duplicate check.
    cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (prepared.compressed.sha256,))
    duplicate = find_invoice_by_pdf_hash(cursor, prepared.compressed.sha256)
    if duplicate is not None:
        raise duplicate_pdf_error(duplicate, clerk_id)

    cursor.execute(
        f"""
        INSERT INTO invoices (vendor_id, file_path, original_filename, file_size_bytes,
                              uploaded_by_clerk_id, source_type)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING {INVOICE_COLUMNS}
        """,
        (
            vendor_id,
            # The PDF lives in invoice_files; file_path is just a reference
            f"{DB_FILE_PREFIX}{uuid.uuid4()}.pdf",
            prepared.filename,
            prepared.compressed.stored_size,
            clerk_id,
            prepared.converted.source_type,
        ),
    )
    columns = [d[0] for d in cursor.description]
    invoice = dict(zip(columns, cursor.fetchone()))
    audit_details(entity_id=invoice["invoice_id"], vendor_id=vendor_id,
                  filename=prepared.filename, source_type=prepared.converted.source_type)

    upload_pdf(cursor, invoice["invoice_id"], prepared.filename, prepared.compressed)
    store_original(cursor, invoice["invoice_id"], prepared.raw,
                   prepared.converted.mime_type, prepared.compressed.sha256)
    return invoice


def validate_ai_output(ai_result: dict) -> InvoiceExtractionResult:
    try:
        validated_result = InvoiceExtractionResult.model_validate(
            ai_result
        )
        return validated_result
    except ValidationError as e:
        raise ValueError(
            f"AI output validation failed: {e}"
        )

def update_invoices_table(
    cursor,
    invoice_id: int,
    validated_result: InvoiceExtractionResult
):

    cursor.execute(
        """
        UPDATE invoices
        SET
            invoice_number = %s,
            invoice_date = %s,
            due_date = %s,
            currency = %s,
            subtotal = %s,
            tax_amount = %s,
            total_amount = %s,
            status = 'extracted',
            updated_at = NOW()
        WHERE invoice_id = %s
        """,
        (
            validated_result.invoice_number,
            validated_result.invoice_date,
            validated_result.due_date,
            validated_result.currency,
            validated_result.subtotal,
            validated_result.tax_amount,
            validated_result.total_amount,
            invoice_id
        )
    )

    if cursor.rowcount != 1:
        raise ValueError(
            "Invoice could not be updated"
        )

def insert_into_invoice_items_table(
    cursor,
    invoice_id: int,
    validated_result: InvoiceExtractionResult
):

    for item in validated_result.items:
        cursor.execute(
            """
            INSERT INTO invoice_items (
                invoice_id,
                line_no,
                item_name,
                quantity,
                unit_price,
                line_total,
                source
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                invoice_id,
                item.line_no,
                item.item_name,
                item.quantity,
                item.unit_price,
                item.line_total,
                "ai"
            )
        )
def insert_extraction_run(
    cursor,
    invoice_id: int,
    extracted_json: dict | None,
    status: str,
    error_message: str | None = None,
    provider: str | None = None,
    model_name: str | None = None,
    duration_ms: int | None = None,
    text_source: str | None = None,
    text_confidence=None
):

    cursor.execute(
        """
        INSERT INTO extraction_runs (
            invoice_id,
            extracted_json,
            provider,
            model_name,
            status,
            error_message,
            duration_ms,
            text_source,
            text_confidence
        )
        VALUES (%s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            invoice_id,
            json.dumps(extracted_json) if extracted_json is not None else None,
            provider,
            model_name,
            status,
            error_message,
            duration_ms,
            text_source,
            text_confidence
        )
    )


def store_document_text(cursor, invoice_id: int, document) -> None:
    """Keep the text that was read (and how), for the controls and audit."""
    cursor.execute(
        """
        INSERT INTO invoice_document_text
            (invoice_id, text_source, confidence, page_count, char_count, content, details)
        VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (invoice_id) DO UPDATE SET
            text_source = EXCLUDED.text_source, confidence = EXCLUDED.confidence,
            page_count = EXCLUDED.page_count, char_count = EXCLUDED.char_count,
            content = EXCLUDED.content, details = EXCLUDED.details, read_at = now()
        """,
        (invoice_id, document.source, document.confidence, len(document.pages),
         len(document.text), document.text, json.dumps(document.details()))
    )


def store_document_text_values(cursor, invoice_id: int, text_source: str, confidence,
                               page_count: int, content: str, details: dict) -> None:
    """store_document_text() for text that was read earlier (bulk-upload staging)."""
    cursor.execute(
        """
        INSERT INTO invoice_document_text
            (invoice_id, text_source, confidence, page_count, char_count, content, details)
        VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (invoice_id) DO UPDATE SET
            text_source = EXCLUDED.text_source, confidence = EXCLUDED.confidence,
            page_count = EXCLUDED.page_count, char_count = EXCLUDED.char_count,
            content = EXCLUDED.content, details = EXCLUDED.details, read_at = now()
        """,
        (invoice_id, text_source, confidence, page_count, len(content), content,
         json.dumps(details or {})),
    )


def apply_extracted_fields(cursor, invoice_id: int, vendor_id: int,
                           validated_result: InvoiceExtractionResult) -> int | None:
    """
    Write validated extraction results onto the invoice: duplicate link,
    header fields (status -> extracted), PO reference and line items.
    Returns the original invoice's id when this one is a duplicate.
    """
    original_invoice_id = None
    if validated_result.invoice_number:
        cursor.execute(
            """
            SELECT invoice_id
            FROM invoices
            WHERE vendor_id = %s
              AND invoice_number = %s
              AND duplicate_of_invoice_id IS NULL
              AND invoice_id != %s
            LIMIT 1
            """,
            (vendor_id, validated_result.invoice_number, invoice_id),
        )
        existing_invoice = cursor.fetchone()
        if existing_invoice:
            original_invoice_id = existing_invoice[0]
        # Link to the original invoice if this is a duplicate; otherwise keep it as an original.
        cursor.execute(
            "UPDATE invoices SET duplicate_of_invoice_id = %s WHERE invoice_id = %s",
            (original_invoice_id, invoice_id),
        )

    update_invoices_table(cursor, invoice_id, validated_result)
    # Record the PO number printed on the invoice and link the matching
    # purchase order of the same vendor (if any).
    linked_po = apply_po_reference(cursor, invoice_id, validated_result.po_number)
    if linked_po is None and not validated_result.po_number:
        # No PO number printed: link the vendor's PO with the same items, if exactly one
        auto_link_po_by_items(cursor, invoice_id, vendor_id, validated_result.items)
    insert_into_invoice_items_table(cursor, invoice_id, validated_result)
    # Discounts, charges and the tax breakdown
    replace_adjustments(cursor, invoice_id, validated_result.adjustments, source="ai")
    return original_invoice_id
