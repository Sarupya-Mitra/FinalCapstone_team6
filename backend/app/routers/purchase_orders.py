"""
Purchase orders.

Everyone signed in can read POs (approvers and auditors need them as
evidence). Clerks create and maintain them until the admin portal
(Phase 6) takes over procurement administration.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg2.errors import UniqueViolation

from app.db.database import fetch_all_dicts, fetch_one_dict, get_connection_db
from app.routers.auth import get_current_user, require_role
from app.schemas.purchase_order import POCreate, PODetail, POStatus, POSummary, POUpdate
from app.services.procurement import compute_po_lines, money
from app.services.audit import audit_details

router = APIRouter(prefix="/purchase-orders", tags=["Purchase Orders"])

_SUMMARY_SELECT = """
    SELECT
        po.po_id, po.po_number, po.vendor_id, v.vendor_name,
        po.order_date, po.expected_delivery_date, po.currency,
        po.subtotal, po.tax_amount, po.total_amount, po.status,
        po.notes, po.created_at, po.updated_at, po.cost_center_id,
        (SELECT cc.code FROM cost_centers cc WHERE cc.cost_center_id = po.cost_center_id) AS cost_center_code,
        (SELECT COUNT(*) FROM purchase_order_items i WHERE i.po_id = po.po_id)  AS item_count,
        (SELECT COUNT(*) FROM goods_received_notes g WHERE g.po_id = po.po_id)  AS grn_count,
        (SELECT COUNT(*) FROM invoices inv WHERE inv.po_id = po.po_id)          AS invoice_count
    FROM purchase_orders po
    JOIN vendors v ON v.vendor_id = po.vendor_id
"""


def _load_po(cursor, po_id: int) -> dict:
    cursor.execute(_SUMMARY_SELECT + " WHERE po.po_id = %s", (po_id,))
    po = fetch_one_dict(cursor)
    if po is None:
        raise HTTPException(status_code=404, detail="Purchase order not found")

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
    po["items"] = fetch_all_dicts(cursor)

    cursor.execute(
        """
        SELECT grn_id, grn_number, received_date, received_by
        FROM goods_received_notes
        WHERE po_id = %s
        ORDER BY received_date, grn_id
        """,
        (po_id,),
    )
    po["grns"] = fetch_all_dicts(cursor)

    cursor.execute(
        """
        SELECT invoice_id, invoice_number, total_amount, status
        FROM invoices
        WHERE po_id = %s
        ORDER BY invoice_id
        """,
        (po_id,),
    )
    po["invoices"] = fetch_all_dicts(cursor)
    return po


def _check_vendor(cursor, vendor_id: int) -> None:
    cursor.execute(
        "SELECT active, verification_status FROM vendors WHERE vendor_id = %s",
        (vendor_id,),
    )
    row = cursor.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Vendor not found")
    active, verification_status = row
    if not active:
        raise HTTPException(status_code=400, detail="Vendor is inactive")
    if verification_status == "suspended":
        raise HTTPException(status_code=400, detail="Vendor is suspended")


def _insert_items(cursor, po_id: int, lines: list[dict]) -> None:
    for line in lines:
        cursor.execute(
            """
            INSERT INTO purchase_order_items
                (po_id, line_no, item_name, quantity, unit_price, line_total)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (po_id, line["line_no"], line["item_name"], line["quantity"],
             line["unit_price"], line["line_total"]),
        )


@router.get("/", response_model=list[POSummary])
def list_purchase_orders(
    vendor_id: int | None = None,
    status: POStatus | None = None,
    q: str | None = Query(default=None, max_length=50, description="PO number contains"),
    current_user: dict = Depends(get_current_user),
):
    conditions, params = [], []
    if vendor_id is not None:
        conditions.append("po.vendor_id = %s")
        params.append(vendor_id)
    if status is not None:
        conditions.append("po.status = %s")
        params.append(status)
    if q:
        conditions.append("po.po_number ILIKE %s")
        params.append(f"%{q.strip()}%")
    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""

    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                _SUMMARY_SELECT + where + " ORDER BY po.order_date DESC, po.po_id DESC",
                params,
            )
            return fetch_all_dicts(cursor)
    finally:
        conn.close()


@router.get("/{po_id}", response_model=PODetail)
def get_purchase_order(po_id: int, current_user: dict = Depends(get_current_user)):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            return _load_po(cursor, po_id)
    finally:
        conn.close()


