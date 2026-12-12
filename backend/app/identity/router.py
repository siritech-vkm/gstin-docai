import uuid

from fastapi import APIRouter, Request, Response

from app.core.config import Settings
from app.identity import service
from app.identity.deps import (
    CSRF_COOKIE,
    SID_COOKIE,
    AnyStage,
    Authenticated,
    CanManagePlatform,
    CanManageUsers,
    CanRead,
    Cfg,
    Db,
)
from app.identity.models import User
from app.identity.schemas import (
    FirmCreateIn,
    FirmOut,
    FirmSecurityIn,
    FirmSecurityOut,
    LoginIn,
    MeOut,
    MfaSetupOut,
    MfaVerifyIn,
    PasswordChangeIn,
    PasswordResetIn,
    UserCreateIn,
    UserOut,
    UserRefOut,
    UserUpdateIn,
)

auth = APIRouter(prefix="/auth", tags=["auth"])
users = APIRouter(prefix="/users", tags=["users"])
firm = APIRouter(prefix="/firm", tags=["firm"])
platform = APIRouter(prefix="/platform", tags=["platform"])


def _me(db: Db, p: service.Principal, user: User, csrf: str | None = None) -> MeOut:
    f = service.get_firm(db, p.firm_id)
    return MeOut(
        user_id=user.id, firm_id=p.firm_id, firm_name=f.name, firm_code=f.slug, login=user.login,
        email=user.email, name=user.name, role=user.role, stage=p.stage, permissions=sorted(p.perms),
        csrf_token=csrf,
    )  # fmt: skip


def _set_cookies(resp: Response, settings: Settings, token: str, csrf: str) -> None:
    max_age = settings.session_absolute_hours * 3600
    common = {"secure": settings.cookie_secure, "samesite": "lax", "path": "/", "max_age": max_age}
    resp.set_cookie(SID_COOKIE, token, httponly=True, **common)  # type: ignore[arg-type]
    resp.set_cookie(CSRF_COOKIE, csrf, httponly=False, **common)  # type: ignore[arg-type]


@auth.post("/login", response_model=MeOut)
def login(body: LoginIn, request: Request, response: Response, db: Db, settings: Cfg) -> MeOut:
    """Sign in with firm code, login name and password.

    When a second factor is needed the answer is 401 `MFA_REQUIRED` with `details.methods` (`app`, `sms`).
    Send the same request again with `totp_code`, or with `send_sms: true` to get a text and then with
    `sms_code`.
    """
    r = service.login(
        db, settings, firm_code=body.firm_code, login_name=body.login, password=body.password,
        totp_code=body.totp_code, sms_code=body.sms_code, send_sms=body.send_sms,
        ip=request.client.host if request.client else None, user_agent=request.headers.get("user-agent"),
    )  # fmt: skip
    _set_cookies(response, settings, r.token, r.csrf)
    f = service.get_firm(db, r.user.firm_id)
    p = service.Principal(
        r.user.id, r.user.firm_id, r.session.id, r.user.role, service.stage_of(r.user, r.session, f)
    )
    return _me(db, p, r.user, r.csrf)


