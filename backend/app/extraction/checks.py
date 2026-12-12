"""Deterministic post-checks on a model reply (architecture doc §6.1 step 6). Pure functions, no I/O.

What happens here:
- Typing. Strings become Decimal, date or bool only when they match a strict format. Anything else becomes
  None with a VALUE_UNPARSEABLE flag. Values are never repaired or guessed (CLAUDE.md, accuracy first).
- Consistency. The line totals and the invoice total are checked against each other. A mismatch is a review
  flag and a reason to escalate. It is never corrected.
- QR cross-check. A signed e-invoice QR on the invoice's pages is compared with the extracted values. A
  disagreement is flagged and both values are kept. A value the model left empty is taken from the QR,
  with the QR named as its source.

These flags are extraction review markers, not GST validation. GST rules (with their official sources)
run later, in the validation milestone (§7.3).
"""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from app.extraction.qr import EInvoiceQr
from app.extraction.schema import INVOICE_FIELDS, LINE_FIELDS, InvoiceOut
from app.gst.identifiers import is_valid_gstin, is_valid_gstr1_recipient, normalize

# Formats the prompt asks for. Bounds match the database columns (NUMERIC(15,2), NUMERIC(18,4), NUMERIC(5,2)).
MONEY_LIMIT = Decimal(10) ** 13  # matches _MONEY and invoices' NUMERIC(15,2)
_MONEY = re.compile(r"^-?\d{1,13}(\.\d{1,2})?$")
_PRECISE = re.compile(r"^-?\d{1,14}(\.\d{1,4})?$")
_RATE = re.compile(r"^\d{1,3}(\.\d{1,2})?$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

DOC_TYPES = ("invoice", "credit_note", "debit_note", "other")
MONEY_FIELDS = ("taxable_value", "igst", "cgst", "sgst", "cess", "round_off", "total_value")
DATE_FIELDS = ("doc_date", "original_doc_date", "shipping_bill_date")
LINE_MONEY = ("taxable_value", "igst", "cgst", "sgst", "cess")
LINE_PRECISE = ("quantity", "unit_price")
TAXES = ("igst", "cgst", "sgst", "cess")
CENT = Decimal("0.01")


@dataclass
class Flag:
    code: str
    field: str | None = None
    detail: str | None = None

    def as_json(self) -> dict[str, str | None]:
        return {"code": self.code, "field": self.field, "detail": self.detail}


@dataclass
class Line:
    line_no: int
    values: dict[str, Any]
    page: int | None
    confidence: str


@dataclass
class Invoice:
    first_page: int
    last_page: int
    values: dict[str, Any]  # typed: Decimal, date, bool, str or None
    confidence: dict[str, str]
    evidence: dict[str, dict[str, Any]]  # {"page", "quote", "source"}
    lines: list[Line]
    flags: list[Flag] = field(default_factory=list)
    qr: EInvoiceQr | None = None

    @property
    def arithmetic_failed(self) -> bool:
        return any(f.code in ("TOTAL_MISMATCH", "LINES_TAXABLE_MISMATCH") for f in self.flags)


def _typed(name: str, raw: str | None, kind: str, flags: list[Flag], where: str) -> Any:
    if raw is None:
        return None
    ok: Any = None
    if (
        (kind == "money" and _MONEY.match(raw))
        or (kind == "precise" and _PRECISE.match(raw))
        or (kind == "rate" and _RATE.match(raw) and Decimal(raw) <= 100)
    ):
        ok = Decimal(raw)
    elif kind == "date" and _ISO_DATE.match(raw):
        try:
            ok = date.fromisoformat(raw)
        except ValueError:
            ok = None
    elif kind == "yesno" and raw.lower() in ("yes", "no"):
        ok = raw.lower() == "yes"
    elif (kind == "doc_type" and raw in DOC_TYPES) or kind == "text":
        ok = raw
    if ok is None:
        flags.append(Flag("VALUE_UNPARSEABLE", name, f"{where}: {raw[:80]!r} is not a valid {kind}"))
    return ok


def _header_kind(name: str) -> str:
    if name in MONEY_FIELDS:
        return "money"
    if name in DATE_FIELDS:
        return "date"
    return {"reverse_charge": "yesno", "doc_type": "doc_type"}.get(name, "text")


def _line_kind(name: str) -> str:
    if name in LINE_MONEY:
        return "money"
    if name in LINE_PRECISE:
        return "precise"
    return "rate" if name == "gst_rate" else "text"


def type_invoice(out: InvoiceOut) -> Invoice:
    flags: list[Flag] = []
    values: dict[str, Any] = {}
    confidence: dict[str, str] = {}
    evidence: dict[str, dict[str, Any]] = {}
    for name in INVOICE_FIELDS:
        f = out.fields[name]
        values[name] = _typed(name, f.value, _header_kind(name), flags, "invoice")
        confidence[name] = f.confidence
        evidence[name] = {"page": f.page, "quote": f.quote, "source": "model"}
        if values[name] is not None and f.confidence == "low":
            flags.append(Flag("LOW_CONFIDENCE", name))

    for name in ("supplier_gstin", "recipient_gstin"):
        if values[name] is not None:
            values[name] = normalize(values[name])
            valid = is_valid_gstin if name == "supplier_gstin" else is_valid_gstr1_recipient
            if not valid(values[name]):
                flags.append(Flag("GSTIN_INVALID", name, "Fails the GSTIN format or check character"))

    lines = []
    for i, ln in enumerate(out.line_items, start=1):
        lv = {n: _typed(n, ln.values[n], _line_kind(n), flags, f"line {i}") for n in LINE_FIELDS}
        lines.append(Line(i, lv, ln.page, ln.confidence))
        if ln.confidence == "low":
            flags.append(Flag("LOW_CONFIDENCE", f"line_items[{i}]"))

    inv = Invoice(out.first_page, out.last_page, values, confidence, evidence, lines, flags)
    _arithmetic(inv)
    return inv


def _arithmetic(inv: Invoice) -> None:
    v = inv.values
    taxable = v["taxable_value"]
    line_taxables = [ln.values["taxable_value"] for ln in inv.lines]
    if taxable is not None and line_taxables and all(t is not None for t in line_taxables):
        total_lines = sum(line_taxables, Decimal(0))
        if total_lines != taxable:
            inv.flags.append(Flag("LINES_TAXABLE_MISMATCH", "taxable_value",
                                  f"Lines add up to {total_lines}, the invoice shows {taxable}"))  # fmt: skip
    if taxable is not None and v["total_value"] is not None:
        # Absent tax lines count as zero: an intra-state invoice prints no IGST line at all.
        expected = (
            taxable + sum((v[t] or Decimal(0) for t in TAXES), Decimal(0)) + (v["round_off"] or Decimal(0))
        )
        if expected.quantize(CENT) != v["total_value"]:
            inv.flags.append(Flag("TOTAL_MISMATCH", "total_value",
                                  f"Taxable value plus taxes and round-off is {expected}, the invoice shows "
                                  f"{v['total_value']}"))  # fmt: skip


def _same(field_name: str, a: Any, b: Any) -> bool:
    if field_name == "doc_number":
        return str(a).strip().upper() == str(b).strip().upper()
    return bool(a == b)


QR_FIELDS = ("supplier_gstin", "recipient_gstin", "doc_number", "doc_type", "doc_date", "total_value", "irn")


def cross_check_qr(inv: Invoice, qrs: list[EInvoiceQr]) -> None:
    """Attach the signed QR found on this invoice's pages, if exactly one, and compare it."""
    mine = [q for q in qrs if inv.first_page <= q.page <= inv.last_page]
    if not mine:
        return
    if len({q.irn for q in mine}) > 1:
        inv.flags.append(Flag("QR_AMBIGUOUS", None, "Several different e-invoice QR codes on these pages"))
        return
    qr = inv.qr = mine[0]
    inv.flags.append(
        Flag("QR_SIGNATURE_UNVERIFIED", None, "QR decoded; its NIC signature is not checked yet")
    )
    for name in QR_FIELDS:
        q = getattr(qr, name)
        if q is None or (name in ("supplier_gstin", "recipient_gstin") and q == "URP"):
            continue
        if name == "total_value":
            # The QR is not signature-checked yet, so anyone can print one: bound it like a typed amount
            # (13 integer digits fits the database column) before any arithmetic on it.
            if not q.is_finite() or abs(q) >= MONEY_LIMIT:
                inv.flags.append(
                    Flag("QR_UNUSABLE", name, "QR total is outside the range an invoice total can have")
                )
                continue
            if q != q.quantize(CENT):
                inv.flags.append(Flag("QR_UNUSABLE", name, f"QR total {q} has more than two decimals"))
                continue
        mine_v = inv.values[name]
        if mine_v is None:
            inv.values[name] = q
            inv.confidence[name] = "high"
            inv.evidence[name] = {"page": qr.page, "quote": None, "source": "qr"}
            inv.flags.append(
                Flag("QR_FILLED", name, "Not read from the printed text; taken from the QR code")
            )
        elif not _same(name, mine_v, q):
            inv.flags.append(Flag("QR_MISMATCH", name, f"Printed {mine_v}, QR code says {q}"))
