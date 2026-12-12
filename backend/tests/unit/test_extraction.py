"""Extraction core: schema, strict parsing, typing and checks, QR decoding, pricing, provider plumbing."""

import dataclasses
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2 as httpx
import pytest

from app.extraction import checks, qr, schema
from app.extraction.pricing import Usage, cost_usd
from app.extraction.provider import (
    AnthropicProvider,
    ExtractionRequest,
    FakeProvider,
    Page,
    ProviderFailed,
    ProviderTransient,
    blank_reply,
    build_content,
)
from app.gst.identifiers import check_char
from tests import docs

SUPPLIER = "29AAAAA0000A1Z" + check_char("29AAAAA0000A1Z")
RECIPIENT = "27BBBBB1111B1Z" + check_char("27BBBBB1111B1Z")


def field(value: str | None, confidence: str = "high", page: int | None = 1) -> dict[str, Any]:
    return {"value": value, "confidence": confidence, "page": page if value else None,
            "quote": value}  # fmt: skip


def line(**values: str | None) -> dict[str, Any]:
    out: dict[str, Any] = {f: None for f in schema.LINE_FIELDS}
    out.update(values)
    return out | {"page": 1, "confidence": "high"}


def reply(
    lines: list[dict[str, Any]] | None = None, first: int = 1, last: int = 1, **values: str | None
) -> dict:
    fields = {f: field(None, "low") for f in schema.INVOICE_FIELDS}
    fields.update({k: field(v) for k, v in values.items()})
    return {
        "invoices": [{"first_page": first, "last_page": last, "fields": fields, "line_items": lines or []}]
    }


def typed(r: dict, page_count: int = 1) -> checks.Invoice:
    return checks.type_invoice(schema.parse(r, page_count=page_count)[0])


def codes(inv: checks.Invoice) -> set[tuple[str, str | None]]:
    return {(f.code, f.field) for f in inv.flags}


# --- schema ---


def test_json_schema_is_strict_everywhere():
    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    s = schema.json_schema()
    walk(s)
    json.dumps(s)  # serialisable as sent to the API


def test_parse_accepts_a_blank_reply_and_empty_list():
    assert len(schema.parse(blank_reply(3), page_count=3)) == 1
    assert schema.parse({"invoices": []}, page_count=1) == []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.pop("invoices"),
        lambda r: r.update(extra=1),
        lambda r: r["invoices"][0].update(first_page=2, last_page=1),
        lambda r: r["invoices"][0].update(last_page=9),
        lambda r: r["invoices"][0].update(first_page=True),
        lambda r: r["invoices"][0]["fields"].pop("doc_number"),
        lambda r: r["invoices"][0]["fields"]["doc_number"].update(value=12),
        lambda r: r["invoices"][0]["fields"]["doc_number"].update(confidence="sure"),
        lambda r: r["invoices"][0]["fields"]["doc_number"].update(page=0),
        lambda r: r["invoices"][0].update(line_items=[{"description": "x"}]),
    ],
)
def test_parse_rejects_anything_off_schema(mutate):
    r = reply(doc_number="INV-1")
    mutate(r)
    with pytest.raises(schema.OutputInvalid):
        schema.parse(r, page_count=1)


def test_parse_rejects_non_object_root():
    with pytest.raises(schema.OutputInvalid):
        schema.parse(None, page_count=1)


def test_overlapping_page_ranges_are_allowed():
    r = reply(doc_number="A")
    r["invoices"].append(reply(doc_number="B")["invoices"][0])
    assert len(schema.parse(r, page_count=1)) == 2


# --- typing and checks ---


def test_values_are_typed_and_clean_invoice_has_no_flags():
    inv = typed(reply(
        [line(description="Widget", hsn_sac="8471", quantity="2.5", unit="NOS", unit_price="400.0000",
              taxable_value="1000.00", gst_rate="18", cgst="90.00", sgst="90.00")],
        doc_type="invoice", doc_number="INV-1", doc_date="2025-08-04", supplier_gstin=SUPPLIER.lower(),
        recipient_gstin=RECIPIENT, reverse_charge="No", taxable_value="1000.00", cgst="90.00", sgst="90.00",
        total_value="1180.00",
    ))  # fmt: skip
    v = inv.values
    assert v["taxable_value"] == Decimal("1000.00") and isinstance(v["taxable_value"], Decimal)
    assert v["doc_date"].isoformat() == "2025-08-04"
    assert v["reverse_charge"] is False
    assert v["supplier_gstin"] == SUPPLIER  # case normalised, not changed
    assert inv.lines[0].values["quantity"] == Decimal("2.5")
    assert inv.lines[0].values["gst_rate"] == Decimal("18")
    assert inv.flags == []
    assert inv.evidence["doc_number"] == {"page": 1, "quote": "INV-1", "source": "model"}


