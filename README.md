# gstin-docai

**GSTR-1 preparation for CA firms.** Upload a client's sales invoices (PDFs, scans, photos) in bulk. The system
extracts them, classifies each invoice into the right GSTR-1 section and checks it against deterministic GST
rules. Staff review the exceptions beside the original document, and a second person approves the return.
The output is JSON and Excel ready for the GST offline tool.

> **Status: M1 — GSTN schema research.** The architecture is approved. No application code exists yet, so the
> setup steps under [Local development](#local-development) describe the **planned** setup and are marked as
> such. See the [roadmap](#roadmap).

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
| Frontend | Vite + React + TypeScript, Tailwind, shadcn/ui, TanStack Query/Router | A static SPA: no second server runtime. The API client is generated from OpenAPI |
| Backend | Python 3.13, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic | Typed schemas end to end, and a mature migration tool |
| Database | PostgreSQL 16 | Data, queue, sessions, audit and RLS in one place |
| Documents | PyMuPDF, a QR decoder, ClamAV | Text layer and rendering, signed e-invoice QR, malware scan |
| AI | Anthropic Claude (configurable tiers), provider abstraction | Text and vision structured extraction |
| Reports | openpyxl | Excel workbooks and the offline-tool template |
| Infra | Docker Compose on EC2, RDS, S3, Secrets Manager, CloudWatch, Terraform | Minimal footprint in AWS ap-south-1 (Mumbai), in the firm's own account |
| Tests | pytest, testcontainers, Playwright | Unit, golden-file, integration, tenancy and end-to-end tests |

---

## Repository layout

```
gstin-docai/
├── VERSION                     # current version; bumped in every PR
├── docs/
│   ├── architecture/           # design docs and ADRs                ← exists
│   ├── images/                 # diagrams used in this README        ← exists
│   ├── questions-to-ca.md      # open questions for the CA firm      ← exists
│   ├── gstn/                   # official schema notes and sources   (M1)
│   └── runbooks/               # deploy, backup/restore, incidents   (M6)
├── backend/                    # FastAPI app + worker                (M2)
│   ├── alembic/                # migrations, including RLS policies
│   ├── app/modules/            # identity, clients, documents, extraction, gst,
│   │                           # review, returns, reports, audit
│   └── tests/
├── frontend/                   # React SPA                           (M2)
├── e2e/                        # Playwright                          (M4)
├── infra/                      # Terraform                           (M6)
└── docker-compose.yml          # local stack                         (M2)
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

> **Planned. Lands in M2 and has not been verified yet.** This section will be updated with the exact,
> tested commands when the code exists.

**Prerequisites**

| Tool | Version | Used for |
|---|---|---|
| Docker Desktop (or Docker Engine + Compose v2) | latest stable | Postgres, MinIO (local S3), ClamAV, api, worker |
| Python | 3.13 | backend, managed with [`uv`](https://docs.astral.sh/uv/) |
| Node.js | 24 LTS | frontend, with `pnpm` |
| An Anthropic API key | — | real extraction. Without one, the deterministic `fake` provider is used |

**Steps (planned)**

```bash
cp .env.example .env              # fill in values; .env is git-ignored
docker compose up -d              # postgres, minio, clamav, api, worker, web
docker compose exec api alembic upgrade head
docker compose exec api python -m app.cli create-firm --name "Demo Firm"
docker compose exec api python -m app.cli create-user --firm demo-firm --role admin --email admin@example.test
```

| Service | URL |
|---|---|
| Web app | http://localhost:5173 |
| API + OpenAPI docs | http://localhost:8000/docs |
| MinIO console | http://localhost:9001 |

### Configuration

All configuration comes from environment variables. In production they come from AWS Secrets Manager.
Nothing secret is committed. `.env.example` will list names only.

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection for the app role (non-owner, RLS enforced) |
| `DATABASE_MIGRATION_URL` | Owner role, used only by Alembic |
| `S3_BUCKET`, `S3_ENDPOINT_URL`, `AWS_REGION` | Document storage (`S3_ENDPOINT_URL` points at MinIO locally) |
| `SESSION_SECRET` | Signs session and CSRF tokens |
| `EXTRACTION_PROVIDER` | `anthropic` \| `bedrock` \| `fake` |
| `ANTHROPIC_API_KEY` | Needed when the provider is `anthropic` |
| `EXTRACTION_MODEL_TEXT`, `EXTRACTION_MODEL_VISION`, `EXTRACTION_MODEL_ESCALATION` | Model per tier. Configuration, not code |
| `CLAMAV_HOST` | Malware scanner |
| `MAX_UPLOAD_MB`, `MAX_BATCH_MB` | Upload limits (defaults 25 / 500) |

### Deployment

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

- Passwords hashed with argon2id. **TOTP is mandatory for Admin and Reviewer.** Sessions are server-side and
  revoked immediately on logout or deactivation.
- Four roles: **Firm Admin, Preparer, Reviewer, Auditor (read-only)**, enforced on the backend.
- Uploads: file type checked by content, size and zip-bomb limits, ClamAV, processing isolated in workers.
- TLS everywhere. RDS and S3 are encrypted with KMS. Documents are served only through authorised API calls.
- Logs carry ids only: no invoice values, GSTINs or names.
- Invoice text is treated as data, never as instructions. Extraction calls are schema-only with no tools.

Report vulnerabilities privately to the maintainers. Do not open public issues for security problems.

## Testing

Planned coverage:

- unit tests for every GST rule and the GSTIN checksum
- golden-file tests for GSTR-1 JSON
- integration tests against real Postgres and MinIO
- an automated **cross-tenant test generated from the route list**
- upload attack cases (spoofed types, zip bombs, path traversal, the EICAR test file)
- an extraction accuracy eval set
- Playwright end-to-end tests

One step is manual by nature: importing the output into the GSTN offline tool. It is recorded per schema
version, not skipped.

## Roadmap

| Milestone | Scope | Status |
|---|---|---|
| M0 | Architecture and decisions | ✅ done |
| **M1** | **GSTN spike:** official schema, compiler on synthetic fixtures, offline-tool import | 🔄 in progress |
| M2 | Foundation: auth, RBAC, tenancy plus RLS, clients, registrations, periods, audit, SPA shell, CI | ⏳ |
| M3 | Upload, queue, extraction, cost tracking, eval set | ⏳ |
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
