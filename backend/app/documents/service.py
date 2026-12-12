"""Upload batches and documents: intake, duplicate detection, retry and content access."""

import logging
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.clients import service as clients
from app.core.config import Settings
from app.core.errors import AppError, conflict, not_found
from app.core.ids import uuid7
from app.documents import intake, pipeline
from app.documents.models import RETRYABLE, Document, DocumentStatus, UploadBatch
from app.documents.storage import Storage, StorageError, key_for
from app.extraction.pipeline import enqueue_extract
from app.identity.service import Principal

log = logging.getLogger(__name__)
_NOT_ORIGINALS = (DocumentStatus.REJECTED, DocumentStatus.DUPLICATE, DocumentStatus.EXPANDED)


# --- batches ---


def create_batch(db: Session, p: Principal, period_id: uuid.UUID) -> UploadBatch:
    period = clients.get_period(db, period_id)
    b = UploadBatch(firm_id=p.firm_id, return_period_id=period.id, registration_id=period.registration_id,
                    total_bytes=0, created_by=p.user_id)  # fmt: skip
    db.add(b)
    db.flush()
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="batch.created",
                 entity_type="upload_batch", entity_id=b.id, meta={"return_period_id": str(period.id)})  # fmt: skip
    db.commit()
    return b


def get_batch(db: Session, batch_id: uuid.UUID, *, lock: bool = False) -> UploadBatch:
    b = db.get(UploadBatch, batch_id, with_for_update=lock)
    if b is None:
        raise not_found("Upload batch")
    return b


def batch_counts(db: Session, batch_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, int]]:
    rows = db.execute(
        select(Document.batch_id, Document.status, func.count())
        .where(Document.batch_id.in_(batch_ids), Document.status != DocumentStatus.EXPANDED.value)
        .group_by(Document.batch_id, Document.status)
    )
    out: dict[uuid.UUID, dict[str, int]] = {b: {} for b in batch_ids}
    for batch_id, status, n in rows:
        out[batch_id][status] = n
    return out


def list_batches(db: Session, period_id: uuid.UUID) -> list[UploadBatch]:
    clients.get_period(db, period_id)
    stmt = (
        select(UploadBatch)
        .where(UploadBatch.return_period_id == period_id)
        .order_by(UploadBatch.created_at.desc(), UploadBatch.id.desc())
    )
    return list(db.scalars(stmt))


# --- documents ---


def list_documents(db: Session, batch_id: uuid.UUID) -> list[Document]:
    get_batch(db, batch_id)
    return list(
        db.scalars(
            select(Document).where(Document.batch_id == batch_id).order_by(Document.created_at, Document.id)
        )
    )


def get_document(db: Session, document_id: uuid.UUID, *, lock: bool = False) -> Document:
    d = db.get(Document, document_id, with_for_update=lock)
    if d is None:
        raise not_found("Document")
    return d


def _children(db: Session, parent_id: uuid.UUID) -> list[Document]:
    return list(
        db.scalars(
            select(Document)
            .where(Document.parent_document_id == parent_id)
            .order_by(Document.created_at, Document.id)
        )
    )


def _first_original(db: Session, registration_id: uuid.UUID, sha256: str) -> uuid.UUID | None:
    """The earliest processable document with the same content for this registration."""
    return db.scalar(
        select(Document.id)
        .where(
            Document.registration_id == registration_id,
            Document.sha256 == sha256,
            Document.storage_key.is_not(None),
            Document.status.not_in([s.value for s in _NOT_ORIGINALS]),
        )
        .order_by(Document.created_at, Document.id)
        .limit(1)
    )


@dataclass
class _Planned:
    doc: Document
    src: Path | None  # file to store, if any


def _limits(s: Settings) -> intake.ZipLimits:
    return intake.ZipLimits(
        max_entries=s.zip_max_entries,
        max_total_bytes=s.zip_max_uncompressed_mb * 1024 * 1024,
        max_entry_bytes=s.upload_max_file_bytes,
        max_ratio=s.zip_max_ratio,
    )


