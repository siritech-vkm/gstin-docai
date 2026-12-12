"""Intake: upload batches, documents, and the job queue.

- Same tenancy model as 0001: firm_id on every row, RLS policy, composite (firm_id, id) foreign keys.
- `jobs_claim` is a SECURITY DEFINER function: the only query that looks across firms. It claims one
  runnable job with SKIP LOCKED under a lease and returns ids only. Everything else the worker does runs
  under RLS with the job's firm bound.
- The app role may not DELETE from these tables. Nothing is deleted in v1 (retention, architecture
  doc §8.2).

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "gstin_app"
TENANT = "nullif(current_setting('app.firm_id', true), '')::uuid"
DOC_STATUSES = ("uploaded", "queued", "failed", "rejected", "duplicate", "expanded")
JOB_STATUSES = ("queued", "running", "succeeded", "failed")


def _ts() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} in ({','.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "upload_batches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("firm_id", sa.Uuid(), sa.ForeignKey("firms.id"), nullable=False),
        sa.Column("return_period_id", sa.Uuid(), nullable=False),
        sa.Column("registration_id", sa.Uuid(), nullable=False),
        sa.Column("total_bytes", sa.BigInteger(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        *_ts(),
        sa.UniqueConstraint("firm_id", "id", name="uq_upload_batches_firm_id_id"),
        sa.ForeignKeyConstraint(["firm_id", "return_period_id"], ["return_periods.firm_id", "return_periods.id"],
                                name="fk_upload_batches_return_period"),
        sa.ForeignKeyConstraint(["firm_id", "registration_id"], ["gst_registrations.firm_id", "gst_registrations.id"],
                                name="fk_upload_batches_registration"),
        sa.ForeignKeyConstraint(["firm_id", "created_by"], ["users.firm_id", "users.id"],
                                name="fk_upload_batches_user"),
        sa.CheckConstraint("total_bytes >= 0", name="total_bytes_valid"),
    )  # fmt: skip
    op.create_index("ix_upload_batches_firm_id", "upload_batches", ["firm_id"])
    op.create_index("ix_upload_batches_return_period_id", "upload_batches", ["return_period_id"])

    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("firm_id", sa.Uuid(), sa.ForeignKey("firms.id"), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("registration_id", sa.Uuid(), nullable=False),
        sa.Column("return_period_id", sa.Uuid(), nullable=False),
        sa.Column("parent_document_id", sa.Uuid()),
        sa.Column("duplicate_of_id", sa.Uuid()),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("storage_key", sa.Text()),
        sa.Column("sha256", sa.String(64)),
        sa.Column("mime", sa.String(50)),
        sa.Column("size_bytes", sa.BigInteger()),
        sa.Column("page_count", sa.Integer()),
        sa.Column("pages", pg.JSONB()),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("failure_code", sa.String(50)),
        sa.Column("failure_detail", sa.String(500)),
        sa.Column("scan_result", pg.JSONB()),
        sa.Column("uploaded_by", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        *_ts(),
        sa.UniqueConstraint("firm_id", "id", name="uq_documents_firm_id_id"),
        sa.ForeignKeyConstraint(["firm_id", "batch_id"], ["upload_batches.firm_id", "upload_batches.id"],
                                name="fk_documents_batch"),
        sa.ForeignKeyConstraint(["firm_id", "parent_document_id"], ["documents.firm_id", "documents.id"],
                                name="fk_documents_parent"),
        sa.ForeignKeyConstraint(["firm_id", "duplicate_of_id"], ["documents.firm_id", "documents.id"],
                                name="fk_documents_duplicate_of"),
        sa.ForeignKeyConstraint(["firm_id", "uploaded_by"], ["users.firm_id", "users.id"], name="fk_documents_user"),
        sa.CheckConstraint(_in("status", DOC_STATUSES), name="status_valid"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        sa.CheckConstraint("size_bytes >= 0", name="size_valid"),
        sa.CheckConstraint("page_count >= 1", name="page_count_valid"),
        # Anything that will be processed must have stored content.
        sa.CheckConstraint(
            "status not in ('uploaded','queued','duplicate','expanded') or (storage_key is not null"
            " and sha256 is not null and mime is not null)",
            name="content_present",
        ),
    )  # fmt: skip
    op.create_index("ix_documents_firm_id", "documents", ["firm_id"])
    op.create_index("ix_documents_batch_id", "documents", ["batch_id"])
    op.create_index("ix_documents_registration_sha256", "documents", ["registration_id", "sha256"])
    # Upload idempotency: one top-level document per file content per batch.
    op.create_index("uq_documents_batch_sha256_top", "documents", ["batch_id", "sha256"], unique=True,
                    postgresql_where=sa.text("parent_document_id IS NULL"))  # fmt: skip
    op.create_index("ix_documents_parent_document_id", "documents", ["parent_document_id"],
                    postgresql_where=sa.text("parent_document_id IS NOT NULL"))  # fmt: skip

    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("firm_id", sa.Uuid(), sa.ForeignKey("firms.id"), nullable=False),
        sa.Column("kind", sa.String(50), nullable=False),
        sa.Column("payload", pg.JSONB(), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("run_after", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("locked_by", sa.String(200)),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        *_ts(),
        sa.UniqueConstraint("firm_id", "idempotency_key", name="uq_jobs_firm_idempotency_key"),
        sa.CheckConstraint(_in("status", JOB_STATUSES), name="status_valid"),
        sa.CheckConstraint("attempts >= 0 and max_attempts >= 1", name="attempts_valid"),
        sa.CheckConstraint("status <> 'running' or (locked_by is not null and locked_until is not null)",
                           name="running_has_lease"),
    )  # fmt: skip
    op.create_index("ix_jobs_firm_id", "jobs", ["firm_id"])
    op.create_index("ix_jobs_queued", "jobs", ["run_after"], postgresql_where=sa.text("status = 'queued'"))
    op.create_index(
        "ix_jobs_running", "jobs", ["locked_until"], postgresql_where=sa.text("status = 'running'")
    )

    for t in ("upload_batches", "documents", "jobs"):
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {t} USING (firm_id = {TENANT}) WITH CHECK (firm_id = {TENANT})"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {t} TO {APP_ROLE}")

    op.execute(
        """
        CREATE FUNCTION jobs_claim(p_worker text, p_lease_seconds int, p_kinds text[])
        RETURNS TABLE (id uuid, firm_id uuid)
        LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
            UPDATE jobs j
               SET status = 'running', attempts = j.attempts + 1, locked_by = p_worker,
                   locked_until = clock_timestamp() + make_interval(secs => p_lease_seconds),
                   updated_at = clock_timestamp()
             WHERE j.id = (
                SELECT c.id FROM jobs c JOIN firms f ON f.id = c.firm_id AND f.is_active
                 WHERE c.kind = ANY (p_kinds)
                   AND ((c.status = 'queued' AND c.run_after <= clock_timestamp())
                     OR (c.status = 'running' AND c.locked_until < clock_timestamp()))
                 ORDER BY c.run_after, c.id
                 LIMIT 1
                 FOR UPDATE OF c SKIP LOCKED)
            RETURNING j.id, j.firm_id
        $$;
        REVOKE ALL ON FUNCTION jobs_claim(text, int, text[]) FROM PUBLIC;
        """
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION jobs_claim(text, int, text[]) TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS jobs_claim(text, int, text[])")
    for t in ("jobs", "documents", "upload_batches"):
        op.drop_table(t)
