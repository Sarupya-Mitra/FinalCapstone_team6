
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from urllib.parse import quote

from app.services.pdf_storage import load_original

from app.services.adjustments import load_adjustments
from app.db.database import fetch_one_dict, get_connection_db
from app.services.audit import audit_details
from app.services.settings_store import get_setting
from agent.graph import invoice_agent_trace
from app.routers.auth import require_role
from app.services.pdf_storage import load_invoice_pdf_for_viewing, inline_pdf_response
from app.schemas.approval import (
    ApprovalDecisionSubmit,
    ApprovalResponse
)


router = APIRouter(
    prefix="/approvals",
    tags=["Approvals"]
)


# =========================================================
# 1. GET ALL PENDING INVOICES
# =========================================================

# Escalated invoices need a justification at least this long
MIN_ESCALATION_NOTE = 30  # default; admins can change min_escalation_note


def load_escalation(cursor, invoice_id: int) -> dict | None:
    """The open escalation of an invoice, or its latest resolved one."""
    cursor.execute(
        """
        SELECT escalation_id, raised_by, reason, status, created_at,
               resolved_by_approver, resolved_at, resolution, resolution_note
        FROM escalations
        WHERE invoice_id = %s
        ORDER BY (status = 'open') DESC, created_at DESC
        LIMIT 1
        """,
        (invoice_id,)
    )
    return fetch_one_dict(cursor)


@router.get("/{invoice_id}/agent-trace")
def get_agent_trace(
    invoice_id: int,
    current_user: dict = Depends(require_role("approver"))
):
    """Every step the review graph took for this invoice (controls, LLM calls, lookups)."""
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            trace = invoice_agent_trace(cursor, invoice_id)
            if trace is None:
                raise HTTPException(status_code=404, detail="No agent run recorded for this invoice")
            return trace
    finally:
        conn.close()


@router.get("/")
def get_pending_invoices(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(require_role("approver"))
):

    conn = get_connection_db()

    try:
        with conn.cursor() as cursor:

            cursor.execute(
                """
                SELECT
                    invoice_id,
                    vendor_id,
                    invoice_number,
                    invoice_date,
                    due_date,
                    currency,
                    subtotal,
                    tax_amount,
                    total_amount,
                    original_filename,
                    file_size_bytes,
                    status,
                    is_verified,
                    uploaded_by_clerk_id,
                    (SELECT c.c_name FROM clerks c
                      WHERE c.c_id = invoices.uploaded_by_clerk_id) AS uploaded_by_name,
                    clerk_note,
                    created_at,
                    updated_at,
                    risk_score,
                    risk_level,
                    review_tier,
                    po_id,
                    po_reference,
                    (SELECT p.po_number FROM purchase_orders p
                      WHERE p.po_id = invoices.po_id) AS po_number
                FROM invoices
                WHERE status = 'pending_approval'
                
                -- Riskiest first; unscored (older) invoices last, oldest first
                ORDER BY risk_score DESC NULLS LAST, created_at ASC
                LIMIT %s OFFSET %s
                """,
                (limit, offset)
            )

            rows = cursor.fetchall()

            columns = [
                description[0]
                for description in cursor.description
            ]

            invoices = [
                dict(zip(columns, row))
                for row in rows
            ]

            return invoices

    finally:
        conn.close()


# =========================================================
# 2. GET COMPLETE INVOICE DETAILS
# =========================================================

