"""
Bulk invoice upload (clerk).

    POST   /bulk-uploads                          new batch
    POST   /bulk-uploads/{id}/files               add up to BULK_MAX_FILES_PER_REQUEST files (queued)
    GET    /bulk-uploads                          my batches with progress
    GET    /bulk-uploads/{id}                     progress counts (cheap: poll this)
    GET    /bulk-uploads/{id}/items               rows, paged, optional ?status=
    GET    /bulk-uploads/{id}/vendor-suggestions  new vendors to create, grouped
    POST   /bulk-uploads/{id}/vendors             create a vendor from a suggestion + assign it
    POST   /bulk-uploads/{id}/confirm             turn 'ready' rows into invoices
    PUT    /bulk-uploads/items/{item_id}/vendor   pick / change the vendor
    POST   /bulk-uploads/items/{item_id}/retry    process again
    DELETE /bulk-uploads/items/{item_id}          discard
    GET    /bulk-uploads/items/{item_id}/pdf      preview

Reads and simple updates are plain SQL. The AI only runs in the background
worker (app/services/bulk_upload.py), and only where it adds something.
"""
import hashlib
from pathlib import PurePath

import psycopg2
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile

from app.core.config import MAX_FILE_SIZE, settings
from app.db.database import fetch_all_dicts, fetch_one_dict, get_connection_db
from app.routers.auth import require_role
from app.routers.vendors import insert_vendor
from app.schemas.bulk_upload import BatchCreate, ConfirmItems, ItemVendorAssign, VendorFromSuggestion
from app.schemas.invoice import InvoiceExtractionResult
from app.services.audit import audit_details
from app.services.bulk_upload import worker
from app.services.document_converter import ConvertedDocument, check_extension
from app.services.document_reader import DocumentReadError
from app.services.invoice_intake import (
    PreparedUpload, apply_extracted_fields, create_invoice, insert_extraction_run,
    store_document_text_values,
)
from app.services.pdf_storage import CompressedPdf, inline_pdf_response

router = APIRouter(prefix="/bulk-uploads", tags=["Bulk upload"])

CONFIRM_LIMIT = 50
TERMINAL = ("ready", "needs_vendor", "duplicate", "failed", "confirmed", "discarded")

ITEM_COLUMNS = """
    i.item_id, i.batch_id, i.original_filename, i.file_size_bytes, i.mime_type, i.source_type,
    i.status, i.stage, i.attempts, i.error_message,
    i.pdf_page_count, (i.pdf_data IS NOT NULL) AS has_preview,
    i.text_source, i.text_confidence,
    i.extracted_json, i.extraction_status, i.extraction_error,
    i.vendor_facts, i.matched_vendor_id, v.vendor_name AS matched_vendor_name,
    v.verification_status AS matched_vendor_verification,
    i.match_method, i.match_confidence, i.match_evidence, i.vendor_candidates,
    i.new_vendor_draft, i.draft_group_key, i.agent_trace,
    i.duplicate_of_invoice_id, i.invoice_id, i.created_at, i.processed_at
"""


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------
def _own_batch(cursor, batch_id: int, clerk_id: int) -> dict:
    cursor.execute(
        "SELECT batch_id, clerk_id, name, created_at FROM upload_batches WHERE batch_id = %s",
        (batch_id,),
    )
    batch = fetch_one_dict(cursor)
    if batch is None or batch["clerk_id"] != clerk_id:
        raise HTTPException(status_code=404, detail="Batch not found")
    return batch


def _own_item(cursor, item_id: int, clerk_id: int, lock: bool = False) -> dict:
    cursor.execute(
        f"""
        SELECT i.item_id, i.batch_id, i.status, i.matched_vendor_id, i.extracted_json
        FROM upload_batch_items i
        JOIN upload_batches b ON b.batch_id = i.batch_id
        WHERE i.item_id = %s AND b.clerk_id = %s
        {"FOR UPDATE OF i" if lock else ""}
        """,
        (item_id, clerk_id),
    )
    item = fetch_one_dict(cursor)
    if item is None:
        raise HTTPException(status_code=404, detail="File not found")
    return item


