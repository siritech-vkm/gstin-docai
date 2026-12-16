# gstin-claude-skill

Prepares GSTR-1 from a CA firm's existing Google Drive folders. It runs on each staff member's computer through
Claude Code in the Claude desktop app. There is no server and no AWS.

- The model only reads invoices. Python scripts do the GST rules, classification and the GSTR-1 JSON.
- Staff review the exceptions locally, beside the original image, and a second person approves.
- The output goes into the client's own folder, under `_gstr1/out/`.

Status: **planning.** See [PLAN.md](PLAN.md). The SaaS app in `../backend` and `../frontend` is paused while the
pilot runs.

Rules from [`../CLAUDE.md`](../CLAUDE.md) apply here too. In particular, never commit real invoices, GSTINs, client
names or API keys.
