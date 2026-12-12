"""Background processing of a document: malware scan, then page preparation (architecture doc §6.1).

One job kind, `document.prepare`, takes a document from `uploaded` to `queued` and enqueues
`document.extract` (app/extraction/pipeline.py) in the same transaction. Or it ends in `rejected` (malware)
or `failed` (encrypted, damaged, too many pages...).

The job does its slow work without holding row locks, then locks the document and re-checks that it is
still the same attempt (`status` and `version`) before writing. A stale or duplicate job is a no-op.
"""

import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.audit import service as audit
from app.core.config import Settings
from app.documents import render as render_script
from app.documents.models import Document, DocumentStatus
from app.documents.scanner import Scanner, ScannerUnavailable
from app.documents.storage import Storage, download, key_for
from app.extraction.pipeline import enqueue_extract
from app.jobs import service as jobs
from app.jobs.models import Job

log = logging.getLogger(__name__)
KIND_PREPARE = "document.prepare"
# Backoff 10s, 20s, 40s ... capped at 10 min: about 20 minutes in total, enough to ride out a clamd
# restart or signature reload before the document is marked failed.
PREPARE_MAX_ATTEMPTS = 8
RENDER_MEMORY_BYTES = 2 * 1024**3
RENDER_MAX_PIXELS = 80_000_000  # ~ a 10,000 x 8,000 photo; larger is refused as a decompression bomb


class TransientError(Exception):
    """The job may succeed later (scanner down, storage hiccup). The worker retries with backoff."""


def enqueue_prepare(db: Session, d: Document) -> None:
    jobs.enqueue(db, firm_id=d.firm_id, kind=KIND_PREPARE, idempotency_key=f"{KIND_PREPARE}:{d.id}:{d.version}",
                 payload={"document_id": str(d.id), "version": d.version}, max_attempts=PREPARE_MAX_ATTEMPTS)  # fmt: skip


# --- child-process rendering ---


@dataclass(frozen=True)
class RenderResult:
    ok: bool
    pages: list[dict[str, Any]] = field(default_factory=list)
    code: str | None = None
    message: str | None = None


