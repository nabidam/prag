// App-level route table + auth guard (ARCH §5: "App (router; guards on
// /api/auth/status)"). Replaces the T2 "always show shell" stub: the shell
// routes (/, /channels, /settings) are now gated on GET /api/auth/status —
// authenticated:false redirects to /login, authenticated:true redirects an
// authenticated user away from /login back to /. AC-K1.
import { Navigate, Route, Routes } from "react-router-dom";

import AppShell from "./components/AppShell";
import { useAuthStatus } from "./lib/api";
import Channels from "./pages/Channels";
import Login from "./pages/Login";
import Proxies from "./pages/Proxies";
import Settings from "./pages/Settings";

export default function App() {
  const { data, isPending } = useAuthStatus();

  // While the very first status fetch is in flight, render a neutral
  // loading state — never flash S4 (or the shell) before we actually know
  // which one is correct (T5 AC: "not a flash of login").
  if (isPending) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background">
        <p className="text-label text-muted-foreground" role="status">
          Loading…
        </p>
      </div>
    );
  }

  // A failed status check (backend unreachable, etc.) has no `data` — fail
  // safe to the login screen rather than the shell; the status query keeps
  // retrying underneath and the guard re-evaluates once it resolves.
  const authenticated = data?.authenticated ?? false;

  return (
    <Routes>
      <Route path="/login" element={authenticated ? <Navigate to="/" replace /> : <Login />} />
      <Route element={authenticated ? <AppShell /> : <Navigate to="/login" replace />}>
        <Route path="/" element={<Proxies />} />
        <Route path="/channels" element={<Channels />} />
        <Route path="/settings" element={<Settings />} />
      </Route>
    </Routes>
  );
}
