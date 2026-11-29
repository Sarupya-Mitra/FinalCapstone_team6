"""
Admin portal API: users, organisation and budgets, payments, settings,
escalations and the audit log. Raw SQL throughout.

Admins run the portal. Auditors may READ the audit log, escalations,
budgets and payments (oversight), but change nothing.
"""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg2.errors import UniqueViolation

from agent.tools.budget import budget_position, fiscal_year
from app.core.security import hash_password
from app.db.database import fetch_all_dicts, fetch_one_dict, get_connection_db
from app.routers.auth import ROLE_TABLES, require_role, require_roles
from app.schemas.admin import (
    BudgetIn,
    CostCenterIn,
    DepartmentIn,
    PasswordReset,
    PaymentCreate,
    PaymentPaid,
    SettingUpdate,
    UserCreate,
    UserUpdate,
)
from app.services.audit import audit_details
from app.services.settings_store import SETTINGS, all_settings, get_setting, invalidate, save_setting

router = APIRouter(prefix="/admin", tags=["Admin"])

admin_only = require_role("admin")
oversight = require_roles("admin", "auditor")


def _run(fn, *, commit=True):
    """Open a connection, run fn(cursor) in one transaction."""
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            result = fn(cursor)
        if commit:
            conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ==================================================================
# Users
# ==================================================================
@router.get("/users")
def list_users(role: str | None = None, current_user: dict = Depends(admin_only)):
    def q(cursor):
        if role:
            cursor.execute("SELECT * FROM app_users WHERE role = %s ORDER BY role, name", (role,))
        else:
            cursor.execute("SELECT * FROM app_users ORDER BY role, name")
        return fetch_all_dicts(cursor)
    return _run(q, commit=False)


@router.post("/users", status_code=201)
def create_user(body: UserCreate, current_user: dict = Depends(admin_only)):
    t = ROLE_TABLES[body.role]

    def q(cursor):
        # Emails are unique across ALL roles (login searches every table)
        cursor.execute("SELECT 1 FROM app_users WHERE lower(email) = %s", (body.email,))
        if cursor.fetchone():
            raise HTTPException(status_code=409, detail="A user with this email already exists")
        cursor.execute(
            f"""
            INSERT INTO {t['table']} ({t['name']}, {t['email']}, {t['password']})
            VALUES (%s, %s, %s)
            RETURNING {t['id']}
            """,
            (body.name.strip(), body.email, hash_password(body.password)),
        )
        user_id = cursor.fetchone()[0]
        audit_details(entity_id=f"{body.role}:{user_id}", role=body.role, email=body.email)
        cursor.execute("SELECT * FROM app_users WHERE role = %s AND id = %s", (body.role, user_id))
        return fetch_one_dict(cursor)
    try:
        return _run(q)
    except UniqueViolation:
        raise HTTPException(status_code=409, detail="A user with this email already exists")


def _check_role(role: str) -> dict:
    if role not in ROLE_TABLES:
        raise HTTPException(status_code=404, detail="Unknown role")
    return ROLE_TABLES[role]


@router.put("/users/{role}/{user_id}")
def update_user(role: str, user_id: int, body: UserUpdate, current_user: dict = Depends(admin_only)):
    t = _check_role(role)
    changes = {}
    if body.name is not None:
        changes[t["name"]] = body.name.strip()
    if body.is_active is not None:
        if not body.is_active and role == current_user["role"] and user_id == current_user["id"]:
            raise HTTPException(status_code=400, detail="You cannot deactivate your own account")
        changes["is_active"] = body.is_active
    if not changes:
        raise HTTPException(status_code=400, detail="Nothing to update")

    def q(cursor):
        if changes.get("is_active") is False and role == "admin":
            cursor.execute("SELECT COUNT(*) FROM admins WHERE is_active AND adm_id <> %s", (user_id,))
            if cursor.fetchone()[0] == 0:
                raise HTTPException(status_code=400, detail="At least one active admin must remain")
        sets = ", ".join(f"{column} = %s" for column in changes)
        cursor.execute(f"UPDATE {t['table']} SET {sets} WHERE {t['id']} = %s",
                       [*changes.values(), user_id])
        if cursor.rowcount != 1:
            raise HTTPException(status_code=404, detail="User not found")
        audit_details(entity_id=f"{role}:{user_id}", **{k: v for k, v in body.model_dump().items() if v is not None})
        cursor.execute("SELECT * FROM app_users WHERE role = %s AND id = %s", (role, user_id))
        return fetch_one_dict(cursor)
    return _run(q)