def upload(
    db: Session,
    p: Principal,
    batch_id: uuid.UUID,
    *,
    filename: str | None,
    src: BinaryIO,
    settings: Settings,
    storage: Storage,
) -> tuple[bool, list[Document]]:
    """Store one uploaded file (expanding a ZIP) and queue its documents. Idempotent per (batch, sha256).

    Returns (created, documents). Heavy work (hashing, expansion, storage writes) runs before the
    batch row is locked, so concurrent uploads to one batch only serialise for the final insert.
    """
    batch = get_batch(db, batch_id)
    # Copy what is needed, then end the transaction for the slow part. Reading an attribute after rollback
    # would silently start a new one (rollback expires loaded objects), so only these locals are used below.
    b_id, reg_id, period_id = batch.id, batch.registration_id, batch.return_period_id
    db.rollback()

    with tempfile.TemporaryDirectory(prefix="gstin-upload-") as tmp:
        work = Path(tmp)
        too_large = AppError(413, "FILE_TOO_LARGE", f"Files may be at most {settings.upload_max_file_mb} MB")
        top = intake.spool(
            src, work / "upload", max_bytes=settings.upload_max_file_bytes, too_large=too_large
        )
        if top.size == 0:
            raise AppError(400, "EMPTY_FILE", "The file is empty")
        mime = intake.sniff(top.head)
        if mime is None:
            raise AppError(415, "UNSUPPORTED_TYPE", f"Supported types: {intake.SUPPORTED_HINT}")

        existing = db.scalar(
            select(Document).where(
                Document.batch_id == b_id,
                Document.sha256 == top.sha256,
                Document.parent_document_id.is_(None),
            )
        )
        if existing is not None:
            return False, [existing, *_children(db, existing.id)]
        db.rollback()  # end the read's transaction before expansion and storage writes

        name = intake.clean_filename(filename)
        entries = intake.expand_zip(top.path, work, _limits(settings)) if mime == intake.ZIP else []

        base = dict(firm_id=p.firm_id, batch_id=b_id, registration_id=reg_id,
                    return_period_id=period_id, uploaded_by=p.user_id, version=1)  # fmt: skip
        top_id = uuid7()
        top_doc = Document(id=top_id, original_filename=name, sha256=top.sha256, mime=mime, size_bytes=top.size,
                           storage_key=key_for(p.firm_id, top_id, "original"),
                           status=(DocumentStatus.EXPANDED if mime == intake.ZIP else DocumentStatus.UPLOADED).value,
                           **base)  # fmt: skip
        planned = [_Planned(top_doc, top.path)]
        for e in entries:
            cid = uuid7()
            child = Document(id=cid, parent_document_id=top_id, original_filename=e.name, mime=e.mime, **base)
            if e.spooled is None:
                child.status = DocumentStatus.REJECTED.value
                child.failure_code, child.failure_detail = e.reject_code, e.reject_message
                planned.append(_Planned(child, None))
            else:
                child.sha256, child.size_bytes = e.spooled.sha256, e.spooled.size
                child.storage_key = key_for(p.firm_id, cid, "original")
                child.status = DocumentStatus.UPLOADED.value
                planned.append(_Planned(child, e.spooled.path))

        stored: list[str] = []
        try:
            for item in planned:
                if item.src is not None and item.doc.storage_key:
                    storage.put_file(item.doc.storage_key, item.src)
                    stored.append(item.doc.storage_key)
            return True, _commit_upload(db, p, b_id, planned, top.size, settings)
        except BaseException as exc:
            db.rollback()
            for key in stored:
                try:
                    storage.delete(key)
                except (OSError, StorageError):
                    log.warning("could not remove orphaned object after failed upload", extra={"key": key})
            if isinstance(exc, IntegrityError) and getattr(exc.orig, "sqlstate", None) == "23505":
                # The same file was uploaded concurrently to this batch: return the winner's documents.
                winner = db.scalar(
                    select(Document).where(Document.batch_id == b_id, Document.sha256 == top.sha256,
                                           Document.parent_document_id.is_(None))
                )  # fmt: skip
                if winner is not None:
                    return False, [winner, *_children(db, winner.id)]
            raise


def _commit_upload(
    db: Session, p: Principal, batch_id: uuid.UUID, planned: list[_Planned], size: int, s: Settings
) -> list[Document]:
    batch = get_batch(db, batch_id, lock=True)
    if batch.total_bytes + size > s.upload_max_batch_mb * 1024 * 1024:
        raise AppError(
            413, "BATCH_TOO_LARGE", f"A batch may hold at most {s.upload_max_batch_mb} MB. Start a new batch"
        )
    batch.total_bytes += size
    # Serialise duplicate detection per registration, so two concurrent uploads of the same file to
    # different batches cannot both be treated as originals.
    db.execute(
        text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"dedupe:{batch.registration_id}"},
    )
    seen: dict[str, uuid.UUID] = {}
    docs = [item.doc for item in planned]
    for d in docs:
        if d.status != DocumentStatus.UPLOADED.value or d.sha256 is None:
            continue
        original = seen.get(d.sha256) or _first_original(db, batch.registration_id, d.sha256)
        if original is not None:
            d.status, d.duplicate_of_id = DocumentStatus.DUPLICATE.value, original
        else:
            seen[d.sha256] = d.id
    db.add(docs[0])
    db.flush()  # the parent row must exist before children reference it
    db.add_all(docs[1:])
    db.flush()
    for d in docs:
        if d.status == DocumentStatus.UPLOADED.value:
            pipeline.enqueue_prepare(db, d)
    statuses: dict[str, int] = {}
    for d in docs[1:] if len(docs) > 1 else docs:
        statuses[d.status] = statuses.get(d.status, 0) + 1
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="document.uploaded",
                 entity_type="document", entity_id=docs[0].id,
                 meta={"batch_id": str(batch.id), "mime": docs[0].mime, "size_bytes": size,
                       "documents": statuses})  # fmt: skip
    db.commit()
    return docs


