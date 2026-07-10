// T2 scope: client-side route table (ARCH §5). Login (S4) is a standalone
// route outside AppShell; Proxies/Channels/Settings (S1-S3) are children of
// the AppShell layout route, so they render inside the shell (sidebar +
// status-strip slot + outlet).
//
// No auth guard yet (task stub, per T2's "Not doing") — ARCH §5's
// `if !authenticated -> Login` redirect lands with the real
// `GET /api/auth/status` check in a later task; for now the shell always
// renders and /login is reachable directly.
import { Route, Routes } from "react-router-dom";

import AppShell from "./components/AppShell";
import Channels from "./pages/Channels";
import Login from "./pages/Login";
import Proxies from "./pages/Proxies";
import Settings from "./pages/Settings";

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<AppShell />}>
        <Route path="/" element={<Proxies />} />
        <Route path="/channels" element={<Channels />} />
        <Route path="/settings" element={<Settings />} />
      </Route>
    </Routes>
  );
}
