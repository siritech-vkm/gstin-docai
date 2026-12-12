"""Identity: login names unique per firm, firm 2FA policy, SMS one-time codes, platform super-admin, created_by.

- users.login (unique per firm) replaces the globally unique email as the sign-in name. Existing users get a
  login derived from their email's local part, de-duplicated within the firm. Email stays, no longer unique.
- users.phone (E.164) for SMS codes.
- firms.mfa_method (app | sms | either) and firms.mfa_other_roles (required | optional). Admin, Reviewer and
  Super-admin always need 2FA.
- firms.is_platform marks the one operator firm whose users are platform super-admins.
- otp_challenges: hashed SMS codes with expiry and attempt count.
- created_by on clients, registrations and periods, backfilled from the audit log where it is known.

Revision ID: 0004
Revises: 0003
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "gstin_app"
TENANT = "nullif(current_setting('app.firm_id', true), '')::uuid"
LOGIN_RE = "^[a-z0-9][a-z0-9._-]{2,63}$"
CREATED_BY = (("clients", "client.created"), ("gst_registrations", "registration.created"),
              ("return_periods", "period.created"))  # fmt: skip


def _login_from_email(email: str) -> str:
    base = re.sub(r"[^a-z0-9._-]", "", email.split("@", 1)[0].lower())
    base = re.sub(r"^[^a-z0-9]+", "", base)[:56]
    return base if len(base) >= 3 else (base + "-user")[:56] if base else "user"


def upgrade() -> None:
    bind = op.get_bind()

    # --- firms: 2FA policy and the platform flag ---
    op.add_column("firms", sa.Column("is_platform", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("firms", sa.Column("mfa_method", sa.String(10), nullable=False, server_default="app"))
    op.add_column(
        "firms", sa.Column("mfa_other_roles", sa.String(10), nullable=False, server_default="optional")
    )
    op.create_check_constraint("mfa_method_valid", "firms", "mfa_method in ('app','sms','either')")
    op.create_check_constraint("mfa_other_roles_valid", "firms", "mfa_other_roles in ('required','optional')")
    op.execute("CREATE UNIQUE INDEX uq_firms_one_platform ON firms ((true)) WHERE is_platform")

    # --- users: login names, phone, super-admin role ---
    op.add_column("users", sa.Column("login", sa.String(64)))
    op.add_column("users", sa.Column("phone", sa.String(16)))
    taken: set[tuple[str, str]] = set()
    for uid, fid, email in bind.execute(
        sa.text("SELECT id, firm_id, email FROM users ORDER BY created_at, id")
    ):
        base, n = _login_from_email(email), 1
        login = base
        while (str(fid), login) in taken:
            n += 1
            login = f"{base}-{n}"
        taken.add((str(fid), login))
        bind.execute(sa.text("UPDATE users SET login = :l WHERE id = :i"), {"l": login, "i": uid})
    op.alter_column("users", "login", nullable=False)
    op.create_unique_constraint("uq_users_firm_login", "users", ["firm_id", "login"])
    op.create_check_constraint("login_valid", "users", f"login ~ '{LOGIN_RE}'")
    op.create_check_constraint("phone_e164", "users", r"phone ~ '^\+[1-9][0-9]{7,14}$'")
    op.execute("ALTER TABLE users DROP CONSTRAINT uq_users_email")
    op.create_index("ix_users_email", "users", ["email"])
    op.execute("ALTER TABLE users DROP CONSTRAINT ck_users_role_valid")
    op.create_check_constraint(
        "role_valid", "users", "role in ('admin','preparer','reviewer','auditor','superadmin')"
    )

    # --- SMS one-time codes ---
    op.create_table(
        "otp_challenges",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("firm_id", sa.Uuid(), sa.ForeignKey("firms.id"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.LargeBinary(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["firm_id", "user_id"], ["users.firm_id", "users.id"], name="fk_otp_challenges_user"
        ),
        sa.CheckConstraint("attempts >= 0", name="attempts_nonneg"),
    )
    op.create_index("ix_otp_challenges_user_created", "otp_challenges", ["user_id", "created_at"])
    op.execute("ALTER TABLE otp_challenges ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON otp_challenges USING (firm_id = {TENANT}) WITH CHECK (firm_id = {TENANT})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON otp_challenges TO {APP_ROLE}")

    # --- created_by on business records ---
    for table, action in CREATED_BY:
        op.add_column(table, sa.Column("created_by", sa.Uuid()))
        op.create_foreign_key(
            f"fk_{table}_created_by", table, "users", ["firm_id", "created_by"], ["firm_id", "id"]
        )
        op.execute(
            f"""UPDATE {table} t SET created_by = a.actor_user_id FROM audit_events a
                WHERE a.action = '{action}' AND a.entity_id = t.id AND a.firm_id = t.firm_id
                  AND a.actor_user_id IS NOT NULL"""
        )

    # --- grants and functions ---
    op.execute(f"GRANT UPDATE (mfa_method, mfa_other_roles, updated_at) ON firms TO {APP_ROLE}")
    op.execute("DROP FUNCTION auth_find_user(text)")
    op.execute(
        """
        CREATE FUNCTION auth_find_user(p_firm text, p_login text) RETURNS TABLE (id uuid, firm_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
            SELECT u.id, u.firm_id FROM users u JOIN firms f ON f.id = u.firm_id
            WHERE f.slug = lower(p_firm) AND u.login = lower(p_login) AND f.is_active
        $$;
        REVOKE ALL ON FUNCTION auth_find_user(text, text) FROM PUBLIC;

        -- Platform super-admin only: the API checks the caller's role before calling these.
        CREATE FUNCTION platform_firms() RETURNS TABLE (
            id uuid, name text, slug text, is_active boolean, mfa_method text, mfa_other_roles text,
            created_at timestamptz, users bigint)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
            SELECT f.id, f.name, f.slug, f.is_active, f.mfa_method, f.mfa_other_roles, f.created_at,
                   (SELECT count(*) FROM users u WHERE u.firm_id = f.id)
            FROM firms f WHERE NOT f.is_platform ORDER BY f.name
        $$;
        REVOKE ALL ON FUNCTION platform_firms() FROM PUBLIC;

        CREATE FUNCTION platform_create_firm(p_name text, p_slug text) RETURNS uuid
        LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
            INSERT INTO firms (id, name, slug, is_active, is_platform, mfa_method, mfa_other_roles,
                               created_at, updated_at)
            VALUES (gen_random_uuid(), p_name, p_slug, true, false, 'app', 'optional', now(), now())
            RETURNING id
        $$;
        REVOKE ALL ON FUNCTION platform_create_firm(text, text) FROM PUBLIC;
        """
    )
    for fn in ("auth_find_user(text, text)", "platform_firms()", "platform_create_firm(text, text)"):
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn} TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION platform_create_firm(text, text)")
    op.execute("DROP FUNCTION platform_firms()")
    op.execute("DROP FUNCTION auth_find_user(text, text)")
    op.execute(
        """
        CREATE FUNCTION auth_find_user(p_email text) RETURNS TABLE (id uuid, firm_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
            SELECT u.id, u.firm_id FROM users u JOIN firms f ON f.id = u.firm_id
            WHERE u.email = lower(p_email) AND f.is_active
        $$;
        REVOKE ALL ON FUNCTION auth_find_user(text) FROM PUBLIC;
        """
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION auth_find_user(text) TO {APP_ROLE}")
    op.execute(f"REVOKE UPDATE (mfa_method, mfa_other_roles, updated_at) ON firms FROM {APP_ROLE}")
    for table, _ in CREATED_BY:
        op.drop_constraint(f"fk_{table}_created_by", table, type_="foreignkey")
        op.drop_column(table, "created_by")
    op.drop_table("otp_challenges")
    # The old schema has no super-admins and needs unique emails. Refuse rather than delete people or
    # audit history: an operator removes platform admins and shared emails first.
    op.execute(
        """DO $$ BEGIN
             IF EXISTS (SELECT 1 FROM users WHERE role = 'superadmin') OR EXISTS (SELECT 1 FROM firms WHERE is_platform)
             THEN RAISE EXCEPTION 'downgrade 0004: remove the platform firm and super-admins first';
             END IF;
           END $$"""
    )
    op.execute("ALTER TABLE users DROP CONSTRAINT ck_users_role_valid")
    op.create_check_constraint("role_valid", "users", "role in ('admin','preparer','reviewer','auditor')")
    op.drop_index("ix_users_email", "users")
    op.create_unique_constraint("uq_users_email", "users", ["email"])
    op.execute("ALTER TABLE users DROP CONSTRAINT ck_users_phone_e164")
    op.execute("ALTER TABLE users DROP CONSTRAINT ck_users_login_valid")
    op.drop_constraint("uq_users_firm_login", "users", type_="unique")
    op.drop_column("users", "phone")
    op.drop_column("users", "login")
    op.execute("DROP INDEX uq_firms_one_platform")
    op.execute("ALTER TABLE firms DROP CONSTRAINT ck_firms_mfa_other_roles_valid")
    op.execute("ALTER TABLE firms DROP CONSTRAINT ck_firms_mfa_method_valid")
    for c in ("mfa_other_roles", "mfa_method", "is_platform"):
        op.drop_column("firms", c)
