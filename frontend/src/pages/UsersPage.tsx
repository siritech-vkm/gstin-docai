import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { type Schemas } from "../api/client";
import { ownFirm, type User, type UserOps, type UserUpdate } from "../lib/userOps";
import { Badge, Button, Card, ErrorBanner, Field, Input, Modal, PageHeader, Select, Spinner, Table, Td } from "../components/ui";
import { useMe } from "../lib/session";

type Role = User["role"];
type Security = Schemas["FirmSecurityOut"];

const ROLES: { value: Role; label: string; note: string }[] = [
  { value: "admin", label: "Firm Admin", note: "Everything, including users. Always needs 2FA." },
  { value: "preparer", label: "Preparer", note: "Manages clients and prepares returns." },
  { value: "reviewer", label: "Reviewer", note: "Reviews and approves returns. Always needs 2FA." },
  { value: "auditor", label: "Auditor", note: "Read-only, plus the audit log." },
];
const roleLabel = (r: string) => ROLES.find((x) => x.value === r)?.label ?? r;
const PHONE_RE = "\\+[1-9][0-9]{7,14}";

export function UsersPage() {
  return (
    <>
      <PageHeader title="Users" subtitle="Logins in your firm, their phones and what they can do" />
      <FirmUsers ops={ownFirm} />
    </>
  );
}

