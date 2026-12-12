# Handoff

## 🕒 Session Summary (2026-12-12, second session)

- **Objective:** M3 part 1 (v0.4.0): upload intake, job queue, worker, malware-scan seam, page preparation, and
  the upload UI.
- **Status:** ✅ Implemented and tested locally; PR #6 is open as "v0.4.0 — M3 part 1: …" on branch
  `m3/upload-extraction`, with green CI. Not merged.
- **Milestones:** M0, M1 and M2 (PR #5) are merged. M3 part 1 is in review. M3 part 2 (extraction) is next.

Standing rules are in [`CLAUDE.md`](CLAUDE.md). The design is in
[`docs/architecture/phase-1-architecture.md`](docs/architecture/phase-1-architecture.md); decisions 11–14 in §12.1
record this session's choices.

## 🛠️ Technical Context

### Decisions made with the owner (2026-12-12)
- **Storage:** a local folder behind a `Storage` interface (`STORAGE_DIR`), not MinIO. S3 comes in M6.
- **Malware:** a clamd INSTREAM client plus a ClamAV compose service behind `--profile scan`.
  `SCANNER=disabled` is refused in production.
- **Two PRs for M3.** This one ends with documents at `queued`, meaning ready for extraction.
- **Frontend in M3:** an upload screen and batch/document status on a period page.

### Decision made by me, flagged for review
- **pypdfium2 instead of PyMuPDF.** PyMuPDF is AGPL, and the licence is still open. Decision 13 in the doc.

### What exists now
- **`backend/app/documents/`**
  - `intake.py`: pure checks. Magic-byte sniffing, filename cleaning, a spool that hashes, and ZIP expansion
    with limits on entries, total size, per-entry ratio and per-entry size. Sizes are measured as data is
    read, never taken from headers. Nested or encrypted ZIPs are refused.
  - `storage.py`: `LocalStorage`, with atomic writes and keys validated by regex as
    `firms/{firm}/documents/{doc}/…`.
  - `scanner.py`: `ClamdScanner` and `DisabledScanner`.
  - `render.py`: a standalone script run as `python -I` in a child process. It contains no `app` imports.
  - `pipeline.py`: the `document.prepare` job and `run_render`. The job handles timeout and crash results,
    does a sha256 integrity check, and does its slow work without row locks. It then re-checks
    `status` and `version` before writing.
  - `service.py`: upload, idempotent per (batch, sha256).
    - Duplicates are detected per registration under an advisory lock, and are warned and linked, not rejected.
    - Stored objects are cleaned up on failure.
    - Retry, and "process anyway" for duplicates.
  - `router.py`
- **`backend/app/jobs/`**: the queue.
  - The `jobs_claim` SECURITY DEFINER function uses SKIP LOCKED and a lease. It is the only cross-firm query and returns ids only.
  - Finishing a job checks `locked_by`.
  - Backoff is 10 s doubling, capped at 10 minutes.
- **`backend/app/worker.py`**: `python -m app.worker`, one job at a time; SIGTERM is graceful. Any exception is
  retried up to `max_attempts` (8 for prepare, about 20 minutes), then `give_up` marks the document failed.
- **`backend/app/core/limits.py`**: ASGI body-size limit. 1 MB for JSON; file limit + 1 MB for the upload
  route. It counts chunked bodies as they stream.
- **Migration `0002`**: `upload_batches`, `documents` and `jobs`, with RLS, composite foreign keys, and no
  DELETE grant for the app role.
- **Frontend**
  - `pages/periods/`: `PeriodPage`, `Uploader` (one batch per drop, 3 uploads in parallel) and `Batches`
    (polls while anything is "Checking"; page preview modal, download, retry).
  - Period chips on the client page now link to the period page.

### Tests
- **Results:** 159 backend tests pass, also with `-W error::DeprecationWarning`; ruff is clean; the frontend
  typecheck, lint and build pass; the API types are in sync.
- **What they cover:**
  - unit: intake, ZIP attacks, storage keys, clamd protocol against a fake server, rendering (encrypted,
    corrupt, too many pages, bombs, EXIF, timeout, crash), settings guards
  - integration: the upload flow, all refusals, limits including chunked bodies, idempotency, races,
    duplicates, ZIP handling, malware, scanner-outage backoff then retry, tampered storage, roles, CSRF
  - the cross-tenant 404 sweep, now including the new routes
  - a 100-document batch (upload 0.7 s; processing 8.7 s)
  - a real `python -m app.worker` subprocess, including SIGTERM
- **Manual end-to-end run:** Playwright against real uvicorn, worker and Vite processes on a scratch database.
  It passed: upload of a PDF, a photo, a scan, an encrypted PDF, a spoofed file and a ZIP, then statuses,
  preview, download, "process anyway" and retry. The script is not committed; e2e is planned for M4.
- **Bug found by the e2e run, now fixed and tested:** the worker process didn't import `app.models`, so
  foreign keys failed at flush. In-process tests hid it. The real-worker test catches it, and fails without
  the fix.

### Watch out for
- **ClamAV has never actually run**: Docker isn't running on this machine, and CI doesn't start it. The
  protocol is tested against a fake. Not verified:
  - the compose service's healthcheck (`clamdcheck.sh`)
  - `StreamMaxLength` (25M by default) against the 25 MB upload limit
- **`RLIMIT_AS` of 2 GB on the render child** applies on Linux only (macOS ignores it). Verified on CI:
  Linux, 159 passed.
- **The `jobs` table grows forever**: there is no cleanup of succeeded jobs yet. Add retention before
  production.
- **Logs use the plain format.** Worker lines carry job ids in the message text. Structured JSON logs come in M6.
- **The version is kept in four places:** `VERSION`, `backend/pyproject.toml`, `frontend/package.json` and
  `backend/app/main.py`.
- **gh:** always run `GH_TOKEN=$(env -u GH_TOKEN gh auth token --user siritech-vkm) gh …`.

## 📋 To-Do List (Next Session)

- [ ] PR #6 (v0.4.0) has green CI and is awaiting review and merge. When it merges, delete the local branch.
- [ ] Verify ClamAV for real when Docker is available. Upload the EICAR test string with `SCANNER=clamd`.
- [ ] **M3 part 2 (v0.4.1):**
  - [ ] Extraction provider seam (`fake` and `anthropic`). Read the `claude-api` skill and the docs first;
    never choose a model from memory.
  - [ ] Order: QR decode, then text LLM (when `text_chars` > 0), then vision LLM.
  - [ ] `extraction_runs` are immutable; unknown values stay `None`.
  - [ ] Cost tracking (`ai_usage`), and a synthetic eval set with field-level precision and recall.
  - [ ] New job kind `document.extract`, enqueued when prepare reaches `queued`. Add `processing` and
    `extracted` states.
  - [ ] Needs an Anthropic API key from the owner for the paid eval run.
- [ ] Retention or cleanup for finished jobs.
- [ ] Deferred:
  - Docker sandbox for the offline tool
  - breached-password check
  - licence choice (now unconstrained by AGPL)
  - GSTN API-portal schema
  - HEIC, TIFF and WebP uploads (rejected today with a clear message)
- [ ] Open CA questions are in `docs/questions-to-ca.md`. Sample invoices (Q1.5) are still needed for a real
  accuracy eval.