@router.get("/{invoice_id}")
def get_invoice_for_approval(
    invoice_id: int,
    current_user: dict = Depends(require_role("approver"))
):

    conn = get_connection_db()

    try:
        with conn.cursor() as cursor:

            # -----------------------------------------
            # STEP 1: Fetch invoice details
            # -----------------------------------------

            cursor.execute(
                """
                SELECT
                    invoice_id,
                    vendor_id,
                    invoice_number,
                    invoice_date,
                    due_date,
                    currency,
                    subtotal,
                    tax_amount,
                    total_amount,
                    original_filename,
                    file_size_bytes,
                    status,
                    is_verified,
                    duplicate_of_invoice_id,
                    uploaded_by_clerk_id,
                    (SELECT c.c_name FROM clerks c
                      WHERE c.c_id = invoices.uploaded_by_clerk_id) AS uploaded_by_name,
                    clerk_note,
                    created_at,
                    updated_at,
                    risk_score,
                    risk_level,
                    review_tier,
                    po_id,
                    po_reference,
                    (SELECT p.po_number FROM purchase_orders p
                      WHERE p.po_id = invoices.po_id) AS po_number
                FROM invoices
                WHERE invoice_id = %s
                AND status = 'pending_approval'
                """,
                (invoice_id,)
            )

            invoice_row = cursor.fetchone()

            if invoice_row is None:
                raise HTTPException(
                    status_code=404,
                    detail="Pending invoice not found"
                )

            invoice_columns = [
                description[0]
                for description in cursor.description
            ]

            invoice = dict(
                zip(invoice_columns, invoice_row)
            )

            # -----------------------------------------
            # STEP 2: Fetch invoice line items
            # -----------------------------------------

            cursor.execute(
                """
                SELECT
                    item_id,
                    invoice_id,
                    line_no,
                    item_name,
                    quantity,
                    unit_price,
                    line_total,
                    source
                FROM invoice_items
                WHERE invoice_id = %s
                ORDER BY line_no ASC
                """,
                (invoice_id,)
            )

            item_rows = cursor.fetchall()

            item_columns = [
                description[0]
                for description in cursor.description
            ]

            items = [
                dict(zip(item_columns, row))
                for row in item_rows
            ]

            # -----------------------------------------
            # STEP 3: Fetch invoice checks
            # -----------------------------------------

            cursor.execute(
                """
                SELECT
                    check_id,
                    check_type,
                    result,
                    details,
                    evidence,
                    source,
                    checked_at
                FROM invoice_checks
                WHERE invoice_id = %s
                ORDER BY checked_at DESC
                """,
                (invoice_id,)
            )

            check_rows = cursor.fetchall()

            check_columns = [
                description[0]
                for description in cursor.description
            ]

            checks = [
                dict(zip(check_columns, row))
                for row in check_rows
            ]

            # -----------------------------------------
            # STEP 4: Latest risk assessment
            # -----------------------------------------

            cursor.execute(
                """
                SELECT score, level, review_tier, factors, summary,
                       rules_version, created_at, briefing, briefing_source,
                       investigations, agent_run_id
                FROM risk_assessments
                WHERE invoice_id = %s
                ORDER BY created_at DESC, assessment_id DESC
                LIMIT 1
                """,
                (invoice_id,)
            )

            risk = fetch_one_dict(cursor)

            # -----------------------------------------
            # STEP 5: Escalation (open or latest)
            # -----------------------------------------

            escalation = load_escalation(cursor, invoice_id)

            return {
                "invoice": invoice,
                "items": items,
                "adjustments": load_adjustments(cursor, invoice_id),
                "checks": checks,
                "risk": risk,
                "escalation": escalation
            }

    finally:
        conn.close()


# =========================================================
# 3. GET INVOICE CHECKS
# =========================================================

@router.get("/{invoice_id}/checks")
def get_invoice_checks(
    invoice_id: int,
    current_user: dict = Depends(require_role("approver"))
):

    conn = get_connection_db()

    try:
        with conn.cursor() as cursor:

            # -----------------------------------------
            # STEP 1: Verify invoice exists and is
            # pending approval
            # -----------------------------------------

            cursor.execute(
                """
                SELECT invoice_id
                FROM invoices
                WHERE invoice_id = %s
                AND status = 'pending_approval'
                """,
                (invoice_id,)
            )

            if cursor.fetchone() is None:
                raise HTTPException(
                    status_code=404,
                    detail="Pending invoice not found"
                )

            # -----------------------------------------
            # STEP 2: Fetch all validation results
            # -----------------------------------------

            cursor.execute(
                """
                SELECT
                    check_id,
                    invoice_id,
                    check_type,
                    result,
                    details,
                    evidence,
                    source,
                    checked_at
                FROM invoice_checks
                WHERE invoice_id = %s
                ORDER BY checked_at DESC
                """,
                (invoice_id,)
            )

            rows = cursor.fetchall()

            columns = [
                description[0]
                for description in cursor.description
            ]

            checks = [
                dict(zip(columns, row))
                for row in rows
            ]

            return {
                "invoice_id": invoice_id,
                "total_checks": len(checks),
                "checks": checks
            }

    finally:
        conn.close()


# =========================================================
# 4. GET INVOICE HISTORY
# =========================================================