def _progress(cursor, batch_id: int) -> dict:
    cursor.execute(
        """
        SELECT status, stage, count(*) AS n
        FROM upload_batch_items WHERE batch_id = %s
        GROUP BY status, stage
        """,
        (batch_id,),
    )
    counts = {s: 0 for s in ("queued", "processing") + TERMINAL}
    stages = {"reading": 0, "extracting": 0, "matching": 0}
    for row in fetch_all_dicts(cursor):
        counts[row["status"]] += row["n"]
        if row["stage"]:
            stages[row["stage"]] += row["n"]
    total = sum(counts.values())
    cursor.execute(
        """
        SELECT count(DISTINCT coalesce(draft_group_key, 'item:' || item_id))
        FROM upload_batch_items
        WHERE batch_id = %s AND status = 'needs_vendor' AND new_vendor_draft IS NOT NULL
        """,
        (batch_id,),
    )
    suggestions = cursor.fetchone()[0]
    pending = counts["queued"] + counts["processing"]
    return {"total": total, "counts": counts, "stages": stages, "pending": pending,
            "done": total - pending, "vendor_suggestions": suggestions,
            "complete": total > 0 and pending == 0}


def _duplicate_number(cursor, vendor_id: int, extracted: dict | None) -> int | None:
    number = (extracted or {}).get("invoice_number")
    if not number:
        return None
    cursor.execute(
        """
        SELECT invoice_id FROM invoices
        WHERE vendor_id = %s AND invoice_number = %s AND duplicate_of_invoice_id IS NULL
        LIMIT 1
        """,
        (vendor_id, number),
    )
    row = cursor.fetchone()
    return row[0] if row else None


def _vendor_exists(cursor, vendor_id: int) -> dict:
    cursor.execute("SELECT vendor_id, vendor_name, active FROM vendors WHERE vendor_id = %s", (vendor_id,))
    vendor = fetch_one_dict(cursor)
    if vendor is None:
        raise HTTPException(status_code=404, detail="Vendor not found")
    return vendor


# ------------------------------------------------------------------
# Batches
# ------------------------------------------------------------------
@router.post("/")
def create_batch(body: BatchCreate, current_user: dict = Depends(require_role("clerk"))):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO upload_batches (clerk_id, name) VALUES (%s, %s)
                RETURNING batch_id, name, created_at
                """,
                (current_user["id"], (body.name or "").strip() or None),
            )
            batch = fetch_one_dict(cursor)
        conn.commit()
        audit_details(entity_id=batch["batch_id"])
        return {**batch, "limits": {
            "max_files_per_batch": settings.BULK_MAX_FILES_PER_BATCH,
            "max_files_per_request": settings.BULK_MAX_FILES_PER_REQUEST,
            "max_file_bytes": MAX_FILE_SIZE,
        }}
    finally:
        conn.close()


@router.get("/")
def list_batches(limit: int = Query(20, ge=1, le=100),
                 current_user: dict = Depends(require_role("clerk"))):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT b.batch_id, b.name, b.created_at,
                       count(i.item_id) AS total,
                       count(*) FILTER (WHERE i.status IN ('queued', 'processing')) AS pending,
                       count(*) FILTER (WHERE i.status = 'ready') AS ready,
                       count(*) FILTER (WHERE i.status = 'needs_vendor') AS needs_vendor,
                       count(*) FILTER (WHERE i.status = 'confirmed') AS confirmed,
                       count(*) FILTER (WHERE i.status IN ('failed', 'duplicate')) AS problems
                FROM upload_batches b
                LEFT JOIN upload_batch_items i ON i.batch_id = b.batch_id
                WHERE b.clerk_id = %s
                GROUP BY b.batch_id
                ORDER BY b.batch_id DESC
                LIMIT %s
                """,
                (current_user["id"], limit),
            )
            return fetch_all_dicts(cursor)
    finally:
        conn.close()


@router.get("/{batch_id}")
def get_batch(batch_id: int, current_user: dict = Depends(require_role("clerk"))):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            batch = _own_batch(cursor, batch_id, current_user["id"])
            return {**batch, **_progress(cursor, batch_id)}
    finally:
        conn.close()


