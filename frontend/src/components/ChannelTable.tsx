// components/ChannelTable.tsx — S2's channel table (UX.md S2 wireframe +
// "Channel table" bullet; DESIGN.md §5 "Checkbox (channel toggle S2)" + §6
// density rules). Presentational only: it receives already-filtered/sorted
// rows and a toggle callback from pages/Channels.tsx (which owns that logic,
// same split ProxyTable.tsx/Proxies.tsx use) — no fetch/query hook lives
// here (CONVENTIONS.md: "no fetch in components", server state stays in
// lib/api.ts). Sort headers (T22, TASKS.md T22 AC: "clicking the title,
// last-scanned, and configs-found headers sorts by each") follow the exact
// HeaderCell shape ProxyTable.tsx already established — duplicated locally
// rather than imported since this task's file scope is
// Channels.tsx/ChannelTable.tsx only.
//
// TASKS.md T4 (002-channel-bulk-actions) adds a second, distinct checkbox
// column: row *selection* (for the bulk action bar), not the row's
// enabled/disabled scanning state (`ChannelToggle` below, unchanged). The
// two live in separate `<td>`s so neither semantic overloads the other —
// DESIGN.md §5's "selected/active none (rows aren't selectable in v1)" line
// predates this mini-spec's bulk-actions delta, which explicitly adds row
// selection; the visual language (border/accent/focus-ring tokens) still
// follows the same "Checkbox" component-state spec.

import { useEffect, useRef } from "react";

import type { Channel } from "@/lib/api";

/** Columns this table can sort by (TASKS.md T22 AC — title, last-scanned,
 * configs-found only; type/members stay unsortable, UX.md S2 doesn't call
 * for it). */
export type SortColumn = "title" | "last_scanned" | "configs_found";
export type SortDir = "asc" | "desc";

interface ChannelTableProps {
  channels: Channel[];
  onToggle: (id: number, enabled: boolean) => void;
  /** Ids currently mid-PATCH — DESIGN.md §5 checkbox "saving" state (a brief
   * muted-foreground pulse; the checkbox itself already reflects the
   * optimistic value, this is just the in-flight affordance). */
  savingIds: ReadonlySet<number>;
  /** `null` = no sort applied yet (API/insertion order) — TASKS.md T22
   * doesn't specify a default-sorted column, so the table renders unsorted
   * until the user clicks a header (ambiguity rule: internal/presentational
   * choice, simplest interpretation). */
  sortColumn: SortColumn | null;
  sortDir: SortDir;
  onSort: (column: SortColumn) => void;
  /** Ids currently selected for a bulk action — distinct from `savingIds`
   * (in-flight PATCH) and from each row's `enabled` state. */
  selectedIds: ReadonlySet<number>;
  onToggleSelect: (id: number) => void;
  /** Header checkbox: selects/deselects every row currently in `channels`
   * (the already-filtered/sorted array pages/Channels.tsx passes in) — never
   * rows hidden by search, since this component only ever sees visible
   * rows. */
  onToggleSelectAll: (checked: boolean) => void;
}

const numberFormatter = new Intl.NumberFormat("en-US");

function formatMembers(count: number | null): string {
  // ARCH §4 leaves member_count nullable (Telegram doesn't always report
  // it) — "—" is DESIGN.md's token-defined convention for that cell
  // (--faint-foreground role: "placeholders, disabled text, '—' cells").
  if (count === null) return "—";
  return numberFormatter.format(count);
}

function formatLastScanned(epochSeconds: number | null): string {
  if (epochSeconds === null) return "never";
  const deltaMin = Math.round((Date.now() - epochSeconds * 1000) / 60_000);
  if (deltaMin < 1) return "just now";
  if (deltaMin < 60) return `${deltaMin}m`;
  const deltaHr = Math.round(deltaMin / 60);
  if (deltaHr < 24) return `${deltaHr}h`;
  const deltaDay = Math.round(deltaHr / 24);
  return `${deltaDay}d`;
}

function typeLabel(type: Channel["type"]): string {
  return type === "channel" ? "Channel" : "Group";
}

interface HeaderCellProps {
  label: string;
  column: SortColumn;
  sortColumn: SortColumn | null;
  sortDir: SortDir;
  onSort: (column: SortColumn) => void;
  align?: "left" | "right";
}

/** Same sortable-header shape as ProxyTable.tsx's `HeaderCell` (arrow +
 * aria-sort), reimplemented here rather than shared (file scope). */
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

