import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type DragEvent } from "react";
import { api, ApiError, unwrap } from "../../api/client";
import { Badge, Button } from "../../components/ui";
import { formatBytes } from "../../lib/documents";

const ACCEPT = ".pdf,.jpg,.jpeg,.png,.zip,application/pdf,image/jpeg,image/png,application/zip";
const PARALLEL = 3;

type Row = { key: string; name: string; size: number; state: "waiting" | "uploading" | "done" | "already" | "error"; detail?: string };

/** Drop files → one new batch → upload up to PARALLEL files at a time. Processing happens in the background. */
export function Uploader({ periodId }: { periodId: string }) {
  const qc = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const patch = (key: string, change: Partial<Row>) =>
    setRows((rs) => rs.map((r) => (r.key === key ? { ...r, ...change } : r)));

  async function start(files: File[]) {
    if (files.length === 0 || busy) return;
    setError(null);
    setBusy(true);
    const queue = files.map((f, i) => ({ file: f, key: `${Date.now()}-${i}` }));
    setRows(queue.map(({ file, key }) => ({ key, name: file.name, size: file.size, state: "waiting" })));
    try {
      const batch = await unwrap(
        api.POST("/api/v1/periods/{period_id}/batches", { params: { path: { period_id: periodId } } }),
      );
      qc.invalidateQueries({ queryKey: ["batches", periodId] });
      const next = async (): Promise<void> => {
        const item = queue.shift();
        if (!item) return;
        patch(item.key, { state: "uploading" });
        try {
          const res = await unwrap(
            api.POST("/api/v1/batches/{batch_id}/files", {
              params: { path: { batch_id: batch.id } },
              // The generated type says string (binary); the browser sends the File itself.
              body: { file: item.file as unknown as string },
              bodySerializer: (body) => {
                const fd = new FormData();
                fd.append("file", body.file as unknown as Blob, item.file.name);
                return fd;
              },
            }),
          );
          const n = res.documents.length > 1 ? `${res.documents.length - 1} files from ZIP` : undefined;
          patch(item.key, res.created ? { state: "done", detail: n } : { state: "already", detail: "Already in this batch" });
        } catch (e) {
          patch(item.key, { state: "error", detail: e instanceof ApiError ? e.message : "Upload failed. Check your connection" });
        }
        qc.invalidateQueries({ queryKey: ["batch-documents", batch.id] });
        qc.invalidateQueries({ queryKey: ["batches", periodId] });
        return next();
      };
      await Promise.all(Array.from({ length: Math.min(PARALLEL, files.length) }, next));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not start the upload");
      setRows([]);
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  }

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    void start(Array.from(e.dataTransfer.files));
  };

  return (
    <div className="space-y-3">
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={`rounded-lg border-2 border-dashed px-4 py-8 text-center text-sm ${
          dragging ? "border-brand-600 bg-brand-50" : "border-slate-300"
        }`}
      >
        <p className="text-slate-700">Drop sales invoices here: PDF, JPEG, PNG, or a ZIP of those.</p>
        <p className="mt-1 text-xs text-slate-500">Up to 25 MB per file. Password-protected files can't be read.</p>
        <Button className="mt-3" variant="secondary" disabled={busy} onClick={() => input.current?.click()}>
          Choose files
        </Button>
        <input
          ref={input}
          type="file"
          multiple
          accept={ACCEPT}
          className="hidden"
          aria-label="Choose files to upload"
          onChange={(e) => void start(Array.from(e.target.files ?? []))}
        />
      </div>
      {error && (
        <p role="alert" className="text-sm text-red-700">
          {error}
        </p>
      )}
      {rows.length > 0 && (
        <ul className="divide-y divide-slate-100 text-sm" aria-label="Upload progress">
          {rows.map((r) => (
            <li key={r.key} className="flex items-center justify-between gap-3 py-1.5">
              <span className="truncate">{r.name}</span>
              <span className="flex shrink-0 items-center gap-2 text-xs text-slate-500">
                {r.detail && <span>{r.detail}</span>}
                <span>{formatBytes(r.size)}</span>
                <UploadBadge state={r.state} />
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function UploadBadge({ state }: { state: Row["state"] }) {
  switch (state) {
    case "waiting":
      return <Badge>Waiting</Badge>;
    case "uploading":
      return <Badge tone="blue">Uploading…</Badge>;
    case "done":
      return <Badge tone="green">Uploaded</Badge>;
    case "already":
      return <Badge>Skipped</Badge>;
    case "error":
      return <Badge tone="red">Not uploaded</Badge>;
  }
}
