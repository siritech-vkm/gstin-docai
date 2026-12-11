import { NavLink, Outlet } from "react-router";
import { can, useLogout, useMe } from "../lib/session";

const ROLE_LABEL: Record<string, string> = {
  admin: "Firm Admin",
  preparer: "Preparer",
  reviewer: "Reviewer",
  auditor: "Auditor",
};

export function AppShell() {
  const me = useMe();
  const logout = useLogout();
  const nav = [
    { to: "/clients", label: "Clients", show: can(me, "read") },
    { to: "/users", label: "Users", show: can(me, "users.manage") },
    { to: "/audit", label: "Audit log", show: can(me, "audit.read") },
  ].filter((n) => n.show);

  return (
    <div className="flex min-h-full">
      <aside className="flex w-56 shrink-0 flex-col border-r border-slate-200 bg-white">
        <div className="border-b border-slate-200 px-4 py-3">
          <div className="text-sm font-semibold">gstin-docai</div>
          <div className="truncate text-xs text-slate-500" title={me.firm_name}>
            {me.firm_name}
          </div>
        </div>
        <nav className="flex-1 space-y-0.5 p-2">
          {nav.map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              className={({ isActive }) =>
                `block rounded-md px-3 py-1.5 text-sm ${isActive ? "bg-brand-50 font-medium text-brand-700" : "text-slate-700 hover:bg-slate-100"}`
              }
            >
              {n.label}
            </NavLink>
          ))}
        </nav>
        <div className="border-t border-slate-200 p-3 text-xs">
          <div className="truncate font-medium text-slate-800">{me.name}</div>
          <div className="text-slate-500">{ROLE_LABEL[me.role] ?? me.role}</div>
          <button className="mt-2 text-slate-500 hover:text-slate-800 hover:underline" onClick={() => logout.mutate()}>
            Sign out
          </button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 px-8 py-6">
        <Outlet />
      </main>
    </div>
  );
}