@pytest.mark.parametrize(
    ("name", "raw"),
    [
        ("taxable_value", "1,25,000.50"),
        ("taxable_value", "₹100"),
        ("taxable_value", "12.345"),
        ("taxable_value", "12345678901234"),  # beyond NUMERIC(15,2)
        ("doc_date", "04/08/2025"),
        ("doc_date", "2025-02-30"),
        ("reverse_charge", "maybe"),
        ("doc_type", "bill"),
    ],
)
def test_bad_formats_become_none_with_a_flag_never_repaired(name, raw):
    inv = typed(reply(**{name: raw}))
    assert inv.values[name] is None
    assert ("VALUE_UNPARSEABLE", name) in codes(inv)


def test_line_rate_over_100_is_unparseable():
    inv = typed(reply([line(gst_rate="180")]))
    assert inv.lines[0].values["gst_rate"] is None
    assert ("VALUE_UNPARSEABLE", "gst_rate") in codes(inv)


def test_invalid_gstin_is_kept_and_flagged():
    bad = SUPPLIER[:14] + ("A" if SUPPLIER[14] != "A" else "B")
    inv = typed(reply(supplier_gstin=bad))
    assert inv.values["supplier_gstin"] == bad
    assert ("GSTIN_INVALID", "supplier_gstin") in codes(inv)


def test_low_confidence_values_are_flagged():
    r = reply(doc_number="INV-1")
    r["invoices"][0]["fields"]["doc_number"]["confidence"] = "low"
    assert ("LOW_CONFIDENCE", "doc_number") in codes(typed(r))


def test_total_mismatch_is_flagged_not_corrected():
    inv = typed(reply(taxable_value="1000.00", igst="180.00", total_value="1190.00"))
    assert inv.values["total_value"] == Decimal("1190.00")
    assert ("TOTAL_MISMATCH", "total_value") in codes(inv)
    assert inv.arithmetic_failed


def test_round_off_and_missing_tax_lines_balance():
    inv = typed(reply(taxable_value="1000.40", igst="180.07", round_off="-0.47", total_value="1180.00"))
    assert inv.flags == []


def test_line_taxable_mismatch():
    inv = typed(reply([line(taxable_value="400.00"), line(taxable_value="500.00")], taxable_value="1000.00"))
    assert ("LINES_TAXABLE_MISMATCH", "taxable_value") in codes(inv)


def test_line_sum_check_skipped_when_a_line_value_is_missing():
    inv = typed(reply([line(taxable_value="400.00"), line()], taxable_value="1000.00"))
    assert not inv.arithmetic_failed


# --- QR ---

QR_DATA = {"SellerGstin": SUPPLIER, "BuyerGstin": RECIPIENT, "DocNo": "INV-1", "DocTyp": "INV",
           "DocDt": "04/08/2025", "TotInvVal": 1180.0, "ItemCnt": 1, "MainHsnCode": "8471", "Irn": "a" * 64}  # fmt: skip


def test_parse_signed_qr():
    q = qr.parse_signed_qr(docs.signed_qr_text(QR_DATA), page=2)
    assert q is not None
    assert (q.supplier_gstin, q.doc_number, q.doc_type, q.irn, q.issuer) == (
        SUPPLIER,
        "INV-1",
        "invoice",
        "a" * 64,
        "NIC",
    )
    assert q.doc_date.isoformat() == "2025-08-04" and q.total_value == Decimal("1180.0")
    assert q.as_json()["signature_verified"] is False


@pytest.mark.parametrize(
    "text", ["upi://pay?pa=x@y", "a.b", "not.a.jwt", docs.signed_qr_text({"foo": 1}), "x" * 9000]
)
def test_other_qr_codes_are_ignored(text):
    assert qr.parse_signed_qr(text, page=1) is None


