"""Tests for the admin portal backend: settings, budgets, payments, audit helpers."""
from datetime import date
from decimal import Decimal as D

import pytest
from fastapi import HTTPException

from agent.tools import budget
from app.core.security import create_access_token
from app.routers import admin
from app.schemas.admin import PasswordReset, UserCreate, UserUpdate
from app.services import audit, settings_store
from tests.conftest import FakeConnection

ADMIN = {"id": 1, "role": "admin", "name": "Asha"}


# ---------------------------------------------------------------- settings

@pytest.mark.parametrize("key, value, ok", [
    ("risk_high_at", 70, True),
    ("risk_high_at", 70.5, False),        # must be whole
    ("risk_high_at", 150, False),         # out of range
    ("po_price_tolerance_pct", 2.5, True),
    ("po_price_tolerance_pct", True, False),
    ("po_price_tolerance_pct", "abc", False),
])
def test_setting_validation(key, value, ok):
    if ok:
        settings_store.validate(key, value)
    else:
        with pytest.raises(ValueError):
            settings_store.validate(key, value)


def test_stored_values_override_defaults_and_bad_values_fall_back(monkeypatch):
    monkeypatch.setattr(settings_store, "all_settings", lambda: {"risk_high_at": 70, "risk_medium_at": "junk"})
    assert settings_store.get_setting("risk_high_at") == 70
    assert settings_store.get_setting("risk_medium_at") == 25  # invalid stored -> default


def test_risk_thresholds_must_stay_ordered():
    with pytest.raises(ValueError, match="lower than"):
        settings_store.save_setting(FakeConnection().cursor(), "risk_medium_at", 80, "admin")


def test_risk_levels_follow_settings(monkeypatch):
    from agent.tools.risk import calculate_risk_score

    check = [{"check_type": "three_way_match", "result": "fail", "details": "x", "source": "rule"}]
    assert calculate_risk_score(check)["level"] == "medium"          # 30 points, defaults 25/60
    monkeypatch.setattr(settings_store, "all_settings", lambda: {"risk_medium_at": 10, "risk_high_at": 30})
    assert calculate_risk_score(check)["level"] == "high"


# ---------------------------------------------------------------- budgets

def test_fiscal_year_runs_april_to_march():
    assert budget.fiscal_year(date(2026, 4, 1)) == 2026
    assert budget.fiscal_year(date(2027, 3, 31)) == 2026
    assert budget.fiscal_bounds(2026) == (date(2026, 4, 1), date(2027, 3, 31))


def _ctx(**invoice):
    inv = {"invoice_id": 9, "cost_center_id": 4, "total_amount": D("20000"), "invoice_date": date(2026, 11, 1),
           "currency": "INR"}
    inv.update(invoice)
    return {"invoice": inv}


def _budget_db(amount, approved, pending):
    return FakeConnection(results=[(amount, "ADM-OFF", "Office Supplies"), (approved, pending)])


@pytest.mark.parametrize("amount, approved, pending, result, text", [
    (D("100000"), D("10000"), D("5000"), "pass", "Within budget"),
    (D("40000"), D("10000"), D("6000"), "warning", "90.0%"),       # 36000/40000 = 90%
    (D("30000"), D("10000"), D("5000"), "warning", "over budget"),
    (None, D("0"), D("0"), "warning", "has no INR budget"),
])
def test_budget_check(amount, approved, pending, result, text):
    conn = _budget_db(amount, approved, pending)
    with conn.cursor() as cursor:
        check = budget.check_budget(cursor, _ctx())
    assert check.result == result and text in check.details


def test_budget_check_skipped_without_cost_center():
    assert budget.check_budget(None, _ctx(cost_center_id=None)).result == "pass"


# ---------------------------------------------------------------- payments

@pytest.mark.parametrize("vendor, ok, reason", [
    ({}, True, None),
    ({"vendor_active": False}, False, "inactive"),
    ({"verification_status": "unverified"}, False, "unverified"),
    ({"verification_status": "suspended"}, False, "suspended"),
    ({"vendor_has_bank": False}, False, "AP-POL 5.2"),
])
def test_payability(vendor, ok, reason):
    row = {"vendor_active": True, "verification_status": "verified", "vendor_has_bank": True,
           "total_amount": D("100"), **vendor}
    payable, why = admin._payability(row)
    assert payable is ok and (reason is None or reason in why)


