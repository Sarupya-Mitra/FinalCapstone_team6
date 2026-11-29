"""
Goods received notes (GRNs): what was physically delivered against a PO.

A GRN is immutable once recorded (corrections are made with a new GRN,
e.g. recording rejected quantities), which keeps the three-way match
evidence auditable.
"""
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from psycopg2.errors import UniqueViolation

from app.db.database import fetch_all_dicts, fetch_one_dict, get_connection_db
from app.routers.auth import get_current_user, require_role
from app.schemas.purchase_order import GRNCreate, GRNDetail, GRNListItem
from app.services.procurement import refresh_po_status
from app.services.audit import audit_details

router = APIRouter(prefix="/grns", tags=["Goods Received Notes"])

RECEIVABLE_PO_STATUSES = ("open", "partially_received")


def _load_grn(cursor, grn_id: int) -> dict:
    cursor.execute(
        """
        SELECT g.grn_id, g.grn_number, g.po_id, po.po_number, po.vendor_id, v.vendor_name,
               g.received_date, g.received_by, g.notes, g.created_at
        FROM goods_received_notes g
        JOIN purchase_orders po ON po.po_id = g.po_id
        JOIN vendors v ON v.vendor_id = po.vendor_id
        WHERE g.grn_id = %s
        """,
        (grn_id,),
    )
    grn = fetch_one_dict(cursor)
    if grn is None:
        raise HTTPException(status_code=404, detail="Goods received note not found")

    cursor.execute(
        """
        SELECT gi.grn_item_id, gi.po_item_id, poi.line_no, poi.item_name,
               poi.quantity AS quantity_ordered,
               gi.quantity_received, gi.quantity_rejected
        FROM grn_items gi
        JOIN purchase_order_items poi ON poi.po_item_id = gi.po_item_id
        WHERE gi.grn_id = %s
        ORDER BY poi.line_no
        """,
        (grn_id,),
    )
    grn["items"] = fetch_all_dicts(cursor)
    return grn


@router.get("/", response_model=list[GRNListItem])
def list_grns(po_id: int | None = None, current_user: dict = Depends(get_current_user)):
    where, params = "", []
    if po_id is not None:
        where, params = "WHERE g.po_id = %s", [po_id]

    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT g.grn_id, g.grn_number, g.po_id, po.po_number, v.vendor_name,
                       g.received_date, g.received_by, g.created_at,
                       (SELECT COUNT(*) FROM grn_items gi WHERE gi.grn_id = g.grn_id) AS item_count
                FROM goods_received_notes g
                JOIN purchase_orders po ON po.po_id = g.po_id
                JOIN vendors v ON v.vendor_id = po.vendor_id
                {where}
                ORDER BY g.received_date DESC, g.grn_id DESC
                """,
                params,
            )
            return fetch_all_dicts(cursor)
    finally:
        conn.close()


@router.get("/{grn_id}", response_model=GRNDetail)
def get_grn(grn_id: int, current_user: dict = Depends(get_current_user)):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            return _load_grn(cursor, grn_id)
    finally:
        conn.close()


@router.post("/", response_model=GRNDetail, status_code=201)
def create_grn(grn: GRNCreate, current_user: dict = Depends(require_role("clerk"))):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            # Lock the PO so two GRNs cannot over-receive it concurrently
            cursor.execute(
                "SELECT status, order_date FROM purchase_orders WHERE po_id = %s FOR UPDATE",
                (grn.po_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Purchase order not found")
            po_status, order_date = row
            if po_status not in RECEIVABLE_PO_STATUSES:
                raise HTTPException(
                    status_code=400,
                    detail=f"Goods cannot be received against a '{po_status}' purchase order",
                )
            if grn.received_date < order_date:
                raise HTTPException(
                    status_code=400, detail="received_date cannot be before the PO order date"
                )

            cursor.execute(
                """
                SELECT po_item_id, line_no, quantity_ordered, quantity_accepted
                FROM po_item_receipts
                WHERE po_id = %s
                """,
                (grn.po_id,),
            )
            po_lines = {r[0]: r for r in cursor.fetchall()}

            for item in grn.items:
                line = po_lines.get(item.po_item_id)
                if line is None:
                    raise HTTPException(
                        status_code=400,
                        detail=f"PO line {item.po_item_id} does not belong to this purchase order",
                    )
                _, line_no, ordered, accepted = line
                new_accepted = Decimal(accepted) + item.quantity_received - item.quantity_rejected
                if new_accepted > Decimal(ordered):
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"Line {line_no}: accepting {item.quantity_received - item.quantity_rejected} "
                            f"would exceed the ordered quantity ({ordered}; already accepted {accepted})"
                        ),
                    )

            cursor.execute(
                """
                INSERT INTO goods_received_notes
                    (grn_number, po_id, received_date, received_by, notes,
                     created_by_role, created_by_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING grn_id
                """,
                (grn.grn_number, grn.po_id, grn.received_date, grn.received_by, grn.notes,
                 current_user["role"], current_user["id"]),
            )
            grn_id = cursor.fetchone()[0]
            audit_details(entity_id=grn_id, grn_number=grn.grn_number, po_id=grn.po_id)
            for item in grn.items:
                cursor.execute(
                    """
                    INSERT INTO grn_items (grn_id, po_item_id, quantity_received, quantity_rejected)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (grn_id, item.po_item_id, item.quantity_received, item.quantity_rejected),
                )
            refresh_po_status(cursor, grn.po_id)
            result = _load_grn(cursor, grn_id)
        conn.commit()
        return result
    except UniqueViolation:
        conn.rollback()
        raise HTTPException(status_code=409, detail="A GRN with this number already exists")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
