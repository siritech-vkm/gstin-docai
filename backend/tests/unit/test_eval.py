"""The eval harness itself: synthetic cases render, and a perfect answer scores 100%."""

from typing import Any

from app.extraction.provider import ExtractionRequest, FakeProvider
from app.extraction.schema import INVOICE_FIELDS, LINE_FIELDS
from evals import run as ev
from evals.synthetic import KINDS, cases, make_case


def test_cases_are_reproducible_and_cover_every_kind():
    a, b = cases(1), cases(1)
    assert [c.case_id for c in a] == [f"{k}-000" for k in KINDS]
    assert [c.data for c in a if c.mime == "application/pdf" and c.kind != "scan"] == [
        c.data for c in b if c.mime == "application/pdf" and c.kind != "scan"
    ]
    assert len(make_case("multi", 0).truth) == 2


def _answer(case_truth: list[dict[str, Any]]) -> dict[str, Any]:
    invoices = []
    for t in case_truth:
        fields = {f: {"value": t.get(f), "confidence": "high", "page": 1 if t.get(f) else None,
                      "quote": t.get(f)} for f in INVOICE_FIELDS}  # fmt: skip
        lines = [{**{f: ln.get(f) for f in LINE_FIELDS}, "page": t["_pages"][0], "confidence": "high"}
                 for ln in t["line_items"]]  # fmt: skip
        invoices.append({"first_page": t["_pages"][0], "last_page": t["_pages"][1], "fields": fields,
                         "line_items": lines})  # fmt: skip
    return {"invoices": invoices}


def test_perfect_answers_score_full_precision_and_recall(monkeypatch):
    by_pages: dict[int, list[dict[str, Any]]] = {}
    all_cases = cases(1)

    def respond(req: ExtractionRequest) -> dict[str, Any]:
        return _answer(by_pages[id(req.pages)])

    real_prepare = ev.prepare

    def prepare(case, work):
        pages = real_prepare(case, work)
        by_pages[id(pages)] = case.truth
        return pages

    monkeypatch.setattr(ev, "prepare", prepare)
    [rep] = ev.run(["claude-opus-5-5"], FakeProvider(respond=respond), per_kind=1)
    assert rep.documents == len(all_cases) and rep.failed == 0 and rep.invoice_count_right == rep.documents
    for name, t in rep.fields.items():
        assert t.fp == 0 and t.fn == 0, name
    assert rep.cost_usd > 0 and rep.cost_complete
    assert "precision" in str(ev.to_json([rep]))


def test_wrong_and_missing_values_count_against_the_model(monkeypatch):
    t = ev.Tally()
    t.add("100.00", "100.00")
    t.add("100.00", "99.00")
    t.add("5", None)
    t.add(None, "7")
    assert (t.tp, t.fp, t.fn) == (1, 2, 2)


def test_paid_run_needs_explicit_confirmation(capsys):
    import pytest

    with pytest.raises(SystemExit):
        ev.main(["--models", "claude-opus-5-5"])
    assert "--yes-spend" in capsys.readouterr().err
