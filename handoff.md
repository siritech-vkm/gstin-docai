# Handoff

## 2026-12-16: new direction, the SaaS is paused

**State:** branch `plan/claude-skill-pilot`, PR #13 (v0.5.0), not merged yet. `VERSION` is 0.5.0. Documents only; no
code has changed.

### Why we changed direction

- The firm's main concerns are the recurring AWS cost and the cost of finishing the build.
- They already pay for Claude Max seats, and $100/month of API credit is going unused.
- The owner chose to pilot a **Claude Code skill** instead. It runs on the staff's **Windows** laptops against their
  existing Google Drive folders, with no server.
- `backend/` and `frontend/` are frozen, not deleted. Their pure modules (GST identifiers, extraction schema, checks,
  QR, pricing, rendering) move into the skill.

### What this session produced

- [`gstin-claude-skill/PLAN.md`](gstin-claude-skill/PLAN.md): the design, folder layout, the Windows notes (§3.6), the
  cost model, phases, open items and how the pilot is judged.
- [`gstin-claude-skill/docs/approach.docx`](gstin-claude-skill/docs/approach.docx): the approach document the owner
  discusses with the firm. It covers how the models are used, cost, effort, risks, what the firm must provide, and the
  comparison with the web app. The owner's working copy is in `~/Documents`.

### Decisions with the owner

- **Pilot on the owner's own Max seat.** The firm provides sample folders.
- **Models:**
  - Haiku 5.5 reads every document.
  - Sonnet 5.5 rereads a document only when the deterministic checks fail.
  - Opus 5.5 is a pilot-only comparison on a hand-checked set of about 50 documents.
  - Accuracy on that hand-checked set decides the final choice, not price.
- **Extraction is an API script, not Claude Code.** The $100 Max API credit does not cover Claude Code (per the
  docs). Invoice images never pass through the chat.
- **Owner dashboard:** a second skill builds a single static HTML file from each client-month's `runlog.jsonl`.
- **Output:** in the client's folder, under `_gstr1/out/`. Tally comes after their sample export.

### Facts and estimates

- **Volume is 5k–10k documents a month and growing**, not the 2,000 the architecture doc assumes.
- **API cost at 10,000 documents a month** is about $48 at 15% escalation and $83 at 30%. Both are inside the $100
  credit. The full table is in PLAN.md §4.2, using prices read on 2026-12-16.
- **Effort**, which the owner asked to keep tight: one senior engineer using Claude Code.
  - About **10½ working days** to a pilot-ready GSTR-1 skill, **plus 2 days for Tally**.
  - About **3 weeks elapsed**.
  - The one real risk to the estimate is getting the GST offline tool to accept the JSON: B2CL, the HSN split and
    credit/debit notes. **Don't inflate these figures. The owner has been burnt by generous estimates.**

### Open items, highest first

1. **Phase 0 checks:**
   - Can the Claude desktop app's Code mode install a plugin on Windows?
   - What does Claude Code need on Windows (for example, Git for Windows)?
2. **From the firm:**
   - Sample folders.
   - Written consent: to send client invoices to the API, and for the owner's account to process the samples.
   - Someone to run the offline-tool test.
   - Their Tally version and a sample export.
3. **Render sandbox on Windows** has no CPU or memory limits (`backend/app/documents/render.py:31`). Decide in phase 1.
   The recommendation is to accept it, for files from the firm's own clients.
4. **Architecture decision 21** (the pivot, the volume, and the extraction-through-API split) is recorded after the
   pilot's go/no-go.

**Next:** merge PR #13, then phase 0, then skill v0.1 and the GSTR-1 rules and compiler.

Everything below describes the SaaS as of 2026-12-14.


## Session summary (2026-12-12, third session)

- **State:** `VERSION` is 0.4.6 after the status update. No open PRs. Only `main` exists, locally and on GitHub.
- **Merged to main, each after green CI:**
  - PR #7, **v0.4.1**: M3 part 2. AI extraction, cost tracking and the eval harness.
  - PR #8, **v0.4.2**: firm dashboard, client search (now including GSTIN), light/dark theme, and a footer with the build number.
  - PR #9, **v0.4.3**: login names per firm, the firm 2FA policy, SMS codes (sender pending), the platform super-admin, and `created_by`.
  - PR #10, **v0.4.4**: fixes from a whole-codebase review. 13 findings: 12 fixed, and the composition-vs-GSTR-1 question
    became CA question 2.6. See architecture decision 20.
    - Job leases are renewed while a job runs, and each model call has a wall-clock deadline.
    - Only network-type errors are retried.
    - Only files that scanned clean can be downloaded.
    - The engine hides SQL parameters in logs.
    - Password guesses lock the user row, so parallel guesses all count.
    - A file with no invoice found needs attention.
    - NUL bytes and out-of-range QR totals are rejected.
- **Last full run:** 263 passed. Ruff and the frontend typecheck, lint and build were clean.
- **Milestones:** see the status table below. An earlier version of this file said "M0 to M3 are done"; that was
  wrong for M1, whose generator, Excel output and offline-tool acceptance were never built.

