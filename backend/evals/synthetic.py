"""Synthetic invoices with known answers, for the extraction eval. Nothing here is a real invoice.

Every case is generated from a seed, so the set is reproducible. Kinds (architecture doc §12.1 decision 1:
mostly PDFs and images, many scans and phone photos):
- `digital`: a PDF with a real text layer (the text path).
- `scan`: the same layout as an image-only PDF with noise (the vision path).
- `photo`: a rotated, unevenly lit phone-style JPEG.
- `multi`: two invoices in one PDF (page-range splitting).
- `einvoice`: a digital invoice with a signed-QR (fake signature) on the page.
- `credit_note`: a credit note referring to an original invoice.

GSTINs are fictitious but checksum-valid. Real accuracy numbers need the CA firm's sample invoices (Q1.5).
"""

import io
import json
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from PIL import Image, ImageDraw, ImageFilter

from app.gst.identifiers import check_char

KINDS = ("digital", "scan", "photo", "multi", "einvoice", "credit_note")
STATES = {"29": "Karnataka", "27": "Maharashtra", "33": "Tamil Nadu", "07": "Delhi", "24": "Gujarat"}
ITEMS = [("Steel fasteners M8", "7318"), ("Office chairs", "9401"), ("Printer toner", "8443"),
         ("Consulting services", "998311"), ("Cotton fabric", "5208"), ("LED panels", "9405")]  # fmt: skip
CENT = Decimal("0.01")


def _gstin(rng: random.Random, state: str) -> str:
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    pan = "".join(rng.choice(letters) for _ in range(5)) + f"{rng.randint(0, 9999):04d}" + rng.choice(letters)
    body = f"{state}{pan}1Z"
    return body + check_char(body)


@dataclass
class Case:
    case_id: str
    kind: str
    mime: str
    data: bytes
    # Expected values per invoice, as the model should return them (strings, schema v1 formats).
    truth: list[dict[str, Any]] = field(default_factory=list)


def _invoice(rng: random.Random, n: int, credit: bool = False) -> dict[str, Any]:
    supplier_state, recipient_state = rng.choice(list(STATES)), rng.choice(list(STATES))
    inter = supplier_state != recipient_state
    lines = []
    for desc, hsn in rng.sample(ITEMS, rng.randint(1, 3)):
        qty = Decimal(rng.randint(1, 50))
        price = Decimal(rng.randint(100, 50000)) / 100
        taxable = (qty * price).quantize(CENT)
        rate = Decimal(rng.choice([5, 12, 18, 28]))
        lines.append({"description": desc, "hsn_sac": hsn, "quantity": str(qty), "unit": "NOS",
                      "unit_price": f"{price:.2f}", "taxable_value": f"{taxable:.2f}", "gst_rate": str(rate),
                      "_tax": (taxable * rate / 100).quantize(CENT)})  # fmt: skip
    taxable = sum((Decimal(ln["taxable_value"]) for ln in lines), Decimal(0))
    tax = sum((ln["_tax"] for ln in lines), Decimal(0))
    igst = tax if inter else None
    cgst = sgst = None if inter else (tax / 2).quantize(CENT)
    if cgst is not None:
        tax = cgst * 2
    gross = taxable + tax
    total = gross.quantize(Decimal(1))
    round_off = total - gross
    d = date(2025, 5, 1) + timedelta(days=rng.randint(0, 29))
    inv = {
        "doc_type": "credit_note" if credit else "invoice",
        "doc_number": f"{'CN' if credit else 'INV'}/25-26/{rng.randint(100, 9999)}-{n}",
        "doc_date": d.isoformat(),
        "supplier_gstin": _gstin(rng, supplier_state), "supplier_name": f"Synthetic Supplier {rng.randint(1, 99)} Pvt Ltd",
        "recipient_gstin": _gstin(rng, recipient_state), "recipient_name": f"Fictitious Buyer {rng.randint(1, 99)} LLP",
        "place_of_supply": f"{STATES[recipient_state]} ({recipient_state})",
        "taxable_value": f"{taxable:.2f}", "igst": f"{igst:.2f}" if igst is not None else None,
        "cgst": f"{cgst:.2f}" if cgst is not None else None, "sgst": f"{sgst:.2f}" if sgst is not None else None,
        "round_off": f"{round_off:.2f}" if round_off else None, "total_value": f"{total:.2f}",
        "original_doc_number": f"INV/25-26/{rng.randint(100, 999)}" if credit else None,
        "original_doc_date": (d - timedelta(days=20)).isoformat() if credit else None,
        "line_items": [{k: v for k, v in ln.items() if not k.startswith("_")} for ln in lines],
    }  # fmt: skip
    return inv


def _text_lines(inv: dict[str, Any]) -> list[str]:
    d = date.fromisoformat(inv["doc_date"])
    title = "CREDIT NOTE" if inv["doc_type"] == "credit_note" else "TAX INVOICE"
    out = [title, inv["supplier_name"], f"GSTIN: {inv['supplier_gstin']}",
           f"{'Credit Note' if inv['doc_type'] == 'credit_note' else 'Invoice'} No: {inv['doc_number']}",
           f"Date: {d:%d/%m/%Y}", f"Bill to: {inv['recipient_name']}", f"Buyer GSTIN: {inv['recipient_gstin']}",
           f"Place of supply: {inv['place_of_supply']}"]  # fmt: skip
    if inv["original_doc_number"]:
        od = date.fromisoformat(inv["original_doc_date"])
        out.append(f"Against invoice {inv['original_doc_number']} dated {od:%d/%m/%Y}")
    out.append("Sl  Description  HSN  Qty  Rate  GST%  Amount")
    for i, ln in enumerate(inv["line_items"], 1):
        out.append(f"{i}  {ln['description']}  {ln['hsn_sac']}  {ln['quantity']} {ln['unit']}  {ln['unit_price']}"
                   f"  {ln['gst_rate']}%  {ln['taxable_value']}")  # fmt: skip
    out.append(f"Taxable value: {inv['taxable_value']}")
    for k in ("igst", "cgst", "sgst"):
        if inv[k]:
            out.append(f"{k.upper()}: {inv[k]}")
    if inv["round_off"]:
        out.append(f"Round off: {inv['round_off']}")
    out.append(f"Total: {inv['total_value']}")
    return out


