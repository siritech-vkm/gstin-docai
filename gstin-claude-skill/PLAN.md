# gstin-claude-skill: pilot plan

Status: **draft for the owner, 2026-12-16.** Work on the SaaS app (`backend/`, `frontend/`) is paused while this
pilot runs. Nothing here is built yet.

## 1. Goal

The firm's staff prepare GSTR-1 from their existing Google Drive folders, on their own computers. Claude Code in the
Claude desktop app guides each run. A small set of scripts does the work:

1. Scan a client-month folder.
2. Extract each invoice.
3. Check it with deterministic GST rules.
4. Show the exceptions for review beside the original image.
5. Write the GSTR-1 JSON (later, Tally) into the same folder.

There is no AWS, no server and no database. Recurring cost is the Claude seats plus API usage, and the API usage is
mostly covered by the firm's unused $100/month credit (§4).

A second skill builds an HTML dashboard for the owner, from the run logs, showing work across people and clients.

## 2. What does not change

- **Tax outcomes come from code, never from the model.** The model only reads documents into a fixed schema.
  Classification, validation and the GSTR-1 JSON come from Python scripts with tests.
- **Money is `Decimal`.** An unknown value stays empty and goes to review. Nothing is guessed or silently fixed.
- **Every GSTN rule cites `docs/gstn/SOURCES.md`.** The offline tool V3.2.4 remains the source of truth.
- **No real invoices, GSTINs or client names in this repository.** The repository is public. Pilot data stays in the
  firm's Drive or in a folder outside the repo.

## 3. Design

### 3.1 Where things run

| Part | Runs on | Billed to |
|---|---|---|
| The conversation, the steps, help with review ("why is this flagged?") | Claude Code in the desktop app | The user's Max seat (usage limits) |
| Invoice extraction (the image → JSON call) | A Python script calling the Claude API with the firm's API key | The API credit ($100/month), then pay per use |
| Rules, classification, GSTR-1 JSON, review page, dashboard | Python scripts on the laptop | Free |

Why extraction goes through the API and not through Claude Code:

- **The $100 credit doesn't cover Claude Code.** It covers the API and the Agent SDK. If the conversation did the
  extraction, it would draw on Max usage limits, which we can't measure in advance. Through the API it uses the
  credit, and the cost is exact and logged per document.
- **One short call per document** gives the same result for every user, keeps Claude Code's context small, and makes
  reruns safe.
- **Invoice images never pass through the chat.** The scripts print ids and counts, not invoice contents. The
  question of the consumer plan's training setting then only applies to the conversation itself.
- **It's the same `ExtractionProvider` seam** as in the backend, so the model and the provider remain configuration.

### 3.2 Folders (in the firm's Drive, through Google Drive for Desktop)

```
<GST root>/<Client>/<GSTIN>/<YYYY-MM>/
  …their existing invoice files, never modified…
  _gstr1/
    LOCK                         who is working on this month (user, machine, time)
    manifest.json                file sha256 → status (new | extracted | failed | needs_review | verified)
    extracted/<sha256>.json      model output, with its prompt and schema versions and usage
    review/<sha256>.json         corrections: field, old value, new value, who, when
    runlog.jsonl                 one line per step: user, time, counts, tokens, cost (no invoice contents)
    out/GSTR1_<GSTIN>_<MMYYYY>.json
    out/review_<MMYYYY>.xlsx     exception and summary workbook
    out/tally_<MMYYYY>.*         phase 5
```

- **Reruns are idempotent.** Files are keyed by sha256. A file that was already extracted is skipped, and a renamed
  or duplicated file is detected.
- **One person per client-month at a time.** The `LOCK` file prevents Drive "conflicted copy" files from corrupting
  the manifest. Another user gets a clear refusal that names who holds the lock. A stale lock is released only
  explicitly.
- **The GST root folder is set to "available offline" in Drive for Desktop.** Otherwise each file downloads only
  when it's opened, and bulk runs crawl.

### 3.3 Steps of one run (skill `gstr1-prepare`)