def run_render(src: Path, mime: str, out: Path, s: Settings) -> RenderResult:
    req = {"src": str(src), "out": str(out), "mime": mime, "max_pages": s.max_pages_per_document,
           "long_edge": s.render_long_edge_px, "max_pixels": RENDER_MAX_PIXELS,
           "cpu_seconds": s.render_timeout_seconds, "memory_bytes": RENDER_MEMORY_BYTES}  # fmt: skip
    # -I: isolated mode. The script imports nothing from `app`, and the current folder is not on sys.path.
    argv = [sys.executable, "-I", render_script.__file__, json.dumps(req)]
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C.UTF-8"}
    try:
        proc = subprocess.run(
            argv, capture_output=True, timeout=s.render_timeout_seconds, env=env, check=False
        )
    except subprocess.TimeoutExpired:
        return RenderResult(False, code="PROCESSING_TIMEOUT", message="The file took too long to process")
    if proc.returncode != 0:
        log.warning("render child exited abnormally", extra={"returncode": proc.returncode})
        return RenderResult(False, code="PROCESSING_CRASHED", message="The file could not be processed")
    try:
        result = json.loads(proc.stdout.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        return RenderResult(False, code="PROCESSING_CRASHED", message="The file could not be processed")
    if not result.get("ok"):
        return RenderResult(False, code=str(result["code"]), message=str(result["message"]))
    pages = result["pages"]
    if not pages or any(not (out / f"{pg['n']}.png").is_file() for pg in pages):
        return RenderResult(False, code="PROCESSING_CRASHED", message="The file could not be processed")
    return RenderResult(True, pages=pages)


# --- the job ---


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _current(db: Session, job: Job, *, lock: bool) -> Document | None:
    """The document if this job is still its live attempt, else None (stale/duplicate job)."""
    d = db.get(Document, job.payload["document_id"], with_for_update=lock, populate_existing=True)
    if d is None or d.status != DocumentStatus.UPLOADED.value or d.version != job.payload["version"]:
        return None
    return d


def _finish(db: Session, d: Document, status: DocumentStatus, *, code: str | None = None,
            detail: str | None = None) -> None:  # fmt: skip
    d.status, d.failure_code, d.failure_detail = status.value, code, detail
    action = {DocumentStatus.QUEUED: "document.prepared", DocumentStatus.REJECTED: "document.rejected"}.get(
        status, "document.failed"
    )
    meta = {"code": code} if code else {"page_count": d.page_count}
    audit.record(db, firm_id=d.firm_id, actor_user_id=None, action=action, entity_type="document",
                 entity_id=d.id, meta=meta)  # fmt: skip


def run_prepare(db: Session, job: Job, *, settings: Settings, storage: Storage, scanner: Scanner) -> None:
    d = _current(db, job, lock=False)
    if d is None:
        return
    assert d.storage_key and d.mime and d.sha256
    key, mime, sha = d.storage_key, d.mime, d.sha256
    firm_id, doc_id = d.firm_id, d.id
    # No transaction is held open during the scan and rendering. Only the locals above are used until the
    # document is locked again: reading `d` after rollback would silently open a new transaction.
    db.rollback()

    with tempfile.TemporaryDirectory(prefix="gstin-prepare-") as tmp:
        work = Path(tmp)
        src, out = work / "original", work / "pages"
        out.mkdir()
        try:
            download(storage, key, src)
        except OSError as exc:
            raise TransientError("storage read failed") from exc
        integrity_ok = _sha256(src) == sha

        verdict = render = None
        if integrity_ok:
            verdict = scanner.scan(src)  # ScannerUnavailable propagates: retried
            if verdict.clean:
                render = run_render(src, mime, out, settings)
                if render.ok:
                    try:
                        for pg in render.pages:
                            n = pg["n"]
                            storage.put_file(key_for(firm_id, doc_id, f"pages/{n}.png"), out / f"{n}.png")
                            txt = out / f"{n}.txt"
                            if txt.is_file():
                                storage.put_file(key_for(firm_id, doc_id, f"pages/{n}.txt"), txt)
                    except OSError as exc:
                        raise TransientError("storage write failed") from exc

    d = _current(db, job, lock=True)
    if d is None:
        return
    if not integrity_ok:
        log.error("stored original does not match its sha256", extra={"document_id": str(d.id)})
        _finish(db, d, DocumentStatus.FAILED, code="STORAGE_INTEGRITY",
                detail="The stored file is damaged. Upload it again")  # fmt: skip
        return
    assert verdict is not None
    d.scan_result = {"scanner": verdict.scanner, "clean": verdict.clean, "signature": verdict.signature}
    if not verdict.clean:
        _finish(db, d, DocumentStatus.REJECTED, code="MALWARE_DETECTED",
                detail="The malware scanner flagged this file. It will not be processed")  # fmt: skip
        return
    assert render is not None
    if not render.ok:
        _finish(db, d, DocumentStatus.FAILED, code=render.code, detail=render.message)
        return
    d.pages = render.pages
    d.page_count = len(render.pages)
    _finish(db, d, DocumentStatus.QUEUED)
    enqueue_extract(db, d)


def give_up_prepare(db: Session, job: Job, error: BaseException) -> None:
    """Called once retries are exhausted. Leaves the document retryable by a user."""
    d = _current(db, job, lock=True)
    if d is None:
        return
    code = "SCANNER_UNAVAILABLE" if isinstance(error, ScannerUnavailable) else "PROCESSING_FAILED"
    _finish(db, d, DocumentStatus.FAILED, code=code,
            detail="Processing failed repeatedly. Try again later, or contact support if it persists")  # fmt: skip