@router.post("/{batch_id}/files")
def add_files(batch_id: int, files: list[UploadFile] = File(...),
              current_user: dict = Depends(require_role("clerk"))):
    """
    Store files for background processing. Checks only what is cheap (name,
    type, size, repeat within the batch); reading/extraction happen later.
    Returns a per-file result, so one bad file never fails the others.
    """
    if len(files) > settings.BULK_MAX_FILES_PER_REQUEST:
        raise HTTPException(
            status_code=413,
            detail=f"Send at most {settings.BULK_MAX_FILES_PER_REQUEST} files per request.",
        )
    results = []
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            _own_batch(cursor, batch_id, current_user["id"])
            # Serialise concurrent chunks of the same batch for the limit check
            cursor.execute("SELECT 1 FROM upload_batches WHERE batch_id = %s FOR UPDATE", (batch_id,))
            cursor.execute("SELECT count(*) FROM upload_batch_items WHERE batch_id = %s", (batch_id,))
            room = settings.BULK_MAX_FILES_PER_BATCH - cursor.fetchone()[0]

            for upload in files:
                filename = PurePath(upload.filename or "").name
                try:
                    if not filename:
                        raise ValueError("Filename is required")
                    if room <= 0:
                        raise ValueError(
                            f"The batch is full ({settings.BULK_MAX_FILES_PER_BATCH} files). Start a new batch.")
                    check_extension(filename)
                    raw = upload.file.read(MAX_FILE_SIZE + 1)
                    if not raw:
                        raise ValueError("The file is empty")
                    if len(raw) > MAX_FILE_SIZE:
                        raise ValueError(f"The file is larger than {MAX_FILE_SIZE // (1024 * 1024)} MB")
                    cursor.execute(
                        """
                        INSERT INTO upload_batch_items
                            (batch_id, original_filename, file_size_bytes, sha256, file_data)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (batch_id, sha256) DO NOTHING
                        RETURNING item_id
                        """,
                        (batch_id, filename[:255], len(raw), hashlib.sha256(raw).hexdigest(), raw),
                    )
                    row = cursor.fetchone()
                    if row is None:
                        raise ValueError("The same file is already in this batch")
                    room -= 1
                    results.append({"filename": filename, "accepted": True, "item_id": row[0]})
                except (ValueError, DocumentReadError) as e:
                    results.append({"filename": filename or "(no name)", "accepted": False, "error": str(e)})
                finally:
                    upload.file.close()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    accepted = sum(r["accepted"] for r in results)
    if accepted:
        worker.notify()
    audit_details(entity_id=batch_id, accepted=accepted, rejected=len(results) - accepted)
    return {"batch_id": batch_id, "accepted": accepted, "rejected": len(results) - accepted, "files": results}


@router.get("/{batch_id}/items")
def list_items(batch_id: int,
               status: str | None = Query(None, pattern="^(queued|processing|ready|needs_vendor|duplicate|failed|confirmed|discarded|active)$"),
               limit: int = Query(50, ge=1, le=200),
               offset: int = Query(0, ge=0),
               current_user: dict = Depends(require_role("clerk"))):
    """`status=active` = everything not confirmed or discarded."""
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            _own_batch(cursor, batch_id, current_user["id"])
            where, params = "i.batch_id = %s", [batch_id]
            if status == "active":
                where += " AND i.status NOT IN ('confirmed', 'discarded')"
            elif status:
                where += " AND i.status = %s"
                params.append(status)
            cursor.execute(f"SELECT count(*) FROM upload_batch_items i WHERE {where}", params)
            total = cursor.fetchone()[0]
            cursor.execute(
                f"""
                SELECT {ITEM_COLUMNS}
                FROM upload_batch_items i
                LEFT JOIN vendors v ON v.vendor_id = i.matched_vendor_id
                WHERE {where}
                ORDER BY i.item_id
                LIMIT %s OFFSET %s
                """,
                [*params, limit, offset],
            )
            return {"total": total, "limit": limit, "offset": offset, "items": fetch_all_dicts(cursor)}
    finally:
        conn.close()


