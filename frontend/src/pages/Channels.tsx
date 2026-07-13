// pages/Channels.tsx — S2 (manage which Telegram channels/groups are
// scanned). Header actions, the channel table, and every state UX.md S2
// defines (loading/seeding, no-dialogs ECg-4, error). Scan now is wired
// here (T13, POST /api/scan via lib/api.ts's useStartScan). T22 adds the S2
// toolbar's client-side search (title/@username) and column sort — same
// split as Proxies.tsx/ProxyTable.tsx: this page owns filter/sort state and
// the derived array, ChannelTable.tsx stays presentational. T26 wires the
// M2 Backfill modal (`useStartBackfill`), replacing the disabled T7/T13
// placeholder button — the modal's own Start/Queue label reads live off
// `useScanStatus()`, added here for exactly that (this page didn't need
// scan-status before).

import { useEffect, useMemo, useState } from "react";

import BackfillModal from "@/components/BackfillModal";
import ChannelTable, { type SortColumn, type SortDir } from "@/components/ChannelTable";
import {
  ApiError,
  type Channel,
  useBulkToggleChannels,
  useChannels,
  useRefreshChannels,
  useScanStatus,
  useStartBackfill,
  useStartScan,
  useToggleChannel,
} from "@/lib/api";

/** `null`s (never-scanned channels) always sort last regardless of
 * direction — same convention ProxyTable.tsx/Proxies.tsx use for "—" cells:
 * least useful, not smallest. */
function compareValues(a: string | number | null, b: string | number | null): number {
  if (a === null && b === null) return 0;
  if (a === null) return 1;
  if (b === null) return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b));
}

function sortValue(channel: Channel, column: SortColumn): string | number | null {
  switch (column) {
    case "title":
      return channel.title;
    case "last_scanned":
      return channel.last_scanned;
    case "configs_found":
      return channel.configs_found;
  }
}

// DESIGN.md §5 button states, reused across the three header actions —
// duplicated (not imported) from LoginSteps.tsx's equivalent constants since
// T7's file scope doesn't extend to extracting a shared component.
const PRIMARY_BUTTON =
  "inline-flex h-touch items-center justify-center gap-2 rounded-md bg-accent px-4 text-label text-accent-foreground transition-colors duration-fast hover:bg-accent-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background active:scale-[0.98] disabled:cursor-not-allowed disabled:bg-surface-raised disabled:text-faint-foreground";
const SECONDARY_BUTTON =
  "inline-flex h-touch items-center justify-center gap-2 rounded-md border border-border bg-transparent px-4 text-label text-foreground transition-colors duration-fast hover:bg-surface-overlay focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background active:scale-[0.98] disabled:cursor-not-allowed disabled:border-border disabled:text-faint-foreground disabled:hover:bg-transparent";

/** Ticks a flood-wait `retry_after` down to 0 once per second — same pattern
 * as LoginSteps.tsx's countdown (S4), reimplemented locally: this task's
 * file scope is Channels.tsx/ChannelTable.tsx/api.ts, not a shared hook. */
function useCountdown(seconds: number | undefined): number {
  const [remaining, setRemaining] = useState(seconds ?? 0);
  useEffect(() => {
    setRemaining(seconds ?? 0);
    if (!seconds) return undefined;
    const interval = window.setInterval(() => setRemaining((prev) => Math.max(0, prev - 1)), 1000);
    return () => window.clearInterval(interval);
  }, [seconds]);
  return remaining;
}

