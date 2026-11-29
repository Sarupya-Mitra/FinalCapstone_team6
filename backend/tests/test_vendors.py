"""Tests for app/routers/vendors.py with a fake database."""
from datetime import datetime

import psycopg2.errors
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.routers.vendors import (
    create_vendor,
    get_all_vendors,
    get_vendor,
    set_vendor_verification,
    update_vendor,
)
from app.schemas.vendor import (
    VendorCreate,
    VendorResponse,
    VendorUpdate,
    VendorVerificationUpdate,
)
from app.services.procurement import bank_account_matches

MODULE = "app.routers.vendors"
CLERK = {"id": 3, "role": "clerk"}
APPROVER = {"id": 1, "role": "approver"}
NOW = datetime(2026, 11, 26, 10, 0)

COLUMNS = [
    "vendor_id", "vendor_name", "contact_reference", "tax_id", "active",
    "created_at", "updated_at", "registered_address", "email_domain", "phone",
    "payment_terms_days", "bank_account_last4", "has_bank_details",
    "verification_status", "verified_at",
]


def _row(vendor_id=1, name="Acme Office Supplies", active=True, status="verified"):
    return (vendor_id, name, "ap@acme.example", "ACME-TX-1001", active, NOW, NOW,
            "12 Anna Salai, Chennai", "acme.example", None, 30, "0301", True, status, NOW)


# ---------------------------------------------------------------- list / get

def test_get_all_vendors_maps_rows_to_dicts(fake_db):
    conn = fake_db(MODULE, results=[[_row(1), _row(2, "Nimbus")]], descriptions=[COLUMNS])

    vendors = get_all_vendors(current_user=CLERK)

    assert [v["vendor_name"] for v in vendors] == ["Acme Office Supplies", "Nimbus"]
    parsed = [VendorResponse(**v) for v in vendors]
    assert parsed[0].bank_account_last4 == "0301" and parsed[0].has_bank_details
    assert conn.closed


def test_vendor_queries_never_select_the_bank_hash_itself(fake_db):
    conn = fake_db(MODULE, results=[[]], descriptions=[COLUMNS])
    get_all_vendors(current_user=CLERK)
    sql = conn.executed[0][0]
    assert "(bank_account_hash IS NOT NULL) AS has_bank_details" in sql
    assert sql.count("bank_account_hash") == 1


def test_get_all_vendors_empty(fake_db):
    fake_db(MODULE, results=[[]], descriptions=[COLUMNS])
    assert get_all_vendors(current_user=CLERK) == []


def test_get_vendor_returns_vendor(fake_db):
    conn = fake_db(MODULE, results=[_row(1)], descriptions=[COLUMNS])

    vendor = get_vendor(id=1, current_user=CLERK)

    assert vendor["vendor_id"] == 1
    assert VendorResponse(**vendor).tax_id == "ACME-TX-1001"
    # Regression: the id must be passed as a tuple, not a bare int.
    assert conn.executed[0][1] == (1,)
    assert conn.closed


def test_get_vendor_missing_returns_404(fake_db):
    conn = fake_db(MODULE, results=[None], descriptions=[COLUMNS])

    with pytest.raises(HTTPException) as exc:
        get_vendor(id=999, current_user=CLERK)

    assert exc.value.status_code == 404
    assert conn.closed


# ---------------------------------------------------------------- create

def test_create_vendor_inserts_and_commits(fake_db):
    conn = fake_db(MODULE, results=[_row(5, "New Co")], descriptions=[COLUMNS])
    payload = VendorCreate(vendor_name="New Co", contact_reference="ap@new.example", tax_id="NEW-1")

    vendor = create_vendor(vendor=payload, current_user=CLERK)

    assert vendor["vendor_id"] == 5
    assert conn.committed
    sql, params = conn.executed[0]
    assert sql.startswith("INSERT INTO vendors")
    assert params[:4] == ["New Co", "ap@new.example", "NEW-1", True]
    insert_columns = sql.split("(", 1)[1].split(")", 1)[0]
    assert "bank_account_hash" not in insert_columns  # no bank details given


