"""Extraction job end to end: real API, Postgres (RLS on), storage and worker; the model is a FakeProvider."""

import os
from typing import Any

import pytest
from sqlalchemy import text

from app import worker
from app.extraction.provider import (
    ExtractionRequest,
    FakeProvider,
    ProviderFailed,
    ProviderTransient,
    blank_reply,
)
from app.extraction.schema import INVOICE_FIELDS
from tests import docs
from tests.integration.conftest import gstin, reset_caches
from tests.integration.test_documents import API, doc, drain, make_period, upload

ALL = ("document.prepare", "document.extract")
SUPPLIER = gstin("29AAAAA0000A1Z")


@pytest.fixture
def preparer(world):
    return world.login(world.firm("acme"), "preparer")


@pytest.fixture
def batch(preparer) -> dict:
    return preparer.post(f"{API}/periods/{make_period(preparer)['id']}/batches").json()


@pytest.fixture
def fake(monkeypatch) -> FakeProvider:
    f = FakeProvider()
    monkeypatch.setattr(worker, "get_provider", lambda: f)
    return f


@pytest.fixture
def env(monkeypatch):
    def set_env(**kw: str) -> None:
        for k, v in kw.items():
            monkeypatch.setitem(os.environ, k, v)
        reset_caches()

    yield set_env
    reset_caches()  # monkeypatch restores os.environ after this; the next test re-reads it


def invoice(first: int = 1, last: int = 1, lines: list[dict] | None = None, **values: str) -> dict:
    fields = {f: {"value": None, "confidence": "low", "page": None, "quote": None} for f in INVOICE_FIELDS}
    for k, v in values.items():
        fields[k] = {"value": v, "confidence": "high", "page": first, "quote": v}
    return {"first_page": first, "last_page": last, "fields": fields, "line_items": lines or []}


def line(**values: str) -> dict:
    base: dict[str, Any] = {f: None for f in ("description", "hsn_sac", "quantity", "unit", "unit_price",
                                              "taxable_value", "gst_rate", "igst", "cgst", "sgst", "cess")}  # fmt: skip
    return base | values | {"page": 1, "confidence": "high"}


def run_all() -> int:
    return drain(kinds=ALL)


def runs(owner) -> list[tuple]:
    return owner.execute(
        text("select method, status, model, error_code from extraction_runs order by started_at")
    ).all()


# --- happy paths ---


def test_text_pdf_is_extracted_with_typed_values_and_cost(preparer, batch, fake, owner):
    fake.respond = lambda req: {"invoices": [invoice(
        1, 2, [line(description="Widget", quantity="2", unit_price="500.00", taxable_value="1000.00", gst_rate="18")],
        doc_type="invoice", doc_number="INV-7", doc_date="2025-05-04", supplier_gstin=SUPPLIER,
        taxable_value="1000.00", igst="180.00", total_value="1180.00")]}  # fmt: skip
    d = upload(
        preparer, batch["id"], docs.pdf("Tax invoice INV-7 page one", "page two continues with terms")
    ).json()["documents"][0]
    assert run_all() == 2
    assert doc(preparer, d["id"])["status"] == "extracted"

    assert len(fake.calls) == 1 and fake.calls[0].mode == "text" and len(fake.calls[0].pages) == 2
    assert "INV-7" in (fake.calls[0].pages[0].text or "")

    invs = preparer.get(f"{API}/documents/{d['id']}/invoices").json()
    assert len(invs) == 1
    inv = invs[0]
    assert (inv["doc_number"], inv["doc_date"], inv["total_value"], inv["igst"]) == (
        "INV-7",
        "2025-05-04",
        "1180.00",
        "180.00",
    )
    assert inv["flags"] == [] and inv["review_status"] == "unreviewed" and inv["qr_present"] is False
    assert inv["field_evidence"]["doc_number"] == {"page": 1, "quote": "INV-7", "source": "model"}
    assert inv["line_items"][0]["unit_price"] == "500.0000" and inv["line_items"][0]["gst_rate"] == "18.00"

    assert runs(owner) == [("text_llm", "succeeded", "claude-opus-5-5", None)]
    assert owner.scalar(text("select count(*) from ai_usage where cost_usd > 0")) == 1
    b = preparer.get(f"{API}/batches/{batch['id']}").json()
    assert b["counts"] == {"extracted": 1} and float(b["ai_cost_usd"]) > 0 and b["ai_cost_complete"] is True
    actions = owner.scalars(
        text("select action from audit_events where entity_id = :i"), {"i": d["id"]}
    ).all()
    assert "document.extracted" in actions


def test_scan_without_text_goes_as_images(preparer, batch, fake):
    d = upload(preparer, batch["id"], docs.scanned_pdf()).json()["documents"][0]
    run_all()
    assert doc(preparer, d["id"])["status"] == "extracted"
    assert [c.mode for c in fake.calls] == ["vision"]


