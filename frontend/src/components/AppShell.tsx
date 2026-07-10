// components/AppShell.tsx — layout route wrapping Proxies/Channels/Settings
// (ARCH §5): Sidebar + status-strip slot + <Outlet>. Login (S4) renders
// standalone, outside this shell (DESIGN.md §6).

import { Outlet } from "react-router-dom";

import { useHealth } from "@/lib/api";

import Sidebar from "./Sidebar";

export default function AppShell() {
  // T2 scope: call the health query here only to prove it fires on shell
  // mount (AC: GET /api/health 200 on load). Nothing is rendered from the
  // result yet — the visible "connected" indicator is StatusStrip's job
  // (later task); an unrendered, non-thrown success already satisfies the
  // AC's "absence of an error state" clause.
  useHealth();

  return (
    <div className="flex min-h-screen bg-background text-foreground">
      <Sidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Status-strip slot — StatusStrip (live status, pulse dot, live
            wire) lands in a later task; empty placeholder for now. */}
        <div className="h-bar shrink-0 border-b border-border" />
        <main className="min-w-0 flex-1 overflow-auto">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