def retry(db: Session, p: Principal, document_id: uuid.UUID) -> Document:
    """Queue a failed document again, or process a duplicate anyway."""
    d = get_document(db, document_id, lock=True)
    if DocumentStatus(d.status) not in RETRYABLE or d.storage_key is None:
        raise conflict("DOCUMENT_NOT_RETRYABLE", "Only failed or duplicate documents can be retried")
    before = d.status
    d.failure_code = d.failure_detail = None
    d.version += 1
    # Pages are set only once preparation succeeded: a failure after that point (extraction) skips
    # straight back to extraction instead of scanning and rendering again.
    prepared = before == DocumentStatus.FAILED.value and d.pages is not None
    d.status = (DocumentStatus.QUEUED if prepared else DocumentStatus.UPLOADED).value
    db.flush()
    if prepared:
        enqueue_extract(db, d)
    else:
        pipeline.enqueue_prepare(db, d)
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="document.retried",
                 entity_type="document", entity_id=d.id, meta={"from_status": before})  # fmt: skip
    db.commit()
    return d


def open_original(
    db: Session, p: Principal, document_id: uuid.UUID, storage: Storage
) -> tuple[Document, BinaryIO]:
    d = get_document(db, document_id)
    if d.storage_key is None:
        raise not_found("Document content")
    if not d.downloadable:
        raise conflict("NOT_DOWNLOADABLE", "Only files that passed the malware scan can be downloaded")
    try:
        f = storage.open(d.storage_key)
    except StorageError as exc:
        log.error("stored original missing", extra={"document_id": str(d.id)})
        raise not_found("Document content") from exc
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="document.downloaded",
                 entity_type="document", entity_id=d.id)  # fmt: skip
    db.commit()
    return d, f


def open_page(db: Session, document_id: uuid.UUID, n: int, storage: Storage) -> BinaryIO:
    d = get_document(db, document_id)
    if d.page_count is None or not 1 <= n <= d.page_count:
        raise not_found("Page")
    try:
        return storage.open(key_for(d.firm_id, d.id, f"pages/{n}.png"))
    except StorageError as exc:
        raise not_found("Page") from exc


# --- firm-wide progress (dashboard) ---

IN_FLIGHT = frozenset({DocumentStatus.UPLOADED, DocumentStatus.QUEUED, DocumentStatus.PROCESSING})
COMPLETED = frozenset({DocumentStatus.EXTRACTED})
ATTENTION = frozenset({DocumentStatus.FAILED, DocumentStatus.REJECTED, DocumentStatus.DUPLICATE})


def period_activity(db: Session, limit: int) -> list[tuple[uuid.UUID, dict[str, int], datetime]]:
    """Periods with documents, most recently active first: (period id, counts by status, last change)."""
    last = func.max(Document.updated_at)
    recent = (
        select(Document.return_period_id, last.label("last"))
        .where(Document.status != DocumentStatus.EXPANDED.value)
        .group_by(Document.return_period_id)
        .order_by(last.desc(), Document.return_period_id)
        .limit(limit)
        .subquery()
    )
    rows = db.execute(
        select(Document.return_period_id, Document.status, func.count(), recent.c.last)
        .join(recent, recent.c.return_period_id == Document.return_period_id)
        .where(Document.status != DocumentStatus.EXPANDED.value)
        .group_by(Document.return_period_id, Document.status, recent.c.last)
    )
    out: dict[uuid.UUID, tuple[dict[str, int], datetime]] = {}
    for pid, status, n, ts in rows:
        out.setdefault(pid, ({}, ts))[0][status] = n
    return sorted(((pid, c, ts) for pid, (c, ts) in out.items()), key=lambda r: (r[2], r[0]), reverse=True)


def status_totals(db: Session) -> dict[str, int]:
    rows = db.execute(
        select(Document.status, func.count())
        .where(Document.status != DocumentStatus.EXPANDED.value)
        .group_by(Document.status)
    )
    return {s: n for s, n in rows}


def batch_document_ids(db: Session, batch_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Document ids per batch (every batch in the input appears, possibly with none)."""
    out: dict[uuid.UUID, list[uuid.UUID]] = {b: [] for b in batch_ids}
    if batch_ids:
        for batch_id, doc_id in db.execute(
            select(Document.batch_id, Document.id).where(Document.batch_id.in_(batch_ids))
        ):
            out[batch_id].append(doc_id)
    return out