function ChannelToggle(props: {
  checked: boolean;
  saving: boolean;
  label: string;
  onChange: (next: boolean) => void;
}) {
  const border = props.saving
    ? "border-muted-foreground"
    : props.checked
      ? "border-accent"
      : "border-border hover:border-border-strong";
  return (
    <span className="relative flex h-touch w-touch shrink-0 items-center justify-center">
      <input
        type="checkbox"
        checked={props.checked}
        onChange={(e) => props.onChange(e.target.checked)}
        aria-label={props.label}
        className={[
          "h-4 w-4 shrink-0 cursor-pointer appearance-none rounded-sm border bg-surface transition-colors duration-fast",
          props.checked ? "bg-accent" : "",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring",
          "focus-visible:ring-offset-2 focus-visible:ring-offset-surface",
          props.saving ? "motion-safe:animate-pulse" : "",
          border,
        ].join(" ")}
      />
      {props.checked && (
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
    </span>
  );
}

/** Row/header selection checkbox — same visual language as `ChannelToggle`
 * (border/accent/focus-ring tokens, DESIGN.md §5 "Checkbox" state list) but
 * a simpler component: no `saving` pulse (selection never round-trips to
 * the server) and it supports `indeterminate` for the header's
 * some-but-not-all-visible-rows-selected state (native DOM property, not a
 * JSX attribute — set imperatively via ref, same reason ProxyTable.tsx's
 * sibling components don't need this: no other checkbox here needs
 * indeterminate). */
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

export default function ChannelTable(props: ChannelTableProps) {
  const allVisibleSelected =
    props.channels.length > 0 && props.channels.every((c) => props.selectedIds.has(c.id));
  const someVisibleSelected = !allVisibleSelected && props.channels.some((c) => props.selectedIds.has(c.id));
  return (
    <div className="min-w-0 flex-1 overflow-auto rounded-md border border-border bg-surface">
      <table className="w-full min-w-[640px] border-collapse text-body">
        <thead>
          <tr className="h-row border-b border-border bg-surface-raised text-left text-label text-muted-foreground">
            <th scope="col" className="w-touch px-2 py-1 font-medium">
              <SelectionCheckbox
                checked={allVisibleSelected}
                indeterminate={someVisibleSelected}
                label={allVisibleSelected ? "Deselect all channels" : "Select all channels"}
                onChange={(next) => props.onToggleSelectAll(next)}
              />
            </th>
            <th scope="col" className="w-touch px-2 py-1 font-medium">
              <span className="sr-only">Enabled</span>
            </th>
            <HeaderCell
              label="Title / @username"
              column="title"
              sortColumn={props.sortColumn}
              sortDir={props.sortDir}
              onSort={props.onSort}
            />
            <th scope="col" className="px-2 py-1 font-medium">
              Type
            </th>
            <th scope="col" className="px-2 py-1 text-right font-medium">
              Members
            </th>
            <HeaderCell
              label="Last scan"
              column="last_scanned"
              sortColumn={props.sortColumn}
              sortDir={props.sortDir}
              onSort={props.onSort}
            />
            <HeaderCell
              label="Configs found"
              column="configs_found"
              sortColumn={props.sortColumn}
              sortDir={props.sortDir}
              onSort={props.onSort}
              align="right"
            />
          </tr>
        </thead>
        <tbody>
          {props.channels.map((channel) => {
            const isSaving = props.savingIds.has(channel.id);
            return (
              <tr
                key={channel.id}
                className="h-row border-b border-border transition-colors duration-fast last:border-b-0 hover:bg-surface-overlay focus-within:bg-surface-overlay"
              >
                <td className="px-2 py-1">
                  <SelectionCheckbox
                    checked={props.selectedIds.has(channel.id)}
                    label={`${props.selectedIds.has(channel.id) ? "Deselect" : "Select"} ${channel.title}`}
                    onChange={() => props.onToggleSelect(channel.id)}
                  />
                </td>
                <td className="px-2 py-1">
                  <ChannelToggle
                    checked={channel.enabled}
                    saving={isSaving}
                    label={`${channel.enabled ? "Disable" : "Enable"} scanning for ${channel.title}`}
                    onChange={(next) => props.onToggle(channel.id, next)}
                  />
                </td>
                <td
                  className="max-w-0 truncate px-2 py-1"
                  title={channel.username ? `${channel.title} (@${channel.username})` : channel.title}
                >
                  <span className="block truncate text-body text-foreground">{channel.title}</span>
                  {channel.username && (
                    <span className="block truncate text-caption text-muted-foreground">
                      @{channel.username}
                    </span>
                  )}
                </td>
                <td className="px-2 py-1 text-body text-muted-foreground">{typeLabel(channel.type)}</td>
                <td className="px-2 py-1 text-right font-mono text-data-mono tabular-nums text-foreground">
                  {formatMembers(channel.member_count)}
                </td>
                <td className="px-2 py-1 text-caption text-muted-foreground">
                  {formatLastScanned(channel.last_scanned)}
                </td>
                <td className="px-2 py-1 text-right font-mono text-data-mono tabular-nums text-foreground">
                  {numberFormatter.format(channel.configs_found)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
