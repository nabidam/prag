// pages/Channels.tsx — S2 (manage which Telegram channels/groups are
// scanned). Header actions, the channel table, and every state UX.md S2
// defines (loading/seeding, no-dialogs ECg-4, error). Scan now/Backfill
// render in their disabled state (wired in T13/T26 per TASKS.md T7 "Not
// doing") — Refresh dialogs is the only functional header action this task.

import { useEffect, useState } from "react";

import ChannelTable from "@/components/ChannelTable";
import { ApiError, useChannels, useRefreshChannels, useToggleChannel } from "@/lib/api";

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
  const [savingIds, setSavingIds] = useState<Set<number>>(new Set());
  const [floodWaitSeconds, setFloodWaitSeconds] = useState<number | undefined>(undefined);
  const countdown = useCountdown(floodWaitSeconds);
  const isFloodWaiting = floodWaitSeconds !== undefined && countdown > 0;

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

  const channels = channelsQuery.data;
  // The query's first-ever pending state (no cached data yet) is the exact
  // moment GET /api/channels may be seeding server-side (routes.py) — UX.md
  // S2's "auto-seed running" spinner and its generic "Loading" state collapse
  // into one and the same observable moment from the frontend's point of
  // view, since nothing in the response tells them apart (see useChannels
  // doc in lib/api.ts).
  const isInitialLoading = channelsQuery.isPending;
  const isEmpty = channels !== undefined && channels.length === 0;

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
            disabled
            aria-disabled="true"
            title="Backfill lands in a later update"
          >
            Backfill
          </button>
          <button
            type="button"
            className={PRIMARY_BUTTON}
            disabled
            aria-disabled="true"
            title="Scan now lands in a later update"
          >
            Scan now
          </button>
        </div>
      </header>

      {isFloodWaiting && (
        <div
          role="alert"
          className="rounded-md border border-warning bg-warning-muted px-4 py-3 text-label text-warning"
        >
          Telegram rate limit — retrying in {countdown}s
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

      {!isInitialLoading && channels !== undefined && channels.length > 0 && (
        <ChannelTable channels={channels} onToggle={handleToggle} savingIds={savingIds} />
      )}
    </div>
  );
}