def test_text_that_yields_nothing_is_retried_as_images(preparer, batch, fake, owner):
    fake.respond = lambda req: {"invoices": []} if req.mode == "text" else blank_reply(len(req.pages))
    d = upload(preparer, batch["id"], docs.pdf("unreadable font soup")).json()["documents"][0]
    run_all()
    assert [c.mode for c in fake.calls] == ["text", "vision"]
    assert len(preparer.get(f"{API}/documents/{d['id']}/invoices").json()) == 1
    assert [r[0] for r in runs(owner)] == ["text_llm", "vision_llm"]


def test_a_file_with_no_invoice_needs_attention(preparer, batch, fake):
    """A missed scan and a cover letter look the same: never count it as completed."""
    fake.respond = lambda req: {"invoices": []}
    d = upload(preparer, batch["id"], docs.pdf("a cover letter")).json()["documents"][0]
    run_all()
    got = doc(preparer, d["id"])
    assert (got["status"], got["failure_code"]) == ("failed", "NO_INVOICES_FOUND")
    assert preparer.get(f"{API}/documents/{d['id']}/invoices").json() == []
    assert preparer.get(f"{API}/dashboard").json()["attention"] == 1


def test_einvoice_qr_fills_and_cross_checks(preparer, batch, fake):
    data = {"SellerGstin": SUPPLIER, "BuyerGstin": "URP", "DocNo": "EI-1", "DocTyp": "INV", "DocDt": "04/05/2025",
            "TotInvVal": 1180.0, "ItemCnt": 1, "MainHsnCode": "8471", "Irn": "c" * 64}  # fmt: skip
    fake.respond = lambda req: {"invoices": [invoice(doc_number="EI-9")]}
    d = upload(preparer, batch["id"], docs.qr_page(docs.signed_qr_text(data)), name="scan.png",
               ctype="image/png").json()["documents"][0]  # fmt: skip
    run_all()
    inv = preparer.get(f"{API}/documents/{d['id']}/invoices").json()[0]
    assert inv["qr_present"] is True
    assert inv["supplier_gstin"] == SUPPLIER and inv["field_evidence"]["supplier_gstin"]["source"] == "qr"
    assert inv["irn"] == "c" * 64 and inv["total_value"] == "1180.00"
    assert inv["doc_number"] == "EI-9"  # the printed value is kept...
    codes = {(f["code"], f["field"]) for f in inv["flags"]}
    assert ("QR_MISMATCH", "doc_number") in codes  # ...and the disagreement is flagged
    assert ("QR_SIGNATURE_UNVERIFIED", None) in codes


# --- escalation and failures ---


def test_arithmetic_failure_escalates_once(preparer, batch, fake, env, owner):
    env(EXTRACTION_ESCALATION_MODEL="claude-fable-5-2")

    def respond(req: ExtractionRequest) -> dict:
        total = "999.00" if req.model == "claude-opus-5-5" else "1180.00"
        return {"invoices": [invoice(taxable_value="1000.00", igst="180.00", total_value=total)]}

    fake.respond = respond
    d = upload(preparer, batch["id"], docs.pdf("escalate me")).json()["documents"][0]
    run_all()
    assert [c.model for c in fake.calls] == ["claude-opus-5-5", "claude-fable-5-2"]
    inv = preparer.get(f"{API}/documents/{d['id']}/invoices").json()[0]
    assert inv["total_value"] == "1180.00" and inv["flags"] == []
    assert [r[2] for r in runs(owner)] == ["claude-opus-5-5", "claude-fable-5-2"]


def test_failed_escalation_keeps_the_first_answer_flagged(preparer, batch, fake, env, owner):
    env(EXTRACTION_ESCALATION_MODEL="claude-fable-5-2")

    def respond(req: ExtractionRequest):
        if req.model == "claude-fable-5-2":
            return ProviderFailed("EXTRACTION_TRUNCATED", "too long")
        return {"invoices": [invoice(taxable_value="1000.00", igst="180.00", total_value="999.00")]}

    fake.respond = respond
    d = upload(preparer, batch["id"], docs.pdf("escalation fails here")).json()["documents"][0]
    run_all()
    assert doc(preparer, d["id"])["status"] == "extracted"
    inv = preparer.get(f"{API}/documents/{d['id']}/invoices").json()[0]
    codes = {f["code"] for f in inv["flags"]}
    assert inv["total_value"] == "999.00" and {"TOTAL_MISMATCH", "ESCALATION_FAILED"} <= codes


