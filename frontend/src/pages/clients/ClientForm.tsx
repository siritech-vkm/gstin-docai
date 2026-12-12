import { useState, type FormEvent } from "react";
import type { Schemas } from "../../api/client";
import { Button, ErrorBanner, Field, Input } from "../../components/ui";

export type ClientFields = Schemas["ClientCreateIn"];

const EMPTY: ClientFields = {
  legal_name: "",
  trade_name: "",
  pan: "",
  address: "",
  contact_name: "",
  contact_email: "",
  contact_phone: "",
};

/** Shared by create and edit. Blank optional fields are sent as "" and stored as null by the API. */
export function ClientForm({
  initial,
  submitLabel,
  pending,
  error,
  onSubmit,
}: {
  initial?: Partial<ClientFields>;
  submitLabel: string;
  pending: boolean;
  error: unknown;
  onSubmit: (v: ClientFields) => void;
}) {
  const [v, setV] = useState<ClientFields>({ ...EMPTY, ...strip(initial) });
  const set = (k: keyof ClientFields) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    onSubmit({ ...v, pan: v.pan?.toUpperCase() });
  };

  return (
    <form onSubmit={submit} className="space-y-3">
      <ErrorBanner error={error} />
      <Field label="Legal name *">
        <Input required maxLength={200} value={v.legal_name} onChange={set("legal_name")} />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Trade name">
          <Input maxLength={200} value={v.trade_name ?? ""} onChange={set("trade_name")} />
        </Field>
        <Field label="PAN" hint="Every GSTIN of this client must contain it">
          <Input
            maxLength={10}
            pattern="[A-Za-z]{5}[0-9]{4}[A-Za-z]"
            className="font-mono uppercase"
            value={v.pan ?? ""}
            onChange={set("pan")}
          />
        </Field>
      </div>
      <Field label="Registered address">
        <Input maxLength={1000} value={v.address ?? ""} onChange={set("address")} />
      </Field>
      <div className="grid grid-cols-3 gap-3">
        <Field label="Contact name">
          <Input maxLength={200} value={v.contact_name ?? ""} onChange={set("contact_name")} />
        </Field>
        <Field label="Contact email">
          <Input type="email" value={v.contact_email ?? ""} onChange={set("contact_email")} />
        </Field>
        <Field label="Contact phone">
          <Input maxLength={20} value={v.contact_phone ?? ""} onChange={set("contact_phone")} />
        </Field>
      </div>
      <div className="flex justify-end">
        <Button type="submit" disabled={pending}>
          {submitLabel}
        </Button>
      </div>
    </form>
  );
}

function strip(o?: Partial<ClientFields>): Partial<ClientFields> {
  if (!o) return {};
  return Object.fromEntries(Object.entries(o).map(([k, val]) => [k, val ?? ""])) as Partial<ClientFields>;
}
