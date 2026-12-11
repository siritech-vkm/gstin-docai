import { useMutation, useQueryClient } from "@tanstack/react-query";
import QRCode from "qrcode";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, unwrap } from "../api/client";
import { ME_KEY, useLogout, type Me } from "../lib/session";
import { Button, ErrorBanner, Field, Input } from "../components/ui";

/** First-login steps the backend requires before anything else: new password, then MFA (admin/reviewer). */
export function SetupPage({ me }: { me: Me }) {
  const logout = useLogout();
  return (
    <div className="flex min-h-full items-center justify-center px-4">
      <div className="w-full max-w-md rounded-lg bg-white p-6 shadow-sm ring-1 ring-slate-200">
        {me.stage === "change_password" ? <ChangePassword /> : <EnrolMfa />}
        <button className="mt-4 text-xs text-slate-500 hover:underline" onClick={() => logout.mutate()}>
          Sign out
        </button>
      </div>
    </div>
  );
}

function ChangePassword() {
  const qc = useQueryClient();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const mismatch = confirm.length > 0 && next !== confirm;

  const save = useMutation({
    mutationFn: () =>
      unwrap(api.POST("/api/v1/auth/password", { body: { current_password: current, new_password: next } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ME_KEY }),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!mismatch) save.mutate();
  };

  return (
    <form onSubmit={submit} className="space-y-3">
      <h1 className="text-lg font-semibold">Set a new password</h1>
      <p className="text-sm text-slate-500">Your password was set by an administrator. Choose your own to continue.</p>
      <ErrorBanner error={save.error} />
      <Field label="Current password">
        <Input type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />
      </Field>
      <Field label="New password" hint="At least 12 characters. A passphrase works well.">
        <Input type="password" autoComplete="new-password" required minLength={12} value={next} onChange={(e) => setNext(e.target.value)} />
      </Field>
      <Field label="Confirm new password" hint={mismatch ? "Passwords do not match" : undefined}>
        <Input type="password" autoComplete="new-password" required value={confirm} onChange={(e) => setConfirm(e.target.value)} />
      </Field>
      <Button type="submit" disabled={save.isPending || mismatch} className="w-full">
        Save password
      </Button>
    </form>
  );
}

function EnrolMfa() {
  const qc = useQueryClient();
  const [qr, setQr] = useState<string | null>(null);
  const [code, setCode] = useState("");

  const setup = useMutation({ mutationFn: () => unwrap(api.POST("/api/v1/auth/mfa/setup")) });
  const verify = useMutation({
    mutationFn: () => unwrap(api.POST("/api/v1/auth/mfa/verify", { body: { code } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ME_KEY }),
  });

  // Start enrolment exactly once (StrictMode runs effects twice; two secrets would race).
  const started = useRef(false);
  const { mutate: start } = setup;
  useEffect(() => {
    if (!started.current) {
      started.current = true;
      start();
    }
  }, [start]);
  useEffect(() => {
    if (setup.data) QRCode.toDataURL(setup.data.otpauth_uri, { margin: 1, width: 180 }).then(setQr);
  }, [setup.data]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    verify.mutate();
  };

  return (
    <form onSubmit={submit} className="space-y-3">
      <h1 className="text-lg font-semibold">Set up two-factor authentication</h1>
      <p className="text-sm text-slate-500">
        Your role requires a second factor. Scan this code with an authenticator app (Google Authenticator, Microsoft
        Authenticator, 1Password…), then enter the 6-digit code it shows.
      </p>
      <ErrorBanner error={setup.error ?? verify.error} />
      {qr && <img src={qr} alt="Authenticator QR code" className="mx-auto h-44 w-44" />}
      {setup.data && (
        <p className="text-center font-mono text-xs break-all text-slate-500">
          Can't scan? Enter this key: {setup.data.secret}
        </p>
      )}
      <Field label="6-digit code">
        <Input
          inputMode="numeric"
          autoComplete="one-time-code"
          pattern="\d{6}"
          maxLength={6}
          required
          value={code}
          onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
        />
      </Field>
      <Button type="submit" className="w-full" disabled={verify.isPending || !setup.data}>
        Verify and continue
      </Button>
    </form>
  );
}