@router.post("/users/{role}/{user_id}/reset-password")
def reset_password(role: str, user_id: int, body: PasswordReset, current_user: dict = Depends(admin_only)):
    t = _check_role(role)

    def q(cursor):
        cursor.execute(f"UPDATE {t['table']} SET {t['password']} = %s WHERE {t['id']} = %s",
                       (hash_password(body.new_password), user_id))
        if cursor.rowcount != 1:
            raise HTTPException(status_code=404, detail="User not found")
        audit_details(entity_id=f"{role}:{user_id}")
        return {"message": "Password reset"}
    return _run(q)


# ==================================================================
# Departments, cost centers, budgets
# ==================================================================
@router.get("/departments")
def list_departments(current_user: dict = Depends(require_roles("admin", "auditor", "clerk", "approver"))):
    def q(cursor):
        cursor.execute(
            """
            SELECT d.*, (SELECT COUNT(*) FROM cost_centers c WHERE c.department_id = d.department_id) AS cost_centers
            FROM departments d ORDER BY d.code
            """
        )
        return fetch_all_dicts(cursor)
    return _run(q, commit=False)


def _upsert(table: str, key: str, body, entity_id: int | None):
    data = body.model_dump()
    data["code"] = data["code"].upper()

    def q(cursor):
        if entity_id is None:
            cols = list(data)
            cursor.execute(
                f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING *",
                [data[c] for c in cols],
            )
        else:
            sets = ", ".join(f"{c} = %s" for c in data)
            cursor.execute(f"UPDATE {table} SET {sets} WHERE {key} = %s RETURNING *", [*data.values(), entity_id])
        row = fetch_one_dict(cursor)
        if row is None:
            raise HTTPException(status_code=404, detail="Not found")
        audit_details(entity_id=row[key], code=row["code"])
        return row
    try:
        return _run(q)
    except UniqueViolation:
        raise HTTPException(status_code=409, detail="This code is already used")


@router.post("/departments", status_code=201)
def create_department(body: DepartmentIn, current_user: dict = Depends(admin_only)):
    return _upsert("departments", "department_id", body, None)


@router.put("/departments/{department_id}")
def update_department(department_id: int, body: DepartmentIn, current_user: dict = Depends(admin_only)):
    return _upsert("departments", "department_id", body, department_id)


@router.get("/cost-centers")
def list_cost_centers(current_user: dict = Depends(require_roles("admin", "auditor", "clerk", "approver"))):
    def q(cursor):
        cursor.execute(
            """
            SELECT c.*, d.code AS department_code, d.name AS department_name
            FROM cost_centers c JOIN departments d ON d.department_id = c.department_id
            ORDER BY c.code
            """
        )
        return fetch_all_dicts(cursor)
    return _run(q, commit=False)


@router.post("/cost-centers", status_code=201)
def create_cost_center(body: CostCenterIn, current_user: dict = Depends(admin_only)):
    return _upsert("cost_centers", "cost_center_id", body, None)


@router.put("/cost-centers/{cost_center_id}")
def update_cost_center(cost_center_id: int, body: CostCenterIn, current_user: dict = Depends(admin_only)):
    return _upsert("cost_centers", "cost_center_id", body, cost_center_id)


@router.get("/budgets")
def budgets_vs_actual(fiscal_year_: int | None = Query(default=None, alias="fiscal_year"),
                      current_user: dict = Depends(oversight)):
    """Budget, approved spend, pending spend and remaining per cost center."""
    year = fiscal_year_ or fiscal_year(date.today())

    def q(cursor):
        cursor.execute(
            """
            SELECT cc.cost_center_id, cc.code, cc.name, d.name AS department, b.currency, b.amount
            FROM cost_centers cc
            JOIN departments d ON d.department_id = cc.department_id
            LEFT JOIN budgets b ON b.cost_center_id = cc.cost_center_id AND b.fiscal_year = %s
            WHERE cc.active
            ORDER BY cc.code
            """,
            (year,),
        )
        rows = fetch_all_dicts(cursor)
        for row in rows:
            pos = budget_position(cursor, row["cost_center_id"], year, row["currency"] or "INR")
            spent = pos["approved"] + pos["pending"]
            row.update(approved=pos["approved"], pending=pos["pending"],
                       remaining=(row["amount"] - spent) if row["amount"] is not None else None,
                       used_pct=round(float(spent / row["amount"] * 100), 1) if row["amount"] else None)
        return {"fiscal_year": year, "cost_centers": rows}
    return _run(q, commit=False)


@router.put("/budgets")
def set_budget(body: BudgetIn, current_user: dict = Depends(admin_only)):
    def q(cursor):
        cursor.execute(
            """
            INSERT INTO budgets (cost_center_id, fiscal_year, currency, amount)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (cost_center_id, fiscal_year, currency)
            DO UPDATE SET amount = EXCLUDED.amount, updated_at = now()
            RETURNING *
            """,
            (body.cost_center_id, body.fiscal_year, body.currency, body.amount),
        )
        row = fetch_one_dict(cursor)
        audit_details(entity_id=row["budget_id"], cost_center_id=body.cost_center_id,
                      fiscal_year=body.fiscal_year, amount=str(body.amount))
        return row
    return _run(q)


