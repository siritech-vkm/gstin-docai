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
