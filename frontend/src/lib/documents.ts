import type { Schemas } from "../api/client";

export type DocumentStatus = Schemas["DocumentStatus"];
type Tone = "green" | "slate" | "amber" | "red" | "blue";

export const DOC_STATUS: Record<DocumentStatus, { label: string; tone: Tone }> = {
  uploaded: { label: "Checking", tone: "blue" },
  queued: { label: "Waiting to read", tone: "blue" },
  processing: { label: "Reading", tone: "blue" },
  extracted: { label: "Extracted", tone: "green" },
  failed: { label: "Failed", tone: "red" },
  rejected: { label: "Rejected", tone: "red" },
  duplicate: { label: "Duplicate", tone: "amber" },
  expanded: { label: "ZIP", tone: "slate" },
};

/** Statuses the backend is still working on: keep polling while any document is in one. */
export const IN_PROGRESS = new Set<DocumentStatus>(["uploaded", "queued", "processing"]);

/** USD with enough digits to show sub-cent AI costs. */
export function formatUsd(v: string | number): string {
  const n = Number(v);
  return n === 0 ? "$0" : n < 0.01 ? `$${n.toFixed(4)}` : `$${n.toFixed(2)}`;
}

/** Indian digit grouping for rupee amounts; the decimal string from the API is never parsed as a float. */
export function formatInr(v: string | null | undefined): string {
  if (v == null) return "—";
  const neg = v.startsWith("-");
  const [int = "", frac] = (neg ? v.slice(1) : v).split(".");
  const last3 = int.slice(-3);
  const rest = int.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ",");
  return `${neg ? "-" : ""}₹${rest ? `${rest},${last3}` : last3}${frac ? `.${frac}` : ""}`;
}

export function formatBytes(n: number | null | undefined): string {
  if (n == null) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}
