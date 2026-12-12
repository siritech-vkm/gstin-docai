import uuid
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class EvidenceOut(BaseModel):
    page: int | None
    quote: str | None
    source: str  # "model" or "qr"


class FlagOut(BaseModel):
    code: str
    field: str | None
    detail: str | None


class LineItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    line_no: int
    page: int | None
    confidence: str
    description: str | None
    hsn_sac: str | None
    quantity: Decimal | None
    unit: str | None
    unit_price: Decimal | None
    taxable_value: Decimal | None
    gst_rate: Decimal | None
    igst: Decimal | None
    cgst: Decimal | None
    sgst: Decimal | None
    cess: Decimal | None


class InvoiceOut(BaseModel):
    """Values as extracted, unreviewed. Money is a decimal string in JSON, never a float."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    first_page: int
    last_page: int
    doc_type: str | None
    doc_number: str | None
    doc_date: date | None
    supplier_gstin: str | None
    supplier_name: str | None
    recipient_gstin: str | None
    recipient_name: str | None
    place_of_supply: str | None
    reverse_charge: bool | None
    irn: str | None
    currency: str | None
    taxable_value: Decimal | None
    igst: Decimal | None
    cgst: Decimal | None
    sgst: Decimal | None
    cess: Decimal | None
    round_off: Decimal | None
    total_value: Decimal | None
    original_doc_number: str | None
    original_doc_date: date | None
    shipping_bill_number: str | None
    shipping_bill_date: date | None
    port_code: str | None
    field_confidence: dict[str, str]
    field_evidence: dict[str, EvidenceOut]
    flags: list[FlagOut]
    qr_present: bool
    review_status: str
    version: int
    line_items: list[LineItemOut]