def test_qr_is_decoded_from_a_page_image(tmp_path: Path):
    (tmp_path / "1.png").write_bytes(docs.qr_page(docs.signed_qr_text(QR_DATA)))
    (tmp_path / "2.png").write_bytes(docs.image("PNG", (800, 600)))
    found = qr.decode_pages([(1, tmp_path / "1.png"), (2, tmp_path / "2.png")])
    assert [(q.page, q.doc_number) for q in found] == [(1, "INV-1")]


def _q(**over: Any) -> qr.EInvoiceQr:
    q = qr.parse_signed_qr(docs.signed_qr_text(QR_DATA | over), page=1)
    assert q is not None
    return q


def test_qr_fills_missing_values_with_its_source_named():
    inv = typed(reply(doc_number="INV-1"))
    checks.cross_check_qr(inv, [_q()])
    assert inv.values["supplier_gstin"] == SUPPLIER
    assert inv.evidence["supplier_gstin"]["source"] == "qr"
    assert ("QR_FILLED", "supplier_gstin") in codes(inv)
    assert ("QR_SIGNATURE_UNVERIFIED", None) in codes(inv)
    assert ("QR_MISMATCH", "doc_number") not in codes(inv)  # same number


def test_qr_mismatch_keeps_the_printed_value():
    inv = typed(reply(doc_number="INV-2", total_value="999.00"))
    checks.cross_check_qr(inv, [_q()])
    assert inv.values["doc_number"] == "INV-2" and inv.values["total_value"] == Decimal("999.00")
    assert {("QR_MISMATCH", "doc_number"), ("QR_MISMATCH", "total_value")} <= codes(inv)


def test_qr_on_other_pages_or_ambiguous():
    inv = typed(reply(doc_number="INV-1"))
    checks.cross_check_qr(inv, [dataclasses.replace(_q(), page=2)])
    assert inv.qr is None
    inv = typed(reply(doc_number="INV-1"))
    checks.cross_check_qr(inv, [_q(), _q(Irn="b" * 64)])
    assert ("QR_AMBIGUOUS", None) in codes(inv) and inv.qr is None


def test_qr_urp_recipient_is_not_used():
    inv = typed(reply())
    checks.cross_check_qr(inv, [_q(BuyerGstin="URP")])
    assert inv.values["recipient_gstin"] is None


def test_qr_total_with_sub_paise_precision_is_not_used():
    inv = typed(reply())
    checks.cross_check_qr(inv, [_q(TotInvVal=1180.005)])
    assert inv.values["total_value"] is None and ("QR_UNUSABLE", "total_value") in codes(inv)


# --- pricing ---


def test_cost_is_exact_decimal():
    assert cost_usd(Usage("claude-opus-5-5", 10_000, 2_000, 1_000, 500)) == Decimal("0.082700")
    assert cost_usd(Usage("claude-haiku-5-5", 4_000, 1_500)) == Decimal("0.001150")


def test_unknown_model_or_long_haiku_prompt_has_no_cost():
    assert cost_usd(Usage("some-new-model", 1, 1)) is None
    assert cost_usd(Usage("claude-haiku-5-5", 100_001, 1)) is None


# --- provider plumbing ---


def _pages(tmp_path: Path, texts: list[str | None]) -> list[Page]:
    out = []
    for i, t in enumerate(texts, start=1):
        p = tmp_path / f"{i}.png"
        p.write_bytes(docs.image("PNG", (300, 400)))
        out.append(Page(i, t, p))
    return out


def test_text_content_wraps_pages_as_data(tmp_path):
    blocks = build_content(ExtractionRequest("m", "text", _pages(tmp_path, ["hello <b>", "world"])))
    assert blocks[0]["type"] == "text"
    assert '<page n="1">\nhello <b>\n</page>' in blocks[0]["text"] and '<page n="2">' in blocks[0]["text"]
    assert blocks[-1]["text"].startswith("The document has 2 page(s).")


def test_vision_content_labels_each_image(tmp_path):
    blocks = build_content(ExtractionRequest("m", "vision", _pages(tmp_path, [None, None])))
    assert [b["type"] for b in blocks] == ["text", "image", "text", "image", "text"]
    assert blocks[1]["source"]["media_type"] == "image/jpeg"


