import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.clients.models import Client, FilingFrequency, GstRegistration, ReturnPeriod
from app.clients.schemas import ClientCreateIn, ClientUpdateIn, RegistrationCreateIn, RegistrationUpdateIn
from app.core.errors import AppError, conflict, not_found
from app.gst.identifiers import is_valid_gstin, state_code
from app.gst.reference import STATES
from app.identity.service import Principal

IST = ZoneInfo("Asia/Kolkata")
GST_START = (2017, 7)
QUARTER_END_MONTHS = frozenset({3, 6, 9, 12})
_CLIENT_FIELDS = (
    "legal_name",
    "trade_name",
    "pan",
    "address",
    "contact_name",
    "contact_email",
    "contact_phone",
)


def _snapshot(obj: object, fields: tuple[str, ...]) -> dict[str, object]:
    return {f: getattr(obj, f) for f in fields}


def _check_version(current: int, given: int) -> None:
    if current != given:
        raise conflict("VERSION_CONFLICT", "This record was changed by someone else. Reload and try again")


# --- clients ---


def list_clients(db: Session, *, q: str | None, active: bool | None) -> list[Client]:
    stmt = select(Client).order_by(Client.legal_name)
    if q and q.strip():
        # Escape LIKE wildcards: a search for "50%" or "A_B" means those characters literally.
        term = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{term}%"
        by_gstin = (
            select(GstRegistration.id)
            .where(GstRegistration.client_id == Client.id, GstRegistration.gstin.ilike(like, escape="\\"))
            .exists()
        )
        stmt = stmt.where(
            Client.legal_name.ilike(like, escape="\\")
            | Client.trade_name.ilike(like, escape="\\")
            | Client.pan.ilike(like, escape="\\")
            | by_gstin
        )
    if active is not None:
        stmt = stmt.where(Client.is_active.is_(active))
    return list(db.scalars(stmt))


def get_client(db: Session, client_id: uuid.UUID, *, lock: bool = False) -> Client:
    c = db.get(Client, client_id, with_for_update=lock)
    if c is None:
        raise not_found("Client")
    return c


def _unique(db: Session, op: Callable[[], None], code: str, message: str) -> None:
    """Run flush/commit; turn a unique-key violation into a 409 instead of a 500."""
    try:
        op()
    except IntegrityError as exc:
        db.rollback()
        if getattr(exc.orig, "sqlstate", None) != "23505":  # unique_violation only
            raise
        raise conflict(code, message) from exc


def _commit_unique(db: Session, code: str, message: str) -> None:
    _unique(db, db.commit, code, message)


def _flush_unique(db: Session, code: str, message: str) -> None:
    _unique(db, db.flush, code, message)


def create_client(db: Session, p: Principal, body: ClientCreateIn) -> Client:
    c = Client(firm_id=p.firm_id, created_by=p.user_id, **body.model_dump())
    c.legal_name = c.legal_name.strip()
    db.add(c)
    _flush_unique(db, "PAN_TAKEN", "Another client already has this PAN")
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="client.created",
                 entity_type="client", entity_id=c.id)  # fmt: skip
    _commit_unique(db, "PAN_TAKEN", "Another client already has this PAN")
    return c


def update_client(db: Session, p: Principal, client_id: uuid.UUID, body: ClientUpdateIn) -> Client:
    c = get_client(db, client_id, lock=True)
    _check_version(c.version, body.version)
    new_pan = body.pan
    if new_pan != c.pan and new_pan is not None:
        gstins = db.scalars(select(GstRegistration.gstin).where(GstRegistration.client_id == c.id)).all()
        if any(g[2:12] != new_pan for g in gstins):
            raise AppError(
                422, "PAN_GSTIN_MISMATCH", "PAN does not match this client's existing GST registrations"
            )
    fields = (*_CLIENT_FIELDS, "is_active")
    before = _snapshot(c, fields)
    for k, v in body.model_dump(exclude={"version"}).items():
        setattr(c, k, v.strip() if k == "legal_name" else v)
    c.version += 1
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="client.updated",
                 entity_type="client", entity_id=c.id,
                 meta={"changed": sorted(audit.changes(before, _snapshot(c, fields)))})  # fmt: skip
    _commit_unique(db, "PAN_TAKEN", "Another client already has this PAN")
    return c


# --- GST registrations ---


def list_registrations(db: Session, client_id: uuid.UUID) -> list[GstRegistration]:
    get_client(db, client_id)
    stmt = (
        select(GstRegistration).where(GstRegistration.client_id == client_id).order_by(GstRegistration.gstin)
    )
    return list(db.scalars(stmt))


def get_registration(db: Session, registration_id: uuid.UUID, *, lock: bool = False) -> GstRegistration:
    r = db.get(GstRegistration, registration_id, with_for_update=lock)
    if r is None:
        raise not_found("GST registration")
    return r


