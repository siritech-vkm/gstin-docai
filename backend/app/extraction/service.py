"""Read side of extraction: invoices of a document and AI cost per batch. Writes happen in pipeline.py."""

import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.documents.models import Document
from app.extraction.models import AiUsage, Invoice, InvoiceLineItem


def document_invoices(db: Session, document_id: uuid.UUID) -> list[tuple[Invoice, list[InvoiceLineItem]]]:
    """Invoices of a document in page order, each with its lines. The caller checks the document exists."""
    invoices = list(db.scalars(
        select(Invoice).where(Invoice.document_id == document_id)
        .order_by(Invoice.first_page, Invoice.last_page, Invoice.id)
    ))  # fmt: skip
    lines: dict[uuid.UUID, list[InvoiceLineItem]] = {i.id: [] for i in invoices}
    if invoices:
        for ln in db.scalars(
            select(InvoiceLineItem)
            .where(InvoiceLineItem.invoice_id.in_(lines))
            .order_by(InvoiceLineItem.line_no)
        ):
            lines[ln.invoice_id].append(ln)
    return [(i, lines[i.id]) for i in invoices]


def batch_costs(db: Session, batch_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[Decimal, bool]]:
    """(known cost in USD, whether every call had a price) per batch."""
    rows = db.execute(
        select(Document.batch_id, func.coalesce(func.sum(AiUsage.cost_usd), 0),
               func.bool_and(AiUsage.cost_usd.is_not(None)))
        .join(Document, Document.id == AiUsage.document_id)
        .where(Document.batch_id.in_(batch_ids))
        .group_by(Document.batch_id)
    )  # fmt: skip
    out: dict[uuid.UUID, tuple[Decimal, bool]] = {b: (Decimal(0), True) for b in batch_ids}
    for batch_id, total, complete in rows:
        out[batch_id] = (Decimal(total), bool(complete))
    return out