@router.get("/{invoice_id}/history")
def get_invoice_history(
    invoice_id: int,
    current_user: dict = Depends(require_role("approver"))
):

    conn = get_connection_db()

    try:
        with conn.cursor() as cursor:

            # -----------------------------------------
            # STEP 1: Verify invoice exists
            # -----------------------------------------

            cursor.execute(
                """
                SELECT invoice_id
                FROM invoices
                WHERE invoice_id = %s
                AND status = 'pending_approval'
                """,
                (invoice_id,)
            )

            if cursor.fetchone() is None:
                raise HTTPException(
                    status_code=404,
                    detail="Pending invoice not found"
                )

            # -----------------------------------------
            # STEP 2: Fetch clerk corrections
            # -----------------------------------------

            cursor.execute(
                """
                SELECT
                    correction_id,
                    field_name,
                    old_value,
                    new_value,
                    clerk_id,
                    (SELECT c.c_name FROM clerks c
                      WHERE c.c_id = invoice_corrections.clerk_id) AS clerk_name,
                    corrected_at
                FROM invoice_corrections
                WHERE invoice_id = %s
                ORDER BY corrected_at ASC
                """,
                (invoice_id,)
            )

            correction_rows = cursor.fetchall()

            correction_columns = [
                description[0]
                for description in cursor.description
            ]

            corrections = [
                dict(zip(correction_columns, row))
                for row in correction_rows
            ]

            # -----------------------------------------
            # STEP 3: Fetch extraction history
            # -----------------------------------------

            cursor.execute(
                """
                SELECT
                    run_id,
                    extracted_json,
                    ai_summary,
                    provider,
                    model_name,
                    status,
                    error_message,
                    duration_ms,
                    created_at
                FROM extraction_runs
                WHERE invoice_id = %s
                ORDER BY created_at ASC
                """,
                (invoice_id,)
            )

            extraction_rows = cursor.fetchall()

            extraction_columns = [
                description[0]
                for description in cursor.description
            ]

            extractions = [
                dict(zip(extraction_columns, row))
                for row in extraction_rows
            ]

            return {
                "invoice_id": invoice_id,
                "corrections": corrections,
                "extractions": extractions
            }

    finally:
        conn.close()

