import uuid
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, TimestampMixin


class DocumentStatus(StrEnum):
    """Architecture doc §2 state machine. M4 adds the review states after `extracted`."""

    UPLOADED = "uploaded"  # stored; waiting for the malware scan and page preparation
    QUEUED = "queued"  # scanned and prepared; waiting for extraction
    PROCESSING = "processing"  # being read by the AI extraction
    EXTRACTED = "extracted"  # invoices extracted; waiting for review
    FAILED = "failed"  # cannot be processed as is; may be retried
    REJECTED = "rejected"  # refused for good (malware, unsupported entry in a ZIP)
    DUPLICATE = "duplicate"  # same content already uploaded for this registration; not processed
    EXPANDED = "expanded"  # a ZIP container; its files are separate documents


RETRYABLE = frozenset({DocumentStatus.FAILED, DocumentStatus.DUPLICATE})


class UploadBatch(IdMixin, TimestampMixin, Base):
    __tablename__ = "upload_batches"
    __table_args__ = (
        UniqueConstraint("firm_id", "id", name="uq_upload_batches_firm_id_id"),
        ForeignKeyConstraint(
            ["firm_id", "return_period_id"],
            ["return_periods.firm_id", "return_periods.id"],
            name="fk_upload_batches_return_period",
        ),
        ForeignKeyConstraint(
            ["firm_id", "registration_id"],
            ["gst_registrations.firm_id", "gst_registrations.id"],
            name="fk_upload_batches_registration",
        ),
        ForeignKeyConstraint(
            ["firm_id", "created_by"], ["users.firm_id", "users.id"], name="fk_upload_batches_user"
        ),
    )

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"), index=True)
    return_period_id: Mapped[uuid.UUID] = mapped_column(index=True)
    registration_id: Mapped[uuid.UUID] = mapped_column()
    total_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    created_by: Mapped[uuid.UUID] = mapped_column()


class Document(IdMixin, TimestampMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("firm_id", "id", name="uq_documents_firm_id_id"),
        ForeignKeyConstraint(
            ["firm_id", "batch_id"],
            ["upload_batches.firm_id", "upload_batches.id"],
            name="fk_documents_batch",
        ),
        ForeignKeyConstraint(
            ["firm_id", "parent_document_id"],
            ["documents.firm_id", "documents.id"],
            name="fk_documents_parent",
        ),
        ForeignKeyConstraint(
            ["firm_id", "duplicate_of_id"],
            ["documents.firm_id", "documents.id"],
            name="fk_documents_duplicate_of",
        ),
        ForeignKeyConstraint(
            ["firm_id", "uploaded_by"], ["users.firm_id", "users.id"], name="fk_documents_user"
        ),
        Index("ix_documents_registration_sha256", "registration_id", "sha256"),
        # Upload idempotency: one top-level document per file content per batch.
        Index("uq_documents_batch_sha256_top", "batch_id", "sha256", unique=True,
              postgresql_where=text("parent_document_id IS NULL")),
        Index("ix_documents_parent_document_id", "parent_document_id",
              postgresql_where=text("parent_document_id IS NOT NULL")),
    )  # fmt: skip

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"), index=True)
    batch_id: Mapped[uuid.UUID] = mapped_column(index=True)
    # Denormalised from the batch for duplicate detection per registration.
    registration_id: Mapped[uuid.UUID] = mapped_column()
    return_period_id: Mapped[uuid.UUID] = mapped_column()
    parent_document_id: Mapped[uuid.UUID | None] = mapped_column()
    duplicate_of_id: Mapped[uuid.UUID | None] = mapped_column()
    original_filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str | None] = mapped_column(Text)  # None for refused ZIP entries
    sha256: Mapped[str | None] = mapped_column(String(64))
    mime: Mapped[str | None] = mapped_column(String(50))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    page_count: Mapped[int | None] = mapped_column(Integer)
    # [{"n", "width", "height", "text_chars"}]: layout facts only, never page text.
    pages: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20))
    failure_code: Mapped[str | None] = mapped_column(String(50))
    failure_detail: Mapped[str | None] = mapped_column(String(500))
    scan_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    uploaded_by: Mapped[uuid.UUID] = mapped_column()
    # Bumped on every retry; part of the job idempotency key.
    version: Mapped[int] = mapped_column(Integer, default=1)

    @property
    def downloadable(self) -> bool:
        """Only originals the malware scan passed. Never unscanned files, flagged files or ZIP containers
        (their entries are scanned and downloadable one by one)."""
        return (
            self.storage_key is not None
            and self.status not in (DocumentStatus.REJECTED.value, DocumentStatus.EXPANDED.value)
            and bool(self.scan_result and self.scan_result.get("clean") is True)
        )