def test_nul_in_reply_is_invalid_and_still_recorded(preparer, batch, fake, owner):
    fake.respond = lambda req: {"invoices": [invoice(supplier_name="AC\x00ME")]}
    d = upload(preparer, batch["id"], docs.pdf("a broken text layer from some billing tool")).json()[
        "documents"
    ][0]
    run_all()
    assert doc(preparer, d["id"])["failure_code"] == "EXTRACTION_INVALID_OUTPUT"
    assert runs(owner)[0][:2] == ("text_llm", "invalid")
    assert owner.scalar(text("select count(*) from ai_usage")) == 1  # the spend is on record


def test_invalid_reply_fails_and_retry_skips_preparation(preparer, batch, fake, owner):
    fake.respond = lambda req: "not json at all"
    d = upload(preparer, batch["id"], docs.pdf("garbage reply from the model here")).json()["documents"][0]
    run_all()
    got = doc(preparer, d["id"])
    assert (got["status"], got["failure_code"]) == ("failed", "EXTRACTION_INVALID_OUTPUT")
    assert runs(owner)[0][:2] == ("text_llm", "invalid")
    raw = owner.scalar(text("select raw_output from extraction_runs"))
    assert raw == {"unparsed_text": "not json at all"}  # kept verbatim

    fake.respond = None
    r = preparer.post(f"{API}/documents/{d['id']}/retry")
    assert r.status_code == 200 and r.json()["status"] == "queued"
    assert run_all() == 1  # extraction only: no second scan and render
    assert doc(preparer, d["id"])["status"] == "extracted"


def test_refusal_fails_with_its_code(preparer, batch, fake, owner):
    fake.respond = lambda req: ProviderFailed("EXTRACTION_REFUSED", "declined")
    d = upload(preparer, batch["id"], docs.pdf("refuse")).json()["documents"][0]
    run_all()
    assert doc(preparer, d["id"])["failure_code"] == "EXTRACTION_REFUSED"
    assert runs(owner)[0][1:] == ("failed", "claude-opus-5-5", "EXTRACTION_REFUSED")


def test_ai_outage_retries_then_fails_retryable(preparer, batch, fake, owner):
    fake.respond = lambda req: ProviderTransient("overloaded")
    d = upload(preparer, batch["id"], docs.pdf("outage")).json()["documents"][0]
    drain()  # preparation only
    for _ in range(10):
        run_all()
        if doc(preparer, d["id"])["status"] == "failed":
            break
        assert doc(preparer, d["id"])["status"] == "processing"
        owner.execute(text("update jobs set run_after = now() where status = 'queued'"))
        owner.commit()
    got = doc(preparer, d["id"])
    assert (got["status"], got["failure_code"]) == ("failed", "EXTRACTION_UNAVAILABLE")
    assert len(fake.calls) == 6 and runs(owner) == []  # nothing was produced, nothing recorded as a run


def test_too_many_pages_fails_without_a_model_call(preparer, batch, fake, env):
    env(EXTRACTION_MAX_PAGES="1")
    d = upload(preparer, batch["id"], docs.pdf("one", "two")).json()["documents"][0]
    run_all()
    assert doc(preparer, d["id"])["failure_code"] == "TOO_MANY_PAGES_FOR_EXTRACTION"
    assert fake.calls == []


def test_stale_extract_job_is_a_no_op(preparer, batch, fake, owner):
    d = upload(preparer, batch["id"], docs.pdf("stale extract")).json()["documents"][0]
    drain()
    owner.execute(text("update documents set version = version + 5"))
    owner.commit()
    run_all()
    assert doc(preparer, d["id"])["status"] == "queued" and fake.calls == []


# --- data rules ---


def test_runs_and_usage_are_immutable_for_the_app_role(preparer, batch, fake):
    from sqlalchemy import create_engine
    from sqlalchemy.exc import ProgrammingError
    from sqlalchemy.orm import Session

    from app.core.db import bind_tenant
    from tests.integration.conftest import APP_URL

    upload(preparer, batch["id"], docs.pdf("immutable"))
    run_all()
    eng = create_engine(APP_URL)
    try:
        with Session(eng) as s:
            bind_tenant(s, preparer.firm_id)
            assert s.scalar(text("select count(*) from extraction_runs")) == 1  # visible under RLS
            s.rollback()
            for stmt in ("update extraction_runs set status = 'failed'", "delete from ai_usage",
                         "delete from invoices"):  # fmt: skip
                with pytest.raises(ProgrammingError, match="permission denied"):
                    s.execute(text(stmt))
                s.rollback()
    finally:
        eng.dispose()


def test_invoices_of_another_firm_are_invisible(preparer, batch, fake, world, owner):
    d = upload(preparer, batch["id"], docs.pdf("firm a only")).json()["documents"][0]
    run_all()
    other = world.login(world.firm("other"), "preparer")
    assert other.get(f"{API}/documents/{d['id']}/invoices").status_code == 404
    assert owner.scalar(text("select count(*) from invoices")) == 1
