"""
Seed vendor master data, purchase orders and goods received notes (raw SQL).

Runs automatically from init_db.py. It can also be run on its own:
    python sample_data/seed_procurement.py

Idempotent: vendors are upserted by name; POs and GRNs are only inserted
when the purchase_orders table is empty.
"""
import sys
from decimal import Decimal
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.database import get_connection_db  # noqa: E402
from app.services.procurement import hash_bank_account, money, refresh_po_status  # noqa: E402
from sample_data.procurement_data import PURCHASE_ORDERS, VENDORS  # noqa: E402


def seed_vendors(cursor) -> dict[str, int]:
    """Upsert vendor master data; returns {vendor_name: vendor_id}."""
    ids = {}
    for v in VENDORS:
        last4, digest = hash_bank_account(v["bank_account_number"])
        cursor.execute(
            """
            INSERT INTO vendors (
                vendor_name, contact_reference, tax_id, active,
                registered_address, email_domain, phone, payment_terms_days,
                bank_account_last4, bank_account_hash,
                verification_status, verified_at
            )
            VALUES (%s, %s, %s, TRUE, %s, %s, %s, %s, %s, %s, %s,
                    CASE WHEN %s = 'verified' THEN now() END)
            ON CONFLICT (vendor_name) DO UPDATE SET
                contact_reference   = EXCLUDED.contact_reference,
                tax_id              = EXCLUDED.tax_id,
                registered_address  = EXCLUDED.registered_address,
                email_domain        = EXCLUDED.email_domain,
                phone               = EXCLUDED.phone,
                payment_terms_days  = EXCLUDED.payment_terms_days,
                bank_account_last4  = EXCLUDED.bank_account_last4,
                bank_account_hash   = EXCLUDED.bank_account_hash,
                verification_status = EXCLUDED.verification_status,
                verified_at         = EXCLUDED.verified_at,
                updated_at          = now()
            -- only fill vendors that have no master data yet, so re-running
            -- the seed never overwrites details edited in the app
            WHERE vendors.bank_account_hash IS NULL
            RETURNING vendor_id
            """,
            (
                v["vendor_name"], v["contact_reference"], v["tax_id"],
                v["registered_address"], v["email_domain"], v["phone"], v["payment_terms_days"],
                last4, digest, v["verification_status"], v["verification_status"],
            ),
        )
        row = cursor.fetchone()
        if row is None:  # already had master data
            cursor.execute("SELECT vendor_id FROM vendors WHERE vendor_name = %s", (v["vendor_name"],))
            row = cursor.fetchone()
        ids[v["vendor_name"]] = row[0]
    return ids


def seed_purchase_orders(cursor, vendor_ids: dict[str, int]) -> int:
    cursor.execute("SELECT COUNT(*) FROM purchase_orders")
    if cursor.fetchone()[0]:
        return 0

    for po in PURCHASE_ORDERS:
        lines = [
            (n, name, Decimal(qty), money(price), money(Decimal(qty) * Decimal(price)))
            for n, (name, qty, price) in enumerate(po["items"], start=1)
        ]
        subtotal = money(sum(line[4] for line in lines))
        tax = money(po["tax"])
        cursor.execute(
            """
            INSERT INTO purchase_orders (
                po_number, vendor_id, order_date, expected_delivery_date, currency,
                subtotal, tax_amount, total_amount, notes, created_by_role
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'seed')
            RETURNING po_id
            """,
            (po["po_number"], vendor_ids[po["vendor"]], po["order_date"], po["expected"],
             po["currency"], subtotal, tax, subtotal + tax, "Fictional demo purchase order"),
        )
        po_id = cursor.fetchone()[0]

        item_ids = {}
        for line_no, name, qty, price, total in lines:
            cursor.execute(
                """
                INSERT INTO purchase_order_items (po_id, line_no, item_name, quantity, unit_price, line_total)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING po_item_id
                """,
                (po_id, line_no, name, qty, price, total),
            )
            item_ids[line_no] = cursor.fetchone()[0]

        for grn in po["grns"]:
            cursor.execute(
                """
                INSERT INTO goods_received_notes (grn_number, po_id, received_date, received_by, created_by_role)
                VALUES (%s, %s, %s, %s, 'seed')
                RETURNING grn_id
                """,
                (grn["number"], po_id, grn["date"], grn["by"]),
            )
            grn_id = cursor.fetchone()[0]
            for line_no, received, rejected in grn["lines"]:
                cursor.execute(
                    """
                    INSERT INTO grn_items (grn_id, po_item_id, quantity_received, quantity_rejected)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (grn_id, item_ids[line_no], received, rejected),
                )
        refresh_po_status(cursor, po_id)

        if po.get("link_invoice_number"):
            cursor.execute(
                """
                UPDATE invoices
                SET po_id = %s, po_reference = %s
                WHERE invoice_number = %s AND vendor_id = %s AND po_id IS NULL
                """,
                (po_id, po["po_number"], po["link_invoice_number"], vendor_ids[po["vendor"]]),
            )
    return len(PURCHASE_ORDERS)


def seed_procurement(conn=None, verbose: bool = True) -> None:
    own_conn = conn is None
    conn = conn or get_connection_db()
    try:
        with conn.cursor() as cursor:
            vendor_ids = seed_vendors(cursor)
            po_count = seed_purchase_orders(cursor, vendor_ids)
        conn.commit()
        if verbose:
            print(f"  vendor master data    {len(vendor_ids)} vendors ready")
            print(f"  purchase orders       {po_count} inserted" if po_count
                  else "  purchase orders       already present, skipped")
    except Exception:
        conn.rollback()
        raise
    finally:
        if own_conn:
            conn.close()


if __name__ == "__main__":
    seed_procurement()