def test_fake_provider_defaults_to_a_blank_invoice(tmp_path):
    f = FakeProvider()
    res = f.extract(ExtractionRequest("m", "text", _pages(tmp_path, ["a", "b"])))
    assert json.loads(res.raw_text) == blank_reply(2) and len(f.calls) == 1


class _Stream:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome

    def __enter__(self) -> "_Stream":
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self

    def __exit__(self, *a: object) -> None:
        return None

    def __iter__(self) -> Any:
        return iter(())  # no events needed: the provider only watches the clock while they arrive

    def get_final_message(self) -> Any:
        return self.outcome


def _provider(outcome: Any, seen: list[dict] | None = None) -> AnthropicProvider:
    p = AnthropicProvider(api_key="test", effort="high", max_output_tokens=8000, timeout_seconds=60)

    def stream(**params: Any) -> _Stream:
        if seen is not None:
            seen.append(params)
        return _Stream(outcome)

    p._client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))  # type: ignore[assignment]
    return p


def _msg(stop: str = "end_turn", text: str = '{"invoices": []}', model: str = "claude-opus-5-5") -> Any:
    usage = SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0, iterations=None)  # fmt: skip
    return SimpleNamespace(stop_reason=stop, model=model, usage=usage,
                           content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)])  # fmt: skip


def test_anthropic_request_shape_and_result(tmp_path):
    seen: list[dict] = []
    res = _provider(_msg(), seen).extract(
        ExtractionRequest("claude-opus-5-5", "text", _pages(tmp_path, ["x"]))
    )
    assert res.raw_text == '{"invoices": []}' and res.usage[0].input_tokens == 100
    p = seen[0]
    assert p["output_config"]["effort"] == "high"
    assert p["output_config"]["format"] == {"type": "json_schema", "schema": schema.json_schema()}
    assert p["fallbacks"] == "default" and p["betas"] == ["server-side-fallback-2026-07-01"]
    assert "temperature" not in p and "thinking" not in p


def test_no_fallbacks_for_models_without_them(tmp_path):
    seen: list[dict] = []
    _provider(_msg(model="claude-haiku-5-5"), seen).extract(
        ExtractionRequest("claude-haiku-5-5", "text", _pages(tmp_path, ["x"]))
    )
    assert "fallbacks" not in seen[0] and "betas" not in seen[0]


@pytest.mark.parametrize(
    ("stop", "code"), [("refusal", "EXTRACTION_REFUSED"), ("max_tokens", "EXTRACTION_TRUNCATED")]
)
def test_refusal_and_truncation_fail_with_a_code(tmp_path, stop, code):
    with pytest.raises(ProviderFailed) as e:
        _provider(_msg(stop=stop)).extract(
            ExtractionRequest("claude-opus-5-5", "text", _pages(tmp_path, ["x"]))
        )
    assert e.value.code == code


def _api_error(cls: type, status: int) -> Exception:
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("boom", response=httpx.Response(status, request=req), body=None)


@pytest.mark.parametrize(("name", "status", "transient"), [
    ("RateLimitError", 429, True), ("InternalServerError", 500, True), ("AuthenticationError", 401, True),
    ("BadRequestError", 400, False), ("NotFoundError", 404, False),
])  # fmt: skip
def test_api_errors_map_to_transient_or_failed(tmp_path, name, status, transient):
    import anthropic

    err = _api_error(getattr(anthropic, name), status)
    expected = ProviderTransient if transient else ProviderFailed
    with pytest.raises(expected):
        _provider(err).extract(ExtractionRequest("claude-opus-5-5", "text", _pages(tmp_path, ["x"])))


def test_connection_error_is_transient(tmp_path):
    import anthropic

    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    with pytest.raises(ProviderTransient):
        _provider(err).extract(ExtractionRequest("claude-opus-5-5", "text", _pages(tmp_path, ["x"])))


@pytest.mark.parametrize("total", [1e14, 1e30, -1e14])
def test_qr_total_out_of_range_is_not_used(total):
    """The QR is not signature-checked: a forged huge total must neither crash nor be stored."""
    inv = typed(reply())
    checks.cross_check_qr(inv, [_q(TotInvVal=total)])
    assert inv.values["total_value"] is None and ("QR_UNUSABLE", "total_value") in codes(inv)
