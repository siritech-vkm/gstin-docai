"""Read side of extraction: invoices of a document and AI cost per batch. Writes happen in pipeline.py."""

import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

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


def document_costs(db: Session, document_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[Decimal, bool]]:
    """(known cost in USD, whether every call had a price) per document that has AI usage."""
    if not document_ids:
        return {}
    rows = db.execute(
        select(AiUsage.document_id, func.coalesce(func.sum(AiUsage.cost_usd), 0),
               func.bool_and(AiUsage.cost_usd.is_not(None)))
        .where(AiUsage.document_id.in_(document_ids))
        .group_by(AiUsage.document_id)
    )  # fmt: skip
    return {doc_id: (Decimal(total), bool(complete)) for doc_id, total, complete in rows}
