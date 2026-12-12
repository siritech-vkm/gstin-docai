"""Authentication, sessions and user administration. Pure business logic over a SQLAlchemy session."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.core import security
from app.core.config import Settings
from app.core.db import bind_tenant
from app.core.errors import AppError, conflict, not_found
from app.identity.models import MFA_REQUIRED_ROLES, Role, User, UserSession
from app.identity.permissions import Perm, perms_for

Stage = Literal["full", "change_password", "mfa_setup"]


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    firm_id: uuid.UUID
    session_id: uuid.UUID
    role: str
    stage: Stage

    @property
    def perms(self) -> frozenset[Perm]:
        return perms_for(self.role) if self.stage == "full" else frozenset()


def _invalid_login() -> AppError:
    return AppError(401, "INVALID_CREDENTIALS", "Invalid email or password, or the account is locked")


def stage_of(user: User, session: UserSession) -> Stage:
    if user.must_change_password:
        return "change_password"
    if Role(user.role) in MFA_REQUIRED_ROLES and not session.mfa_ok:
        return "mfa_setup"
    return "full"


# --- login / sessions ---


@dataclass(frozen=True)
class LoginResult:
    user: User
    session: UserSession
    token: str
    csrf: str


def login(
    db: Session,
    settings: Settings,
    *,
    email: str,
    password: str,
    totp_code: str | None,
    ip: str | None,
    user_agent: str | None,
) -> LoginResult:
    row = db.execute(text("select id, firm_id from auth_find_user(:e)"), {"e": email.strip().lower()}).first()
    if row is None:
        security.verify_password(None, password)  # equalise timing for unknown emails
        raise _invalid_login()

    bind_tenant(db, row.firm_id)
    user = db.get(User, row.id)
    assert user is not None
    now = utcnow()

    if not user.is_active or (user.locked_until and user.locked_until > now):
        security.verify_password(None, password)
        raise _invalid_login()

    def fail(reason: str) -> AppError:
        user.failed_logins += 1
        meta: dict[str, object] = {"reason": reason}
        if user.failed_logins >= settings.login_max_failures:
            user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            user.failed_logins = 0
            meta["locked"] = True
        audit.record(
            db, firm_id=user.firm_id, actor_user_id=user.id, action="auth.login_failed",
            entity_type="user", entity_id=user.id, meta=meta,
        )  # fmt: skip
        db.commit()
        return _invalid_login()

    if not security.verify_password(user.password_hash, password):
        raise fail("password")

    mfa_ok = False
    if Role(user.role) in MFA_REQUIRED_ROLES and user.mfa_enabled:
        if not totp_code:
            # Password was right; ask for the code. Not counted as a failure.
            raise AppError(401, "MFA_REQUIRED", "Enter the 6-digit code from your authenticator app")
        secret = security.SecretBox(settings.mfa_encryption_key.get_secret_value()).open(
            user.mfa_secret_enc or ""
        )
        step = security.totp_match_step(secret, totp_code, user.mfa_last_step)
        if step is None:
            raise fail("mfa")
        user.mfa_last_step = step
        mfa_ok = True

    if security.needs_rehash(user.password_hash):
        user.password_hash = security.hash_password(password)
    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now

    token, csrf = security.new_token(), security.new_token()
    session = UserSession(
        firm_id=user.firm_id,
        user_id=user.id,
        token_hash=security.token_hash(token),
        csrf_hash=security.token_hash(csrf),
        mfa_ok=mfa_ok,
        created_at=now,
        last_seen_at=now,
        expires_at=now + timedelta(hours=settings.session_absolute_hours),
        ip=ip,
        user_agent=(user_agent or "")[:300] or None,
    )
    db.add(session)
    db.flush()
    audit.record(
        db, firm_id=user.firm_id, actor_user_id=user.id, action="auth.login",
        entity_type="session", entity_id=session.id, meta={"mfa": mfa_ok},
    )  # fmt: skip
    db.commit()
    return LoginResult(user, session, token, csrf)


def authenticate(
    db: Session, settings: Settings, *, token: str, csrf: str | None, unsafe_method: bool
) -> tuple[Principal, User]:
    unauth = AppError(401, "UNAUTHENTICATED", "Please sign in")
    row = db.execute(
        text("select id, firm_id from auth_find_session(:h)"), {"h": security.token_hash(token)}
    ).first()
    if row is None:
        raise unauth
    bind_tenant(db, row.firm_id)
    session = db.get(UserSession, row.id)
    user = db.get(User, session.user_id) if session else None
    now = utcnow()
    if (
        session is None
        or user is None
        or session.revoked_at is not None
        or now >= session.expires_at
        or now - session.last_seen_at > timedelta(minutes=settings.session_idle_minutes)
        or not user.is_active
    ):
        raise AppError(401, "SESSION_EXPIRED", "Your session has ended. Please sign in again")
    if unsafe_method and (
        csrf is None or not security.tokens_equal(security.token_hash(csrf), session.csrf_hash)
    ):
        raise AppError(403, "CSRF_FAILED", "Security token missing or invalid. Reload the page")
    if now - session.last_seen_at > timedelta(minutes=1):
        session.last_seen_at = now
        db.commit()
    principal = Principal(user.id, user.firm_id, session.id, user.role, stage_of(user, session))
    return principal, user


def revoke_sessions(db: Session, user_id: uuid.UUID, *, keep: uuid.UUID | None = None) -> None:
    q = update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
    if keep:
        q = q.where(UserSession.id != keep)
    db.execute(q.values(revoked_at=utcnow()))


def logout(db: Session, p: Principal) -> None:
    db.execute(update(UserSession).where(UserSession.id == p.session_id).values(revoked_at=utcnow()))
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="auth.logout",
                 entity_type="session", entity_id=p.session_id)  # fmt: skip
    db.commit()


def _require_password_ok(password: str, email: str) -> None:
    problem = security.password_problem(password, email)
    if problem:
        raise AppError(422, "WEAK_PASSWORD", problem)


def change_password(db: Session, p: Principal, user: User, *, current: str, new: str) -> None:
    if not security.verify_password(user.password_hash, current):
        raise AppError(422, "WRONG_PASSWORD", "Current password is incorrect")
    if current == new:
        raise AppError(422, "WEAK_PASSWORD", "New password must differ from the current one")
    _require_password_ok(new, user.email)
    user.password_hash = security.hash_password(new)
    user.must_change_password = False
    revoke_sessions(db, user.id, keep=p.session_id)
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="auth.password_changed",
                 entity_type="user", entity_id=user.id)  # fmt: skip
    db.commit()


def mfa_setup(db: Session, settings: Settings, p: Principal, user: User) -> tuple[str, str]:
    """Start (or restart) enrolment. Allowed only while MFA is not yet enabled."""
    if user.mfa_enabled:
        raise conflict("MFA_ALREADY_ENABLED", "Two-factor authentication is already set up")
    secret = security.new_totp_secret()
    user.mfa_secret_enc = security.SecretBox(settings.mfa_encryption_key.get_secret_value()).seal(secret)
    user.mfa_last_step = None
    db.commit()
    return secret, security.totp_uri(secret, user.email)


def mfa_verify(db: Session, settings: Settings, p: Principal, user: User, *, code: str) -> None:
    if user.mfa_enabled or not user.mfa_secret_enc:
        raise conflict("MFA_NOT_PENDING", "Start two-factor setup first")
    secret = security.SecretBox(settings.mfa_encryption_key.get_secret_value()).open(user.mfa_secret_enc)
    step = security.totp_match_step(secret, code, None)
    if step is None:
        raise AppError(
            422, "MFA_CODE_INVALID", "That code is not valid. Check your device clock and try again"
        )
    user.mfa_enabled = True
    user.mfa_last_step = step
    db.execute(update(UserSession).where(UserSession.id == p.session_id).values(mfa_ok=True))
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="auth.mfa_enabled",
                 entity_type="user", entity_id=user.id)  # fmt: skip
    db.commit()


# --- user administration (firm admin) ---


def list_users(db: Session) -> list[User]:
    return list(db.scalars(select(User).order_by(User.name)))


def get_user(db: Session, user_id: uuid.UUID, *, lock: bool = False) -> User:
    user = db.get(User, user_id, with_for_update=lock)
    if user is None:
        raise not_found("User")
    return user


def create_user(db: Session, p: Principal, *, email: str, name: str, role: Role, password: str) -> User:
    email = email.strip().lower()
    _require_password_ok(password, email)
    taken = db.execute(text("select 1 from auth_find_user(:e)"), {"e": email}).first()
    if taken:
        raise conflict("EMAIL_TAKEN", "A user with this email already exists")
    user = User(
        firm_id=p.firm_id,
        email=email,
        name=name.strip(),
        role=role.value,
        password_hash=security.hash_password(password),
        must_change_password=True,
    )
    db.add(user)
    db.flush()
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="user.created",
                 entity_type="user", entity_id=user.id, meta={"role": role.value})  # fmt: skip
    db.commit()
    return user


def _active_admins(db: Session) -> int:
    return db.scalar(select(func.count()).where(User.role == Role.ADMIN, User.is_active.is_(True))) or 0


def update_user(
    db: Session, p: Principal, user_id: uuid.UUID, *, version: int,
    name: str | None, role: Role | None, is_active: bool | None,
) -> User:  # fmt: skip
    user = get_user(db, user_id, lock=True)
    if user.version != version:
        raise conflict("VERSION_CONFLICT", "This user was changed by someone else. Reload and try again")
    before = {"name": user.name, "role": user.role, "is_active": user.is_active}
    losing_admin = (
        user.role == Role.ADMIN
        and user.is_active
        and ((role is not None and role != Role.ADMIN) or is_active is False)
    )
    if losing_admin and _active_admins(db) <= 1:
        raise conflict("LAST_ADMIN", "The firm must keep at least one active administrator")
    if user.id == p.user_id and is_active is False:
        raise conflict("SELF_DEACTIVATE", "You cannot deactivate your own account")
    if name is not None:
        user.name = name.strip()
    if role is not None:
        user.role = role.value
    if is_active is not None:
        user.is_active = is_active
    after = {"name": user.name, "role": user.role, "is_active": user.is_active}
    user.version += 1
    if is_active is False or (role is not None and before["role"] != user.role):
        revoke_sessions(db, user.id)
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="user.updated",
                 entity_type="user", entity_id=user.id, meta=audit.changes(before, after))  # fmt: skip
    db.commit()
    return user


def admin_reset_password(db: Session, p: Principal, user_id: uuid.UUID, *, password: str) -> None:
    user = get_user(db, user_id)
    _require_password_ok(password, user.email)
    user.password_hash = security.hash_password(password)
    user.must_change_password = True
    user.failed_logins = 0
    user.locked_until = None
    revoke_sessions(db, user.id)
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="user.password_reset",
                 entity_type="user", entity_id=user.id)  # fmt: skip
    db.commit()


def admin_reset_mfa(db: Session, p: Principal, user_id: uuid.UUID) -> None:
    user = get_user(db, user_id)
    user.mfa_enabled = False
    user.mfa_secret_enc = None
    user.mfa_last_step = None
    revoke_sessions(db, user.id)
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="user.mfa_reset",
                 entity_type="user", entity_id=user.id)  # fmt: skip
    db.commit()
