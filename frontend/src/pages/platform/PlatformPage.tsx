import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { api, unwrap, type Schemas } from "../../api/client";
import { Badge, Button, Card, ErrorBanner, Field, Input, Modal, PageHeader, Spinner, Table, Td } from "../../components/ui";
import { platformFirm } from "../../lib/userOps";
import { FirmUsers } from "../UsersPage";

const FIRMS_KEY = ["platform", "firms"];
const METHOD_LABEL: Record<string, string> = { app: "Authenticator app", sms: "SMS", either: "App or SMS" };

function useFirms() {
  return useQuery({ queryKey: FIRMS_KEY, queryFn: () => unwrap(api.GET("/api/v1/platform/firms")) });
}

export function PlatformFirmsPage() {
  const firms = useFirms();
  const [creating, setCreating] = useState(false);
  return (
    <>
      <PageHeader
        title="CA firms"
        subtitle="Platform administration: firms, their logins, phones and 2FA policy"
        actions={<Button onClick={() => setCreating(true)}>Add firm</Button>}
      />
      <Card>
        <ErrorBanner error={firms.error} />
        {firms.isPending ? (
          <Spinner />
        ) : (
          <Table head={["Firm", "Firm code", "2FA method", "Preparers and auditors", "Logins", "Status"]} empty="No firms yet.">
            {(firms.data ?? []).map((f) => (
              <tr key={f.id} className="hover:bg-slate-50">
                <Td>
                  <Link className="font-medium text-brand-700 hover:underline" to={`/platform/firms/${f.id}`}>
                    {f.name}
                  </Link>
                </Td>
                <Td className="font-mono text-xs">{f.slug}</Td>
                <Td>{METHOD_LABEL[f.mfa_method] ?? f.mfa_method}</Td>
                <Td>{f.mfa_other_roles === "required" ? "2FA required" : "2FA optional"}</Td>
                <Td>{f.users}</Td>
                <Td>{f.is_active ? <Badge tone="green">Active</Badge> : <Badge>Inactive</Badge>}</Td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
      <Modal open={creating} title="Add CA firm" onClose={() => setCreating(false)}>
        <CreateFirm onDone={() => setCreating(false)} />
      </Modal>
    </>
  );
}

function CreateFirm({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const [v, setV] = useState<Schemas["FirmCreateIn"]>({
    name: "",
    code: "",
    admin_login: "admin",
    admin_email: "",
    admin_name: "",
    admin_password: "",
  });
  const create = useMutation({
    mutationFn: () => unwrap(api.POST("/api/v1/platform/firms", { body: v })),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: FIRMS_KEY });
      onDone();
    },
  });
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate();
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <ErrorBanner error={create.error} />
      <Field label="Firm name">
        <Input required value={v.name} onChange={set("name")} />
      </Field>
      <Field label="Firm code" hint="Typed at sign-in. 3-63 lowercase letters, digits and hyphens. Cannot be changed later.">
        <Input required pattern="[a-z0-9][a-z0-9\-]{1,61}[a-z0-9]" value={v.code} onChange={set("code")} />
      </Field>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="First admin: login name">
          <Input required value={v.admin_login} onChange={set("admin_login")} />
        </Field>
        <Field label="First admin: name">
          <Input required value={v.admin_name} onChange={set("admin_name")} />
        </Field>
      </div>
      <Field label="First admin: email">
        <Input type="email" required value={v.admin_email} onChange={set("admin_email")} />
      </Field>
      <Field label="First admin: initial password" hint="They must change it and set up 2FA at first sign-in.">
        <Input type="password" autoComplete="new-password" minLength={12} required value={v.admin_password} onChange={set("admin_password")} />
      </Field>
      <div className="flex justify-end">
        <Button type="submit" disabled={create.isPending}>
          Create firm
        </Button>
      </div>
    </form>
  );
}

export function PlatformFirmPage() {
  const { firmId = "" } = useParams();
  const firms = useFirms();
  const ops = useMemo(() => platformFirm(firmId), [firmId]);
  const firm = firms.data?.find((f) => f.id === firmId);
  return (
    <>
      <PageHeader
        title={firm ? firm.name : "Firm"}
        subtitle={firm ? `Firm code ${firm.slug}. Changes here are recorded in this firm's audit log under your login.` : undefined}
        actions={
          <Link className="text-sm text-brand-700 hover:underline" to="/platform">
            All firms
          </Link>
        }
      />
      <FirmUsers ops={ops} />
    </>
  );
}