# ==================================================================
# Payments (AP-POL 5: pay approved invoices, only to the registered account)
# ==================================================================
_PAYABLE_SELECT = """
    SELECT i.invoice_id, i.invoice_number, i.vendor_id, v.vendor_name, i.invoice_date, i.due_date,
           i.currency, i.total_amount, i.risk_level,
           v.verification_status, v.active AS vendor_active, v.bank_account_last4,
           (v.bank_account_hash IS NOT NULL) AS vendor_has_bank,
           (CURRENT_DATE - i.due_date) AS days_overdue
    FROM invoices i
    JOIN vendors v ON v.vendor_id = i.vendor_id
"""


@router.get("/payables")
def list_payables(current_user: dict = Depends(oversight)):
    """Approved invoices without a payment, oldest due first, with aging."""
    def q(cursor):
        cursor.execute(
            _PAYABLE_SELECT + """
            WHERE i.status = 'approved'
              AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.invoice_id = i.invoice_id AND p.status <> 'cancelled')
            ORDER BY i.due_date NULLS LAST, i.invoice_id
            """
        )
        rows = fetch_all_dicts(cursor)
        for row in rows:
            row["payable"], row["blocked_reason"] = _payability(row)
        return rows
    return _run(q, commit=False)


def _payability(row: dict) -> tuple[bool, str | None]:
    if not row["vendor_active"]:
        return False, "Vendor is inactive"
    if row["verification_status"] != "verified":
        return False, f"Vendor is {row['verification_status']} (VEN-POL 2.2 / 3.1)"
    if not row["vendor_has_bank"]:
        return False, "No registered bank account (AP-POL 5.2)"
    if not row["total_amount"]:
        return False, "Invoice has no total"
    return True, None


@router.get("/payments")
def list_payments(status: str | None = None, current_user: dict = Depends(oversight)):
    def q(cursor):
        where, params = ("WHERE p.status = %s", [status]) if status else ("", [])
        cursor.execute(
            f"""
            SELECT p.*, i.invoice_number, v.vendor_name
            FROM payments p
            JOIN invoices i ON i.invoice_id = p.invoice_id
            JOIN vendors v ON v.vendor_id = i.vendor_id
            {where}
            ORDER BY p.scheduled_date DESC, p.payment_id DESC
            """,
            params,
        )
        return fetch_all_dicts(cursor)
    return _run(q, commit=False)


@router.post("/payments", status_code=201)
def schedule_payment(body: PaymentCreate, current_user: dict = Depends(admin_only)):
    def q(cursor):
        cursor.execute(_PAYABLE_SELECT + " WHERE i.invoice_id = %s FOR UPDATE OF i", (body.invoice_id,))
        row = fetch_one_dict(cursor)
        if row is None:
            raise HTTPException(status_code=404, detail="Invoice not found")
        cursor.execute("SELECT status FROM invoices WHERE invoice_id = %s", (body.invoice_id,))
        if cursor.fetchone()[0] != "approved":
            raise HTTPException(status_code=400, detail="Only approved invoices can be paid")
        cursor.execute("SELECT 1 FROM payments WHERE invoice_id = %s AND status <> 'cancelled'", (body.invoice_id,))
        if cursor.fetchone():
            raise HTTPException(status_code=409, detail="This invoice already has a payment")
        ok, reason = _payability(row)
        if not ok:
            raise HTTPException(status_code=400, detail=f"Cannot pay: {reason}")
        scheduled = body.scheduled_date or max(row["due_date"] or date.today(), date.today())
        # A cancelled payment keeps its row (unique invoice_id): reuse it
        cursor.execute(
            """
            INSERT INTO payments (invoice_id, status, amount, currency, scheduled_date, method,
                                  bank_account_last4, created_by_admin)
            VALUES (%s, 'scheduled', %s, %s, %s, %s, %s, %s)
            ON CONFLICT (invoice_id) DO UPDATE SET
                status = 'scheduled', amount = EXCLUDED.amount, currency = EXCLUDED.currency,
                scheduled_date = EXCLUDED.scheduled_date, method = EXCLUDED.method, paid_date = NULL,
                reference = NULL, bank_account_last4 = EXCLUDED.bank_account_last4,
                created_by_admin = EXCLUDED.created_by_admin, updated_at = now()
            RETURNING *
            """,
            (body.invoice_id, row["total_amount"], row["currency"], scheduled, body.method,
             row["bank_account_last4"], current_user["id"]),
        )
        payment = fetch_one_dict(cursor)
        audit_details(entity_id=payment["payment_id"], invoice_id=body.invoice_id,
                      amount=str(payment["amount"]), scheduled_date=str(scheduled))
        return payment
    return _run(q)


