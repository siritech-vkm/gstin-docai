import { useState, type FormEvent } from "react";
import { NavLink, Outlet, useNavigate } from "react-router";
import { can, useLogout, useMe } from "../lib/session";
import { useTheme } from "../lib/theme";

const ROLE_LABEL: Record<string, string> = {
  admin: "Firm Admin",
  preparer: "Preparer",
  reviewer: "Reviewer",
  auditor: "Auditor",
  superadmin: "Platform super-admin",
};

export function AppShell() {
  const me = useMe();
  const logout = useLogout();
  const nav = [
    { to: "/dashboard", label: "Dashboard", show: can(me, "read") },
    { to: "/clients", label: "Clients", show: can(me, "read") },
    { to: "/users", label: "Users", show: can(me, "users.manage") },
    { to: "/audit", label: "Audit log", show: can(me, "audit.read") },
    { to: "/platform", label: "CA firms", show: can(me, "platform.manage") },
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
          <div className="truncate font-mono text-slate-500">
            {me.login}@{me.firm_code}
          </div>
          <div className="text-slate-500">{ROLE_LABEL[me.role] ?? me.role}</div>
          <button
            className="mt-2 text-slate-500 hover:text-slate-800 hover:underline"
            onClick={() => logout.mutate()}
          >
            Sign out
          </button>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between gap-4 border-b border-slate-200 bg-white px-8 py-2.5">
          {can(me, "read") ? <ClientSearch /> : <span />}
          <ThemeToggle />
        </header>
        <main className="min-w-0 flex-1 px-8 py-6">
          <Outlet />
        </main>
        <Footer />
      </div>
    </div>
  );
}

function ClientSearch() {
  const navigate = useNavigate();
  const [q, setQ] = useState("");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const term = q.trim();
    navigate(term ? `/clients?q=${encodeURIComponent(term)}` : "/clients");
  };
  return (
    <form role="search" onSubmit={submit} className="w-full max-w-md">
      <label className="sr-only" htmlFor="client-search">
        Search clients
      </label>
      <input
        id="client-search"
        type="search"
        value={q}
        onChange={(e) => setQ(e.target.value)}
        placeholder="Search clients by name, PAN or GSTIN"
        className="w-full rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-brand-600 focus:outline-none focus:ring-1 focus:ring-brand-600"
      />
    </form>
  );
}

export function ThemeToggle() {
  const [theme, toggle] = useTheme();
  const next = theme === "dark" ? "light" : "dark";
  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={`Switch to ${next} theme`}
      title={`Switch to ${next} theme`}
      className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
    >
      {theme === "dark" ? (
        <svg
          aria-hidden
          viewBox="0 0 24 24"
          className="h-5 w-5"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
        >
          <circle cx="12" cy="12" r="4" />
          <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
        </svg>
      ) : (
        <svg
          aria-hidden
          viewBox="0 0 24 24"
          className="h-5 w-5"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
        >
          <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" />
        </svg>
      )}
    </button>
  );
}

// The year of the build, fixed at load: rendering stays pure.
const BUILD_YEAR = new Date().getFullYear();

export function Footer() {
  return (
    <footer className="px-8 py-3 text-center text-[11px] text-slate-400">
      Copyright © {BUILD_YEAR} Siri Technologies · Build{" "}
      {__APP_VERSION__}+{__BUILD_SHA__}
    </footer>
  );
}
