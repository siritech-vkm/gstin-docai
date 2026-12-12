"""Postgres job queue (architecture doc §1).

- Enqueue in the same transaction as the change that needs the work, so the two commit together.
- `claim` calls the SECURITY DEFINER function `jobs_claim`. It is the only query that looks across
  firms, and it returns ids only. The worker then binds the job's firm, so everything after the claim
  runs under row-level security.
- A claim is a lease (`locked_until`). If a worker dies, the lease expires and another worker
  reclaims the job. Finishing a job checks `locked_by`, so a worker whose lease was taken over cannot
  overwrite the new owner's result.
"""

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import func, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.ids import uuid7
from app.jobs.models import Job, JobStatus

MAX_BACKOFF_SECONDS = 600


def enqueue(
    db: Session,
    *,
    firm_id: uuid.UUID,
    kind: str,
    idempotency_key: str,
    payload: dict[str, Any],
    max_attempts: int = 5,
) -> None:
    """Add a job unless one with the same key already exists for the firm."""
    db.execute(
        insert(Job)
        .values(id=uuid7(), firm_id=firm_id, kind=kind, idempotency_key=idempotency_key, payload=payload,
                status=JobStatus.QUEUED.value, attempts=0, max_attempts=max_attempts)
        .on_conflict_do_nothing(constraint="uq_jobs_firm_idempotency_key")
    )  # fmt: skip


@dataclass(frozen=True)
class Claim:
    job_id: uuid.UUID
    firm_id: uuid.UUID


def claim(db: Session, *, worker_id: str, lease_seconds: int, kinds: list[str]) -> Claim | None:
    """Claim the next runnable job of any firm. Commits, so the lease is visible to other workers."""
    row = db.execute(
        text("select id, firm_id from jobs_claim(:w, :l, :k)"),
        {"w": worker_id, "l": lease_seconds, "k": kinds},
    ).first()
    db.commit()
    return Claim(row.id, row.firm_id) if row else None


def backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(10 * 2 ** max(attempts - 1, 0), MAX_BACKOFF_SECONDS))


def _owned(job_id: uuid.UUID, worker_id: str):
    return (
        update(Job)
        .where(Job.id == job_id, Job.locked_by == worker_id, Job.status == JobStatus.RUNNING.value)
        .execution_options(synchronize_session=False)
    )


def renew(db: Session, job_id: uuid.UUID, worker_id: str, lease_seconds: int) -> bool:
    """Extend a running job's lease. False when another worker owns it now (the lease was lost)."""
    res = db.execute(
        _owned(job_id, worker_id).values(locked_until=func.now() + timedelta(seconds=lease_seconds))
    )
    return res.rowcount == 1  # type: ignore[attr-defined]


def mark_succeeded(db: Session, job_id: uuid.UUID, worker_id: str) -> bool:
    """False when the lease was lost: the caller must roll back its work."""
    res = db.execute(
        _owned(job_id, worker_id).values(status=JobStatus.SUCCEEDED.value, finished_at=func.now(),
                                         locked_until=None, last_error=None)
    )  # fmt: skip
    return res.rowcount == 1  # type: ignore[attr-defined]


def mark_retry(db: Session, job: Job, worker_id: str, error: str) -> bool:
    res = db.execute(
        _owned(job.id, worker_id).values(status=JobStatus.QUEUED.value, locked_until=None,
                                         run_after=func.now() + backoff(job.attempts), last_error=error[:1000])
    )  # fmt: skip
    return res.rowcount == 1  # type: ignore[attr-defined]


def mark_failed(db: Session, job_id: uuid.UUID, worker_id: str, error: str) -> bool:
    res = db.execute(
        _owned(job_id, worker_id).values(status=JobStatus.FAILED.value, finished_at=func.now(),
                                         locked_until=None, last_error=error[:1000])
    )  # fmt: skip
    return res.rowcount == 1  # type: ignore[attr-defined]
