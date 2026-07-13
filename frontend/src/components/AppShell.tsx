// components/AppShell.tsx — layout route wrapping Proxies/Channels/Settings
// (ARCH §5): Sidebar + status-strip slot + <Outlet>. Login (S4) renders
// standalone, outside this shell (DESIGN.md §6).

import { useEffect } from "react";
import { Outlet } from "react-router-dom";

import { useHealth } from "@/lib/api";
import { clearSessionExpired, useLiveUpdates } from "@/lib/ws";

import Banner, { FloodWaitBanner, SessionExpiredBanner } from "./Banner";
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

  // T27: a fresh AppShell mount only happens once the app is authenticated
  // again (first load, or right after a successful S4 re-login redirect —
  // App.tsx unmounts Login and mounts this shell the instant `authenticated`
  // flips true) — the right moment to clear a `session_expired` flag left
  // over from a previous session (lib/ws.ts, no dedicated "cleared" WS event
  // exists to do this reactively instead).
  useEffect(() => {
    clearSessionExpired();
  }, []);

  return (
    <div className="flex h-screen bg-background text-foreground">
      <Sidebar />
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        {/* Status-strip slot (UX.md: persistent on S1-S3) + banners
            directly beneath it: session-expired (EC-5) and FloodWait
            (EC-4) first — both real errors/warnings needing attention —
            then the WS-lost banner (UX.md S1 "Error — WebSocket lost"). */}
        <StatusStrip />
        <SessionExpiredBanner />
        <FloodWaitBanner />
        {!connected && <Banner />}
        {/* `h-screen` (not `min-h-screen`) on the shell root above is load-
            bearing: `min-height` is a floor, not a ceiling, so it never
            actually bounds this `overflow-auto` region — content taller
            than the viewport just grew the whole page instead of
            scrolling in here (T21, discovered once the S1 table needed to
            hold hundreds of rows — DESIGN.md §6 "the table ... always
            fills remaining height with virtualized scroll", NFR-5). With a
            real height ceiling this `min-w-0 flex-1 overflow-auto` region
            (unchanged) scrolls internally as originally intended. */}
        <main className="min-h-0 min-w-0 flex-1 overflow-auto">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
