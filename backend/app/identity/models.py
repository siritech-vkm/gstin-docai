import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.expression import false

from app.core.db import Base, IdMixin, TimestampMixin


class Role(StrEnum):
    ADMIN = "admin"
    PREPARER = "preparer"
    REVIEWER = "reviewer"
    AUDITOR = "auditor"
    SUPERADMIN = "superadmin"  # platform operator; exists only in the platform firm, created by the CLI


FIRM_ROLES = frozenset({Role.ADMIN, Role.PREPARER, Role.REVIEWER, Role.AUDITOR})
# These roles always need a second factor, whatever the firm's policy says.
MFA_REQUIRED_ROLES = frozenset({Role.ADMIN, Role.REVIEWER, Role.SUPERADMIN})


class MfaMethod(StrEnum):
    APP = "app"  # authenticator app (TOTP)
    SMS = "sms"  # one-time code by SMS to the login's phone
    EITHER = "either"


class OtherRolesPolicy(StrEnum):
    REQUIRED = "required"
    OPTIONAL = "optional"


FIRM_CODE_PATTERN = r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$"
LOGIN_PATTERN = r"^[a-z0-9][a-z0-9._-]{2,63}$"
PHONE_PATTERN = r"^\+[1-9][0-9]{7,14}$"  # E.164


class Firm(IdMixin, TimestampMixin, Base):
    __tablename__ = "firms"
    # At most one operator (platform) firm.
    __table_args__ = (
        Index("uq_firms_one_platform", text("(true)"), unique=True, postgresql_where=text("is_platform")),
    )

    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(63), unique=True)  # the firm code typed at sign-in
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_platform: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    mfa_method: Mapped[str] = mapped_column(String(10), default=MfaMethod.APP.value, server_default="app")
    mfa_other_roles: Mapped[str] = mapped_column(
        String(10), default=OtherRolesPolicy.OPTIONAL.value, server_default="optional"
    )


class User(IdMixin, TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("firm_id", "id", name="uq_users_firm_id_id"),
        UniqueConstraint("firm_id", "login", name="uq_users_firm_login"),
    )

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"), index=True)
    # Sign-in name, unique within the firm, lower-case. Several logins may share one email.
    login: Mapped[str] = mapped_column(String(64))
    email: Mapped[str] = mapped_column(String(254), index=True)
    phone: Mapped[str | None] = mapped_column(String(16))  # E.164; receives SMS codes
    name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20))
    password_hash: Mapped[str] = mapped_column(Text)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    mfa_secret_enc: Mapped[str | None] = mapped_column(Text)
    mfa_last_step: Mapped[int | None] = mapped_column(Integer)  # replay protection

    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Optimistic-lock token for admin edits only (logins must not bump it). See service.update_user.
    version: Mapped[int] = mapped_column(Integer, default=1)


class UserSession(IdMixin, Base):
    __tablename__ = "sessions"
    __table_args__ = (
        ForeignKeyConstraint(["firm_id", "user_id"], ["users.firm_id", "users.id"], name="fk_sessions_user"),
    )

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(index=True)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    csrf_hash: Mapped[bytes] = mapped_column(LargeBinary(32))
    mfa_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(300))


class OtpChallenge(IdMixin, Base):
    """One SMS code. Only its hash is stored; it expires quickly and allows few attempts."""

    __tablename__ = "otp_challenges"
    __table_args__ = (
        ForeignKeyConstraint(
            ["firm_id", "user_id"], ["users.firm_id", "users.id"], name="fk_otp_challenges_user"
        ),
        Index("ix_otp_challenges_user_created", "user_id", "created_at"),
    )

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"))
    user_id: Mapped[uuid.UUID] = mapped_column()
    code_hash: Mapped[bytes] = mapped_column(LargeBinary(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
