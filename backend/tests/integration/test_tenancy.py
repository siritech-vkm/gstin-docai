"""One firm must never see or touch another firm's data: through the API, through SQL, or through FKs."""

import re
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests import docs
from tests.integration.conftest import APP_URL, gstin
from tests.integration.test_documents import drain

API = "/api/v1"


@pytest.fixture
def two_firms(world):
    a_firm, b_firm = world.firm("firm-a"), world.firm("firm-b")
    a = world.login(a_firm, "admin")
    b = world.login(b_firm, "admin")
    client = b.post(f"{API}/clients", json={"legal_name": "B Client", "pan": "AAAAA0000A"}).json()
    reg = b.post(
        f"{API}/clients/{client['id']}/registrations",
        json={"gstin": gstin(), "registration_type": "regular", "filing_frequency": "monthly"},
    ).json()
    period = b.post(f"{API}/registrations/{reg['id']}/periods", json={"year": 2025, "month": 5}).json()
    batch = b.post(f"{API}/periods/{period['id']}/batches").json()
    up = b.post(
        f"{API}/batches/{batch['id']}/files", files={"file": ("b.pdf", docs.pdf("firm B"), "application/pdf")}
    )
    document = up.json()["documents"][0]
    drain()  # firm B's document gets real page images, so a 404 cannot be explained by missing files
    b_ids = {"client_id": client["id"], "registration_id": reg["id"], "period_id": period["id"],
             "user_id": str(b.user_id), "batch_id": batch["id"], "document_id": document["id"], "n": "1"}  # fmt: skip
    return a, b, b_ids


# A valid body for every write route that takes an id, so the request reaches the tenant lookup.
WRITE_BODIES = {
    ("PATCH", "/api/v1/users/{user_id}"): {"version": 1},
    ("POST", "/api/v1/users/{user_id}/reset-password"): {"new_password": "Another-Strong-Pass-1"},
    ("POST", "/api/v1/users/{user_id}/reset-mfa"): None,
    ("PATCH", "/api/v1/clients/{client_id}"): {"legal_name": "x", "is_active": True, "version": 1},
    ("POST", "/api/v1/clients/{client_id}/registrations"): {
        "gstin": gstin("27AAAAA0000A1Z"), "registration_type": "regular", "filing_frequency": "monthly"},
    ("PATCH", "/api/v1/registrations/{registration_id}"): {
        "version": 1, "registration_type": "regular", "filing_frequency": "monthly", "einvoice_policy": None,
        "is_active": True},
    ("POST", "/api/v1/registrations/{registration_id}/periods"): {"year": 2025, "month": 6},
    ("POST", "/api/v1/periods/{period_id}/batches"): None,
    ("POST", "/api/v1/batches/{batch_id}/files"): "FILE",
    ("POST", "/api/v1/documents/{document_id}/retry"): None,
}  # fmt: skip


def test_every_route_with_an_id_returns_404_across_tenants(two_firms, app):
    """Generated from the route table, so a new endpoint fails this test until it is covered."""
    a, _, b_ids = two_firms
    checked = 0
    for template, ops in app.openapi()["paths"].items():
        params = re.findall(r"{(\w+)}", template)
        if not params or template.startswith(f"{API}/platform/"):
            continue  # platform routes cross firms by design; covered in test_identity.py
        missing = [p for p in params if p not in b_ids]
        assert not missing, f"add a firm-B fixture id for {missing} ({template}) to this test"
        path = template.format(**b_ids)
        for method in (m.upper() for m in ops):
            kwargs = {}
            if method != "GET":
                assert (method, template) in WRITE_BODIES, f"add a valid body for {method} {template}"
                body = WRITE_BODIES[(method, template)]
                if body == "FILE":
                    kwargs = {"files": {"file": ("a.pdf", docs.pdf("firm A"), "application/pdf")}}
                else:
                    kwargs = {"json": body} if body is not None else {}
            r = a.client.request(method, path, **kwargs)
            assert r.status_code == 404, f"{method} {path} -> {r.status_code} {r.text}"
            checked += 1
    assert checked >= 20


