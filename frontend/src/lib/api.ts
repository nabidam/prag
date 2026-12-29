// lib/api.ts — the ONLY place REST calls are made (CONVENTIONS.md: "no fetch
// in components"). Every endpoint gets a typed TanStack Query hook here;
// components consume the hook, never `fetch` directly.

import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseMutationResult,
  type UseQueryResult,
} from "@tanstack/react-query";

import type { ApiErrorEnvelope, Health } from "./types";

/** Thrown for any non-2xx response. Carries the parsed ARCH §4 error
 * envelope (`{error:{code,message,retry_after?}}`) when the backend sent
 * one; falls back to a generic shape otherwise (e.g. a non-JSON 500). */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly retryAfter?: number;

  constructor(status: number, code: string, message: string, retryAfter?: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.retryAfter = retryAfter;
  }
}

/** Hard cap on any REST call (see `fetchWithTimeout`). The backend bounds its
 * own slow paths (e.g. the Telegram connect in `telegram/client.py`) well
 * under this, so a timeout here means the process is wedged or the network
 * dropped, not that the request was legitimately slow. */
const REQUEST_TIMEOUT_MS = 30_000;

/** `fetch` plus a hard timeout. Without one, a request the backend never
 * finishes (or a TCP connection that never answers) leaves the calling
 * TanStack Query pending forever — which is exactly how the app used to sit
 * on App.tsx's "Loading…" screen with nothing in the console. A timeout
 * surfaces as a normal `ApiError`, so the guard falls back to S4 and mutation
 * UIs show an inline message instead of hanging. */
async function fetchWithTimeout(path: string, init?: RequestInit): Promise<Response> {
  try {
    return await fetch(path, {
      ...init,
      headers: { "Content-Type": "application/json", ...init?.headers },
      signal: init?.signal ?? AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
  } catch (err) {
    if (err instanceof DOMException && (err.name === "TimeoutError" || err.name === "AbortError")) {
      throw new ApiError(408, "request_timeout", "The server did not answer in time — try again.");
    }
    throw err;
  }
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetchWithTimeout(path, init);

  if (!res.ok) {
    let envelope: ApiErrorEnvelope | undefined;
    try {
      envelope = (await res.json()) as ApiErrorEnvelope;
    } catch {
      // Non-JSON error body (e.g. a proxy/500 page) — fall through below.
      envelope = undefined;
    }
    if (envelope?.error) {
      throw new ApiError(res.status, envelope.error.code, envelope.error.message, envelope.error.retry_after);
    }
    throw new ApiError(res.status, "unknown_error", res.statusText || "Request failed");
  }

  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

/** GET /api/health — proves backend connectivity on shell mount (ARCH §4). */
export function useHealth(): UseQueryResult<Health, ApiError> {
  return useQuery({
    queryKey: ["health"],
    queryFn: () => apiFetch<Health>("/api/health"),
  });
}

// ---------------------------------------------------------------------------
// Auth (ARCH §4 "Auth / Telegram session" table; S4 login wizard, App.tsx
// guard). Shapes defined here rather than lib/types.ts — T5 only touches
// this file, App.tsx and Login.tsx (TASKS.md T5).

/** GET /api/auth/status response. `phone` is present once authenticated. */
export interface AuthStatus {
  authenticated: boolean;
  phone?: string;
}

/** Shared response shape of every login-step endpoint — which step the S4
 * wizard should show next. `send-code` resolves to "code"|"password";
 * `verify-code` to "password"|"done"; `verify-password` to "done". */
export interface AuthStepResponse {
  step: "code" | "password" | "done";
}

const AUTH_STATUS_KEY = ["auth", "status"] as const;

/** GET /api/auth/status — the single source the App.tsx guard reads to
 * decide Login (S4) vs. the AppShell. */
export function useAuthStatus(): UseQueryResult<AuthStatus, ApiError> {
  return useQuery({
    queryKey: AUTH_STATUS_KEY,
    queryFn: () => apiFetch<AuthStatus>("/api/auth/status"),
  });
}

/** POST /api/auth/send-code {phone} — S4 step 1 ("Send code"). */
export function useSendCode(): UseMutationResult<AuthStepResponse, ApiError, { phone: string }> {
  return useMutation({
    mutationFn: (body) =>
      apiFetch<AuthStepResponse>("/api/auth/send-code", {
        method: "POST",
        body: JSON.stringify(body),
      }),
  });
}

/** POST /api/auth/verify-code {code} — S4 step 2 ("Verify"). On `step:"done"`
 * (no 2FA on the account) invalidates auth status so App.tsx's guard
 * re-evaluates and redirects to S1. */
export function useVerifyCode(): UseMutationResult<AuthStepResponse, ApiError, { code: string }> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body) =>
      apiFetch<AuthStepResponse>("/api/auth/verify-code", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: (data) => {
      if (data.step === "done") {
        void queryClient.invalidateQueries({ queryKey: AUTH_STATUS_KEY });
      }
    },
  });
}