def _pdf(pages: list[list[str]]) -> bytes:
    """A text-layer PDF: one Helvetica line per entry."""
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>"]
    n = len(pages)
    font = 3 + 2 * n
    objs.append(
        (
            "<< /Type /Pages /Kids [" + " ".join(f"{3 + 2 * i} 0 R" for i in range(n)) + f"] /Count {n} >>"
        ).encode()
    )
    for i, lines in enumerate(pages):
        esc = [ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in lines]
        body = "BT /F1 10 Tf 14 TL 50 790 Td " + " ".join(f"({t}) Tj T*" for t in esc) + " ET"
        content = body.encode("latin-1", "replace")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 {font} 0 R >> >> "
                    f"/Contents {4 + 2 * i} 0 R >>".encode())  # fmt: skip
        objs.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offs = []
    for k, body in enumerate(objs, 1):
        offs.append(out.tell())
        out.write(b"%d 0 obj\n" % k + body + b"\nendobj\n")
    x = out.tell()
    out.write(
        b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
        + b"".join(b"%010d 00000 n \n" % o for o in offs)
    )
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x))
    return out.getvalue()


def _image(lines: list[str], qr_text: str | None = None) -> Image.Image:
    im = Image.new("RGB", (1240, 1754), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    for i, ln in enumerate(lines):
        draw.text((80, 80 + i * 36), ln, fill=(20, 20, 20), font_size=26)
    if qr_text:
        import zxingcpp

        code = zxingcpp.create_barcode(qr_text, zxingcpp.BarcodeFormat.QRCode).to_image(scale=4)
        h, w = memoryview(code).shape
        im.paste(Image.frombytes("L", (w, h), bytes(memoryview(code))).convert("RGB"), (1240 - w - 60, 60))
    return im


def _noisy(im: Image.Image, rng: random.Random, rotate: float) -> Image.Image:
    im = im.rotate(rotate, expand=True, fillcolor=(235, 235, 230)).filter(ImageFilter.GaussianBlur(0.8))
    px = im.load()
    for _ in range(4000):
        x, y = rng.randrange(im.width), rng.randrange(im.height)
        px[x, y] = (rng.randint(120, 200),) * 3
    return im


def _save(im: Image.Image, fmt: str) -> bytes:
    out = io.BytesIO()
    im.save(
        out, format=fmt, **({"quality": 80} if fmt == "JPEG" else {"resolution": 150} if fmt == "PDF" else {})
    )
    return out.getvalue()


def _qr_text(inv: dict[str, Any], rng: random.Random) -> str:
    import base64

    d = date.fromisoformat(inv["doc_date"])
    data = {"SellerGstin": inv["supplier_gstin"], "BuyerGstin": inv["recipient_gstin"], "DocNo": inv["doc_number"],
            "DocTyp": "INV", "DocDt": f"{d:%d/%m/%Y}", "TotInvVal": float(inv["total_value"]),
            "ItemCnt": len(inv["line_items"]), "MainHsnCode": inv["line_items"][0]["hsn_sac"],
            "Irn": "".join(rng.choice("0123456789abcdef") for _ in range(64))}  # fmt: skip
    inv["irn"] = data["Irn"]

    def b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

    payload = {"data": json.dumps(data), "iss": "NIC"}
    return ".".join(
        [b64(b'{"alg":"RS256","typ":"JWT"}'), b64(json.dumps(payload).encode()), b64(rng.randbytes(64))]
    )


def make_case(kind: str, seed: int) -> Case:
    rng = random.Random(f"{kind}:{seed}")
    cid = f"{kind}-{seed:03d}"
    if kind == "multi":
        a, b = _invoice(rng, 1), _invoice(rng, 2)
        a |= {"_pages": (1, 1)}
        b |= {"_pages": (2, 2)}
        return Case(cid, kind, "application/pdf", _pdf([_text_lines(a), _text_lines(b)]), [a, b])
    inv = _invoice(rng, 1, credit=kind == "credit_note")
    inv["_pages"] = (1, 1)
    lines = _text_lines(inv)
    if kind in ("digital", "credit_note"):
        return Case(cid, kind, "application/pdf", _pdf([lines]), [inv])
    if kind == "einvoice":
        qr = _qr_text(inv, rng)
        return Case(cid, kind, "image/png", _save(_image(lines, qr), "PNG"), [inv])
    if kind == "scan":
        return Case(
            cid,
            kind,
            "application/pdf",
            _save(_noisy(_image(lines), rng, rng.uniform(-1.5, 1.5)), "PDF"),
            [inv],
        )
    if kind == "photo":
        return Case(
            cid, kind, "image/jpeg", _save(_noisy(_image(lines), rng, rng.uniform(-6, 6)), "JPEG"), [inv]
        )
    raise ValueError(kind)


def cases(per_kind: int) -> list[Case]:
    return [make_case(k, s) for k in KINDS for s in range(per_kind)]
