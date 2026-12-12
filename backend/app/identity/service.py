"""Authentication, sessions and user administration. Pure business logic over a SQLAlchemy session."""

import re
import secrets
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.core import security
from app.core.config import Settings
from app.core.db import bind_tenant
from app.core.errors import AppError, conflict, not_found
from app.identity import sms
from app.identity.models import (
    FIRM_CODE_PATTERN,
    FIRM_ROLES,
    MFA_REQUIRED_ROLES,
    Firm,
    MfaMethod,
    OtherRolesPolicy,
    OtpChallenge,
    Role,
    User,
    UserSession,
)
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
    return AppError(
        401, "INVALID_CREDENTIALS", "Invalid firm code, login or password, or the account is locked"
    )


# --- second-factor policy ---


def mfa_required(firm: Firm, user: User) -> bool:
    """Admin, Reviewer and Super-admin always; other roles when the firm says so."""
    return Role(user.role) in MFA_REQUIRED_ROLES or firm.mfa_other_roles == OtherRolesPolicy.REQUIRED


def mfa_factors(firm: Firm, user: User, settings: Settings) -> list[str]:
    """Second factors this login can use now, under the firm's chosen method.

    A factor the login has (an enrolled app, a phone number) is always asked for, even when the policy makes
    2FA optional for its role: having one is opting in.
    """
    method = MfaMethod(firm.mfa_method)
    out = []
    if method in (MfaMethod.APP, MfaMethod.EITHER) and user.mfa_enabled:
        out.append("app")
    if method in (MfaMethod.SMS, MfaMethod.EITHER) and user.phone and settings.sms_provider != "disabled":
        out.append("sms")
    return out


def stage_of(user: User, session: UserSession, firm: Firm) -> Stage:
    if user.must_change_password:
        return "change_password"
    if mfa_required(firm, user) and not session.mfa_ok:
        return "mfa_setup"
    return "full"


def phone_hint(phone: str) -> str:
    return "•" * (len(phone) - 4) + phone[-4:]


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
    firm_code: str,
    login_name: str,
    password: str,
    totp_code: str | None,
    sms_code: str | None,
    send_sms: bool,
    ip: str | None,
    user_agent: str | None,
) -> LoginResult:
    row = db.execute(
        text("select id, firm_id from auth_find_user(:f, :l)"),
        {"f": firm_code.strip().lower(), "l": login_name.strip().lower()},
    ).first()
    if row is None:
        security.verify_password(None, password)  # equalise timing for unknown logins
        raise _invalid_login()

    bind_tenant(db, row.firm_id)
    # Row lock: parallel attempts must not lose failure counts or both pass the TOTP replay check.
    user = db.get(User, row.id, with_for_update=True)
    firm = db.get(Firm, row.firm_id)
    assert user is not None and firm is not None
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

    factors = mfa_factors(firm, user, settings)
    mfa_ok = False
    if factors:
        if totp_code and "app" in factors:
            secret = security.SecretBox(settings.mfa_encryption_key.get_secret_value()).open(
                user.mfa_secret_enc or ""
            )
            step = security.totp_match_step(secret, totp_code, user.mfa_last_step)
            if step is None:
                raise fail("mfa")
            user.mfa_last_step = step
        elif sms_code and "sms" in factors:
            if not _consume_sms_code(db, settings, user, sms_code, now):
                raise fail("sms")
        else:
            details: dict[str, object] = {"methods": factors}
            if "sms" in factors:
                details["phone_hint"] = phone_hint(user.phone or "")
            if send_sms and "sms" in factors:
                _send_sms_code(db, settings, user, now)
                details["sms_sent"] = True
            # Password was right; ask for the second factor. Not counted as a failure.
            raise AppError(401, "MFA_REQUIRED", "Enter your verification code", details)
        mfa_ok = True
    elif mfa_required(firm, user) and MfaMethod(firm.mfa_method) == MfaMethod.SMS:
        # 2FA is required, only SMS is allowed, and this login cannot receive one: no way to enrol.
        raise AppError(
            401, "MFA_NOT_AVAILABLE",
            "Your firm requires an SMS code, but no phone number is set for this login. Ask your administrator",
        )  # fmt: skip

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


