"""
Loads everything the controls need about one invoice in a few raw-SQL
queries, so every tool works from the same snapshot inside the caller's
transaction.
"""
from app.db.database import fetch_all_dicts, fetch_one_dict
from app.core.config import BASE_DIR, UPLOAD_DIR
from app.services.document_reader import MIN_PAGE_CHARS, useful_chars
from app.services.pdf_storage import load_invoice_pdf_for_viewing
from agent.tools.documents import extract_text, parse_document_facts


def get_purchase_order(cursor, po_id: int | None) -> dict | None:
    """PO header + per-line ordered / received / rejected / accepted quantities."""
    if po_id is None:
        return None
    cursor.execute(
        """
        SELECT po.po_id, po.po_number, po.vendor_id, po.order_date, po.currency,
               po.subtotal, po.tax_amount, po.total_amount, po.status
        FROM purchase_orders po
        WHERE po.po_id = %s
        """,
        (po_id,),
    )
    po = fetch_one_dict(cursor)
    if po is None:
        return None
    cursor.execute(
        """
        SELECT po_item_id, line_no, item_name, quantity_ordered, unit_price, line_total,
               quantity_received, quantity_rejected, quantity_accepted
        FROM po_item_receipts
        WHERE po_id = %s
        ORDER BY line_no
        """,
        (po_id,),
    )
    po["lines"] = fetch_all_dicts(cursor)
    cursor.execute(
        "SELECT COUNT(*) FROM goods_received_notes WHERE po_id = %s",
        (po_id,),
    )
    po["grn_count"] = cursor.fetchone()[0]
    return po


def get_goods_received(cursor, po_id: int) -> list[dict]:
    """GRNs of a PO with their lines (evidence for three-way matching)."""
    cursor.execute(
        """
        SELECT g.grn_number, g.received_date, g.received_by,
               poi.line_no, poi.item_name, gi.quantity_received, gi.quantity_rejected
        FROM goods_received_notes g
        JOIN grn_items gi ON gi.grn_id = g.grn_id
        JOIN purchase_order_items poi ON poi.po_item_id = gi.po_item_id
        WHERE g.po_id = %s
        ORDER BY g.received_date, g.grn_id, poi.line_no
        """,
        (po_id,),
    )
    return fetch_all_dicts(cursor)


def get_previously_billed(cursor, po_id: int, invoice_id: int) -> list[dict]:
    """Line items of OTHER live invoices already billed against the same PO."""
    cursor.execute(
        """
        SELECT ii.invoice_id, i.invoice_number, ii.item_name, ii.quantity, ii.unit_price
        FROM invoice_items ii
        JOIN invoices i ON i.invoice_id = ii.invoice_id
        WHERE i.po_id = %s
          AND i.invoice_id <> %s
          AND i.status IN ('pending_approval', 'discrepancy', 'approved')
          AND i.duplicate_of_invoice_id IS NULL
        """,
        (po_id, invoice_id),
    )
    return fetch_all_dicts(cursor)


def load_invoice_context(cursor, invoice_id: int, with_document: bool = True) -> dict:
    cursor.execute(
        """
        SELECT invoice_id, vendor_id, invoice_number, invoice_date, due_date, currency,
               subtotal, tax_amount, total_amount, status, duplicate_of_invoice_id,
               po_id, po_reference, created_at, source_type, cost_center_id
        FROM invoices
        WHERE invoice_id = %s
        """,
        (invoice_id,),
    )
    invoice = fetch_one_dict(cursor)
    if invoice is None:
        raise LookupError(f"Invoice {invoice_id} not found")

    cursor.execute(
        """
        SELECT line_no, item_name, quantity, unit_price, line_total
        FROM invoice_items
        WHERE invoice_id = %s
        ORDER BY line_no
        """,
        (invoice_id,),
    )
    items = fetch_all_dicts(cursor)

    cursor.execute(
        """
        SELECT vendor_id, vendor_name, tax_id, active, email_domain,
               bank_account_last4, bank_account_hash, verification_status,
               payment_terms_days
        FROM vendors
        WHERE vendor_id = %s
        """,
        (invoice["vendor_id"],),
    )
    vendor = fetch_one_dict(cursor)

    po = get_purchase_order(cursor, invoice["po_id"])
    if po is not None:
        po["grns"] = get_goods_received(cursor, po["po_id"])
        po["previously_billed"] = get_previously_billed(cursor, po["po_id"], invoice_id)

    pdf_bytes, text, text_source, original_image = None, "", "none", None
    if with_document:
        loaded = load_invoice_pdf_for_viewing(cursor, invoice_id)
        if loaded:
            pdf_bytes = loaded[0]
            text = extract_text(pdf_bytes)
            text_source = "text_layer" if text.strip() else "none"
        if useful_chars(text) < MIN_PAGE_CHARS:
            # Scans and photos have no text layer: use the text read by OCR /
            # the vision model at extraction, so vendor checks still see the
            # bank account, tax ID and email printed on the document.
            cursor.execute(
                "SELECT content, text_source FROM invoice_document_text WHERE invoice_id = %s",
                (invoice_id,),
            )
            row = cursor.fetchone()
            if row and row[0]:
                text, text_source = row[0], row[1]
        if invoice.get("source_type") == "image":
            original_image = load_original_upload(cursor, invoice_id)

    return {
        "invoice": invoice,
        "items": items,
        "vendor": vendor,
        "po": po,
        "pdf_bytes": pdf_bytes,
        "original_image": original_image,
        "text": text,
        "text_source": text_source,
        "facts": parse_document_facts(text),
    }


def load_original_upload(cursor, invoice_id: int) -> bytes | None:
    """The uploaded file as received (for images: the photo itself)."""
    cursor.execute(
        "SELECT original_file_location FROM invoice_original_files WHERE invoice_id = %s",
        (invoice_id,),
    )
    row = cursor.fetchone()
    if not row:
        return None
    path = (BASE_DIR / row[0]).resolve()
    if not path.is_relative_to(UPLOAD_DIR.resolve()) or not path.is_file():
        return None
    return path.read_bytes()
