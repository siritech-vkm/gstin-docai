export const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export const periodLabel = (y: number, m: number) => `${MONTHS[m - 1]} ${y}`;

/** Default for "open period": last month, or for QRMP filers the last completed quarter. */
export function lastCompletedPeriod(now: Date, quarterly: boolean): [number, number] {
  let y = now.getFullYear();
  let m = now.getMonth(); // previous month, 1-based (0 means December of last year)
  if (quarterly) m = Math.floor(m / 3) * 3;
  if (m === 0) {
    m = 12;
    y -= 1;
  }
  return [y, m];
}
