"""
Seed the admin portal: an admin login, departments, cost centers, FY budgets,
and cost centers on the demo purchase orders and their invoices (raw SQL).

Runs from init_db.py, or on its own:
    python sample_data/seed_admin.py

Idempotent: rows are inserted once (by email / code / PO number) and never
overwrite values edited in the portal.
"""
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.security import hash_password  # noqa: E402
from app.db.database import get_connection_db  # noqa: E402

SEED_PASSWORD = os.getenv("SEED_USER_PASSWORD", "Password@123")
ADMIN = ("Asha Kapoor", "admin@example.com")

DEPARTMENTS = [
    ("FIN", "Finance", "Rahul Mehta"),
    ("IT", "Information Technology", "Kiran Rao"),
    ("ADM", "Administration & Facilities", "Neha Joshi"),
    ("OPS", "Operations & Logistics", "Arjun Das"),
]
# (code, name, department code, FY2026 INR budget)
COST_CENTERS = [
    ("FIN-AP", "Accounts Payable", "FIN", 300000),
    ("IT-HW", "IT Hardware", "IT", 150000),
    ("IT-CLOUD", "Cloud & Software", "IT", 120000),
    ("ADM-OFF", "Office Supplies", "ADM", 60000),
    ("ADM-FAC", "Facilities & Furniture", "ADM", 80000),
    ("ADM-EVT", "Catering & Events", "ADM", 40000),
    ("OPS-LOG", "Freight & Courier", "OPS", 50000),
]
EXTRA_BUDGETS = [("ADM-OFF", "USD", 2000)]  # Acme PO-7781 is billed in USD
# Cost center of each demo PO (its invoices inherit it)
PO_COST_CENTERS = {
    "PO-7781": "ADM-OFF", "PO-2026-0101": "IT-HW", "PO-2026-0102": "ADM-OFF",
    "PO-2026-0103": "OPS-LOG", "PO-2026-0104": "IT-HW", "PO-2026-0105": "ADM-FAC",
    "PO-2026-0108": "IT-CLOUD", "PO-2026-0109": "ADM-EVT", "PO-2026-0112": "OPS-LOG",
}
FISCAL_YEAR = 2026


def seed_admin(conn=None, verbose: bool = True) -> None:
    own_conn = conn is None
    conn = conn or get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO admins (adm_name, adm_email, adm_password)
                SELECT %s, %s, %s
                WHERE NOT EXISTS (SELECT 1 FROM app_users WHERE lower(email) = lower(%s))
                """,
                (ADMIN[0], ADMIN[1], hash_password(SEED_PASSWORD), ADMIN[1]),
            )
            for code, name, head in DEPARTMENTS:
                cursor.execute(
                    "INSERT INTO departments (code, name, head_name) VALUES (%s, %s, %s) ON CONFLICT (code) DO NOTHING",
                    (code, name, head),
                )
            for code, name, dept, amount in COST_CENTERS:
                cursor.execute(
                    """
                    INSERT INTO cost_centers (code, name, department_id)
                    SELECT %s, %s, department_id FROM departments WHERE code = %s
                    ON CONFLICT (code) DO NOTHING
                    """,
                    (code, name, dept),
                )
                cursor.execute(
                    """
                    INSERT INTO budgets (cost_center_id, fiscal_year, currency, amount)
                    SELECT cost_center_id, %s, 'INR', %s FROM cost_centers WHERE code = %s
                    ON CONFLICT (cost_center_id, fiscal_year, currency) DO NOTHING
                    """,
                    (FISCAL_YEAR, amount, code),
                )
            for code, currency, amount in EXTRA_BUDGETS:
                cursor.execute(
                    """
                    INSERT INTO budgets (cost_center_id, fiscal_year, currency, amount)
                    SELECT cost_center_id, %s, %s, %s FROM cost_centers WHERE code = %s
                    ON CONFLICT (cost_center_id, fiscal_year, currency) DO NOTHING
                    """,
                    (FISCAL_YEAR, currency, amount, code),
                )
            linked = 0
            for po_number, code in PO_COST_CENTERS.items():
                cursor.execute(
                    """
                    UPDATE purchase_orders po SET cost_center_id = cc.cost_center_id
                    FROM cost_centers cc
                    WHERE cc.code = %s AND po.po_number = %s AND po.cost_center_id IS NULL
                    """,
                    (code, po_number),
                )
                linked += cursor.rowcount
            # Invoices already linked to a PO inherit its cost center
            cursor.execute(
                """
                UPDATE invoices i SET cost_center_id = po.cost_center_id
                FROM purchase_orders po
                WHERE i.po_id = po.po_id AND i.cost_center_id IS NULL AND po.cost_center_id IS NOT NULL
                """
            )
            invoices = cursor.rowcount
        conn.commit()
        if verbose:
            print(f"  admin login           {ADMIN[1]}")
            print(f"  departments           {len(DEPARTMENTS)}, cost centers {len(COST_CENTERS)}, FY{FISCAL_YEAR} budgets")
            print(f"  cost centers linked   {linked} purchase orders, {invoices} invoices")
    except Exception:
        conn.rollback()
        raise
    finally:
        if own_conn:
            conn.close()


if __name__ == "__main__":
    seed_admin()
