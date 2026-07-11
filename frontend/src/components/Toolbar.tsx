// components/Toolbar.tsx — S1's toolbar (UX.md S1 wireframe: "TOOLBAR:
// [Search...] [Protocol v] [Country v] [Status v] [pinned only] [Columns
// v]"; DESIGN.md §5 "Dropdown/filter (toolbar)"). Fully controlled —
// `pages/Proxies.tsx` owns every value (search text, protocol/country/
// status filters, pinned-only, visible columns) and passes both the value
// and its setter down, same split ChannelTable.tsx/RowActions.tsx use.
//
// Status options stop at Untested (no "Blacklisted") — the Blacklisted
// filter view and the blacklist action itself are T23 scope (TASKS.md T21
// "Not doing: blacklist action (T23)"; T23's own file list literally
// "modifies Toolbar.tsx (status filter includes Blacklisted)", so this
// component's status list is deliberately incomplete until then, not a
// bug.

import { useEffect, useRef, useState } from "react";

import type { Proxy } from "@/lib/api";
import { TOGGLEABLE_COLUMNS, type ToggleableColumn } from "./ProxyTable";

export type StatusFilter = "working" | "dead" | "untested";
export type ProtocolFilter = Proxy["protocol"] | "all";

interface ToolbarProps {
  search: string;
  onSearchChange: (value: string) => void;
  protocol: ProtocolFilter;
  onProtocolChange: (value: ProtocolFilter) => void;
  country: string | "all";
  onCountryChange: (value: string | "all") => void;
  availableCountries: string[];
  status: StatusFilter;
  onStatusChange: (value: StatusFilter) => void;
  pinnedOnly: boolean;
  onPinnedOnlyChange: (value: boolean) => void;
  visibleColumns: ReadonlySet<ToggleableColumn>;
  onToggleColumn: (column: ToggleableColumn) => void;
}

const PROTOCOL_OPTIONS: { value: ProtocolFilter; label: string }[] = [
  { value: "all", label: "All protocols" },
  { value: "vmess", label: "VMess" },
  { value: "vless", label: "VLESS" },
  { value: "trojan", label: "Trojan" },
  { value: "ss", label: "Shadowsocks" },
];

const STATUS_OPTIONS: { value: StatusFilter; label: string }[] = [
  { value: "working", label: "Working" },
  { value: "dead", label: "Dead" },
  { value: "untested", label: "Untested" },
];

const SELECT_CLASS =
  "h-touch rounded-md border border-border bg-transparent px-3 text-label text-foreground transition-colors duration-fast hover:border-border-strong focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised";

const GHOST_BUTTON =
  "inline-flex h-touch shrink-0 items-center justify-center gap-2 rounded-md border border-border bg-transparent px-4 text-label text-foreground transition-colors duration-fast hover:bg-surface-overlay focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised active:scale-[0.98]";

function ColumnsMenu(props: {
  visibleColumns: ReadonlySet<ToggleableColumn>;
  onToggleColumn: (column: ToggleableColumn) => void;
}) {
  const [open, setOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  // Same click-outside/Escape pattern SubscriptionBar.tsx's Export ▾ menu
  // already established (CONVENTIONS.md: no headless-menu dependency for
  // a handful of toggle items).
  useEffect(() => {
    if (!open) return undefined;
    function handlePointerDown(e: PointerEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setOpen(false);
    }
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  return (
    <div ref={menuRef} className="relative shrink-0">
      <button
        type="button"
        className={GHOST_BUTTON}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        Columns ▾
      </button>
      {open && (
        <div
          role="menu"
          aria-label="Toggle columns"
          className="absolute right-0 top-full z-10 mt-1 w-56 rounded-md border border-border bg-surface-overlay py-1 shadow-popover"
        >
          {TOGGLEABLE_COLUMNS.map((column) => {
            const checked = props.visibleColumns.has(column.id);
            return (
              <label
                key={column.id}
                className="flex cursor-pointer items-center gap-2 px-3 py-2 text-label text-foreground transition-colors duration-fast hover:bg-accent-muted hover:text-accent"
              >
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={() => props.onToggleColumn(column.id)}
                  className="h-4 w-4 rounded-sm border border-border bg-surface accent-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring"
                />
                {column.label}
              </label>
            );
          })}
        </div>
      )}
    </div>
  );
}

export default function Toolbar(props: ToolbarProps) {
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-surface-raised px-4 py-3">
      <input
        type="search"
        value={props.search}
        onChange={(e) => props.onSearchChange(e.target.value)}
        placeholder="Search remark, address, channel…"
        aria-label="Search proxies"
        className="h-touch min-w-0 flex-1 rounded-md border border-border bg-surface px-3 text-body text-foreground placeholder:text-faint-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised"
      />

      <select
        value={props.protocol}
        onChange={(e) => props.onProtocolChange(e.target.value as ProtocolFilter)}
        aria-label="Filter by protocol"
        className={SELECT_CLASS}
      >
        {PROTOCOL_OPTIONS.map((opt) => (
          <option key={opt.value} value={opt.value}>
            {opt.label}
          </option>
        ))}
      </select>

      <select
        value={props.country}
        onChange={(e) => props.onCountryChange(e.target.value)}
        aria-label="Filter by country"
        className={SELECT_CLASS}
      >
        <option value="all">All countries</option>
        {props.availableCountries.map((code) => (
          <option key={code} value={code}>
            {code}
          </option>
        ))}
      </select>

      <select
        value={props.status}
        onChange={(e) => props.onStatusChange(e.target.value as StatusFilter)}
        aria-label="Filter by status"
        className={SELECT_CLASS}
      >
        {STATUS_OPTIONS.map((opt) => (
          <option key={opt.value} value={opt.value}>
            {opt.label}
          </option>
        ))}
      </select>

      <label className="flex h-touch shrink-0 cursor-pointer items-center gap-2 rounded-md border border-border px-3 text-label text-foreground transition-colors duration-fast hover:bg-surface-overlay has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-focus-ring">
        <input
          type="checkbox"
          checked={props.pinnedOnly}
          onChange={(e) => props.onPinnedOnlyChange(e.target.checked)}
          className="h-4 w-4 rounded-sm border border-border bg-surface accent-accent"
        />
        ☆ Pinned only
      </label>

      <ColumnsMenu visibleColumns={props.visibleColumns} onToggleColumn={props.onToggleColumn} />
    </div>
  );
}
