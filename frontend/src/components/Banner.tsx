// components/Banner.tsx — the WS-lost banner (UX.md S1 "Error — WebSocket
// lost": "thin banner under status strip 'Live updates disconnected —
// retrying…'; table stays usable (REST still works)."). DESIGN.md §5
// "Error" data-view state: WS-lost banner uses `--warning-muted`.
//
// Mounted by AppShell directly under StatusStrip, shown whenever
// `useLiveUpdates()`'s `connected` flag is false; clears itself the instant
// `lib/ws.ts` reconnects (no local state — purely a function of that one
// prop-free global flag via the parent's conditional render). Non-blocking:
// `role="status"` (not `"alert"`) since the REST fallback keeps the app
// fully usable underneath (CONVENTIONS.md "banner as role=status or
// role=alert as appropriate").
//
// T27 adds the other two banner variants below, both mounted by AppShell
// alongside this one (S1-S3, ARCH §5's shared shell — UX.md describes
// FloodWait under S2's own states, but since the status-strip/banner slot
// is one shared region across S1-S3 rather than per-page, mounting all
// three banners there — same place this one already lives — is the
// simplest reading that needs no changes to Channels.tsx):
//  - `SessionExpiredBanner` (EC-5, F5): `--danger-muted`, prominent,
//    `role="alert"` — an actual problem blocking new scans, with a
//    Re-login action.
//  - `FloodWaitBanner` (EC-4, FR-6): `--warning-muted`, `role="status"` —
//    informational; the scan resumes on its own once the countdown ends.

import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { useScanStatus } from "@/lib/api";
import { useSessionExpired } from "@/lib/ws";

// Re-declared to match lib/api.ts's private `AUTH_STATUS_KEY` (same
// documented deviation `lib/ws.ts` already uses for `PROXIES_KEY`/
// `SCAN_STATUS_KEY` — that file's key literals must stay structurally
// identical to the ones `lib/api.ts`'s hooks actually read).
const AUTH_STATUS_KEY = ["auth", "status"] as const;

export default function Banner() {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex h-touch shrink-0 items-center gap-2 border-b border-border bg-warning-muted px-4 text-label text-warning"
    >
      <span
        aria-hidden="true"
        className="h-2 w-2 shrink-0 rounded-full bg-warning motion-safe:animate-pulse"
      />
      <span>Live updates disconnected — retrying…</span>
    </div>
  );
}

/** Session-expiry banner (UX.md F5 / S1 "Error — Telegram session expired":
 * "Telegram session expired — scanning is paused. [Re-login]" → S4). Shown
 * whenever `lib/ws.ts`'s `session_expired` flag is latched. Re-login
 * doesn't call `POST /api/auth/logout` (that clears the remembered phone,
 * defeating the whole point of this flow) — it only invalidates the
 * cached auth status so the real (already-false) `authenticated` value
 * gets refetched, which is what flips App.tsx's route guard over to S4
 * (mirrors `useLogout`'s own "invalidate and let the guard redirect"
 * shape in lib/api.ts, just without the actual server-side logout call).
 */
export function SessionExpiredBanner() {
  const sessionExpired = useSessionExpired();
  const queryClient = useQueryClient();

  if (!sessionExpired) return null;

  return (
    <div
      role="alert"
      className="flex h-touch shrink-0 items-center gap-3 border-b border-border bg-danger-muted px-4 text-label text-danger"
    >
      <span
        aria-hidden="true"
        className="h-2 w-2 shrink-0 rounded-full bg-danger motion-safe:animate-pulse"
      />
      <span>Telegram session expired — scanning is paused.</span>
      <button
        type="button"
        onClick={() => void queryClient.invalidateQueries({ queryKey: AUTH_STATUS_KEY })}
        className="rounded-sm text-label font-medium text-danger underline-offset-2 transition-colors duration-fast hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
      >
        Re-login
      </button>
    </div>
  );
}

/** Ticks a `flood_wait_until` absolute deadline down to a seconds-remaining
 * count, once per second; `null`/already-elapsed reads as "not waiting"
 * (EC-4: the banner "auto-resumes when it elapses" — purely by hiding
 * itself once the local countdown hits 0, with no need to wait on a
 * server-pushed "cleared" event, which ARCH §4's WS table doesn't define
 * anyway). Mirrors `LoginSteps.tsx`'s `useCountdown`, but ticks down from
 * an absolute deadline instead of a fixed seconds count (S2's FloodWait
 * can be reconstructed from `scan/status.flood_wait_until` after a
 * reconnect, EC-4 — there's no fresh "seconds remaining" to start from).
 */
function useFloodWaitCountdown(floodWaitUntil: number | null): number {
  const [remaining, setRemaining] = useState(() =>
    floodWaitUntil === null ? 0 : Math.max(0, floodWaitUntil - Math.floor(Date.now() / 1000)),
  );

  useEffect(() => {
    if (floodWaitUntil === null) {
      setRemaining(0);
      return undefined;
    }
    const tick = () => setRemaining(Math.max(0, floodWaitUntil - Math.floor(Date.now() / 1000)));
    tick();
    const interval = window.setInterval(tick, 1000);
    return () => window.clearInterval(interval);
  }, [floodWaitUntil]);

  return remaining;
}

/** FloodWait banner (UX.md S2 "Error (Telegram unreachable/FloodWait)":
 * "Telegram rate limit — retrying in 43 s"; EC-4/FR-6). Reads
 * `flood_wait_until` off the same `scan/status` cache `StatusStrip.tsx`
 * already reads (`lib/ws.ts`'s `flood_wait` frame handler writes into it;
 * a REST refetch — e.g. on WS reconnect — reconstructs it the same way).
 */
export function FloodWaitBanner() {
  const scanStatusQuery = useScanStatus();
  const floodWaitUntil = scanStatusQuery.data?.flood_wait_until ?? null;
  const remaining = useFloodWaitCountdown(floodWaitUntil);

  if (floodWaitUntil === null || remaining <= 0) return null;

  return (
    <div
      role="status"
      aria-live="polite"
      className="flex h-touch shrink-0 items-center gap-2 border-b border-border bg-warning-muted px-4 text-label text-warning"
    >
      <span
        aria-hidden="true"
        className="h-2 w-2 shrink-0 rounded-full bg-warning motion-safe:animate-pulse"
      />
      <span>Telegram rate limit — retrying in {remaining}s</span>
    </div>
  );
}
