// pages/Proxies.tsx — S1 (the working pool): subscription bar, toolbar and
// the full interactive proxy table (UX.md S1 + F2/F4, ARCH §5). T21 turned
// T13's minimal read-only table into the "full S1 table experience":
// search/filter/sort/pinned-only/columns via Toolbar, a virtualized
// ProxyTable, and hover row actions (copy/QR/pin) via RowActions + QRModal.
// T23 adds the fourth row action: blacklist/restore (FR-27/28, AC-V4
// remainder) via `useSetProxyStatus`, plus the Blacklisted status filter.
//
// Search/protocol/country/pinned-only/sort stay entirely client-side over
// whatever `useProxies()` already returned — that keeps the query cache
// key ["proxies"] (see lib/api.ts) so `lib/ws.ts`'s live `proxy_upsert`/
// `proxy_remove` frames keep landing here exactly as they did before this
// task (that file is frozen/out of scope). Only the Status filter forces a
// real refetch (dead/untested/blacklisted rows aren't in the default
// `status=working` payload at all) — see `useProxies`'s doc in lib/api.ts.

import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import ProxyTable, { type SortColumn, type SortDir, type ToggleableColumn, TOGGLEABLE_COLUMNS } from "@/components/ProxyTable";
import QRModal from "@/components/QRModal";
import SubscriptionBar from "@/components/SubscriptionBar";
import Toolbar, { type ProtocolFilter, type StatusFilter } from "@/components/Toolbar";
import {
  ApiError,
  usePinProxy,
  useSetProxyStatus,
  useChannels,
  useProxies,
  useScanStatus,
  useStartScan,
  useTestProxies,
  type Proxy,
} from "@/lib/api";
import { useConnectionStatus } from "@/lib/ws";

const PRIMARY_BUTTON =
  "inline-flex h-touch items-center justify-center gap-2 rounded-md bg-accent px-4 text-label text-accent-foreground transition-colors duration-fast hover:bg-accent-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background active:scale-[0.98] disabled:cursor-not-allowed disabled:bg-surface-raised disabled:text-faint-foreground";
const SECONDARY_BUTTON =
  "inline-flex h-touch items-center justify-center gap-2 rounded-md border border-border bg-transparent px-4 text-label text-foreground transition-colors duration-fast hover:bg-surface-overlay focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background active:scale-[0.98] disabled:cursor-not-allowed disabled:border-border disabled:text-faint-foreground disabled:hover:bg-transparent";

/** Same duration-token-read + auto-dismiss shape `SubscriptionBar.tsx`'s
 * local `useToast` already uses (DESIGN.md §5 Toast) — this page needs its
 * own instance (not that component's) since Copy/Pin/QR toasts fire from
 * here, not from SubscriptionBar. */
function readDurationMs(token: string, fallbackMs: number): number {
  if (typeof window === "undefined") return fallbackMs;
  const raw = getComputedStyle(document.documentElement).getPropertyValue(token).trim();
  const parsed = Number.parseFloat(raw);
  if (!Number.isFinite(parsed)) return fallbackMs;
  return raw.endsWith("ms") ? parsed : parsed * 1000;
}

function useToast() {
  const [message, setMessage] = useState<string | null>(null);
  const timeoutRef = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timeoutRef.current), []);
  function show(next: string) {
    setMessage(next);
    window.clearTimeout(timeoutRef.current);
    timeoutRef.current = window.setTimeout(() => setMessage(null), readDurationMs("--dur-toast", 4000));
  }
  return { message, show };
}

function sortValue(proxy: Proxy, column: SortColumn): string | number | null {
  switch (column) {
    case "country_code":
      return proxy.country_code;
    case "protocol":
      return proxy.protocol;
    case "address":
      return proxy.address;
    case "remark":
      return proxy.remark;
    case "latency_ms":
      return proxy.latency_ms;
    case "speed_kbps":
      return proxy.speed_kbps;
    case "first_channel_title":
      return proxy.first_channel_title;
    case "last_tested":
      return proxy.last_tested;
  }
}

/** `null`s always sort last regardless of direction — DESIGN.md's `"—"`
 * cell convention for untested/unknown values reads as "least useful",
 * not "smallest", so it shouldn't jump to the top on a descending sort. */
