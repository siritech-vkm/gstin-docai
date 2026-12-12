import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { api, ApiError, unwrap } from "./api/client";
import { Spinner } from "./components/ui";
import { ME_KEY, MeContext } from "./lib/session";
import { LoginPage } from "./pages/LoginPage";
import { SetupPage } from "./pages/SetupPage";

/** Renders the login page, the account-setup page or the app, depending on the session. */
export function AuthGate({ children }: { children: ReactNode }) {
  const me = useQuery({
    queryKey: ME_KEY,
    queryFn: () => unwrap(api.GET("/api/v1/auth/me")),
    retry: false,
    staleTime: 60_000,
  });

  if (me.isPending) return <Spinner />;
  if (me.error) {
    if (me.error instanceof ApiError && me.error.status === 401) return <LoginPage />;
    return <div className="p-8 text-sm text-red-700">Cannot reach the server. Please reload.</div>;
  }
  if (me.data.stage !== "full") return <SetupPage me={me.data} />;
  return <MeContext.Provider value={me.data}>{children}</MeContext.Provider>;
}
