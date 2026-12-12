# GSTR-1 DocAI — Phase 1 Architecture

| | |
|---|---|
| Status | **Approved with decisions recorded in §12 (2026-12-11)** |
| Date | 2026-12-11 |
| Scope | Single CA firm (Bangalore), multi-tenant-ready |
| Volume | ~2,000 docs/month, peak ~10 docs/min, 8–10 users, 3–5 concurrent |

This document answers the 11 Phase 1 deliverables. Section 0 lists where I deliberately deviate from the
original brief and why. Section 12 lists open questions that block Phase 2.

---

## 0. Proposed changes to the brief

These are made in the spirit of "minimal for one firm, extensible to SaaS". Each is reversible later.

| # | Brief says | Proposal | Why |
|---|---|---|---|
| C1 | AWS SQS queue | **Postgres-backed job queue** (`SELECT … FOR UPDATE SKIP LOCKED`) behind a `JobQueue` interface | At ~0.2 jobs/min average and 10/min peak, a separate broker is pure overhead. Postgres gives transactional enqueue: the document row and its job commit together, so there is no lost-job or orphan-job window and no outbox needed. Swap to SQS behind the same interface when volume justifies it. |
| C2 | Next.js | **Vite + React SPA** (TypeScript, Tailwind, TanStack Query, React Router), served same-origin behind the API's reverse proxy | All business logic is in FastAPI. Next.js adds a second server runtime (Node) with nothing to do, plus a cross-origin auth/cookie problem or a BFF layer. A static SPA is one fewer service to run, secure and patch. **Decided: Vite SPA.** |
| C3 | PDF text → OCR → multimodal AI | **Deterministic first, then one LLM call:** (1) e-invoice QR decode, (2) PDF text layer → text-only LLM structuring, (3) scans/images → vision LLM directly. **No separate OCR engine in v1.** | PDF text extraction yields *text*, not *fields* — you still need an LLM (or per-layout templates) to structure it, so "avoid AI calls" really means "use the cheap text-mode call". Modern vision models beat Tesseract-class OCR on Indian invoice layouts, and a separate OCR stage doubles the error surface. OCR stays a pluggable fallback for data-residency cases. |
| C4 | Extract from PDFs only | ~~Add sales-register import as a first-class input~~ **Decided: PDFs and images are the primary input. Register import is deferred** (the `upload_batches.source` column keeps the door open) | Confirmed: documents arrive mostly as PDFs and images, not as software exports. That makes extraction quality and the review UI the core of the product, and makes the scan/photo path (vision LLM) a primary path, not a fallback. |
| C5 | Reviewer approves extracted data (implied per invoice) | **Exception-based review + return-level maker-checker sign-off.** Preparer clears exceptions; clean invoices can be bulk-verified; a Reviewer (≠ preparer) approves the *return* before output | Per-invoice manual approval of 2,000 docs/month will not happen in practice — people will click through, which is worse than an honest bulk action. Approval gate on the return is where the legal accountability sits. |
| C6 | Store original vs corrected values | **Immutable `extraction_runs.raw_output` (JSON) + current values on the invoice + field-level `invoice_corrections` log** | Avoids duplicating every column as `*_extracted`/`*_corrected`. Original is always reconstructable; every change has who/when/old/new/reason. |
| C7 | Generate GSTN JSON | **De-risk GSTN first (Milestone 1 spike), and output both JSON and the official offline-tool Excel template** | JSON compatibility is the single highest risk; it should be proven against the real offline tool before anything else is built on it. The Excel template is a fallback path the offline tool itself validates. |
| C8 | ECS/microservice-ish AWS layout | **One small EC2 (docker compose: proxy, api, worker) + RDS Postgres + S3, in ap-south-1 (Mumbai)** | Compute is stateless (state lives in RDS + S3), so a single instance is rebuildable in minutes. Move to ECS Fargate when there's a second tenant or an uptime SLA. |
| C9 | Tenant isolation in app code | **App-level `firm_id` scoping + Postgres Row-Level Security as a second wall** | RLS is cheap to add on day one and very expensive to retrofit. A forgotten `WHERE firm_id = …` then fails closed instead of leaking. |
| C10 | All GSTR-1 tables | **v1 scope cut** — see §7.4 | Amendments, advances, ECO tables and GSTR-1A each add real rule complexity; ship the core tables correctly first. |

---

## 1. Recommended architecture

**Modular monolith**: one Python codebase, two process types (API, worker), one database, one bucket.

- **API (FastAPI)** — auth, CRUD, upload intake, review, approvals, output generation (synchronous for
  JSON/Excel — a return of a few thousand invoices compiles in well under a second).
- **Worker (same codebase, different entrypoint)** — polls the `jobs` table; runs extraction, classification,
  validation. Horizontally scalable by running more containers; `SKIP LOCKED` makes that safe.
- **Postgres** — system of record, job queue, sessions, audit log.
- **S3 (private, SSE-KMS)** — originals, rendered page images, generated outputs. Accessed only via the API
  (streamed) or short-lived presigned URLs issued after authorization.
- **LLM provider** — behind an `ExtractionProvider` interface. Default: Anthropic Claude (direct API or via
  Amazon Bedrock, depending on Q3).

Module boundaries inside the monolith (each a Python package with its own service layer; no cross-module
table access except via services):