Standing rules are in [`CLAUDE.md`](CLAUDE.md). Design decisions 15–19 in §12.1 of
[`docs/architecture/phase-1-architecture.md`](docs/architecture/phase-1-architecture.md) record this session.

## Status (2026-12-14): about 45% of Phase 1

Update this table every session so progress can be compared over time. Percentages are estimates, not
measurements. The overall figure weights the milestones by rough share of the work: M0 5, M1 15, M2 20, M3 20, M4 20,
M5 10, M6 10.

| Milestone | Done | Status |
|---|---|---|
| M0: plan and sign-off | ~80% | Architecture and decisions are recorded. Many CA questions are unanswered (e-invoicing, QRMP, sample documents, 2.6). |
| M1: GSTN output spike | ~40% | Sources (SOURCES.md), the GSTR-1 JSON spec and GSTIN/state-code checks are done, and the `ReturnFormat` seam exists. **Not built:** the GSTR-1 compiler, the Excel template output, and the offline-tool acceptance by a firm employee (`docs/gstn/acceptance/` does not exist). That acceptance is the exit criterion. |
| M2: foundation | 100% | Exit criteria met: the tenancy suite passes, and login → client → period works. |
| M3: intake and extraction | ~85% | All built. Gaps: the eval has run only with the fake provider, the 100-document batch exit check has not been run, and the SNS sender is missing. |
| M4: validate and review | 0% | Classification, rule engine, review UI, corrections, preparer → reviewer approval. |
| M5: output and reports | 0% | Wire the compiler to approved data, download history, Excel reports. |
| M6: production | ~0% | Only production guards in settings. Terraform, backups, monitoring, ZAP, UAT remain. |

**Recommended next:** the M1 GSTR-1 compiler and offline-tool acceptance (highest risk, and behind plan), then M4.

### PR log

| PR | Version | Content |
|---|---|---|
| #1 | v0.1.1 | Phase 1 decisions, questions for the CA |
| #2 | v0.1.2 | README with architecture diagrams and setup |
| #3 | v0.2.0 | GSTN sources, identifiers, format adapter seam |
| #4 | v0.2.1 | GSTR-1 upload JSON spec from offline tool V3.2.4 |
| #5 | v0.3.0 | M2: auth, MFA, RBAC, RLS tenancy, clients, audit, SPA, CI |
| #6 | v0.4.0 | M3 part 1: upload, job queue, worker, scan seam, page preparation, upload UI |
| #7 | v0.4.1 | M3 part 2: extraction, QR decode, cost tracking, eval harness |
| #8 | v0.4.2 | Dashboard, client search, light/dark theme, build footer |
| #9 | v0.4.3 | Per-firm logins, firm 2FA policy, SMS codes, platform super-admin, `created_by` |
| #10 | v0.4.4 | Whole-codebase review fixes |
| #11 | v0.4.5 | Handoff update |
| #12 | v0.4.6 | Corrected milestone status (this table) |

## Decisions with the owner (2026-12-12)

- **Models:** the eval decides. The default is `claude-opus-5-5`, with server-side refusal fallback on. The eval is built
  but **not run**, so nothing has been spent. Paid runs need `--yes-spend`; credentials come from `ant auth login` or
  `ANTHROPIC_API_KEY`.
- **E-invoice QR:** values are decoded and cross-checked. The signature is **not verified** until NIC's public key is
  officially sourced (SOURCES.md S5).
- **Identity:**
  - Login names are unique per firm, and sign-in asks for a firm code. Several logins can share one email.
  - Super-admin is per CA firm: a platform operator manages firms, and each firm's Admin manages its own users too.
  - SMS goes through AWS SNS (DLT in India).
  - Each firm chooses its 2FA method. 2FA is always on for Admin, Reviewer and Super-admin.

## Open items, highest first

1. **AWS SNS sender** (`app/identity/sms.py`). The India DLT message-attribute names could not be confirmed, because AWS's
   pages render client-side. Get them from the AWS console or docs in a browser, then add `SnsSender` (boto3) and
   `SMS_PROVIDER=sns`, with the DLT entity and template ids as config. Until then, firms cannot pick SMS.
2. **Run the eval** on synthetic data, then on the CA firm's sample invoices, and choose the model. The owner pays for this.
3. **ClamAV `AlertExceedsMax`** must be on in production (M6). With the defaults, content over clamd's limits is reported clean.
4. **Scaling prerequisites:** S3 storage (M6), a queue-depth metric, a global cap on concurrent model calls, and windowed
   extraction for files over 50 pages.
5. The UI for v0.4.2 and v0.4.3 was type-checked, linted and built, but **not clicked through in a browser**.
6. Retention for finished jobs.
7. **CA answers:** question 2.6 (block composition clients from GSTR-1 periods?) and the earlier open questions in
   `docs/questions-to-ca.md`.

## Useful commands

```bash
cd backend && uv run pytest                     # needs TEST_PG_ADMIN_URL (disposable Postgres 18)
uv run python -m evals.run --provider fake --per-kind 1
uv run python -m app.cli create-platform-admin --login ops --email ops@example.com --name "Ops"
docker compose --profile scan up -d --wait      # ClamAV (clamav/clamav-debian, multi-arch)
```