def test_create_vendor_stores_only_last4_and_hash_of_bank_account(fake_db):
    conn = fake_db(MODULE, results=[_row(5)], descriptions=[COLUMNS])
    payload = VendorCreate(vendor_name="New Co", contact_reference="c", tax_id="t",
                           bank_account_number="1234 5678 9012")

    create_vendor(vendor=payload, current_user=CLERK)

    sql, params = conn.executed[0]
    columns = sql.split("(", 1)[1].split(")", 1)[0].replace(" ", "").split(",")
    values = dict(zip(columns, params))
    assert values["bank_account_last4"] == "9012"
    assert bank_account_matches("123456789012", values["bank_account_hash"])
    assert "123456789012" not in [str(p) for p in params]


def test_create_duplicate_vendor_returns_409_and_rolls_back(fake_db):
    conn = fake_db(MODULE, errors=[psycopg2.errors.UniqueViolation("duplicate key")])
    payload = VendorCreate(vendor_name="Acme", contact_reference="ap@acme.example", tax_id="T")

    with pytest.raises(HTTPException) as exc:
        create_vendor(vendor=payload, current_user=CLERK)

    assert exc.value.status_code == 409
    assert conn.rolled_back
    assert not conn.committed
    assert conn.closed


@pytest.mark.parametrize("field, value", [("email_domain", "not a domain"), ("bank_account_number", "12")])
def test_create_vendor_rejects_bad_master_data(field, value):
    with pytest.raises(ValidationError):
        VendorCreate(vendor_name="A", contact_reference="c", tax_id="t", **{field: value})


# ---------------------------------------------------------------- update

def test_update_vendor_only_sets_provided_fields(fake_db):
    conn = fake_db(MODULE, results=[_row(1, active=False)], descriptions=[COLUMNS])

    vendor = update_vendor(id=1, vendor=VendorUpdate(active=False), current_user=CLERK)

    assert vendor["active"] is False
    assert conn.committed
    sql, params = conn.executed[0]
    assert "active = %s" in sql
    assert "vendor_name = %s" not in sql
    assert "updated_at = CURRENT_TIMESTAMP" in sql
    assert params == [False, 1]


def test_changing_bank_details_resets_verification(fake_db):
    conn = fake_db(MODULE, results=[_row(1, status="unverified")], descriptions=[COLUMNS])

    update_vendor(id=1, vendor=VendorUpdate(bank_account_number="99887766554433"), current_user=CLERK)

    sql, params = conn.executed[0]
    assert "bank_account_hash = %s" in sql
    assert "verification_status = %s" in sql
    assert "unverified" in params


def test_update_vendor_with_no_fields_returns_current_without_writing(fake_db):
    conn = fake_db(MODULE, results=[_row(1)], descriptions=[COLUMNS])

    vendor = update_vendor(id=1, vendor=VendorUpdate(), current_user=CLERK)

    assert vendor["vendor_name"] == "Acme Office Supplies"
    assert conn.executed[0][0].startswith("SELECT")
    assert not conn.committed


@pytest.mark.parametrize("update", [VendorUpdate(), VendorUpdate(tax_id="X")])
def test_update_missing_vendor_returns_404(fake_db, update):
    fake_db(MODULE, results=[None], descriptions=[COLUMNS])
    with pytest.raises(HTTPException) as exc:
        update_vendor(id=999, vendor=update, current_user=CLERK)
    assert exc.value.status_code == 404


def test_update_vendor_duplicate_name_returns_409(fake_db):
    conn = fake_db(MODULE, errors=[psycopg2.errors.UniqueViolation("duplicate key")])

    with pytest.raises(HTTPException) as exc:
        update_vendor(id=1, vendor=VendorUpdate(vendor_name="Taken"), current_user=CLERK)

    assert exc.value.status_code == 409
    assert conn.rolled_back


# ---------------------------------------------------------------- verification

def test_approver_can_verify_vendor(fake_db):
    conn = fake_db(MODULE, results=[_row(1)], descriptions=[COLUMNS])

    vendor = set_vendor_verification(
        id=1, body=VendorVerificationUpdate(verification_status="verified"), current_user=APPROVER
    )

    assert vendor["verification_status"] == "verified"
    assert conn.executed[0][1] == ("verified", "verified", 1)
    assert conn.committed


def test_verification_rejects_unknown_status():
    with pytest.raises(ValidationError):
        VendorVerificationUpdate(verification_status="trusted")
