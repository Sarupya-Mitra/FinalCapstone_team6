from fastapi import APIRouter, Depends, HTTPException
import psycopg2

from app.db.database import fetch_all_dicts, fetch_one_dict, get_connection_db
from app.routers.auth import get_current_user, require_role
from app.schemas.vendor import (
    VendorCreate,
    VendorResponse,
    VendorUpdate,
    VendorVerificationUpdate,
)
from app.services.procurement import hash_bank_account
from app.services.audit import audit_details

router = APIRouter(
    prefix="/vendors",
    tags=['Vendors']
)

# Columns returned to the client. The bank hash itself is never returned.
VENDOR_COLUMNS = """
    vendor_id, vendor_name, contact_reference, tax_id, active,
    created_at, updated_at,
    registered_address, email_domain, phone, payment_terms_days,
    bank_account_last4,
    (bank_account_hash IS NOT NULL) AS has_bank_details,
    verification_status, verified_at
"""

# Plain columns a clerk may set directly
EDITABLE_FIELDS = {
    "vendor_name", "contact_reference", "tax_id", "active",
    "registered_address", "email_domain", "phone", "payment_terms_days",
}


def _bank_columns(number: str | None) -> dict:
    if number is None:
        return {}
    last4, digest = hash_bank_account(number)
    return {"bank_account_last4": last4, "bank_account_hash": digest}


@router.get("/",response_model=list[VendorResponse])
def get_all_vendors(
        current_user  : dict = Depends(get_current_user),
):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"SELECT {VENDOR_COLUMNS} FROM vendors ORDER BY vendor_id")
            return fetch_all_dicts(cursor)
    finally:
        conn.close()

@router.get("/{id}",response_model=VendorResponse)
def get_vendor(
        id : int,
        current_user : dict = Depends(get_current_user),
):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"SELECT {VENDOR_COLUMNS} FROM vendors WHERE vendor_id = %s",
                (id,),
            )
            vendor = fetch_one_dict(cursor)

        if not vendor:
            raise HTTPException(
                status_code=404,
                detail="Vendor not found"
            )
        return vendor
    finally:
        conn.close()

def insert_vendor(cursor, vendor: VendorCreate, created_from: str = "manual") -> dict:
    """INSERT a vendor in the caller's transaction (raises UniqueViolation on a duplicate name)."""
    data = vendor.model_dump(exclude={"bank_account_number"})
    data.update(_bank_columns(vendor.bank_account_number))
    data["created_from"] = created_from
    columns = list(data)
    cursor.execute(
        f"""
        INSERT INTO vendors ({", ".join(columns)})
        VALUES ({", ".join(["%s"] * len(columns))})
        RETURNING {VENDOR_COLUMNS}
        """,
        [data[c] for c in columns],
    )
    return fetch_one_dict(cursor)


@router.post("/",response_model=VendorResponse)
def create_vendor(
        vendor: VendorCreate ,
        current_user :dict = Depends(require_role("clerk")),
):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            row = insert_vendor(cursor, vendor)
            conn.commit()
            audit_details(entity_id=row["vendor_id"], vendor_name=row["vendor_name"])
            return row

    # vendor_name is UNIQUE, so the vendor is already present
    except psycopg2.errors.UniqueViolation:
        conn.rollback()
        raise HTTPException(
            status_code=409,
            detail="Vendor already exists"
        )
    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()

@router.put("/{id}",response_model=VendorResponse)
def update_vendor(
        id:int,
        vendor: VendorUpdate ,
        current_user :dict = Depends(require_role("clerk")),
):
    update_data = vendor.model_dump(exclude_unset=True)
    bank_number = update_data.pop("bank_account_number", None)
    if not set(update_data).issubset(EDITABLE_FIELDS):
        raise HTTPException(
            status_code=400,
            detail="Invalid Update Fields"
        )
    update_data.update(_bank_columns(bank_number))
    if bank_number is not None:
        # New bank details are a classic fraud vector: require re-verification
        update_data["verification_status"] = "unverified"
        update_data["verified_at"] = None

    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            # If no fields were provided, just fetch and return
            # the existing vendor without updating updated_at field.
            if not update_data:
                cursor.execute(
                    f"SELECT {VENDOR_COLUMNS} FROM vendors WHERE vendor_id = %s",
                    (id,),
                )
            else:
                set_clause = ", ".join(f"{field} = %s" for field in update_data)
                cursor.execute(
                    f"""
                    UPDATE vendors
                    SET {set_clause}, updated_at = CURRENT_TIMESTAMP
                    WHERE vendor_id = %s
                    RETURNING {VENDOR_COLUMNS}
                    """,
                    [*update_data.values(), id],
                )
            row = fetch_one_dict(cursor)
            if row is None:
                raise HTTPException(
                    status_code=404,
                    detail="Vendor not found"
                )
            if update_data:
                conn.commit()
            return row
    except psycopg2.errors.UniqueViolation:
        conn.rollback()
        raise HTTPException(
            status_code=409,
            detail="Vendor already exists"
        )
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.put("/{id}/verification", response_model=VendorResponse)
def set_vendor_verification(
        id: int,
        body: VendorVerificationUpdate,
        current_user: dict = Depends(require_role("approver")),
):
    """Approvers verify or suspend vendors (segregation of duties: the clerk
    who maintains vendor details cannot also verify them)."""
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                UPDATE vendors
                SET verification_status = %s,
                    verified_at = CASE WHEN %s = 'verified' THEN now() ELSE verified_at END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE vendor_id = %s
                RETURNING {VENDOR_COLUMNS}
                """,
                (body.verification_status, body.verification_status, id),
            )
            audit_details(verification_status=body.verification_status)
            row = fetch_one_dict(cursor)
            if row is None:
                raise HTTPException(status_code=404, detail="Vendor not found")
            conn.commit()
            return row
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
