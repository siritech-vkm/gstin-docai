"""Foundation: firms, users, sessions, clients, GST registrations, return periods, audit events.

Security model (architecture doc §8.1):
- Tables are owned by the migration role. The app connects as `gstin_app` (created by infra/bootstrap,
  not here), which is NOT the owner and has no BYPASSRLS, so RLS applies to it.
- Every tenant table has a policy on current_setting('app.firm_id'). With no tenant set, zero rows.
- audit_events: the app role may INSERT and SELECT only, so the log is append-only.
- Two SECURITY DEFINER functions are the only pre-authentication lookups. They return ids only.

Revision ID: 0001
Revises:
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "gstin_app"
TENANT_TABLES = ("users", "sessions", "clients", "gst_registrations", "return_periods", "audit_events")
TENANT = "nullif(current_setting('app.firm_id', true), '')::uuid"


def _ts() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def _firm_fk() -> sa.Column:
    return sa.Column("firm_id", sa.Uuid(), sa.ForeignKey("firms.id", name=None), nullable=False)


def upgrade() -> None:
    op.create_table(
        "firms",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(63), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        *_ts(),
    )

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _firm_fk(),
        sa.Column("email", sa.String(254), nullable=False, unique=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("must_change_password", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("mfa_enabled", sa.Boolean(), nullable=False),
        sa.Column("mfa_secret_enc", sa.Text()),
        sa.Column("mfa_last_step", sa.Integer()),
        sa.Column("failed_logins", sa.Integer(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.Integer(), nullable=False),
        *_ts(),
        sa.UniqueConstraint("firm_id", "id", name="uq_users_firm_id_id"),
        sa.CheckConstraint("role in ('admin','preparer','reviewer','auditor')", name="role_valid"),
        sa.CheckConstraint("email = lower(email)", name="email_lower"),
    )
    op.create_index("ix_users_firm_id", "users", ["firm_id"])

    op.create_table(
        "sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _firm_fk(),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(32), nullable=False, unique=True),
        sa.Column("csrf_hash", sa.LargeBinary(32), nullable=False),
        sa.Column("mfa_ok", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("ip", sa.String(64)),
        sa.Column("user_agent", sa.String(300)),
        sa.ForeignKeyConstraint(
            ["firm_id", "user_id"], ["users.firm_id", "users.id"], name="fk_sessions_user"
        ),
    )
    op.create_index("ix_sessions_firm_id", "sessions", ["firm_id"])
    op.create_index("ix_sessions_user_id", "sessions", ["user_id"])

    op.create_table(
        "clients",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _firm_fk(),
        sa.Column("legal_name", sa.String(200), nullable=False),
        sa.Column("trade_name", sa.String(200)),
        sa.Column("pan", sa.String(10)),
        sa.Column("address", sa.Text()),
        sa.Column("contact_name", sa.String(200)),
        sa.Column("contact_email", sa.String(254)),
        sa.Column("contact_phone", sa.String(20)),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        *_ts(),
        sa.UniqueConstraint("firm_id", "id", name="uq_clients_firm_id_id"),
        sa.CheckConstraint("pan ~ '^[A-Z]{5}[0-9]{4}[A-Z]$'", name="pan_format"),
    )
    op.create_index("ix_clients_firm_id", "clients", ["firm_id"])
    op.create_index(
        "uq_clients_firm_pan",
        "clients",
        ["firm_id", "pan"],
        unique=True,
        postgresql_where=sa.text("pan IS NOT NULL"),
    )

    op.create_table(
        "gst_registrations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _firm_fk(),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("gstin", sa.String(15), nullable=False),
        sa.Column("state_code", sa.String(2), nullable=False),
        sa.Column("registration_type", sa.String(20), nullable=False),
        sa.Column("filing_frequency", sa.String(10), nullable=False),
        sa.Column("einvoice_policy", sa.String(20)),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        *_ts(),
        sa.UniqueConstraint("firm_id", "gstin", name="uq_gst_registrations_firm_gstin"),
        sa.UniqueConstraint("firm_id", "id", name="uq_gst_registrations_firm_id_id"),
        sa.ForeignKeyConstraint(
            ["firm_id", "client_id"], ["clients.firm_id", "clients.id"], name="fk_gst_registrations_client"
        ),
        sa.CheckConstraint("gstin ~ '^[0-9]{2}[A-Z0-9]{13}$'", name="gstin_shape"),
        sa.CheckConstraint("state_code = left(gstin, 2)", name="state_matches_gstin"),
        sa.CheckConstraint(
            "registration_type in ('regular','composition','sez_unit','sez_developer')", name="type_valid"
        ),
        sa.CheckConstraint("filing_frequency in ('monthly','quarterly')", name="frequency_valid"),
        sa.CheckConstraint("einvoice_policy in ('include_all','exclude_irn')", name="einvoice_policy_valid"),
    )
    op.create_index("ix_gst_registrations_firm_id", "gst_registrations", ["firm_id"])
    op.create_index("ix_gst_registrations_client_id", "gst_registrations", ["client_id"])

    op.create_table(
        "return_periods",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _firm_fk(),
        sa.Column("registration_id", sa.Uuid(), nullable=False),
        sa.Column("return_type", sa.String(10), nullable=False),
        sa.Column("year", sa.SmallInteger(), nullable=False),
        sa.Column("month", sa.SmallInteger(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        *_ts(),
        sa.UniqueConstraint(
            "registration_id", "return_type", "year", "month", name="uq_return_periods_registration_period"
        ),
        sa.UniqueConstraint("firm_id", "id", name="uq_return_periods_firm_id_id"),
        sa.ForeignKeyConstraint(
            ["firm_id", "registration_id"],
            ["gst_registrations.firm_id", "gst_registrations.id"],
            name="fk_return_periods_registration",
        ),
        sa.CheckConstraint("month between 1 and 12", name="month_valid"),
        sa.CheckConstraint("return_type in ('GSTR1')", name="return_type_valid"),
    )
    op.create_index("ix_return_periods_firm_id", "return_periods", ["firm_id"])
    op.create_index("ix_return_periods_registration_id", "return_periods", ["registration_id"])

    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _firm_fk(),
        sa.Column("actor_user_id", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("entity_type", sa.String(40), nullable=False),
        sa.Column("entity_id", sa.Uuid()),
        sa.Column("metadata", pg.JSONB(), nullable=False),
        sa.Column("request_id", sa.String(64)),
        sa.Column("ip", sa.String(64)),
        sa.Column("user_agent", sa.String(300)),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_audit_events_firm_id", "audit_events", ["firm_id"])

    # --- Row-level security ---
    op.execute("ALTER TABLE firms ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_isolation ON firms USING (id = {TENANT})")
    for t in TENANT_TABLES:
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {t} USING (firm_id = {TENANT}) WITH CHECK (firm_id = {TENANT})"
        )

    # --- Grants to the app role (least privilege) ---
    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    op.execute(f"GRANT SELECT ON firms TO {APP_ROLE}")
    for t in ("users", "sessions", "clients", "gst_registrations", "return_periods"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {t} TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON audit_events TO {APP_ROLE}")

    # --- Pre-authentication lookups (ids only) ---
    op.execute(
        """
        CREATE FUNCTION auth_find_user(p_email text) RETURNS TABLE (id uuid, firm_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
            SELECT u.id, u.firm_id FROM users u JOIN firms f ON f.id = u.firm_id
            WHERE u.email = lower(p_email) AND f.is_active
        $$;
        CREATE FUNCTION auth_find_session(p_token_hash bytea) RETURNS TABLE (id uuid, firm_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
            SELECT s.id, s.firm_id FROM sessions s JOIN firms f ON f.id = s.firm_id
            WHERE s.token_hash = p_token_hash AND s.revoked_at IS NULL AND f.is_active
        $$;
        REVOKE ALL ON FUNCTION auth_find_user(text) FROM PUBLIC;
        REVOKE ALL ON FUNCTION auth_find_session(bytea) FROM PUBLIC;
        """
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION auth_find_user(text) TO {APP_ROLE}")
    op.execute(f"GRANT EXECUTE ON FUNCTION auth_find_session(bytea) TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS auth_find_session(bytea)")
    op.execute("DROP FUNCTION IF EXISTS auth_find_user(text)")
    for t in ("audit_events", "return_periods", "gst_registrations", "clients", "sessions", "users", "firms"):
        op.drop_table(t)