def _payment_transition(payment_id: int, allowed_from: str, update_sql: str, params: tuple, detail: dict):
    def q(cursor):
        cursor.execute("SELECT status FROM payments WHERE payment_id = %s FOR UPDATE", (payment_id,))
        row = cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Payment not found")
        if row[0] != allowed_from:
            raise HTTPException(status_code=400, detail=f"A {row[0]} payment cannot be changed this way")
        cursor.execute(update_sql + " WHERE payment_id = %s RETURNING *", (*params, payment_id))
        audit_details(**detail)
        return fetch_one_dict(cursor)
    return _run(q)


@router.post("/payments/{payment_id}/mark-paid")
def mark_paid(payment_id: int, body: PaymentPaid, current_user: dict = Depends(admin_only)):
    if body.paid_date > date.today():
        raise HTTPException(status_code=400, detail="paid_date cannot be in the future")
    return _payment_transition(
        payment_id, "scheduled",
        "UPDATE payments SET status = 'paid', paid_date = %s, reference = %s, updated_at = now()",
        (body.paid_date, body.reference.strip()),
        {"paid_date": str(body.paid_date), "reference": body.reference},
    )


@router.post("/payments/{payment_id}/cancel")
def cancel_payment(payment_id: int, current_user: dict = Depends(admin_only)):
    return _payment_transition(
        payment_id, "scheduled", "UPDATE payments SET status = 'cancelled', updated_at = now()", (), {},
    )


# ==================================================================
# Settings
# ==================================================================
@router.get("/settings")
def list_settings(current_user: dict = Depends(oversight)):
    invalidate()
    stored = all_settings()
    return [
        {"key": key, "value": get_setting(key), "default": spec.default, "min": spec.minimum,
         "max": spec.maximum, "description": spec.description, "customised": key in stored}
        for key, spec in SETTINGS.items()
    ]


@router.put("/settings/{key}")
def update_setting(key: str, body: SettingUpdate, current_user: dict = Depends(admin_only)):
    if key not in SETTINGS:
        raise HTTPException(status_code=404, detail="Unknown setting")

    def q(cursor):
        try:
            value = save_setting(cursor, key, body.value, f"admin:{current_user['id']} {current_user['name']}")
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        audit_details(entity_id=key, value=value)
        return {"key": key, "value": value}
    return _run(q)


# ==================================================================
# Escalations and audit log (oversight: admins and auditors)
# ==================================================================
@router.get("/escalations")
def list_escalations(status: str | None = Query(default="open"), current_user: dict = Depends(oversight)):
    def q(cursor):
        where, params = ("WHERE e.status = %s", [status]) if status in ("open", "resolved") else ("", [])
        cursor.execute(
            f"""
            SELECT e.*, i.invoice_number, i.total_amount, i.currency, i.risk_score, i.status AS invoice_status,
                   v.vendor_name, a.app_name AS resolved_by_name,
                   EXTRACT(EPOCH FROM (COALESCE(e.resolved_at, now()) - e.created_at)) / 3600 AS hours_open
            FROM escalations e
            JOIN invoices i ON i.invoice_id = e.invoice_id
            JOIN vendors v ON v.vendor_id = i.vendor_id
            LEFT JOIN approvers a ON a.app_id = e.resolved_by_approver
            {where}
            ORDER BY e.created_at DESC
            """,
            params,
        )
        return fetch_all_dicts(cursor)
    return _run(q, commit=False)


@router.get("/audit-log")
def audit_log(
    entity_type: str | None = None,
    entity_id: str | None = None,
    actor_role: str | None = None,
    action: str | None = Query(default=None, max_length=60),
    failed_only: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(oversight),
):
    conditions, params = [], []
    for column, value in (("entity_type", entity_type), ("entity_id", entity_id), ("actor_role", actor_role)):
        if value:
            conditions.append(f"{column} = %s")
            params.append(value)
    if action:
        conditions.append("action ILIKE %s")
        params.append(f"%{action}%")
    if failed_only:
        conditions.append("(details->>'status')::int >= 400")
    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    def q(cursor):
        cursor.execute(f"SELECT COUNT(*) FROM audit_log {where}", params)
        total = cursor.fetchone()[0]
        cursor.execute(
            f"SELECT * FROM audit_log {where} ORDER BY audit_id DESC LIMIT %s OFFSET %s",
            [*params, limit, offset],
        )
        return {"total": total, "entries": fetch_all_dicts(cursor)}
    return _run(q, commit=False)
