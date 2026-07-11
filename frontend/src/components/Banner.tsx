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
// T27 adds the `session_expired`/`flood_wait` banner variants to this same
// file (ARCH §4 WS events) — out of scope here (task spec "Not doing").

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
