from pydantic import BaseModel, Field

from app.schemas.vendor import VendorCreate


class BatchCreate(BaseModel):
    name: str | None = Field(default=None, max_length=200)


class ItemVendorAssign(BaseModel):
    vendor_id: int


class VendorFromSuggestion(BaseModel):
    """A vendor created from a (possibly edited) suggestion, assigned to these items."""
    vendor: VendorCreate
    item_ids: list[int] = Field(min_length=1, max_length=200)


class ConfirmItems(BaseModel):
    # None = every 'ready' item of the batch (at most CONFIRM_LIMIT per call)
    item_ids: list[int] | None = Field(default=None, max_length=200)
