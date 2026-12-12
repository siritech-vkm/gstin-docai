import uuid
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, TimestampMixin


class RegistrationType(StrEnum):
    REGULAR = "regular"
    COMPOSITION = "composition"
    SEZ_UNIT = "sez_unit"
    SEZ_DEVELOPER = "sez_developer"


class FilingFrequency(StrEnum):
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"  # QRMP


class EinvoicePolicy(StrEnum):
    """What to do with IRN-bearing B2B invoices that the IRP already auto-populates into GSTR-1."""

    INCLUDE_ALL = "include_all"
    EXCLUDE_IRN = "exclude_irn"


class PeriodStatus(StrEnum):
    OPEN = "open"


class Client(IdMixin, TimestampMixin, Base):
    __tablename__ = "clients"
    __table_args__ = (
        ForeignKeyConstraint(
            ["firm_id", "created_by"], ["users.firm_id", "users.id"], name="fk_clients_created_by"
        ),
        Index("uq_clients_firm_pan", "firm_id", "pan", unique=True, postgresql_where=text("pan IS NOT NULL")),
        UniqueConstraint("firm_id", "id", name="uq_clients_firm_id_id"),  # target of tenant-safe FKs
    )

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"), index=True)
    # The login that created it. NULL only for records made before this was tracked (v0.4.3).
    created_by: Mapped[uuid.UUID | None] = mapped_column()
    legal_name: Mapped[str] = mapped_column(String(200))
    trade_name: Mapped[str | None] = mapped_column(String(200))
    pan: Mapped[str | None] = mapped_column(String(10))
    address: Mapped[str | None] = mapped_column(Text)
    contact_name: Mapped[str | None] = mapped_column(String(200))
    contact_email: Mapped[str | None] = mapped_column(String(254))
    contact_phone: Mapped[str | None] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)


class GstRegistration(IdMixin, TimestampMixin, Base):
    __tablename__ = "gst_registrations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["firm_id", "created_by"], ["users.firm_id", "users.id"], name="fk_gst_registrations_created_by"
        ),
        UniqueConstraint("firm_id", "gstin", name="uq_gst_registrations_firm_gstin"),
        UniqueConstraint("firm_id", "id", name="uq_gst_registrations_firm_id_id"),
        # FK checks bypass RLS; the composite key makes cross-tenant parents impossible at the DB level.
        ForeignKeyConstraint(
            ["firm_id", "client_id"], ["clients.firm_id", "clients.id"], name="fk_gst_registrations_client"
        ),
    )

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"), index=True)
    # The login that created it. NULL only for records made before this was tracked (v0.4.3).
    created_by: Mapped[uuid.UUID | None] = mapped_column()
    client_id: Mapped[uuid.UUID] = mapped_column(index=True)
    gstin: Mapped[str] = mapped_column(String(15))  # immutable after creation
    state_code: Mapped[str] = mapped_column(String(2))
    registration_type: Mapped[str] = mapped_column(String(20))
    filing_frequency: Mapped[str] = mapped_column(String(10))
    # Required before a return can be generated; deliberately no default (architecture doc §7.1).
    einvoice_policy: Mapped[str | None] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)


class ReturnPeriod(IdMixin, TimestampMixin, Base):
    __tablename__ = "return_periods"
    __table_args__ = (
        ForeignKeyConstraint(
            ["firm_id", "created_by"], ["users.firm_id", "users.id"], name="fk_return_periods_created_by"
        ),
        UniqueConstraint(
            "registration_id", "return_type", "year", "month", name="uq_return_periods_registration_period"
        ),
        UniqueConstraint("firm_id", "id", name="uq_return_periods_firm_id_id"),
        ForeignKeyConstraint(
            ["firm_id", "registration_id"],
            ["gst_registrations.firm_id", "gst_registrations.id"],
            name="fk_return_periods_registration",
        ),
    )

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firms.id"), index=True)
    # The login that created it. NULL only for records made before this was tracked (v0.4.3).
    created_by: Mapped[uuid.UUID | None] = mapped_column()
    registration_id: Mapped[uuid.UUID] = mapped_column(index=True)
    return_type: Mapped[str] = mapped_column(String(10))
    year: Mapped[int] = mapped_column(SmallInteger)
    month: Mapped[int] = mapped_column(SmallInteger)
    status: Mapped[str] = mapped_column(String(20), default=PeriodStatus.OPEN.value)
