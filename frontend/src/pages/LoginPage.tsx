import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api, ApiError, unwrap } from "../api/client";
import { Button, ErrorBanner, Field, Input } from "../components/ui";
import { Footer, ThemeToggle } from "../layout/AppShell";
import { ME_KEY } from "../lib/session";

type Method = "app" | "sms";
type Challenge = { methods: Method[]; phoneHint?: string };

const FIRM_KEY = "lastFirmCode"; // remembered per browser: people sign in to the same firm

function rememberedFirm(): string {
  try {
    return localStorage.getItem(FIRM_KEY) ?? "";
  } catch {
    return "";
  }
}

function challengeOf(e: unknown): Challenge | null {
  if (!(e instanceof ApiError) || e.code !== "MFA_REQUIRED") return null;
  const d = (e.details ?? {}) as { methods?: Method[]; phone_hint?: string };
  return { methods: d.methods ?? ["app"], phoneHint: d.phone_hint };
}

export function LoginPage() {
  const qc = useQueryClient();
  const [firmCode, setFirmCode] = useState(rememberedFirm);
  const [login, setLogin] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [challenge, setChallenge] = useState<Challenge | null>(null);
  const [method, setMethod] = useState<Method>("app");
  const [smsSent, setSmsSent] = useState(false);

  const signIn = useMutation({
    mutationFn: (opts: { sendSms?: boolean }) =>
      unwrap(
        api.POST("/api/v1/auth/login", {
          body: {
            firm_code: firmCode,
            login,
            password,
            totp_code: challenge && method === "app" && !opts.sendSms ? code : null,
            sms_code: challenge && method === "sms" && !opts.sendSms ? code : null,
            send_sms: !!opts.sendSms,
          },
        }),
      ),
    onSuccess: (me) => {
      try {
        localStorage.setItem(FIRM_KEY, firmCode.trim().toLowerCase());
      } catch {
        // storage unavailable: nothing to remember
      }
      qc.setQueryData(ME_KEY, me);
    },
    onError: (e, opts) => {
      const c = challengeOf(e);
      if (!c) return;
      if (!challenge) {
        setChallenge(c);
        const first = c.methods[0] ?? "app";
        setMethod(first);
        // Only SMS available: send the first code straight away.
        if (c.methods.length === 1 && first === "sms") signIn.mutate({ sendSms: true });
      }
      const sent = ((e as ApiError).details as { sms_sent?: boolean } | null)?.sms_sent;
      if (opts.sendSms && sent) setSmsSent(true);
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setCode((c) => c.trim());
    signIn.mutate({});
  };

  // The second-factor prompt is a normal step, not an error.
  const shownError = challengeOf(signIn.error) ? null : signIn.error;

  return (
    <div className="flex min-h-full flex-col">
      <div className="flex justify-end px-6 py-3">
        <ThemeToggle />
      </div>
      <div className="flex flex-1 items-center justify-center px-4">
        <form onSubmit={submit} className="w-full max-w-sm rounded-lg bg-white p-6 shadow-sm ring-1 ring-slate-200">
          <h1 className="text-lg font-semibold">Sign in</h1>
          <p className="mb-5 text-sm text-slate-500">GSTR-1 preparation workspace</p>
          <ErrorBanner error={shownError} />
          <div className="space-y-3">
            <Field label="Firm code">
              <Input
                autoComplete="organization"
                required
                disabled={!!challenge}
                value={firmCode}
                onChange={(e) => setFirmCode(e.target.value)}
              />
            </Field>
            <Field label="Login name">
              <Input
                autoComplete="username"
                autoCapitalize="none"
                required
                disabled={!!challenge}
                value={login}
                onChange={(e) => setLogin(e.target.value)}
              />
            </Field>
            <Field label="Password">
              <Input
                type="password"
                autoComplete="current-password"
                required
                disabled={!!challenge}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </Field>
            {challenge && (
              <>
                {challenge.methods.length > 1 && (
                  <div className="flex gap-4 text-sm" role="radiogroup" aria-label="Verification method">
                    {challenge.methods.map((m) => (
                      <label key={m} className="flex items-center gap-1.5">
                        <input
                          type="radio"
                          name="method"
                          checked={method === m}
                          onChange={() => {
                            setMethod(m);
                            setCode("");
                          }}
                        />
                        {m === "app" ? "Authenticator app" : "SMS code"}
                      </label>
                    ))}
                  </div>
                )}
                <Field
                  label={method === "app" ? "Authenticator code" : "SMS code"}
                  hint={
                    method === "app"
                      ? "6-digit code from your authenticator app"
                      : smsSent
                        ? `Sent to ${challenge.phoneHint ?? "your phone"}. It expires in 5 minutes`
                        : `We will text a code to ${challenge.phoneHint ?? "your phone"}`
                  }
                >
                  <Input
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    pattern="\d{6}"
                    maxLength={6}
                    required
                    autoFocus
                    value={code}
                    onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
                  />
                </Field>
                {method === "sms" && (
                  <button
                    type="button"
                    className="text-sm text-brand-700 hover:underline disabled:opacity-50"
                    disabled={signIn.isPending}
                    onClick={() => signIn.mutate({ sendSms: true })}
                  >
                    {smsSent ? "Send a new code" : "Send code"}
                  </button>
                )}
              </>
            )}
            <Button type="submit" className="w-full" disabled={signIn.isPending}>
              {signIn.isPending ? "Signing in…" : challenge ? "Verify" : "Sign in"}
            </Button>
            {challenge && (
              <button
                type="button"
                className="w-full text-center text-xs text-slate-500 hover:underline"
                onClick={() => {
                  setChallenge(null);
                  setSmsSent(false);
                  setCode("");
                  signIn.reset();
                }}
              >
                Start again
              </button>
            )}
          </div>
        </form>
      </div>
      <Footer />
    </div>
  );
}
