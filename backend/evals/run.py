"""Extraction eval: field-level precision and recall, and cost per document, for one or more models.

    uv run python -m evals.run --models claude-haiku-5-5,claude-sonnet-5-5,claude-opus-5-5 --per-kind 10 --yes-spend

Every case goes through the production path: page rendering in the child process, QR decoding, the
text/vision choice, the same prompt and schema, strict parsing and the deterministic checks. Escalation is
off, so each model is measured on its own. Results are printed and written to evals/results/ (git-ignored).

Calls to a real provider cost money. The runner refuses to start without --yes-spend unless --provider fake.
Credentials: `ant auth login` on a developer machine, or ANTHROPIC_API_KEY.
"""

import argparse
import json
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.documents.pipeline import run_render
from app.extraction import checks, qr, schema
from app.extraction.pipeline import choose_mode
from app.extraction.pricing import cost_usd
from app.extraction.provider import (
    AnthropicProvider,
    ExtractionProvider,
    ExtractionRequest,
    FakeProvider,
    Page,
    ProviderFailed,
)
from evals.synthetic import KINDS, Case, cases

RENDER = SimpleNamespace(max_pages_per_document=100, render_long_edge_px=2000, render_timeout_seconds=120)
MIN_TEXT_CHARS = 20
LINE_KEYS = ("description", "hsn_sac", "quantity", "unit_price", "taxable_value", "gst_rate")


@dataclass
class Tally:
    tp: int = 0
    fp: int = 0
    fn: int = 0

    def add(self, truth: str | None, pred: str | None) -> None:
        if pred is not None and truth is not None and pred == truth:
            self.tp += 1
            return
        if pred is not None:
            self.fp += 1
        if truth is not None:
            self.fn += 1

    @property
    def precision(self) -> float | None:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else None

    @property
    def recall(self) -> float | None:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else None


@dataclass
class ModelReport:
    model: str
    fields: dict[str, Tally] = field(default_factory=lambda: defaultdict(Tally))
    documents: int = 0
    failed: int = 0
    invoice_count_right: int = 0
    cost_usd: Decimal = Decimal(0)
    cost_complete: bool = True
    by_kind: dict[str, Tally] = field(default_factory=lambda: defaultdict(Tally))