@auth.post("/logout", status_code=204)
def logout(p: AnyStage, response: Response, db: Db) -> None:
    service.logout(db, p)
    response.delete_cookie(SID_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


@auth.get("/me", response_model=MeOut)
def me(a: Authenticated, db: Db) -> MeOut:
    return _me(db, *a)


@auth.post("/password", status_code=204)
def change_password(body: PasswordChangeIn, a: Authenticated, db: Db) -> None:
    service.change_password(db, a[0], a[1], current=body.current_password, new=body.new_password)


@auth.post("/mfa/setup", response_model=MfaSetupOut)
def mfa_setup(a: Authenticated, db: Db, settings: Cfg) -> MfaSetupOut:
    secret, uri = service.mfa_setup(db, settings, a[0], a[1])
    return MfaSetupOut(secret=secret, otpauth_uri=uri)


@auth.post("/mfa/verify", status_code=204)
def mfa_verify(body: MfaVerifyIn, a: Authenticated, db: Db, settings: Cfg) -> None:
    service.mfa_verify(db, settings, a[0], a[1], code=body.code)


# --- users of the caller's firm (firm admin) ---


@users.get("", response_model=list[UserOut])
def list_users(_: CanManageUsers, db: Db) -> list[User]:
    return service.list_users(db)


@users.get("/directory", response_model=list[UserRefOut])
def user_directory(_: CanRead, db: Db) -> list[UserRefOut]:
    """Login names of the firm, for showing who created or uploaded a record."""
    return [UserRefOut(id=i, login=lg, name=n) for i, lg, n in service.user_directory(db)]


def _create(db: Db, p: service.Principal, body: UserCreateIn) -> User:
    return service.create_user(
        db, p, login=body.login, email=body.email, name=body.name, role=body.role,
        password=body.initial_password, phone=body.phone,
    )  # fmt: skip


def _update(db: Db, p: service.Principal, user_id: uuid.UUID, body: UserUpdateIn) -> User:
    return service.update_user(
        db, p, user_id, version=body.version, name=body.name, role=body.role, is_active=body.is_active,
        email=body.email, phone=body.phone, clear_phone=body.clear_phone,
    )  # fmt: skip


@users.post("", response_model=UserOut, status_code=201)
def create_user(body: UserCreateIn, p: CanManageUsers, db: Db) -> User:
    return _create(db, p, body)


@users.patch("/{user_id}", response_model=UserOut)
def update_user(user_id: uuid.UUID, body: UserUpdateIn, p: CanManageUsers, db: Db) -> User:
    return _update(db, p, user_id, body)


@users.post("/{user_id}/reset-password", status_code=204)
def reset_password(user_id: uuid.UUID, body: PasswordResetIn, p: CanManageUsers, db: Db) -> None:
    service.admin_reset_password(db, p, user_id, password=body.new_password)


@users.post("/{user_id}/reset-mfa", status_code=204)
def reset_mfa(user_id: uuid.UUID, p: CanManageUsers, db: Db) -> None:
    service.admin_reset_mfa(db, p, user_id)


# --- the caller's firm security settings (firm admin) ---


def _security(db: Db, settings: Settings, firm_id: uuid.UUID) -> FirmSecurityOut:
    f = service.get_firm(db, firm_id)
    return FirmSecurityOut(
        mfa_method=f.mfa_method,  # type: ignore[arg-type]
        mfa_other_roles=f.mfa_other_roles,  # type: ignore[arg-type]
        sms_available=settings.sms_provider != "disabled",
    )


@firm.get("/security", response_model=FirmSecurityOut)
def get_security(p: CanManageUsers, db: Db, settings: Cfg) -> FirmSecurityOut:
    return _security(db, settings, p.firm_id)


@firm.put("/security", response_model=FirmSecurityOut)
def put_security(body: FirmSecurityIn, p: CanManageUsers, db: Db, settings: Cfg) -> FirmSecurityOut:
    service.update_firm_security(
        db, settings, p, mfa_method=body.mfa_method, mfa_other_roles=body.mfa_other_roles
    )
    return _security(db, settings, p.firm_id)


# --- platform super-admin: firms, and each firm's logins and security settings ---


@platform.get("/firms", response_model=list[FirmOut])
def platform_firms(_: CanManagePlatform, db: Db) -> list[service.FirmSummary]:
    return service.platform_firms(db)


@platform.post("/firms", response_model=FirmOut, status_code=201)
def platform_create_firm(body: FirmCreateIn, p: CanManagePlatform, db: Db) -> service.FirmSummary:
    fid = service.platform_create_firm(
        db, p, name=body.name, code=body.code, admin_login=body.admin_login, admin_email=body.admin_email,
        admin_name=body.admin_name, admin_password=body.admin_password,
    )  # fmt: skip
    return next(f for f in service.platform_firms(db) if f.id == fid)


@platform.get("/firms/{firm_id}/users", response_model=list[UserOut])
def platform_users(firm_id: uuid.UUID, p: CanManagePlatform, db: Db) -> list[User]:
    service.act_in_firm(db, p, firm_id)
    return service.list_users(db)


@platform.post("/firms/{firm_id}/users", response_model=UserOut, status_code=201)
def platform_create_user(firm_id: uuid.UUID, body: UserCreateIn, p: CanManagePlatform, db: Db) -> User:
    return _create(db, service.act_in_firm(db, p, firm_id), body)


@platform.patch("/firms/{firm_id}/users/{user_id}", response_model=UserOut)
def platform_update_user(
    firm_id: uuid.UUID, user_id: uuid.UUID, body: UserUpdateIn, p: CanManagePlatform, db: Db
) -> User:
    return _update(db, service.act_in_firm(db, p, firm_id), user_id, body)


@platform.post("/firms/{firm_id}/users/{user_id}/reset-password", status_code=204)
def platform_reset_password(
    firm_id: uuid.UUID, user_id: uuid.UUID, body: PasswordResetIn, p: CanManagePlatform, db: Db
) -> None:
    service.admin_reset_password(db, service.act_in_firm(db, p, firm_id), user_id, password=body.new_password)


@platform.post("/firms/{firm_id}/users/{user_id}/reset-mfa", status_code=204)
def platform_reset_mfa(firm_id: uuid.UUID, user_id: uuid.UUID, p: CanManagePlatform, db: Db) -> None:
    service.admin_reset_mfa(db, service.act_in_firm(db, p, firm_id), user_id)


@platform.get("/firms/{firm_id}/security", response_model=FirmSecurityOut)
def platform_get_security(firm_id: uuid.UUID, p: CanManagePlatform, db: Db, settings: Cfg) -> FirmSecurityOut:
    service.act_in_firm(db, p, firm_id)
    return _security(db, settings, firm_id)


@platform.put("/firms/{firm_id}/security", response_model=FirmSecurityOut)
def platform_put_security(
    firm_id: uuid.UUID, body: FirmSecurityIn, p: CanManagePlatform, db: Db, settings: Cfg
) -> FirmSecurityOut:
    acting = service.act_in_firm(db, p, firm_id)
    service.update_firm_security(
        db, settings, acting, mfa_method=body.mfa_method, mfa_other_roles=body.mfa_other_roles
    )
    return _security(db, settings, firm_id)