def _send_sms_code(db: Session, settings: Settings, user: User, now: datetime) -> None:
    sender = sms.get_sender()
    if sender is None or not user.phone:
        raise AppError(503, "SMS_UNAVAILABLE", "SMS codes are not available right now. Use another method")
    recent = list(
        db.scalars(
            select(OtpChallenge.created_at).where(
                OtpChallenge.user_id == user.id, OtpChallenge.created_at > now - timedelta(hours=1)
            )
        )
    )
    if any(t > now - timedelta(seconds=settings.otp_resend_seconds) for t in recent):
        raise AppError(429, "OTP_TOO_SOON", "A code was sent a moment ago. Wait a minute before asking again")
    if len(recent) >= settings.otp_max_per_hour:
        raise AppError(429, "OTP_LIMIT", "Too many codes requested. Try again later or use another method")
    code = f"{secrets.randbelow(10**6):06d}"
    ch = OtpChallenge(
        firm_id=user.firm_id, user_id=user.id, created_at=now, attempts=0,
        expires_at=now + timedelta(seconds=settings.otp_ttl_seconds), code_hash=b"",
    )  # fmt: skip
    db.add(ch)
    db.flush()
    ch.code_hash = security.token_hash(f"{ch.id}:{code}")
    audit.record(db, firm_id=user.firm_id, actor_user_id=user.id, action="auth.sms_code_sent",
                 entity_type="user", entity_id=user.id)  # fmt: skip
    db.commit()  # record the attempt even if sending fails, so retries stay rate-limited
    try:
        sender.send(
            phone=user.phone, text=settings.sms_otp_template.replace("{code}", code), user_ref=str(user.id)
        )
    except Exception as exc:
        raise AppError(
            503, "SMS_UNAVAILABLE", "The code could not be sent. Try again or use another method"
        ) from exc


def _consume_sms_code(db: Session, settings: Settings, user: User, code: str, now: datetime) -> bool:
    """Check against the newest live code. Each wrong guess counts; a used or expired code never works."""
    ch = db.scalars(
        select(OtpChallenge)
        .where(
            OtpChallenge.user_id == user.id, OtpChallenge.consumed_at.is_(None), OtpChallenge.expires_at > now
        )
        .order_by(OtpChallenge.created_at.desc())
        .limit(1)
        .with_for_update()
    ).first()
    if ch is None or ch.attempts >= settings.otp_max_attempts:
        return False
    if not security.tokens_equal(security.token_hash(f"{ch.id}:{code.strip()}"), ch.code_hash):
        ch.attempts += 1
        return False
    ch.consumed_at = now
    return True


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
    firm = db.get(Firm, user.firm_id)
    assert firm is not None
    principal = Principal(user.id, user.firm_id, session.id, user.role, stage_of(user, session, firm))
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
    firm = db.get(Firm, p.firm_id)
    if firm is None or firm.mfa_method == MfaMethod.SMS:
        raise conflict("MFA_METHOD_NOT_ALLOWED", "Your firm uses SMS codes, not an authenticator app")
    secret = security.new_totp_secret()
    user.mfa_secret_enc = security.SecretBox(settings.mfa_encryption_key.get_secret_value()).seal(secret)
    user.mfa_last_step = None
    db.commit()
    return secret, security.totp_uri(secret, f"{user.login}@{firm.slug}")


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


