"""Extraction: runs, AI usage, invoices and their line items; documents gain `processing` and `extracted`.

- Same tenancy model as 0001/0002: firm_id on every row, RLS policy, composite (firm_id, id) foreign keys.
- `extraction_runs` and `ai_usage` are immutable: the app role may only SELECT and INSERT. The original
  extracted values and the money spent are kept for good.
- `invoices` and `invoice_line_items` hold the current values. UPDATE is granted for review edits (M4).
  No DELETE: nothing is deleted in v1 (architecture doc §8.2).
- Money is NUMERIC(15,2), quantities and unit prices NUMERIC(18,4), rates NUMERIC(5,2). Never float.

Revision ID: 0003
Revises: 0002
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "gstin_app"
TENANT = "nullif(current_setting('app.firm_id', true), '')::uuid"
OLD_STATUSES = ("uploaded", "queued", "failed", "rejected", "duplicate", "expanded")
DOC_STATUSES = (*OLD_STATUSES, "processing", "extracted")
RUN_METHODS = ("qr", "text_llm", "vision_llm")
RUN_STATUSES = ("succeeded", "invalid", "failed")
CONFIDENCE = ("high", "medium", "low")
DOC_TYPES = ("invoice", "credit_note", "debit_note", "other")
MONEY = sa.Numeric(15, 2)


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} in ({','.join(repr(v) for v in values)})"


def _ts() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def _document_checks(statuses: tuple[str, ...], content: str) -> None:
    # Raw SQL: drop_constraint would apply the naming convention a second time.
    op.execute("ALTER TABLE documents DROP CONSTRAINT ck_documents_status_valid")
    op.execute("ALTER TABLE documents DROP CONSTRAINT ck_documents_content_present")
    op.create_check_constraint("status_valid", "documents", _in("status", statuses))
    op.create_check_constraint(
        "content_present", "documents",
        f"status not in ({content}) or (storage_key is not null and sha256 is not null and mime is not null)",
    )  # fmt: skip


def upgrade() -> None:
    _document_checks(DOC_STATUSES, "'uploaded','queued','processing','extracted','duplicate','expanded'")
    # Extraction reads the prepared pages: a document past preparation always has them.
    op.create_check_constraint(
        "pages_prepared", "documents",
        "status not in ('queued','processing','extracted') or (pages is not null and page_count is not null)",
    )  # fmt: skip

    op.create_table(
        "extraction_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("firm_id", sa.Uuid(), sa.ForeignKey("firms.id"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("document_version", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(20), nullable=False),
        sa.Column("provider", sa.String(30)),
        sa.Column("model", sa.String(100)),
        sa.Column("prompt_version", sa.String(30)),
        sa.Column("schema_version", sa.String(10)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error_code", sa.String(50)),
        sa.Column("error_detail", sa.String(500)),
        sa.Column("raw_output", pg.JSONB()),
        sa.Column("request_id", sa.String(100)),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("firm_id", "id", name="uq_extraction_runs_firm_id_id"),
        sa.ForeignKeyConstraint(["firm_id", "document_id"], ["documents.firm_id", "documents.id"],
                                name="fk_extraction_runs_document"),
        sa.CheckConstraint(_in("method", RUN_METHODS), name="method_valid"),
        sa.CheckConstraint(_in("status", RUN_STATUSES), name="status_valid"),
        sa.CheckConstraint("method = 'qr' or (provider is not null and prompt_version is not null"
                           " and schema_version is not null)", name="llm_run_versions"),
    )  # fmt: skip
    op.create_index("ix_extraction_runs_firm_id", "extraction_runs", ["firm_id"])
    op.create_index("ix_extraction_runs_document_id", "extraction_runs", ["document_id"])

    op.create_table(
        "ai_usage",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("firm_id", sa.Uuid(), sa.ForeignKey("firms.id"), nullable=False),
        sa.Column("extraction_run_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_write_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6)),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["firm_id", "extraction_run_id"], ["extraction_runs.firm_id", "extraction_runs.id"],
                                name="fk_ai_usage_run"),
        sa.CheckConstraint("input_tokens >= 0 and output_tokens >= 0 and cache_read_tokens >= 0"
                           " and cache_write_tokens >= 0 and latency_ms >= 0", name="counts_valid"),
        sa.CheckConstraint("cost_usd is null or cost_usd >= 0", name="cost_valid"),
    )  # fmt: skip
    op.create_index("ix_ai_usage_firm_id", "ai_usage", ["firm_id"])
    op.create_index("ix_ai_usage_extraction_run_id", "ai_usage", ["extraction_run_id"])
    op.create_index("ix_ai_usage_document_id", "ai_usage", ["document_id"])

    op.create_table(
        "invoices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("firm_id", sa.Uuid(), sa.ForeignKey("firms.id"), nullable=False),
        sa.Column("return_period_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("source_run_id", sa.Uuid(), nullable=False),
        sa.Column("first_page", sa.Integer(), nullable=False),
        sa.Column("last_page", sa.Integer(), nullable=False),
        sa.Column("doc_type", sa.String(20)),
        sa.Column("doc_number", sa.Text()),
        sa.Column("doc_date", sa.Date()),
        sa.Column("supplier_gstin", sa.Text()),
        sa.Column("supplier_name", sa.Text()),
        sa.Column("recipient_gstin", sa.Text()),
        sa.Column("recipient_name", sa.Text()),
        sa.Column("place_of_supply", sa.Text()),
        sa.Column("reverse_charge", sa.Boolean()),
        sa.Column("irn", sa.Text()),
        sa.Column("currency", sa.Text()),
        *[sa.Column(c, MONEY) for c in ("taxable_value", "igst", "cgst", "sgst", "cess", "round_off", "total_value")],
        sa.Column("original_doc_number", sa.Text()),
        sa.Column("original_doc_date", sa.Date()),
        sa.Column("shipping_bill_number", sa.Text()),
        sa.Column("shipping_bill_date", sa.Date()),
        sa.Column("port_code", sa.Text()),
        sa.Column("field_confidence", pg.JSONB(), nullable=False),
        sa.Column("field_evidence", pg.JSONB(), nullable=False),
        sa.Column("flags", pg.JSONB(), nullable=False),
        sa.Column("qr", pg.JSONB()),
        sa.Column("review_status", sa.String(20), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        *_ts(),
        sa.UniqueConstraint("firm_id", "id", name="uq_invoices_firm_id_id"),
        sa.ForeignKeyConstraint(["firm_id", "document_id"], ["documents.firm_id", "documents.id"],
                                name="fk_invoices_document"),
        sa.ForeignKeyConstraint(["firm_id", "return_period_id"], ["return_periods.firm_id", "return_periods.id"],
                                name="fk_invoices_return_period"),
        sa.ForeignKeyConstraint(["firm_id", "source_run_id"], ["extraction_runs.firm_id", "extraction_runs.id"],
                                name="fk_invoices_source_run"),
        sa.CheckConstraint("first_page >= 1 and last_page >= first_page", name="page_range_valid"),
        sa.CheckConstraint(f"doc_type is null or {_in('doc_type', DOC_TYPES)}", name="doc_type_valid"),
        sa.CheckConstraint("review_status in ('unreviewed')", name="review_status_valid"),
        sa.CheckConstraint("version >= 1", name="version_valid"),
    )  # fmt: skip
    op.create_index("ix_invoices_firm_id", "invoices", ["firm_id"])
    op.create_index("ix_invoices_return_period_id", "invoices", ["return_period_id"])
    op.create_index("ix_invoices_document_id", "invoices", ["document_id"])

    op.create_table(
        "invoice_line_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("firm_id", sa.Uuid(), sa.ForeignKey("firms.id"), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("page", sa.Integer()),
        sa.Column("confidence", sa.String(10), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("hsn_sac", sa.Text()),
        sa.Column("quantity", sa.Numeric(18, 4)),
        sa.Column("unit", sa.Text()),
        sa.Column("unit_price", sa.Numeric(18, 4)),
        sa.Column("taxable_value", MONEY),
        sa.Column("gst_rate", sa.Numeric(5, 2)),
        *[sa.Column(c, MONEY) for c in ("igst", "cgst", "sgst", "cess")],
        sa.UniqueConstraint("invoice_id", "line_no", name="uq_invoice_line_items_invoice_line"),
        sa.ForeignKeyConstraint(["firm_id", "invoice_id"], ["invoices.firm_id", "invoices.id"],
                                name="fk_invoice_line_items_invoice"),
        sa.CheckConstraint("line_no >= 1", name="line_no_valid"),
        sa.CheckConstraint(_in("confidence", CONFIDENCE), name="confidence_valid"),
        sa.CheckConstraint("gst_rate is null or (gst_rate >= 0 and gst_rate <= 100)", name="gst_rate_valid"),
    )  # fmt: skip
    op.create_index("ix_invoice_line_items_firm_id", "invoice_line_items", ["firm_id"])
    op.create_index("ix_invoice_line_items_invoice_id", "invoice_line_items", ["invoice_id"])

    for t in ("extraction_runs", "ai_usage", "invoices", "invoice_line_items"):
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {t} USING (firm_id = {TENANT}) WITH CHECK (firm_id = {TENANT})"
        )
    op.execute(f"GRANT SELECT, INSERT ON extraction_runs, ai_usage TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON invoices, invoice_line_items TO {APP_ROLE}")


def downgrade() -> None:
    for t in ("invoice_line_items", "invoices", "ai_usage", "extraction_runs"):
        op.drop_table(t)
    op.execute("ALTER TABLE documents DROP CONSTRAINT ck_documents_pages_prepared")
    # Documents that reached the new states go back to `queued` (prepared, not yet extracted).
    op.execute("UPDATE documents SET status = 'queued' WHERE status in ('processing', 'extracted')")
    _document_checks(OLD_STATUSES, "'uploaded','queued','duplicate','expanded'")
