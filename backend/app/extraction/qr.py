"""E-invoice signed QR codes (architecture doc §6.1 step 4).

Source: the IRP Generate IRN API, einv-apisandbox.nic.in/version1.03/generate-irn.html (see
docs/gstn/SOURCES.md). It describes `SignedQRCode` as "Complete QR- Code data digitally signed using JSON
Web Token(JWT) and JSON Web Signature (JWS) with "SHA256RSA" algorithm". The page's sample, decoded, is a
JWT whose payload is {"data": "<JSON string>", "iss": "NIC"}. The data object carries SellerGstin,
BuyerGstin, DocNo, DocTyp (INV/CRN/DBN), DocDt (dd/MM/yyyy), TotInvVal, ItemCnt, MainHsnCode and Irn.

The signature is NOT verified yet: NIC's verification key has not been sourced from an official place.
Decoded values are therefore cross-check evidence, marked `signature_verified: false`, never authority.
"""

import base64
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

DOC_TYPES = {"INV": "invoice", "CRN": "credit_note", "DBN": "debit_note"}
MAX_QR_TEXT = 8192  # a signed QR is roughly 1 KB; anything far larger is not one


@dataclass(frozen=True)
class EInvoiceQr:
    page: int
    supplier_gstin: str | None
    recipient_gstin: str | None
    doc_number: str | None
    doc_type: str | None
    doc_date: date | None
    total_value: Decimal | None
    irn: str | None
    main_hsn: str | None
    item_count: int | None
    issuer: str | None

    def as_json(self) -> dict[str, object]:
        return {"page": self.page, "supplier_gstin": self.supplier_gstin, "recipient_gstin": self.recipient_gstin,
                "doc_number": self.doc_number, "doc_type": self.doc_type,
                "doc_date": self.doc_date.isoformat() if self.doc_date else None,
                "total_value": str(self.total_value) if self.total_value is not None else None,
                "irn": self.irn, "main_hsn": self.main_hsn, "item_count": self.item_count, "issuer": self.issuer,
                "signature_verified": False}  # fmt: skip


def _b64url(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _str(v: object) -> str | None:
    return v.strip() or None if isinstance(v, str) else None


def parse_signed_qr(text: str, page: int) -> EInvoiceQr | None:
    """The decoded e-invoice fields, or None when the text is not an IRP signed QR (UPI codes, URLs...)."""
    if len(text) > MAX_QR_TEXT:
        return None
    parts = text.strip().split(".")
    if len(parts) != 3:
        return None
    try:
        header = json.loads(_b64url(parts[0]))
        payload = json.loads(_b64url(parts[1]))
        if not isinstance(header, dict) or header.get("typ") != "JWT" or not isinstance(payload, dict):
            return None
        data = payload.get("data")
        data = json.loads(data, parse_float=Decimal) if isinstance(data, str) else None
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not ({"Irn", "DocNo", "SellerGstin"} & set(data)):
        return None

    doc_date = None
    if isinstance(dd := data.get("DocDt"), str):
        try:
            doc_date = datetime.strptime(dd.strip(), "%d/%m/%Y").date()
        except ValueError:
            doc_date = None
    total = data.get("TotInvVal")
    try:
        total_value = (
            Decimal(str(total)) if isinstance(total, (int, Decimal)) and not isinstance(total, bool) else None
        )
    except InvalidOperation:
        total_value = None
    items = data.get("ItemCnt")
    return EInvoiceQr(
        page=page,
        supplier_gstin=_str(data.get("SellerGstin")),
        recipient_gstin=_str(data.get("BuyerGstin")),
        doc_number=_str(data.get("DocNo")),
        doc_type=DOC_TYPES.get(str(data.get("DocTyp", "")).strip().upper()),
        doc_date=doc_date,
        total_value=total_value,
        irn=_str(data.get("Irn")),
        main_hsn=_str(data.get("MainHsnCode")),
        item_count=items if isinstance(items, int) and not isinstance(items, bool) else None,
        issuer=_str(payload.get("iss")),
    )


def decode_pages(pages: list[tuple[int, Path]]) -> list[EInvoiceQr]:
    """Find every signed QR on the rendered page images. One entry per distinct QR text."""
    import zxingcpp
    from PIL import Image

    found: list[EInvoiceQr] = []
    seen: set[str] = set()
    for n, path in pages:
        with Image.open(path) as im:
            barcodes = zxingcpp.read_barcodes(im, formats=zxingcpp.BarcodeFormat.QRCode)
        for b in barcodes:
            if b.text in seen:
                continue
            seen.add(b.text)
            if (qr := parse_signed_qr(b.text, n)) is not None:
                found.append(qr)
    return found
