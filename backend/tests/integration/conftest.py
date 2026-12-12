"""Integration tests run against a real Postgres with the production role model:
tables owned by `gstin_owner`, the API connected as `gstin_app` (RLS enforced).

TEST_PG_ADMIN_URL must point at a superuser connection on a disposable cluster, e.g.
  postgresql+psycopg://postgres@localhost:5433/postgres
The database `gstin_test` is dropped and recreated on every run.
"""

import os
import tempfile
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import pyotp
import pytest
from alembic.config import Config
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from alembic import command

ADMIN_URL = os.environ.get("TEST_PG_ADMIN_URL", "postgresql+psycopg://postgres@localhost:5433/postgres")
DB = "gstin_test"
OWNER_PW, APP_PW = "owner-test-pw", "app-test-pw"
PASSWORD = "Correct-Horse-Battery-9"
MFA_KEY = Fernet.generate_key().decode()

_admin = make_url(ADMIN_URL)
OWNER_URL = _admin.set(username="gstin_owner", password=OWNER_PW, database=DB).render_as_string(
    hide_password=False
)
APP_URL = _admin.set(username="gstin_app", password=APP_PW, database=DB).render_as_string(hide_password=False)


def _create_database() -> None:
    eng = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as c:
            for role, pw, extra in (("gstin_owner", OWNER_PW, ""), ("gstin_app", APP_PW, " NOBYPASSRLS")):
                exists = c.scalar(text("select 1 from pg_roles where rolname = :r"), {"r": role})
                verb = "ALTER" if exists else "CREATE"
                c.execute(text(f"{verb} ROLE {role} LOGIN PASSWORD '{pw}'{extra}"))
            c.execute(text(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)"))
            c.execute(text(f"CREATE DATABASE {DB} OWNER gstin_owner"))
            c.execute(text(f"GRANT CONNECT ON DATABASE {DB} TO gstin_app"))
    except Exception as exc:  # pragma: no cover - environment problem, make it obvious
        pytest.exit(f"Integration tests need Postgres at TEST_PG_ADMIN_URL={ADMIN_URL}: {exc}", returncode=2)
    finally:
        eng.dispose()
    db_admin = create_engine(_admin.set(database=DB), isolation_level="AUTOCOMMIT")
    with db_admin.connect() as c:
        c.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
        c.execute(text("ALTER SCHEMA public OWNER TO gstin_owner"))
    db_admin.dispose()


@pytest.fixture(scope="session", autouse=True)
def database() -> Iterator[None]:
    _create_database()
    cfg = Config(os.path.join(os.path.dirname(__file__), "..", "..", "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", OWNER_URL.replace("%", "%%"))
    command.upgrade(cfg, "head")

    os.environ.update(
        ENV="test", DATABASE_URL=APP_URL, DATABASE_MIGRATION_URL=OWNER_URL,
        MFA_ENCRYPTION_KEY=MFA_KEY, COOKIE_SECURE="false", SCANNER="disabled", EXTRACTION_PROVIDER="fake", SMS_PROVIDER="fake",
        STORAGE_DIR=tempfile.mkdtemp(prefix="gstin-test-storage-"),
    )  # fmt: skip
    reset_caches()
    yield
    from app.core import db

    db.engine().dispose()


def reset_caches() -> None:
    """Settings, engine, storage, scanner and provider are cached; clear them after changing the environment."""
    from app.core import config, db
    from app.documents import scanner, storage
    from app.extraction import provider
    from app.identity import sms

    config.get_settings.cache_clear()
    sms.get_sender.cache_clear()
    db.engine.cache_clear()
    db._factory.cache_clear()
    storage.get_storage.cache_clear()
    scanner.get_scanner.cache_clear()
    provider.get_provider.cache_clear()


@pytest.fixture
def owner() -> Iterator[Session]:
    """Owner-role session: bypasses RLS. For test setup and assertions only."""
    eng = create_engine(OWNER_URL)
    with Session(eng) as s:
        yield s
    eng.dispose()


@pytest.fixture(autouse=True)
def _clean(owner: Session) -> None:
    owner.execute(
        text(
            "TRUNCATE firms, users, sessions, clients, gst_registrations, return_periods, audit_events,"
            " otp_challenges, upload_batches, documents, jobs, extraction_runs, ai_usage, invoices, invoice_line_items"
        )
    )
    owner.commit()


@pytest.fixture
def app():
    from app.main import create_app

    return create_app()


@dataclass
class Actor:
    client: TestClient
    user_id: uuid.UUID
    firm_id: uuid.UUID
    login: str
    totp: pyotp.TOTP | None

    def __getattr__(self, name: str):  # delegate get/post/patch...
        return getattr(self.client, name)


class World:
    """Builds firms and signed-in users directly through the owner role (fast, deterministic)."""

    def __init__(self, owner: Session, app) -> None:
        self.owner, self.app = owner, app
        self.codes: dict[uuid.UUID, str] = {}

    def firm(self, slug: str, *, platform: bool = False, mfa_method: str = "app",
             mfa_other_roles: str = "optional") -> uuid.UUID:  # fmt: skip
        fid = uuid.uuid4()
        self.codes[fid] = slug
        self.owner.execute(
            text("insert into firms (id, name, slug, is_active, is_platform, mfa_method, mfa_other_roles)"
                 " values (:i, :n, :s, true, :p, :m, :o)"),
            {"i": fid, "n": f"Firm {slug}", "s": slug, "p": platform, "m": mfa_method, "o": mfa_other_roles},
        )  # fmt: skip
        self.owner.commit()
        return fid

    def user(self, firm_id: uuid.UUID, role: str, *, mfa: bool | None = None, must_change: bool = False,
             active: bool = True, phone: str | None = None) -> tuple[uuid.UUID, str, str | None]:  # fmt: skip
        from app.core import security

        uid = uuid.uuid4()
        login = f"{role}-{uid.hex[:8]}"
        needs_mfa = role in ("admin", "reviewer", "superadmin") if mfa is None else mfa
        secret = pyotp.random_base32() if needs_mfa else None
        self.owner.execute(
            text(
                "insert into users (id, firm_id, login, phone, email, name, role, password_hash, must_change_password, is_active,"
                " mfa_enabled, mfa_secret_enc, failed_logins, version)"
                " values (:id, :f, :l, :ph, :e, :n, :r, :h, :mc, :a, :m, :s, 0, 1)"
            ),
            {"id": uid, "f": firm_id, "l": login, "ph": phone, "e": f"{login}@example.com", "n": f"{role.title()} User", "r": role,
             "h": security.hash_password(PASSWORD), "mc": must_change, "a": active, "m": needs_mfa,
             "s": security.SecretBox(MFA_KEY).seal(secret) if secret else None},
        )  # fmt: skip
        self.owner.commit()
        return uid, login, secret

    def login(self, firm_id: uuid.UUID, role: str, **kw) -> Actor:
        uid, login, secret = self.user(firm_id, role, **kw)
        c = TestClient(self.app)
        totp = pyotp.TOTP(secret) if secret else None
        r = c.post("/api/v1/auth/login",
                   json={"firm_code": self.codes[firm_id], "login": login, "password": PASSWORD, "totp_code": totp.now() if totp else None})  # fmt: skip
        assert r.status_code == 200, r.text
        c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
        return Actor(c, uid, firm_id, login, totp)


@pytest.fixture
def world(owner: Session, app) -> World:
    return World(owner, app)


VALID_GSTIN_BODY = "29AAAAA0000A1Z"  # Karnataka, PAN AAAAA0000A, synthetic


def gstin(body14: str = VALID_GSTIN_BODY) -> str:
    from app.gst.identifiers import check_char

    return body14 + check_char(body14)
