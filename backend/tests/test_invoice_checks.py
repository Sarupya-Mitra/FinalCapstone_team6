"""Tests for the invoice helper functions in app/routers/invoices.py:
deterministic validation checks, AI check fallback and AI output validation.
"""
from decimal import Decimal as D

import pytest

from agent.client import AIAgentError
from app.routers import invoices as invoices_module
from app.routers.invoices import (
    run_ai_invoice_checks,
    run_deterministic_checks,
    validate_ai_output,
)


def _invoice(**overrides):
    invoice = {
        "invoice_number": "INV-001",
        "invoice_date": "2026-11-01",
        "due_date": "2026-12-01",
        "subtotal": D("100.00"),
        "tax_amount": D("10.00"),
        "total_amount": D("110.00"),
        "duplicate_of_invoice_id": None,
    }
    invoice.update(overrides)
    return invoice


def _item(line_no=1, quantity="2", unit_price="50.00", line_total="100.00"):
    return {
        "line_no": line_no,
        "quantity": D(quantity),
        "unit_price": D(unit_price),
        "line_total": None if line_total is None else D(line_total),
    }


def _by_type(checks):
    return {c["check_type"]: c for c in checks}


# ---------------------------------------------------------------- run_deterministic_checks

def test_clean_invoice_passes_every_check():
    checks = run_deterministic_checks(_invoice(), [_item()])

    assert [c["check_type"] for c in checks] == [
        "missing_field", "line_total", "invoice_total", "duplicate", "text_readable",
    ]
    assert all(c["result"] == "pass" for c in checks)


def test_missing_fields_are_listed():
    checks = _by_type(run_deterministic_checks(_invoice(due_date=None, tax_amount=None), [_item()]))

    assert checks["missing_field"]["result"] == "fail"
    assert "tax_amount" in checks["missing_field"]["details"]
    # due_date is optional (many invoices have no due date)
    assert "due_date" not in checks["missing_field"]["details"]


def test_wrong_line_total_fails_with_line_numbers():
    items = [_item(1), _item(2, line_total="99.00"), _item(3, line_total=None)]

    check = _by_type(run_deterministic_checks(_invoice(), items))["line_total"]

    assert check["result"] == "fail"
    assert "[2, 3]" in check["details"]


def test_line_total_allows_one_cent_rounding():
    item = _item(quantity="3", unit_price="33.333", line_total="100.00")  # 99.999
    assert _by_type(run_deterministic_checks(_invoice(), [item]))["line_total"]["result"] == "pass"


def test_no_items_passes_line_total_check():
    assert _by_type(run_deterministic_checks(_invoice(), []))["line_total"]["result"] == "pass"


@pytest.mark.parametrize(
    "overrides",
    [
        {"total_amount": D("120.00")},   # arithmetic mismatch
        {"total_amount": None},          # total missing
    ],
)
def test_invoice_total_mismatch_fails(overrides):
    check = _by_type(run_deterministic_checks(_invoice(**overrides), [_item()]))["invoice_total"]
    assert check["result"] == "fail"


def test_invoice_total_treats_missing_tax_as_zero():
    invoice = _invoice(tax_amount=None, total_amount=D("100.00"))
    assert _by_type(run_deterministic_checks(invoice, [_item()]))["invoice_total"]["result"] == "pass"


def test_invoice_total_includes_discounts_and_charges():
    # 100 - 15 discount + 25 delivery + 10 tax = 120
    invoice = _invoice(total_amount=D("120.00"), adjustments=[
        {"kind": "discount", "label": "Discount", "amount": D("15.00")},
        {"kind": "charge", "label": "Delivery", "amount": D("25.00")},
    ])
    check = _by_type(run_deterministic_checks(invoice, [_item()]))["invoice_total"]
    assert check["result"] == "pass"
    assert "discounts" in check["details"] and "charges" in check["details"]

    # Ignoring the adjustments would expect 110
    invoice["total_amount"] = D("110.00")
    check = _by_type(run_deterministic_checks(invoice, [_item()]))["invoice_total"]
    assert check["result"] == "fail"
    assert "expected 120.00" in check["details"]


def test_tax_lines_are_a_breakdown_of_the_tax_total():
    lines = [{"kind": "tax", "label": "CGST", "amount": D("5.00")},
             {"kind": "tax", "label": "SGST", "amount": D("5.00")}]
    # Tax lines are not added on top of tax_amount
    ok = _invoice(adjustments=lines)
    assert _by_type(run_deterministic_checks(ok, [_item()]))["invoice_total"]["result"] == "pass"

    bad = _invoice(adjustments=lines[:1])  # lines add up to 5, tax total is 10
    check = _by_type(run_deterministic_checks(bad, [_item()]))["invoice_total"]
    assert check["result"] == "fail"
    assert "Tax lines add up to 5.00" in check["details"]


def test_duplicate_invoice_fails_and_names_original():
    check = _by_type(run_deterministic_checks(_invoice(duplicate_of_invoice_id=4), [_item()]))["duplicate"]
    assert check["result"] == "fail"
    assert "4" in check["details"]


# ---------------------------------------------------------------- run_ai_invoice_checks

def test_ai_checks_are_returned_when_model_works(monkeypatch):
    expected = [{"check_type": "missing_field", "result": "pass", "details": "[AI advisory] ok"}]
    monkeypatch.setattr(invoices_module, "review_invoice_with_ai", lambda inv, items, invoice_id=None: expected)
    assert run_ai_invoice_checks(_invoice(), []) == expected


def test_ai_checks_are_skipped_when_model_fails(monkeypatch):
    def boom(inv, items, invoice_id=None):
        raise AIAgentError("down", "timeout")

    monkeypatch.setattr(invoices_module, "review_invoice_with_ai", boom)
    # Submission must still work on deterministic checks alone.
    assert run_ai_invoice_checks(_invoice(), []) == []


# ---------------------------------------------------------------- validate_ai_output

def test_validate_ai_output_accepts_sanitised_agent_result():
    result = validate_ai_output({
        "invoice_number": "INV-1",
        "invoice_date": "2026-11-15",
        "currency": "USD",
        "total_amount": 110.0,
        "items": [{"line_no": 1, "item_name": "Pen", "quantity": 1.0, "unit_price": 2.0, "line_total": 2.0}],
    })
    assert result.total_amount == D("110.0")
    assert result.items[0].item_name == "Pen"


def test_validate_ai_output_raises_value_error_on_bad_data():
    with pytest.raises(ValueError, match="AI output validation failed"):
        validate_ai_output({"total_amount": -5})