@router.get("/{batch_id}/vendor-suggestions")
def vendor_suggestions(batch_id: int, current_user: dict = Depends(require_role("clerk"))):
    """
    One suggestion per unknown vendor: files that share a tax id / name are
    grouped, and their drafts are merged so every field the documents show is
    prefilled.
    """
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            _own_batch(cursor, batch_id, current_user["id"])
            cursor.execute(
                """
                SELECT item_id, original_filename, new_vendor_draft,
                       coalesce(draft_group_key, 'item:' || item_id) AS group_key,
                       vendor_candidates
                FROM upload_batch_items
                WHERE batch_id = %s AND status = 'needs_vendor' AND new_vendor_draft IS NOT NULL
                ORDER BY item_id
                """,
                (batch_id,),
            )
            rows = fetch_all_dicts(cursor)
    finally:
        conn.close()

    groups: dict[str, dict] = {}
    for row in rows:
        group = groups.setdefault(row["group_key"], {
            "group_key": row["group_key"], "draft": {}, "item_ids": [], "files": [], "similar_vendors": {},
        })
        group["item_ids"].append(row["item_id"])
        group["files"].append(row["original_filename"])
        for field, value in (row["new_vendor_draft"] or {}).items():
            if field != "missing_fields" and value not in (None, "") and group["draft"].get(field) in (None, ""):
                group["draft"][field] = value
        for candidate in row["vendor_candidates"] or []:
            group["similar_vendors"].setdefault(candidate["vendor_id"], candidate)

    result = []
    for group in groups.values():
        draft = group["draft"]
        draft.setdefault("payment_terms_days", 30)
        draft["missing_fields"] = [f for f in ("vendor_name", "contact_reference", "tax_id") if not draft.get(f)]
        group["similar_vendors"] = sorted(group["similar_vendors"].values(), key=lambda c: -c["score"])[:5]
        group["count"] = len(group["item_ids"])
        result.append(group)
    return sorted(result, key=lambda g: -g["count"])


@router.post("/{batch_id}/vendors")
def create_vendor_from_suggestion(batch_id: int, body: VendorFromSuggestion,
                                  current_user: dict = Depends(require_role("clerk"))):
    """Create the (clerk-edited) suggested vendor and assign it to the given files."""
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            _own_batch(cursor, batch_id, current_user["id"])
            try:
                vendor = insert_vendor(cursor, body.vendor, created_from="bulk_suggestion")
            except psycopg2.errors.UniqueViolation:
                conn.rollback()
                with conn.cursor() as lookup:
                    lookup.execute("SELECT vendor_id FROM vendors WHERE lower(vendor_name) = lower(%s)",
                                   (body.vendor.vendor_name,))
                    existing = lookup.fetchone()
                raise HTTPException(status_code=409, detail={
                    "message": f"A vendor named '{body.vendor.vendor_name}' already exists. "
                               "Assign the existing vendor instead.",
                    "existing_vendor_id": existing[0] if existing else None,
                })
            assigned = _assign(cursor, batch_id, body.item_ids, vendor["vendor_id"], "created")
        conn.commit()
        audit_details(entity_id=batch_id, vendor_id=vendor["vendor_id"], vendor_name=vendor["vendor_name"],
                      assigned_items=assigned)
        return {"vendor": vendor, "assigned": assigned}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _assign(cursor, batch_id: int, item_ids: list[int], vendor_id: int, method: str) -> int:
    cursor.execute(
        """
        SELECT item_id, extracted_json FROM upload_batch_items
        WHERE batch_id = %s AND item_id = ANY(%s) AND status IN ('ready', 'needs_vendor')
        FOR UPDATE
        """,
        (batch_id, item_ids),
    )
    rows = cursor.fetchall()
    for item_id, extracted in rows:
        cursor.execute(
            """
            UPDATE upload_batch_items
            SET matched_vendor_id = %s, match_method = %s, match_confidence = 1,
                match_evidence = jsonb_build_object('reasons', jsonb_build_array(%s::text), 'warnings', '[]'::jsonb),
                duplicate_of_invoice_id = %s, status = 'ready', updated_at = now()
            WHERE item_id = %s
            """,
            (vendor_id, method,
             "Vendor created from the suggestion" if method == "created" else "Chosen by the clerk",
             _duplicate_number(cursor, vendor_id, extracted), item_id),
        )
    return len(rows)