/** POST /api/auth/verify-password {password} — S4 step 3 ("Sign in", 2FA
 * accounts only). Always terminal (`step:"done"`); invalidates auth status
 * so App.tsx's guard redirects to S1. */
export function useVerifyPassword(): UseMutationResult<
  AuthStepResponse,
  ApiError,
  { password: string }
> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body) =>
      apiFetch<AuthStepResponse>("/api/auth/verify-password", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: (data) => {
      if (data.step === "done") {
        void queryClient.invalidateQueries({ queryKey: AUTH_STATUS_KEY });
      }
    },
  });
}

/** POST /api/auth/logout — 204. Tears down the session (F5 re-login entry
 * point); invalidates auth status so the guard sends the user back to S4. */
export function useLogout(): UseMutationResult<void, ApiError, void> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<void>("/api/auth/logout", { method: "POST" }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: AUTH_STATUS_KEY });
    },
  });
}

// ---------------------------------------------------------------------------
// Channels (ARCH §4 "Channels" table; S2 Channels page, TASKS.md T7). Shapes
// defined here rather than lib/types.ts — same convention T5 set for Auth
// above (T7 only touches this file, Channels.tsx and ChannelTable.tsx).

/** One `GET /api/channels` row — mirrors `ChannelResponse` (backend
 * api/models.py) field-for-field. */
export interface Channel {
  id: number;
  username: string | null;
  title: string;
  type: "channel" | "group";
  member_count: number | null;
  enabled: boolean;
  last_scanned: number | null;
  configs_found: number;
}

/** `PATCH /api/channels/{id}` response. */
export interface ChannelPatchResult {
  id: number;
  enabled: boolean;
}

/** `POST /api/channels/refresh` response. `channels` is the full post-refresh
 * list (ARCH §4 / api/models.py `ChannelRefreshResponse` docstring), so the
 * mutation below paints straight from it instead of an extra round-trip. */
export interface ChannelRefreshResult {
  added: number;
  channels: Channel[];
}

const CHANNELS_KEY = ["channels"] as const;

/** GET /api/channels — S2's table source. An empty table on the account's
 * first-ever call is seeded server-side within this same request
 * (routes.py), so the query's pending state doubles as S2's "auto-seeding"
 * loading affordance; a resolved empty array is the genuine ECg-4
 * no-dialogs case (Channels.tsx tells the two apart by isPending vs.
 * isSuccess, not by anything this hook needs to encode). */
export function useChannels(): UseQueryResult<Channel[], ApiError> {
  return useQuery({
    queryKey: CHANNELS_KEY,
    queryFn: () => apiFetch<Channel[]>("/api/channels"),
  });
}

/** PATCH /api/channels/{id} {enabled} — the S2 checkbox toggle (UX.md: "saves
 * immediately, no save button"). Optimistic: flips the row in the cache the
 * instant the click happens so the toggle feels instant, rolls back on
 * error, and reconciles with the server once the request settles. */
export function useToggleChannel(): UseMutationResult<
  ChannelPatchResult,
  ApiError,
  { id: number; enabled: boolean },
  { previous?: Channel[] }
> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, enabled }) =>
      apiFetch<ChannelPatchResult>(`/api/channels/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled }),
      }),
    onMutate: async ({ id, enabled }) => {
      await queryClient.cancelQueries({ queryKey: CHANNELS_KEY });
      const previous = queryClient.getQueryData<Channel[]>(CHANNELS_KEY);
      queryClient.setQueryData<Channel[]>(CHANNELS_KEY, (rows) =>
        rows?.map((row) => (row.id === id ? { ...row, enabled } : row)),
      );
      return { previous };
    },
    onError: (_err, _vars, context) => {
      if (context?.previous) {
        queryClient.setQueryData(CHANNELS_KEY, context.previous);
      }
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: CHANNELS_KEY });
    },
  });
}

/** PATCH /api/channels/bulk {channel_ids, enabled} — bulk enable/disable for
 * the S2 selection bar (Task 4). Same optimistic-flip/rollback shape as
 * `useToggleChannel` above, just applied to N rows in one cache write. */
export function useBulkToggleChannels(): UseMutationResult<
  { updated: number[] },
  ApiError,
  { ids: number[]; enabled: boolean },
  { previous?: Channel[] }
> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ ids, enabled }) =>
      apiFetch<{ updated: number[] }>("/api/channels/bulk", {
        method: "PATCH",
        body: JSON.stringify({ channel_ids: ids, enabled }),
      }),
    onMutate: async ({ ids, enabled }) => {
      await queryClient.cancelQueries({ queryKey: CHANNELS_KEY });
      const previous = queryClient.getQueryData<Channel[]>(CHANNELS_KEY);
      const idSet = new Set(ids);
      queryClient.setQueryData<Channel[]>(CHANNELS_KEY, (rows) =>
        rows?.map((row) => (idSet.has(row.id) ? { ...row, enabled } : row)),
      );
      return { previous };
    },
    onError: (_err, _vars, context) => {
      if (context?.previous) {
        queryClient.setQueryData(CHANNELS_KEY, context.previous);
      }
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: CHANNELS_KEY });
    },
  });
}

/** POST /api/channels/refresh — "Refresh dialogs" header action (F3 step 1):
 * re-seeds from the Telegram account, adding new dialogs while leaving
 * existing rows' `enabled` untouched (ARCH §4). */
export function useRefreshChannels(): UseMutationResult<ChannelRefreshResult, ApiError, void> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<ChannelRefreshResult>("/api/channels/refresh", { method: "POST" }),
    onSuccess: (data) => {
      // Paint the response's full list immediately (see ChannelRefreshResult
      // doc above) instead of waiting on a follow-up GET, then invalidate so
      // the query is marked fresh for any other subscriber/refetch.
      queryClient.setQueryData(CHANNELS_KEY, data.channels);
      void queryClient.invalidateQueries({ queryKey: CHANNELS_KEY });
    },
  });
}

// ---------------------------------------------------------------------------
// Scans / proxies / subscription (ARCH §4 "Scans"/"Proxies / pool"/
// "Subscription output" tables; S1 Proxies page + S2 Scan-now wiring,
// TASKS.md T13). Shapes defined here rather than lib/types.ts, same
// convention T5/T7 set above.

/** One `GET /api/proxies` row — mirrors `ProxyResponse` (backend
 * api/models.py) field-for-field. `raw_uri` is present because the backend
 * always includes it (ARCH §9), even though this task's read-only table
 * doesn't render it — row-level copy/QR actions are T21 scope. */
export interface Proxy {
  id: number;
  protocol: "vmess" | "vless" | "trojan" | "ss";
  address: string;
  port: number;
  remark: string | null;
  transport: string | null;
  security: string | null;
  status: "untested" | "working" | "dead" | "blacklisted";
  latency_ms: number | null;
  speed_kbps: number | null;
  country_code: string | null;
  pinned: boolean;
  first_channel_title: string | null;
  last_tested: number | null;
  raw_uri: string;
  /** Transient client-only flag: true while a manual test (003) is running
   * for this row, driven by the `proxy_testing` WS frame (lib/ws.ts). Never
   * sent by the REST API — absent on a fresh fetch, so it clears on
   * reconnect. */
  testing?: boolean;
}

/** `GET /api/scan/status` response — mirrors `ScanStatusResponse`. */
export interface ScanStatus {
  state: "idle" | "scanning" | "testing" | "revalidating" | "backfilling";
  channel: number | null;
  tested: number;
  total: number;
  next_scan_at: number | null;
  flood_wait_until: number | null;
}

/** `POST /api/scan` response. */
export interface ScanStartResult {
  status: "started" | "queued";
}

const PROXIES_KEY = ["proxies"] as const;
const SCAN_STATUS_KEY = ["scan", "status"] as const;

/** GET /api/proxies — S1's table source. `status` is the one ARCH §4 query
 * param T21 drives from the server side (Toolbar's Status filter, UX.md
 * S1): switching off the default `"working"` view means rows the base
 * fetch never contains (dead/untested/blacklisted aren't in the default
 * payload), so it has to be a real refetch, not client-side filtering.
 * Protocol/country/search/sort/pinned-only (T20 also supports the first
 * four as query params) are deliberately kept client-side in Proxies.tsx
 * instead: `PROXIES_KEY` (no params) is the exact cache key `lib/ws.ts`'s
 * `proxy_upsert`/`proxy_remove` frames write into (that file is frozen/out
 * of scope for this task), so the default `status="working"` call keeps
 * that literal key — and stays live-updating — while only a non-default
 * status opens a second, separate (non-live) cached query. `polling` stays
 * T13's poll-refresh stand-in for scans in progress, unchanged.
 */
export function useProxies(options?: {
  polling?: boolean;
  status?: Proxy["status"];
}): UseQueryResult<Proxy[], ApiError> {
  const status = options?.status;
  const isDefault = !status || status === "working";
  const queryKey = isDefault ? PROXIES_KEY : ([...PROXIES_KEY, { status }] as const);
  const path = isDefault ? "/api/proxies" : `/api/proxies?status=${encodeURIComponent(status)}`;
  return useQuery({
    queryKey,
    queryFn: () => apiFetch<Proxy[]>(path),
    refetchInterval: options?.polling ? 1000 : false,
  });
}

/** `PATCH /api/proxies/{id}` response (ARCH §4): `{id, pinned, status}` —
 * always both fields, whichever one the request patched. */
export interface ProxyPatchResult {
  id: number;
  pinned: boolean;
  status: Proxy["status"];
}

/** PATCH /api/proxies/{id} {pinned} — RowActions' Pin toggle (UX.md S1 row
 * actions / F4 step 2: "floats to the top and survives a re-sort").
 * Optimistic against the default (live, `status="working"`) cache entry —
 * the only one RowActions ever renders rows from, since the non-default
 * status queries above are the Blacklisted-filter concern `useSetProxyStatus`
 * below handles. Mirrors `useToggleChannel`'s optimistic-update/rollback
 * shape.
 */
export function usePinProxy(): UseMutationResult<
  ProxyPatchResult,
  ApiError,
  { id: number; pinned: boolean },
  { previous?: Proxy[] }
> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, pinned }) =>
      apiFetch<ProxyPatchResult>(`/api/proxies/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ pinned }),
      }),
    onMutate: async ({ id, pinned }) => {
      await queryClient.cancelQueries({ queryKey: PROXIES_KEY });
      const previous = queryClient.getQueryData<Proxy[]>(PROXIES_KEY);
      queryClient.setQueryData<Proxy[]>(PROXIES_KEY, (rows) =>
        rows?.map((row) => (row.id === id ? { ...row, pinned } : row)),
      );
      return { previous };
    },
    onError: (_err, _vars, context) => {
      if (context?.previous) {
        queryClient.setQueryData(PROXIES_KEY, context.previous);
      }
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: PROXIES_KEY });
    },
  });
}

