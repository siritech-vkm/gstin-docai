"""Alembic runs as the OWNER role (DATABASE_MIGRATION_URL), never as the app role."""

import os

from sqlalchemy import create_engine, pool

import app.models  # noqa: F401  (registers every table on Base.metadata)
from alembic import context
from app.core.db import Base

url = context.config.get_main_option("sqlalchemy.url") or os.environ.get("DATABASE_MIGRATION_URL")
if not url:
    raise SystemExit("DATABASE_MIGRATION_URL is not set")

engine = create_engine(url, poolclass=pool.NullPool)
with engine.connect() as conn:
    context.configure(connection=conn, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()