| Step | Command (run by Claude Code) | Result |
|---|---|---|
| 1. Lock and scan | `gstr1kit scan <folder>` | Lists new, changed and duplicate files. Rejects unsupported or encrypted files with a reason |
| 2. Prepare pages | `gstr1kit prepare` | Pages rendered and EXIF-rotated, QR decoded, text layer detected |
| 3. Extract | `gstr1kit extract [--batch]` | One API call per document. `--batch` uses the Batch API at half price, with results usually within the hour |
| 4. Check and classify | `gstr1kit check` | Hard errors, warnings and the GSTR-1 section for each invoice |
| 5. Review | `gstr1kit review` | Opens a local page (127.0.0.1 only) with the image beside the fields. Exceptions come first, and clean invoices can be bulk-verified |
| 6. Approve | On the review page | A second named person approves the return. The approval is void if anything changes afterwards |
| 7. Compile | `gstr1kit compile` | Refuses if any hard error or unreviewed exception remains. Re-runs every rule on the **corrected** data first |

If the credit runs out mid-run, extraction stops cleanly. The manifest keeps what's done, and the next run resumes.

### 3.4 Owner dashboard (skill `gstr1-dashboard`)

`gstr1kit dashboard <GST root>` reads every `runlog.jsonl` and `manifest.json` under the root and writes one static
HTML file. It shows:

- documents processed by person, client and day
- the exception rate and its main causes
- review backlog per client-month
- approvals and the date each return was compiled
- API cost per client and month

It holds counts only, no invoice contents. The owner opens the file locally. Nothing is hosted.

### 3.5 Code reuse from `backend/`

These modules are already plain Python with no web or database imports, and move over almost unchanged:

| From `backend/app/` | Use |
|---|---|
| `gst/identifiers.py`, `gst/reference.py` | GSTIN checksum, state codes, allowed rates |
| `extraction/schema.py`, `extraction/prompts/` | The extraction schema and prompt (versioned) |
| `extraction/checks.py` | Arithmetic, GSTIN and QR cross-checks |
| `extraction/qr.py` | E-invoice QR decoding |
| `extraction/pricing.py`, `prices.json` | Cost per call, from the price table |
| `extraction/provider.py` | The Anthropic provider. Its settings dependency becomes a small config object |
| `documents/render.py` | Rendering pages in a child process (pypdfium2, Pillow) |
| `returns/formats/base.py`, `returns/period.py` | The `ReturnFormat` seam and periods |
| `evals/synthetic.py`, `evals/run.py` | Synthetic invoices and the eval harness |

Their unit tests move with them. Auth, tenancy, the job queue, the API and the SPA are not needed. The backend stays
as it is, frozen. If the SaaS resumes, both would share one package instead of two copies.

### 3.6 Windows (the firm's machines)