def canon(v: Any) -> str | None:
    """Typed value back to the schema's string form, for comparison with the truth."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, Decimal):
        return format(v.normalize(), "f")
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v).strip().upper() if isinstance(v, str) else str(v)


def canon_truth(v: Any) -> str | None:
    if v is None:
        return None
    try:
        return format(Decimal(v).normalize(), "f")
    except ArithmeticError:
        return str(v).strip().upper()


def prepare(case: Case, work: Path) -> list[Page]:
    src, out = work / "src", work / "pages"
    out.mkdir()
    src.write_bytes(case.data)
    r = run_render(src, case.mime, out, RENDER)  # type: ignore[arg-type]
    if not r.ok:
        raise RuntimeError(f"{case.case_id}: render failed: {r.code}")
    pages = []
    for pg in r.pages:
        txt = out / f"{pg['n']}.txt"
        pages.append(Page(pg["n"], txt.read_text() if txt.is_file() else None, out / f"{pg['n']}.png"))
    return pages


def score(rep: ModelReport, case: Case, predicted: list[checks.Invoice] | None) -> None:
    rep.documents += 1
    if predicted is None:
        rep.failed += 1
        predicted = []
    rep.invoice_count_right += len(predicted) == len(case.truth)
    preds = sorted(predicted, key=lambda i: (i.first_page, str(i.values.get("doc_number"))))
    truths = sorted(case.truth, key=lambda t: (t["_pages"][0], t["doc_number"]))
    for k in range(max(len(preds), len(truths))):
        p = preds[k] if k < len(preds) else None
        t = truths[k] if k < len(truths) else {}
        for f in schema.INVOICE_FIELDS:
            tv, pv = canon_truth(t.get(f)), canon(p.values[f]) if p else None
            rep.fields[f].add(tv, pv)
            rep.by_kind[case.kind].add(tv, pv)
        tl, pl = t.get("line_items", []), p.lines if p else []
        for j in range(max(len(tl), len(pl))):
            for f in LINE_KEYS:
                tv = canon_truth(tl[j][f]) if j < len(tl) else None
                pv = canon(pl[j].values[f]) if j < len(pl) else None
                rep.fields[f"line.{f}"].add(tv, pv)


def run(models: list[str], provider: ExtractionProvider, per_kind: int) -> list[ModelReport]:
    reports = [ModelReport(m) for m in models]
    for case in cases(per_kind):
        with tempfile.TemporaryDirectory(prefix="gstin-eval-") as tmp:
            pages = prepare(case, Path(tmp))
            qrs = qr.decode_pages([(p.n, p.image) for p in pages])
            mode = choose_mode(pages, MIN_TEXT_CHARS)
            for rep in reports:
                predicted: list[checks.Invoice] | None = None
                try:
                    res = provider.extract(ExtractionRequest(rep.model, mode, pages))
                    for u in res.usage:
                        c = cost_usd(u)
                        rep.cost_complete &= c is not None
                        rep.cost_usd += c or 0
                    parsed = schema.parse(json.loads(res.raw_text), page_count=len(pages))
                    predicted = [checks.type_invoice(x) for x in parsed]
                    for inv in predicted:
                        checks.cross_check_qr(inv, qrs)
                except (ProviderFailed, schema.OutputInvalid, ValueError) as exc:
                    print(f"  {case.case_id} {rep.model}: {type(exc).__name__}: {exc}", file=sys.stderr)
                score(rep, case, predicted)
    return reports


def _pct(x: float | None) -> str:
    return "  n/a" if x is None else f"{x * 100:5.1f}"


def text_report(reports: list[ModelReport]) -> str:
    out = []
    for r in reports:
        per_doc = r.cost_usd / r.documents if r.documents else Decimal(0)
        out.append(f"\n== {r.model}: {r.documents} documents, {r.failed} failed, invoice count right "
                   f"{r.invoice_count_right}/{r.documents}, cost ${r.cost_usd:.4f} (${per_doc:.5f}/doc)"
                   f"{'' if r.cost_complete else ' + unpriced calls'}")  # fmt: skip
        out.append(f"{'field':28} {'prec':>6} {'recall':>6} {'tp':>5} {'fp':>5} {'fn':>5}")
        for f, t in sorted(r.fields.items()):
            if t.tp + t.fp + t.fn:
                out.append(f"{f:28} {_pct(t.precision):>6} {_pct(t.recall):>6} {t.tp:5} {t.fp:5} {t.fn:5}")
        out.append("by kind (all header fields): " + ", ".join(
            f"{k} p={_pct(t.precision).strip()} r={_pct(t.recall).strip()}" for k, t in sorted(r.by_kind.items())))  # fmt: skip
    return "\n".join(out)


def to_json(reports: list[ModelReport]) -> dict[str, Any]:
    return {"generated_at": datetime.now(UTC).isoformat(), "kinds": KINDS, "models": [
        {"model": r.model, "documents": r.documents, "failed": r.failed, "invoice_count_right": r.invoice_count_right,
         "cost_usd": str(r.cost_usd), "cost_complete": r.cost_complete,
         "fields": {f: {"precision": t.precision, "recall": t.recall, "tp": t.tp, "fp": t.fp, "fn": t.fn}
                    for f, t in r.fields.items()}} for r in reports]}  # fmt: skip


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", default="claude-opus-5-5")
    ap.add_argument("--per-kind", type=int, default=5, help=f"cases per kind ({len(KINDS)} kinds)")
    ap.add_argument("--provider", choices=("anthropic", "fake"), default="anthropic")
    ap.add_argument("--effort", default="high")
    ap.add_argument(
        "--yes-spend", action="store_true", help="confirm that real API calls (and cost) are intended"
    )
    a = ap.parse_args(argv)
    if a.provider == "anthropic" and not a.yes_spend:
        ap.error("this makes paid API calls; add --yes-spend to confirm")
    provider: ExtractionProvider = (
        FakeProvider() if a.provider == "fake"
        else AnthropicProvider(api_key=None, effort=a.effort, max_output_tokens=64000, timeout_seconds=600)
    )  # fmt: skip
    reports = run([m.strip() for m in a.models.split(",") if m.strip()], provider, a.per_kind)
    print(text_report(reports))
    out = Path(__file__).parent / "results"
    out.mkdir(exist_ok=True)
    path = out / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(to_json(reports), indent=2))
    print(f"\nwritten {path}")


if __name__ == "__main__":
    main()
