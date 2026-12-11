# GSTR-1 upload JSON: specification derived from Offline Tool V3.2.4

Source: S1 in [SOURCES.md](SOURCES.md). This was derived by **reading** the tool's code; nothing was executed.
It describes what the tool writes when the user chooses "Generate file to upload to GST portal". Citations
are `file:line` inside the unpacked `app/`:

| Abbreviation | File |
|---|---|
| RS | `utility/returnStructure.js` |
| OFF | `service/offline.js` |
| CMN | `utility/common.js` |
| OFF2 | `service/offline2.js` |

This is our own description of the format. It is not a copy of GSTN code.

Status: **derived, not yet accepted.** It becomes authoritative for our adapter only after the acceptance import
in V3.2.4 on Windows.

## 1. Envelope

| Key | Type | Rule |
|---|---|---|
| `gstin` | string | Supplier GSTIN |
| `fp` | string | `MMYYYY` |
| `gt`, `cur_gt` | integer | Only when entered (the UI asks only for FY 2017-18). **We omit them** |
| `version` | string | `"GST3.2.4"` (CMN:164) |
| `hash` | string | Literal `"hash"` (CMN:165) |
| sections | | See §2. **Empty sections and empty values are omitted** (omit-empty keeps `0`) |

HSN switch: for `fp` ≥ `052025` the HSN summary is `hsn: {hsn_b2b: [...], hsn_b2c: [...]}`. Before that it is
`hsn: {data: [...]}` (CMN:159-200).

## 2. Sections (v1 scope)

Item numbering for b2b, b2cl, cdnr and cdnur: `num = rate × 100 + 1`, so 18% is `1801` (RS:3018). There is one
item per rate per invoice.

| Section | Shape | Grouping and key rules |
|---|---|---|
| `b2b` | `[{ctin, inv:[{inum, idt, val, pos, rchrg, inv_typ, diff_percent?, itms:[{num, itm_det:{txval, rt, iamt \| camt+samt, csamt}}]}]}]` | Grouped by `ctin`. `inv_typ` is one of R, DE, SEWP, SEWOP, CBW. Intra-state tax (camt+samt) only if supplier state == pos and the type is R/DE and the supplier is not SEZ. Otherwise iamt. SEWOP has iamt = csamt = 0. CBW requires `rchrg` = Y; DE requires `rchrg` = N |
| `b2cl` | `[{pos, inv:[{inum, idt, val, diff_percent?, itms:[{num, itm_det:{txval, rt, iamt, csamt?}}]}]}]` | Grouped by `pos`. Must be inter-state. `val` must be **> ₹2,50,000 if fp < 082024, else > ₹1,00,000** (RS:8698) |
| `b2cs` | `[{sply_ty, rt, typ:"OE", pos, txval, iamt \| camt+samt, csamt, diff_percent?}]` | One row per (pos, rate). `sply_ty` is INTRA when pos == supplier state, else INTER. Amounts may be negative |
| `cdnr` | `[{ctin, nt:[{nt_num, nt_dt, ntty, val, pos?, rchrg, inv_typ, diff_percent?, itms:[...]}]}]` | Grouped by `ctin`. `ntty` is C or D. No original-invoice reference (de-linked). Taxable value > 0 |
| `cdnur` | `[{typ, ntty, nt_num, nt_dt, val, pos?, diff_percent?, itms:[{num, itm_det:{txval, rt, iamt, csamt}}]}]` | `typ` is B2CL, EXPWP or EXPWOP. IGST only. pos is required for B2CL and absent for EXP*. EXPWOP has iamt = csamt = 0 |
| `exp` | `[{exp_typ, inv:[{inum, idt, val, sbpcode?, sbnum?, sbdt?, itms:[{txval, rt, iamt, csamt}]}]}]` | Grouped by `exp_typ` (WPAY or WOPAY). **Items are flat: no `num` and no `itm_det`.** WOPAY has iamt = csamt = 0. `sbnum` is a string of 3–7 digits; `sbpcode` is 1–6 alphanumeric characters |
| `nil` | `{inv:[{sply_ty, expt_amt, nil_amt, ngsup_amt}]}` | `sply_ty` is INTRB2B, INTRB2C, INTRAB2B or INTRAB2C. Zeros are written |
| `hsn` (≥ 05/2025) | `{hsn_b2b:[row], hsn_b2c:[row]}` with row `{num, hsn_sc, desc, user_desc, uqc, qty, rt, txval, iamt, camt, samt, csamt}` | `num` is sequential. `desc` is the official HSN master description. SAC (99…) has uqc "NA" and qty 0. HSN is 4–8 digits, or 6–8 if AATO > ₹5 Cr. The code must exist in the HSN master |
| `doc_issue` | `{doc_det:[{doc_num, docs:[{num, from, to, totnum, cancel, net_issue}]}]}` | `doc_num` 1–12, in this order: outward invoices, inward from unregistered, revised invoice, debit note, credit note, receipt voucher, payment voucher, refund voucher, then four delivery-challan types. `net_issue = totnum − cancel` |

## 3. Field formats

| Field | Format |
|---|---|
| Dates (`idt`, `nt_dt`, `sbdt`) | `dd-mm-yyyy` strings. The window is 01-07-2017 to the last day of `fp`. A shipping-bill date may be later |
| `inum`, `nt_num` | `^[A-Za-z0-9/-]{1,16}$`, and not numerically zero. Uniqueness is case-insensitive |
| `pos` | 2-digit string: 01–38, 96 or 97 |
| `rt` | One of 0, 0.1, 0.25, 1, 1.5, 3, 5, 6, 7.5, 12, 18, 28, 40 |
| `diff_percent` | `0.65` or omitted |
| Amounts | JSON numbers with 2 decimals. Invoice value up to 13.2 digits; taxable and cess up to 11.2 |
| Recipient (`ctin`) | Checksum-valid GSTIN, UIN, TDS or NRTP (see `app/gst/identifiers.py`) |

## 4. Size

The tool splits output above **4.7 MB** (OFF:42). b2b, cdnr and b2cl are split by top-level group, and every
chunk repeats the envelope. **Our adapter keeps every file under 4.7 MB the same way. It never drops data, and
fails loudly if a single group cannot fit.** The "19,000 items" limit appears only in help text; we enforce
it anyway, as the stricter bound.

## 5. Tool behaviour we deliberately do NOT copy

| Tool behaviour | Our rule |
|---|---|
| Recomputes tax as rate × taxable with float `toFixed(2)`, ignoring the invoice's tax amounts | We use `Decimal`. A mismatch between the invoice's tax and the computed tax is a validation issue for a human, never a silent rewrite. **Open decision for M5:** report the invoice's amounts, or the computed ones (as the tool does)? |
| A second row with the same rate (or the same HSN+UQC) **replaces** the first | Same-rate lines are **summed**. HSN rows are keyed by (hsn, uqc, rate) |
| B2CL rows at or below the threshold are dropped with only a log line | Classification decides the section. Nothing is ever dropped |
| Leaks non-schema keys (`supplierRecipientName`, `doc_typ`, possibly `flag`, `chksum`, `uni_key`) | We write schema keys only |
| Large non-b2b sections may be dropped when chunking | We split or fail with an error |