```
identity      firms, users, roles, sessions
clients       clients, gst_registrations, return_periods
documents     batches, documents, storage, intake (zip/dup/malware)
extraction    pipeline, providers, schemas, usage/cost
gst           classification, validation rules, reference data (states, rates, UQC, HSN)
review        corrections, review states, approvals
returns       gstr1 compiler, GSTN schema mappers (versioned), output files
reports       excel builders
audit         append-only events
platform      jobs, config, logging, errors
```

---

## 2. System architecture diagram

```mermaid
flowchart LR
  subgraph Browser
    SPA[React SPA]
  end

  subgraph EC2["EC2 (docker compose)"]
    PX[Caddy<br/>TLS + static SPA]
    API[FastAPI<br/>API process]
    WK[Worker process<br/>x N]
    AV[ClamAV daemon]
  end

  subgraph AWS["AWS ap-south-1"]
    DB[(RDS Postgres<br/>data + jobs + audit)]
    S3[(S3 private bucket<br/>SSE-KMS)]
    SM[Secrets Manager]
    CW[CloudWatch Logs]
  end

  LLM[[LLM provider<br/>Claude API / Bedrock]]
  GST[[GST Offline Tool<br/>on user's Windows PC]]

  SPA -- HTTPS cookie session --> PX --> API
  API -- SQL + enqueue in same txn --> DB
  API -- put / stream get --> S3
  WK -- claim job SKIP LOCKED --> DB
  WK -- get original / put page images --> S3
  WK -- scan --> AV
  WK -- structured extraction --> LLM
  API & WK -. logs .-> CW
  API & WK -. secrets at boot .-> SM
  SPA -- download JSON/XLSX --> GST
```

### Document processing flow and state machine

```mermaid
stateDiagram-v2
  [*] --> uploaded
  uploaded --> rejected: bad type / malware / duplicate (policy)
  uploaded --> queued: stored + scanned
  queued --> processing: worker claims job
  processing --> extracted: all invoices extracted
  processing --> queued: transient error (retry w/ backoff, max 5)
  processing --> failed: permanent error / retries exhausted
  failed --> queued: user retry
  extracted --> needs_review: any hard error / warning / low confidence
  extracted --> ready: clean
  needs_review --> ready: exceptions resolved by preparer
  ready --> needs_review: edited again
  rejected --> [*]
```

Return-level states: `draft → in_review → approved → generated → (reopened → in_review)`.
Approval is invalidated automatically if any included invoice is edited after approval.

---

## 3. Project folder structure

```
gstin-docai/
├── VERSION
├── README.md
├── docker-compose.yml            # local dev: postgres, minio, clamav, api, worker, web
├── docker-compose.prod.yml
├── .env.example                  # names only, no values
├── docs/
│   ├── architecture/             # this doc + ADRs
│   ├── gstn/                     # official schema notes, source URLs, version/date used
│   └── runbooks/                 # deploy, backup/restore, incident
├── backend/
│   ├── pyproject.toml            # uv, pinned
│   ├── alembic/                  # migrations (incl. RLS policies)
│   ├── app/
│   │   ├── main.py               # API entrypoint
│   │   ├── worker.py             # worker entrypoint
│   │   ├── core/                 # config, db, security, tenancy context, errors, logging
│   │   ├── identity/             # models.py, schemas.py, service.py, router.py (one folder per module)
│   │   ├── clients/
│   │   ├── audit/
│   │   ├── documents/            # M3
│   │   ├── extraction/           # M3: providers/, prompts/, pipeline.py
│   │   ├── gst/                  # identifiers, reference data; rules/ and classify.py in M4
│   │   ├── review/               # M4
│   │   ├── returns/              # period.py, formats/ (ReturnFormat adapters, §7.5)
│   │   ├── reports/              # M5
│   │   └── jobs/                 # M3
│   └── tests/
│       ├── unit/  integration/  tenancy/  fixtures/   # synthetic invoices only
├── frontend/
│   ├── package.json              # pnpm, pinned
│   └── src/
│       ├── api/                  # openapi.json + schema.d.ts generated from the backend; client.ts
│       ├── components/ui.tsx     # the few shared Tailwind primitives (no component library)
│       ├── lib/                  # session, labels, small helpers
│       ├── layout/
│       └── pages/                # one folder or file per screen
├── e2e/                          # Playwright
└── infra/                        # Terraform: VPC, EC2, RDS, S3, KMS, IAM, CloudWatch
```

The TypeScript API client is **generated from FastAPI's OpenAPI** so request/response types are never
hand-duplicated.

---

## 4. Database design

Conventions: UUIDv7 primary keys; every tenant-owned table has `firm_id NOT NULL` + RLS policy;
money as `NUMERIC(15,2)`, rates as `NUMERIC(5,2)` — **never floats**; `created_at/updated_at/created_by`;
optimistic locking via `version INT` on editable rows; soft-delete only where history matters.

### 4.1 Entities

```mermaid
erDiagram
  firms ||--o{ users : has
  firms ||--o{ clients : has
  clients ||--o{ gst_registrations : has
  gst_registrations ||--o{ return_periods : has
  return_periods ||--o{ upload_batches : has
  upload_batches ||--o{ documents : contains
  documents ||--o{ extraction_runs : attempts
  documents ||--o{ invoices : yields
  invoices ||--o{ invoice_line_items : has
  invoices ||--o{ validation_results : has
  invoices ||--o{ invoice_corrections : has
  return_periods ||--o{ invoices : includes
  return_periods ||--o{ return_approvals : has
  return_periods ||--o{ generated_files : has
  firms ||--o{ audit_events : logs
  firms ||--o{ jobs : runs
  extraction_runs ||--o{ ai_usage : costs
```