@router.post(
    "/{invoice_id}/decision",
    response_model=ApprovalResponse
)
def decide_invoice(
    invoice_id: int,
    request: ApprovalDecisionSubmit,
    current_user: dict = Depends(require_role("approver"))
):

    conn = get_connection_db()

    try:
        with conn.cursor() as cursor:

            # -----------------------------------------
            # STEP 1: Get authenticated approver ID
            # -----------------------------------------

            approver_id = current_user["id"]

            # -----------------------------------------
            # STEP 2: Fetch and lock invoice
            # -----------------------------------------

            cursor.execute(
                """
                SELECT
                    invoice_id,
                    status,
                    duplicate_of_invoice_id
                FROM invoices
                WHERE invoice_id = %s
                FOR UPDATE
                """,
                (invoice_id,)
            )

            invoice = cursor.fetchone()

            if invoice is None:
                raise HTTPException(
                    status_code=404,
                    detail="Invoice not found"
                )

            _, status, duplicate_of = invoice

            # -----------------------------------------
            # STEP 3: Validate invoice status
            # -----------------------------------------

            if status != "pending_approval":
                raise HTTPException(
                    status_code=409,
                    detail=f"Invoice cannot be decided. Current status: {status}"
                )

            # if duplicate_of is not None:
            #     raise HTTPException(
            #         status_code=409,
            #         detail="Duplicate invoices cannot be approved or rejected"
            #     )
            decision = request.decision

            # Duplicate invoices cannot be approved.
            # However, approvers are allowed to reject them.

            if duplicate_of is not None and decision == "approved":
                raise HTTPException(
                    status_code=409,
                    detail="Duplicate invoices cannot be approved. Please reject this invoice."
                )

            # -----------------------------------------
            # STEP 4: Validate note
            # -----------------------------------------

            note = request.note.strip()

            if not note:
                raise HTTPException(
                    status_code=422,
                    detail="Approval note cannot be empty"
                )

            decision = request.decision

            # -----------------------------------------
            # STEP 4b: Escalated review needs a real
            # justification (AP-POL 4.2)
            # -----------------------------------------

            cursor.execute(
                """
                SELECT escalation_id
                FROM escalations
                WHERE invoice_id = %s AND status = 'open'
                FOR UPDATE
                """,
                (invoice_id,)
            )

            open_escalation = cursor.fetchone()

            min_note = get_setting("min_escalation_note")
            if open_escalation and len(note) < min_note:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "This invoice is under escalated review. Explain in at least "
                        f"{min_note} characters how you checked each failed control."
                    )
                )

            audit_details(decision=decision, escalated=bool(open_escalation))

            # -----------------------------------------
            # STEP 5: Insert approval record
            # -----------------------------------------

            cursor.execute(
                """
                INSERT INTO invoice_approvals (
                    invoice_id,
                    approver_id,
                    decision,
                    note
                )
                VALUES (%s, %s, %s, %s)
                RETURNING
                    approval_id,
                    invoice_id,
                    approver_id,
                    decision,
                    note,
                    decided_at
                """,
                (
                    invoice_id,
                    approver_id,
                    decision,
                    note
                )
            )

            approval_row = cursor.fetchone()

            # -----------------------------------------
            # STEP 6: Update invoice status
            # -----------------------------------------

            cursor.execute(
                """
                UPDATE invoices
                SET
                    status = %s,
                    updated_at = NOW()
                WHERE invoice_id = %s
                """,
                (
                    decision,
                    invoice_id
                )
            )

            # Resolve the escalation with the decision
            if open_escalation:
                cursor.execute(
                    """
                    UPDATE escalations
                    SET status = 'resolved',
                        resolved_by_approver = %s,
                        resolved_at = NOW(),
                        resolution = %s,
                        resolution_note = %s
                    WHERE escalation_id = %s
                    """,
                    (approver_id, decision, note, open_escalation[0])
                )

            # -----------------------------------------
            # STEP 7: Commit transaction
            # -----------------------------------------

            conn.commit()

            # -----------------------------------------
            # STEP 8: Return approval response
            # -----------------------------------------

            return ApprovalResponse(
                approval_id=approval_row[0],
                invoice_id=approval_row[1],
                approver_id=approval_row[2],
                decision=approval_row[3],
                note=approval_row[4],
                decided_at=approval_row[5]
            )

    except HTTPException:
        conn.rollback()
        raise

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()

def load_original_pdf(cursor, invoice_id: int) -> tuple[bytes, str, str] | None:
    """(bytes, filename, mime_type) of the file exactly as the clerk uploaded it."""
    original = load_original(cursor, invoice_id)
    if original is None:
        return None
    cursor.execute("SELECT original_filename FROM invoices WHERE invoice_id = %s", (invoice_id,))
    row = cursor.fetchone()
    filename = (row[0] if row else None) or f"invoice-{invoice_id}"
    return original[0], filename, original[1]

from fastapi.responses import Response

@router.get("/{invoice_id}/original")
def download_original_invoice(
    invoice_id: int,
    current_user: dict = Depends(require_role("approver"))
):
    conn = get_connection_db()

    try:
        with conn.cursor() as cursor:
            result = load_original_pdf(cursor, invoice_id)

        if result is None:
            raise HTTPException(
                status_code=404,
                detail="Original invoice PDF not found"
            )

        data, filename, mime_type = result
        safe_ascii = "".join(c for c in filename if c.isascii() and c.isprintable() and c not in '"\\') or "invoice"

        return Response(
            content=data,
            media_type=mime_type,
            headers={
                "Content-Disposition":
                    f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{quote(filename)}",
                "Cache-Control": "private, no-store",
            }
        )

    finally:
        conn.close()

@router.get("/{invoice_id}/pdf")
def view_invoice_pdf(
    invoice_id: int,
    current_user: dict = Depends(require_role("approver"))
):
    """Show the invoice PDF inline for invoices that have reached the approval stage."""
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT 1 FROM invoices
                WHERE invoice_id = %s
                AND status IN ('pending_approval', 'approved', 'rejected')
                """,
                (invoice_id,),
            )
            if cursor.fetchone() is None:
                raise HTTPException(status_code=404, detail="Invoice not found")
            result = load_invoice_pdf_for_viewing(cursor, invoice_id)
    finally:
        conn.close()

    if result is None:
        raise HTTPException(status_code=404, detail="Invoice PDF not found")
    return inline_pdf_response(*result)
