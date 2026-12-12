"""The `document.extract` job: from `queued` (pages prepared) to `extracted` or `failed` (architecture doc §6.1).

1. Mark the document `processing` and commit. No lock is held during model calls.
2. Decode signed e-invoice QR codes from the page images (deterministic).
3. One model call: page text when every page has a usable text layer, otherwise page images. A text call
   that finds no invoice is repeated once with images (the text layer may be unusable).
4. Parse strictly and run the deterministic checks. When the reply fails the schema or the arithmetic and an
   escalation model is configured, call it once.
5. Lock the document, re-check it is still this attempt, write invoices and set `extracted`.

Every model call is committed as an immutable `extraction_runs` row with its `ai_usage` before anything else
happens, so money spent is recorded even if the job later fails or is retried.
"""

import json
import logging
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.audit import service as audit
from app.core.config import Settings
from app.documents.models import Document, DocumentStatus
from app.documents.storage import Storage, download, key_for
from app.extraction import checks, qr, schema
from app.extraction.models import AiUsage, ExtractionRun, Invoice, InvoiceLineItem, RunMethod, RunStatus
from app.extraction.pricing import cost_usd
from app.extraction.provider import (
    PROMPT_VERSION,
    ExtractionProvider,
    ExtractionRequest,
    Mode,
    Page,
    ProviderFailed,
    ProviderTransient,
)
from app.jobs import service as jobs
from app.jobs.models import Job

log = logging.getLogger(__name__)
KIND_EXTRACT = "document.extract"
# Backoff 10s ... 160s: about 5 minutes, enough to ride out rate limits and short outages.
EXTRACT_MAX_ATTEMPTS = 6
ACTIVE = (DocumentStatus.QUEUED.value, DocumentStatus.PROCESSING.value)


class TransientError(Exception):
    """Retry later with backoff (storage hiccup, AI service unavailable)."""


def enqueue_extract(db: Session, d: Document) -> None:
    jobs.enqueue(db, firm_id=d.firm_id, kind=KIND_EXTRACT, idempotency_key=f"{KIND_EXTRACT}:{d.id}:{d.version}",
                 payload={"document_id": str(d.id), "version": d.version}, max_attempts=EXTRACT_MAX_ATTEMPTS)  # fmt: skip


def _current(db: Session, job: Job, *, lock: bool) -> Document | None:
    d = db.get(Document, job.payload["document_id"], with_for_update=lock, populate_existing=True)
    if d is None or d.status not in ACTIVE or d.version != job.payload["version"]:
        return None
    return d


def _now() -> datetime:
    return datetime.now(UTC)


def _fail(db: Session, d: Document, code: str, detail: str) -> None:
    d.status, d.failure_code, d.failure_detail = DocumentStatus.FAILED.value, code, detail
    audit.record(db, firm_id=d.firm_id, actor_user_id=None, action="document.failed", entity_type="document",
                 entity_id=d.id, meta={"code": code})  # fmt: skip


def choose_mode(pages: list[Page], min_text_chars: int) -> Mode:
    """Text when every page has a usable text layer; otherwise images for the whole document."""
    return "text" if all(p.text and len(p.text.strip()) >= min_text_chars for p in pages) else "vision"


@dataclass
class Attempt:
    run_id: Any
    invoices: list[checks.Invoice] | None  # None: no valid reply


