from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

RuleKey = Literal[
    "po_required_above",
    "unverified_vendor_limit",
    "max_invoice_age_days",
    "allowed_currencies",
    "payment_terms_match",
    "tax_required_above",
]


class PolicyDocumentSummary(BaseModel):
    document_id: int
    code: str
    title: str
    version: str
    category: str
    effective_date: date | None
    status: Literal["active", "retired"]
    source_filename: str | None
    chunk_count: int
    created_at: datetime
    updated_at: datetime


class PolicyClause(BaseModel):
    chunk_id: int
    chunk_index: int
    clause_ref: str | None
    heading: str | None
    content: str
    embedding_model: str


class PolicyDocumentDetail(PolicyDocumentSummary):
    clauses: list[PolicyClause]


class PolicySearch(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    k: int = Field(default=5, ge=1, le=20)


class PolicySearchHit(BaseModel):
    chunk_id: int
    document_id: int
    code: str
    title: str
    version: str
    clause_ref: str | None
    heading: str | None
    content: str
    citation: str
    score: float
    semantic: float


class PolicyRule(BaseModel):
    rule_id: int
    rule_key: RuleKey
    description: str
    params: dict
    severity: Literal["fail", "warning"]
    active: bool
    document_id: int | None
    clause_ref: str | None
    citation: str | None
    updated_at: datetime


def _amounts(value: dict) -> dict:
    amounts = value.get("amounts")
    if not isinstance(amounts, dict) or not amounts:
        raise ValueError("params.amounts must map currency codes to amounts")
    clean = {}
    for currency, amount in amounts.items():
        if not (isinstance(currency, str) and len(currency) == 3 and currency.isalpha()):
            raise ValueError(f"Invalid currency code: {currency}")
        if not isinstance(amount, (int, float)) or amount < 0:
            raise ValueError(f"Amount for {currency} must be a non-negative number")
        clean[currency.upper()] = amount
    return {**value, "amounts": clean}


def _days(value: dict) -> dict:
    days = value.get("days")
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 3650:
        raise ValueError("params.days must be an integer from 1 to 3650")
    return value


def _currencies(value: dict) -> dict:
    currencies = value.get("currencies")
    if (not isinstance(currencies, list) or not currencies
            or not all(isinstance(c, str) and len(c) == 3 and c.isalpha() for c in currencies)):
        raise ValueError("params.currencies must be a non-empty list of 3-letter codes")
    return {**value, "currencies": [c.upper() for c in currencies]}


def _tolerance(value: dict) -> dict:
    tolerance = value.get("tolerance_days", 0)
    if not isinstance(tolerance, int) or isinstance(tolerance, bool) or not 0 <= tolerance <= 365:
        raise ValueError("params.tolerance_days must be an integer from 0 to 365")
    return value


# Validates params per rule so a typo can never silently disable a control
PARAM_VALIDATORS = {
    "po_required_above": _amounts,
    "unverified_vendor_limit": _amounts,
    "tax_required_above": _amounts,
    "max_invoice_age_days": _days,
    "allowed_currencies": _currencies,
    "payment_terms_match": _tolerance,
}


class PolicyRuleUpdate(BaseModel):
    params: dict | None = None
    severity: Literal["fail", "warning"] | None = None
    active: bool | None = None

    @field_validator("params")
    @classmethod
    def params_is_object(cls, value):
        if value is not None and not isinstance(value, dict):
            raise ValueError("params must be an object")
        return value