export default function Channels() {
  const channelsQuery = useChannels();
  const refreshChannels = useRefreshChannels();
  const toggleChannel = useToggleChannel();
  const bulkToggleChannels = useBulkToggleChannels();
  const startScan = useStartScan();
  const startBackfill = useStartBackfill();
  const scanStatusQuery = useScanStatus();
  const [savingIds, setSavingIds] = useState<Set<number>>(new Set());
  // T4 (002-channel-bulk-actions): rows checked for a bulk enable/disable,
  // same Set<number> pattern as `savingIds` above. Not cleared on search —
  // per the mini-spec AC a row filtered out of view may stay "selected but
  // not visible" and still count toward the next bulk action.
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [isBackfillModalOpen, setIsBackfillModalOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [sortColumn, setSortColumn] = useState<SortColumn | null>(null);
  const [sortDir, setSortDir] = useState<SortDir>("asc");
  const [floodWaitSeconds, setFloodWaitSeconds] = useState<number | undefined>(undefined);
  const countdown = useCountdown(floodWaitSeconds);
  const isFloodWaiting = floodWaitSeconds !== undefined && countdown > 0;
  // Inline confirmation of the POST /api/scan result (T13 AC: "on 202 it
  // should reflect started/queued — a toast or inline state"). Inline
  // chosen over a toast: this page has no toast infrastructure yet
  // (SubscriptionBar.tsx's is local to that file, T13 doc comment) and the
  // real-time follow-through (status advancing) is S1's job, not this
  // banner's — it just confirms the click landed. No auto-dismiss timer:
  // it simply gets replaced by the next scan click, same as the FloodWait
  // banner below being driven by its own state.
  const [actionMessage, setActionMessage] = useState<string | undefined>(undefined);

  function handleRefresh() {
    setFloodWaitSeconds(undefined);
    refreshChannels.mutate(undefined, {
      onError: (err) => {
        // EC-4 / UX.md S2 error state: FloodWait on refresh shows a
        // countdown banner and disables refresh — any other failure just
        // leaves the last-known table as-is (no banner needed for a single
        // failed background action).
        if (err instanceof ApiError && err.code === "flood_wait" && err.retryAfter !== undefined) {
          setFloodWaitSeconds(err.retryAfter);
        }
      },
    });
  }

  function handleScanNow() {
    setActionMessage(undefined);
    startScan.mutate(undefined, {
      onSuccess: (data) => {
        setActionMessage(
          data.status === "queued"
            ? "Scan queued — a scan is already running."
            : "Scan started — see the Proxies page for progress.",
        );
      },
      onError: (err) => {
        setActionMessage(err instanceof ApiError ? err.message : "Could not start scan.");
      },
    });
  }

  function handleBackfillStart(minutes: number) {
    // UX.md M2: "On start: modal closes, status strip shows backfill
    // progress" — closes immediately, doesn't wait on the round trip.
    setIsBackfillModalOpen(false);
    setActionMessage(undefined);
    startBackfill.mutate(
      { minutes },
      {
        onSuccess: (data) => {
          setActionMessage(
            data.status === "queued"
              ? "Backfill queued — running after the current scan."
              : "Backfill started — see the Proxies page for progress.",
          );
        },
        onError: (err) => {
          setActionMessage(err instanceof ApiError ? err.message : "Could not start backfill.");
        },
      },
    );
  }

  function handleSort(column: SortColumn) {
    if (column === sortColumn) {
      setSortDir((dir) => (dir === "asc" ? "desc" : "asc"));
    } else {
      setSortColumn(column);
      setSortDir("asc");
    }
  }

  function handleToggle(id: number, enabled: boolean) {
    setSavingIds((prev) => new Set(prev).add(id));
    toggleChannel.mutate(
      { id, enabled },
      {
        onSettled: () => {
          setSavingIds((prev) => {
            const next = new Set(prev);
            next.delete(id);
            return next;
          });
        },
      },
    );
  }

  function handleToggleSelect(id: number) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  }

  // Select-all operates on `sorted` — the already-filtered/visible rows
  // (TASKS.md T4 AC: "selects only the narrowed set, not hidden rows"), not
  // the unfiltered `channels`.
  function handleToggleSelectAll(checked: boolean) {
    setSelectedIds(checked ? new Set(sorted.map((c) => c.id)) : new Set());
  }

  function handleBulkToggle(enabled: boolean) {
    const ids = Array.from(selectedIds);
    if (ids.length === 0) return;
    bulkToggleChannels.mutate(
      { ids, enabled },
      {
        // Clears-on-success (mini-spec AC: "pick clears-on-success" — the
        // bar is for taking action, not reviewing status). A failed/rolled
        // back request leaves selection as-is so the user can retry.
        onSuccess: () => setSelectedIds(new Set()),
      },
    );
  }

  const channels = channelsQuery.data;
  // The query's first-ever pending state (no cached data yet) is the exact
  // moment GET /api/channels may be seeding server-side (routes.py) — UX.md
  // S2's "auto-seed running" spinner and its generic "Loading" state collapse
  // into one and the same observable moment from the frontend's point of
  // view, since nothing in the response tells them apart (see useChannels
  // doc in lib/api.ts).
  const isInitialLoading = channelsQuery.isPending;
  const isEmpty = channels !== undefined && channels.length === 0;

  // AC: "search box narrows the channel list (matches title/@username)".
  const filtered = useMemo(() => {
    if (!channels) return [];
    const query = search.trim().toLowerCase();
    if (!query) return channels;
    return channels.filter((c) => {
      const haystack = `${c.title} ${c.username ?? ""}`.toLowerCase();
      return haystack.includes(query);
    });
  }, [channels, search]);

  const sorted = useMemo(() => {
    if (sortColumn === null) return filtered;
    const rows = [...filtered];
    rows.sort((a, b) => {
      const cmp = compareValues(sortValue(a, sortColumn), sortValue(b, sortColumn));
      return sortDir === "asc" ? cmp : -cmp;
    });
    return rows;
  }, [filtered, sortColumn, sortDir]);

  const noSearchMatches = channels !== undefined && channels.length > 0 && sorted.length === 0;

  return (
    <div className="flex h-full flex-col gap-5 p-5">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-title text-foreground">Channels</h1>
        <div className="flex items-center gap-2">
          <button
            type="button"
            className={SECONDARY_BUTTON}
            onClick={handleRefresh}
            disabled={refreshChannels.isPending || isFloodWaiting || isInitialLoading}
            aria-busy={refreshChannels.isPending}
          >
            {refreshChannels.isPending ? "Refreshing…" : "Refresh dialogs"}
          </button>
          <button
            type="button"
            className={SECONDARY_BUTTON}
            onClick={() => setIsBackfillModalOpen(true)}
          >
            Backfill
          </button>
          <button
            type="button"
            className={PRIMARY_BUTTON}
            onClick={handleScanNow}
            disabled={startScan.isPending}
            aria-busy={startScan.isPending}
          >
            {startScan.isPending ? "Starting…" : "Scan now"}
          </button>
        </div>
      </header>

      {actionMessage && (
        <div
          role="status"
          aria-live="polite"
          className="rounded-md border border-border bg-surface-raised px-4 py-3 text-label text-foreground"
        >
          {actionMessage}
        </div>
      )}

      {isFloodWaiting && (
        <div
          role="alert"
          className="rounded-md border border-warning bg-warning-muted px-4 py-3 text-label text-warning"
        >
          Telegram rate limit — retrying in {countdown}s
        </div>
      )}

      {!isInitialLoading && channels !== undefined && channels.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-surface-raised px-4 py-3">
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search title, @username…"
            aria-label="Search channels"
            className="h-touch min-w-0 flex-1 rounded-md border border-border bg-surface px-3 text-body text-foreground placeholder:text-faint-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised"
          />
        </div>
      )}

      {isInitialLoading && (
        <div
          role="status"
          className="flex flex-1 flex-col items-center justify-center gap-3 text-center"
        >
          <span
            aria-hidden="true"
            className="h-6 w-6 rounded-full border-2 border-accent border-t-transparent motion-safe:animate-spin"
          />
          <p className="text-body text-muted-foreground">Loading your Telegram dialogs…</p>
        </div>
      )}

      {!isInitialLoading && channelsQuery.isError && channels === undefined && (
        <div role="alert" className="flex flex-1 flex-col items-center justify-center gap-3 text-center">
          <p className="text-body text-danger">
            {channelsQuery.error instanceof ApiError
              ? channelsQuery.error.message
              : "Could not load channels."}
          </p>
          <button type="button" className={SECONDARY_BUTTON} onClick={() => void channelsQuery.refetch()}>
            Retry
          </button>
        </div>
      )}

      {!isInitialLoading && channels !== undefined && isEmpty && (
        <div role="status" className="flex flex-1 flex-col items-center justify-center text-center">
          <p className="text-body text-muted-foreground">No channels or groups found on this account.</p>
        </div>
      )}

      {!isInitialLoading && noSearchMatches && (
        <div role="status" className="flex flex-1 flex-col items-center justify-center text-center">
          <p className="text-body text-muted-foreground">No channels match &quot;{search.trim()}&quot;.</p>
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
            <button
              type="button"
              className={SECONDARY_BUTTON}
              onClick={() => handleBulkToggle(true)}
              disabled={bulkToggleChannels.isPending}
              aria-busy={bulkToggleChannels.isPending}
            >
              Enable selected
            </button>
            <button
              type="button"
              className={SECONDARY_BUTTON}
              onClick={() => handleBulkToggle(false)}
              disabled={bulkToggleChannels.isPending}
              aria-busy={bulkToggleChannels.isPending}
            >
              Disable selected
            </button>
          </div>
        </div>
      )}

      {!isInitialLoading && channels !== undefined && sorted.length > 0 && (
        <ChannelTable
          channels={sorted}
          onToggle={handleToggle}
          savingIds={savingIds}
          sortColumn={sortColumn}
          sortDir={sortDir}
          onSort={handleSort}
          selectedIds={selectedIds}
          onToggleSelect={handleToggleSelect}
          onToggleSelectAll={handleToggleSelectAll}
        />
      )}

      {isBackfillModalOpen && (
        <BackfillModal
          isScanRunning={scanStatusQuery.data !== undefined && scanStatusQuery.data.state !== "idle"}
          onClose={() => setIsBackfillModalOpen(false)}
          onStart={handleBackfillStart}
        />
      )}
    </div>
  );
}
