import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { api, unwrap, type Schemas } from "../../api/client";
import { can, useMe } from "../../lib/session";
import { Badge, Button, Card, ErrorBanner, Field, Input, Modal, PageHeader, Select, Spinner, Table, Td } from "../../components/ui";
import { EINVOICE, REG_TYPE } from "../../lib/labels";
import { useLoginName } from "../../lib/userOps";
import { ClientForm } from "./ClientForm";
import { RegistrationPeriods } from "./RegistrationPeriods";

type Registration = Schemas["RegistrationOut"];

export function ClientDetailPage() {
  const { clientId = "" } = useParams();
  const me = useMe();
  const qc = useQueryClient();
  const writable = can(me, "clients.write");
  const loginName = useLoginName();
  const [editing, setEditing] = useState(false);
  const [addingReg, setAddingReg] = useState(false);
  const [editReg, setEditReg] = useState<Registration | null>(null);
  const [openReg, setOpenReg] = useState<string | null>(null);

  const client = useQuery({
    queryKey: ["client", clientId],
    queryFn: () => unwrap(api.GET("/api/v1/clients/{client_id}", { params: { path: { client_id: clientId } } })),
  });
  const regs = useQuery({
    queryKey: ["registrations", clientId],
    queryFn: () =>
      unwrap(api.GET("/api/v1/clients/{client_id}/registrations", { params: { path: { client_id: clientId } } })),
  });

  const update = useMutation({
    mutationFn: (body: Schemas["ClientUpdateIn"]) =>
      unwrap(api.PATCH("/api/v1/clients/{client_id}", { params: { path: { client_id: clientId } }, body })),
    onSuccess: (c) => {
      qc.setQueryData(["client", clientId], c);
      qc.invalidateQueries({ queryKey: ["clients"] });
      setEditing(false);
    },
  });

  if (client.isPending) return <Spinner />;
  if (client.error) return <ErrorBanner error={client.error} />;
  const c = client.data;

  return (
    <>
      <div className="mb-2 text-sm">
        <Link to="/clients" className="text-slate-500 hover:underline">
          ← Clients
        </Link>
      </div>
      <PageHeader
        title={c.legal_name}
        subtitle={
          <>
            {c.trade_name && <span className="mr-3">{c.trade_name}</span>}
            {c.pan && <span className="font-mono">PAN {c.pan}</span>}
            {loginName(c.created_by) && <span className="ml-3">Created by {loginName(c.created_by)}</span>}
          </>
        }
        actions={
          writable && (
            <>
              <Button
                variant="secondary"
                disabled={update.isPending}
                onClick={() => update.mutate({ ...c, is_active: !c.is_active, version: c.version })}
              >
                {c.is_active ? "Deactivate" : "Reactivate"}
              </Button>
              <Button variant="secondary" onClick={() => setEditing(true)}>
                Edit details
              </Button>
            </>
          )
        }
      />
      {!editing && <ErrorBanner error={update.error} />}

      <div className="grid gap-5">
        <Card title="Details">
          <dl className="grid grid-cols-3 gap-x-6 gap-y-3 text-sm">
            <Detail label="Status">{c.is_active ? <Badge tone="green">Active</Badge> : <Badge>Inactive</Badge>}</Detail>
            <Detail label="Address">{c.address}</Detail>
            <Detail label="Contact">
              {[c.contact_name, c.contact_email, c.contact_phone].filter(Boolean).join(" · ") || null}
            </Detail>
          </dl>
        </Card>

        <Card
          title="GST registrations"
          actions={writable && <Button onClick={() => setAddingReg(true)}>Add GSTIN</Button>}
        >
          <ErrorBanner error={regs.error} />
          <Table head={["GSTIN", "State", "Type", "Filing", "E-invoice policy", "Status", ""]} empty="No GST registrations yet.">
            {(regs.data ?? []).flatMap((r) => [
              <tr key={r.id} className="hover:bg-slate-50">
                <Td className="font-mono">{r.gstin}</Td>
                <Td>{r.state_code}</Td>
                <Td>{REG_TYPE[r.registration_type]}</Td>
                <Td>{r.filing_frequency === "monthly" ? "Monthly" : "Quarterly (QRMP)"}</Td>
                <Td>
                  {r.einvoice_policy ? EINVOICE[r.einvoice_policy] : <Badge tone="amber">Not set</Badge>}
                </Td>
                <Td>{r.is_active ? <Badge tone="green">Active</Badge> : <Badge>Inactive</Badge>}</Td>
                <Td className="space-x-1 text-right whitespace-nowrap">
                  <Button variant="ghost" onClick={() => setOpenReg(openReg === r.id ? null : r.id)}>
                    {openReg === r.id ? "Hide periods" : "Return periods"}
                  </Button>
                  {writable && (
                    <Button variant="ghost" onClick={() => setEditReg(r)}>
                      Edit
                    </Button>
                  )}
                </Td>
              </tr>,
              openReg === r.id && (
                <tr key={`${r.id}-periods`}>
                  <td colSpan={7} className="bg-slate-50 px-6 py-3">
                    <RegistrationPeriods registration={r} writable={writable} />
                  </td>
                </tr>
              ),
            ])}
          </Table>
        </Card>
      </div>

      <Modal open={editing} title="Edit client" onClose={() => setEditing(false)}>
        <ClientForm
          initial={c}
          submitLabel="Save changes"
          pending={update.isPending}
          error={update.error}
          onSubmit={(v) => update.mutate({ ...v, is_active: c.is_active, version: c.version })}
        />
      </Modal>
      <Modal open={addingReg} title="Add GST registration" onClose={() => setAddingReg(false)}>
        <RegistrationForm clientId={clientId} onDone={() => setAddingReg(false)} />
      </Modal>
      <Modal open={editReg !== null} title={`Edit ${editReg?.gstin ?? ""}`} onClose={() => setEditReg(null)}>
        {editReg && <RegistrationForm clientId={clientId} existing={editReg} onDone={() => setEditReg(null)} />}
      </Modal>
    </>
  );
}