@router.post("/", response_model=PODetail, status_code=201)
def create_purchase_order(
    po: POCreate, current_user: dict = Depends(require_role("clerk"))
):
    lines, subtotal = compute_po_lines(po.items)
    tax_amount = money(po.tax_amount)

    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            _check_vendor(cursor, po.vendor_id)
            cursor.execute(
                """
                INSERT INTO purchase_orders (
                    po_number, vendor_id, order_date, expected_delivery_date,
                    currency, subtotal, tax_amount, total_amount, notes,
                    created_by_role, created_by_id, cost_center_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING po_id
                """,
                (
                    po.po_number, po.vendor_id, po.order_date, po.expected_delivery_date,
                    po.currency, subtotal, tax_amount, subtotal + tax_amount, po.notes,
                    current_user["role"], current_user["id"], po.cost_center_id,
                ),
            )
            po_id = cursor.fetchone()[0]
            _insert_items(cursor, po_id, lines)
            result = _load_po(cursor, po_id)
        conn.commit()
        audit_details(entity_id=po_id, po_number=po.po_number, total=str(subtotal + tax_amount))
        return result
    except UniqueViolation:
        conn.rollback()
        raise HTTPException(status_code=409, detail="A purchase order with this number already exists")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.put("/{po_id}", response_model=PODetail)
def update_purchase_order(
    po_id: int, po: POUpdate, current_user: dict = Depends(require_role("clerk"))
):
    """Replace an open PO. Not allowed once goods have been received."""
    lines, subtotal = compute_po_lines(po.items)
    tax_amount = money(po.tax_amount)

    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT status, vendor_id,
                       (SELECT COUNT(*) FROM goods_received_notes g WHERE g.po_id = po.po_id),
                       (SELECT COUNT(*) FROM invoices i WHERE i.po_id = po.po_id)
                FROM purchase_orders po
                WHERE po_id = %s
                FOR UPDATE
                """,
                (po_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Purchase order not found")
            status, vendor_id, grn_count, invoice_count = row
            if status != "open" or grn_count:
                raise HTTPException(
                    status_code=400,
                    detail="Only open purchase orders without goods receipts can be edited",
                )
            if po.vendor_id != vendor_id and invoice_count:
                raise HTTPException(
                    status_code=400,
                    detail="Vendor cannot change while invoices are linked to this purchase order",
                )
            _check_vendor(cursor, po.vendor_id)

            cursor.execute(
                """
                UPDATE purchase_orders
                SET po_number = %s, vendor_id = %s, order_date = %s,
                    expected_delivery_date = %s, currency = %s, subtotal = %s,
                    tax_amount = %s, total_amount = %s, notes = %s, cost_center_id = %s,
                    updated_at = now()
                WHERE po_id = %s
                """,
                (
                    po.po_number, po.vendor_id, po.order_date, po.expected_delivery_date,
                    po.currency, subtotal, tax_amount, subtotal + tax_amount, po.notes,
                    po.cost_center_id, po_id,
                ),
            )
            cursor.execute("DELETE FROM purchase_order_items WHERE po_id = %s", (po_id,))
            _insert_items(cursor, po_id, lines)
            result = _load_po(cursor, po_id)
        conn.commit()
        return result
    except UniqueViolation:
        conn.rollback()
        raise HTTPException(status_code=409, detail="A purchase order with this number already exists")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _set_status(po_id: int, new_status: str, allowed_from: tuple, extra_check=None) -> dict:
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT status,
                       (SELECT COUNT(*) FROM goods_received_notes g WHERE g.po_id = po.po_id),
                       (SELECT COUNT(*) FROM invoices i
                         WHERE i.po_id = po.po_id AND i.status <> 'rejected')
                FROM purchase_orders po
                WHERE po_id = %s
                FOR UPDATE
                """,
                (po_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Purchase order not found")
            status, grn_count, open_invoice_count = row
            if status not in allowed_from:
                raise HTTPException(
                    status_code=400,
                    detail=f"A purchase order with status '{status}' cannot be set to '{new_status}'",
                )
            if extra_check:
                extra_check(grn_count, open_invoice_count)
            cursor.execute(
                "UPDATE purchase_orders SET status = %s, updated_at = now() WHERE po_id = %s",
                (new_status, po_id),
            )
            result = _load_po(cursor, po_id)
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.post("/{po_id}/cancel", response_model=PODetail)
def cancel_purchase_order(po_id: int, current_user: dict = Depends(require_role("clerk"))):
    """Cancel a PO that has no goods receipts and no active invoices."""

    def no_activity(grn_count, open_invoice_count):
        if grn_count or open_invoice_count:
            raise HTTPException(
                status_code=400,
                detail="Cannot cancel a purchase order with goods receipts or active invoices",
            )

    return _set_status(po_id, "cancelled", ("open",), no_activity)


@router.post("/{po_id}/close", response_model=PODetail)
def close_purchase_order(po_id: int, current_user: dict = Depends(require_role("clerk"))):
    """Close a PO: no further goods receipts are expected against it."""
    return _set_status(po_id, "closed", ("open", "partially_received", "received"))
