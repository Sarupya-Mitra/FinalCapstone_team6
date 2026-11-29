from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

VerificationStatus = Literal["unverified", "verified", "suspended"]


def _clean_domain(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip().lower().removeprefix("@")
    if not value or "." not in value or " " in value:
        raise ValueError("email_domain must look like example.com")
    return value


def _clean_bank(value: str | None) -> str | None:
    if value is None:
        return None
    digits = "".join(ch for ch in value if ch.isalnum())
    if not 6 <= len(digits) <= 34:
        raise ValueError("bank_account_number must have 6-34 letters/digits")
    return digits


# Schema for creating a vendor
class VendorCreate(BaseModel):

    vendor_name: str = Field(min_length=1, max_length=100)
    contact_reference: str = Field(min_length=1, max_length=150)
    tax_id: str = Field(min_length=1, max_length=50)
    active: bool = True

    # Vendor master data used by vendor verification
    registered_address: str | None = Field(default=None, max_length=500)
    email_domain: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=30)
    payment_terms_days: int = Field(default=30, ge=0, le=365)
    # Write-only: stored as last 4 digits + keyed hash, never returned
    bank_account_number: str | None = Field(default=None, max_length=50)

    @field_validator("email_domain")
    @classmethod
    def clean_domain(cls, value):
        return _clean_domain(value)

    @field_validator("bank_account_number")
    @classmethod
    def clean_bank(cls, value):
        return _clean_bank(value)


# Schema for updating a vendor
class VendorUpdate(BaseModel):

    vendor_name: str | None = Field(default=None,min_length=1, max_length=100)
    contact_reference: str|None = Field(default=None,min_length=1, max_length=150)
    tax_id: str | None = Field(default=None, max_length=50)
    active: bool | None = None

    registered_address: str | None = Field(default=None, max_length=500)
    email_domain: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=30)
    payment_terms_days: int | None = Field(default=None, ge=0, le=365)
    # Changing bank details resets the vendor to 'unverified'
    bank_account_number: str | None = Field(default=None, max_length=50)

    @field_validator("email_domain")
    @classmethod
    def clean_domain(cls, value):
        return _clean_domain(value)

    @field_validator("bank_account_number")
    @classmethod
    def clean_bank(cls, value):
        return _clean_bank(value)

    @model_validator(mode="before")
    @classmethod
    def reject_null_values(cls, data):
        if isinstance(data, dict):
            null_fields = [
                field for field, value in data.items()
                if value is None
            ]

            if null_fields:
                raise ValueError(
                    f"These fields cannot be null: {', '.join(null_fields)}"
                )

        return data


class VendorVerificationUpdate(BaseModel):
    verification_status: VerificationStatus


# Schema for returning vendor details
class VendorResponse(BaseModel):

    vendor_id: int
    vendor_name: str
    contact_reference: str | None
    tax_id: str | None
    active: bool
    created_at: datetime
    updated_at: datetime

    registered_address: str | None = None
    email_domain: str | None = None
    phone: str | None = None
    payment_terms_days: int = 30
    bank_account_last4: str | None = None
    has_bank_details: bool = False
    verification_status: VerificationStatus = "unverified"
    verified_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)

VendorResponse.model_rebuild()
