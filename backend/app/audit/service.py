import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit.models import AuditEvent
from app.core import context


def record(
    db: Session,
    *,
    firm_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    action: str,
    entity_type: str,
    entity_id: uuid.UUID | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    """Write an audit event in the caller's transaction, so it commits or rolls back with the change."""
    ctx = context.current()
    db.add(
        AuditEvent(
            firm_id=firm_id,
            actor_user_id=actor_user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            meta=meta or {},
            request_id=ctx.request_id if ctx else None,
            ip=ctx.ip if ctx else None,
            user_agent=ctx.user_agent if ctx else None,
        )
    )


def changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Field-level diff {field: [old, new]} for audit metadata."""
    return {k: [before.get(k), v] for k, v in after.items() if before.get(k) != v}


def list_events(
    db: Session,
    *,
    entity_type: str | None,
    entity_id: uuid.UUID | None,
    actor_user_id: uuid.UUID | None,
    before: uuid.UUID | None,
    limit: int,
) -> list[AuditEvent]:
    q = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
    if entity_type:
        q = q.where(AuditEvent.entity_type == entity_type)
    if entity_id:
        q = q.where(AuditEvent.entity_id == entity_id)
    if actor_user_id:
        q = q.where(AuditEvent.actor_user_id == actor_user_id)
    if before:
        q = q.where(AuditEvent.id < before)  # UUIDv7 ids are time-ordered
    return list(db.scalars(q))
