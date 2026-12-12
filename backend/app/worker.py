"""Background worker: `python -m app.worker`.

Runs one job at a time. Scale by running more worker processes. SKIP LOCKED plus leases make that
safe (architecture doc §1). SIGTERM and SIGINT finish the current job, then exit.

Transient errors (network, scanner, database connection, storage I/O) are retried with exponential backoff
until the job's `max_attempts`; then the handler's `give_up` records a user-visible failure. Any other
exception is a defect or bad data that a retry cannot fix: it is given up on at once, so a paid model call is
not repeated for nothing. While a handler runs, a heartbeat thread keeps renewing the lease, so a long job is
not taken over by another worker. A job whose lease expired more times than `max_attempts` allows (for
example, the worker was killed mid-job each time) is given up on the same way.

Errors are stored and logged by type only: database errors can carry row values (invoice data).
"""

import logging
import os
import signal
import socket
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.orm import Session

import app.models  # noqa: F401  (registers every table, so foreign keys resolve at flush time)
from app.core.config import get_settings
from app.core.db import bind_tenant, new_session
from app.documents import pipeline
from app.documents.scanner import ScannerUnavailable, get_scanner
from app.documents.storage import get_storage
from app.extraction import pipeline as extraction
from app.extraction.provider import get_provider
from app.jobs import service as jobs
from app.jobs.models import Job

log = logging.getLogger("app.worker")


@dataclass(frozen=True)
class Handler:
    run: Callable[[Session, Job], None]
    give_up: Callable[[Session, Job, BaseException], None]


def default_handlers() -> dict[str, Handler]:
    s = get_settings()
    return {
        pipeline.KIND_PREPARE: Handler(
            run=lambda db, job: pipeline.run_prepare(
                db, job, settings=s, storage=get_storage(), scanner=get_scanner()
            ),
            give_up=pipeline.give_up_prepare,
        ),
        extraction.KIND_EXTRACT: Handler(
            run=lambda db, job: extraction.run_extract(
                db, job, settings=s, storage=get_storage(), provider=get_provider()
            ),
            give_up=extraction.give_up_extract,
        ),
    }


def select_handlers(all_handlers: dict[str, Handler], kinds: str) -> dict[str, Handler]:
    wanted = {k.strip() for k in kinds.split(",") if k.strip()}
    if unknown := wanted - set(all_handlers):
        raise SystemExit(f"WORKER_KINDS names unknown job kinds: {sorted(unknown)}")
    return {k: h for k, h in all_handlers.items() if not wanted or k in wanted}


class LeaseLost(Exception):
    pass


TRANSIENT: tuple[type[BaseException], ...] = (
    pipeline.TransientError,
    extraction.TransientError,
    ScannerUnavailable,
    OperationalError,
    InterfaceError,
)


def error_text(exc: BaseException) -> str:
    """What may be stored in jobs.last_error and logs: the type, plus our own transient messages, which
    never carry document content."""
    if isinstance(exc, (pipeline.TransientError, extraction.TransientError, ScannerUnavailable)):
        return f"{type(exc).__name__}: {exc}"[:1000]
    return type(exc).__name__


class Heartbeat:
    """Renews a job's lease every third of the lease period, in its own session, until stopped."""

    def __init__(self, claim: jobs.Claim, worker_id: str, lease_seconds: int) -> None:
        self.claim, self.worker_id, self.lease_seconds = claim, worker_id, lease_seconds
        self.lost = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"lease-{claim.job_id}", daemon=True)

    def __enter__(self) -> "Heartbeat":
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join()

    def _run(self) -> None:
        while not self._stop.wait(max(self.lease_seconds / 3, 1)):
            try:
                with new_session() as db:
                    bind_tenant(db, self.claim.firm_id)
                    ok = jobs.renew(db, self.claim.job_id, self.worker_id, self.lease_seconds)
                    db.commit()
            except Exception:
                log.warning("job=%s: lease renewal failed; will try again", self.claim.job_id, exc_info=False)
                continue
            if not ok:
                self.lost = True
                log.warning("job=%s: lease taken over by another worker", self.claim.job_id)
                return


def new_worker_id() -> str:
    return f"{socket.gethostname()[:100]}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def run_once(worker_id: str, handlers: dict[str, Handler]) -> bool:
    """Claim and run one job. Returns False when there was nothing to do."""
    s = get_settings()
    with new_session() as db:
        c = jobs.claim(db, worker_id=worker_id, lease_seconds=s.job_lease_seconds, kinds=sorted(handlers))
    if c is None:
        return False

    with new_session() as db:
        bind_tenant(db, c.firm_id)
        job = db.get(Job, c.job_id)
        assert job is not None  # claimed under this firm a moment ago
        handler = handlers[job.kind]
        tag = f"job={job.id} kind={job.kind} attempt={job.attempts}/{job.max_attempts}"

        if job.attempts > job.max_attempts:
            log.error("%s: lease expired too many times; giving up", tag)
            handler.give_up(db, job, LeaseLost("lease expired repeatedly"))
            if jobs.mark_failed(db, job.id, worker_id, "lease expired repeatedly"):
                db.commit()
            else:
                db.rollback()
            return True

        try:
            with Heartbeat(c, worker_id, s.job_lease_seconds):
                handler.run(db, job)
            if not jobs.mark_succeeded(db, c.job_id, worker_id):
                raise LeaseLost("lease lost before completion")
            db.commit()
            log.info("%s: succeeded", tag)
        except LeaseLost:
            db.rollback()
            log.warning("%s: lease lost; result discarded", tag)
        except Exception as exc:
            db.rollback()
            job = db.get(Job, c.job_id, populate_existing=True)
            assert job is not None
            error = error_text(exc)
            if not isinstance(exc, TRANSIENT):
                log.error("%s: failed with %s; not retried", tag, error)
                handler.give_up(db, job, exc)
                ok = jobs.mark_failed(db, job.id, worker_id, error)
            elif job.attempts >= job.max_attempts:
                log.error("%s: failed permanently: %s", tag, error)
                handler.give_up(db, job, exc)
                ok = jobs.mark_failed(db, job.id, worker_id, error)
            else:
                log.warning("%s: failed; will retry: %s", tag, error)
                ok = jobs.mark_retry(db, job, worker_id, error)
            if ok:
                db.commit()
            else:
                db.rollback()
    return True


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    s = get_settings()
    get_storage()  # fail fast on missing storage configuration
    worker_id = new_worker_id()
    handlers = select_handlers(default_handlers(), s.worker_kinds)
    stop = threading.Event()

    def _stop(signum: int, _frame: object) -> None:
        log.info("signal %s: stopping after the current job", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info(
        "worker %s started: kinds=%s scanner=%s extraction=%s/%s",
        worker_id,
        sorted(handlers),
        s.scanner,
        s.extraction_provider,
        s.extraction_model,
    )
    while not stop.is_set():
        try:
            busy = run_once(worker_id, handlers)
        except Exception:
            # Database unreachable and the like: back off rather than spin.
            log.exception("worker loop error")
            busy = False
        if not busy:
            stop.wait(s.worker_poll_seconds)
    log.info("worker %s stopped", worker_id)


if __name__ == "__main__":
    main()
