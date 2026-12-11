# gstin-docai — standing instructions

These apply to all work in this repository.

## Design principles (owner directive, 2026-12-11)

1. **Simple over clever.** Choose the smallest design that is correct. No speculative abstractions, no
   frameworks or layers "for later", no microservices. Add an abstraction only when a second real use exists,
   except for the agreed seams: the extraction provider, the job queue, the `ReturnFormat` adapter (one per
   return type and official schema version) and the `FilingChannel` (manual download now, GSP portal API
   later). See the architecture doc §7.5.
2. **No bloat.** Every dependency, file, table and endpoint must earn its place. Prefer the standard library
   and a few mature packages. Delete dead code instead of commenting it out.
3. **Clean separation.** Business logic lives in plain, typed Python modules with no web, database or I/O
   imports. Routers, workers and the UI only orchestrate. Modules talk through service functions, never
   through each other's tables.
4. **Accuracy first.** This prepares statutory tax returns.
   - Tax outcomes come from deterministic code, never from an LLM.
   - Money is `Decimal`, never `float`.
   - Never invent or silently "fix" a value. Unknown stays `None` and goes to human review.
   - Every GSTN rule cites its official source (see below).
5. **Easy to scale.** Stateless processes, state only in Postgres and S3, tenant (`firm_id`) on every row from
   day one. Scaling means "run more workers", not "redesign".

## Source of truth for GSTN formats

- Official GSTN artifacts only: the Returns Offline Tool, its Excel template and GSTN advisories. Record the
  version, URL, download date and sha256 in `docs/gstn/SOURCES.md`.
- Third-party examples are never authoritative.
- Do not commit GSTN's code or files into this repo. Describe the specification in our own words and cite
  file and line.

## Data and secrets

- Never commit real invoices, GSTINs, client names, `.env` files or keys. Fixtures are synthetic, with
  checksum-valid fictitious GSTINs.
- Logs carry ids, not invoice contents.

## Workflow

- GitHub: account `siritech-vkm`, repo `siritech-vkm/gstin-docai`. Run gh as
  `GH_TOKEN=$(env -u GH_TOKEN gh auth token --user siritech-vkm) gh …`. The git push credential helper is
  set in `.git/config`.
- Branch from `main` and open a PR whose title starts with the version, for example `v0.2.0 — …`. Bump
  `VERSION` in the PR. The patch number caps at 30, then the minor version rolls over.
- Merged branches are deleted on both sides.
- Don't claim something works without running it. Report test results as they actually came out.

## Layout

- Design: `docs/architecture/phase-1-architecture.md`.
- Open questions for the CA firm: `docs/questions-to-ca.md`.
- Backend: `backend/` (Python 3.13, uv). Run tests with `cd backend && uv run pytest`.
