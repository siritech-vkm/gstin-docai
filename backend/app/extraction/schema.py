"""The structured output the model must return, version 1 (architecture doc §6.1 step 5).

The JSON schema sent to the API and the parser used on the reply are built from the same field lists, so they
cannot drift. Every value is a string or null: the model copies what is printed and never computes. Typing
(Decimal, date) happens afterwards in `checks.py`, where an unparseable value becomes None plus a review flag.

Bump SCHEMA_VERSION whenever a field or a rule changes. Every extraction run records the version it used.
"""

from dataclasses import dataclass
from typing import Any

SCHEMA_VERSION = "1"

CONFIDENCE = ("high", "medium", "low")

# Header fields, in the order the model should read them.
INVOICE_FIELDS: tuple[str, ...] = (
    "doc_type",  # invoice | credit_note | debit_note | other
    "doc_number",
    "doc_date",  # YYYY-MM-DD
    "supplier_gstin",
    "supplier_name",
    "recipient_gstin",
    "recipient_name",
    "place_of_supply",  # as printed: a state name and/or code
    "reverse_charge",  # yes | no
    "irn",
    "currency",  # ISO 4217 code if printed
    "taxable_value",
    "igst",
    "cgst",
    "sgst",
    "cess",
    "round_off",
    "total_value",
    "original_doc_number",  # credit and debit notes
    "original_doc_date",
    "shipping_bill_number",  # exports
    "shipping_bill_date",
    "port_code",
)
LINE_FIELDS: tuple[str, ...] = (
    "description",
    "hsn_sac",
    "quantity",
    "unit",
    "unit_price",
    "taxable_value",
    "gst_rate",
    "igst",
    "cgst",
    "sgst",
    "cess",
)

_NULLABLE_STR = {"type": ["string", "null"]}


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def json_schema() -> dict[str, Any]:
    field = _obj({
        "value": _NULLABLE_STR,
        "confidence": {"type": "string", "enum": list(CONFIDENCE)},
        "page": {"type": ["integer", "null"]},
        "quote": _NULLABLE_STR,
    })  # fmt: skip
    line = _obj({
        **{f: _NULLABLE_STR for f in LINE_FIELDS},
        "page": {"type": ["integer", "null"]},
        "confidence": {"type": "string", "enum": list(CONFIDENCE)},
    })  # fmt: skip
    invoice = _obj({
        "first_page": {"type": "integer"},
        "last_page": {"type": "integer"},
        "fields": _obj({f: field for f in INVOICE_FIELDS}),
        "line_items": {"type": "array", "items": line},
    })  # fmt: skip
    return _obj({"invoices": {"type": "array", "items": invoice}})


# --- parsing the reply ---


class OutputInvalid(ValueError):
    """The reply does not match the schema. Never patched up: the run fails (or escalates)."""


@dataclass(frozen=True)
class FieldOut:
    value: str | None
    confidence: str
    page: int | None
    quote: str | None


@dataclass(frozen=True)
class LineOut:
    values: dict[str, str | None]
    page: int | None
    confidence: str


@dataclass(frozen=True)
class InvoiceOut:
    first_page: int
    last_page: int
    fields: dict[str, FieldOut]
    line_items: list[LineOut]


def _exact_keys(obj: Any, keys: set[str], where: str) -> dict[str, Any]:
    if not isinstance(obj, dict) or set(obj) != keys:
        raise OutputInvalid(f"{where}: expected exactly the keys {sorted(keys)}")
    return obj


def _opt_str(v: Any, where: str) -> str | None:
    if v is not None and not isinstance(v, str):
        raise OutputInvalid(f"{where}: expected a string or null")
    v = v.strip() if v is not None else None
    return v or None


def _opt_int(v: Any, where: str) -> int | None:
    if v is not None and (not isinstance(v, int) or isinstance(v, bool)):
        raise OutputInvalid(f"{where}: expected an integer or null")
    return v


def _conf(v: Any, where: str) -> str:
    if v not in CONFIDENCE:
        raise OutputInvalid(f"{where}: confidence must be one of {CONFIDENCE}")
    return str(v)


def has_nul(v: Any) -> bool:
    """Whether any string in a decoded JSON value holds a NUL character (Postgres text cannot store one)."""
    if isinstance(v, str):
        return "\x00" in v
    if isinstance(v, dict):
        return any(has_nul(k) or has_nul(x) for k, x in v.items())
    if isinstance(v, list):
        return any(has_nul(x) for x in v)
    return False


def parse(data: Any, *, page_count: int) -> list[InvoiceOut]:
    """Validate the decoded JSON reply strictly. Page numbers must lie within the document."""
    if has_nul(data):
        raise OutputInvalid("the reply contains a NUL character, which cannot be stored")
    root = _exact_keys(data, {"invoices"}, "root")
    if not isinstance(root["invoices"], list):
        raise OutputInvalid("invoices: expected an array")

    def page_ok(p: int | None, where: str) -> int | None:
        if p is not None and not 1 <= p <= page_count:
            raise OutputInvalid(f"{where}: page {p} is outside 1..{page_count}")
        return p

    out: list[InvoiceOut] = []
    for i, inv in enumerate(root["invoices"]):
        w = f"invoices[{i}]"
        inv = _exact_keys(inv, {"first_page", "last_page", "fields", "line_items"}, w)
        first = _opt_int(inv["first_page"], f"{w}.first_page")
        last = _opt_int(inv["last_page"], f"{w}.last_page")
        if first is None or last is None or first > last:
            raise OutputInvalid(f"{w}: invalid page range")
        page_ok(first, w), page_ok(last, w)
        fields_in = _exact_keys(inv["fields"], set(INVOICE_FIELDS), f"{w}.fields")
        fields: dict[str, FieldOut] = {}
        for name in INVOICE_FIELDS:
            fw = f"{w}.fields.{name}"
            f = _exact_keys(fields_in[name], {"value", "confidence", "page", "quote"}, fw)
            fields[name] = FieldOut(_opt_str(f["value"], fw), _conf(f["confidence"], fw),
                                    page_ok(_opt_int(f["page"], fw), fw), _opt_str(f["quote"], fw))  # fmt: skip
        if not isinstance(inv["line_items"], list):
            raise OutputInvalid(f"{w}.line_items: expected an array")
        lines = []
        for j, ln in enumerate(inv["line_items"]):
            lw = f"{w}.line_items[{j}]"
            ln = _exact_keys(ln, {*LINE_FIELDS, "page", "confidence"}, lw)
            lines.append(LineOut({f: _opt_str(ln[f], f"{lw}.{f}") for f in LINE_FIELDS},
                                 page_ok(_opt_int(ln["page"], lw), lw), _conf(ln["confidence"], lw)))  # fmt: skip
        out.append(InvoiceOut(first, last, fields, lines))
    # Ranges may overlap: one page can carry several small invoices (receipts, a photo of two bills).
    return out