### 4.2 Tables (key columns)

| Table | Key columns | Notes |
|---|---|---|
| `firms` | id, name, slug, status, settings jsonb | The tenant. |
| `users` | id, firm_id, email (citext), name, password_hash (argon2id), role, is_active, mfa_secret_enc, last_login_at | Unique (firm_id, email). v1: one role per user. SaaS later: global identity + memberships table. |
| `sessions` | id (opaque, hashed), user_id, firm_id, expires_at, idle_expires_at, ip, user_agent, revoked_at | Server-side sessions; revocation is immediate. |
| `clients` | id, firm_id, legal_name, trade_name, pan, address, contact_*, is_active | PAN is the natural key behind multiple GSTINs. |
| `gst_registrations` | id, firm_id, client_id, gstin, state_code, registration_type (regular/composition/SEZ…), filing_frequency (monthly/QRMP), einvoice_applicable, effective_from/to | Unique (firm_id, gstin). Frequency is per FY quarter in reality — modelled as dated rows if needed. |
| `return_periods` | id, firm_id, registration_id, return_type ('GSTR1'), period (YYYY-MM or quarter), status, locked_at | Unique (registration_id, return_type, period). |
| `upload_batches` | id, firm_id, return_period_id, source ('pdf'/'sales_register'), status, counts jsonb, uploaded_by | Status derived from document states. |
| `documents` | id, firm_id, batch_id, original_filename, storage_key, sha256, mime, size_bytes, page_count, parent_document_id (zip), status, failure_code, failure_detail | Unique (firm_id, registration_id, sha256) for dedupe (policy: warn + link, not hard-reject). |
| `extraction_runs` | id, firm_id, document_id, attempt, method (qr/text_llm/vision_llm/register), provider, model, prompt_version, schema_version, raw_output jsonb, status, error, started/finished_at | **Immutable.** The "original extracted values" live here. |
| `invoices` | id, firm_id, return_period_id, document_id, source_run_id, page_range, doc_type (INV/CRN/DBN), section (B2B/B2CL/B2CS/CDNR/CDNUR/EXP/NIL…), supplier_gstin, recipient_gstin, recipient_name, doc_number, doc_date, pos_state_code, reverse_charge, supply_type (inter/intra), export_type, shipping_bill_no/date, port_code, original_doc_number/date (notes), taxable_value, igst, cgst, sgst, cess, total_value, irn, review_status, field_confidence jsonb, field_evidence jsonb, version | Current values. Unique (firm_id, supplier_gstin, fiscal_year, doc_type, normalized doc_number) enforced as a *validation*, not a DB constraint, so duplicates can be surfaced rather than lost. |
| `invoice_line_items` | id, firm_id, invoice_id, line_no, description, hsn_sac, qty, uqc, unit_price, taxable_value, gst_rate, igst, cgst, sgst, cess | |
| `invoice_corrections` | id, firm_id, invoice_id, line_item_id null, field, old_value, new_value, reason, user_id, at | Field-level change log. |
| `validation_results` | id, firm_id, invoice_id, rule_code, rule_version, severity (error/warning/recommendation), field, message, details jsonb, status (open/resolved/overridden), override_reason, overridden_by | Recomputed on every edit; overrides only allowed for warnings, never hard errors. |
| `review_actions` | id, firm_id, invoice_id, action (verify/reject/reopen), comment, user_id, at | |
| `return_approvals` | id, firm_id, return_period_id, snapshot_hash, action (submit/approve/reject/reopen), comment, user_id, at | `snapshot_hash` = hash of the included invoice set; approval invalid if it changes. |
| `generated_files` | id, firm_id, return_period_id, kind (gstr1_json/offline_excel/review_xlsx/exceptions_xlsx), schema_version, storage_key, sha256, snapshot_hash, generated_by, at | History kept forever (within retention). |
| `jobs` | id, firm_id, kind, payload jsonb, idempotency_key unique, status, attempts, max_attempts, run_after, locked_by, locked_until, last_error | Queue. Lease-based (`locked_until`) so a crashed worker's job is reclaimed. |
| `ai_usage` | id, firm_id, extraction_run_id, provider, model, input_tokens, output_tokens, cache_read_tokens, cost_usd, latency_ms | Cost per document/batch/firm. |
| `audit_events` | id, firm_id, actor_user_id, action, entity_type, entity_id, ip, user_agent, request_id, metadata jsonb (no invoice PII), at | **Append-only**: app DB role has INSERT/SELECT only on this table. |
| `rule_settings` | id, firm_id, registration_id null, rule_code, enabled, params jsonb | Configurable rules (§7.3). |

Reference data (states, GST rates, UQC list, HSN master) lives in **versioned files in the repo**, loaded at
startup — not tenant data, not editable at runtime.

---

## 5. API specification (v1)

REST under `/api/v1`, JSON, OpenAPI-generated docs. Auth: httpOnly `Secure SameSite=Lax` session cookie
+ CSRF token header on mutating requests. Tenant is **always derived from the session**, never from the URL
or body. Lists are cursor-paginated (`?cursor=&limit=`) with filters.

