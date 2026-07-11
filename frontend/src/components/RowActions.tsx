// components/RowActions.tsx — S1 proxy row's hover-revealed actions (UX.md
// S1 "Row hover reveals actions: copy URI, QR (-> M1), pin toggle,
// blacklist" + F2/F4; ARCH §5 "RowActions -> Copy, QRModal (M1), Pin
// (PATCH), Blacklist (PATCH + toast)"). Fourth icon button (T23): a single
// blacklist/restore toggle, same shape the Pin button already uses —
// blacklisted rows (only ever rendered here via the Blacklisted status
// filter, UX.md F4 step 4) show a "restore" glyph instead.
//
// Presentational: no fetch/mutation call lives here (CONVENTIONS.md "no
// fetch in components") — `pages/Proxies.tsx` owns the toast, the pin/
// blacklist mutations and the QR-modal-open state, and passes callbacks
// down.

import type { Proxy } from "@/lib/api";

interface RowActionsProps {
  proxy: Proxy;
  onCopy: (proxy: Proxy) => void;
  onQr: (proxy: Proxy) => void;
  onPin: (proxy: Proxy) => void;
  onBlacklistToggle: (proxy: Proxy) => void;
  /** True while this row's `PATCH {pinned}` is in flight (DESIGN.md §5
   * icon-button precedent: disabled + no pointer while its own request is
   * outstanding, same shape `ChannelTable.tsx`'s checkbox "saving" state
   * uses for the toggle mutation). */
  pinning: boolean;
  /** Same shape as `pinning`, for this row's `PATCH {status}` (T23). */
  blacklisting: boolean;
}

/** DESIGN.md §5 "Icon button (row actions): hidden until row hover/focus;
 * --touch-target square hit area even when glyph is smaller; hover
 * --surface-overlay bg; aria-label required." `opacity-0` + `group-hover`/
 * `group-focus-within` (the parent `<tr>` carries `group`, ProxyTable.tsx)
 * reveals on hover; always visible+focusable via keyboard nav regardless
 * of hover (an element that's only focusable on mouse-hover would break
 * keyboard-only use), matching CONVENTIONS.md "every interactive element
 * keyboard-reachable with a visible focus ring".
 */
const ICON_BUTTON =
  "inline-flex h-touch w-touch shrink-0 items-center justify-center rounded-sm text-muted-foreground opacity-0 transition-colors duration-fast group-hover:opacity-100 group-focus-within:opacity-100 hover:bg-surface-overlay hover:text-foreground focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface disabled:cursor-not-allowed disabled:opacity-50";

const PIN_ACTIVE = "text-accent opacity-100";

/** Blacklist is a destructive/reversible-elsewhere action (FR-28: no
 * confirm modal, no undo) — a `hover:text-danger` tint on the glyph itself
 * is the only affordance a user gets that this one behaves differently
 * from Copy/QR/Pin. Applied on top of `ICON_BUTTON`, so it stays hidden
 * until row hover/focus like every other row action — only the hover
 * *color* differs, not the reveal behavior. The restore direction (row
 * already blacklisted) isn't destructive, so it keeps `ICON_BUTTON`'s
 * plain hover treatment. */
const BLACKLIST_HOVER = "hover:text-danger";

function CopyIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 16 16" className="h-4 w-4">
      <rect x="5" y="5" width="8" height="8" rx="1" fill="none" stroke="currentColor" strokeWidth="1.4" />
      <path d="M3 11V3.6C3 3.27 3.27 3 3.6 3H11" fill="none" stroke="currentColor" strokeWidth="1.4" />
    </svg>
  );
}

function QrIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 16 16" className="h-4 w-4">
      <rect x="2" y="2" width="5" height="5" rx="0.5" fill="none" stroke="currentColor" strokeWidth="1.4" />
      <rect x="9" y="2" width="5" height="5" rx="0.5" fill="none" stroke="currentColor" strokeWidth="1.4" />
      <rect x="2" y="9" width="5" height="5" rx="0.5" fill="none" stroke="currentColor" strokeWidth="1.4" />
      <rect x="9.5" y="9.5" width="1.5" height="1.5" fill="currentColor" />
      <rect x="12.5" y="9.5" width="1.5" height="1.5" fill="currentColor" />
      <rect x="9.5" y="12.5" width="1.5" height="1.5" fill="currentColor" />
      <rect x="12.5" y="12.5" width="1.5" height="1.5" fill="currentColor" />
    </svg>
  );
}

function PinIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 16 16" className="h-4 w-4">
      <path
        d="M8 1.5l1.6 3.6 3.9.5-2.9 2.7.8 3.9L8 10.3l-3.4 1.9.8-3.9-2.9-2.7 3.9-.5L8 1.5z"
        fill="currentColor"
        stroke="none"
      />
    </svg>
  );
}

/** ⊘ — "blacklist this row" (UX.md F4 step 3 names the glyph literally). */
function BlacklistIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 16 16" className="h-4 w-4">
      <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeWidth="1.4" />
      <path d="M3.9 3.9l8.2 8.2" stroke="currentColor" strokeWidth="1.4" />
    </svg>
  );
}

/** ↺ — "restore this row to testing rotation" (UX.md F4 step 4), shown in
 * place of the ⊘ glyph once a row is already blacklisted. */
function RestoreIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 16 16" className="h-4 w-4">
      <path
        d="M3 8a5 5 0 1 1 1.6 3.7"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
      <path d="M3 4.5V8h3.5" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export default function RowActions(props: RowActionsProps) {
  const { proxy } = props;
  const isBlacklisted = proxy.status === "blacklisted";
  const label = isBlacklisted
    ? `Restore ${proxy.remark ?? proxy.address} to testing rotation`
    : `Blacklist ${proxy.remark ?? proxy.address}`;
  return (
    <div className="flex items-center justify-end gap-1">
      <button
        type="button"
        className={ICON_BUTTON}
        aria-label={`Copy URI for ${proxy.remark ?? `${proxy.address}:${proxy.port}`}`}
        onClick={() => props.onCopy(proxy)}
      >
        <CopyIcon />
      </button>
      <button
        type="button"
        className={ICON_BUTTON}
        aria-label={`Show QR code for ${proxy.remark ?? `${proxy.address}:${proxy.port}`}`}
        onClick={() => props.onQr(proxy)}
      >
        <QrIcon />
      </button>
      <button
        type="button"
        className={`${ICON_BUTTON} ${proxy.pinned ? PIN_ACTIVE : ""}`}
        aria-label={proxy.pinned ? `Unpin ${proxy.remark ?? proxy.address}` : `Pin ${proxy.remark ?? proxy.address}`}
        aria-pressed={proxy.pinned}
        disabled={props.pinning}
        aria-busy={props.pinning}
        onClick={() => props.onPin(proxy)}
      >
        <PinIcon />
      </button>
      <button
        type="button"
        className={`${ICON_BUTTON} ${!isBlacklisted ? BLACKLIST_HOVER : ""}`}
        aria-label={label}
        disabled={props.blacklisting}
        aria-busy={props.blacklisting}
        onClick={() => props.onBlacklistToggle(proxy)}
      >
        {isBlacklisted ? <RestoreIcon /> : <BlacklistIcon />}
      </button>
    </div>
  );
}