- **Paths.**
  - Drive for Desktop mounts as a drive letter, `G:\` by default, but each user can change it. So the GST root is a
    per-user setting, never hard-coded.
  - All code uses `pathlib`.
  - Client names in folder paths can be long or contain spaces. Paths over 260 characters fail on Windows unless long
    paths are enabled, so `scan` reports such files by name instead of crashing.
- **Python.** `uv` installs and pins Python per project, with no system Python and no admin rights. The setup is one
  PowerShell command, written step by step in the staff instructions.
- **Render sandbox is weaker.** `backend/app/documents/render.py:31` skips CPU and memory limits when `resource` is
  missing, and on Windows it always is. Only the parent's wall-clock timeout remains. Options:
  1. Accept this for files from the firm's own clients. A broken file can still only hang its own child process,
     which the timeout kills.
  2. Add a Windows Job Object memory limit.

  Decide in phase 1. Option 1 is the simplest. This isn't a hostile-upload service.
- **No ClamAV.** The SaaS scanned every upload. Here the files are already on the firm's machines under their own
  antivirus (Windows Defender). Record this as an accepted difference, not a silent gap.
- **Locking.** `LOCK` is created with exclusive create (`open(…, "x")`), which works on Windows and inside the Drive
  folder. Drive sync is not atomic across machines, so the lock prevents accidental clashes, not deliberate ones.
- **To check in phase 0:** what Claude Code on Windows needs (for example Git for Windows for its shell), and whether
  the desktop app's Code mode installs plugins on Windows.

## 4. Cost

### 4.1 Assumptions (state them, then measure them in the pilot)

Prices are from platform.claude.com/docs/en/about-claude/pricing, read on 2026-12-16.

- **Image:** one page per invoice. Rendered at a 2000 px long edge, an A4 page is about 3,700 visual tokens
  (⌈w/28⌉×⌈h/28⌉), and a phone photo is capped at 4,784 by the model's limit. **Assumed 4,200 uncached input
  tokens a document**, including a little per-document text.
- **Prompt and schema:** about 3,000 tokens, read from the prompt cache (0.05× the input price on Sonnet and Opus
  5.5, 0.1× on Haiku 5.5).
- **Output:** about 1,500 tokens (the JSON with value, confidence and evidence for each field). Thinking tokens
  would add to this, so extraction runs at low effort.
- **Every document is treated as a scan.** Digital PDFs with a text layer are cheaper, so this is conservative.

| Per document | Haiku 5.5 | Sonnet 5.5 | Opus 5.5 |
|---|---|---|---|
| Input $/MTok · output $/MTok | $0.10 · $0.50 | $2 · $10 | $4 · $20 |
| Cost per document | $0.0012 | $0.0237 | $0.0474 |
| **Per 1,000 documents** | **$1.20** | **$23.70** | **$47.40** |
| Per 1,000 through the Batch API (−50%) | $0.60 | $11.85 | $23.70 |

The recommended strategy is **Haiku 5.5 first, escalating to Sonnet 5.5** only when the deterministic checks fail
(schema, arithmetic or GSTIN). Per 1,000 documents that costs $1.20 + rate × $23.70: **about $4.76 at a 15% escalation
rate** and $8.31 at 30%. The pilot measures the real rate. Handwritten invoices will push it up.

### 4.2 Monthly API cost, USD, before the $100 credit

| Documents / month | Haiku → Sonnet (15% esc.) | Haiku → Sonnet (30% esc.) | Sonnet 5.5 | Sonnet 5.5, Batch | Opus 5.5 |
|---|---|---|---|---|---|
| 2,000 | 9.51 | 16.62 | 47.40 | 23.70 | 94.80 |
| 3,000 | 14.26 | 24.93 | 71.10 | 35.55 | 142.20 |
| 4,000 | 19.02 | 33.24 | 94.80 | 47.40 | 189.60 |
| 5,000 | 23.78 | 41.55 | 118.50 | 59.25 | 237.00 |
| 6,000 | 28.53 | 49.86 | 142.20 | 71.10 | 284.40 |
| 7,000 | 33.28 | 58.17 | 165.90 | 82.95 | 331.80 |
| 8,000 | 38.04 | 66.48 | 189.60 | 94.80 | 379.20 |
| 9,000 | 42.80 | 74.79 | 213.30 | 106.65 | 426.60 |
| 10,000 | 47.55 | 83.10 | 237.00 | 118.50 | 474.00 |
| **Fully covered by $100 credit up to** | all of these | all of these | ~4,200 | ~8,400 | ~2,100 |

Haiku → Sonnet stays inside the $100 credit at 10,000 documents a month unless more than about 37% of documents
escalate.

Each extra page adds about 4,200 input tokens a document: +$0.0004 on Haiku, +$0.008 on Sonnet. Prices are in USD.
They haven't been converted to INR, because the exchange rate changes.

### 4.3 Credit facts that matter (from the docs, api-credits-for-subscribers)

- **Max includes $100 a month of API credit.** It expires at the end of each billing cycle and doesn't roll over.
- **It covers the API and the Agent SDK, not Claude Code.** That's why extraction is a script (§3.1).
- **Each plan links to one Console organization, and the link can't be changed without support.** Several Max seats
  don't pool into one balance. A Team plan pools its seats' credits, up to $500 a month.
- **When the credit runs out, API calls stop** unless purchased credit or auto-reload is set up. Usage is never
  charged to the Claude plan.
- **A linked organization starts at the Start rate-limit tier.** Month-end peaks may be throttled, which is another
  reason for `--batch`.

## 5. Phases

| # | Phase | Work | Exit check |
|---|---|---|---|
| 0 | Confirm the unknowns (½ day) | See §6. Install Claude Code in the desktop app and a test plugin on the owner's machine | Each unknown has an answer, a source, or a decision |
| 1 | Skill v0.1 (4½ days) | Package `gstr1kit` with the modules moved from §3.5: scan, lock, manifest, prepare, extract (sync and batch), check, the review page, the exception workbook, the run log. Skill `gstr1-prepare` with plain steps for staff | Passes on 200 synthetic documents (the real mix: photos, WhatsApp-quality images, handwriting, digital PDFs) on the owner's Max seat with the owner's API credit. Cost and time per document recorded |
| 2 | GSTR-1 rules and compiler (M1, 3 days) | Classification into sections and the GSTR-1 JSON per offline tool V3.2.4, with HSN summary and document summary. Section rules each cite SOURCES.md | A firm employee imports our synthetic JSON into the offline tool without errors (the M1 exit criterion) |
| 3 | Dashboard (½ day) | Skill `gstr1-dashboard` | It reads the pilot's run logs and shows the numbers that `runlog.jsonl` holds |
| 4 | Pilot week with the firm (1½ days of fixes) | 2–3 staff, a few real client-months, from their sample folders | See §7 |
| 5 | Tally (2 days, after the sample) | Ledger mapping per client, then voucher export in the format their Tally version imports | Their Tally imports one month's vouchers without manual fixes |

**Total: about 10½ working days to a pilot-ready GSTR-1 skill, plus 2 for Tally.** That assumes one senior engineer using Claude Code throughout. Elapsed time is about 3 weeks, set by the firm's samples, the offline-tool test and the pilot week. The one real risk to this estimate is GSTR-1 edge cases: offline-tool rejection rounds on B2CL, the HSN split and credit or debit notes.

The decision gate is after phase 4: go, change models, or stop. Write the outcome into the architecture doc as decision 21.

## 6. Open items (owner or firm to answer, highest first)

1. ~~Staff machines~~: **Windows** (owner, 2026-12-16). See §3.6.
2. **Plugins in the desktop app.** Can a Claude Code plugin be installed from a git repository inside the desktop app,
   or only from the terminal? Check against the Claude Code plugin documentation in phase 0. Don't assume.
3. **API key on each laptop.** It's stored in the OS keychain or a user-level environment variable, never in the Drive
   folder. The firm decides whether every staff member gets a key from the one credited organization (shared balance,
   one workspace with a spend cap) or one key each.
4. **Client consent and data handling.**
   - The firm should record consent for sending client invoices to Anthropic (architecture decision 3).
   - API data handling is not the same as the consumer apps' training setting. Confirm the current terms for the
     firm, and don't rely on our summary.
   - For the pilot on the owner's seat, the firm should agree in writing that the owner's account processes their
     sample documents.
5. **Pilot samples.** A few client-months covering every document type, including some e-invoices with QR codes,
   B2C invoices, and credit or debit notes.
6. **Tally version and a sample export.** The owner is asking for these.
7. **Open CA questions** in `docs/questions-to-ca.md`, especially e-invoicing per client, QRMP and question 2.6
   (composition clients).

## 7. How the pilot week is judged

Decide these targets with the firm **before** the pilot starts:

| Measure | How we get it |
|---|---|
| Field accuracy per document type | A **gold set** of about 50 documents that a second person checks field by field. Reviewer corrections alone undercount errors, because reviewers miss fields they didn't look at |
| Escalation rate and cost per document | `runlog.jsonl` (exact token usage per call) |
| Review time per document | Timestamps on the review page |
| Hard-rule bypasses | Must be zero: `compile` refuses on any hard error |
| Offline-tool acceptance | A firm employee imports the pilot's JSON |
| Staff can run it alone | Watch one person do a client-month with only the written instructions |

Model choice follows the gold-set accuracy, not this cost table. If Haiku misreads handwriting, handwritten documents
go straight to Sonnet, and §4.2 says what that costs.
