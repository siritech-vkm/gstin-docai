import { useQuery } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../api/client";

export type User = Schemas["UserOut"];
export type UserUpdate = Partial<Omit<Schemas["UserUpdateIn"], "version">>;
type Security = Schemas["FirmSecurityOut"];

/** Calls for one firm's logins: the signed-in admin's own firm, or any firm for a platform super-admin. */
export type UserOps = {
  key: unknown[];
  list: () => Promise<User[]>;
  create: (body: Schemas["UserCreateIn"]) => Promise<User>;
  update: (u: User, body: UserUpdate) => Promise<User>;
  resetPassword: (u: User, pw: string) => Promise<unknown>;
  resetMfa: (u: User) => Promise<unknown>;
  getSecurity: () => Promise<Security>;
  putSecurity: (body: Schemas["FirmSecurityIn"]) => Promise<Security>;
};

export const ownFirm: UserOps = {
  key: ["users"],
  list: () => unwrap(api.GET("/api/v1/users")),
  create: (body) => unwrap(api.POST("/api/v1/users", { body })),
  update: (u, body) =>
    unwrap(api.PATCH("/api/v1/users/{user_id}", { params: { path: { user_id: u.id } }, body: { clear_phone: false, ...body, version: u.version } })),
  resetPassword: (u, pw) =>
    unwrap(api.POST("/api/v1/users/{user_id}/reset-password", { params: { path: { user_id: u.id } }, body: { new_password: pw } })),
  resetMfa: (u) => unwrap(api.POST("/api/v1/users/{user_id}/reset-mfa", { params: { path: { user_id: u.id } } })),
  getSecurity: () => unwrap(api.GET("/api/v1/firm/security")),
  putSecurity: (body) => unwrap(api.PUT("/api/v1/firm/security", { body })),
};

export function platformFirm(firmId: string): UserOps {
  const firm = { firm_id: firmId };
  return {
    key: ["platform", firmId, "users"],
    list: () => unwrap(api.GET("/api/v1/platform/firms/{firm_id}/users", { params: { path: firm } })),
    create: (body) => unwrap(api.POST("/api/v1/platform/firms/{firm_id}/users", { params: { path: firm }, body })),
    update: (u, body) =>
      unwrap(
        api.PATCH("/api/v1/platform/firms/{firm_id}/users/{user_id}", {
          params: { path: { ...firm, user_id: u.id } },
          body: { clear_phone: false, ...body, version: u.version },
        }),
      ),
    resetPassword: (u, pw) =>
      unwrap(
        api.POST("/api/v1/platform/firms/{firm_id}/users/{user_id}/reset-password", {
          params: { path: { ...firm, user_id: u.id } },
          body: { new_password: pw },
        }),
      ),
    resetMfa: (u) =>
      unwrap(api.POST("/api/v1/platform/firms/{firm_id}/users/{user_id}/reset-mfa", { params: { path: { ...firm, user_id: u.id } } })),
    getSecurity: () => unwrap(api.GET("/api/v1/platform/firms/{firm_id}/security", { params: { path: firm } })),
    putSecurity: (body) => unwrap(api.PUT("/api/v1/platform/firms/{firm_id}/security", { params: { path: firm }, body })),
  };
}


/** Login name for a user id, for "created by" labels. Readable by everyone with read access. */
export function useLoginName(): (id: string | null | undefined) => string | null {
  const dir = useQuery({
    queryKey: ["users", "directory"],
    queryFn: () => unwrap(api.GET("/api/v1/users/directory")),
    staleTime: 5 * 60_000,
  });
  return (id) => (id ? (dir.data?.find((u) => u.id === id)?.login ?? null) : null);
}
