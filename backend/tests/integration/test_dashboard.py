"""Dashboard progress across periods, and client search (name, trade name, PAN, GSTIN)."""

import pytest

from app import worker
from app.extraction.provider import FakeProvider
from tests import docs
from tests.integration.conftest import gstin
from tests.integration.test_documents import API, drain, make_period, upload


@pytest.fixture
def preparer(world):
    return world.login(world.firm("acme"), "preparer")


def test_dashboard_counts_in_flight_completed_and_attention(preparer, world, monkeypatch):
    monkeypatch.setattr(worker, "get_provider", lambda: FakeProvider())
    may = make_period(preparer, "29AAAAA0000A1Z", month=5)
    jun = make_period(preparer, "27BBBBB1111B1Z", month=6)
    b1 = preparer.post(f"{API}/periods/{may['id']}/batches").json()
    b2 = preparer.post(f"{API}/periods/{jun['id']}/batches").json()
    upload(preparer, b1["id"], docs.pdf("first invoice of the month here"))
    upload(preparer, b1["id"], docs.encrypted_pdf())  # will fail: attention
    drain(kinds=("document.prepare", "document.extract"))
    upload(preparer, b2["id"], docs.pdf("still waiting to be checked here"))  # in flight

    d = preparer.get(f"{API}/dashboard").json()
    assert (d["total"], d["in_flight"], d["completed"], d["attention"]) == (3, 1, 1, 1)
    assert [p["period_id"] for p in d["periods"]] == [jun["id"], may["id"]]  # most recent first
    p_may = d["periods"][1]
    assert (p_may["completed"], p_may["attention"], p_may["month"]) == (1, 1, 5)
    assert p_may["counts"] == {"extracted": 1, "failed": 1}
    assert p_may["gstin"] == gstin("29AAAAA0000A1Z") and p_may["client_name"].startswith("Client")

    other = world.login(world.firm("other"), "preparer")
    assert other.get(f"{API}/dashboard").json() == {"total": 0, "in_flight": 0, "completed": 0, "attention": 0,
                                                     "periods": []}  # fmt: skip


def test_client_search_matches_name_pan_and_gstin(preparer):
    a = preparer.post(f"{API}/clients", json={"legal_name": "Lakshmi Textiles Pvt Ltd", "trade_name": "LT Mills",
                                              "pan": "AAAAA0000A"}).json()  # fmt: skip
    preparer.post(f"{API}/clients/{a['id']}/registrations",
                  json={"gstin": gstin("29AAAAA0000A1Z"), "registration_type": "regular",
                        "filing_frequency": "monthly"})  # fmt: skip
    preparer.post(f"{API}/clients", json={"legal_name": "Ganesh 100% Traders"})

    def names(q: str) -> list[str]:
        r = preparer.get(f"{API}/clients", params={"q": q})
        assert r.status_code == 200, r.text
        return [c["legal_name"] for c in r.json()]

    assert names("lakshmi") == ["Lakshmi Textiles Pvt Ltd"]
    assert names("lt mills") == ["Lakshmi Textiles Pvt Ltd"]
    assert names("aaaaa0000a") == ["Lakshmi Textiles Pvt Ltd"]
    assert names(gstin("29AAAAA0000A1Z")[:6]) == ["Lakshmi Textiles Pvt Ltd"]
    assert names("100%") == ["Ganesh 100% Traders"]
    assert names("%") == ["Ganesh 100% Traders"]  # a literal percent sign, not "everything"
    assert names("_") == []
    assert len(names("  ")) == 2
