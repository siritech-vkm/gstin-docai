import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api, unwrap, type Schemas } from "../api/client";
import {
  Badge,
  ErrorBanner,
  PageHeader,
  Spinner,
  Table,
  Td,
} from "../components/ui";

type Period = Schemas["PeriodProgress"];
const POLL_MS = 5000;
const MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];

function Stat({
  label,
  value,
  tone,
  hint,
}: {
  label: string;
  value: number;
  tone: string;
  hint: string;
}) {
  return (
    <div className="rounded-lg bg-white p-4 ring-1 ring-slate-200" title={hint}>
      <div className="text-xs font-medium tracking-wide text-slate-500 uppercase">
        {label}
      </div>
      <div className={`mt-1 text-3xl font-semibold ${tone}`}>
        {value.toLocaleString("en-IN")}
      </div>
      <div className="mt-1 text-xs text-slate-500">{hint}</div>
    </div>
  );
}

function ProgressBar({ p }: { p: Period }) {
  if (p.total === 0) return null;
  const pct = (n: number) => `${(n / p.total) * 100}%`;
  return (
    <div
      className="flex h-2 w-40 overflow-hidden rounded-full bg-slate-100"
      role="img"
      aria-label={`${p.completed} of ${p.total} completed, ${p.in_flight} in flight, ${p.attention} need attention`}
    >
      <div className="bg-green-600" style={{ width: pct(p.completed) }} />
      <div className="bg-blue-500" style={{ width: pct(p.in_flight) }} />
      <div className="bg-amber-500" style={{ width: pct(p.attention) }} />
    </div>
  );
}

export function DashboardPage() {
  const q = useQuery({
    queryKey: ["dashboard"],
    queryFn: () => unwrap(api.GET("/api/v1/dashboard")),
    refetchInterval: (query) =>
      (query.state.data?.in_flight ?? 0) > 0 ? POLL_MS : false,
  });

  return (
    <div className="space-y-6">
      <PageHeader
        title="Dashboard"
        subtitle="Documents across all clients and return periods"
      />
      {q.isPending ? (
        <Spinner />
      ) : q.error ? (
        <ErrorBanner error={q.error} />
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Stat
              label="Documents"
              value={q.data.total}
              tone="text-slate-900"
              hint="All uploaded files"
            />
            <Stat
              label="Completed"
              value={q.data.completed}
              tone="text-green-700"
              hint="Extracted, ready for review"
            />
            <Stat
              label="In flight"
              value={q.data.in_flight}
              tone="text-blue-700"
              hint="Being checked or read"
            />
            <Stat
              label="Need attention"
              value={q.data.attention}
              tone="text-amber-700"
              hint="Failed, rejected or duplicate"
            />
          </div>
          <section aria-labelledby="periods-heading" className="space-y-2">
            <h2
              id="periods-heading"
              className="text-sm font-semibold text-slate-700"
            >
              Recent return periods
            </h2>
            <Table
              head={[
                "Client",
                "GSTIN",
                "Period",
                "Progress",
                "Completed",
                "In flight",
                "Attention",
                "Last activity",
              ]}
              empty="Nothing uploaded yet. Open a client's return period to upload invoices."
            >
              {q.data.periods.map((p) => (
                <tr key={p.period_id} className="hover:bg-slate-50">
                  <Td>
                    <Link
                      className="font-medium text-brand-700 hover:underline"
                      to={`/clients/${p.client_id}`}
                    >
                      {p.client_name}
                    </Link>
                  </Td>
                  <Td className="font-mono text-xs">{p.gstin}</Td>
                  <Td>
                    <Link
                      className="text-brand-700 hover:underline"
                      to={`/periods/${p.period_id}`}
                    >
                      {p.return_type} · {MONTHS[p.month - 1]} {p.year}
                    </Link>
                  </Td>
                  <Td>
                    <ProgressBar p={p} />
                  </Td>
                  <Td>{p.completed}</Td>
                  <Td>
                    {p.in_flight > 0 ? (
                      <Badge tone="blue">{p.in_flight}</Badge>
                    ) : (
                      0
                    )}
                  </Td>
                  <Td>
                    {p.attention > 0 ? (
                      <Badge tone="amber">{p.attention}</Badge>
                    ) : (
                      0
                    )}
                  </Td>
                  <Td className="whitespace-nowrap text-xs text-slate-500">
                    {new Date(p.last_activity).toLocaleString()}
                  </Td>
                </tr>
              ))}
            </Table>
          </section>
        </>
      )}
    </div>
  );
}
