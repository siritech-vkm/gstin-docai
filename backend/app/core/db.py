"""Database engine, ORM base and tenant binding.

Tenant isolation, last line of defence: every tenant table has a Postgres RLS policy on
`app.firm_id`. The app connects as a non-owner role that cannot bypass RLS. The tenant is set
transaction-locally at the start of EVERY transaction (after_begin), so it can never leak between
requests through the connection pool. A transaction with no tenant sees zero tenant rows.
"""

import uuid
from collections.abc import Iterator
from datetime import datetime
from functools import lru_cache

from sqlalchemy import DateTime, Engine, MetaData, create_engine, event, func, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from app.core.config import get_settings
from app.core.ids import uuid7

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class IdMixin:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


TENANT_KEY = "firm_id"
_SET_TENANT = text("select set_config('app.firm_id', :v, true)")


@event.listens_for(Session, "after_begin")
def _bind_tenant_on_begin(session: Session, _txn: object, connection: object) -> None:
    firm_id = session.info.get(TENANT_KEY)
    connection.execute(_SET_TENANT, {"v": str(firm_id) if firm_id else ""})  # type: ignore[attr-defined]


def bind_tenant(db: Session, firm_id: uuid.UUID) -> None:
    """Bind the session to a firm for the rest of its life (current and future transactions)."""
    db.info[TENANT_KEY] = firm_id
    db.execute(_SET_TENANT, {"v": str(firm_id)})


@lru_cache
def engine() -> Engine:
    s = get_settings()
    return create_engine(
        s.database_url.get_secret_value(), pool_pre_ping=True, pool_size=5, max_overflow=5,
        hide_parameters=True,  # errors and logs must not carry row values (invoice data, password hashes)
    )  # fmt: skip


@lru_cache
def _factory() -> sessionmaker[Session]:
    return sessionmaker(engine(), expire_on_commit=False)


def new_session() -> Session:
    """A session outside a request (the worker). Bind a tenant before touching tenant tables."""
    return _factory()()


def get_db() -> Iterator[Session]:
    """FastAPI dependency. Endpoints commit explicitly; anything uncommitted is rolled back."""
    db = _factory()()
    try:
        yield db
    finally:
        db.rollback()
        db.close()
