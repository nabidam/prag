// lib/ws.ts — the ONE WebSocket connection (CONVENTIONS.md: "WS events
// dispatched from lib/ws.ts, never opened in a component"; ARCHITECTURE §2
// "lib/ws.ts | WebSocket connection, reconnect, event dispatch"). Connects
// to `ws://<origin>/ws` (T15, frozen envelope `{type, payload}` — ARCH §4
// "WebSocket" table) and writes every frame straight into the TanStack
// Query cache so `Proxies.tsx`/`StatusStrip.tsx` update live through the
// *existing* `useProxies()`/`useScanStatus()` hooks (lib/api.ts) — no new
// fetching path, no component ever touches the socket directly.
//
// Two hooks are exported:
//  - `useLiveUpdates()` — opens/owns the connection. Call this EXACTLY ONCE,
//    from AppShell (the shell mounts once for S1-S3, ARCH §5). Calling it a
//    second time from another component would open a second socket, so it
//    is intentionally the only place that starts a connection.
//  - `useConnectionStatus()` — a read-only subscription to the same
//    connected/disconnected flag, safe to call from any number of
//    components (e.g. Proxies.tsx, to decide whether its REST poll
//    fallback should be on) without ever opening a socket itself.

import { useEffect, useSyncExternalStore } from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";

import type { Proxy, ScanStatus } from "@/lib/api";

// These two arrays MUST stay structurally identical to the module-private
// query keys in lib/api.ts (`PROXIES_KEY`/`SCAN_STATUS_KEY`) — TanStack
// Query matches keys structurally (deep-equal), not by reference, so a
// literal `["proxies"]` here reaches the exact same cache entry
// `useProxies()`/`useScanStatus()` read. lib/api.ts is out of scope for
// this task (frozen), so these are re-declared here rather than imported.
const PROXIES_KEY = ["proxies"] as const;
const SCAN_STATUS_KEY = ["scan", "status"] as const;

// Reconnect backoff (plain JS timing constants for the retry loop, not a
// DESIGN.md motion token — DESIGN's "tokens only" rule scopes visible
// component motion/spacing/color, not this connection-management timer).
const RECONNECT_BASE_MS = 1000;
const RECONNECT_MAX_MS = 15_000;

