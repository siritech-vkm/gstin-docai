import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api, unwrap, type Schemas } from "../api/client";
import { useMe } from "../lib/session";
import { Badge, Button, Card, ErrorBanner, Field, Input, Modal, PageHeader, Select, Spinner, Table, Td } from "../components/ui";

type User = Schemas["UserOut"];
type Role = User["role"];
const ROLES: { value: Role; label: string; note: string }[] = [
  { value: "admin", label: "Firm Admin", note: "Everything, including users. Requires 2FA." },
  { value: "preparer", label: "Preparer", note: "Manages clients and prepares returns." },
  { value: "reviewer", label: "Reviewer", note: "Reviews and approves returns. Requires 2FA." },
  { value: "auditor", label: "Auditor", note: "Read-only, plus the audit log." },
];
const roleLabel = (r: string) => ROLES.find((x) => x.value === r)?.label ?? r;

export function UsersPage() {
  const me = useMe();
  const qc = useQueryClient();
  const [creating, setCreating] = useState(false);
  const [resetting, setResetting] = useState<User | null>(null);
  const users = useQuery({ queryKey: ["users"], queryFn: () => unwrap(api.GET("/api/v1/users")) });
  const refresh = () => qc.invalidateQueries({ queryKey: ["users"] });

  const update = useMutation({
    mutationFn: ({ u, body }: { u: User; body: Omit<Schemas["UserUpdateIn"], "version"> }) =>
      unwrap(api.PATCH("/api/v1/users/{user_id}", { params: { path: { user_id: u.id } }, body: { ...body, version: u.version } })),
    onSettled: refresh,
  });
  const resetMfa = useMutation({
    mutationFn: (u: User) => unwrap(api.POST("/api/v1/users/{user_id}/reset-mfa", { params: { path: { user_id: u.id } } })),
    onSettled: refresh,
  });

  return (
    <>
      <PageHeader title="Users" subtitle="People in your firm and what they can do" actions={<Button onClick={() => setCreating(true)}>Add user</Button>} />
      <Card>
        <ErrorBanner error={users.error ?? update.error ?? resetMfa.error} />
        {users.isPending ? (
          <Spinner />
        ) : (
          <Table head={["Name", "Email", "Role", "2FA", "Last sign-in", "Status", ""]}>
            {(users.data ?? []).map((u) => (
              <tr key={u.id}>
                <Td className="font-medium">
                  {u.name}
                  {u.id === me.user_id && <span className="ml-1 text-xs text-slate-500">(you)</span>}
                </Td>
                <Td>{u.email}</Td>
                <Td>
                  <Select
                    value={u.role}
                    disabled={update.isPending}
                    onChange={(e) => update.mutate({ u, body: { role: e.target.value as Role } })}
                    className="w-36"
                  >
                    {ROLES.map((r) => (
                      <option key={r.value} value={r.value}>
                        {r.label}
                      </option>
                    ))}
                  </Select>
                </Td>
                <Td>{u.mfa_enabled ? <Badge tone="green">On</Badge> : <Badge>Off</Badge>}</Td>
                <Td className="text-slate-600">{u.last_login_at ? new Date(u.last_login_at).toLocaleString("en-IN") : "Never"}</Td>
                <Td>
                  {!u.is_active ? <Badge>Inactive</Badge> : u.must_change_password ? <Badge tone="amber">Pending setup</Badge> : <Badge tone="green">Active</Badge>}
                </Td>
                <Td className="space-x-1 text-right whitespace-nowrap">
                  <Button variant="ghost" onClick={() => setResetting(u)}>
                    Reset password
                  </Button>
                  {u.mfa_enabled && (
                    <Button
                      variant="ghost"
                      onClick={() => confirm(`Reset 2FA for ${u.name}? They must enrol again at next sign-in.`) && resetMfa.mutate(u)}
                    >
                      Reset 2FA
                    </Button>
                  )}
                  {u.id !== me.user_id && (
                    <Button variant={u.is_active ? "danger" : "secondary"} onClick={() => update.mutate({ u, body: { is_active: !u.is_active } })}>
                      {u.is_active ? "Deactivate" : "Reactivate"}
                    </Button>
                  )}
                </Td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
      <Modal open={creating} title="Add user" onClose={() => setCreating(false)}>
        <CreateUser onDone={() => { setCreating(false); refresh(); }} />
      </Modal>
      <Modal open={resetting !== null} title={`Reset password · ${resetting?.name ?? ""}`} onClose={() => setResetting(null)}>
        {resetting && <ResetPassword user={resetting} onDone={() => { setResetting(null); refresh(); }} />}
      </Modal>
    </>
  );
}

function CreateUser({ onDone }: { onDone: () => void }) {
  const [v, setV] = useState({ name: "", email: "", role: "preparer" as Role, initial_password: "" });
  const create = useMutation({ mutationFn: () => unwrap(api.POST("/api/v1/users", { body: v })), onSuccess: onDone });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate();
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <ErrorBanner error={create.error} />
      <Field label="Name">
        <Input required value={v.name} onChange={(e) => setV({ ...v, name: e.target.value })} />
      </Field>
      <Field label="Email">
        <Input type="email" required value={v.email} onChange={(e) => setV({ ...v, email: e.target.value })} />
      </Field>
      <Field label="Role" hint={ROLES.find((r) => r.value === v.role)?.note}>
        <Select value={v.role} onChange={(e) => setV({ ...v, role: e.target.value as Role })}>
          {ROLES.map((r) => (
            <option key={r.value} value={r.value}>
              {r.label}
            </option>
          ))}
        </Select>
      </Field>
      <Field label="Initial password" hint="Share it securely. They must change it at first sign-in.">
        <Input type="password" autoComplete="new-password" minLength={12} required value={v.initial_password} onChange={(e) => setV({ ...v, initial_password: e.target.value })} />
      </Field>
      <div className="flex justify-end">
        <Button type="submit" disabled={create.isPending}>
          Create user
        </Button>
      </div>
    </form>
  );
}

function ResetPassword({ user, onDone }: { user: User; onDone: () => void }) {
  const [pw, setPw] = useState("");
  const reset = useMutation({
    mutationFn: () => unwrap(api.POST("/api/v1/users/{user_id}/reset-password", { params: { path: { user_id: user.id } }, body: { new_password: pw } })),
    onSuccess: onDone,
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    reset.mutate();
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <ErrorBanner error={reset.error} />
      <p className="text-sm text-slate-600">Signs {roleLabel(user.role).toLowerCase()} {user.name} out everywhere. They must choose a new password at next sign-in.</p>
      <Field label="Temporary password">
        <Input type="password" autoComplete="new-password" minLength={12} required value={pw} onChange={(e) => setPw(e.target.value)} />
      </Field>
      <div className="flex justify-end">
        <Button type="submit" disabled={reset.isPending}>
          Reset password
        </Button>
      </div>
    </form>
  );
}
