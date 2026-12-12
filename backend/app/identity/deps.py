"""FastAPI dependencies: who is calling, and may they do this?"""

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.db import get_db
from app.core.errors import AppError, forbidden
from app.identity import service
from app.identity.models import User
from app.identity.permissions import Perm

SID_COOKIE = "gstin_sid"
CSRF_COOKIE = "gstin_csrf"
CSRF_HEADER = "X-CSRF-Token"
_SAFE = frozenset({"GET", "HEAD", "OPTIONS"})

Db = Annotated[Session, Depends(get_db)]
Cfg = Annotated[Settings, Depends(get_settings)]


def _authenticated(request: Request, db: Db, settings: Cfg) -> tuple[service.Principal, User]:
    token = request.cookies.get(SID_COOKIE)
    if not token:
        raise AppError(401, "UNAUTHENTICATED", "Please sign in")
    return service.authenticate(
        db, settings, token=token, csrf=request.headers.get(CSRF_HEADER),
        unsafe_method=request.method not in _SAFE,
    )  # fmt: skip


Authenticated = Annotated[tuple[service.Principal, User], Depends(_authenticated)]


def any_stage(auth: Authenticated) -> service.Principal:
    """Signed in, possibly still needing a password change or MFA enrolment."""
    return auth[0]


def require(perm: Perm) -> Callable[..., service.Principal]:
    def dep(auth: Authenticated) -> service.Principal:
        p = auth[0]
        if p.stage != "full":
            raise AppError(403, "SETUP_REQUIRED", "Finish account setup first", {"stage": p.stage})
        if perm not in p.perms:
            raise forbidden()
        return p

    return dep


AnyStage = Annotated[service.Principal, Depends(any_stage)]
CanRead = Annotated[service.Principal, Depends(require(Perm.READ))]
CanWriteClients = Annotated[service.Principal, Depends(require(Perm.CLIENTS_WRITE))]
CanWriteDocuments = Annotated[service.Principal, Depends(require(Perm.DOCUMENTS_WRITE))]
CanManageUsers = Annotated[service.Principal, Depends(require(Perm.USERS_MANAGE))]
CanReadAudit = Annotated[service.Principal, Depends(require(Perm.AUDIT_READ))]
CanManagePlatform = Annotated[service.Principal, Depends(require(Perm.PLATFORM_MANAGE))]