/** PATCH /api/proxies/{id} {status} — RowActions' Blacklist toggle (UX.md
 * S1 row actions / F4 steps 3-4, FR-27/28, AC-V4 remainder). Blacklisting
 * optimistically removes the row from the default (`status="working"`)
 * cache entry immediately — "no confirm modal, no undo" (FR-28) means the
 * UI can't wait on the round trip. Un-blacklisting (from the Blacklisted
 * filter view) skips that optimistic step: that view isn't reading off
 * `PROXIES_KEY` (the default-status cache entry), so there's nothing to
 * remove from ahead of the request — `onSettled`'s invalidate is enough
 * to move the row back into the default view once it refetches. Mirrors
 * `usePinProxy`'s optimistic-update/rollback shape.
 */
export function useSetProxyStatus(): UseMutationResult<
  ProxyPatchResult,
  ApiError,
  { id: number; status: "blacklisted" | "untested" },
  { previous?: Proxy[] }
> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, status }) =>
      apiFetch<ProxyPatchResult>(`/api/proxies/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    onMutate: async ({ id, status }) => {
      await queryClient.cancelQueries({ queryKey: PROXIES_KEY });
      const previous = queryClient.getQueryData<Proxy[]>(PROXIES_KEY);
      if (status === "blacklisted") {
        queryClient.setQueryData<Proxy[]>(PROXIES_KEY, (rows) => rows?.filter((row) => row.id !== id));
      }
      return { previous };
    },
    onError: (_err, _vars, context) => {
      if (context?.previous) {
        queryClient.setQueryData(PROXIES_KEY, context.previous);
      }
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: PROXIES_KEY });
    },
  });
}

/** POST /api/proxies/test {proxy_ids, mode} — S1 bulk-selection "Test
 * latency"/"Speed test" actions (003 Task 5). `202 {status:"started"|
 * "queued"}` — mirrors `useStartScan`'s response shape (`queued` when the
 * single-scan lock is already held; ARCH §4/003 SPEC). No `onMutate`
 * optimistic write: unlike `usePinProxy`/`useSetProxyStatus`, a test's
 * outcome isn't known client-side — the scheduler pushes `proxy_upsert`/
 * `proxy_remove` over WS as results land (`lib/ws.ts`, already wired into
 * `PROXIES_KEY`). `onSettled` invalidates `PROXIES_KEY` so the table is
 * guaranteed fresh even if a WS frame was missed. */
export function useTestProxies(): UseMutationResult<
  { status: "started" | "queued" },
  ApiError,
  { ids: number[]; mode: "latency" | "speed" }
> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ ids, mode }) =>
      apiFetch<{ status: "started" | "queued" }>("/api/proxies/test", {
        method: "POST",
        body: JSON.stringify({ proxy_ids: ids, mode }),
      }),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: PROXIES_KEY });
    },
  });
}

/** GET /api/scan/status — the T13 polled stand-in for the live StatusStrip
 * (T16 replaces this with a WS `status` push; AppShell's StatusStrip slot
 * stays empty until then, ARCH §5). Polls every ~1s while a scan is active
 * (any state other than `idle`) and stops once it settles back to `idle` —
 * `useStartScan`'s `onSuccess` invalidates this query so a fresh POST
 * always resumes the poll immediately even from a fully-stopped interval. */
export function useScanStatus(): UseQueryResult<ScanStatus, ApiError> {
  return useQuery({
    queryKey: SCAN_STATUS_KEY,
    queryFn: () => apiFetch<ScanStatus>("/api/scan/status"),
    refetchInterval: (query) => (query.state.data?.state !== "idle" ? 1000 : false),
  });
}

/** POST /api/scan — "Scan now" (S2 primary action; also S1's ECg-3
 * empty-state CTA, UX.md S1 states). `202 {status:"started"|"queued"}` —
 * `queued` when the single-scan lock is already held (ARCH §4/FR-20).
 * Invalidates `scan/status` so the poll above picks the running scan up on
 * its very next tick regardless of which screen fired the mutation. */
export function useStartScan(): UseMutationResult<ScanStartResult, ApiError, void> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<ScanStartResult>("/api/scan", { method: "POST" }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: SCAN_STATUS_KEY });
    },
  });
}

/** POST /api/backfill {minutes} — M2's Start/Queue backfill primary action
 * (T26, VR-8 1-10080 minutes client-side-mirrored in BackfillModal.tsx;
 * the backend re-validates the same range and 400s `invalid_minutes` on a
 * mismatch). `202 {status:"started"|"queued"}` — same response shape as
 * `useStartScan` above, `queued` meaning the backfill will run once the
 * in-flight scan finishes (ARCH §4/UX.md M2), not that it was dropped.
 * Not in TASKS.md T26's predicted file list (only routes.py/models.py/
 * scheduler/loop.py + the two frontend files were), but CONVENTIONS.md's
 * "all REST access through lib/api.ts hooks, no fetch in components" rule
 * still applies — same authorized-deviation shape T21/T25 already
 * documented for this file. */
export function useStartBackfill(): UseMutationResult<ScanStartResult, ApiError, { minutes: number }> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body) =>
      apiFetch<ScanStartResult>("/api/backfill", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: SCAN_STATUS_KEY });
    },
  });
}

// ---------------------------------------------------------------------------
// Settings (ARCH §4 "Settings" table; S3 Settings page, TASKS.md T25). Shapes
// defined here rather than lib/types.ts, same convention the sections above
// use — T25 only touches this file, Settings.tsx and SettingsForm.tsx.

/** `GET`/`PUT /api/settings` response shape — mirrors backend
 * `SettingsResponse` field-for-field (ARCH §4 "the 6 knobs"). The `settings`
 * table is always seeded with defaults on first backend startup (ARCH §3),
 * so this is never partial/undefined once the query resolves. */
export interface Settings {
  scan_interval_min: number;
  test_workers: number;
  connect_timeout_s: number;
  probe_timeout_s: number;
  probe_url: string;
  speed_url: string;
  speedtest_top_n: number;
}

const SETTINGS_KEY = ["settings"] as const;

/** GET /api/settings — S3's form source (SettingsForm.tsx). */
export function useSettings(): UseQueryResult<Settings, ApiError> {
  return useQuery({
    queryKey: SETTINGS_KEY,
    queryFn: () => apiFetch<Settings>("/api/settings"),
  });
}

/** PUT /api/settings — S3 Save (VR-3..9 validated client-side before this
 * ever fires; the backend re-validates the same ranges server-side and
 * 400s with `{field, message}` on mismatch, EC-9). Writes the response
 * straight into the cache (same "paint from the mutation response" shape
 * `useRefreshChannels` uses above) so `Settings.tsx` sees its own save
 * land without an extra round-trip GET. */
export function useUpdateSettings(): UseMutationResult<Settings, ApiError, Settings> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body) =>
      apiFetch<Settings>("/api/settings", {
        method: "PUT",
        body: JSON.stringify(body),
      }),
    onSuccess: (data) => {
      queryClient.setQueryData(SETTINGS_KEY, data);
    },
  });
}

/** The absolute `/sub` URL the user pastes into a v2rayNG-style client (F1
 * step 8, ARCH §4 `GET /sub`). Not a query hook — `/sub`'s body is fetched
 * by the *subscription client*, never by this app; the frontend only ever
 * needs the URL string itself to display/copy, so this is a plain builder,
 * not a REST call. */
export function subscriptionUrl(): string {
  return `${window.location.origin}/sub`;
}

/** Like `apiFetch`, but for the one non-JSON success body this file talks
 * to (`GET /api/export` returns `text/plain`) — the ARCH §7 error envelope
 * is still JSON on failure, so the error-parsing branch is shared logic,
 * duplicated here rather than generalizing `apiFetch<T>` into a
 * content-type-switching function for a single caller. */
async function apiFetchText(path: string): Promise<string> {
  const res = await fetchWithTimeout(path);
  if (!res.ok) {
    let envelope: ApiErrorEnvelope | undefined;
    try {
      envelope = (await res.json()) as ApiErrorEnvelope;
    } catch {
      envelope = undefined;
    }
    if (envelope?.error) {
      throw new ApiError(res.status, envelope.error.code, envelope.error.message, envelope.error.retry_after);
    }
    throw new ApiError(res.status, "unknown_error", res.statusText || "Request failed");
  }
  return res.text();
}

/** GET /api/export?format=txt — plain newline-joined `raw_uri`s (ARCH §4),
 * backing SubscriptionBar's Export menu ("download .txt" / "copy all").
 * Modeled as a mutation (not a query): it's a one-off user-triggered
 * action producing a value to hand to a Blob download or the clipboard,
 * not cached server state to render — same "no fetch in components" rule
 * (CONVENTIONS.md), just via the other TanStack Query primitive. */
export function useExportText(): UseMutationResult<string, ApiError, void> {
  return useMutation({
    mutationFn: () => apiFetchText("/api/export?format=txt"),
  });
}