function compareValues(a: string | number | null, b: string | number | null): number {
  if (a === null && b === null) return 0;
  if (a === null) return 1;
  if (b === null) return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b));
}

function SkeletonRows() {
  return (
    <div
      role="status"
      aria-label="Loading proxies"
      className="flex flex-1 flex-col gap-1 rounded-md border border-border bg-surface p-2"
    >
      {Array.from({ length: 6 }).map((_, i) => (
        <div key={i} className="h-row rounded-sm bg-surface-raised motion-safe:animate-pulse" />
      ))}
    </div>
  );
}

export default function Proxies() {
  const channelsQuery = useChannels();
  const scanStatusQuery = useScanStatus();
  const startScan = useStartScan();
  const pinProxy = usePinProxy();
  const setProxyStatus = useSetProxyStatus();
  const testProxies = useTestProxies();
  const wsConnected = useConnectionStatus();
  const { message, show } = useToast();

  // Toolbar-owned filter/sort/column state (UX.md S1 toolbar; kept in the
  // page per CONVENTIONS.md "local UI state = useState", Toolbar/ProxyTable
  // stay presentational).
  const [search, setSearch] = useState("");
  const [protocol, setProtocol] = useState<ProtocolFilter>("all");
  const [country, setCountry] = useState<string | "all">("all");
  const [status, setStatus] = useState<StatusFilter>("working");
  const [pinnedOnly, setPinnedOnly] = useState(false);
  const [visibleColumns, setVisibleColumns] = useState<Set<ToggleableColumn>>(
    () => new Set(TOGGLEABLE_COLUMNS.map((c) => c.id)),
  );
  const [sortColumn, setSortColumn] = useState<SortColumn>("latency_ms");
  const [sortDir, setSortDir] = useState<SortDir>("asc");
  const [qrProxy, setQrProxy] = useState<Proxy | null>(null);
  const [pinningIds, setPinningIds] = useState<Set<number>>(new Set());
  const [blacklistingIds, setBlacklistingIds] = useState<Set<number>>(new Set());
  // T5 (003-manual-proxy-test): rows checked for a bulk manual test, same
  // pattern as 002 Channels.tsx's `selectedIds` — orthogonal to
  // search/sort/filter state (survives a manual test per TASKS.md AC).
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());

  const isScanActive = scanStatusQuery.data !== undefined && scanStatusQuery.data.state !== "idle";
  const proxiesQuery = useProxies({ polling: isScanActive || !wsConnected, status });

  const channels = channelsQuery.data;
  const enabledCount = channels?.filter((c) => c.enabled).length;
  const noChannelsEnabled = enabledCount !== undefined && enabledCount === 0;

  const proxies = proxiesQuery.data;
  const isInitialLoading = proxiesQuery.isPending;
  const isEmpty = proxies !== undefined && proxies.length === 0;

  const availableCountries = useMemo(() => {
    if (!proxies) return [];
    const codes = new Set<string>();
    for (const p of proxies) if (p.country_code) codes.add(p.country_code);
    return [...codes].sort();
  }, [proxies]);

  const filtered = useMemo(() => {
    if (!proxies) return [];
    const query = search.trim().toLowerCase();
    return proxies.filter((p) => {
      if (protocol !== "all" && p.protocol !== protocol) return false;
      if (country !== "all" && p.country_code !== country) return false;
      if (pinnedOnly && !p.pinned) return false;
      if (query) {
        const haystack = `${p.remark ?? ""} ${p.address} ${p.first_channel_title ?? ""}`.toLowerCase();
        if (!haystack.includes(query)) return false;
      }
      return true;
    });
  }, [proxies, protocol, country, pinnedOnly, search]);

  const sorted = useMemo(() => {
    const rows = [...filtered];
    rows.sort((a, b) => {
      if (a.pinned !== b.pinned) return a.pinned ? -1 : 1;
      const cmp = compareValues(sortValue(a, sortColumn), sortValue(b, sortColumn));
      return sortDir === "asc" ? cmp : -cmp;
    });
    return rows;
  }, [filtered, sortColumn, sortDir]);

  const noFilterMatches = proxies !== undefined && proxies.length > 0 && sorted.length === 0;

  function handleScanNow() {
    startScan.mutate();
  }

  function handleSort(column: SortColumn) {
    if (column === sortColumn) {
      setSortDir((dir) => (dir === "asc" ? "desc" : "asc"));
    } else {
      setSortColumn(column);
      setSortDir("asc");
    }
  }

  function handleToggleColumn(column: ToggleableColumn) {
    setVisibleColumns((prev) => {
      const next = new Set(prev);
      if (next.has(column)) next.delete(column);
      else next.add(column);
      return next;
    });
  }

  async function handleCopy(proxy: Proxy) {
    try {
      await navigator.clipboard.writeText(proxy.raw_uri);
      show("URI copied");
    } catch {
      show("Could not copy — copy the URI manually");
    }
  }

  function handlePin(proxy: Proxy) {
    const nextPinned = !proxy.pinned;
    setPinningIds((prev) => new Set(prev).add(proxy.id));
    pinProxy.mutate(
      { id: proxy.id, pinned: nextPinned },
      {
        onSettled: () => {
          setPinningIds((prev) => {
            const next = new Set(prev);
            next.delete(proxy.id);
            return next;
          });
        },
      },
    );
  }

  /** UX.md F4 steps 3-4: blacklisting a row removes it from the working
   * view immediately with a toast confirmation (FR-28: no confirm modal,
   * no undo); un-blacklisting from the Blacklisted filter view returns it
   * to testing rotation silently — AC-V4 only specs the toast for the
   * blacklist direction. */
  function handleBlacklistToggle(proxy: Proxy) {
    const nextStatus = proxy.status === "blacklisted" ? "untested" : "blacklisted";
    setBlacklistingIds((prev) => new Set(prev).add(proxy.id));
    setProxyStatus.mutate(
      { id: proxy.id, status: nextStatus },
      {
        onSuccess: () => {
          if (nextStatus === "blacklisted") show("Blacklisted");
        },
        onSettled: () => {
          setBlacklistingIds((prev) => {
            const next = new Set(prev);
            next.delete(proxy.id);
            return next;
          });
        },
      },
    );
  }

  function handleToggleSelect(id: number) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  // Select-all operates on `sorted` — the already-filtered/visible rows
  // (TASKS.md T5 AC: "narrowing the table with a search query then clicking
  // header-select checks only the narrowed set, not filtered-out rows"),
  // not the unfiltered `proxies`.
  function handleToggleSelectAll(checked: boolean) {
    setSelectedIds(checked ? new Set(sorted.map((p) => p.id)) : new Set());
  }

  function handleBulkTest(mode: "latency" | "speed") {
    const ids = Array.from(selectedIds);
    if (ids.length === 0) return;
    testProxies.mutate(
      { ids, mode },
      {
        // Clears-on-success (002 Task 4's same choice — "action bar, not a
        // status view"). A failed request leaves selection as-is so the
        // user can retry.
        onSuccess: () => setSelectedIds(new Set()),
      },
    );
  }

  // Blacklisted proxies can never enter a test batch (backend also refuses
  // to flip them, Task 1) — hiding the test buttons in the Blacklisted
  // status view is the clear-affordance option TASKS.md T5 calls out.
  const canBulkTest = status !== "blacklisted";

  return (
    <div className="flex h-full min-h-0 flex-col gap-4 p-5">
      <h1 className="sr-only">Proxies</h1>

      <SubscriptionBar />

      <Toolbar
        search={search}
        onSearchChange={setSearch}
        protocol={protocol}
        onProtocolChange={setProtocol}
        country={country}
        onCountryChange={setCountry}
        availableCountries={availableCountries}
        status={status}
        onStatusChange={setStatus}
        pinnedOnly={pinnedOnly}
        onPinnedOnlyChange={setPinnedOnly}
        visibleColumns={visibleColumns}
        onToggleColumn={handleToggleColumn}
      />

      {isInitialLoading && <SkeletonRows />}

      {!isInitialLoading && proxiesQuery.isError && proxies === undefined && (
        <div role="alert" className="flex flex-1 flex-col items-center justify-center gap-3 text-center">
          <p className="text-body text-danger">
            {proxiesQuery.error instanceof ApiError ? proxiesQuery.error.message : "Could not load proxies."}
          </p>
          <button type="button" className={SECONDARY_BUTTON} onClick={() => void proxiesQuery.refetch()}>
            Retry
          </button>
        </div>
      )}

      {!isInitialLoading && proxies !== undefined && isEmpty && noChannelsEnabled && (
        <div role="status" className="flex flex-1 flex-col items-center justify-center gap-3 text-center">
          <p className="text-body text-muted-foreground">No channels enabled yet</p>
          <Link to="/channels" className={SECONDARY_BUTTON}>
            Manage channels →
          </Link>
        </div>
      )}

      {!isInitialLoading && proxies !== undefined && isEmpty && !noChannelsEnabled && (
        <div role="status" className="flex flex-1 flex-col items-center justify-center gap-3 text-center">
          <p className="text-body text-muted-foreground">
            {/* `total` means "channels read" while a scan is reading and
                "configs tested" only once it reaches the test phase, so this
                "last scan found ..." copy is only truthful when idle. */}
            {scanStatusQuery.data?.state === "idle" && scanStatusQuery.data.total > 0
              ? `No working proxies yet — last scan found 0 working / ${scanStatusQuery.data.total} tested`
              : "No working proxies yet"}
          </p>
          <button
            type="button"
            className={PRIMARY_BUTTON}
            onClick={handleScanNow}
            disabled={isScanActive || startScan.isPending}
            aria-busy={startScan.isPending}
            title={isScanActive ? "scan already running" : undefined}
          >
            {startScan.isPending ? "Starting…" : "Scan now"}
          </button>
        </div>
      )}

      {!isInitialLoading && noFilterMatches && (
        <div role="status" className="flex flex-1 flex-col items-center justify-center gap-3 text-center">
          <p className="text-body text-muted-foreground">No proxies match your filters</p>
        </div>
      )}

      {selectedIds.size > 0 && (
        <div
          role="status"
          aria-live="polite"
          className="flex flex-wrap items-center gap-3 rounded-md border border-border bg-surface-raised px-4 py-3"
        >
          <p className="text-label text-foreground">{selectedIds.size} selected</p>
          <div className="flex items-center gap-2">
            {canBulkTest && (
              <>
                <button
                  type="button"
                  className={SECONDARY_BUTTON}
                  onClick={() => handleBulkTest("latency")}
                  disabled={testProxies.isPending}
                  aria-busy={testProxies.isPending}
                >
                  Test latency
                </button>
                <button
                  type="button"
                  className={SECONDARY_BUTTON}
                  onClick={() => handleBulkTest("speed")}
                  disabled={testProxies.isPending}
                  aria-busy={testProxies.isPending}
                >
                  Speed test
                </button>
              </>
            )}
            <button type="button" className={SECONDARY_BUTTON} onClick={() => setSelectedIds(new Set())}>
              Deselect all
            </button>
          </div>
        </div>
      )}

      {!isInitialLoading && sorted.length > 0 && (
        <ProxyTable
          proxies={sorted}
          visibleColumns={visibleColumns}
          sortColumn={sortColumn}
          sortDir={sortDir}
          onSort={handleSort}
          onCopy={(proxy) => void handleCopy(proxy)}
          onQr={setQrProxy}
          onPin={handlePin}
          onBlacklistToggle={handleBlacklistToggle}
          pinningIds={pinningIds}
          blacklistingIds={blacklistingIds}
          selectedIds={selectedIds}
          onToggleSelect={handleToggleSelect}
          onToggleSelectAll={handleToggleSelectAll}
        />
      )}

      <div aria-live="polite" role="status" className="sr-only">
        {message}
      </div>
      {message && (
        <div
          aria-hidden="true"
          className="pointer-events-none fixed bottom-5 left-1/2 -translate-x-1/2 rounded-md border border-border bg-surface-raised px-4 py-2 text-label text-foreground shadow-popover duration-base motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-2"
        >
          {message}
        </div>
      )}

      {qrProxy && <QRModal proxy={qrProxy} onClose={() => setQrProxy(null)} onCopy={(proxy) => void handleCopy(proxy)} />}
    </div>
  );
}
