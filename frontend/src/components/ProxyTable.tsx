// components/ProxyTable.tsx — S1's full proxy table (UX.md S1 wireframe +
// "Proxy table" bullet; DESIGN.md §5/§6; TASKS.md T21). Presentational +
// virtualization only: it receives an already filtered/sorted/pinned-
// floated row array from `pages/Proxies.tsx` (which owns that logic, same
// split ChannelTable.tsx already uses) and renders it windowed so the
// table "stays usable at several hundred rows" (NFR-5) without pulling in
// a virtualization dependency — `package.json` isn't a T21 file, so this
// is a small manual windower keyed off `--row-h` instead.

import { useEffect, useLayoutEffect, useRef, useState } from "react";

import type { Proxy } from "@/lib/api";
import { countryFlag, latencyBarClass, latencyTextClass, latencyTier, relativeTime } from "@/lib/format";

import RowActions from "./RowActions";

/** Column ids this table can render/sort by (TASKS.md T21 AC: "each
 * column header sorts"). Kept here (not Proxies.tsx) since the column set
 * IS this component's presentation, but exported so Proxies.tsx's sort
 * comparator and Toolbar's Columns ▾ menu both key off the same ids. */
export type SortColumn =
  | "country_code"
  | "protocol"
  | "address"
  | "remark"
  | "latency_ms"
  | "speed_kbps"
  | "first_channel_title"
  | "last_tested";

export type SortDir = "asc" | "desc";

/** Toggleable columns (DESIGN.md §5 density notes: "Deliberately buried:
 * ... column show/hide (Columns ▾)"). Status dot, protocol, address:port
 * and latency are the core identifying columns and always render. */
export type ToggleableColumn = "country" | "remark" | "speed" | "channel" | "lastTested";

export const TOGGLEABLE_COLUMNS: { id: ToggleableColumn; label: string; sortKey: SortColumn }[] = [
  { id: "country", label: "Country", sortKey: "country_code" },
  { id: "remark", label: "Remark", sortKey: "remark" },
  { id: "speed", label: "Speed", sortKey: "speed_kbps" },
  { id: "channel", label: "Source channel", sortKey: "first_channel_title" },
  { id: "lastTested", label: "Last tested", sortKey: "last_tested" },
];

interface ProxyTableProps {
  proxies: Proxy[];
  visibleColumns: ReadonlySet<ToggleableColumn>;
  sortColumn: SortColumn;
  sortDir: SortDir;
  onSort: (column: SortColumn) => void;
  onCopy: (proxy: Proxy) => void;
  onQr: (proxy: Proxy) => void;
  onPin: (proxy: Proxy) => void;
  onBlacklistToggle: (proxy: Proxy) => void;
  pinningIds: ReadonlySet<number>;
  blacklistingIds: ReadonlySet<number>;
  selectedIds: ReadonlySet<number>;
  onToggleSelect: (id: number) => void;
  onToggleSelectAll: (checked: boolean) => void;
}

const DEFAULT_ROW_H = 36;
const OVERSCAN_ROWS = 8;

/** Reads `--row-h` off `:root` (DESIGN.md SINGLE-SOURCE RULE: the exact px
 * value lives only in globals.css) instead of hardcoding `36` a second
 * time — same pattern `SubscriptionBar.tsx`'s `readDurationMs` already
 * established for `--dur-toast`. */
function readRowHeightPx(): number {
  if (typeof window === "undefined") return DEFAULT_ROW_H;
  const raw = getComputedStyle(document.documentElement).getPropertyValue("--row-h").trim();
  const parsed = Number.parseFloat(raw);
  return Number.isFinite(parsed) ? parsed : DEFAULT_ROW_H;
}

function statusDotClass(status: Proxy["status"]): string {
  switch (status) {
    case "working":
      return "bg-accent";
    case "dead":
      return "bg-danger";
    case "untested":
      return "bg-warning";
    case "blacklisted":
      return "bg-neutral";
  }
}

/** DESIGN.md §7 hard rule #4 "status never color-only" — a same-colored
 * dot alone isn't enough (every row in a status-filtered view shares one
 * color), so each row also carries a short text label next to it. */
