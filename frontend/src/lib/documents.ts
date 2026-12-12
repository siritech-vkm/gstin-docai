import type { Schemas } from "../api/client";

export type DocumentStatus = Schemas["DocumentStatus"];
type Tone = "green" | "slate" | "amber" | "red" | "blue";

export const DOC_STATUS: Record<DocumentStatus, { label: string; tone: Tone }> = {
  uploaded: { label: "Checking", tone: "blue" },
  queued: { label: "Ready for extraction", tone: "green" },
  failed: { label: "Failed", tone: "red" },
  rejected: { label: "Rejected", tone: "red" },
  duplicate: { label: "Duplicate", tone: "amber" },
  expanded: { label: "ZIP", tone: "slate" },
};

/** Statuses the backend is still working on: keep polling while any document is in one. */
export const IN_PROGRESS = new Set<DocumentStatus>(["uploaded"]);

export function formatBytes(n: number | null | undefined): string {
  if (n == null) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}
