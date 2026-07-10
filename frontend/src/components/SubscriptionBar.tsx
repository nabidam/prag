// components/SubscriptionBar.tsx — S1's subscription bar (UX.md S1
// "Subscription bar" region + F1 step 8): the live /sub URL as selectable
// mono text, a Copy action (clipboard + toast), and an Export ▾ menu
// ("Download .txt" / "Copy all URIs"). Presentational, with its own tiny
// local toast — no shared Toast component exists yet in the codebase
// (DESIGN.md §5 defines the Toast's look/behavior; this is the first task
// that needs one). Duplicating a small local implementation here rather
// than inventing a new shared file mirrors the call CONVENTIONS.md already
// makes for Channels.tsx's local countdown hook: T21/T23 add their own
// copy/blacklist toasts later and can promote this to `components/` then,
// once there's more than one caller to justify the shared abstraction.

import { useEffect, useRef, useState } from "react";

import { subscriptionUrl, useExportText } from "@/lib/api";

const GHOST_BUTTON =
  "inline-flex h-touch shrink-0 items-center justify-center gap-2 rounded-md border border-border bg-transparent px-4 text-label text-foreground transition-colors duration-fast hover:bg-surface-overlay focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised active:scale-[0.98] disabled:cursor-not-allowed disabled:text-faint-foreground disabled:hover:bg-transparent";

const MENU_ITEM =
  "block w-full px-3 py-2 text-left text-label text-foreground transition-colors duration-fast hover:bg-accent-muted hover:text-accent focus-visible:outline-none focus-visible:bg-accent-muted focus-visible:text-accent disabled:cursor-not-allowed disabled:text-faint-foreground disabled:hover:bg-transparent disabled:hover:text-faint-foreground";

/** Reads a duration token straight off `:root` (DESIGN.md "SINGLE-SOURCE
 * RULE": exact ms values live only in globals.css) instead of hardcoding
 * `--dur-toast`'s value a second time here. Custom-property computed
 * values aren't type-coerced the way a used `transition-duration` would
 * be, but Chromium still normalizes the `<time>` token's serialized unit
 * (globals.css authors `4000ms`; `getComputedStyle` reports `4s`) — parse
 * the unit explicitly rather than assuming milliseconds. `fallbackMs` only
 * covers a missing/unparsable custom property (e.g. a non-browser test
 * runner). */
function readDurationMs(token: string, fallbackMs: number): number {
  if (typeof window === "undefined") return fallbackMs;
  const raw = getComputedStyle(document.documentElement).getPropertyValue(token).trim();
  const parsed = Number.parseFloat(raw);
  if (!Number.isFinite(parsed)) return fallbackMs;
  return raw.endsWith("ms") ? parsed : parsed * 1000;
}

/** DESIGN.md §5 Toast: "enters bottom, ... auto-dismiss after --dur-toast;
 * aria-live=polite, never steals focus." */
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

function downloadTextFile(filename: string, text: string): void {
  const blob = new Blob([text], { type: "text/plain" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

export default function SubscriptionBar() {
  const url = subscriptionUrl();
  const exportText = useExportText();
  const { message, show } = useToast();
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  // Click-outside / Escape closes the Export menu (DESIGN.md §5 dropdown:
  // "keyboard-navigable"); mirrors the native <select>/menu pattern rather
  // than pulling in a headless-menu dependency for two menu items.
  useEffect(() => {
    if (!menuOpen) return undefined;
    function handlePointerDown(e: PointerEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuOpen(false);
    }
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") setMenuOpen(false);
    }
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [menuOpen]);

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(url);
      show("Subscription URL copied");
    } catch {
      show("Could not copy — copy the URL manually");
    }
  }

  function handleDownload() {
    setMenuOpen(false);
    exportText.mutate(undefined, {
      onSuccess: (text) => {
        downloadTextFile("proxies.txt", text);
        show("Downloaded proxies.txt");
      },
      onError: () => show("Could not export — try again"),
    });
  }

  function handleCopyAll() {
    setMenuOpen(false);
    exportText.mutate(undefined, {
      onSuccess: async (text) => {
        try {
          await navigator.clipboard.writeText(text);
          show(text.length === 0 ? "No working proxies to copy" : "All proxy URIs copied");
        } catch {
          show("Could not copy — try again");
        }
      },
      onError: () => show("Could not export — try again"),
    });
  }

  return (
    <div className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-surface-raised px-4 py-3">
      <input
        type="text"
        readOnly
        value={url}
        aria-label="Subscription URL"
        onFocus={(e) => e.currentTarget.select()}
        className="min-w-0 flex-1 select-all rounded-sm border border-border bg-surface px-3 py-2 font-mono text-data-mono tabular-nums text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised"
      />
      <button type="button" className={GHOST_BUTTON} onClick={() => void handleCopy()}>
        Copy
      </button>
      <div ref={menuRef} className="relative shrink-0">
        <button
          type="button"
          className={GHOST_BUTTON}
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          onClick={() => setMenuOpen((open) => !open)}
        >
          Export ▾
        </button>
        {menuOpen && (
          <div
            role="menu"
            aria-label="Export"
            className="absolute right-0 top-full z-10 mt-1 w-48 rounded-md border border-border bg-surface-overlay py-1 shadow-popover"
          >
            <button
              type="button"
              role="menuitem"
              className={MENU_ITEM}
              onClick={handleDownload}
              disabled={exportText.isPending}
            >
              Download .txt
            </button>
            <button
              type="button"
              role="menuitem"
              className={MENU_ITEM}
              onClick={handleCopyAll}
              disabled={exportText.isPending}
            >
              Copy all URIs
            </button>
          </div>
        )}
      </div>

      {/* Screen-reader announcement — always mounted so the live region is
          registered before the first update (aria-live requires that to
          reliably announce the first change). */}
      <div aria-live="polite" role="status" className="sr-only">
        {message}
      </div>
      {/* Visual toast (DESIGN.md §5: bottom-entering, surface-raised +
          shadow-popover, never steals focus — aria-hidden here since the
          sr-only region above already announces it). */}
      {message && (
        <div
          aria-hidden="true"
          className="pointer-events-none fixed bottom-5 left-1/2 -translate-x-1/2 rounded-md border border-border bg-surface-raised px-4 py-2 text-label text-foreground shadow-popover duration-base motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-2"
        >
          {message}
        </div>
      )}
    </div>
  );
}
