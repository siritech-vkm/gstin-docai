import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { api, unwrap, type Schemas } from "../../api/client";
import { Badge, Button, ErrorBanner, Select } from "../../components/ui";
import { lastCompletedPeriod, MONTHS, periodLabel } from "../../lib/periods";

/** Return periods of one GST registration, with an "open period" control. */
export function RegistrationPeriods({ registration, writable }: { registration: Schemas["RegistrationOut"]; writable: boolean }) {
  const qc = useQueryClient();
  const key = ["periods", registration.id];
  const quarterly = registration.filing_frequency === "quarterly";

  const [now] = useState(() => new Date());
  const [year, setYear] = useState(() => lastCompletedPeriod(now, quarterly)[0]);
  const [month, setMonth] = useState(() => lastCompletedPeriod(now, quarterly)[1]);

  const periods = useQuery({
    queryKey: key,
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/registrations/{registration_id}/periods", {
          params: { path: { registration_id: registration.id } },
        }),
      ),
  });
  const create = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/v1/registrations/{registration_id}/periods", {
          params: { path: { registration_id: registration.id } },
          body: { year, month },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: key }),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate();
  };

  const years = Array.from({ length: now.getFullYear() - 2017 + 1 }, (_, i) => now.getFullYear() - i);
  const months = quarterly ? [3, 6, 9, 12] : [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];

  return (
    <div className="space-y-3">
      <ErrorBanner error={periods.error ?? create.error} />
      <div className="flex flex-wrap gap-2">
        {(periods.data ?? []).map((p) => (
          <Link
            key={p.id}
            to={`/periods/${p.id}`}
            className="rounded-md bg-white px-2.5 py-1 text-sm ring-1 ring-slate-200 hover:bg-brand-50 hover:ring-brand-600"
          >
            GSTR-1 · {periodLabel(p.year, p.month)} <Badge tone="blue">{p.status}</Badge>
          </Link>
        ))}
        {periods.data?.length === 0 && <span className="text-sm text-slate-500">No return periods opened yet.</span>}
      </div>
      {writable && registration.is_active && (
        <form onSubmit={submit} className="flex items-center gap-2">
          <Select value={month} onChange={(e) => setMonth(Number(e.target.value))} className="w-28">
            {months.map((m) => (
              <option key={m} value={m}>
                {MONTHS[m - 1]}
              </option>
            ))}
          </Select>
          <Select value={year} onChange={(e) => setYear(Number(e.target.value))} className="w-28">
            {years.map((y) => (
              <option key={y} value={y}>
                {y}
              </option>
            ))}
          </Select>
          <Button type="submit" variant="secondary" disabled={create.isPending}>
            Open GSTR-1 period
          </Button>
          {quarterly && <span className="text-xs text-slate-500">QRMP: quarter-end months only (IFF not supported yet)</span>}
        </form>
      )}
    </div>
  );
}
