import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useDeferredValue, useState } from "react";
import { useSearchParams } from "react-router";
import { Link, useNavigate } from "react-router";
import { api, unwrap, type Schemas } from "../../api/client";
import { can, useMe } from "../../lib/session";
import { Badge, Button, Card, ErrorBanner, Input, Modal, PageHeader, Select, Spinner, Table, Td } from "../../components/ui";
import { ClientForm } from "./ClientForm";

export function ClientsPage() {
  const me = useMe();
  const qc = useQueryClient();
  const navigate = useNavigate();
  // The search lives in the URL, so the header search box and links can open it.
  const [params, setParams] = useSearchParams();
  const q = params.get("q") ?? "";
  const setQ = (v: string) => setParams(v ? { q: v } : {}, { replace: true });
  const deferredQ = useDeferredValue(q);
  const [active, setActive] = useState<"true" | "false" | "">("true");
  const [creating, setCreating] = useState(false);

  const clients = useQuery({
    queryKey: ["clients", deferredQ, active],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/clients", {
          params: { query: { q: deferredQ || undefined, active: active === "" ? undefined : active === "true" } },
        }),
      ),
    placeholderData: keepPreviousData,
  });

  const create = useMutation({
    mutationFn: (body: Schemas["ClientCreateIn"]) => unwrap(api.POST("/api/v1/clients", { body })),
    onSuccess: (c) => {
      qc.invalidateQueries({ queryKey: ["clients"] });
      setCreating(false);
      navigate(`/clients/${c.id}`);
    },
  });

  return (
    <>
      <PageHeader
        title="Clients"
        subtitle="Businesses whose GSTR-1 returns the firm prepares"
        actions={can(me, "clients.write") && <Button onClick={() => setCreating(true)}>New client</Button>}
      />
      <Card>
        <div className="mb-3 flex gap-2">
          <Input placeholder="Search name, trade name, PAN or GSTIN" value={q} onChange={(e) => setQ(e.target.value)} className="w-full max-w-sm" />
          <Select value={active} onChange={(e) => setActive(e.target.value as typeof active)} className="w-36">
            <option value="true">Active</option>
            <option value="false">Inactive</option>
            <option value="">All</option>
          </Select>
        </div>
        <ErrorBanner error={clients.error} />
        {clients.isPending ? (
          <Spinner />
        ) : (
          <Table head={["Legal name", "Trade name", "PAN", "Contact", "Status"]} empty="No clients match.">
            {(clients.data ?? []).map((c) => (
              <tr key={c.id} className="hover:bg-slate-50">
                <Td>
                  <Link to={`/clients/${c.id}`} className="font-medium text-brand-700 hover:underline">
                    {c.legal_name}
                  </Link>
                </Td>
                <Td>{c.trade_name ?? "—"}</Td>
                <Td className="font-mono">{c.pan ?? "—"}</Td>
                <Td>{c.contact_name ?? c.contact_email ?? "—"}</Td>
                <Td>{c.is_active ? <Badge tone="green">Active</Badge> : <Badge>Inactive</Badge>}</Td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
      <Modal open={creating} title="New client" onClose={() => setCreating(false)}>
        <ClientForm submitLabel="Create client" pending={create.isPending} error={create.error} onSubmit={(v) => create.mutate(v)} />
      </Modal>
    </>
  );
}