def create_registration(
    db: Session, p: Principal, client_id: uuid.UUID, body: RegistrationCreateIn
) -> GstRegistration:
    client = get_client(db, client_id)
    gstin = body.gstin
    if not is_valid_gstin(gstin):
        raise AppError(422, "GSTIN_INVALID", "GSTIN format or check digit is invalid")
    sc = state_code(gstin)
    if sc not in STATES:
        raise AppError(422, "GSTIN_STATE_UNKNOWN", f"Unknown state code {sc}")
    if client.pan and gstin[2:12] != client.pan:
        raise AppError(422, "PAN_GSTIN_MISMATCH", "GSTIN does not contain this client's PAN")
    r = GstRegistration(
        firm_id=p.firm_id, created_by=p.user_id, client_id=client.id, gstin=gstin, state_code=sc,
        registration_type=body.registration_type.value, filing_frequency=body.filing_frequency.value,
        einvoice_policy=body.einvoice_policy.value if body.einvoice_policy else None,
    )  # fmt: skip
    db.add(r)
    _flush_unique(db, "GSTIN_TAKEN", "This GSTIN is already registered in the firm")
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="registration.created",
                 entity_type="gst_registration", entity_id=r.id, meta={"client_id": str(client.id)})  # fmt: skip
    _commit_unique(db, "GSTIN_TAKEN", "This GSTIN is already registered in the firm")
    return r


def update_registration(
    db: Session, p: Principal, registration_id: uuid.UUID, body: RegistrationUpdateIn
) -> GstRegistration:
    r = get_registration(db, registration_id, lock=True)
    _check_version(r.version, body.version)
    fields = ("registration_type", "filing_frequency", "einvoice_policy", "is_active")
    before = _snapshot(r, fields)
    r.registration_type = body.registration_type.value
    r.filing_frequency = body.filing_frequency.value
    r.einvoice_policy = body.einvoice_policy.value if body.einvoice_policy else None
    r.is_active = body.is_active
    r.version += 1
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="registration.updated",
                 entity_type="gst_registration", entity_id=r.id,
                 meta=audit.changes(before, _snapshot(r, fields)))  # fmt: skip
    db.commit()
    return r


# --- return periods ---


def list_periods(db: Session, registration_id: uuid.UUID) -> list[ReturnPeriod]:
    get_registration(db, registration_id)
    stmt = (
        select(ReturnPeriod)
        .where(ReturnPeriod.registration_id == registration_id)
        .order_by(ReturnPeriod.year.desc(), ReturnPeriod.month.desc())
    )
    return list(db.scalars(stmt))


def get_period(db: Session, period_id: uuid.UUID) -> ReturnPeriod:
    rp = db.get(ReturnPeriod, period_id)
    if rp is None:
        raise not_found("Return period")
    return rp


def create_period(
    db: Session,
    p: Principal,
    registration_id: uuid.UUID,
    *,
    year: int,
    month: int,
    now: datetime | None = None,
) -> ReturnPeriod:
    r = get_registration(db, registration_id)
    if not r.is_active:
        raise AppError(422, "REGISTRATION_INACTIVE", "This GST registration is inactive")
    today = (now or datetime.now(IST)).astimezone(IST)
    if (year, month) < GST_START:
        raise AppError(422, "PERIOD_BEFORE_GST", "GST returns start from July 2017")
    if (year, month) > (today.year, today.month):
        raise AppError(422, "PERIOD_IN_FUTURE", "Cannot open a return period in the future")
    if r.filing_frequency == FilingFrequency.QUARTERLY and month not in QUARTER_END_MONTHS:
        raise AppError(
            422, "QRMP_QUARTER_END_ONLY",
            "Quarterly (QRMP) filers file GSTR-1 for the quarter-end month. IFF is not supported yet",
        )  # fmt: skip
    rp = ReturnPeriod(
        firm_id=p.firm_id,
        created_by=p.user_id,
        registration_id=r.id,
        return_type="GSTR1",
        year=year,
        month=month,
    )
    db.add(rp)
    _flush_unique(db, "PERIOD_EXISTS", "This return period already exists")
    audit.record(db, firm_id=p.firm_id, actor_user_id=p.user_id, action="period.created",
                 entity_type="return_period", entity_id=rp.id,
                 meta={"registration_id": str(r.id), "period": f"{year}-{month:02d}"})  # fmt: skip
    _commit_unique(db, "PERIOD_EXISTS", "This return period already exists")
    return rp


@dataclass(frozen=True)
class PeriodLabel:
    client_id: uuid.UUID
    client_name: str
    gstin: str
    return_type: str
    year: int
    month: int


def period_labels(db: Session, period_ids: list[uuid.UUID]) -> dict[uuid.UUID, PeriodLabel]:
    """Who and when each period is, for lists that span clients (the dashboard)."""
    if not period_ids:
        return {}
    rows = db.execute(
        select(ReturnPeriod.id, Client.id, Client.legal_name, GstRegistration.gstin, ReturnPeriod.return_type,
               ReturnPeriod.year, ReturnPeriod.month)
        .join(GstRegistration, GstRegistration.id == ReturnPeriod.registration_id)
        .join(Client, Client.id == GstRegistration.client_id)
        .where(ReturnPeriod.id.in_(period_ids))
    )  # fmt: skip
    return {r[0]: PeriodLabel(*r[1:]) for r in rows}
