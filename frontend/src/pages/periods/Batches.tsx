import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, unwrap, type Schemas } from "../../api/client";
import { Badge, Button, ErrorBanner, Modal, Spinner, Table, Td } from "../../components/ui";
import { DOC_STATUS, formatBytes, formatUsd, IN_PROGRESS } from "../../lib/documents";
import { Invoices } from "./Invoices";

type Batch = Schemas["BatchOut"];
type Doc = Schemas["DocumentOut"];
const POLL_MS = 3000;

export function Batches({ periodId, canRetry }: { periodId: string; canRetry: boolean }) {
  const batches = useQuery({
    queryKey: ["batches", periodId],
    queryFn: () =>
      unwrap(api.GET("/api/v1/periods/{period_id}/batches", { params: { path: { period_id: periodId } } })),
    // Keep counts fresh while anything is still being checked.
    refetchInterval: (q) =>
      q.state.data?.some((b) => [...IN_PROGRESS].some((s) => (b.counts[s] ?? 0) > 0)) ? POLL_MS : false,
  });

  if (batches.isPending) return <Spinner />;
  if (batches.error) return <ErrorBanner error={batches.error} />;
  if (batches.data.length === 0) return <p className="text-sm text-slate-500">No documents uploaded for this period yet.</p>;
  return (
    <div className="space-y-6">
      {batches.data.map((b) => (
        <BatchDocuments key={b.id} batch={b} canRetry={canRetry} />
      ))}
    </div>
  );
}

function Counts({ counts }: { counts: Batch["counts"] }) {
  const entries = Object.entries(counts) as [keyof typeof DOC_STATUS, number][];
  return (
    <span className="flex flex-wrap gap-1.5">
      {entries.map(([s, n]) => (
        <Badge key={s} tone={DOC_STATUS[s].tone}>
          {n} {DOC_STATUS[s].label.toLowerCase()}
        </Badge>
      ))}
    </span>
  );
}

function BatchDocuments({ batch, canRetry }: { batch: Batch; canRetry: boolean }) {
  const qc = useQueryClient();
  const [preview, setPreview] = useState<Doc | null>(null);
  const docs = useQuery({
    queryKey: ["batch-documents", batch.id],
    queryFn: () =>
      unwrap(api.GET("/api/v1/batches/{batch_id}/documents", { params: { path: { batch_id: batch.id } } })),
    refetchInterval: (q) => (q.state.data?.some((d) => IN_PROGRESS.has(d.status)) ? POLL_MS : false),
  });
  const retry = useMutation({
    mutationFn: (id: string) =>
      unwrap(api.POST("/api/v1/documents/{document_id}/retry", { params: { path: { document_id: id } } })),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["batch-documents", batch.id] });
      qc.invalidateQueries({ queryKey: ["batches", batch.return_period_id] });
    },
  });

  return (
    <section aria-label={`Batch uploaded ${new Date(batch.created_at).toLocaleString()}`}>
      <header className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-medium text-slate-700">
          Uploaded {new Date(batch.created_at).toLocaleString()} · {formatBytes(batch.total_bytes)}
          {Number(batch.ai_cost_usd) > 0 && (
            <span className="text-slate-500" title="AI cost of reading this batch">
              {" "}
              · AI {formatUsd(batch.ai_cost_usd)}
              {!batch.ai_cost_complete && "+"}
            </span>
          )}
        </h3>
        <Counts counts={batch.counts} />
      </header>
      <ErrorBanner error={docs.error ?? retry.error} />
      <Table head={["File", "Status", "Pages", "Size", "Note", ""]} empty="No files in this batch.">
        {grouped(docs.data ?? []).map((d) => (
          <tr key={d.id} className="hover:bg-slate-50">
            <Td className={d.parent_document_id ? "pl-8" : undefined}>
              <span className="break-all">{d.original_filename}</span>
            </Td>
            <Td>
              <Badge tone={DOC_STATUS[d.status].tone}>{DOC_STATUS[d.status].label}</Badge>
            </Td>
            <Td>{d.page_count ?? "—"}</Td>
            <Td className="whitespace-nowrap">{formatBytes(d.size_bytes)}</Td>
            <Td className="text-xs text-slate-600">
              {d.failure_detail ??
                (d.duplicate_of_id ? "Same file was already uploaded for this GSTIN" : null) ??
                (d.status !== "extracted" && d.pages && d.pages.every((pg) => pg.text_chars === 0)
                  ? "No text layer: will be read from the image"
                  : "")}
            </Td>
            <Td className="space-x-1 whitespace-nowrap text-right">
              {d.page_count != null && (
                <Button variant="ghost" onClick={() => setPreview(d)}>
                  View
                </Button>
              )}
              {d.status !== "rejected" && d.size_bytes != null && (
                <a
                  className="inline-flex rounded-md px-3 py-1.5 text-sm font-medium text-slate-600 hover:bg-slate-100"
                  href={`/api/v1/documents/${d.id}/content`}
                >
                  Download
                </a>
              )}
              {canRetry && (d.status === "failed" || d.status === "duplicate") && (
                <Button variant="secondary" disabled={retry.isPending} onClick={() => retry.mutate(d.id)}>
                  {d.status === "duplicate" ? "Process anyway" : "Retry"}
                </Button>
              )}
            </Td>
          </tr>
        ))}
      </Table>
      <Modal open={preview !== null} title={preview?.original_filename ?? ""} onClose={() => setPreview(null)} wide>
        {preview &&
          (preview.status === "extracted" ? (
            <div className="grid gap-4 lg:grid-cols-2">
              <Pages doc={preview} />
              <Invoices documentId={preview.id} />
            </div>
          ) : (
            <Pages doc={preview} />
          ))}
      </Modal>
    </section>
  );
}

/** Top-level files in upload order, each ZIP followed by the files that came out of it. */
function grouped(docs: Doc[]): Doc[] {
  const byCreated = [...docs].sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id));
  const children = new Map<string, Doc[]>();
  for (const d of byCreated) {
    if (d.parent_document_id) children.set(d.parent_document_id, [...(children.get(d.parent_document_id) ?? []), d]);
  }
  return byCreated
    .filter((d) => !d.parent_document_id)
    .flatMap((d) => [d, ...(children.get(d.id) ?? []).sort((a, b) => a.original_filename.localeCompare(b.original_filename))]);
}

function Pages({ doc }: { doc: Doc }) {
  return (
    <div className="max-h-[70vh] space-y-3 overflow-y-auto">
      {Array.from({ length: doc.page_count ?? 0 }, (_, i) => (
        <figure key={i}>
          <img
            src={`/api/v1/documents/${doc.id}/pages/${i + 1}`}
            alt={`Page ${i + 1} of ${doc.original_filename}`}
            loading="lazy"
            className="w-full ring-1 ring-slate-200"
          />
          <figcaption className="mt-1 text-center text-xs text-slate-500">Page {i + 1}</figcaption>
        </figure>
      ))}
    </div>
  );
}