def test_paid_date_cannot_be_in_the_future():
    from app.schemas.admin import PaymentPaid

    with pytest.raises(HTTPException) as exc:
        admin.mark_paid(1, PaymentPaid(paid_date=date(2999, 1, 1), reference="UTR-1"), current_user=ADMIN)
    assert exc.value.status_code == 400


# ---------------------------------------------------------------- users

def test_password_and_email_rules():
    with pytest.raises(ValueError):
        UserCreate(role="clerk", name="Al Bo", email="a@b.co", password="alllowercase1")
    with pytest.raises(ValueError):
        UserCreate(role="clerk", name="Al Bo", email="not-an-email", password="Str0ngPassword")
    assert UserCreate(role="clerk", name="Al Bo", email=" A@B.co ", password="Str0ngPassword").email == "a@b.co"
    with pytest.raises(ValueError):
        PasswordReset(new_password="weak")


def test_admin_cannot_deactivate_self():
    with pytest.raises(HTTPException) as exc:
        admin.update_user("admin", 1, UserUpdate(is_active=False), current_user=ADMIN)
    assert exc.value.status_code == 400


def test_last_active_admin_cannot_be_deactivated(fake_db):
    fake_db("app.routers.admin", results=[(0,)])
    with pytest.raises(HTTPException) as exc:
        admin.update_user("admin", 2, UserUpdate(is_active=False), current_user=ADMIN)
    assert "At least one active admin" in exc.value.detail


def test_unknown_role_is_404():
    with pytest.raises(HTTPException) as exc:
        admin.update_user("superuser", 1, UserUpdate(name="Xy"), current_user=ADMIN)
    assert exc.value.status_code == 404


# ---------------------------------------------------------------- audit helpers

def test_actor_comes_from_the_token():
    assert audit.actor_from_token("Bearer " + create_access_token(7, "approver")) == ("approver", 7)
    assert audit.actor_from_token("Bearer garbage") == ("anonymous", None)
    assert audit.actor_from_token(None) == ("anonymous", None)


@pytest.mark.parametrize("path, params, expected", [
    ("/invoices/12/submit", {"invoice_id": 12}, ("invoice", "12")),
    ("/approvals/5/decision", {"invoice_id": 5}, ("invoice", "5")),
    ("/admin/payments/3/mark-paid", {"payment_id": 3}, ("payment", "3")),
    ("/admin/users/clerk/4", {"role": "clerk", "user_id": 4}, ("user", "4")),
    ("/admin/settings/risk_high_at", {"key": "risk_high_at"}, ("setting", "risk_high_at")),
    ("/policies/rules/po_required_above", {"rule_key": "po_required_above"}, ("policy", "po_required_above")),
])
def test_entity_from_url(path, params, expected):
    assert audit.entity_for(path, params) == expected


def test_secrets_never_reach_the_audit_details():
    token = audit._details.set({})
    try:
        audit.audit_details(password="hunter2", bank_account_number="123456", email="a@b.co")
        assert audit._details.get() == {"email": "a@b.co"}
    finally:
        audit._details.reset(token)


# ---------------------------------------------------------------- extraction feedback

def test_feedback_compares_normalised_values():
    from app.services.feedback import compare

    ai = {"invoice_number": "abc-201", "invoice_date": "2026-11-11", "currency": "inr", "total_amount": 3500,
          "subtotal": "3500", "tax_amount": 0, "due_date": None, "po_number": "PO-2026-0101",
          "items": [{"item_name": "Keyboard", "quantity": 2, "unit_price": 1000}]}
    final = {"invoice_number": "ABC201", "invoice_date": date(2026, 11, 11), "currency": "INR",
             "total_amount": D("3500.00"), "subtotal": D("3500.00"), "tax_amount": D("0.00"),
             "due_date": date(2026, 12, 11), "po_number": "PO-2026-0101"}
    items = [{"item_name": "keyboard ", "quantity": D("2.000"), "unit_price": D("1000.00")},
             {"item_name": "Mouse", "quantity": D("3"), "unit_price": D("500.00")}]
    result = {field: matched for field, _, _, matched in compare(ai, final, items)}
    # formatting differences are not errors ...
    assert result["invoice_number"] and result["total_amount"] and result["currency"] and result["invoice_date"]
    # ... but a missed due date and a missed line item are
    assert not result["due_date"] and not result["line_items"] and not result["line_item_count"]


def test_manual_entry_gives_no_feedback():
    from app.services.feedback import record_extraction_feedback

    conn = FakeConnection(results=[None])
    with conn.cursor() as cursor:
        assert record_extraction_feedback(cursor, 5) == 0
    assert len(conn.executed) == 1
