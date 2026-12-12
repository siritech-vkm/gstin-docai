import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.clients.models import EinvoicePolicy, FilingFrequency, RegistrationType

PAN_PATTERN = r"^[A-Z]{5}[0-9]{4}[A-Z]$"


def _blank_to_none(v: object) -> object:
    return None if isinstance(v, str) and not v.strip() else v


class ClientFields(BaseModel):
    legal_name: str = Field(min_length=1, max_length=200)
    trade_name: str | None = Field(default=None, max_length=200)
    pan: str | None = Field(default=None, pattern=PAN_PATTERN)
    address: str | None = Field(default=None, max_length=1000)
    contact_name: str | None = Field(default=None, max_length=200)
    contact_email: EmailStr | None = None
    contact_phone: str | None = Field(default=None, pattern=r"^[0-9+\- ]{6,20}$")

    @field_validator("trade_name", "address", "contact_name", "contact_email", "contact_phone", mode="before")
    @classmethod
    def _blank(cls, v: object) -> object:
        v = _blank_to_none(v)
        return v.strip() if isinstance(v, str) else v

    @field_validator("pan", mode="before")
    @classmethod
    def _pan(cls, v: object) -> object:
        v = _blank_to_none(v)
        return v.strip().upper() if isinstance(v, str) else v


class ClientCreateIn(ClientFields):
    pass


class ClientUpdateIn(ClientFields):
    version: int
    is_active: bool


class ClientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_by: uuid.UUID | None = Field(
        description="User id of the login that created it; null if older than v0.4.3"
    )
    legal_name: str
    trade_name: str | None
    pan: str | None
    address: str | None
    contact_name: str | None
    contact_email: str | None
    contact_phone: str | None
    is_active: bool
    version: int
    created_at: datetime


class RegistrationCreateIn(BaseModel):
    gstin: str = Field(min_length=15, max_length=15)
    registration_type: RegistrationType
    filing_frequency: FilingFrequency
    einvoice_policy: EinvoicePolicy | None = None

    @field_validator("gstin", mode="before")
    @classmethod
    def _upper(cls, v: object) -> object:
        return v.strip().upper() if isinstance(v, str) else v


class RegistrationUpdateIn(BaseModel):
    version: int
    registration_type: RegistrationType
    filing_frequency: FilingFrequency
    einvoice_policy: EinvoicePolicy | None
    is_active: bool


class RegistrationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_by: uuid.UUID | None = Field(
        description="User id of the login that created it; null if older than v0.4.3"
    )
    client_id: uuid.UUID
    gstin: str
    state_code: str
    registration_type: RegistrationType
    filing_frequency: FilingFrequency
    einvoice_policy: EinvoicePolicy | None
    is_active: bool
    version: int


class PeriodCreateIn(BaseModel):
    year: int = Field(ge=2017, le=2100)
    month: int = Field(ge=1, le=12)


class PeriodOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_by: uuid.UUID | None = Field(
        description="User id of the login that created it; null if older than v0.4.3"
    )
    registration_id: uuid.UUID
    return_type: str
    year: int
    month: int
    status: str
