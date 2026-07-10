// pages/Proxies.tsx — S1 (the working pool): a polled status line standing
// in for the live StatusStrip until T16, the subscription bar, and a
// read-only proxy table (UX.md S1 + F1 steps 6-8, ARCH §5). Toolbar/sort/
// filter/virtualize/row-actions are T21 scope (UX.md's "full" table); this
// task's table is deliberately minimal — the AC's exact column list
// (status dot, protocol, address:port, remark, latency ms), not UX.md's
// full column set (flag/speed/source-channel/last-tested/row-actions).

import { Link } from "react-router-dom";

import SubscriptionBar from "@/components/SubscriptionBar";
import {
  ApiError,
  useChannels,
  useProxies,
  useScanStatus,
  useStartScan,
  type Proxy,
  type ScanStatus,
} from "@/lib/api";

const PRIMARY_BUTTON =
  "inline-flex h-touch items-center justify-center gap-2 rounded-md bg-accent px-4 text-label text-accent-foreground transition-colors duration-fast hover:bg-accent-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background active:scale-[0.98] disabled:cursor-not-allowed disabled:bg-surface-raised disabled:text-faint-foreground";
const SECONDARY_BUTTON =
  "inline-flex h-touch items-center justify-center gap-2 rounded-md border border-border bg-transparent px-4 text-label text-foreground transition-colors duration-fast hover:bg-surface-overlay focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background active:scale-[0.98] disabled:cursor-not-allowed disabled:border-border disabled:text-faint-foreground disabled:hover:bg-transparent";

/** UX.md S1 status-strip copy, adapted to plain text (the DESIGN §1 "live
 * wire" pulse/sweep signature is explicitly StatusStrip's job, T16 — this
 * polled stand-in is deliberately plain). `channel` is a numeric Telegram
 * peer id (ARCH §4); `channelTitle` resolves it via the already-fetched
 * channels list so the line reads "Scanning <title>…" like UX.md shows,
 * falling back to the id-less generic text if the title isn't known yet. */
function statusLineText(status: ScanStatus, channelTitle: string | undefined): string {
  switch (status.state) {
    case "idle":
      return "Idle";
    case "scanning":
      return channelTitle ? `Scanning ${channelTitle}…` : "Scanning…";
    case "testing":
      return `Testing ${status.tested}/${status.total}`;
    case "revalidating":
      return `Revalidating ${status.tested}/${status.total}`;
    case "backfilling":
      return `Backfilling ${status.tested}/${status.total}`;
  }
}

function StatusLine(props: {
  status: ScanStatus | undefined;
  channelTitle: string | undefined;
  workingCount: number | undefined;
}) {
  const isActive = props.status !== undefined && props.status.state !== "idle";
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex items-center gap-2 rounded-md border border-border bg-surface-raised px-4 py-2 text-label text-foreground"
    >
      <span
        aria-hidden="true"
        className={`h-2 w-2 shrink-0 rounded-full ${isActive ? "bg-accent" : "bg-neutral"}`}
      />
      <span>{props.status ? statusLineText(props.status, props.channelTitle) : "Loading status…"}</span>
      {props.workingCount !== undefined && (
        <span className="text-muted-foreground">· {props.workingCount} working</span>
      )}
    </div>
  );
}

/** DESIGN.md §2 latency heat tiers (fast ≤150ms / mid ≤400ms / slow >400ms).
 * The full micro-heatbar underbar (DESIGN.md §1/§6) is T21's "full
 * ProxyTable" territory — this minimal table only tints the value text. */
function latencyClass(ms: number | null): string {
  if (ms === null) return "text-faint-foreground";
  if (ms <= 150) return "text-lat-fast";
  if (ms <= 400) return "text-lat-mid";
  return "text-lat-slow";
}

