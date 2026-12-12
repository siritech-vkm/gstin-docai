import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, TimestampMixin


class RunMethod(StrEnum):
    QR = "qr"
    TEXT_LLM = "text_llm"
    VISION_LLM = "vision_llm"


class RunStatus(StrEnum):
    SUCCEEDED = "succeeded"
    INVALID = "invalid"  # the reply did not match the schema
    FAILED = "failed"  # refused, truncated or rejected by the provider


class ExtractionRun(IdMixin, Base):
    """One attempt at reading a document. Immutable: the app role may only INSERT and SELECT.

    `raw_output` is the reply exactly as received; the original extracted values live here for good.
    """

    __tablename__ = "extraction_runs"
    __table_args__ = (
        UniqueConstraint("firm_id", "id", name="uq_extraction_runs_firm_id_id"),
        ForeignKeyConstraint(["firm_id", "document_id"], ["documents.firm_id", "documents.id"],
                             name="fk_extraction_runs_document"),
    )  # fmt: skip

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"), index=True)
    document_id: Mapped[uuid.UUID] = mapped_column(index=True)
    document_version: Mapped[int] = mapped_column(Integer)
    method: Mapped[str] = mapped_column(String(20))
    provider: Mapped[str | None] = mapped_column(String(30))
    model: Mapped[str | None] = mapped_column(String(100))  # the model that served the reply
    prompt_version: Mapped[str | None] = mapped_column(String(30))
    schema_version: Mapped[str | None] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20))
    error_code: Mapped[str | None] = mapped_column(String(50))
    error_detail: Mapped[str | None] = mapped_column(String(500))
    raw_output: Mapped[Any] = mapped_column(JSONB, nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(100))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AiUsage(IdMixin, Base):
    """Tokens and cost of one model in one run. Append-only."""

    __tablename__ = "ai_usage"
    __table_args__ = (
        ForeignKeyConstraint(["firm_id", "extraction_run_id"], ["extraction_runs.firm_id", "extraction_runs.id"],
                             name="fk_ai_usage_run"),
    )  # fmt: skip

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"), index=True)
    extraction_run_id: Mapped[uuid.UUID] = mapped_column(index=True)
    document_id: Mapped[uuid.UUID] = mapped_column(index=True)  # denormalised for per-batch cost
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(100))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cache_read_tokens: Mapped[int] = mapped_column(Integer)
    cache_write_tokens: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))  # None: model not in the price table
    latency_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ReviewStatus(StrEnum):
    UNREVIEWED = "unreviewed"


class Invoice(IdMixin, TimestampMixin, Base):
    """Current values of one extracted document (invoice, credit or debit note). Edited in M4."""

    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("firm_id", "id", name="uq_invoices_firm_id_id"),
        ForeignKeyConstraint(["firm_id", "document_id"], ["documents.firm_id", "documents.id"],
                             name="fk_invoices_document"),
        ForeignKeyConstraint(["firm_id", "return_period_id"], ["return_periods.firm_id", "return_periods.id"],
                             name="fk_invoices_return_period"),
        ForeignKeyConstraint(["firm_id", "source_run_id"], ["extraction_runs.firm_id", "extraction_runs.id"],
                             name="fk_invoices_source_run"),
    )  # fmt: skip

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"), index=True)
    return_period_id: Mapped[uuid.UUID] = mapped_column(index=True)
    document_id: Mapped[uuid.UUID] = mapped_column(index=True)
    source_run_id: Mapped[uuid.UUID] = mapped_column()
    first_page: Mapped[int] = mapped_column(Integer)
    last_page: Mapped[int] = mapped_column(Integer)
    doc_type: Mapped[str | None] = mapped_column(String(20))
    doc_number: Mapped[str | None] = mapped_column(Text)
    doc_date: Mapped[date | None] = mapped_column(Date)
    supplier_gstin: Mapped[str | None] = mapped_column(Text)
    supplier_name: Mapped[str | None] = mapped_column(Text)
    recipient_gstin: Mapped[str | None] = mapped_column(Text)
    recipient_name: Mapped[str | None] = mapped_column(Text)
    place_of_supply: Mapped[str | None] = mapped_column(Text)
    reverse_charge: Mapped[bool | None] = mapped_column(Boolean)
    irn: Mapped[str | None] = mapped_column(Text)
    currency: Mapped[str | None] = mapped_column(Text)
    taxable_value: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    igst: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    cgst: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    sgst: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    cess: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    round_off: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    total_value: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    original_doc_number: Mapped[str | None] = mapped_column(Text)
    original_doc_date: Mapped[date | None] = mapped_column(Date)
    shipping_bill_number: Mapped[str | None] = mapped_column(Text)
    shipping_bill_date: Mapped[date | None] = mapped_column(Date)
    port_code: Mapped[str | None] = mapped_column(Text)
    field_confidence: Mapped[dict[str, str]] = mapped_column(JSONB)
    field_evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)
    flags: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    qr: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    review_status: Mapped[str] = mapped_column(String(20), default=ReviewStatus.UNREVIEWED.value)
    version: Mapped[int] = mapped_column(Integer, default=1)


class InvoiceLineItem(IdMixin, Base):
    __tablename__ = "invoice_line_items"
    __table_args__ = (
        UniqueConstraint("invoice_id", "line_no", name="uq_invoice_line_items_invoice_line"),
        ForeignKeyConstraint(["firm_id", "invoice_id"], ["invoices.firm_id", "invoices.id"],
                             name="fk_invoice_line_items_invoice"),
    )  # fmt: skip

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"), index=True)
    invoice_id: Mapped[uuid.UUID] = mapped_column(index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    page: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[str] = mapped_column(String(10))
    description: Mapped[str | None] = mapped_column(Text)
    hsn_sac: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    unit: Mapped[str | None] = mapped_column(Text)
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    taxable_value: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    gst_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    igst: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    cgst: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    sgst: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    cess: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