function Detail({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-slate-500">{label}</dt>
      <dd className="mt-0.5">{children ?? "—"}</dd>
    </div>
  );
}

function RegistrationForm({
  clientId,
  existing,
  onDone,
}: {
  clientId: string;
  existing?: Registration;
  onDone: () => void;
}) {
  const qc = useQueryClient();
  const [gstin, setGstin] = useState("");
  const [type, setType] = useState(existing?.registration_type ?? "regular");
  const [freq, setFreq] = useState(existing?.filing_frequency ?? "monthly");
  const [policy, setPolicy] = useState<string>(existing?.einvoice_policy ?? "");
  const [active, setActive] = useState(existing?.is_active ?? true);

  const save = useMutation({
    mutationFn: () => {
      const einvoice_policy = (policy || null) as Registration["einvoice_policy"];
      if (existing) {
        return unwrap(
          api.PATCH("/api/v1/registrations/{registration_id}", {
            params: { path: { registration_id: existing.id } },
            body: { version: existing.version, registration_type: type, filing_frequency: freq, einvoice_policy, is_active: active },
          }),
        );
      }
      return unwrap(
        api.POST("/api/v1/clients/{client_id}/registrations", {
          params: { path: { client_id: clientId } },
          body: { gstin: gstin.trim().toUpperCase(), registration_type: type, filing_frequency: freq, einvoice_policy },
        }),
      );
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["registrations", clientId] });
      onDone();
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };

  return (
    <form onSubmit={submit} className="space-y-3">
      <ErrorBanner error={save.error} />
      {!existing && (
        <Field label="GSTIN *" hint="Checked for format, check digit, state code and the client's PAN">
          <Input
            required
            minLength={15}
            maxLength={15}
            className="font-mono uppercase"
            value={gstin}
            onChange={(e) => setGstin(e.target.value)}
          />
        </Field>
      )}
      <div className="grid grid-cols-2 gap-3">
        <Field label="Registration type">
          <Select value={type} onChange={(e) => setType(e.target.value as typeof type)}>
            {Object.entries(REG_TYPE).map(([v, l]) => (
              <option key={v} value={v}>
                {l}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="GSTR-1 filing">
          <Select value={freq} onChange={(e) => setFreq(e.target.value as typeof freq)}>
            <option value="monthly">Monthly</option>
            <option value="quarterly">Quarterly (QRMP)</option>
          </Select>
        </Field>
      </div>
      <Field
        label="E-invoice policy"
        hint="E-invoiced B2B invoices are auto-populated in GSTR-1 from the IRP. Must be set before a return can be generated."
      >
        <Select value={policy} onChange={(e) => setPolicy(e.target.value)}>
          <option value="">Not decided yet</option>
          {Object.entries(EINVOICE).map(([v, l]) => (
            <option key={v} value={v}>
              {l}
            </option>
          ))}
        </Select>
      </Field>
      {existing && (
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} /> Active
        </label>
      )}
      <div className="flex justify-end">
        <Button type="submit" disabled={save.isPending}>
          {existing ? "Save" : "Add registration"}
        </Button>
      </div>
    </form>
  );
}