def test_lists_never_include_other_firms(two_firms):
    a, b, _ = two_firms
    assert a.get(f"{API}/clients").json() == []
    assert {u["id"] for u in a.get(f"{API}/users").json()} == {str(a.user_id)}
    assert all(e["entity_id"] != b.user_id for e in a.get(f"{API}/audit").json())


def _app_conn():
    return create_engine(APP_URL).connect()


def test_rls_without_tenant_sees_nothing(two_firms):
    with _app_conn() as c:
        for t in (
            "firms",
            "users",
            "clients",
            "gst_registrations",
            "return_periods",
            "audit_events",
            "sessions",
            "upload_batches",
            "documents",
            "jobs",
        ):
            assert c.scalar(text(f"select count(*) from {t}")) == 0, t


def test_rls_with_tenant_sees_only_own_rows(two_firms):
    a, _, _ = two_firms
    with _app_conn() as c:
        c.execute(text("select set_config('app.firm_id', :f, true)"), {"f": str(a.firm_id)})
        assert c.scalar(text("select count(*) from clients")) == 0
        assert c.scalar(text("select count(*) from users")) == 1


def test_rls_blocks_writing_rows_for_another_firm(two_firms):
    a, b, _ = two_firms
    with _app_conn() as c:
        c.execute(text("select set_config('app.firm_id', :f, true)"), {"f": str(a.firm_id)})
        with pytest.raises(DBAPIError, match="row-level security"):
            c.execute(
                text(
                    "insert into clients (id, firm_id, legal_name, is_active, version) values (:i, :f, 'x', true, 1)"
                ),
                {"i": uuid.uuid4(), "f": b.firm_id},
            )


def test_composite_fk_blocks_cross_tenant_parent(two_firms):
    a, _, b_ids = two_firms
    with _app_conn() as c:
        c.execute(text("select set_config('app.firm_id', :f, true)"), {"f": str(a.firm_id)})
        with pytest.raises(DBAPIError, match="foreign key"):
            c.execute(
                text(
                    "insert into gst_registrations (id, firm_id, client_id, gstin, state_code, registration_type,"
                    " filing_frequency, is_active, version) values (:i, :f, :c, :g, '29', 'regular', 'monthly',"
                    " true, 1)"
                ),
                {"i": uuid.uuid4(), "f": a.firm_id, "c": b_ids["client_id"], "g": gstin()},
            )


def test_audit_log_is_append_only_for_app_role(two_firms):
    a, _, _ = two_firms
    with _app_conn() as c:
        c.execute(text("select set_config('app.firm_id', :f, true)"), {"f": str(a.firm_id)})
        for stmt in ("update audit_events set action = 'x'", "delete from audit_events"):
            with pytest.raises(DBAPIError, match="permission denied"):
                c.execute(text(stmt))
            c.rollback()
            c.execute(text("select set_config('app.firm_id', :f, true)"), {"f": str(a.firm_id)})


def test_duplicate_detection_never_crosses_firms(two_firms, owner):
    """Firm A uploading the exact bytes firm B already has must not learn anything about B."""
    a, _, _ = two_firms
    client = a.post(f"{API}/clients", json={"legal_name": "A Client"}).json()
    reg = a.post(f"{API}/clients/{client['id']}/registrations",
                 json={"gstin": gstin(), "registration_type": "regular", "filing_frequency": "monthly"}).json()  # fmt: skip
    period = a.post(f"{API}/registrations/{reg['id']}/periods", json={"year": 2025, "month": 5}).json()
    batch = a.post(f"{API}/periods/{period['id']}/batches").json()
    r = a.post(
        f"{API}/batches/{batch['id']}/files", files={"file": ("b.pdf", docs.pdf("firm B"), "application/pdf")}
    )
    d = r.json()["documents"][0]
    assert (d["status"], d["duplicate_of_id"]) == ("uploaded", None)
    keys = owner.execute(text("select firm_id, storage_key from documents")).all()
    assert all(k.startswith(f"firms/{f}/") for f, k in keys)