@router.put("/items/{item_id}/vendor")
def assign_vendor(item_id: int, body: ItemVendorAssign, current_user: dict = Depends(require_role("clerk"))):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            item = _own_item(cursor, item_id, current_user["id"], lock=True)
            if item["status"] not in ("ready", "needs_vendor"):
                raise HTTPException(status_code=400, detail=f"A {item['status']} file cannot be changed")
            vendor = _vendor_exists(cursor, body.vendor_id)
            if not vendor["active"]:
                raise HTTPException(status_code=400, detail="The vendor is inactive")
            _assign(cursor, item["batch_id"], [item_id], body.vendor_id, "manual")
        conn.commit()
        audit_details(entity_id=item["batch_id"], item_id=item_id, vendor_id=body.vendor_id)
        return {"item_id": item_id, "vendor_id": body.vendor_id, "status": "ready"}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.post("/items/{item_id}/retry")
def retry_item(item_id: int, current_user: dict = Depends(require_role("clerk"))):
    """Process the file again (after a failure, or to re-run vendor matching)."""
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            item = _own_item(cursor, item_id, current_user["id"], lock=True)
            if item["status"] not in ("failed", "needs_vendor", "ready", "duplicate"):
                raise HTTPException(status_code=400, detail=f"A {item['status']} file cannot be retried")
            cursor.execute(
                """
                UPDATE upload_batch_items
                SET status = 'queued', stage = NULL, attempts = 0, error_message = NULL,
                    matched_vendor_id = NULL, match_method = NULL, match_confidence = NULL,
                    match_evidence = NULL, vendor_candidates = NULL, new_vendor_draft = NULL,
                    draft_group_key = NULL, agent_trace = NULL, duplicate_of_invoice_id = NULL,
                    updated_at = now()
                WHERE item_id = %s AND file_data IS NOT NULL
                """,
                (item_id,),
            )
            if cursor.rowcount != 1:
                raise HTTPException(status_code=400, detail="The file is no longer available")
        conn.commit()
        worker.notify()
        return {"item_id": item_id, "status": "queued"}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.delete("/items/{item_id}")
def discard_item(item_id: int, current_user: dict = Depends(require_role("clerk"))):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            item = _own_item(cursor, item_id, current_user["id"], lock=True)
            if item["status"] in ("confirmed", "processing"):
                raise HTTPException(status_code=400, detail=f"A {item['status']} file cannot be discarded")
            cursor.execute(
                """
                UPDATE upload_batch_items
                SET status = 'discarded', file_data = NULL, pdf_data = NULL, document_text = NULL,
                    updated_at = now()
                WHERE item_id = %s
                """,
                (item_id,),
            )
        conn.commit()
        return {"item_id": item_id, "status": "discarded"}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.get("/items/{item_id}/pdf")
def preview_item(item_id: int, current_user: dict = Depends(require_role("clerk"))):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            _own_item(cursor, item_id, current_user["id"])
            cursor.execute(
                "SELECT pdf_data, original_filename FROM upload_batch_items WHERE item_id = %s", (item_id,))
            data, filename = cursor.fetchone()
    finally:
        conn.close()
    if data is None:
        raise HTTPException(status_code=404, detail="No preview yet: the file has not been read")
    stem = PurePath(filename).stem or "invoice"
    return inline_pdf_response(bytes(data), f"{stem}.pdf")


# ------------------------------------------------------------------
# Confirm: staging rows -> invoices
# ------------------------------------------------------------------
def _prepared_from_item(item: dict) -> PreparedUpload:
    pdf = bytes(item["pdf_data"])
    converted = ConvertedDocument(pdf, item["source_type"], item["mime_type"], item["sha256"], "")
    compressed = CompressedPdf(pdf, item["pdf_original_size"] or len(pdf), item["pdf_page_count"] or 1,
                               item["sha256"])
    return PreparedUpload(item["original_filename"], bytes(item["file_data"]), converted, compressed)


