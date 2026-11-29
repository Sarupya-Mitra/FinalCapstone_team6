from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

POStatus = Literal["open", "partially_received", "received", "closed", "cancelled"]


# ------------------------------------------------------------------
# Purchase orders
# ------------------------------------------------------------------
class POItemIn(BaseModel):
    item_name: str = Field(min_length=1, max_length=300)
    quantity: Decimal = Field(gt=0, max_digits=12, decimal_places=3)
    unit_price: Decimal = Field(ge=0, max_digits=14, decimal_places=2)


class POCreate(BaseModel):
    po_number: str = Field(min_length=1, max_length=50)
    vendor_id: int
    order_date: date
    expected_delivery_date: date | None = None
    currency: str = Field(default="INR", min_length=3, max_length=3)
    tax_amount: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    notes: str | None = Field(default=None, max_length=2000)
    cost_center_id: int | None = None
    items: list[POItemIn] = Field(min_length=1, max_length=200)

    @field_validator("po_number")
    @classmethod
    def strip_number(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("po_number cannot be blank")
        return value

    @field_validator("currency")
    @classmethod
    def upper_currency(cls, value: str) -> str:
        if not value.isalpha():
            raise ValueError("currency must be a 3-letter code")
        return value.upper()

    @model_validator(mode="after")
    def delivery_after_order(self):
        if self.expected_delivery_date and self.expected_delivery_date < self.order_date:
            raise ValueError("expected_delivery_date cannot be before order_date")
        return self


class POUpdate(POCreate):
    """Full replacement of an open PO that has no goods receipts yet."""


class POItemOut(BaseModel):
    po_item_id: int
    line_no: int
    item_name: str
    quantity_ordered: Decimal
    unit_price: Decimal
    line_total: Decimal
    quantity_received: Decimal
    quantity_rejected: Decimal
    quantity_accepted: Decimal


class POSummary(BaseModel):
    po_id: int
    po_number: str
    vendor_id: int
    vendor_name: str
    order_date: date
    expected_delivery_date: date | None
    currency: str
    subtotal: Decimal
    tax_amount: Decimal
    total_amount: Decimal
    status: POStatus
    item_count: int
    grn_count: int
    invoice_count: int
    cost_center_id: int | None = None
    cost_center_code: str | None = None
    created_at: datetime
    updated_at: datetime


class GRNSummary(BaseModel):
    grn_id: int
    grn_number: str
    received_date: date
    received_by: str


class LinkedInvoice(BaseModel):
    invoice_id: int
    invoice_number: str | None
    total_amount: Decimal | None
    status: str


class PODetail(POSummary):
    notes: str | None
    items: list[POItemOut]
    grns: list[GRNSummary]
    invoices: list[LinkedInvoice]


# ------------------------------------------------------------------
# Goods received notes
# ------------------------------------------------------------------
class GRNItemIn(BaseModel):
    po_item_id: int
    quantity_received: Decimal = Field(ge=0, max_digits=12, decimal_places=3)
    quantity_rejected: Decimal = Field(default=Decimal("0"), ge=0, max_digits=12, decimal_places=3)

    @model_validator(mode="after")
    def rejected_within_received(self):
        if self.quantity_rejected > self.quantity_received:
            raise ValueError("quantity_rejected cannot exceed quantity_received")
        return self


class GRNCreate(BaseModel):
    grn_number: str = Field(min_length=1, max_length=50)
    po_id: int
    received_date: date
    received_by: str = Field(min_length=1, max_length=100)
    notes: str | None = Field(default=None, max_length=2000)
    items: list[GRNItemIn] = Field(min_length=1, max_length=200)

    @field_validator("grn_number", "received_by")
    @classmethod
    def strip_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value cannot be blank")
        return value

    @model_validator(mode="after")
    def unique_lines(self):
        ids = [item.po_item_id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("each PO line may appear only once per GRN")
        if all(item.quantity_received == 0 for item in self.items):
            raise ValueError("a GRN must receive at least one item")
        return self


class GRNItemOut(BaseModel):
    grn_item_id: int
    po_item_id: int
    line_no: int
    item_name: str
    quantity_ordered: Decimal
    quantity_received: Decimal
    quantity_rejected: Decimal


class GRNDetail(BaseModel):
    grn_id: int
    grn_number: str
    po_id: int
    po_number: str
    vendor_id: int
    vendor_name: str
    received_date: date
    received_by: str
    notes: str | None
    created_at: datetime
    items: list[GRNItemOut]


class GRNListItem(BaseModel):
    grn_id: int
    grn_number: str
    po_id: int
    po_number: str
    vendor_name: str
    received_date: date
    received_by: str
    item_count: int
    created_at: datetime


# ------------------------------------------------------------------
# Invoice <-> PO link
# ------------------------------------------------------------------
class InvoicePOLink(BaseModel):
    po_id: int | None = None