def create_user(
    db: Session, p: Principal, *, login: str, email: str, name: str, role: Role, password: str,
    phone: str | None = None,
) -> User:  # fmt: skip
    if role not in FIRM_ROLES:
        raise AppError(422, "ROLE_NOT_ASSIGNABLE", "Super-admins are created by the operator, not here")
    login, email = login.strip().lower(), email.strip().lower()
    _require_password_ok(password, email)
    _require_phone_if_sms_only(db, p.firm_id, role.value, phone, True)
    taken = conflict("LOGIN_TAKEN", "This login name is already used in your firm")
    if db.scalar(select(User.id).where(User.login == login)):
        raise taken
    user = User(
        firm_id=p.firm_id, login=login, email=email, phone=phone, name=name.strip(), role=role.value,
        password_hash=security.hash_password(password), must_change_password=True,
    )  # fmt: skip
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:  # created by someone else between the check and the insert
        db.rollback()
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise taken from exc
        raise
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="user.created",
                 entity_type="user", entity_id=user.id, meta={"role": role.value, "login": login})  # fmt: skip
    db.commit()
    return user


def _require_phone_if_sms_only(
    db: Session, firm_id: uuid.UUID, role: str, phone: str | None, active: bool
) -> None:
    """In an SMS-only firm, a login that must use 2FA cannot be left without a phone: it could not sign in."""
    firm = get_firm(db, firm_id)
    probe = User(role=role)
    if active and not phone and firm.mfa_method == MfaMethod.SMS and mfa_required(firm, probe):
        raise AppError(
            422, "PHONE_REQUIRED", "Your firm signs in with SMS codes: this login needs a phone number"
        )


def _lock_admins(db: Session) -> None:
    """Serialise changes that could remove the firm's last admin (two admins demoting each other at once)."""
    db.execute(text("select pg_advisory_xact_lock(hashtext('admins:' || current_setting('app.firm_id')))"))


def _active_admins(db: Session) -> int:
    return db.scalar(select(func.count()).where(User.role == Role.ADMIN, User.is_active.is_(True))) or 0


def update_user(
    db: Session, p: Principal, user_id: uuid.UUID, *, version: int,
    name: str | None, role: Role | None, is_active: bool | None,
    email: str | None = None, phone: str | None = None, clear_phone: bool = False,
) -> User:  # fmt: skip
    _lock_admins(db)
    user = get_user(db, user_id, lock=True)
    if role is not None and role not in FIRM_ROLES:
        raise AppError(422, "ROLE_NOT_ASSIGNABLE", "Super-admins are created by the operator, not here")
    if user.version != version:
        raise conflict("VERSION_CONFLICT", "This user was changed by someone else. Reload and try again")
    before = {"name": user.name, "role": user.role, "is_active": user.is_active, "email": user.email,
              "phone": user.phone}  # fmt: skip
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
    if email is not None:
        user.email = email.strip().lower()
    if clear_phone:
        user.phone = None
    elif phone is not None:
        user.phone = phone
    _require_phone_if_sms_only(db, user.firm_id, user.role, user.phone, user.is_active)
    after = {"name": user.name, "role": user.role, "is_active": user.is_active, "email": user.email,
             "phone": user.phone}  # fmt: skip
    user.version += 1
    if is_active is False or before["role"] != user.role or before["phone"] != user.phone:
        revoke_sessions(db, user.id)  # a changed second factor must not leave old sessions trusted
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


def user_directory(db: Session) -> list[tuple[uuid.UUID, str, str]]:
    """(id, login, name) of every login in the firm, for showing who created or uploaded something."""
    return [
        (r[0], r[1], r[2]) for r in db.execute(select(User.id, User.login, User.name).order_by(User.login))
    ]


# --- firm security settings (firm admin, or platform super-admin on the firm's behalf) ---


def get_firm(db: Session, firm_id: uuid.UUID) -> Firm:
    firm = db.get(Firm, firm_id)
    if firm is None:
        raise not_found("Firm")
    return firm


