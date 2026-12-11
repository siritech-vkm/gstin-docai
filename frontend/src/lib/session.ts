import { useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { createContext, useContext } from "react";
import { api, unwrap, type Schemas } from "../api/client";

export type Me = Schemas["MeOut"];
export const ME_KEY = ["me"] as const;
export const MeContext = createContext<Me | null>(null);

export function useMe(): Me {
  const me = useContext(MeContext);
  if (!me) throw new Error("useMe used outside <AuthGate>");
  return me;
}

export function can(me: Me, permission: string): boolean {
  return me.permissions.includes(permission);
}

/** Drop everything cached for the old session and re-check it, which shows the sign-in page. */
export function handleSignedOut(qc: QueryClient) {
  qc.removeQueries({ predicate: (q) => q.queryKey[0] !== ME_KEY[0] });
  qc.resetQueries({ queryKey: ME_KEY });
}

export function useLogout() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => unwrap(api.POST("/api/v1/auth/logout")),
    onSettled: () => handleSignedOut(qc),
  });
}
