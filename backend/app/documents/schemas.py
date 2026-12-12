import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.documents.models import DocumentStatus


class PageOut(BaseModel):
    n: int
    width: int
    height: int
    text_chars: int


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    batch_id: uuid.UUID
    parent_document_id: uuid.UUID | None
    duplicate_of_id: uuid.UUID | None
    original_filename: str
    mime: str | None
    size_bytes: int | None
    page_count: int | None
    pages: list[PageOut] | None
    status: DocumentStatus
    downloadable: bool = Field(description="The original passed the malware scan and can be downloaded")
    failure_code: str | None
    failure_detail: str | None
    version: int
    created_at: datetime
    updated_at: datetime


class UploadOut(BaseModel):
    """The uploaded file, plus one document per file when it was a ZIP."""

    created: bool  # False when this exact file was already uploaded to the batch
    documents: list[DocumentOut]


class BatchOut(BaseModel):
    id: uuid.UUID
    return_period_id: uuid.UUID
    total_bytes: int
    created_by: uuid.UUID
    created_at: datetime
    # Document counts by status. ZIP containers are not counted.
    counts: dict[DocumentStatus, int]
    # AI cost of the batch so far, in USD. `ai_cost_complete` is false when a model had no known price.
    ai_cost_usd: Decimal
    ai_cost_complete: bool