def update_firm_security(
    db: Session, settings: Settings, p: Principal, *, mfa_method: MfaMethod, mfa_other_roles: OtherRolesPolicy
) -> Firm:
    if mfa_method != MfaMethod.APP and settings.sms_provider == "disabled":
        raise AppError(422, "SMS_NOT_CONFIGURED", "SMS codes are not set up on this server yet")
    firm = get_firm(db, p.firm_id)
    if mfa_method == MfaMethod.SMS:
        # SMS only: anyone who must use 2FA needs a phone, or they could no longer sign in.
        probe = Firm(mfa_method=mfa_method.value, mfa_other_roles=mfa_other_roles.value)
        stranded = sorted(
            u.login
            for u in db.scalars(select(User).where(User.is_active.is_(True), User.phone.is_(None)))
            if mfa_required(probe, u)
        )
        if stranded:
            raise AppError(422, "PHONES_MISSING", "Add phone numbers first for: " + ", ".join(stranded[:20]),
                           {"logins": stranded})  # fmt: skip
    before = {"mfa_method": firm.mfa_method, "mfa_other_roles": firm.mfa_other_roles}
    firm.mfa_method, firm.mfa_other_roles = mfa_method.value, mfa_other_roles.value
    # Sessions signed in without a second factor must sign in again under the new policy, rather than be
    # stranded on a setup step the new method may not offer.
    db.execute(
        update(UserSession)
        .where(
            UserSession.firm_id == firm.id, UserSession.mfa_ok.is_(False), UserSession.revoked_at.is_(None)
        )
        .values(revoked_at=utcnow())
    )
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="firm.security_updated",
                 entity_type="firm", entity_id=firm.id,
                 meta=audit.changes(before, {"mfa_method": firm.mfa_method,
                                             "mfa_other_roles": firm.mfa_other_roles}))  # fmt: skip
    db.commit()
    return firm


# --- platform super-admin ---


@dataclass(frozen=True)
class FirmSummary:
    id: uuid.UUID
    name: str
    slug: str
    is_active: bool
    mfa_method: str
    mfa_other_roles: str
    created_at: datetime
    users: int


def platform_firms(db: Session) -> list[FirmSummary]:
    return [FirmSummary(*r) for r in db.execute(text("select * from platform_firms()"))]


def act_in_firm(db: Session, p: Principal, firm_id: uuid.UUID) -> Principal:
    """Switch this request to a customer firm, for a platform super-admin. Every later read and write is
    confined to that firm by row-level security, and audit entries land in that firm's log."""
    if p.role != Role.SUPERADMIN:
        raise AppError(403, "FORBIDDEN", "You do not have permission to do this")
    if not any(f.id == firm_id for f in platform_firms(db)):
        raise not_found("Firm")
    bind_tenant(db, firm_id)
    return replace(p, firm_id=firm_id)


def platform_create_firm(
    db: Session, p: Principal, *, name: str, code: str, admin_login: str, admin_email: str, admin_name: str,
    admin_password: str,
) -> uuid.UUID:  # fmt: skip
    code = code.strip().lower()
    if not re.fullmatch(FIRM_CODE_PATTERN, code):
        raise AppError(422, "FIRM_CODE_INVALID", "Firm code: 3-63 lowercase letters, digits and hyphens")
    _require_password_ok(admin_password, admin_email.strip().lower())
    try:
        firm_id = db.execute(
            text("select platform_create_firm(:n, :s)"), {"n": name.strip(), "s": code}
        ).scalar_one()
    except IntegrityError as exc:
        db.rollback()
        raise conflict("FIRM_CODE_TAKEN", "This firm code is already used") from exc
    acting = act_in_firm(db, p, firm_id)
    audit.record(db, firm_id=firm_id, actor_user_id=p.user_id, action="firm.created", entity_type="firm",
                 entity_id=firm_id, meta={"via": "platform"})  # fmt: skip
    create_user(
        db,
        acting,
        login=admin_login,
        email=admin_email,
        name=admin_name,
        role=Role.ADMIN,
        password=admin_password,
    )  # commits the firm, its audit entry and its first admin together
    return firm_id
