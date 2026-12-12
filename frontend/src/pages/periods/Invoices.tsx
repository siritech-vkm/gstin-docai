import { useQuery } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../api/client";
import { Badge, ErrorBanner, Spinner } from "../../components/ui";
import { formatInr } from "../../lib/documents";

type Invoice = Schemas["InvoiceOut"];

const DOC_TYPE: Record<string, string> = {
  invoice: "Tax invoice",
  credit_note: "Credit note",
  debit_note: "Debit note",
  other: "Other document",
};

const MONEY = new Set(["taxable_value", "igst", "cgst", "sgst", "cess", "round_off", "total_value"]);

const FIELDS: [keyof Invoice & string, string][] = [
  ["doc_type", "Type"],
  ["doc_number", "Number"],
  ["doc_date", "Date"],
  ["supplier_gstin", "Supplier GSTIN"],
  ["supplier_name", "Supplier"],
  ["recipient_gstin", "Recipient GSTIN"],
  ["recipient_name", "Recipient"],
  ["place_of_supply", "Place of supply"],
  ["reverse_charge", "Reverse charge"],
  ["taxable_value", "Taxable value"],
  ["igst", "IGST"],
  ["cgst", "CGST"],
  ["sgst", "SGST"],
  ["cess", "Cess"],
  ["round_off", "Round-off"],
  ["total_value", "Total"],
  ["irn", "IRN"],
  ["original_doc_number", "Original document"],
  ["original_doc_date", "Original date"],
  ["shipping_bill_number", "Shipping bill"],
  ["shipping_bill_date", "Shipping bill date"],
  ["port_code", "Port code"],
];
// Shown even when empty: a missing value here is something the reviewer must notice.
const ALWAYS = new Set(["doc_type", "doc_number", "doc_date", "supplier_gstin", "taxable_value", "total_value"]);

function show(inv: Invoice, f: keyof Invoice & string): string {
  const v = inv[f];
  if (v == null) return "—";
  if (f === "doc_type") return DOC_TYPE[String(v)] ?? String(v);
  if (f === "reverse_charge") return v ? "Yes" : "No";
  if (MONEY.has(f)) return formatInr(String(v));
  return String(v);
}

/** Extracted invoices of one document, read-only. Every value shows where it came from. */
export function Invoices({ documentId }: { documentId: string }) {
  const q = useQuery({
    queryKey: ["document-invoices", documentId],
    queryFn: () =>
      unwrap(api.GET("/api/v1/documents/{document_id}/invoices", { params: { path: { document_id: documentId } } })),
  });
  if (q.isPending) return <Spinner />;
  if (q.error) return <ErrorBanner error={q.error} />;
  if (q.data.length === 0)
    return <p className="text-sm text-slate-500">No invoice, credit note or debit note was found in this file.</p>;
  return (
    <div className="max-h-[70vh] space-y-4 overflow-y-auto">
      <p className="text-xs text-slate-500">
        Extracted by AI and not reviewed yet. Check every value against the page before relying on it.
      </p>
      {q.data.map((inv, i) => (
        <InvoiceCard key={inv.id} inv={inv} index={i + 1} />
      ))}
    </div>
  );
}

function InvoiceCard({ inv, index }: { inv: Invoice; index: number }) {
  const pages = inv.first_page === inv.last_page ? `page ${inv.first_page}` : `pages ${inv.first_page}–${inv.last_page}`;
  const flagged = new Set(inv.flags.map((f) => f.field).filter(Boolean));
  return (
    <article className="rounded-md ring-1 ring-slate-200">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-3 py-2">
        <h3 className="text-sm font-semibold">
          {index}. {show(inv, "doc_type")} {inv.doc_number ?? ""}
        </h3>
        <span className="flex gap-1.5">
          {inv.qr_present && <Badge tone="blue">E-invoice QR</Badge>}
          <span className="text-xs text-slate-500">{pages}</span>
        </span>
      </header>
      {inv.flags.length > 0 && (
        <ul className="space-y-0.5 border-b border-slate-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
          {inv.flags.map((f, j) => (
            <li key={j}>
              <span className="font-medium">{f.code.replaceAll("_", " ").toLowerCase()}</span>
              {f.field && ` · ${f.field}`}
              {f.detail && `: ${f.detail}`}
            </li>
          ))}
        </ul>
      )}
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 px-3 py-2 text-sm">
        {FIELDS.filter(([f]) => ALWAYS.has(f) || inv[f] != null).map(([f, label]) => {
          const ev = inv.field_evidence[f];
          const conf = inv.field_confidence[f];
          const title = ev?.source === "qr" ? "From the e-invoice QR code" : ev?.quote ? `“${ev.quote}” on page ${ev.page}` : undefined;
          return (
            <div key={f} className="contents">
              <dt className="text-slate-500">{label}</dt>
              <dd className="flex items-center gap-1.5 break-all" title={title}>
                <span className={flagged.has(f) ? "font-medium text-amber-800" : undefined}>{show(inv, f)}</span>
                {inv[f] != null && conf && conf !== "high" && <Badge tone="amber">{conf}</Badge>}
                {ev?.source === "qr" && <Badge tone="blue">QR</Badge>}
              </dd>
            </div>
          );
        })}
      </dl>
      {inv.line_items.length > 0 && (
        <div className="overflow-x-auto border-t border-slate-200">
          <table className="w-full text-xs">
            <thead className="bg-slate-50 text-left text-slate-500">
              <tr>
                {["#", "Description", "HSN/SAC", "Qty", "Rate %", "Taxable"].map((h) => (
                  <th key={h} className="px-2 py-1 font-medium">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {inv.line_items.map((ln) => (
                <tr key={ln.line_no} className="border-t border-slate-100">
                  <td className="px-2 py-1">{ln.line_no}</td>
                  <td className="px-2 py-1">{ln.description ?? "—"}</td>
                  <td className="px-2 py-1">{ln.hsn_sac ?? "—"}</td>
                  <td className="px-2 py-1 whitespace-nowrap">
                    {ln.quantity ?? "—"} {ln.unit ?? ""}
                  </td>
                  <td className="px-2 py-1">{ln.gst_rate ?? "—"}</td>
                  <td className="px-2 py-1 whitespace-nowrap">{formatInr(ln.taxable_value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </article>
  );
}
