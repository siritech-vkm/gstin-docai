import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";
import { api, unwrap } from "../../api/client";
import { Card, ErrorBanner, PageHeader, Spinner } from "../../components/ui";
import { periodLabel } from "../../lib/periods";
import { can, useMe } from "../../lib/session";
import { Batches } from "./Batches";
import { Uploader } from "./Uploader";

/** One GSTR-1 return period: upload documents and follow their processing. */
export function PeriodPage() {
  const { periodId = "" } = useParams();
  const me = useMe();

  const period = useQuery({
    queryKey: ["period", periodId],
    queryFn: () => unwrap(api.GET("/api/v1/periods/{period_id}", { params: { path: { period_id: periodId } } })),
  });
  const registrationId = period.data?.registration_id;
  const registration = useQuery({
    queryKey: ["registration", registrationId],
    enabled: Boolean(registrationId),
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/registrations/{registration_id}", {
          params: { path: { registration_id: registrationId ?? "" } },
        }),
      ),
  });
  const clientId = registration.data?.client_id;
  const client = useQuery({
    queryKey: ["client", clientId],
    enabled: Boolean(clientId),
    queryFn: () => unwrap(api.GET("/api/v1/clients/{client_id}", { params: { path: { client_id: clientId ?? "" } } })),
  });

  if (period.isPending) return <Spinner />;
  if (period.error) return <ErrorBanner error={period.error} />;
  const p = period.data;

  return (
    <>
      <div className="mb-2 text-sm">
        {clientId ? (
          <Link to={`/clients/${clientId}`} className="text-slate-500 hover:underline">
            ← {client.data?.legal_name ?? "Client"}
          </Link>
        ) : (
          <Link to="/clients" className="text-slate-500 hover:underline">
            ← Clients
          </Link>
        )}
      </div>
      <PageHeader
        title={`GSTR-1 · ${periodLabel(p.year, p.month)}`}
        subtitle={registration.data && <span className="font-mono">{registration.data.gstin}</span>}
      />
      <div className="grid gap-5">
        {can(me, "documents.write") && (
          <Card title="Upload documents">
            <Uploader periodId={p.id} />
          </Card>
        )}
        <Card title="Documents">
          <Batches periodId={p.id} canRetry={can(me, "documents.write")} />
        </Card>
      </div>
    </>
  );
}
