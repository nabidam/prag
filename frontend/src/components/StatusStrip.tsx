// components/StatusStrip.tsx — the persistent global live status line
// (UX.md §1 "status strip" + S1 "Status strip" region; ARCH §5
// "StatusStrip (S1-S3, subscribes lib/ws.ts: status/session_expired/
// flood_wait)"). Mounted once by AppShell in its status-strip slot.
//
// This is DESIGN.md §1's signature "live wire": a pulsing `--accent`
// activity dot, plus — while any scan/test is active — a 1px `--accent`
// hairline that sweeps the full content width beneath the strip
// (DESIGN.md §6 "Status dot": "the StatusStrip activity dot pulses
// --accent while active").
//
// Live-ness: `useScanStatus()`/`useProxies()`/`useChannels()` all read the
// same TanStack Query cache `lib/ws.ts` writes `status`/`proxy_upsert`/
// `proxy_remove` frames into — this component never touches the socket
// directly (CONVENTIONS.md: WS dispatch only lives in lib/ws.ts) and
// updates the instant a frame lands, with no extra wiring here. When WS is
// down, `useScanStatus()`'s own built-in poll (lib/api.ts: refetches every
// ~1s while `state !== "idle"`) and Proxies.tsx's REST poll fallback keep
// this fed via the same cache either way.

import { useEffect, useState } from "react";

import { useChannels, useProxies, useScanStatus, type ScanStatus } from "@/lib/api";

/** The read-phase cursor: " (12/494 channels)" while `total` is known, else
 * empty (the very first frame of a run, before the channel list is read). */
function readProgress(status: ScanStatus): string {
  return status.total > 0 ? ` (${status.tested}/${status.total} channels)` : "";
}

/** UX.md S1 status-strip copy per `ScanStatus.state`. `channelTitle`
 * resolves the numeric `channel` peer id (ARCH §4) via the already-fetched
 * channels list so the line reads "Scanning <title>…" like UX.md's
 * example, falling back to the id-less generic text before the title is
 * known (e.g. the very first `status` frame of a run). */
function statusLineText(status: ScanStatus, channelTitle: string | undefined): string {
  switch (status.state) {
    case "idle":
      return "Idle";
    case "scanning":
      // `tested`/`total` count CHANNELS walked while the scan is reading
      // history (they are re-based onto configs for `testing`), so the
      // read phase gets a visible cursor instead of a static line.
      return channelTitle
        ? `Scanning ${channelTitle}…${readProgress(status)}`
        : `Scanning…${readProgress(status)}`;
    case "testing":
      return `Testing ${status.tested}/${status.total}`;
    case "revalidating":
      return `Revalidating ${status.tested}/${status.total}`;
    case "backfilling":
      return `Backfilling ${status.tested}/${status.total}`;
  }
}

/** `next_scan_at` is always null until T17 (scheduler periodic loop) starts
 * populating it — rendered defensively per the task spec so the countdown
 * segment appears with no further StatusStrip changes once T17 lands.
 * Minute-grained (no seconds ticker): sufficient for a value that's
 * currently always absent, and matches UX.md's own example ("next scan in
 * 12m"). */
function formatCountdown(nextScanAt: number | null, nowMs: number): string | null {
  if (nextScanAt === null) return null;
  const remainingMs = nextScanAt * 1000 - nowMs;
  if (remainingMs <= 0) return "next scan due";
  const minutes = Math.max(1, Math.round(remainingMs / 60_000));
  return `next scan in ${minutes}m`;
}

/** Refreshes the countdown segment periodically without a per-second
 * ticker — the countdown text is minute-grained, so a coarse tick is
 * enough to keep it from going stale while the tab stays open. */
function useNowTick(intervalMs: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), intervalMs);
    return () => window.clearInterval(id);
  }, [intervalMs]);
  return now;
}

export default function StatusStrip() {
  const scanStatusQuery = useScanStatus();
  const channelsQuery = useChannels();
  const proxiesQuery = useProxies();
  const now = useNowTick(30_000);

  const status = scanStatusQuery.data;
  // UX.md S1 "Loading (initial fetch): status strip shows 'Connecting…'".
  const isConnecting = status === undefined;
  const isActive = status !== undefined && status.state !== "idle";
  const channelTitle = channelsQuery.data?.find((c) => c.id === status?.channel)?.title;
  const workingCount = proxiesQuery.data?.length;
  const countdown = status ? formatCountdown(status.next_scan_at, now) : null;
  const lineText = isConnecting || status === undefined ? "Connecting…" : statusLineText(status, channelTitle);

  return (
    <div className="relative shrink-0 border-b border-border bg-surface-raised">
      {/* Tailwind's arbitrary `animate-[...]` utility needs this keyframe
       * name defined somewhere reachable — DESIGN.md's SINGLE-SOURCE token
       * table lives in globals.css (out of this task's file list), so the
       * keyframe itself is declared locally; the animation's *duration*
       * still references the `--dur-wire` token by name (no literal ms),
       * and its geometry is relative percentages, not raw px (DESIGN.md
       * §7 hard rule #1 "tokens only" targets color/space/font/ms values,
       * not layout percentages). */}
      <style>{"@keyframes prag-scan-wire { 0% { left: -33%; } 100% { left: 100%; } }"}</style>

      <div
        role="status"
        aria-live="polite"
        className="flex h-bar items-center gap-2 px-4 text-label text-foreground"
      >
        <span
          aria-hidden="true"
          className={[
            "h-2 w-2 shrink-0 rounded-full",
            isConnecting ? "bg-faint-foreground" : "bg-accent",
            // DESIGN.md §6: "the StatusStrip activity dot pulses --accent
            // while active." `animate-pulse` is Tailwind's own built-in
            // utility (not a literal ms value authored here).
            isActive ? "motion-safe:animate-pulse" : "",
          ]
            .filter(Boolean)
            .join(" ")}
        />
        <span>
          {lineText}
          {countdown ? ` · ${countdown}` : ""}
        </span>
        {workingCount !== undefined && <span className="text-muted-foreground">| {workingCount} working</span>}
      </div>

      {/* DESIGN.md §1 "the live wire": while any scan/test runs, a 1px
       * --accent hairline sweeps the full content width beneath the strip.
       * `prefers-reduced-motion` degrades this to a static accent line
       * (DESIGN.md §4/§7 hard rule #7) via the motion-safe:/motion-reduce:
       * variant pair below, no JS branching needed. */}
      {isActive && (
        <div aria-hidden="true" className="absolute inset-x-0 bottom-0 h-px overflow-hidden">
          <div className="h-full w-full bg-accent motion-safe:hidden" />
          <div
            className="absolute inset-y-0 left-0 h-full w-1/3 bg-accent motion-reduce:hidden motion-safe:animate-[prag-scan-wire_var(--dur-wire)_linear_infinite]"
          />
        </div>
      )}
    </div>
  );
}
