# Handoff

## 🕒 Session Summary (2026-12-12)

- **Objective:** Build M2 "foundation" end to end. It covers:
  - Backend: auth, MFA, RBAC, tenancy with RLS, clients, GST registrations, return periods and audit.
  - The React SPA.
  - A local stack and CI.
  - Ship it as one PR.
- **Status:** ✅ Completed, awaiting merge. PR #5 is
  "v0.3.0 — M2 foundation: auth, MFA, RBAC, tenancy (RLS), clients, audit, SPA, CI" on branch `m2/foundation`,
  and CI passes on GitHub.
- **Milestones:**
  - M0, the architecture, is merged.
  - M1, the GSTN spec, is merged as PRs #3 and #4.
  - M2 is PR #5, open.

Standing rules are in [`CLAUDE.md`](CLAUDE.md): simple over clever, accuracy first, `Decimal` for money, and no
real data. The design is in [`docs/architecture/phase-1-architecture.md`](docs/architecture/phase-1-architecture.md).

## 🛠️ Technical Context

### What exists (M2)

**Backend (`backend/app/`)**
- One folder per module: `identity`, `clients`, `audit`, `gst`, `returns`, plus `core`.
- **Auth:**
  - argon2id passwords; lockout after 5 failures for 15 minutes.
  - Server-side sessions: a sha256-hashed token in the httpOnly cookie `gstin_sid`; 30-minute idle and 12-hour absolute limits.
  - CSRF: the `gstin_csrf` cookie must match the `X-CSRF-Token` header. An origin check runs on unsafe methods.
  - TOTP via pyotp (±1 step, replay-guarded by `mfa_last_step`). Secrets are Fernet-encrypted (`MFA_ENCRYPTION_KEY`).
  - Session stages: `full`, `change_password`, `mfa_setup`. MFA is required for admin and reviewer.
- **Tenancy:**
  - Every transaction sets `app.firm_id`, transaction-local, through a SQLAlchemy `after_begin` hook.
  - RLS applies to the non-owner role `gstin_app`. Migrations and the CLI use the owner role `gstin_owner`.
  - Composite FKs `(firm_id, id)`, because FK checks bypass RLS.
  - Pre-auth lookups use SECURITY DEFINER functions `auth_find_user` and `auth_find_session`.
  - A cross-firm id returns 404.
- **Optimistic locking:** a manual `version` column plus `SELECT … FOR UPDATE`. `version_id_col` would be bumped by logins.
- **Audit:** `audit_events` is append-only (the app role has INSERT and SELECT only). Each event is written in the same transaction as the change.
- **Error envelope:** `{"error": {code, message, details, request_id}}`.
- **Bootstrap:** `python -m app.cli create-firm …`.

**Frontend (`frontend/src/`)**
- Vite 8, React 19, TypeScript **5.9**, Tailwind v4, TanStack Query and React Router 8 (declarative).
- TypeScript is held at 5.9 because openapi-typescript needs the TS 5 JS API.
- API types live in `api/openapi.json` and `api/schema.d.ts`, generated from the backend. CI fails if they drift.
- `lib/session.ts` holds `useMe`, `can`, `useLogout` and `handleSignedOut`.
- `AuthGate.tsx` shows the login page, the setup page or the app.
- `main.tsx` treats a 401 as session end **only when signed in**: the `me` query has data. This avoids two loops: the `me` query re-triggering itself, and a failed login unmounting the login page.

**Infra and CI**
- `docker-compose.yml` runs Postgres 18 only; the API and web app run natively.
- `backend/.env.example`.
- `.github/workflows/ci.yml`:
  - backend: ruff, plus pytest on a Postgres 18 service
  - frontend: API-type drift check, typecheck, oxlint, build

### Key decisions this session (and why)
- **Compose runs only Postgres.** It is simpler and reloads faster. The API and web app need no container in dev.
- **No component library** (shadcn was dropped) and React Router instead of TanStack Router. About a dozen screens don't justify more.
- **`alembic.ini` sets `prepend_sys_path = .` and `path_separator = os`.** Without the first, the `alembic` CLI can't import `app`; the second silences a deprecation warning.
- **Alembic and the CLI read only `os.environ`.** Run them with `uv run --env-file .env …`.

### How to run and test
- Commands are in the README under Local development and Testing.
- Integration tests need a **disposable** Postgres 18 and `TEST_PG_ADMIN_URL` (a superuser URL). They create and drop `gstin_test` and their own roles.
- Results:
  - Last local run: 45 passed, also with `-W error::DeprecationWarning`.
  - CI: green.
  - A one-off Playwright run of the full UI flow passed; it is not committed.

### Watch out for
- **`docker-compose.yml` has never been run:** Docker wasn't running on the dev machine.
- **The version is kept in four places:** `VERSION`, `backend/pyproject.toml`, `frontend/package.json` and the `version=` in `backend/app/main.py`. Bump them together. The patch number caps at 30, then the minor version rolls over.
- **gh:** always run `GH_TOKEN=$(env -u GH_TOKEN gh auth token --user siritech-vkm) gh …`. Never switch the global account.
  - Commit author: `siritech-vkm <365095896+siritech-vkm@users.noreply.github.com>`.
  - Commit messages end with the Co-Authored-By trailer; PR bodies end with the Claude Code line.

## 📋 To-Do List (Next Session)

- [ ] When PR #5 merges, delete the local `m2/foundation` branch; the remote branch is deleted automatically.
- [ ] **M3: upload, job queue, extraction.** Branch from `main`, bump to `0.4.0`.
  - [ ] Decide local file storage. Recommended: a local folder behind the same storage interface as S3, instead of MinIO.
  - [ ] Postgres job queue using `SELECT … FOR UPDATE SKIP LOCKED`, plus a worker process.
  - [ ] Upload endpoint:
    - check file type by content, not extension
    - size and zip-bomb limits
    - a malware-scan seam
    - files are never executed
  - [ ] Extraction provider seam (`fake` and `anthropic`) in the order QR, then text LLM, then vision LLM.
    - Extraction runs are immutable; corrections go in a field-level log.
    - Unknown values stay `None`; never invent one.
  - [ ] Cost tracking and a synthetic eval set.
- [ ] Later milestones:
  - M4: classification, validation rules, review UI, maker-checker, Playwright e2e.
  - M5: GSTR-1 V3.2.4 adapter. Open decision: report the invoice's tax amounts or computed ones.
  - M6: infra.
- [ ] Deferred:
  - [ ] Run the official offline tool in a Docker sandbox to generate golden files. Wait for the user to ask; Docker must be running.
  - [ ] Breached-password check.
  - [ ] Choose a license.
  - [ ] GSTN API-portal schema, which wasn't obtained because of a bot challenge.
- [ ] Edge cases to test next:
  - [ ] session expiry while a modal is open (the 401 should go to sign-in)
  - [ ] a version conflict (409) on concurrent client edits, as shown in the UI
  - [ ] the last-admin demotion guard, as shown in the UI
- [ ] Open questions for the CA firm are in `docs/questions-to-ca.md`; e-invoice policy and QRMP status are still unknown.
