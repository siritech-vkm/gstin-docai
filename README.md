# gstin-docai

**GSTR-1 preparation for CA firms.** Upload a client's sales invoices (PDFs, scans, photos) in bulk. The system
extracts them, classifies each invoice into the right GSTR-1 section and checks it against deterministic GST
rules. Staff review the exceptions beside the original document, and a second person approves the return.
The output is JSON and Excel ready for the GST offline tool.

> **Status: M3 done (v0.4.3).** Sign-in by firm code and login name with 2FA, users and roles, a platform
> super-admin, clients, GST registrations, return periods, the audit log, document upload, AI extraction
> with deterministic checks, and a firm dashboard work end to end. Classification, validation and review
> (M4) come next. See the [roadmap](#roadmap).

---

## Contents

- [What it does](#what-it-does) · [What it deliberately does not do](#what-it-deliberately-does-not-do)
- [Workflow](#workflow)
- [Architecture](#architecture) · [Extraction pipeline](#extraction-pipeline) · [Data model and tenancy](#data-model-and-tenancy)
- [Tech stack](#tech-stack)
- [Repository layout](#repository-layout)
- [Getting started](#getting-started) · [Local development](#local-development) · [Configuration](#configuration) · [Deployment](#deployment) · [GST offline tool setup](#gst-offline-tool-setup)
- [Security](#security) · [Testing](#testing) · [Roadmap](#roadmap) · [Contributing](#contributing)

---

## What it does

- **Client hierarchy:** firm → clients → GST registrations → return periods → upload batches → documents → invoices.
- **Bulk upload** of PDF, JPG, PNG and ZIP files, with progress, checksum duplicate detection and malware scanning.
  Processing runs in the background, so the UI never blocks.
- **Layered extraction:**
  1. Decode the e-invoice QR code, which is exact.
  2. Digital PDFs go to a cheap text-only LLM call.
  3. Scans and photos go to a vision LLM call.

  Missing values stay `null` and are never guessed.
- **Deterministic GST engine:** GSTIN checksum, tax arithmetic, IGST vs CGST/SGST, place of supply, rate slabs,
  note references, duplicates and document series. Results are hard errors, warnings or recommendations, and
  rules never alter data.
- **Review:** the original document sits beside editable fields. Every change is logged per field. Clean
  invoices can be bulk-verified.
- **Maker-checker:** a Reviewer who is not the preparer approves the return. Any later edit voids the approval.
- **Output:** GSTR-1 JSON validated against the official schema version, the offline-tool Excel template,
  review and exception workbooks, and a history of every generated file.
- **Audit trail:** upload, extraction, correction, approval, generation and download events go to an
  append-only log.

## What it deliberately does not do

- **No GST portal login, credential storage, scraping or automatic filing.** The JSON is uploaded manually
  through the GSTN offline tool.
- No AI decides tax outcomes. The LLM only reads documents, and validation is code.
- No real client data is ever committed to this repository. All fixtures are synthetic.

---

## Workflow

![GSTR-1 workflow](docs/images/workflow.svg)

## Architecture

A **modular monolith**: one Python codebase with two process types (API and worker), one Postgres database,
and one private S3 bucket. The job queue lives in Postgres (`SELECT … FOR UPDATE SKIP LOCKED`), so a document
and its processing job commit in the same transaction. No message broker is needed at this volume of about
2,000 documents a month.

![System architecture](docs/images/architecture.svg)

| Component | Responsibility |
|---|---|
| **Caddy** | TLS termination. Serves the static SPA and proxies `/api` to FastAPI (same origin, so no CORS) |
| **API (FastAPI)** | Auth, RBAC, tenancy context, CRUD, upload intake, review, approvals, GSTR-1 compiler, reports |
| **Worker** | Malware scan, page rendering, QR decode, LLM extraction, classification, validation. Scale it by running more containers |
| **Postgres (RDS)** | System of record, job queue, sessions, append-only audit log, row-level security |
| **S3** | Originals, rendered pages and generated outputs. Private, KMS-encrypted, never served by public URL |
| **LLM provider** | Behind an `ExtractionProvider` interface: Claude API by default, Bedrock as a drop-in |

Full design: **[docs/architecture/phase-1-architecture.md](docs/architecture/phase-1-architecture.md)**.
It covers the database schema, API contract, GSTN strategy, security, testing, milestones and cost estimate.

## Extraction pipeline

![Extraction pipeline](docs/images/extraction-pipeline.svg)

Per document: decode any signed e-invoice QR code, then one model call with the page text (every page has
a text layer) or the page images. The reply must match a strict JSON schema. Values are typed (Decimal,
date) only when they match an exact format; anything else stays empty with a review flag. Totals are
checked against the lines and the taxes, and QR values against the printed ones. A mismatch is flagged,
never corrected. A stronger model can be configured to retry once when the schema or arithmetic fails.

Model confidence only orders the review queue and is never treated as proof. Every extraction attempt is
stored immutably, including the raw output, model, prompt and schema version, tokens and cost. That way the
original extracted values can always be compared with the human-corrected ones.

## Data model and tenancy

![Data hierarchy](docs/images/data-hierarchy.svg)

The first deployment serves one firm, but the system is multi-tenant from the first line of code. Tenant
isolation is enforced in three layers:

1. Session-derived tenant context. No endpoint accepts a `firm_id`.
2. A tenant-scoped repository layer.
3. **Postgres row-level security** as the last wall. The app's database role cannot bypass it.

Cross-tenant ids return 404, and storage keys are prefixed `firms/{firm_id}/`.

---

## Tech stack

| Layer | Choice | Why |
|---|---|---|
| Frontend | Vite + React + TypeScript, Tailwind, TanStack Query, React Router | A static SPA: no second server runtime. API types are generated from OpenAPI |
| Backend | Python 3.13, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic | Typed schemas end to end, and a mature migration tool |
| Database | PostgreSQL 18 | Data, queue, sessions, audit and RLS in one place |
| Documents | PyMuPDF, a QR decoder, ClamAV | Text layer and rendering, signed e-invoice QR, malware scan |
| AI | Anthropic Claude (configurable tiers), provider abstraction | Text and vision structured extraction |
| Reports | openpyxl | Excel workbooks and the offline-tool template |
| Infra | Docker Compose on EC2, RDS, S3, Secrets Manager, CloudWatch, Terraform | Minimal footprint in AWS ap-south-1 (Mumbai), in the firm's own account |
| Tests | pytest against a real Postgres, Playwright (M4) | Unit, golden-file, integration, tenancy and end-to-end tests |

---

## Repository layout

```
gstin-docai/
├── VERSION                     # current version; bumped in every PR
├── docs/
│   ├── architecture/           # design docs and ADRs                ← exists
│   ├── images/                 # diagrams used in this README        ← exists
│   ├── questions-to-ca.md      # open questions for the CA firm      ← exists
│   ├── gstn/                   # official schema notes and sources   ← exists
│   └── runbooks/               # deploy, backup/restore, incidents   (M6)
├── backend/                    # FastAPI app                         ← exists
│   ├── alembic/                # migrations, including RLS policies
│   ├── app/                    # one folder per module: identity, clients, audit, gst,
│   │                           # documents, jobs, returns (extraction, review, reports later)
│   │                           # worker.py is the background worker entrypoint
│   └── tests/                  # unit/ and integration/ (real Postgres)
├── frontend/                   # React SPA                           ← exists
├── e2e/                        # Playwright                          (M4)
├── infra/local/                # Postgres init for docker compose    ← exists
├── infra/                      # Terraform                           (M6)
├── .github/workflows/ci.yml    # lint, tests, type-check, build      ← exists
└── docker-compose.yml          # local Postgres (+ ClamAV with --profile scan) ← exists
```

---

## Getting started

### Right now

```bash
git clone https://github.com/siritech-vkm/gstin-docai.git
cd gstin-docai
```

Read [the architecture](docs/architecture/phase-1-architecture.md) and the
[open questions for the CA firm](docs/questions-to-ca.md).

### Local development

Postgres runs in Docker. The API and the web app run natively, which keeps reloads fast.

**Prerequisites**

| Tool | Version | Used for |
|---|---|---|
| Docker Desktop (or Docker Engine + Compose v2) | latest stable | Postgres 18, and ClamAV if you scan locally |
| [`uv`](https://docs.astral.sh/uv/) | latest | Python 3.13 and the backend's dependencies |
| Node.js + `pnpm` | Node 24+, pnpm 10 | frontend |

**First run**

```bash
docker compose up -d --wait                  # Postgres with the gstin_owner and gstin_app roles

cd backend
uv sync
cp .env.example .env                         # then set MFA_ENCRYPTION_KEY (the file says how)
uv run --env-file .env alembic upgrade head  # runs as the owner role
uv run --env-file .env python -m app.cli create-firm \
  --name "Demo CA Firm" --slug demo --admin-login admin --admin-email admin@example.com --admin-name "Demo Admin"
# optional: a platform super-admin, who signs in with firm code "platform" and manages every firm
uv run --env-file .env python -m app.cli create-platform-admin --login ops --email ops@example.com --name "Ops"
                                             # prompts for the admin's initial password
uv run --env-file .env uvicorn app.main:app --reload --port 8000

# in a second terminal: the background worker (malware scan and page preparation)
cd backend
uv run --env-file .env python -m app.worker

# in a third terminal
cd frontend
pnpm install
pnpm dev                                     # http://localhost:5173, proxies /api to :8000
```

Uploaded files are stored under `STORAGE_DIR` (`backend/.local-storage` in `.env.example`). The local
`.env` sets `SCANNER=disabled`, so uploads are not malware-scanned. To scan locally, start ClamAV and switch
the scanner on:

```bash
docker compose --profile scan up -d --wait   # ClamAV; the first start downloads signatures (a few minutes)
# then set SCANNER=clamd in backend/.env and restart the worker
```

Sign in with firm code `demo`, login `admin`. You will be asked to choose a new password and then to enrol
an authenticator app, because 2FA is mandatory for admins and reviewers.

| Service | URL |
|---|---|
| Web app | http://localhost:5173 |
| API docs (OpenAPI) | http://localhost:8000/api/v1/docs |

**After changing an API route or schema**, regenerate the frontend's types. CI fails if they are stale.

```bash
cd backend && uv run python -m scripts.export_openapi ../frontend/src/api/openapi.json
cd ../frontend && pnpm gen:api
```

### Configuration

All configuration comes from environment variables. In production they come from AWS Secrets Manager.
Nothing secret is committed; [`backend/.env.example`](backend/.env.example) holds local placeholders only.

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection for the app role (non-owner, RLS enforced). Required |
| `DATABASE_MIGRATION_URL` | Owner role, used only by Alembic and the bootstrap CLI |
| `MFA_ENCRYPTION_KEY` | Fernet key that encrypts TOTP secrets at rest. Required |
| `ENV` | `local` \| `test` \| `production` (default `production`) |
| `COOKIE_SECURE` | Default `true`. Set `false` only for local http |
| `SESSION_IDLE_MINUTES`, `SESSION_ABSOLUTE_HOURS` | Session limits (defaults 30 min / 12 h) |
| `LOGIN_MAX_FAILURES`, `LOGIN_LOCKOUT_MINUTES` | Lockout policy (defaults 5 / 15 min) |
| `BOOTSTRAP_ADMIN_PASSWORD` | Optional, for `app.cli create-firm` and `create-platform-admin` in scripts. Otherwise it prompts |
| `SMS_PROVIDER` | `disabled` (default: firms cannot choose SMS) or `fake` (tests; refused in production). The AWS SNS sender is pending, see architecture decision 19 |
| `SMS_OTP_TEMPLATE` | SMS text, must contain `{code}`. In India it must match the DLT-registered template exactly |
| `OTP_TTL_SECONDS`, `OTP_RESEND_SECONDS`, `OTP_MAX_PER_HOUR`, `OTP_MAX_ATTEMPTS` | SMS code limits (defaults 300 s, 60 s, 5, 5) |
| `STORAGE_DIR` | Folder for originals and page images, shared by the API and every worker. Required in production |
| `SCANNER` | `clamd` (default) or `disabled`. `disabled` is refused when `ENV=production` |
| `CLAMD_HOST`, `CLAMD_PORT`, `CLAMD_TIMEOUT_SECONDS` | clamd address (defaults `127.0.0.1`, `3310`, 60 s). clamd's `StreamMaxLength` must be at least the file limit |
| `UPLOAD_MAX_FILE_MB`, `UPLOAD_MAX_BATCH_MB` | Upload limits (defaults 25 MB per file, 500 MB per batch) |
| `ZIP_MAX_ENTRIES`, `ZIP_MAX_UNCOMPRESSED_MB`, `ZIP_MAX_RATIO` | ZIP limits (defaults 500 files, 500 MB, ratio 100) |
| `MAX_PAGES_PER_DOCUMENT`, `RENDER_LONG_EDGE_PX`, `RENDER_TIMEOUT_SECONDS` | Page preparation (defaults 100 pages, 2000 px, 120 s) |
| `JOB_LEASE_SECONDS`, `WORKER_POLL_SECONDS` | Job queue lease and idle poll interval (defaults 600 s, 1 s) |
| `WORKER_KINDS` | Comma-separated job kinds one worker runs (default: all). Lets extraction workers (`document.extract`) scale separately from preparation workers (`document.prepare`) |
| `EXTRACTION_PROVIDER` | `anthropic` (default) or `fake` (no network, blank answers; refused in production) |
| `ANTHROPIC_API_KEY` | Optional. Without it the SDK uses `ANTHROPIC_API_KEY` from the process environment or an `ant auth login` profile |
| `EXTRACTION_MODEL`, `EXTRACTION_ESCALATION_MODEL`, `EXTRACTION_EFFORT` | Model id (default `claude-opus-5-5`), an optional stronger model tried once when the reply fails the schema or arithmetic checks, and effort (default `high`). Pick models with the eval, not by price |
| `EXTRACTION_STALL_SECONDS`, `EXTRACTION_CALL_DEADLINE_SECONDS` | Longest silence while a reply streams (300 s) and longest single model call (1200 s). The worker renews the job lease meanwhile |
| `EXTRACTION_MAX_PAGES`, `EXTRACTION_MAX_OUTPUT_TOKENS`, `EXTRACTION_MIN_TEXT_CHARS` | Pages read per file (default 50; larger files fail with "split the file"), output token cap (64,000), text-layer threshold per page (20 characters) |

S3 storage comes with the infrastructure in M6.

### Deployment

The footer shows the build number `<version>+<git commit>`. `pnpm build` takes the commit from git, or
from `BUILD_SHA` when building without a `.git` folder (Docker); without either it shows `dev`.

> **Planned for M6.**

- Runs in **the CA firm's own AWS account**, region `ap-south-1`. We deploy through a scoped IAM role, never
  root or personal credentials.
- `infra/` Terraform provisions the VPC, an EC2 instance (Docker Compose), RDS Postgres (encrypted, 14-day
  point-in-time recovery), a private S3 bucket (versioned, SSE-KMS, public access blocked), Secrets Manager
  and CloudWatch alarms.
- Nothing is account-specific, so the same modules can later deploy one instance per firm or a shared
  multi-firm SaaS.
- Estimated running cost is about **$85–150 a month** including LLM usage. See §11 of the architecture doc.
- Backup and restore runbook, with a quarterly restore drill: `docs/runbooks/` (M6).

### GST offline tool setup

This is for the firm employee who checks our generated files.

1. On a **Windows** PC with Microsoft Excel, download the **Returns Offline Tool** from
   [gst.gov.in → Downloads → Offline Tools](https://www.gst.gov.in/download/returns). Uninstall any older
   version first.
2. Install it and open **GSTR-1**.
3. Load a JSON file exported from gstin-docai with the tool's JSON open/import option (we'll confirm the exact
   menu path in M1), and check it loads with no errors.
4. Report the tool version and any errors back. They are recorded in `docs/gstn/` against the schema version.

The exact tool version we target is confirmed in M1 from the official portal.

---

## Security

- Sign-in is firm code + login name + password. Login names are unique within a firm; several logins may
  share an email. Passwords hashed with argon2id. Sessions are server-side and revoked immediately on
  logout, deactivation, role change or phone change.
- **2FA is mandatory for Admin, Reviewer and Super-admin.** Each firm chooses the method (authenticator
  app, SMS code, or either) and whether Preparers and Auditors must use it. SMS codes are hashed, expire in
  5 minutes, allow 5 guesses, at most one a minute and five an hour, and wrong codes count toward lockout.
- Four firm roles: **Firm Admin, Preparer, Reviewer, Auditor (read-only)**, enforced on the backend. A
  **platform super-admin** (operator firm, created only by the CLI) manages firms, their logins, phones and
  2FA policy, but sees no client data. Its changes are logged in the target firm's audit log.
- Uploads: file type checked by content, size and zip-bomb limits, ClamAV, processing isolated in workers.
- TLS everywhere. RDS and S3 are encrypted with KMS. Documents are served only through authorised API calls.
- Logs carry ids only: no invoice values, GSTINs or names.
- Invoice text is treated as data, never as instructions. Extraction calls are schema-only with no tools.

Report vulnerabilities privately to the maintainers. Do not open public issues for security problems.

## Testing

```bash
cd backend
uv run pytest            # unit + integration
uv run ruff check && uv run ruff format --check
cd ../frontend
pnpm typecheck && pnpm lint && pnpm build
```

Integration tests need a **disposable** Postgres 18 and a superuser URL in `TEST_PG_ADMIN_URL`. They create
and drop their own `gstin_test` database and roles, so never point them at a real database. CI does the same
against a Postgres service container.

What is covered today:

- GSTIN, UIN, TDS and NRTP check digits, pinned against the official algorithm
- identity: same login in two firms, shared emails, firm 2FA policy, SMS codes (flow, expiry, single use,
  rate limits, hashing), SMS-only without a phone, super-admin limits, created_by, and the 0004 backfill
  with a downgrade/upgrade round trip
- auth: lockout, MFA, replay protection, session idle and absolute expiry, CSRF and origin checks, roles
- clients, registrations and periods, including the PAN-to-GSTIN and QRMP rules; client search by name,
  PAN or GSTIN with LIKE wildcards in the search text taken literally
- the dashboard's per-period progress and its tenant isolation
- **tenancy**: a sweep generated from the OpenAPI route list that calls every id route as another firm and
  requires a 404, plus direct RLS, composite-FK and append-only-audit checks
- migrations match the models
- **uploads**: type spoofing, path traversal in names and ZIP entries, ZIP bombs (ratio, entry count,
  lying size headers), nested and encrypted ZIPs, oversize files and batches (including chunked bodies
  without a length), idempotent re-upload, concurrent identical uploads, duplicates across batches
- **processing**: encrypted, damaged and oversized PDFs, truncated and mismatched images, decompression
  bombs, EXIF rotation, render timeouts and crashes, tampered storage, malware verdicts, scanner outages
  with backoff and retry
- **job queue**: SKIP LOCKED with concurrent claimers, lease expiry and takeover, lease renewal while a long
  job runs, give-up after repeated crashes, only transient errors retried (a bug or bad data fails at once,
  stored by type only), stale jobs, RLS for the worker, and a real `python -m app.worker` process including
  SIGTERM
- **downloads**: only originals that passed the malware scan; never flagged files, unscanned files or ZIP
  containers
- the clamd INSTREAM protocol against a fake clamd. A real ClamAV (`clamav/clamav-debian`) was checked
  locally: clean files pass, the EICAR test file is flagged
- **extraction**: strict schema parsing, value typing that never repairs (Indian digit grouping, dd/mm
  dates, out-of-range numbers all become empty plus a flag), arithmetic flags, e-invoice QR decoding and
  cross-checks, text-or-images choice, escalation, refusals, outages with backoff, stale jobs, immutable
  runs and usage, exact Decimal cost, and the Anthropic request shape and error mapping with a stubbed client

### Extraction eval

`backend/evals/` generates synthetic invoices with known answers (digital PDFs, noisy scans, phone-style
photos, two invoices in one file, e-invoices with a QR code, credit notes) and reports field-level
precision and recall, plus cost per document, for each model:

```bash
cd backend
uv run python -m evals.run --provider fake --per-kind 1          # free: checks the harness
ant auth login   # or set ANTHROPIC_API_KEY
uv run python -m evals.run --models claude-haiku-5-5,claude-sonnet-5-5,claude-opus-5-5 --per-kind 10 --yes-spend
```

Paid runs need `--yes-spend`. Synthetic invoices show relative accuracy between models; real accuracy
needs the CA firm's sample invoices.

Planned: golden-file tests for GSTR-1 JSON and Playwright end-to-end tests. One step is manual by nature: importing the output into the GSTN offline tool.
It is recorded per schema version, not skipped.

## Roadmap

| Milestone | Scope | Status |
|---|---|---|
| M0 | Architecture and decisions | ✅ done |
| M1 | GSTN spike: official schema and JSON spec (offline-tool import check deferred) | ✅ done |
| M2 | Foundation: auth, RBAC, tenancy plus RLS, clients, registrations, periods, audit, SPA, CI | ✅ done |
| M3 | **Part 1 (v0.4.0):** upload, ZIP intake, dedupe, malware scan, job queue, worker, page preparation, upload UI. **Part 2 (v0.4.1):** extraction (QR, text or images, Claude structured output, deterministic checks), cost tracking, eval harness | ✅ done |
| Identity (v0.4.3) | Login names per firm, firm 2FA policy, SMS codes (sender pending), platform super-admin, created_by on records | ✅ done (SNS sender pending) |
| UI (v0.4.2) | Firm dashboard (completed, in flight, needing attention per return period), client search by name, trade name, PAN or GSTIN, light and dark themes, build number in the footer | ✅ done |
| M4 | Classification, validation engine, review UI, maker-checker | ⏳ |
| M5 | GSTR-1 output from approved data, reports | ⏳ |
| M6 | Production infrastructure, backups, monitoring, UAT and a parallel filing run | ⏳ |

v1 GSTR-1 scope: B2B, B2CL, B2CS, CDNR, CDNUR, EXP, NIL/Exempt/Non-GST, HSN summary and Documents issued.
Deferred: amendments, advances, e-commerce tables 14/15 and GSTR-1A.

## Contributing

- Branch from `main`. PR titles carry the version, for example `v0.1.2 — …`. Bump [`VERSION`](VERSION) in the
  PR. The patch number caps at 30, then the minor version rolls over.
- Merged branches are deleted automatically.
- **Never commit real invoices, GSTINs, client names, secrets or `.env` files.**

## License

No license has been granted yet. All rights reserved.
