import uuid

from fastapi import APIRouter

from app.clients import service
from app.clients.models import Client, GstRegistration, ReturnPeriod
from app.clients.schemas import (
    ClientCreateIn,
    ClientOut,
    ClientUpdateIn,
    PeriodCreateIn,
    PeriodOut,
    RegistrationCreateIn,
    RegistrationOut,
    RegistrationUpdateIn,
)
from app.identity.deps import CanRead, CanWriteClients, Db

router = APIRouter(tags=["clients"])


@router.get("/clients", response_model=list[ClientOut])
def list_clients(_: CanRead, db: Db, q: str | None = None, active: bool | None = None) -> list[Client]:
    return service.list_clients(db, q=q, active=active)


@router.post("/clients", response_model=ClientOut, status_code=201)
def create_client(body: ClientCreateIn, p: CanWriteClients, db: Db) -> Client:
    return service.create_client(db, p, body)


@router.get("/clients/{client_id}", response_model=ClientOut)
def get_client(client_id: uuid.UUID, _: CanRead, db: Db) -> Client:
    return service.get_client(db, client_id)


@router.patch("/clients/{client_id}", response_model=ClientOut)
def update_client(client_id: uuid.UUID, body: ClientUpdateIn, p: CanWriteClients, db: Db) -> Client:
    return service.update_client(db, p, client_id, body)


@router.get("/clients/{client_id}/registrations", response_model=list[RegistrationOut])
def list_registrations(client_id: uuid.UUID, _: CanRead, db: Db) -> list[GstRegistration]:
    return service.list_registrations(db, client_id)


@router.post("/clients/{client_id}/registrations", response_model=RegistrationOut, status_code=201)
def create_registration(
    client_id: uuid.UUID, body: RegistrationCreateIn, p: CanWriteClients, db: Db
) -> GstRegistration:
    return service.create_registration(db, p, client_id, body)


@router.get("/registrations/{registration_id}", response_model=RegistrationOut)
def get_registration(registration_id: uuid.UUID, _: CanRead, db: Db) -> GstRegistration:
    return service.get_registration(db, registration_id)


@router.patch("/registrations/{registration_id}", response_model=RegistrationOut)
def update_registration(
    registration_id: uuid.UUID, body: RegistrationUpdateIn, p: CanWriteClients, db: Db
) -> GstRegistration:
    return service.update_registration(db, p, registration_id, body)


@router.get("/registrations/{registration_id}/periods", response_model=list[PeriodOut])
def list_periods(registration_id: uuid.UUID, _: CanRead, db: Db) -> list[ReturnPeriod]:
    return service.list_periods(db, registration_id)


@router.post("/registrations/{registration_id}/periods", response_model=PeriodOut, status_code=201)
def create_period(
    registration_id: uuid.UUID, body: PeriodCreateIn, p: CanWriteClients, db: Db
) -> ReturnPeriod:
    return service.create_period(db, p, registration_id, year=body.year, month=body.month)


@router.get("/periods/{period_id}", response_model=PeriodOut)
def get_period(period_id: uuid.UUID, _: CanRead, db: Db) -> ReturnPeriod:
    return service.get_period(db, period_id)