function statusLabel(status: Proxy["status"]): string {
  switch (status) {
    case "working":
      return "Working";
    case "dead":
      return "Dead";
    case "untested":
      return "Untested";
    case "blacklisted":
      return "Blacklisted";
  }
}

function formatSpeed(kbps: number | null): string {
  if (kbps === null) return "—";
  return `${kbps.toLocaleString("en-US")} kbps`;
}

interface HeaderCellProps {
  label: string;
  column: SortColumn;
  sortColumn: SortColumn;
  sortDir: SortDir;
  onSort: (column: SortColumn) => void;
  align?: "left" | "right";
}

function HeaderCell(props: HeaderCellProps) {
  const isActive = props.sortColumn === props.column;
  const align = props.align ?? "left";
  return (
    <th scope="col" className={`px-2 py-1 font-medium ${align === "right" ? "text-right" : "text-left"}`}>
      <button
        type="button"
        onClick={() => props.onSort(props.column)}
        aria-sort={isActive ? (props.sortDir === "asc" ? "ascending" : "descending") : "none"}
        className={`inline-flex items-center gap-1 rounded-sm transition-colors duration-fast hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised ${
          isActive ? "text-foreground" : "text-muted-foreground"
        } ${align === "right" ? "flex-row-reverse" : ""}`}
      >
        {props.label}
        {isActive && (
          <span aria-hidden="true" className="text-caption">
            {props.sortDir === "asc" ? "▲" : "▼"}
          </span>
        )}
      </button>
    </th>
  );
}

/** Row/header selection checkbox — direct port of ChannelTable.tsx's
 * `SelectionCheckbox` (002's bulk-bar precedent, TASKS.md T5): same visual
 * language as DESIGN.md §5 "Checkbox (channel toggle S2)" (border/accent/
 * focus-ring tokens) but no `saving` pulse (selection never round-trips to
 * the server) and supports `indeterminate` for the header's
 * some-but-not-all-visible-rows-selected state (native DOM property, set
 * imperatively via ref — not a JSX attribute). */
function SelectionCheckbox(props: {
  checked: boolean;
  indeterminate?: boolean;
  label: string;
  onChange: (next: boolean) => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (ref.current) {
      ref.current.indeterminate = props.indeterminate ?? false;
    }
  }, [props.indeterminate]);
  const border = props.checked || props.indeterminate ? "border-accent" : "border-border hover:border-border-strong";
  return (
    <span className="relative flex h-touch w-touch shrink-0 items-center justify-center">
      <input
        ref={ref}
        type="checkbox"
        checked={props.checked}
        onChange={(e) => props.onChange(e.target.checked)}
        aria-label={props.label}
        className={[
          "h-4 w-4 shrink-0 cursor-pointer appearance-none rounded-sm border bg-surface transition-colors duration-fast",
          props.checked || props.indeterminate ? "bg-accent" : "",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring",
          "focus-visible:ring-offset-2 focus-visible:ring-offset-surface",
          border,
        ].join(" ")}
      />
      {props.checked && !props.indeterminate && (
        <svg
          aria-hidden="true"
          viewBox="0 0 16 16"
          className="pointer-events-none absolute h-3 w-3 text-accent-foreground"
        >
          <path
            d="M3 8.5l3 3 7-7"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      )}
      {props.indeterminate && (
        <svg
          aria-hidden="true"
          viewBox="0 0 16 16"
          className="pointer-events-none absolute h-3 w-3 text-accent-foreground"
        >
          <path d="M4 8h8" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
        </svg>
      )}
    </span>
  );
}

interface RowProps {
  proxy: Proxy;
  visibleColumns: ReadonlySet<ToggleableColumn>;
  onCopy: (proxy: Proxy) => void;
  onQr: (proxy: Proxy) => void;
  onPin: (proxy: Proxy) => void;
  onBlacklistToggle: (proxy: Proxy) => void;
  pinning: boolean;
  blacklisting: boolean;
  selected: boolean;
  onToggleSelect: (id: number) => void;
}

