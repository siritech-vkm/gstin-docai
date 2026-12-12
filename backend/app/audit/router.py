import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from app.audit import service
from app.audit.models import AuditEvent
from app.identity.deps import CanReadAudit, Db

router = APIRouter(prefix="/audit", tags=["audit"])


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_user_id: uuid.UUID | None
    action: str
    entity_type: str
    entity_id: uuid.UUID | None
    meta: dict[str, Any] = Field(serialization_alias="metadata")
    request_id: str | None
    ip: str | None
    at: datetime


@router.get("", response_model=list[AuditEventOut], response_model_by_alias=True)
def list_events(
    _: CanReadAudit,
    db: Db,
    entity_type: str | None = None,
    entity_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    before: Annotated[
        uuid.UUID | None, Query(description="Cursor: id of the last event of the previous page")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AuditEvent]:
    return service.list_events(
        db,
        entity_type=entity_type,
        entity_id=entity_id,
        actor_user_id=actor_user_id,
        before=before,
        limit=limit,
    )
