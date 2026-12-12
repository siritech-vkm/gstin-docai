"""The hand-written migration and the ORM models must describe exactly the same schema."""

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

import app.models  # noqa: F401
from app.core.db import Base
from tests.integration.conftest import OWNER_URL


def test_models_match_migrations():
    eng = create_engine(OWNER_URL)
    with eng.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    eng.dispose()
    assert diff == [], diff


def test_0004_backfills_logins_and_created_by_and_round_trips(owner):
    """Existing users get unique per-firm logins from their email; created_by comes from the audit log."""
    import os
    import uuid

    from alembic.config import Config
    from sqlalchemy import text

    from alembic import command

    cfg = Config(os.path.join(os.path.dirname(__file__), "..", "..", "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", OWNER_URL.replace("%", "%%"))
    owner.close()
    command.downgrade(cfg, "0003")
    try:
        firm, u1, u2, client = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        eng = create_engine(OWNER_URL)
        with eng.begin() as c:
            c.execute(
                text("insert into firms (id, name, slug, is_active) values (:f, 'F', 'f-one', true)"),
                {"f": firm},
            )
            for uid, email in ((u1, "ravi@a.in"), (u2, "Ravi@b.in")):
                c.execute(
                    text("insert into users (id, firm_id, email, name, role, password_hash, must_change_password,"
                         " is_active, mfa_enabled, failed_logins, version)"
                         " values (:i, :f, lower(:e), 'R', 'preparer', 'x', false, true, false, 0, 1)"),
                    {"i": uid, "f": firm, "e": email},
                )  # fmt: skip
            c.execute(text("insert into clients (id, firm_id, legal_name, is_active, version)"
                           " values (:c, :f, 'Client', true, 1)"), {"c": client, "f": firm})  # fmt: skip
            c.execute(text("insert into audit_events (id, firm_id, actor_user_id, action, entity_type, entity_id, metadata)"
                           " values (gen_random_uuid(), :f, :u, 'client.created', 'client', :c, '{}')"),
                      {"f": firm, "u": u2, "c": client})  # fmt: skip
        command.upgrade(cfg, "head")
        with eng.connect() as c:
            logins = dict(
                c.execute(text("select id, login from users where firm_id = :f"), {"f": firm}).all()
            )
            created_by = c.execute(
                text("select created_by from clients where id = :c"), {"c": client}
            ).scalar()
        assert sorted(logins.values()) == ["ravi", "ravi-2"]
        assert created_by == u2
        eng.dispose()
    finally:
        command.upgrade(cfg, "head")
