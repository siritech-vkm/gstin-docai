import { Footer, ThemeToggle } from "../layout/AppShell";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api, ApiError, unwrap } from "../api/client";
import { ME_KEY } from "../lib/session";
import { Button, ErrorBanner, Field, Input } from "../components/ui";

export function LoginPage() {
  const qc = useQueryClient();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [needsCode, setNeedsCode] = useState(false);

  const login = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/v1/auth/login", {
          body: { email, password, totp_code: needsCode ? code : null },
        }),
      ),
    onSuccess: (me) => qc.setQueryData(ME_KEY, me),
    onError: (e) => {
      if (e instanceof ApiError && e.code === "MFA_REQUIRED")
        setNeedsCode(true);
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    login.mutate();
  };

  const showError =
    login.error instanceof ApiError && login.error.code === "MFA_REQUIRED"
      ? null
      : login.error;

  return (
    <div className="flex min-h-full flex-col">
      <div className="flex justify-end px-6 py-3">
        <ThemeToggle />
      </div>
      <div className="flex flex-1 items-center justify-center px-4">
        <form
          onSubmit={submit}
          className="w-full max-w-sm rounded-lg bg-white p-6 shadow-sm ring-1 ring-slate-200"
        >
          <h1 className="text-lg font-semibold">Sign in</h1>
          <p className="mb-5 text-sm text-slate-500">
            GSTR-1 preparation workspace
          </p>
          <ErrorBanner error={showError} />
          <div className="space-y-3">
            <Field label="Email">
              <Input
                type="email"
                autoComplete="username"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </Field>
            <Field label="Password">
              <Input
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </Field>
            {needsCode && (
              <Field
                label="Authenticator code"
                hint="6-digit code from your authenticator app"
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
            )}
            <Button type="submit" className="w-full" disabled={login.isPending}>
              {login.isPending ? "Signing in…" : "Sign in"}
            </Button>
          </div>
        </form>
      </div>
      <Footer />
    </div>
  );
}