def confirm_item(cursor, item: dict, clerk_id: int) -> dict:
    """Create the invoice for one 'ready' item (caller handles the savepoint)."""
    vendor_id = item["matched_vendor_id"]
    invoice = create_invoice(cursor, vendor_id, clerk_id, _prepared_from_item(item))
    invoice_id = invoice["invoice_id"]
    if item["document_text"] is not None:
        store_document_text_values(cursor, invoice_id, item["text_source"] or "none", item["text_confidence"],
                                   item["pdf_page_count"] or 1, item["document_text"], item["text_details"])

    status, duplicate_of = "uploaded", None
    if item["extraction_status"] == "success" and item["extracted_json"]:
        validated = InvoiceExtractionResult.model_validate(item["extracted_json"])
        duplicate_of = apply_extracted_fields(cursor, invoice_id, vendor_id, validated)
        status = "extracted"
    insert_extraction_run(
        cursor=cursor, invoice_id=invoice_id,
        extracted_json=item["extracted_json"] if status == "extracted" else None,
        status=item["extraction_status"] or "no_text",
        error_message=item["extraction_error"],
        provider=item["extraction_provider"], model_name=item["extraction_model"],
        duration_ms=item["extraction_ms"], text_source=item["text_source"],
        text_confidence=item["text_confidence"],
    )
    cursor.execute(
        """
        UPDATE upload_batch_items
        SET status = 'confirmed', invoice_id = %s, file_data = NULL, pdf_data = NULL,
            document_text = NULL, updated_at = now()
        WHERE item_id = %s
        """,
        (invoice_id, item["item_id"]),
    )
    return {"item_id": item["item_id"], "invoice_id": invoice_id, "status": status,
            "duplicate_of_invoice_id": duplicate_of}


@router.post("/{batch_id}/confirm")
def confirm_items(batch_id: int, body: ConfirmItems, current_user: dict = Depends(require_role("clerk"))):
    """
    Create invoices from 'ready' files, reusing the text and AI extraction
    already done (nothing is re-read). Each file is its own savepoint: one
    failure does not stop the rest. At most CONFIRM_LIMIT files per call.
    """
    clerk_id = current_user["id"]
    results = []
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            _own_batch(cursor, batch_id, clerk_id)
            filters, params = "", [batch_id]
            if body.item_ids is not None:
                filters, params = " AND item_id = ANY(%s)", [batch_id, body.item_ids]
            cursor.execute(
                f"""
                SELECT item_id, original_filename, file_data, mime_type, source_type, sha256,
                       pdf_data, pdf_page_count, pdf_original_size, document_text, text_source,
                       text_confidence, text_details, extracted_json, extraction_status,
                       extraction_error, extraction_provider, extraction_model, extraction_ms,
                       matched_vendor_id
                FROM upload_batch_items
                WHERE batch_id = %s AND status = 'ready' AND matched_vendor_id IS NOT NULL
                      AND pdf_data IS NOT NULL{filters}
                ORDER BY item_id
                LIMIT {CONFIRM_LIMIT}
                FOR UPDATE SKIP LOCKED
                """,
                params,
            )
            items = fetch_all_dicts(cursor)
            for item in items:
                cursor.execute("SAVEPOINT confirm_item")
                try:
                    results.append(confirm_item(cursor, item, clerk_id))
                    cursor.execute("RELEASE SAVEPOINT confirm_item")
                except HTTPException as e:
                    cursor.execute("ROLLBACK TO SAVEPOINT confirm_item")
                    detail = e.detail if isinstance(e.detail, dict) else {"message": str(e.detail)}
                    if e.status_code == 409:
                        cursor.execute(
                            """
                            UPDATE upload_batch_items
                            SET status = 'duplicate', duplicate_of_invoice_id = %s, error_message = %s,
                                updated_at = now()
                            WHERE item_id = %s
                            """,
                            (detail.get("duplicate_invoice_id"), detail.get("message"), item["item_id"]),
                        )
                    results.append({"item_id": item["item_id"], "status": "error", "error": detail.get("message")})
                except Exception as e:
                    cursor.execute("ROLLBACK TO SAVEPOINT confirm_item")
                    results.append({"item_id": item["item_id"], "status": "error",
                                    "error": f"Could not create the invoice ({type(e).__name__})"})
            remaining = 0
            if body.item_ids is None:
                cursor.execute(
                    "SELECT count(*) FROM upload_batch_items WHERE batch_id = %s AND status = 'ready'",
                    (batch_id,),
                )
                remaining = cursor.fetchone()[0]
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    created = [r for r in results if r.get("invoice_id")]
    audit_details(entity_id=batch_id, invoice_ids=[r["invoice_id"] for r in created])
    return {"created": len(created), "failed": len(results) - len(created),
            "remaining_ready": remaining, "results": results}
