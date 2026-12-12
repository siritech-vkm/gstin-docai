"""Firm-wide progress: documents completed, in flight and needing attention, per return period.

Only orchestration: counts come from the documents service, names from the clients service.
"""

import uuid
from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel

from app.clients import service as clients
from app.documents import service as documents
from app.documents.models import DocumentStatus
from app.identity.deps import CanRead, Db

router = APIRouter(tags=["dashboard"])
RECENT_PERIODS = 50


class Progress(BaseModel):
    total: int
    in_flight: int  # being checked, waiting to be read, or being read
    completed: int  # extracted
    attention: int  # failed, rejected or duplicate


class PeriodProgress(Progress):
    period_id: uuid.UUID
    client_id: uuid.UUID
    client_name: str
    gstin: str
    return_type: str
    year: int
    month: int
    last_activity: datetime
    counts: dict[DocumentStatus, int]


class DashboardOut(Progress):
    periods: list[PeriodProgress]  # most recently active first, at most 50


def _progress(counts: dict[str, int]) -> dict[str, int]:
    def n(group: frozenset[DocumentStatus]) -> int:
        return sum(counts.get(s.value, 0) for s in group)

    return {"total": sum(counts.values()), "in_flight": n(documents.IN_FLIGHT), "completed": n(documents.COMPLETED),
            "attention": n(documents.ATTENTION)}  # fmt: skip


@router.get("/dashboard", response_model=DashboardOut)
def dashboard(_: CanRead, db: Db) -> DashboardOut:
    activity = documents.period_activity(db, RECENT_PERIODS)
    labels = clients.period_labels(db, [pid for pid, _, _ in activity])
    periods = [
        PeriodProgress(period_id=pid, client_id=lb.client_id, client_name=lb.client_name, gstin=lb.gstin,
                       return_type=lb.return_type, year=lb.year, month=lb.month, last_activity=ts,
                       counts=counts, **_progress(counts))  # type: ignore[arg-type]
        for pid, counts, ts in activity
        if (lb := labels.get(pid)) is not None
    ]  # fmt: skip
    return DashboardOut(periods=periods, **_progress(documents.status_totals(db)))
