import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Annotated, BinaryIO
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Response, UploadFile
from fastapi.responses import StreamingResponse

from app.documents import service
from app.documents.models import Document, UploadBatch
from app.documents.schemas import BatchOut, DocumentOut, UploadOut
from app.documents.storage import CHUNK, Storage, get_storage
from app.extraction import service as extraction
from app.extraction.schemas import InvoiceOut, LineItemOut
from app.identity.deps import CanRead, CanWriteDocuments, Cfg, Db

router = APIRouter(tags=["documents"])
Store = Annotated[Storage, Depends(get_storage)]


def _batch_out(
    b: UploadBatch, counts: dict[str, int], cost: tuple[Decimal, bool] = (Decimal(0), True)
) -> BatchOut:
    return BatchOut(id=b.id, return_period_id=b.return_period_id, total_bytes=b.total_bytes,
                    created_by=b.created_by, created_at=b.created_at, counts=counts,  # type: ignore[arg-type]
                    ai_cost_usd=cost[0], ai_cost_complete=cost[1])  # fmt: skip


def _stream(f: BinaryIO) -> Iterator[bytes]:
    with f:
        while chunk := f.read(CHUNK):
            yield chunk


def _batch_costs(db: Db, batch_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[Decimal, bool]]:
    """AI cost per batch, from per-document costs: each module reads only its own tables."""
    docs = service.batch_document_ids(db, batch_ids)
    per_doc = extraction.document_costs(db, [d for ids in docs.values() for d in ids])
    out = {}
    for b, ids in docs.items():
        parts = [per_doc[d] for d in ids if d in per_doc]
        out[b] = (sum((c for c, _ in parts), Decimal(0)), all(ok for _, ok in parts))
    return out


@router.post("/periods/{period_id}/batches", response_model=BatchOut, status_code=201)
def create_batch(period_id: uuid.UUID, p: CanWriteDocuments, db: Db) -> BatchOut:
    b = service.create_batch(db, p, period_id)
    return _batch_out(b, {})


@router.get("/periods/{period_id}/batches", response_model=list[BatchOut])
def list_batches(period_id: uuid.UUID, _: CanRead, db: Db) -> list[BatchOut]:
    batches = service.list_batches(db, period_id)
    ids = [b.id for b in batches]
    counts, costs = service.batch_counts(db, ids), _batch_costs(db, ids)
    return [_batch_out(b, counts[b.id], costs[b.id]) for b in batches]


@router.get("/batches/{batch_id}", response_model=BatchOut)
def get_batch(batch_id: uuid.UUID, _: CanRead, db: Db) -> BatchOut:
    b = service.get_batch(db, batch_id)
    return _batch_out(b, service.batch_counts(db, [b.id])[b.id], _batch_costs(db, [b.id])[b.id])


@router.post(
    "/batches/{batch_id}/files",
    response_model=UploadOut,
    status_code=201,
    responses={200: {"model": UploadOut, "description": "This exact file was already in the batch"}},
)
def upload_file(
    batch_id: uuid.UUID,
    p: CanWriteDocuments,
    db: Db,
    settings: Cfg,
    storage: Store,
    response: Response,
    file: Annotated[UploadFile, File(description="One PDF, JPEG, PNG or ZIP file")],
) -> UploadOut:
    created, docs = service.upload(db, p, batch_id, filename=file.filename, src=file.file, settings=settings,
                                   storage=storage)  # fmt: skip
    if not created:
        response.status_code = 200
    return UploadOut(created=created, documents=[DocumentOut.model_validate(d) for d in docs])


@router.get("/batches/{batch_id}/documents", response_model=list[DocumentOut])
def list_documents(batch_id: uuid.UUID, _: CanRead, db: Db) -> list[Document]:
    return service.list_documents(db, batch_id)


@router.get("/documents/{document_id}", response_model=DocumentOut)
def get_document(document_id: uuid.UUID, _: CanRead, db: Db) -> Document:
    return service.get_document(db, document_id)


@router.post("/documents/{document_id}/retry", response_model=DocumentOut)
def retry_document(document_id: uuid.UUID, p: CanWriteDocuments, db: Db) -> Document:
    return service.retry(db, p, document_id)


@router.get(
    "/documents/{document_id}/content",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/octet-stream": {}}, "description": "The original file"}},
)
def document_content(document_id: uuid.UUID, p: CanRead, db: Db, storage: Store) -> StreamingResponse:
    d, f = service.open_original(db, p, document_id, storage)
    # Always a download, never rendered inline: client files are untrusted (architecture doc §8.2).
    disposition = f"attachment; filename*=UTF-8''{quote(d.original_filename.rsplit('/', 1)[-1])}"
    return StreamingResponse(_stream(f), media_type="application/octet-stream",
                             headers={"Content-Disposition": disposition})  # fmt: skip


@router.get(
    "/documents/{document_id}/pages/{n}",
    response_class=StreamingResponse,
    responses={200: {"content": {"image/png": {}}, "description": "Page n, rendered as PNG"}},
)
def document_page(document_id: uuid.UUID, n: int, _: CanRead, db: Db, storage: Store) -> StreamingResponse:
    f = service.open_page(db, document_id, n, storage)
    return StreamingResponse(_stream(f), media_type="image/png")


@router.get("/documents/{document_id}/invoices", response_model=list[InvoiceOut])
def document_invoices(document_id: uuid.UUID, _: CanRead, db: Db) -> list[InvoiceOut]:
    """Invoices extracted from the document, in page order. Empty until the document is `extracted`."""
    service.get_document(db, document_id)  # 404 for unknown and cross-tenant ids
    return [
        InvoiceOut.model_validate(
            {**{c: getattr(inv, c) for c in InvoiceOut.model_fields if hasattr(inv, c)},
             "qr_present": inv.qr is not None,
             "line_items": [LineItemOut.model_validate(ln) for ln in lines]}
        )
        for inv, lines in extraction.document_invoices(db, document_id)
    ]  # fmt: skip