function ProxyRow(props: RowProps) {
  const { proxy } = props;
  const tier = latencyTier(proxy.latency_ms);
  return (
    <tr className="group h-row border-b border-border transition-colors duration-fast last:border-b-0 hover:bg-surface-overlay focus-within:bg-surface-overlay">
      <td className="w-touch px-2 py-1">
        <SelectionCheckbox
          checked={props.selected}
          label={`${props.selected ? "Deselect" : "Select"} proxy ${proxy.address}:${proxy.port}`}
          onChange={() => props.onToggleSelect(proxy.id)}
        />
      </td>
      <td
        className={`w-touch px-2 py-1 ${
          proxy.pinned ? "border-l-[length:var(--marker-pin)] border-l-accent" : ""
        }`}
      >
        {proxy.testing ? (
          <span className="inline-flex items-center gap-1.5" role="status" aria-label="Testing">
            <span
              aria-hidden="true"
              className="inline-block h-2 w-2 shrink-0 rounded-full border-2 border-accent border-t-transparent motion-safe:animate-spin"
            />
            <span className="text-caption text-muted-foreground">testing…</span>
          </span>
        ) : (
          <span className="inline-flex items-center gap-1.5">
            <span aria-hidden="true" className={`inline-block h-2 w-2 shrink-0 rounded-full ${statusDotClass(proxy.status)}`} />
            <span className="text-caption text-muted-foreground">{statusLabel(proxy.status)}</span>
          </span>
        )}
      </td>
      {props.visibleColumns.has("country") && (
        <td className="px-2 py-1 text-body text-foreground" title={proxy.country_code ?? "Unknown country"}>
          <span aria-hidden="true">{countryFlag(proxy.country_code)}</span>{" "}
          <span className="text-muted-foreground">{proxy.country_code ?? "—"}</span>
        </td>
      )}
      <td className="px-2 py-1 text-body text-muted-foreground">{proxy.protocol}</td>
      <td className="px-2 py-1 font-mono text-data-mono tabular-nums text-foreground">
        {proxy.address}:{proxy.port}
      </td>
      {props.visibleColumns.has("remark") && (
        <td className="max-w-0 truncate px-2 py-1 text-body text-foreground" title={proxy.remark ?? undefined}>
          {proxy.remark ?? "—"}
        </td>
      )}
      <td className="px-2 py-1 text-right">
        <div className="inline-flex flex-col items-end gap-0.5">
          <span className={`font-mono text-data-mono tabular-nums ${latencyTextClass(tier)}`}>
            {proxy.latency_ms === null ? "—" : `${proxy.latency_ms}ms`}
          </span>
          <span aria-hidden="true" className={`h-0.5 w-full rounded-sm ${latencyBarClass(tier)}`} />
        </div>
      </td>
      {props.visibleColumns.has("speed") && (
        <td className="px-2 py-1 text-right font-mono text-data-mono tabular-nums text-foreground">
          {formatSpeed(proxy.speed_kbps)}
        </td>
      )}
      {props.visibleColumns.has("channel") && (
        <td className="max-w-0 truncate px-2 py-1 text-body text-muted-foreground" title={proxy.first_channel_title ?? undefined}>
          {proxy.first_channel_title ?? "—"}
        </td>
      )}
      {props.visibleColumns.has("lastTested") && (
        <td className="px-2 py-1 text-caption text-muted-foreground">{relativeTime(proxy.last_tested)}</td>
      )}
      <td className="px-2 py-1">
        <RowActions
          proxy={proxy}
          onCopy={props.onCopy}
          onQr={props.onQr}
          onPin={props.onPin}
          onBlacklistToggle={props.onBlacklistToggle}
          pinning={props.pinning}
          blacklisting={props.blacklisting}
        />
      </td>
    </tr>
  );
}

