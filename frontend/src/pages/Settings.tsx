// pages/Settings.tsx — S3 (program parameters). Owns GET/PUT /api/settings
// (lib/api.ts) and the save-confirm/save-fail toast (UX.md S3: "toast
// confirms" / "Error (save failed): toast with retry", EC-9); SettingsForm
// stays presentational (dirty tracking, inline VR-3..9 validation).

import { useEffect, useRef, useState } from "react";

import SettingsForm from "@/components/SettingsForm";
import { ApiError, type Settings, useSettings, useUpdateSettings } from "@/lib/api";

/** Same duration-token-read + auto-dismiss shape `Proxies.tsx`'s local
 * `useToast` uses (DESIGN.md §5 Toast) — this page needs its own instance
 * since the save-confirm toast fires from here, not from a shared
 * component. The save-*failed* toast (below) is a separate, non-auto-
 * dismissing bit of state: it carries a Retry action, so it stays up until
 * the user acts instead of vanishing on a timer underneath them. */
function readDurationMs(token: string, fallbackMs: number): number {
  if (typeof window === "undefined") return fallbackMs;
  const raw = getComputedStyle(document.documentElement).getPropertyValue(token).trim();
  const parsed = Number.parseFloat(raw);
  if (!Number.isFinite(parsed)) return fallbackMs;
  return raw.endsWith("ms") ? parsed : parsed * 1000;
}

function useConfirmToast() {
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

export default function Settings() {
  const settingsQuery = useSettings();
  const updateSettings = useUpdateSettings();
  const { message: confirmMessage, show: showConfirm } = useConfirmToast();
  const [savedVersion, setSavedVersion] = useState(0);
  const [failedPayload, setFailedPayload] = useState<Settings | null>(null);

  function handleSave(payload: Settings) {
    setFailedPayload(null);
    updateSettings.mutate(payload, {
      onSuccess: () => {
        showConfirm("Settings saved.");
        setSavedVersion((v) => v + 1);
      },
      onError: () => {
        setFailedPayload(payload);
      },
    });
  }

  function handleRetry() {
    if (failedPayload) handleSave(failedPayload);
  }

  const settings = settingsQuery.data;

  return (
    <div className="flex h-full flex-col gap-5 p-5">
      <header>
        <h1 className="text-title text-foreground">Settings</h1>
      </header>

      {settingsQuery.isPending && (
        <div role="status" aria-label="Loading settings" className="flex max-w-measure-form flex-col gap-4">
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="h-touch rounded-sm bg-surface-raised motion-safe:animate-pulse" />
          ))}
        </div>
      )}

      {!settingsQuery.isPending && settingsQuery.isError && settings === undefined && (
        <div role="alert" className="flex flex-col items-start gap-3">
          <p className="text-body text-danger">
            {settingsQuery.error instanceof ApiError ? settingsQuery.error.message : "Could not load settings."}
          </p>
          <button
            type="button"
            className="inline-flex h-touch items-center justify-center gap-2 rounded-md border border-border bg-transparent px-4 text-label text-foreground transition-colors duration-fast hover:bg-surface-overlay focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background active:scale-[0.98]"
            onClick={() => void settingsQuery.refetch()}
          >
            Retry
          </button>
        </div>
      )}

      {settings && (
        <SettingsForm
          settings={settings}
          saving={updateSettings.isPending}
          savedVersion={savedVersion}
          onSave={handleSave}
        />
      )}

      <div aria-live="polite" role="status" className="sr-only">
        {confirmMessage}
      </div>
      {confirmMessage && (
        <div
          aria-hidden="true"
          className="pointer-events-none fixed bottom-5 left-1/2 -translate-x-1/2 rounded-md border border-border bg-surface-raised px-4 py-2 text-label text-foreground shadow-popover duration-base motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-2"
        >
          {confirmMessage}
        </div>
      )}

      {failedPayload && (
        <div
          role="alert"
          className="fixed bottom-5 left-1/2 flex -translate-x-1/2 items-center gap-3 rounded-md border border-danger bg-surface-raised px-4 py-2 text-label text-foreground shadow-popover duration-base motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-2"
        >
          <span>
            {updateSettings.error instanceof ApiError
              ? updateSettings.error.message
              : "Could not save settings."}
          </span>
          <button
            type="button"
            className="text-label text-accent underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised"
            onClick={handleRetry}
            disabled={updateSettings.isPending}
          >
            Retry
          </button>
        </div>
      )}
    </div>
  );
}