export function FirmUsers({ ops }: { ops: UserOps }) {
  const me = useMe();
  const qc = useQueryClient();
  const [creating, setCreating] = useState(false);
  const [resetting, setResetting] = useState<User | null>(null);
  const [phoneFor, setPhoneFor] = useState<User | null>(null);
  const users = useQuery({ queryKey: ops.key, queryFn: ops.list });
  const refresh = () => qc.invalidateQueries({ queryKey: ops.key });

  const update = useMutation({
    mutationFn: ({ u, body }: { u: User; body: UserUpdate }) => ops.update(u, body),
    onSettled: refresh,
  });
  const resetMfa = useMutation({ mutationFn: ops.resetMfa, onSettled: refresh });

  return (
    <div className="space-y-6">
      <SecuritySettings ops={ops} />
      <Card>
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-sm font-semibold text-slate-700">Logins</h2>
          <Button onClick={() => setCreating(true)}>Add login</Button>
        </div>
        <ErrorBanner error={users.error ?? update.error ?? resetMfa.error} />
        {users.isPending ? (
          <Spinner />
        ) : (
          <Table head={["Login", "Name", "Email", "Phone", "Role", "App 2FA", "Last sign-in", "Status", ""]}>
            {(users.data ?? []).map((u) => (
              <tr key={u.id}>
                <Td className="font-mono text-xs">
                  {u.login}
                  {u.id === me.user_id && <span className="ml-1 font-sans text-slate-500">(you)</span>}
                </Td>
                <Td className="font-medium">{u.name}</Td>
                <Td>{u.email}</Td>
                <Td>
                  <button className="text-brand-700 hover:underline" onClick={() => setPhoneFor(u)}>
                    {u.phone ?? "Add"}
                  </button>
                </Td>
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
                  {!u.is_active ? (
                    <Badge>Inactive</Badge>
                  ) : u.must_change_password ? (
                    <Badge tone="amber">Pending setup</Badge>
                  ) : (
                    <Badge tone="green">Active</Badge>
                  )}
                </Td>
                <Td className="space-x-1 text-right whitespace-nowrap">
                  <Button variant="ghost" onClick={() => setResetting(u)}>
                    Reset password
                  </Button>
                  {u.mfa_enabled && (
                    <Button
                      variant="ghost"
                      onClick={() => confirm(`Reset app 2FA for ${u.login}? They must enrol again at next sign-in.`) && resetMfa.mutate(u)}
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
      <Modal open={creating} title="Add login" onClose={() => setCreating(false)}>
        <CreateUser
          ops={ops}
          onDone={() => {
            setCreating(false);
            refresh();
          }}
        />
      </Modal>
      <Modal open={resetting !== null} title={`Reset password · ${resetting?.login ?? ""}`} onClose={() => setResetting(null)}>
        {resetting && (
          <ResetPassword
            ops={ops}
            user={resetting}
            onDone={() => {
              setResetting(null);
              refresh();
            }}
          />
        )}
      </Modal>
      <Modal open={phoneFor !== null} title={`Phone · ${phoneFor?.login ?? ""}`} onClose={() => setPhoneFor(null)}>
        {phoneFor && (
          <EditPhone
            ops={ops}
            user={phoneFor}
            onDone={() => {
              setPhoneFor(null);
              refresh();
            }}
          />
        )}
      </Modal>
    </div>
  );
}

function SecuritySettings({ ops }: { ops: UserOps }) {
  const qc = useQueryClient();
  const key = [...ops.key, "security"];
  const sec = useQuery({ queryKey: key, queryFn: ops.getSecurity });
  const save = useMutation({
    mutationFn: ops.putSecurity,
    onSuccess: (data) => qc.setQueryData(key, data),
  });
  if (sec.isPending) return <Spinner />;
  if (sec.error) return <ErrorBanner error={sec.error} />;
  const s = sec.data;
  return (
    <Card>
      <h2 className="mb-3 text-sm font-semibold text-slate-700">Two-factor sign-in</h2>
      <ErrorBanner error={save.error} />
      <div className="grid gap-4 sm:grid-cols-2">
        <Field
          label="Method"
          hint={
            s.sms_available
              ? "SMS needs a phone on every login that must use 2FA. A login with a phone is asked for an SMS code."
              : "SMS codes are not set up on this server yet."
          }
        >
          <Select
            value={s.mfa_method}
            disabled={save.isPending}
            onChange={(e) => save.mutate({ ...s, mfa_method: e.target.value as Security["mfa_method"] })}
          >
            <option value="app">Authenticator app</option>
            <option value="sms" disabled={!s.sms_available}>
              SMS code
            </option>
            <option value="either" disabled={!s.sms_available}>
              Either (the person chooses)
            </option>
          </Select>
        </Field>
        <Field label="Preparers and auditors" hint="Admins and reviewers always need 2FA.">
          <Select
            value={s.mfa_other_roles}
            disabled={save.isPending}
            onChange={(e) => save.mutate({ ...s, mfa_other_roles: e.target.value as Security["mfa_other_roles"] })}
          >
            <option value="optional">2FA optional</option>
            <option value="required">2FA required</option>
          </Select>
        </Field>
      </div>
    </Card>
  );
}

function CreateUser({ ops, onDone }: { ops: UserOps; onDone: () => void }) {
  const [v, setV] = useState({ login: "", name: "", email: "", phone: "", role: "preparer" as Role, initial_password: "" });
  const create = useMutation({
    mutationFn: () => ops.create({ ...v, phone: v.phone.trim() || null }),
    onSuccess: onDone,
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate();
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <ErrorBanner error={create.error} />
      <Field label="Login name" hint="Unique in the firm. 3-64 characters: a-z, 0-9, dot, hyphen, underscore.">
        <Input
          required
          autoCapitalize="none"
          pattern="[a-zA-Z0-9][a-zA-Z0-9._\-]{2,63}"
          value={v.login}
          onChange={(e) => setV({ ...v, login: e.target.value })}
        />
      </Field>
      <Field label="Name">
        <Input required value={v.name} onChange={(e) => setV({ ...v, name: e.target.value })} />
      </Field>
      <Field label="Email" hint="Several logins may share one email.">
        <Input type="email" required value={v.email} onChange={(e) => setV({ ...v, email: e.target.value })} />
      </Field>
      <Field label="Mobile phone (optional)" hint="International format, for example +919876543210. Used for SMS codes.">
        <Input type="tel" pattern={PHONE_RE} value={v.phone} onChange={(e) => setV({ ...v, phone: e.target.value })} />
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
        <Input
          type="password"
          autoComplete="new-password"
          minLength={12}
          required
          value={v.initial_password}
          onChange={(e) => setV({ ...v, initial_password: e.target.value })}
        />
      </Field>
      <div className="flex justify-end">
        <Button type="submit" disabled={create.isPending}>
          Create login
        </Button>
      </div>
    </form>
  );
}

function EditPhone({ ops, user, onDone }: { ops: UserOps; user: User; onDone: () => void }) {
  const [phone, setPhone] = useState(user.phone ?? "");
  const save = useMutation({
    mutationFn: () => ops.update(user, phone.trim() ? { phone: phone.trim() } : { clear_phone: true }),
    onSuccess: onDone,
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <ErrorBanner error={save.error} />
      <p className="text-sm text-slate-600">Changing the phone signs {user.login} out everywhere. Leave it empty to remove it.</p>
      <Field label="Mobile phone" hint="International format, for example +919876543210.">
        <Input type="tel" pattern={PHONE_RE} value={phone} onChange={(e) => setPhone(e.target.value)} />
      </Field>
      <div className="flex justify-end">
        <Button type="submit" disabled={save.isPending}>
          Save
        </Button>
      </div>
    </form>
  );
}

function ResetPassword({ ops, user, onDone }: { ops: UserOps; user: User; onDone: () => void }) {
  const [pw, setPw] = useState("");
  const reset = useMutation({ mutationFn: () => ops.resetPassword(user, pw), onSuccess: onDone });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    reset.mutate();
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <ErrorBanner error={reset.error} />
      <p className="text-sm text-slate-600">
        Signs {roleLabel(user.role).toLowerCase()} {user.login} out everywhere. They must choose a new password at next sign-in.
      </p>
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
