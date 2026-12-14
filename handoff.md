# Handoff

## Session summary (2026-12-12, third session)

- **State:** `main` is at `51bb936`, `VERSION` is 0.4.4. No open PRs. Only `main` exists, locally and on GitHub.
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
- **Milestones:** M0 to M3 are done. M4 is next: classification, the validation engine, the review UI, and maker-checker.

Standing rules are in [`CLAUDE.md`](CLAUDE.md). Design decisions 15–19 in §12.1 of
[`docs/architecture/phase-1-architecture.md`](docs/architecture/phase-1-architecture.md) record this session.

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
