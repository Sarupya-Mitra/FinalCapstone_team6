
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict,Field


InvoiceStatus = Literal[
    "uploaded",
    "extracted",
    "pending_approval",
    "discrepancy",
    "approved",
    "rejected"
]


class InvoiceResponse(BaseModel):
    invoice_id: int
    vendor_id: int

    invoice_number: str | None
    invoice_date: date | None
    due_date: date | None

    currency: str
    subtotal: Decimal | None
    tax_amount: Decimal | None
    total_amount: Decimal | None

    original_filename: str
    file_size_bytes: int

    status: InvoiceStatus
    is_verified: bool
    duplicate_of_invoice_id: int | None

    uploaded_by_clerk_id: int

    created_at: datetime
    updated_at: datetime

    # Purchase order link (Phase 1)
    po_id: int | None = None
    po_reference: str | None = None
    po_number: str | None = None
    cost_center_id: int | None = None

    # Who uploaded it and the note they left when submitting
    uploaded_by_name: str | None = None
    clerk_note: str | None = None

    model_config = ConfigDict(from_attributes=True)


AdjustmentKind = Literal["discount", "charge", "tax"]


class InvoiceAdjustment(BaseModel):
    """An amount between the subtotal and the total that is not a line item.

    discount: subtracted (discount, rebate, advance paid, negative round-off ...)
    charge:   added (delivery, freight, packing, handling, positive round-off ...)
    tax:      one tax line (CGST, SGST, VAT ...); tax lines are the breakdown
              of tax_amount, which stays the total tax.
    Net total = subtotal - discounts + charges + tax_amount.
    """
    kind: AdjustmentKind
    label: str = Field(min_length=1, max_length=100)
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)

class InvoiceItemSubmit(BaseModel):
    line_no: int = Field(ge=1)
    item_name: str = Field(min_length=1, max_length=300)
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    line_total: Decimal | None = Field(default=None, ge=0)

class InvoiceSubmit(BaseModel):
    invoice_number: str | None = Field(
        default=None,
        max_length=100
    )

    invoice_date: date | None = None
    due_date: date | None = None

    currency: str = Field(
        min_length=3,
        max_length=3
    )

    subtotal: Decimal | None = Field(
        default=None,
        ge=0
    )

    tax_amount: Decimal | None = Field(
        default=None,
        ge=0
    )

    total_amount: Decimal | None = Field(
        default=None,
        ge=0
    )

    items: list[InvoiceItemSubmit] = Field(
        default_factory=list
    )

################################
# For the extraction of text from pdf
################################

class InvoiceExtractionResult(BaseModel):
    invoice_number: str | None = None
    invoice_date: date | None = None
    due_date: date | None = None

    currency: str = Field(default="USD", min_length=3, max_length=3)

    subtotal: Decimal | None = Field(default=None, ge=0)
    tax_amount: Decimal | None = Field(default=None, ge=0)
    total_amount: Decimal | None = Field(default=None, ge=0)

    # PO number printed on the invoice, if any
    po_number: str | None = Field(default=None, max_length=50)

    items: list[InvoiceItemSubmit] = Field(default_factory=list)
    # Discounts, charges and the tax breakdown
    adjustments: list[InvoiceAdjustment] = Field(default_factory=list)

### After uploading the pdf this is for fetching the extraction, for the clerk to validate and correct
class InvoiceItemResponse(BaseModel):
    item_id: int
    invoice_id: int
    line_no: int
    item_name: str
    quantity: Decimal
    unit_price: Decimal
    line_total: Decimal | None
    source: Literal["ai", "manual"]

    model_config = ConfigDict(from_attributes=True)


class InvoiceAdjustmentResponse(InvoiceAdjustment):
    adjustment_id: int
    line_no: int
    source: Literal["ai", "manual"]


class InvoiceReviewResponse(BaseModel):
    invoice: InvoiceResponse
    items: list[InvoiceItemResponse]
    adjustments: list[InvoiceAdjustmentResponse] = []
    extraction: dict | None = None

#### For clerk correction or validation
class InvoiceItemCorrection(BaseModel):
    # Existing item: provide item_id
    # New item: leave item_id as None
    item_id: int | None = None

    line_no: int = Field(ge=1)
    item_name: str = Field(min_length=1, max_length=300)
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    line_total: Decimal | None = Field(default=None, ge=0)


class InvoiceCorrectionSubmit(BaseModel):
    invoice_number: str | None = Field(
        default=None,
        max_length=100
    )

    invoice_date: date | None = None
    due_date: date | None = None

    currency: str = Field(
        min_length=3,
        max_length=3
    )

    subtotal: Decimal | None = Field(default=None, ge=0)
    tax_amount: Decimal | None = Field(default=None, ge=0)
    total_amount: Decimal | None = Field(default=None, ge=0)

    # PO number printed on the invoice; None leaves it unchanged
    po_reference: str | None = Field(default=None, max_length=50)

    # Complete list of line items after clerk review
    items: list[InvoiceItemCorrection]

    # Complete list of discounts / charges / tax lines; None leaves them unchanged
    adjustments: list[InvoiceAdjustment] | None = Field(default=None, max_length=50)


class InvoiceSubmitRequest(BaseModel):
    """Optional body of POST /invoices/{id}/submit."""
    note: str | None = Field(default=None, max_length=2000)