class Extractor:
    def __init__(self, db: Session, d: Document, settings: Settings, provider: ExtractionProvider,
                 pages: list[Page], qrs: list[qr.EInvoiceQr]) -> None:  # fmt: skip
        self.db, self.settings, self.provider, self.pages, self.qrs = db, settings, provider, pages, qrs
        self.firm_id, self.document_id, self.version = d.firm_id, d.id, d.version

    def _record(self, *, method: RunMethod, model: str | None, status: RunStatus, started: datetime,
                raw: Any = None, code: str | None = None, detail: str | None = None,
                result: Any = None) -> Any:  # fmt: skip
        run = ExtractionRun(firm_id=self.firm_id, document_id=self.document_id, document_version=self.version,
                            method=method.value, provider=self.provider.name if method != RunMethod.QR else None,
                            model=model, prompt_version=PROMPT_VERSION if method != RunMethod.QR else None,
                            schema_version=schema.SCHEMA_VERSION if method != RunMethod.QR else None,
                            status=status.value, error_code=code, error_detail=detail, raw_output=raw,
                            request_id=getattr(result, "request_id", None), started_at=started,
                            finished_at=_now())  # fmt: skip
        self.db.add(run)
        self.db.flush()
        for u in getattr(result, "usage", None) or []:
            self.db.add(AiUsage(firm_id=self.firm_id, extraction_run_id=run.id, document_id=self.document_id,
                                provider=self.provider.name, model=u.model, input_tokens=u.input_tokens,
                                output_tokens=u.output_tokens, cache_read_tokens=u.cache_read_tokens,
                                cache_write_tokens=u.cache_write_tokens, cost_usd=cost_usd(u),
                                latency_ms=result.latency_ms, created_at=_now()))  # fmt: skip
        self.db.commit()  # spend is recorded whatever happens next
        return run.id

    def record_qr(self) -> None:
        if self.qrs:
            self._record(method=RunMethod.QR, model=None, status=RunStatus.SUCCEEDED, started=_now(),
                         raw={"codes": [q.as_json() for q in self.qrs]})  # fmt: skip

    def attempt(self, model: str, mode: Mode) -> Attempt:
        method = RunMethod.TEXT_LLM if mode == "text" else RunMethod.VISION_LLM
        started = _now()
        try:
            result = self.provider.extract(ExtractionRequest(model=model, mode=mode, pages=self.pages))
        except ProviderTransient as exc:
            raise TransientError(f"AI service: {exc}") from exc
        except ProviderFailed as exc:
            self._record(method=method, model=model, status=RunStatus.FAILED, started=started, code=exc.code,
                         detail=str(exc))  # fmt: skip
            raise
        try:
            data = json.loads(result.raw_text)
        except ValueError:
            data = None
        # Postgres text and JSONB cannot hold NUL: never let one stop the run (and its cost) being recorded.
        raw = data if data is not None else {"unparsed_text": result.raw_text.replace("\x00", "\ufffd")}
        if data is not None and schema.has_nul(data):
            raw = {"unparsed_text": result.raw_text.replace("\x00", "\ufffd")}
        try:
            parsed = schema.parse(data, page_count=len(self.pages))
        except schema.OutputInvalid as exc:
            run_id = self._record(method=method, model=result.model_served, status=RunStatus.INVALID,
                                  started=started, raw=raw, code="OUTPUT_INVALID", detail=str(exc)[:500],
                                  result=result)  # fmt: skip
            return Attempt(run_id, None)
        run_id = self._record(method=method, model=result.model_served, status=RunStatus.SUCCEEDED,
                              started=started, raw=raw, result=result)  # fmt: skip
        invoices = [checks.type_invoice(p) for p in parsed]
        for inv in invoices:
            checks.cross_check_qr(inv, self.qrs)
        return Attempt(run_id, invoices)

    def run(self) -> Attempt:
        s = self.settings
        mode = choose_mode(self.pages, s.extraction_min_text_chars)
        best = self.attempt(s.extraction_model, mode)
        if mode == "text" and best.invoices == []:
            best = self.attempt(s.extraction_model, "vision")
            mode = "vision"
        weak = best.invoices is None or any(i.arithmetic_failed for i in best.invoices)
        esc = s.extraction_escalation_model
        if weak and esc and esc != s.extraction_model:
            try:
                second = self.attempt(esc, mode)
            except (ProviderFailed, TransientError):
                # The second opinion failed; keep the first answer (its flags send it to review), unless the
                # first answer was unusable too, in which case the failure stands.
                if best.invoices is None:
                    raise
                for inv in best.invoices:
                    inv.flags.append(checks.Flag("ESCALATION_FAILED", None,
                                                 "A second model could not re-check this invoice"))  # fmt: skip
                return best
            if second.invoices is not None:
                best = second
        return best


