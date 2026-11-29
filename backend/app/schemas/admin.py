from datetime import date
from decimal import Decimal
from typing import Literal

import re

from pydantic import BaseModel, Field, field_validator

Role = Literal["clerk", "approver", "auditor", "admin"]
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def _strong_password(value: str) -> str:
    if (len(value) < 10 or not any(c.isupper() for c in value) or not any(c.islower() for c in value)
            or not any(c.isdigit() for c in value)):
        raise ValueError("Password needs at least 10 characters with upper case, lower case and a digit")
    return value


class UserCreate(BaseModel):
    role: Role
    name: str = Field(min_length=2, max_length=100)
    email: str = Field(max_length=255)
    password: str = Field(max_length=128)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not _EMAIL.match(value):
            raise ValueError("Enter a valid email address")
        return value

    @field_validator("password")
    @classmethod
    def strong(cls, value: str) -> str:
        return _strong_password(value)


class UserUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=100)
    is_active: bool | None = None


class PasswordReset(BaseModel):
    new_password: str = Field(max_length=128)

    @field_validator("new_password")
    @classmethod
    def strong(cls, value: str) -> str:
        return _strong_password(value)


class DepartmentIn(BaseModel):
    code: str = Field(min_length=2, max_length=20, pattern=r"^[A-Za-z0-9][A-Za-z0-9\-_]*$")
    name: str = Field(min_length=2, max_length=100)
    head_name: str | None = Field(default=None, max_length=100)
    active: bool = True


class CostCenterIn(BaseModel):
    code: str = Field(min_length=2, max_length=20, pattern=r"^[A-Za-z0-9][A-Za-z0-9\-_]*$")
    name: str = Field(min_length=2, max_length=100)
    department_id: int
    active: bool = True


class BudgetIn(BaseModel):
    cost_center_id: int
    fiscal_year: int = Field(ge=2000, le=2100)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)

    @field_validator("currency")
    @classmethod
    def upper(cls, value: str) -> str:
        if not value.isalpha():
            raise ValueError("currency must be a 3-letter code")
        return value.upper()


class PaymentCreate(BaseModel):
    invoice_id: int
    scheduled_date: date | None = None       # default: the invoice due date (or today)
    method: Literal["bank_transfer", "cheque", "upi"] = "bank_transfer"


class PaymentPaid(BaseModel):
    paid_date: date
    reference: str = Field(min_length=3, max_length=100)


class SettingUpdate(BaseModel):
    value: float | int


class CostCenterAssign(BaseModel):
    cost_center_id: int | None = None