**Error envelope** (all non-2xx):
```json
{ "error": { "code": "INVOICE_VERSION_CONFLICT", "message": "…", "details": {…}, "request_id": "…" } }
```
Status usage: 400 validation, 401 unauthenticated, 403 role, **404 for cross-tenant ids** (never 403 —
don't confirm existence), 409 version/state conflict, 413 too large, 422 business rule, 429 rate limit.

| Area | Endpoints | Roles |
|---|---|---|
| Auth | `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`, `POST /auth/password`, `POST /auth/mfa/*` | any |
| Users | `GET/POST /users`, `PATCH /users/{id}` (role, active), `POST /users/{id}/reset-password` | Admin |
| Clients | `GET/POST /clients`, `GET/PATCH /clients/{id}` | Admin, Preparer (write); all (read) |
| Registrations | `GET/POST /clients/{id}/registrations`, `PATCH /registrations/{id}` | same |
| Return periods | `GET/POST /registrations/{id}/periods`, `GET /periods/{id}` (summary counts by section/status) | same |
| Batches | `POST /periods/{id}/batches` → batch; `POST /batches/{id}/files` (multipart, streamed, per-file result); `POST /batches/{id}/register-import`; `GET /batches/{id}`; `GET /periods/{id}/batches` | Preparer+ |
| Documents | `GET /batches/{id}/documents`, `GET /documents/{id}`, `GET /documents/{id}/content` (streamed, authz-checked), `GET /documents/{id}/pages/{n}` (PNG), `POST /documents/{id}/retry` | read: all; retry: Preparer+ |
| Invoices | `GET /periods/{id}/invoices?section=&status=&severity=&q=`, `GET /invoices/{id}` (+lines, validations, corrections), `PATCH /invoices/{id}` (requires `version`, `reason`), `PUT /invoices/{id}/lines`, `POST /invoices` (manual entry), `DELETE /invoices/{id}` (exclude, soft) | Preparer+ write |
| Review | `POST /invoices/{id}/verify`, `POST /invoices/bulk-verify` (only invoices with zero open errors/warnings), `POST /invoices/{id}/reopen`, `POST /validations/{id}/override` | Preparer+ |
| Return | `POST /periods/{id}/validate` (full-return checks: duplicates, doc series, HSN totals), `POST /periods/{id}/submit`, `POST /periods/{id}/approve`, `POST /periods/{id}/reject` | submit: Preparer; approve/reject: **Reviewer, and not the submitter** |
| Output | `POST /periods/{id}/generate` (409 unless approved & snapshot unchanged), `GET /periods/{id}/files`, `GET /files/{id}/download` | generate: Reviewer/Admin; download: all (audited) |
| Reports | `GET /periods/{id}/reports/{kind}.xlsx` (extraction, validation, duplicates, unprocessed, category summary, tax summary, hsn) | all |
| Dashboard | `GET /dashboard` | all |
| Audit | `GET /audit?entity_type=&entity_id=&actor=&from=&to=` | Admin, Auditor |

Idempotency: `POST` that creates resources accepts `Idempotency-Key`; uploads are idempotent by
(batch, sha256).

---

## 6. AI extraction strategy

### 6.1 Pipeline per document

1. **Intake (API, sync):** magic-byte type check (not extension), size limits (25 MB/file, 500 MB/batch),
   ZIP expansion with limits (max entries, max uncompressed size, ratio check, no nested zips, path
   sanitization), SHA-256, store to S3, enqueue `scan` job — all in one DB transaction.
2. **Scan (worker):** ClamAV. Encrypted/password-protected PDFs → `failed: PDF_ENCRYPTED` with clear message.
3. **Split & classify pages:** pypdfium2 for PDFs, Pillow for images (EXIF rotation applied), run in a
   child process with a time limit (decision 13). Render each page to PNG (for preview + vision). Detect text layer
   per page. Multi-invoice PDFs are split by the LLM returning page ranges per invoice.
4. **Deterministic pass:** decode **e-invoice signed QR** if present (zxing-cpp, decision 16 → JWT payload: seller GSTIN,
   buyer GSTIN, doc no, doc type, date, value, main HSN, IRN). Verify the signature against NIC's public key
   when available. These fields are then *ground truth* that the LLM output is checked against.
5. **LLM structuring:**
   - text layer present → **text-only** call (cheap) with page text + layout hints;
   - no text layer / garbled → **vision** call with page images.
   - Structured output via tool-use/JSON schema (Pydantic → JSON Schema). Per field: `value`, `confidence`,
     `evidence` (page + quoted text snippet). Prompt instructs `null` when absent — never infer.
6. **Post-checks (deterministic):** schema validation; arithmetic cross-check; QR cross-check; any mismatch →
   field flagged `needs_review`. Escalate to a stronger model **only** when the cheap pass fails schema or
   arithmetic, not by default.
7. **Classify + validate** (§7) → invoice `ready` or `needs_review`.

**Confidence is never used as proof.** It only orders the review queue. Hard errors come only from
deterministic rules.

### 6.2 Provider abstraction

```python
class ExtractionProvider(Protocol):
    name: str
    async def extract(self, req: ExtractionRequest) -> ExtractionResult: ...
    # ExtractionRequest: pages (text and/or images), schema_version, prompt_version, model_tier
    # ExtractionResult: parsed (validated Pydantic), raw (stored verbatim), usage, latency
```
Implementations: `AnthropicProvider`, `BedrockProvider`, `FakeProvider` (deterministic, used in tests/CI).
Model ids, tiers and prices are configuration, not code. Prompts and schemas are versioned files; every
`extraction_run` records which versions produced it.

### 6.3 Cost estimate (Claude pricing as of 2026-12-11, platform.claude.com/docs/en/about-claude/pricing)

Assume ~4k input tokens (prompt + schema, mostly cacheable, + page content) and ~1.5k output per invoice.

| Model | Input / Output per MTok | ≈ per doc | ≈ 2,000 docs/month |
|---|---|---|---|
| Claude Haiku 5.5 | $0.10 / $0.50 | ~$0.001 | ~$2–3 |
| Claude Sonnet 5.5 | $2 / $10 | ~$0.025 | ~$50 |

Plan: Haiku-tier for text-layer PDFs, Sonnet-tier for scans and escalations; **choose by measured accuracy on
a labelled fixture set in Milestone 3, not by this table.** Even worst-case, AI cost is small next to
infrastructure; accuracy matters far more than token cost here. Batch API (50% off) is not used — latency
up to 24h is unacceptable for an interactive review workflow.

---

## 7. GSTN / GST strategy

### 7.1 Source of truth and the spike (Milestone 1, before feature work)

1. Download the **current GSTR-1 offline tool and its Excel template** from gst.gov.in (Downloads → Offline
   Tools) and the published GSTR-1 JSON schema/API docs from the GSTN developer portal. Record the exact
   version and download date in `docs/gstn/SOURCES.md`.
2. Derive our JSON Schema + Pydantic models for the exact version, table by table. Every field gets a
   citation to the official doc.
3. Hand-build synthetic fixtures for each v1 table, generate JSON, **import into the actual offline tool**,
   and record the result. This needs a **Windows machine with the offline tool** (Q5).
4. Only then build the compiler on top.

I am **not** writing down GSTN field names in this document as settled facts — they must come from the
official docs fetched in the spike. Items I already know must be checked explicitly because they changed
recently and trip up third-party generators:
- The HSN summary (Table 12) split into **B2B and B2C** parts and stricter HSN-digit requirements by
  turnover — confirm current structure.
- Table 13 (documents issued) is mandatory.
- Tables 14/14A/15 (e-commerce supplies) exist — out of v1 scope, but the schema must not break when absent.
- GSTR-1A exists as a post-filing amendment return — out of v1 scope.
- **E-invoiced B2B invoices are auto-populated into GSTR-1 from the IRP.** Uploading them again via
  JSON overwrites/duplicates. Handling: `gst_registrations.einvoice_policy` is a **required** setting
  (`include_all` / `exclude_irn`) with no default. A return cannot be generated until it is set, and invoices
  carrying an IRN are flagged in review either way. The right value per client comes from the CA (see
  `docs/questions-to-ca.md`).

### 7.2 Schema mapping layer

```
returns/gstn/
  registry.py          # schema_version -> mapper; selected per return_period (date-effective)
  v<X>/
    models.py          # Pydantic models mirroring official JSON exactly
    schema.json        # JSON Schema used to validate output before download
    mapper.py          # domain invoices -> official structure (pure functions)
    excel_template.py  # same data -> official offline-tool Excel template
    fixtures/          # synthetic inputs + expected outputs (golden files)
```
Compiler is a pure function: `(approved invoice snapshot, registration, period, schema_version) → bytes`.
Same input always produces byte-identical output (sorted keys/lists, fixed rounding) so golden-file tests work
and the `snapshot_hash` is meaningful.

### 7.3 Classification and validation

Classification is deterministic code, based on: recipient GSTIN presence/validity, supplier vs place-of-supply
state (inter/intra), invoice value vs the B2CL threshold (currently ₹1 lakh for inter-state B2C — **threshold is
configuration with an effective date, not a constant**), doc type, export indicators, nil/exempt/non-GST
flags. Every classification stores the reason so the reviewer can see *why* it landed in B2CS.

Rule families (each rule: code, version, severity, applicable sections, unit tests):
- **Identity:** GSTIN format + checksum (mod-36 check digit), state code ↔ GSTIN prefix, supplier GSTIN =
  the registration being filed (hard error if not — catches wrong-client uploads).
- **Document:** number ≤16 chars and allowed charset, date within period (or allowed late reporting), not
  future-dated, FY-unique.
- **Tax arithmetic:** line taxable × rate = tax (±₹1 tolerance, configurable); IGST xor CGST+SGST by
  supply type; CGST = SGST; header = Σ lines; total reconciliation.
- **Rates:** rate ∈ notified slab set (versioned reference data — GST rates were rationalised in 2025;
  the set is data, not code).
- **Notes:** CRN/DBN reference an original doc; note value sign and magnitude sanity.
- **Section-required fields:** e.g. exports require export type; shipping bill fields recommended.
- **Return-level:** duplicates across batches/periods, doc-series gaps (Table 13), HSN summary totals tie
  to invoice totals.
- **Configurable** (via `rule_settings`): rounding tolerance, whether reverse-charge applies to a client's
  supplies, threshold overrides with effective dates, intra-state-SEZ handling.

Rules **never mutate data**. A rule may *suggest* a fix that the user explicitly applies (recorded as a
correction).

### 7.4 v1 scope

| In v1 | Deferred (explicitly) |
|---|---|
| B2B (incl. RCM, SEZ with/without payment, deemed export), B2CL, B2CS, CDNR, CDNUR, EXP (WPAY/WOPAY), NIL/Exempt/Non-GST, HSN summary, Documents issued | Amendments (B2BA, B2CLA, B2CSA, CDNRA, CDNURA, EXPA), Advances (AT/ATADJ + amendments), ECO tables 14/15, GSTR-1A, IFF-specific flows (if QRMP clients exist, IFF is likely needed soon — see Q4) |

No portal login, credential storage or scraping. Filing through the GST portal API is a **possible future
channel** (owner decision, 2026-12-11), not v1 scope. See §7.5.

### 7.5 Adapters: other return formats and filing channels

Two small seams, each with one implementation in v1:

```
approved invoices --(classify, M4)--> Gstr1Return (format-neutral: Decimal, date, enums)
                                          |
                                ReturnFormat adapter          <- one per (return type, official schema version)
                                          |                      v1: gstr1-offline-json GST3.2.4
                                   RenderedFile(s)
                                          |
                                 FilingChannel                <- v1: manual download only
```

- **`ReturnFormat`**: `id`, `supports(period)`, `render(model) -> files`, `validate(files) -> issues`. The
  registry picks the adapter by return type and period. New formats (GSTR-1A, IFF, a newer offline-tool
  version, the portal API "save" payload) are new adapters over the same model. Domain and validation code
  don't change.
- **`FilingChannel`** (documented now, **not built**): `ManualDownload` in v1. A future `GspApiChannel` would
  submit through a licensed **GST Suvidha Provider**, because GSTN's API is only open to third parties that
  way. It also needs per-taxpayer OTP authorisation and short-lived auth tokens, and must store no portal
  passwords. That gets its own security design, audit events and explicit filer consent when it's taken up.
  The offline JSON and the API save payload share most section structures, so the model and most mapping
  carry over.

---

## 8. Security and tenant isolation

### 8.1 Tenant isolation — three layers

1. **Request context:** middleware resolves session → `(user_id, firm_id, role)`; stored in a contextvar.
   No endpoint accepts `firm_id` as input.
2. **Repository layer:** all tenant-table queries go through a base repository that injects `firm_id`;
   lint rule/test that forbids raw `select(Model)` on tenant tables outside it.
3. **Postgres RLS:** every tenant table has `USING (firm_id = current_setting('app.firm_id')::uuid)`;
   the API/worker sets `SET LOCAL app.firm_id` per transaction. The app connects as a non-owner role
   without `BYPASSRLS`. Migrations run as a separate owner role.

Storage keys: `firms/{firm_id}/…`; objects are never addressed by user-supplied keys — always looked up via
a tenant-scoped DB row first. Workers: each job carries `firm_id`, and the worker sets the RLS context from
the job row before touching data. Reports and generated files go through the same paths.

### 8.2 Controls

| Area | Control |
|---|---|
| Passwords | argon2id; min length 12 + breached-password check (local k-anonymity list, no external call); lockout/backoff after failures |
| MFA | **TOTP for Admin and Reviewer recommended for v1** (financial data; cheap to add) — Q8 |
| Sessions | server-side, 30-min idle / 12-h absolute, rotate on login, revoke on deactivate/password change |
| Web | CSRF token, strict CSP, HSTS, `X-Content-Type-Options`, no inline scripts; documents served with `Content-Disposition: attachment` or rendered as PNG — never rendering client PDFs as HTML |
| Uploads | magic-byte allowlist, size/zip-bomb limits, ClamAV, filename sanitisation, processing in worker only |
| AI | invoice content is treated as data: extraction prompts are schema-only (no tools, no actions), so prompt injection inside an invoice can at worst corrupt that invoice's fields — which validation and review catch |
| Secrets | AWS Secrets Manager → env at container start; nothing in repo; `.env.example` holds names only |
| Encryption | TLS everywhere; RDS + S3 encrypted with KMS; S3 Block Public Access on; bucket policy denies non-TLS |
| Logging | structured JSON with request_id; **no invoice values, GSTINs or names in logs** — ids only |
| Audit | append-only table covering upload, extraction, correction, verify, approve/reject, generate, download, login, user admin |
| Backups | RDS automated backups + PITR (14 days) + monthly snapshot kept longer; S3 versioning + lifecycle; quarterly restore drill (runbook) |
| Retention | GST law requires accounts/records for 72 months from the due date of the annual return for the year — default retention 8 years, configurable per firm; deletion is a deliberate admin process, never automatic in v1 |
| Privacy | DPDP Act 2023: the CA firm is the data fiduciary for its clients' data; we are the processor. Sending invoices to an LLM provider is a sub-processing decision the firm must accept (Q3) |

---

## 9. Testing strategy

| Layer | What | Tooling |
|---|---|---|
| Unit | GSTIN checksum, classification table-driven cases, every validation rule (pass + fail), money rounding, GSTN mappers | pytest, hypothesis for arithmetic |
| Golden files | Synthetic return → JSON byte-for-byte equal to committed expected output; JSON Schema validation | pytest |
| Offline-tool acceptance | Same fixtures imported into the real GSTN offline tool; result recorded in `docs/gstn/` per schema version | **manual**, Windows — cannot be automated in CI; stated, not hidden |
| Extraction eval | Labelled synthetic invoice set (digital, scanned, multi-invoice, e-invoice QR, poor scans); field-level precision/recall per provider/model; gate on regressions | pytest marker `eval`, run on demand (costs money) |
| Integration | API + real Postgres + local storage folder + FakeProvider: upload → extract → review → approve → generate | pytest + httpx |
| Tenancy | Two firms seeded; every endpoint called cross-tenant must 404; direct SQL with wrong `app.firm_id` returns zero rows; storage keys of firm B unreachable via firm A session | pytest, generated from OpenAPI route list so new endpoints are covered automatically |
| Upload | type spoofing, zip bomb, path traversal, EICAR test file, encrypted PDF, duplicates | pytest |
| E2E | Full workflow in browser | Playwright |
| Security | dependency audit (pip-audit, pnpm audit), bandit, OWASP ZAP baseline against staging | CI |

All fixtures are synthetic, with fictitious GSTINs that pass the checksum (generated) and clearly fake names.

---

## 10. Milestones

Re-cut from the brief's 7 phases so that the highest risk (GSTN output) is proven first and each milestone
ends in something a CA can actually use.

| M | Content | Exit criteria |
|---|---|---|
| **M0** | This doc approved; open questions answered | Sign-off |
| **M1 — GSTN spike** | Official schema research, Pydantic/JSON Schema for v1 tables, compiler from hand-entered fixtures, Excel template output | JSON imported into real offline tool without errors for every v1 table |
| **M2 — Foundation** | Repo, docker compose, FastAPI, Postgres + Alembic + RLS, auth/sessions/RBAC, users, clients, registrations, periods, audit, SPA shell, CI | Tenancy test suite green; login → create client → period works locally |
| **M3 — Intake + extraction** | Upload/zip/dedupe/scan, job queue, page preparation (pypdfium2), QR decode, provider abstraction, LLM extraction, page split, cost tracking, eval set | Eval report on fixture set; batch of 100 docs processes without blocking UI |
| **M4 — Validate + review** | Classification, rule engine, review UI (doc preview beside editable fields, line editor), corrections, bulk-verify, return submit/approve | Preparer → reviewer flow end-to-end on fixtures |
| **M5 — Output + reports** | Wire compiler to approved data, generate/download history, all Excel reports | Real-shaped (synthetic) month end-to-end incl. offline-tool import |
| **M6 — Production** | Terraform, prod compose, backups + restore drill, monitoring/alerts, ZAP, runbooks, UAT with the firm on a real (non-committed) month | Firm signs off on a parallel run against their current process |

Recommend a **parallel run for at least one filing cycle** before the firm relies on it.

---

## 11. Infrastructure estimate (AWS ap-south-1, on-demand, USD/month, approximate)

| Item | Spec | ≈ Cost |
|---|---|---|
| EC2 | t4g.medium (2 vCPU, 4 GB), 50 GB gp3 | $25–30 |
| RDS Postgres | db.t4g.small, single-AZ, 50 GB gp3, 14-day PITR | $35–45 |
| S3 + KMS | <50 GB/year, versioning | $3–5 |
| Secrets Manager, CloudWatch logs/alarms | | $10–15 |
| Elastic IP / data transfer | | $5 |
| LLM | see §6.3 | $5–50 |
| **Total** | | **≈ $85–150/month** |

Upgrade path when warranted: RDS Multi-AZ (+~$35), ALB + 2× ECS Fargate tasks (+~$50), SQS. Verify current
prices with the AWS pricing calculator before quoting the firm — these are estimates, not quotes.

---

## 12. Decisions and remaining questions

### 12.1 Decided (2026-12-11)

| # | Question | Decision | Design impact |
|---|---|---|---|
| 1 | Input source | Mostly PDFs and images; no sales-register exports | C4 updated. Vision extraction is a primary path. Register import deferred. Extraction eval set must include a large share of scans and phone photos. |
| 2 | E-invoicing | Unknown, to be asked per client | Required per-registration `einvoice_policy` with no default (§7.1). Asked in `docs/questions-to-ca.md`. |
| 3 | LLM consent | Assumed granted by the firm | Default provider: Anthropic Claude API. Bedrock stays as a drop-in provider. The firm should record this consent in writing before go-live (tracked in the questions doc). |
| 4 | Filing frequency (QRMP/IFF) | Unknown, to be asked | Schema already stores `filing_frequency`. IFF support is decided once the CA answers; until then v1 targets monthly GSTR-1 plus quarterly GSTR-1 for QRMP filers. |
| 5 | Offline-tool validation | A CA firm employee runs it | M1 exit depends on their availability. We hand them synthetic JSON files plus a checklist and they report the results. |
| 6 | Frontend | Simpler is better | Vite + React SPA (C2). |
| 7 | Amendments in v1 | Unknown, to be asked | Deferred unless the CA says they are frequent. |
| 8 | MFA | Decided by us: **TOTP mandatory for Admin and Reviewer**, optional for others | Built in M2. |
| 9 | AWS account | **The CA firm owns the AWS account for now.** The SaaS option stays open | All infrastructure is Terraform modules parameterised by account, region and tenant, with no account ids or names hard-coded. The app never assumes a single firm (firm_id plus RLS everywhere). If this becomes a multi-firm product later, there are two routes: (a) one vendor-run account hosting many firms, which means migrating this firm's data under a data processing agreement, or (b) one deployment per firm in each firm's own account. Both work with the current design. The firm's IAM should give us a scoped deploy role, not root or personal credentials. |
| 10 | Repo visibility | Stays public (owner decision) | No client data, real invoices or secrets are ever committed. CI secret scanning is added in M2. |
| 11 | Local file storage (2026-12-12) | A folder behind the `Storage` interface (`STORAGE_DIR`), not MinIO | No extra container in development. The S3 backend implements the same interface in M6. The folder must be shared by the API and every worker. |
| 12 | Malware scanning (2026-12-12) | clamd client (INSTREAM over TCP) plus a ClamAV compose service behind `--profile scan`. `SCANNER=disabled` is allowed only outside production | Settings refuse `disabled` when `ENV=production`. While clamd is down, documents wait and retry with backoff for about 20 minutes, then fail with `SCANNER_UNAVAILABLE` and can be retried. |
| 13 | PDF library (2026-12-12) | **pypdfium2** (Apache-2.0/BSD) instead of PyMuPDF (AGPL-3.0) | The licence is still open (§12.2). AGPL would force it. Parsing runs in a child process (`python -I`, time and CPU limits, memory limit on Linux), so a hostile file can only fail its own document. |
| 14 | M3 delivery (2026-12-12) | Two PRs: v0.4.0 intake (upload, queue, worker, page preparation, upload UI), then extraction, cost tracking and the eval set | Smaller reviews. After part 1, documents stop at `queued` (ready for extraction). |
| 15 | Extraction (2026-12-12) | One `document.extract` job and **one model call per document**, not per page: the model needs the whole file to split it into invoices. Text when every page has a text layer, otherwise images (JPEG q90 of the 2000 px renders). Structured output with a strict JSON schema; every value is a string the checks type or reject. Default model `claude-opus-5-5`, effort `high`, server-side refusal fallback on. Model choice is made with the eval (`backend/evals/`), which the owner runs | Files over `EXTRACTION_MAX_PAGES` (50) fail with "split the file"; windowing long files is a follow-up. Runs and usage are committed before anything else, so spend is never lost. A failure after preparation retries extraction only |
| 16 | E-invoice QR (2026-12-12) | Decode with zxing-cpp (Apache-2.0) and cross-check. **The signature is not verified** until NIC's public key comes from an official source (SOURCES.md S5) | QR values fill empty fields (source shown) and flag disagreements; they never overwrite printed values |
| 17 | ClamAV image (2026-12-12) | `clamav/clamav-debian` (multi-arch) instead of `clamav/clamav` (amd64 only: fails on Apple silicon and Graviton) | Checked locally: clean and EICAR verdicts correct. clamd's defaults are StreamMaxLength 100 MB and **AlertExceedsMax off**, so content beyond its scan limits is reported clean. Production must set `AlertExceedsMax yes` (M6) |
| 18 | Scaling workers (2026-12-12) | `WORKER_KINDS` lets preparation (CPU) and extraction (network-bound) workers run and autoscale as separate deployments of the same image | Prerequisites for multi-machine scaling: S3 storage (M6), a queue-depth metric, and a global cap on concurrent model calls to stay inside API rate limits |
| 19 | Identity changes (2026-12-12, owner) | Login names unique **per firm** (sign-in asks for a firm code); several logins may share an email. 2FA method per firm: authenticator app, SMS OTP, or either; 2FA stays mandatory for Admin and Reviewer. SMS through AWS SNS behind a provider seam. A platform super-admin page manages each CA firm's logins and phones. Clients and other business records carry `created_by` | SMS in India needs TRAI DLT registration (entity and template ids). **The SNS sender is not built yet**: AWS's SMS pages could not be read to confirm the India message-attribute names, and we do not guess them. Until it is, `SMS_PROVIDER=disabled` and firms cannot choose SMS. SMS OTP is weaker than an app (SIM swap); the firm chooses. Platform super-admins act in a firm by binding that firm's tenant, so RLS still confines every query; their only cross-firm reads are two SECURITY DEFINER functions (list and create firms) |
| 20 | Review hardening (2026-12-12, v0.4.4) | A whole-codebase review led to these fixes. **Leases** are renewed by a heartbeat while a job runs, and each model call has a wall-clock deadline. **Retries** cover transient errors only, and errors are stored and logged by type, with the engine's `hide_parameters` on. **Downloads** are limited to scanned-clean originals. **Sign-in** locks the user row, so parallel guesses all count and TOTP replay is blocked. SMS-only firms cannot leave a 2FA login without a phone. Demoting the last admin is serialised. A policy change signs out sessions that have no second factor. A forged QR total out of range is unusable. NUL in a reply makes it invalid, but the run is still recorded. A failed escalation keeps the first, flagged answer. A file with no invoices needs attention instead of showing as completed. Slow upload and prepare work no longer holds an idle transaction | Composition-vs-GSTR-1 is a question for the CA (questions 2.6), not a guessed rule |

### 12.2 Still open

- **CA questions** in `docs/questions-to-ca.md`. None of them block M1 or M2. Answers to the e-invoicing,
  QRMP and sample-document questions are needed before M3 and M5.
