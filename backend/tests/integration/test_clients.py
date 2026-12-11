from datetime import datetime

import pytest
from sqlalchemy import text

from tests.integration.conftest import gstin

API = "/api/v1"


@pytest.fixture
def prep(world):
    return world.login(world.firm("acme"), "preparer")


def _client(actor, **kw):
    body = {"legal_name": "Synthetic Traders Pvt Ltd", "pan": "aaaaa0000a", **kw}
    r = actor.post(f"{API}/clients", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _reg(actor, client_id, g=None, **kw):
    body = {"gstin": g or gstin(), "registration_type": "regular", "filing_frequency": "monthly", **kw}
    return actor.post(f"{API}/clients/{client_id}/registrations", json=body)


def test_client_crud_normalises_and_versions(prep):
    c = _client(prep, trade_name="  ", contact_email="")
    assert c["pan"] == "AAAAA0000A" and c["trade_name"] is None and c["contact_email"] is None
    upd = {"legal_name": "Renamed", "pan": "AAAAA0000A", "is_active": True, "version": c["version"]}
    r = prep.patch(f"{API}/clients/{c['id']}", json=upd)
    assert r.status_code == 200 and r.json()["version"] == c["version"] + 1
    stale = prep.patch(f"{API}/clients/{c['id']}", json=upd)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "VERSION_CONFLICT"


def test_duplicate_pan_conflicts(prep):
    _client(prep)
    r = prep.post(f"{API}/clients", json={"legal_name": "Other", "pan": "AAAAA0000A"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "PAN_TAKEN"


def test_registration_rules(prep):
    c = _client(prep)
    bad_check = gstin()[:14] + ("A" if gstin()[14] != "A" else "B")
    assert _reg(prep, c["id"], bad_check).json()["error"]["code"] == "GSTIN_INVALID"
    other_pan = gstin("29BBBBB1111B1Z")
    assert _reg(prep, c["id"], other_pan).json()["error"]["code"] == "PAN_GSTIN_MISMATCH"
    r = _reg(prep, c["id"])
    assert r.status_code == 201 and r.json()["state_code"] == "29" and r.json()["einvoice_policy"] is None
    assert _reg(prep, c["id"]).json()["error"]["code"] == "GSTIN_TAKEN"


def test_period_rules(prep):
    c = _client(prep)
    monthly = _reg(prep, c["id"]).json()
    quarterly = _reg(prep, c["id"], gstin("27AAAAA0000A1Z"), filing_frequency="quarterly").json()
    url = f"{API}/registrations/{monthly['id']}/periods"
    assert prep.post(url, json={"year": 2017, "month": 6}).json()["error"]["code"] == "PERIOD_BEFORE_GST"
    nxt = datetime.now().year + 1
    assert prep.post(url, json={"year": nxt, "month": 1}).json()["error"]["code"] == "PERIOD_IN_FUTURE"
    assert prep.post(url, json={"year": 2025, "month": 5}).status_code == 201
    assert prep.post(url, json={"year": 2025, "month": 5}).json()["error"]["code"] == "PERIOD_EXISTS"
    qurl = f"{API}/registrations/{quarterly['id']}/periods"
    assert prep.post(qurl, json={"year": 2025, "month": 5}).json()["error"]["code"] == "QRMP_QUARTER_END_ONLY"
    assert prep.post(qurl, json={"year": 2025, "month": 6}).status_code == 201
    assert [p["month"] for p in prep.get(url).json()] == [5]


def test_changes_are_audited_with_request_id(prep, owner):
    c = _client(prep)
    rows = owner.execute(
        text("select action, request_id from audit_events where entity_id = :i"), {"i": c["id"]}
    ).all()
    assert [r.action for r in rows] == ["client.created"] and rows[0].request_id


def test_role_permissions(world):
    firm = world.firm("acme")
    reviewer, auditor, prep = (world.login(firm, r) for r in ("reviewer", "auditor", "preparer"))
    assert reviewer.post(f"{API}/clients", json={"legal_name": "X"}).status_code == 403
    assert reviewer.get(f"{API}/clients").status_code == 200
    assert prep.get(f"{API}/users").status_code == 403
    assert prep.get(f"{API}/audit").status_code == 403
    assert auditor.get(f"{API}/audit").status_code == 200
    assert auditor.post(f"{API}/clients", json={"legal_name": "X"}).status_code == 403