function ProxyRow(props: { proxy: Proxy }) {
  const { proxy } = props;
  // Every row from GET /api/proxies is `status:"working"` today (T12 scope:
  // no query-param filtering yet, ARCH §4 default view) — the dot still
  // branches on `status` (DESIGN.md "status never color-only" — working
  // uses --accent, everything else --neutral) so it stays correct once T20
  // adds other statuses to this same endpoint.
  const dotClass = proxy.status === "working" ? "bg-accent" : "bg-neutral";
  return (
    <tr className="h-row border-b border-border transition-colors duration-fast last:border-b-0 hover:bg-surface-overlay">
      <td className="w-touch px-2 py-1">
        <span aria-hidden="true" className={`inline-block h-2 w-2 shrink-0 rounded-full ${dotClass}`} />
        <span className="sr-only">{proxy.status}</span>
      </td>
      <td className="px-2 py-1 text-body text-muted-foreground">{proxy.protocol}</td>
      <td className="px-2 py-1 font-mono text-data-mono tabular-nums text-foreground">
        {proxy.address}:{proxy.port}
      </td>
      <td
        className="max-w-0 truncate px-2 py-1 text-body text-foreground"
        title={proxy.remark ?? undefined}
      >
        {proxy.remark ?? "—"}
      </td>
      <td
        className={`px-2 py-1 text-right font-mono text-data-mono tabular-nums ${latencyClass(proxy.latency_ms)}`}
      >
        {proxy.latency_ms === null ? "—" : `${proxy.latency_ms}ms`}
      </td>
    </tr>
  );
}

function ProxyTable(props: { proxies: Proxy[] }) {
  return (
    <div className="min-w-0 flex-1 overflow-auto rounded-md border border-border bg-surface">
      <table className="w-full min-w-[560px] border-collapse text-body">
        <thead>
          <tr className="h-row border-b border-border bg-surface-raised text-left text-label text-muted-foreground">
            <th scope="col" className="w-touch px-2 py-1 font-medium">
              <span className="sr-only">Status</span>
            </th>
            <th scope="col" className="px-2 py-1 font-medium">
              Protocol
            </th>
            <th scope="col" className="px-2 py-1 font-medium">
              Address:port
            </th>
            <th scope="col" className="px-2 py-1 font-medium">
              Remark
            </th>
            <th scope="col" className="px-2 py-1 text-right font-medium">
              Latency
            </th>
          </tr>
        </thead>
        <tbody>
          {props.proxies.map((proxy) => (
            <ProxyRow key={proxy.id} proxy={proxy} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function SkeletonRows() {
  // DESIGN.md §5 "Loading: skeleton rows (--surface-raised shimmer) at
  // --row-h".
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

  // Drives useProxies' poll (see lib/api.ts doc): while a scan is active
  // the table refetches on the same cadence as the status line, so working
  // rows appear as the scan completes without a manual refresh.
  const isScanActive = scanStatusQuery.data !== undefined && scanStatusQuery.data.state !== "idle";
  const proxiesQuery = useProxies({ polling: isScanActive });

  const channels = channelsQuery.data;
  const enabledCount = channels?.filter((c) => c.enabled).length;
  // ECg-2 needs a confident "zero enabled channels" read — only decided
  // once the channels list has actually loaded (undefined = unknown yet,
  // so this branch simply doesn't fire until it resolves).
  const noChannelsEnabled = enabledCount !== undefined && enabledCount === 0;
  const scanningChannelTitle = channels?.find((c) => c.id === scanStatusQuery.data?.channel)?.title;

  const proxies = proxiesQuery.data;
  const isInitialLoading = proxiesQuery.isPending;
  const isEmpty = proxies !== undefined && proxies.length === 0;

  function handleScanNow() {
    startScan.mutate();
  }

  return (
    <div className="flex h-full flex-col gap-4 p-5">
      <h1 className="sr-only">Proxies</h1>

      <StatusLine
        status={scanStatusQuery.data}
        channelTitle={scanningChannelTitle}
        workingCount={proxies?.length}
      />

      <SubscriptionBar />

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
            {scanStatusQuery.data && scanStatusQuery.data.total > 0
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

      {!isInitialLoading && proxies !== undefined && proxies.length > 0 && (
        <ProxyTable proxies={proxies} />
      )}
    </div>
  );
}