def _page_inputs(d: Document, storage: Storage, work: Path) -> list[Page]:
    pages = []
    for pg in d.pages or []:
        n = int(pg["n"])
        png = work / f"{n}.png"
        download(storage, key_for(d.firm_id, d.id, f"pages/{n}.png"), png)
        text = None
        if int(pg.get("text_chars") or 0) > 0:
            txt = work / f"{n}.txt"
            download(storage, key_for(d.firm_id, d.id, f"pages/{n}.txt"), txt)
            text = txt.read_text(encoding="utf-8", errors="replace")
        pages.append(Page(n=n, text=text, image=png))
    return pages


def _store(db: Session, d: Document, run_id: Any, inv: checks.Invoice) -> None:
    v = inv.values
    row = Invoice(firm_id=d.firm_id, return_period_id=d.return_period_id, document_id=d.id, source_run_id=run_id,
                  first_page=inv.first_page, last_page=inv.last_page,
                  **{f: v[f] for f in schema.INVOICE_FIELDS},
                  field_confidence=inv.confidence, field_evidence=inv.evidence,
                  flags=[f.as_json() for f in inv.flags], qr=inv.qr.as_json() if inv.qr else None)  # fmt: skip
    db.add(row)
    db.flush()
    for ln in inv.lines:
        db.add(InvoiceLineItem(firm_id=d.firm_id, invoice_id=row.id, line_no=ln.line_no, page=ln.page,
                               confidence=ln.confidence, **ln.values))  # fmt: skip


def run_extract(
    db: Session, job: Job, *, settings: Settings, storage: Storage, provider: ExtractionProvider
) -> None:
    d = _current(db, job, lock=True)
    if d is None:
        return
    if (d.page_count or 0) > settings.extraction_max_pages:
        _fail(db, d, "TOO_MANY_PAGES_FOR_EXTRACTION",
              f"Files over {settings.extraction_max_pages} pages are not read yet. Split the file and upload the parts")  # fmt: skip
        return
    d.status = DocumentStatus.PROCESSING.value
    db.commit()

    with tempfile.TemporaryDirectory(prefix="gstin-extract-") as tmp:
        try:
            pages = _page_inputs(d, storage, Path(tmp))
        except OSError as exc:
            raise TransientError("storage read failed") from exc
        qrs = qr.decode_pages([(p.n, p.image) for p in pages])
        ex = Extractor(db, d, settings, provider, pages, qrs)
        ex.record_qr()
        try:
            best = ex.run()
        except ProviderFailed as exc:
            failed: tuple[str, str] | None = (exc.code, str(exc))
        else:
            failed = None

    d = _current(db, job, lock=True)
    if d is None:
        return
    if failed:
        _fail(db, d, *failed)
        return
    if best.invoices is None:
        _fail(db, d, "EXTRACTION_INVALID_OUTPUT",
              "The AI reply could not be used. Try again, or enter this document by hand")  # fmt: skip
        return
    if not best.invoices:
        # Not a success: a missed scan and a non-invoice file look the same. A person must check it.
        _fail(db, d, "NO_INVOICES_FOUND",
              "No invoice was found in this file. Check it; retry or enter it by hand if it is an invoice")  # fmt: skip
        return
    for inv in best.invoices:
        _store(db, d, best.run_id, inv)
    d.status, d.failure_code, d.failure_detail = DocumentStatus.EXTRACTED.value, None, None
    audit.record(db, firm_id=d.firm_id, actor_user_id=None, action="document.extracted", entity_type="document",
                 entity_id=d.id, meta={"invoices": len(best.invoices)})  # fmt: skip


def give_up_extract(db: Session, job: Job, error: BaseException) -> None:
    d = _current(db, job, lock=True)
    if d is None:
        return
    if isinstance(error, TransientError):
        _fail(db, d, "EXTRACTION_UNAVAILABLE",
              "The AI service could not be reached after several tries. Retry the document later")  # fmt: skip
    else:
        _fail(db, d, "EXTRACTION_ERROR",
              "This document could not be processed. Retry it, or contact support if it happens again")  # fmt: skip
