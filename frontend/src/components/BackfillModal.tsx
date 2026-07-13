// components/BackfillModal.tsx — M2 (UX.md "M2 — Backfill modal": "Centered
// modal: 'Backfill history' title, one numeric field Minutes of history
// (default 60, validated 1-10080), note 'Scans enabled channels' history;
// runs after any current scan finishes.' Primary [Start backfill], secondary
// [Cancel]. On start: modal closes, status strip shows backfill progress. If
// a scan is already running, the button reads [Queue backfill].").
//
// Same modal chrome as QRModal.tsx (DESIGN.md tags `--dur-modal` "M1/M2" —
// one shared spec): scrim, Esc/click-outside/× close, focus the close
// button on open. Presentational + local field state per CONVENTIONS.md
// ("no fetch in components") — `pages/Channels.tsx` owns the
// `useStartBackfill` mutation and passes down `isScanRunning` (from its
// existing scan-status read) plus a submit callback.

import { type FormEvent, useEffect, useId, useRef, useState } from "react";

const DEFAULT_MINUTES = 60;
const MIN_MINUTES = 1;
const MAX_MINUTES = 10080;

/** VR-8 mirrored client-side, same shape SettingsForm.tsx's `validateField`
 * uses for its own range hints — the backend re-validates the same range
 * server-side (`api/models.py::BackfillRequest`) and is the source of truth. */
function validateMinutes(raw: string): string | undefined {
  const trimmed = raw.trim();
  if (trimmed.length === 0) return "Required";
  if (!/^\d+$/.test(trimmed)) return "Must be a whole number";
  const value = Number(trimmed);
  if (value < MIN_MINUTES || value > MAX_MINUTES) {
    return `Must be between ${MIN_MINUTES} and ${MAX_MINUTES}`;
  }
  return undefined;
}

const PRIMARY_BUTTON =
  "inline-flex h-touch items-center justify-center gap-2 rounded-md bg-accent px-4 text-label text-accent-foreground transition-colors duration-fast hover:bg-accent-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background active:scale-[0.98] disabled:cursor-not-allowed disabled:bg-surface-raised disabled:text-faint-foreground";
const SECONDARY_BUTTON =
  "inline-flex h-touch items-center justify-center gap-2 rounded-md border border-border bg-transparent px-4 text-label text-foreground transition-colors duration-fast hover:bg-surface-overlay focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background active:scale-[0.98] disabled:cursor-not-allowed disabled:border-border disabled:text-faint-foreground disabled:hover:bg-transparent";

function inputClassName(hasError: boolean): string {
  const border = hasError
    ? "border-danger"
    : "border-border hover:border-border-strong focus-visible:border-border-strong";
  return [
    "h-touch w-full rounded-sm border bg-surface px-3 text-body text-foreground font-mono",
    "placeholder:text-faint-foreground transition-colors duration-fast",
    "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring",
    "focus-visible:ring-offset-2 focus-visible:ring-offset-background",
    border,
  ].join(" ");
}

export interface BackfillModalProps {
  /** True while a scan (or another backfill) already holds the
   * single-scan lock — swaps the primary button's label per UX.md M2. */
  isScanRunning: boolean;
  onClose: () => void;
  onStart: (minutes: number) => void;
}

export default function BackfillModal(props: BackfillModalProps) {
  const [minutes, setMinutes] = useState(String(DEFAULT_MINUTES));
  const fieldId = useId();
  const errorId = `${fieldId}-error`;
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  const onClose = props.onClose;
  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [onClose]);

  useEffect(() => {
    closeButtonRef.current?.focus();
  }, []);

  function handleScrimPointerDown(e: React.PointerEvent<HTMLDivElement>) {
    if (e.target === e.currentTarget) props.onClose();
  }

  const error = validateMinutes(minutes);

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (error) return;
    props.onStart(Number(minutes));
  }

  return (
    <div
      onPointerDown={handleScrimPointerDown}
      className="fixed inset-0 z-20 flex items-center justify-center bg-scrim p-4 duration-modal motion-safe:animate-in motion-safe:fade-in"
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="backfill-modal-title"
        className="flex w-full max-w-measure-form flex-col gap-4 rounded-lg border border-border bg-surface-raised p-6 shadow-modal duration-modal motion-safe:animate-in motion-safe:zoom-in-95"
      >
        <div className="flex w-full items-center justify-between gap-2">
          <h2 id="backfill-modal-title" className="text-title text-foreground">
            Backfill history
          </h2>
          <button
            ref={closeButtonRef}
            type="button"
            aria-label="Close"
            onClick={props.onClose}
            className="inline-flex h-touch w-touch shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-colors duration-fast hover:bg-surface-overlay hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised"
          >
            <span aria-hidden="true">×</span>
          </button>
        </div>

        <form onSubmit={handleSubmit} noValidate className="flex flex-col gap-4">
          <div className="flex flex-col gap-2">
            <label htmlFor={fieldId} className="text-label text-foreground">
              Minutes of history
            </label>
            <input
              id={fieldId}
              type="number"
              inputMode="numeric"
              value={minutes}
              placeholder={String(DEFAULT_MINUTES)}
              onChange={(e) => setMinutes(e.target.value)}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? errorId : undefined}
              className={inputClassName(Boolean(error))}
            />
            {error && (
              <p id={errorId} role="alert" className="text-label text-danger">
                {error}
              </p>
            )}
          </div>

          <p className="text-label text-muted-foreground">
            Scans enabled channels&apos; history; runs after any current scan finishes.
          </p>

          <div className="flex justify-end gap-2">
            <button type="button" className={SECONDARY_BUTTON} onClick={props.onClose}>
              Cancel
            </button>
            <button type="submit" className={PRIMARY_BUTTON} disabled={Boolean(error)}>
              {props.isScanRunning ? "Queue backfill" : "Start backfill"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