function wsUrl(): string {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}/ws`;
}

/** One frame off the wire, envelope-only (ARCH §4: `{type, payload}`). The
 * payload shape is narrowed per `type` in `applyFrame` below. */
interface WsFrame {
  type: string;
  payload: unknown;
}

/** `status` frame payload (ARCH §4): `{state, channel?, tested, total,
 * next_scan_at}`. `flood_wait_until` isn't part of this event — it's
 * preserved from whatever's already cached rather than clobbered with
 * `undefined` (the separate `flood_wait` frame below is what updates it). */
interface StatusPayload {
  state: ScanStatus["state"];
  channel?: number | null;
  tested: number;
  total: number;
  next_scan_at: number | null;
}

/** `flood_wait` frame payload (ARCH §4, T27): `{retry_after}` — seconds
 * from now, not an absolute deadline, so it's converted to the same
 * absolute-unix-seconds shape `GET /api/scan/status`'s `flood_wait_until`
 * already uses (EC-4's "a freshly reconnected client reconstructs the
 * countdown from `scan/status.flood_wait_until`" only works if both paths
 * write the same field the same way). */
interface FloodWaitPayload {
  retry_after: number;
}

function applyFloodWaitFrame(queryClient: QueryClient, payload: unknown): void {
  const { retry_after } = payload as FloodWaitPayload;
  const until = Math.floor(Date.now() / 1000) + retry_after;
  queryClient.setQueryData<ScanStatus>(SCAN_STATUS_KEY, (previous) =>
    previous ? { ...previous, flood_wait_until: until } : previous,
  );
}

function applyStatusFrame(queryClient: QueryClient, payload: unknown): void {
  const next = payload as StatusPayload;
  queryClient.setQueryData<ScanStatus>(SCAN_STATUS_KEY, (previous) => ({
    state: next.state,
    channel: next.channel ?? null,
    tested: next.tested,
    total: next.total,
    next_scan_at: next.next_scan_at,
    flood_wait_until: previous?.flood_wait_until ?? null,
  }));
}

function applyProxyUpsertFrame(queryClient: QueryClient, payload: unknown): void {
  const proxy = payload as Proxy;
  queryClient.setQueryData<Proxy[]>(PROXIES_KEY, (rows) => {
    const existing = rows ?? [];
    const index = existing.findIndex((row) => row.id === proxy.id);
    if (index === -1) return [...existing, proxy];
    const next = existing.slice();
    next[index] = proxy;
    return next;
  });
}

function applyProxyRemoveFrame(queryClient: QueryClient, payload: unknown): void {
  const { id } = payload as { id: number };
  queryClient.setQueryData<Proxy[]>(PROXIES_KEY, (rows) => rows?.filter((row) => row.id !== id));
}

/** `proxy_testing` frame (manual test, 003): `{ids, testing, mode?}` — a
 * transient per-row badge, NOT a persisted status. Sets `testing` on the
 * matching rows while a manual test runs and clears it when the batch
 * finishes. Nothing persists it server-side, so a reconnect's refetch (see
 * `onopen`) naturally drops the badge — no stale "testing" survives. */
interface ProxyTestingPayload {
  ids: number[];
  testing: boolean;
  mode?: "latency" | "speed";
}

function applyProxyTestingFrame(queryClient: QueryClient, payload: unknown): void {
  const { ids, testing } = payload as ProxyTestingPayload;
  const idSet = new Set(ids);
  queryClient.setQueryData<Proxy[]>(PROXIES_KEY, (rows) =>
    rows?.map((row) => (idSet.has(row.id) ? { ...row, testing } : row)),
  );
}

/** Dispatches one decoded frame into the query cache. Best-effort: an
 * unrecognized/malformed frame is ignored, never thrown (CONVENTIONS.md /
 * ARCH §7 "never throws in a component" extends to this dispatcher, which
 * every component's live-ness depends on staying alive).
 *
 * `session_expired`/`flood_wait` (T27) don't have a TanStack Query cache
 * entry of their own to write into the way `status`/`proxy_upsert`/
 * `proxy_remove` do — `flood_wait` merges into the existing `scan/status`
 * cache entry (`applyFloodWaitFrame` above); `session_expired` has no REST
 * counterpart at all (ARCH §4's WS table lists no matching GET), so it
 * flips the module-level `sessionExpired` flag below instead, read via
 * `useSessionExpired()`. Both are an authorized deviation from this file's
 * "frozen" status in earlier tasks' docstrings — Banner.tsx (T27's own
 * file list) can't dispatch these itself (CONVENTIONS.md: "WS events
 * dispatched from lib/ws.ts, never opened in a component").
 */
function applyFrame(queryClient: QueryClient, frame: WsFrame): void {
  switch (frame.type) {
    case "status":
      applyStatusFrame(queryClient, frame.payload);
      return;
    case "proxy_upsert":
      applyProxyUpsertFrame(queryClient, frame.payload);
      return;
    case "proxy_remove":
      applyProxyRemoveFrame(queryClient, frame.payload);
      return;
    case "proxy_testing":
      applyProxyTestingFrame(queryClient, frame.payload);
      return;
    case "flood_wait":
      applyFloodWaitFrame(queryClient, frame.payload);
      return;
    case "session_expired":
      setSessionExpired(true);
      return;
    default:
      return;
  }
}

// ---------------------------------------------------------------------------
// Singleton connection state. Module-level (not component state) so that
// `useConnectionStatus()` can subscribe from anywhere without ever owning
// or duplicating the socket itself; `refCount` lets StrictMode's dev-only
// mount->cleanup->mount double-invoke tear down and re-establish cleanly
// instead of leaking a stale reconnect timer.

let socket: WebSocket | null = null;
// `@types/node`'s ambient globals (pulled in transitively via vite.config.ts's
// `node:path` import, which loads the whole @types/node ambient graph) shadow
// the DOM lib's `setTimeout`/`clearTimeout` overloads for the *bare* global
// names, so the handle type must be `ReturnType<typeof setTimeout>` (not
// `number`) and every call below uses the bare (not `window.`-prefixed)
// functions consistently — mixing `window.setTimeout` (DOM overload, returns
// `number`) with the bare/ambient one here is what actually mismatches.
let reconnectTimer: ReturnType<typeof setTimeout> | undefined;
let reconnectDelayMs = RECONNECT_BASE_MS;
let refCount = 0;
let connected = false;
let activeQueryClient: QueryClient | null = null;
// T27: latched true by a `session_expired` WS frame, cleared by
// `clearSessionExpired()` (called from AppShell on mount — a fresh mount
// only happens once the app is authenticated again, either on first load
// or right after a successful S4 re-login redirect). Shares the
// `connected` flag's listener set below rather than a second one: both are
// tiny, rarely-changing booleans read by the same handful of components,
// so one subscription list is simpler than two.
let sessionExpired = false;

const listeners = new Set<() => void>();

function notifyListeners(): void {
  listeners.forEach((listener) => listener());
}

function setConnected(next: boolean): void {
  if (connected === next) return;
  connected = next;
  notifyListeners();
}

function setSessionExpired(next: boolean): void {
  if (sessionExpired === next) return;
  sessionExpired = next;
  notifyListeners();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function getSnapshot(): boolean {
  return connected;
}

function getSessionExpiredSnapshot(): boolean {
  return sessionExpired;
}

function scheduleReconnect(): void {
  if (refCount <= 0) return; // last consumer unmounted — stay closed.
  clearTimeout(reconnectTimer);
  reconnectTimer = setTimeout(() => {
    reconnectDelayMs = Math.min(reconnectDelayMs * 2, RECONNECT_MAX_MS);
    openSocket();
  }, reconnectDelayMs);
}

function openSocket(): void {
  if (refCount <= 0 || activeQueryClient === null) return;
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
    return; // already connecting/connected — idempotent (ONE WebSocket).
  }
  const queryClient = activeQueryClient;
  const nextSocket = new WebSocket(wsUrl());
  socket = nextSocket;

  nextSocket.onopen = () => {
    reconnectDelayMs = RECONNECT_BASE_MS;
    setConnected(true);
    // Reconnect resync (CONVENTIONS.md): refetch once so anything missed
    // while disconnected is picked up, then WS pushes take back over.
    void queryClient.invalidateQueries({ queryKey: PROXIES_KEY });
    void queryClient.invalidateQueries({ queryKey: SCAN_STATUS_KEY });
  };

  nextSocket.onmessage = (event: MessageEvent<string>) => {
    try {
      const frame = JSON.parse(event.data) as WsFrame;
      applyFrame(queryClient, frame);
    } catch {
      // Malformed frame — drop it, never let it break the connection.
    }
  };

  nextSocket.onclose = () => {
    if (socket === nextSocket) socket = null;
    setConnected(false);
    scheduleReconnect();
  };

  // A WebSocket that fails to connect (or errors mid-flight) always also
  // fires `close` right after `error` — reconnect scheduling lives in
  // `onclose` only, so there's nothing further to do here beyond letting
  // the browser's own close event follow.
  nextSocket.onerror = () => undefined;
}

function closeSocket(): void {
  clearTimeout(reconnectTimer);
  reconnectTimer = undefined;
  if (socket) {
    const current = socket;
    socket = null;
    current.onopen = null;
    current.onmessage = null;
    current.onclose = null;
    current.onerror = null;
    current.close();
  }
  setConnected(false);
}

/** Opens and owns the single app-wide `/ws` connection; reconnects with
 * exponential backoff on drop. Call exactly once (AppShell). */
export function useLiveUpdates(): { connected: boolean } {
  const queryClient = useQueryClient();
  const isConnected = useSyncExternalStore(subscribe, getSnapshot);

  useEffect(() => {
    activeQueryClient = queryClient;
    refCount += 1;
    reconnectDelayMs = RECONNECT_BASE_MS;
    openSocket();
    return () => {
      refCount -= 1;
      if (refCount <= 0) closeSocket();
    };
  }, [queryClient]);

  return { connected: isConnected };
}

/** Read-only view of the same connected/disconnected flag `useLiveUpdates()`
 * drives — never opens a connection itself. Lets any component (e.g.
 * Proxies.tsx, to gate its REST poll fallback) react to WS drop/reconnect
 * without risking a second socket. */
export function useConnectionStatus(): boolean {
  return useSyncExternalStore(subscribe, getSnapshot);
}

/** True once a `session_expired` WS frame has landed, until
 * `clearSessionExpired()` resets it (T27, F5/EC-5) — read by
 * `Banner.tsx`'s `SessionExpiredBanner`. */
export function useSessionExpired(): boolean {
  return useSyncExternalStore(subscribe, getSessionExpiredSnapshot);
}

/** Resets the `session_expired` flag — called once from AppShell's mount
 * effect (T27): a fresh AppShell mount only happens once the app is
 * authenticated again (first load, or right after a successful S4
 * re-login redirect), so that's the right moment to clear a stale flag
 * from a previous session without needing a dedicated "cleared" WS event
 * (ARCH §4's WS table has none). */
export function clearSessionExpired(): void {
  setSessionExpired(false);
}
