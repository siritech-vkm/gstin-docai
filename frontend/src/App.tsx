import { Navigate, Route, Routes } from "react-router";
import { can, useMe } from "./lib/session";
import { AppShell } from "./layout/AppShell";
import { AuditPage } from "./pages/AuditPage";
import { DashboardPage } from "./pages/DashboardPage";
import { PlatformFirmPage, PlatformFirmsPage } from "./pages/platform/PlatformPage";
import { ClientDetailPage } from "./pages/clients/ClientDetailPage";
import { ClientsPage } from "./pages/clients/ClientsPage";
import { PeriodPage } from "./pages/periods/PeriodPage";
import { UsersPage } from "./pages/UsersPage";

export function App() {
  const me = useMe();
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<Navigate to={can(me, "platform.manage") ? "/platform" : "/dashboard"} replace />} />
        <Route path="dashboard" element={<DashboardPage />} />
        <Route path="clients" element={<ClientsPage />} />
        <Route path="clients/:clientId" element={<ClientDetailPage />} />
        <Route path="periods/:periodId" element={<PeriodPage />} />
        {can(me, "users.manage") && <Route path="users" element={<UsersPage />} />}
        {can(me, "audit.read") && <Route path="audit" element={<AuditPage />} />}
        {can(me, "platform.manage") && <Route path="platform" element={<PlatformFirmsPage />} />}
        {can(me, "platform.manage") && <Route path="platform/firms/:firmId" element={<PlatformFirmPage />} />}
        <Route path="*" element={<p className="text-sm text-slate-500">Page not found.</p>} />
      </Route>
    </Routes>
  );
}
