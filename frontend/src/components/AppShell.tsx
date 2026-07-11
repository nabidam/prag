// components/AppShell.tsx — layout route wrapping Proxies/Channels/Settings
// (ARCH §5): Sidebar + status-strip slot + <Outlet>. Login (S4) renders
// standalone, outside this shell (DESIGN.md §6).

import { Outlet } from "react-router-dom";

import { useHealth } from "@/lib/api";
import { useLiveUpdates } from "@/lib/ws";

import Banner from "./Banner";
import Sidebar from "./Sidebar";
import StatusStrip from "./StatusStrip";

export default function AppShell() {
  // T2 scope: call the health query here only to prove it fires on shell
  // mount (AC: GET /api/health 200 on load). Nothing is rendered from the
  // result yet — the visible "connected" indicator is StatusStrip's job;
  // an unrendered, non-thrown success already satisfies the AC's "absence
  // of an error state" clause.
  useHealth();

  // The ONE app-wide WebSocket connection (CONVENTIONS.md: never open a WS
  // inside a component render; call the connecting hook exactly once, from
  // AppShell, since the shell mounts once for the authed S1-S3 routes).
  // `lib/ws.ts` writes every frame straight into the TanStack Query cache
  // that `useProxies()`/`useScanStatus()` already read, so StatusStrip and
  // Proxies.tsx update live with no further wiring here — `connected` only
  // drives the WS-lost banner. Other components read connection state
  // read-only via `useConnectionStatus()` (no second socket).
  const { connected } = useLiveUpdates();

  return (
    <div className="flex min-h-screen bg-background text-foreground">
      <Sidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Status-strip slot (UX.md: persistent on S1-S3) + the WS-lost
            banner directly beneath it (UX.md S1 "Error — WebSocket lost"). */}
        <StatusStrip />
        {!connected && <Banner />}
        <main className="min-w-0 flex-1 overflow-auto">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
