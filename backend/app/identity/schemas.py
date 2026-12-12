import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, EmailStr, Field

from app.identity.models import (
    FIRM_CODE_PATTERN,
    LOGIN_PATTERN,
    PHONE_PATTERN,
    MfaMethod,
    OtherRolesPolicy,
    Role,
)

Login = Annotated[
    str,
    BeforeValidator(lambda v: v.strip().lower() if isinstance(v, str) else v),
    Field(pattern=LOGIN_PATTERN, description="3-64 characters: a-z, 0-9, dot, hyphen, underscore"),
]
Phone = Annotated[str, Field(pattern=PHONE_PATTERN, description="E.164, for example +919876543210")]


class LoginIn(BaseModel):
    firm_code: str = Field(min_length=1, max_length=63)
    login: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    totp_code: str | None = Field(default=None, max_length=6)
    sms_code: str | None = Field(default=None, max_length=6)
    send_sms: bool = Field(default=False, description="Password step only: text a code to the login's phone")


class MeOut(BaseModel):
    user_id: uuid.UUID
    firm_id: uuid.UUID
    firm_name: str
    firm_code: str
    login: str
    email: str
    name: str
    role: Role
    stage: str = Field(description="full | change_password | mfa_setup")
    permissions: list[str]
    csrf_token: str | None = Field(default=None, description="Only returned at login")


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class MfaSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


class MfaVerifyIn(BaseModel):
    code: str = Field(pattern=r"^\d{6}$")


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    login: str
    email: str
    phone: str | None
    name: str
    role: Role
    is_active: bool
    mfa_enabled: bool
    must_change_password: bool
    last_login_at: datetime | None
    version: int


class UserCreateIn(BaseModel):
    login: Login
    email: EmailStr
    phone: Phone | None = None
    name: str = Field(min_length=1, max_length=200)
    role: Role
    initial_password: str = Field(min_length=1, max_length=256)


class UserUpdateIn(BaseModel):
    version: int
    name: str | None = Field(default=None, min_length=1, max_length=200)
    role: Role | None = None
    is_active: bool | None = None
    email: EmailStr | None = None
    phone: Phone | None = None
    clear_phone: bool = False


class PasswordResetIn(BaseModel):
    new_password: str = Field(min_length=1, max_length=256)


class UserRefOut(BaseModel):
    id: uuid.UUID
    login: str
    name: str


class FirmSecurityIn(BaseModel):
    mfa_method: MfaMethod
    mfa_other_roles: OtherRolesPolicy


class FirmSecurityOut(FirmSecurityIn):
    sms_available: bool = Field(description="Whether this server can send SMS codes")


class FirmOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str = Field(description="Firm code")
    is_active: bool
    mfa_method: MfaMethod
    mfa_other_roles: OtherRolesPolicy
    created_at: datetime
    users: int


class FirmCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(pattern=FIRM_CODE_PATTERN)
    admin_login: Login
    admin_email: EmailStr
    admin_name: str = Field(min_length=1, max_length=200)
    admin_password: str = Field(min_length=1, max_length=256)