export default function ProxyTable(props: ProxyTableProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(0);
  const rowHeight = useRef(DEFAULT_ROW_H);

  useEffect(() => {
    rowHeight.current = readRowHeightPx();
  }, []);

  useLayoutEffect(() => {
    const node = containerRef.current;
    if (!node) return undefined;
    setViewportHeight(node.clientHeight);
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry) setViewportHeight(entry.contentRect.height);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  const rowH = rowHeight.current;
  const total = props.proxies.length;
  const startIndex = Math.max(0, Math.floor(scrollTop / rowH) - OVERSCAN_ROWS);
  const visibleCount = Math.ceil(viewportHeight / rowH) + OVERSCAN_ROWS * 2;
  const endIndex = Math.min(total, startIndex + visibleCount);
  const visibleRows = props.proxies.slice(startIndex, endIndex);
  const topSpacer = startIndex * rowH;
  const bottomSpacer = (total - endIndex) * rowH;

  const allVisibleSelected = total > 0 && props.proxies.every((p) => props.selectedIds.has(p.id));
  const someVisibleSelected = !allVisibleSelected && props.proxies.some((p) => props.selectedIds.has(p.id));

  const columnCount =
    1 /* selection */ + 1 /* status */ + props.visibleColumns.size + 2 /* protocol+address always on */ + 1 /* latency */ + 1 /* actions */;

  return (
    <div
      ref={containerRef}
      onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
      className="min-w-0 flex-1 overflow-auto rounded-md border border-border bg-surface"
    >
      <table className="w-full min-w-[960px] border-collapse text-body">
        <thead>
          <tr className="h-row border-b border-border bg-surface-raised text-left text-label text-muted-foreground">
            <th scope="col" className="w-touch px-2 py-1 font-medium">
              <SelectionCheckbox
                checked={allVisibleSelected}
                indeterminate={someVisibleSelected}
                label={allVisibleSelected ? "Deselect all proxies" : "Select all proxies"}
                onChange={(next) => props.onToggleSelectAll(next)}
              />
            </th>
            <th scope="col" className="w-touch px-2 py-1 font-medium">
              <span className="sr-only">Status</span>
            </th>
            {props.visibleColumns.has("country") && (
              <HeaderCell
                label="Country"
                column="country_code"
                sortColumn={props.sortColumn}
                sortDir={props.sortDir}
                onSort={props.onSort}
              />
            )}
            <HeaderCell
              label="Protocol"
              column="protocol"
              sortColumn={props.sortColumn}
              sortDir={props.sortDir}
              onSort={props.onSort}
            />
            <HeaderCell
              label="Address:port"
              column="address"
              sortColumn={props.sortColumn}
              sortDir={props.sortDir}
              onSort={props.onSort}
            />
            {props.visibleColumns.has("remark") && (
              <HeaderCell
                label="Remark"
                column="remark"
                sortColumn={props.sortColumn}
                sortDir={props.sortDir}
                onSort={props.onSort}
              />
            )}
            <HeaderCell
              label="Latency"
              column="latency_ms"
              sortColumn={props.sortColumn}
              sortDir={props.sortDir}
              onSort={props.onSort}
              align="right"
            />
            {props.visibleColumns.has("speed") && (
              <HeaderCell
                label="Speed"
                column="speed_kbps"
                sortColumn={props.sortColumn}
                sortDir={props.sortDir}
                onSort={props.onSort}
                align="right"
              />
            )}
            {props.visibleColumns.has("channel") && (
              <HeaderCell
                label="Source channel"
                column="first_channel_title"
                sortColumn={props.sortColumn}
                sortDir={props.sortDir}
                onSort={props.onSort}
              />
            )}
            {props.visibleColumns.has("lastTested") && (
              <HeaderCell
                label="Last tested"
                column="last_tested"
                sortColumn={props.sortColumn}
                sortDir={props.sortDir}
                onSort={props.onSort}
              />
            )}
            <th scope="col" className="px-2 py-1 font-medium">
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {topSpacer > 0 && (
            <tr aria-hidden="true" style={{ height: topSpacer }}>
              <td colSpan={columnCount} />
            </tr>
          )}
          {visibleRows.map((proxy) => (
            <ProxyRow
              key={proxy.id}
              proxy={proxy}
              visibleColumns={props.visibleColumns}
              onCopy={props.onCopy}
              onQr={props.onQr}
              onPin={props.onPin}
              onBlacklistToggle={props.onBlacklistToggle}
              pinning={props.pinningIds.has(proxy.id)}
              blacklisting={props.blacklistingIds.has(proxy.id)}
              selected={props.selectedIds.has(proxy.id)}
              onToggleSelect={props.onToggleSelect}
            />
          ))}
          {bottomSpacer > 0 && (
            <tr aria-hidden="true" style={{ height: bottomSpacer }}>
              <td colSpan={columnCount} />
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
