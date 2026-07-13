// components/SettingsForm.tsx — S3's single grouped form (Scanning /
// Testing), UX.md S3: one flat form, no tabs. Presentational + local field
// state per CONVENTIONS.md ("no fetch in components") — `pages/Settings.tsx`
// owns the `useSettings`/`useUpdateSettings` calls and the toast, and hands
// this component the current server values plus a submit callback.
//
// Field values are strings are kept locally (not the numeric `Settings`
// shape from lib/api.ts) even for the numeric fields — that's the only way
// an in-progress edit like "1" (on the way to typing "15") or an emptied
// field can exist in a controlled `<input>` without fighting `parseInt`.
//
// Ambiguity note (TASKS.md T25 "defaults as placeholders" vs. the mockup
// showing filled boxes like `[ 15 ]`): the `settings` table is always
// seeded and non-null (ARCH §3), so a field is never genuinely "unset" —
// there's no empty-with-greyed-default-text state to render. Resolved as:
// the input's real `value` is the current (server or in-progress-edit)
// value, and the HTML `placeholder` carries the built-in default so it
// still surfaces if the user clears the field (which VR validation then
// blocks Save on, same as any other invalid value).

import { type FormEvent, useEffect, useId, useState } from "react";

import type { Settings } from "@/lib/api";

const DEFAULTS: Settings = {
  scan_interval_min: 15,
  test_workers: 20,
  connect_timeout_s: 5,
  probe_timeout_s: 10,
  probe_url: "https://www.gstatic.com/generate_204",
  speed_url: "https://speed.cloudflare.com/__down?bytes=10000000",
  speedtest_top_n: 10,
};

type FieldKey = keyof Settings;

type FormValues = Record<FieldKey, string>;

function toFormValues(settings: Settings): FormValues {
  return {
    scan_interval_min: String(settings.scan_interval_min),
    test_workers: String(settings.test_workers),
    connect_timeout_s: String(settings.connect_timeout_s),
    probe_timeout_s: String(settings.probe_timeout_s),
    probe_url: settings.probe_url,
    speed_url: settings.speed_url,
    speedtest_top_n: String(settings.speedtest_top_n),
  };
}

/** VR-3..7 mirrored client-side (inline range hints, VR-9 "Save blocked
 * while any field fails validation"). The backend re-validates the exact
 * same ranges (api/models.py `SettingsRequest`) — this is a UX affordance,
 * not the source of truth. */
function validateField(key: FieldKey, raw: string): string | undefined {
  const trimmed = raw.trim();
  if (trimmed.length === 0) return "Required";

  if (key === "probe_url" || key === "speed_url") {
    let url: URL;
    try {
      url = new URL(trimmed);
    } catch {
      return "Must be a valid http(s) URL";
    }
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      return "Must be a valid http(s) URL";
    }
    return undefined;
  }

  if (!/^-?\d+$/.test(trimmed)) return "Must be a whole number";
  const value = Number(trimmed);

  switch (key) {
    case "scan_interval_min":
      return value >= 1 ? undefined : "Must be at least 1";
    case "test_workers":
      return value >= 1 && value <= 100 ? undefined : "Must be between 1 and 100";
    case "connect_timeout_s":
    case "probe_timeout_s":
      return value >= 1 ? undefined : "Must be at least 1";
    case "speedtest_top_n":
      return value >= 0 ? undefined : "Must be 0 or more";
    default:
      return undefined;
  }
}

function toPayload(values: FormValues): Settings {
  return {
    scan_interval_min: Number(values.scan_interval_min),
    test_workers: Number(values.test_workers),
    connect_timeout_s: Number(values.connect_timeout_s),
    probe_timeout_s: Number(values.probe_timeout_s),
    probe_url: values.probe_url.trim(),
    speed_url: values.speed_url.trim(),
    speedtest_top_n: Number(values.speedtest_top_n),
  };
}

interface FieldSpec {
  key: FieldKey;
  label: string;
  hint: string;
  type: "text" | "number" | "url";
  inputMode?: "numeric" | "url";
}

const SCANNING_FIELDS: FieldSpec[] = [
  { key: "scan_interval_min", label: "Scan interval (min)", hint: "≥ 1", type: "number", inputMode: "numeric" },
];

const TESTING_FIELDS: FieldSpec[] = [
  { key: "test_workers", label: "Parallel test workers", hint: "1–100", type: "number", inputMode: "numeric" },
  { key: "connect_timeout_s", label: "Connect timeout (s)", hint: "≥ 1", type: "number", inputMode: "numeric" },
  { key: "probe_timeout_s", label: "Probe timeout (s)", hint: "≥ 1", type: "number", inputMode: "numeric" },
  { key: "probe_url", label: "Probe URL", hint: "http(s) URL", type: "url" },
  { key: "speed_url", label: "Speed-test URL", hint: "http(s) URL, sized download", type: "url" },
  { key: "speedtest_top_n", label: "Speed-test top N", hint: "≥ 0, 0 disables", type: "number", inputMode: "numeric" },
];

function inputClassName(hasError: boolean): string {
  const border = hasError
    ? "border-danger"
    : "border-border hover:border-border-strong focus-visible:border-border-strong";
  return [
    "h-touch w-full rounded-sm border bg-surface px-3 text-body text-foreground font-mono",
    "placeholder:text-faint-foreground transition-colors duration-fast",
    "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring",
    "focus-visible:ring-offset-2 focus-visible:ring-offset-background",
    "disabled:cursor-not-allowed disabled:text-faint-foreground",
    border,
  ].join(" ");
}

function SettingsField(props: {
  spec: FieldSpec;
  value: string;
  error?: string;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const { spec } = props;
  const fieldId = useId();
  const hintId = `${fieldId}-hint`;
  const errorId = `${fieldId}-error`;

  return (
    <div className="flex items-start justify-between gap-4">
      <label htmlFor={fieldId} className="pt-2 text-label text-foreground">
        {spec.label}
      </label>
      <div className="flex w-48 flex-col gap-1">
        <input
          id={fieldId}
          type={spec.type === "url" ? "text" : "number"}
          inputMode={spec.inputMode}
          value={props.value}
          placeholder={String(DEFAULTS[spec.key])}
          onChange={(e) => props.onChange(e.target.value)}
          disabled={props.disabled}
          aria-invalid={props.error ? true : undefined}
          aria-describedby={props.error ? errorId : hintId}
          className={inputClassName(Boolean(props.error))}
        />
        {props.error ? (
          <p id={errorId} role="alert" className="text-label text-danger">
            {props.error}
          </p>
        ) : (
          <p id={hintId} className="text-label text-faint-foreground">
            {spec.hint}
          </p>
        )}
      </div>
    </div>
  );
}

export interface SettingsFormProps {
  settings: Settings;
  saving: boolean;
  /** Bumped by the parent on every successful save (`Settings.tsx`) — the
   * signal this form uses to re-baseline against the freshly-saved values
   * and clear its dirty flag. Not `settings` itself: `useSettings()` may
   * also refetch on window refocus (TanStack Query default), and blowing
   * away an in-progress edit because of an unrelated background refetch
   * would be a bug users would immediately trip over. */
  savedVersion: number;
  onSave: (payload: Settings) => void;
}

export default function SettingsForm(props: SettingsFormProps) {
  const baseline = toFormValues(props.settings);
  const [values, setValues] = useState<FormValues>(baseline);
  const [dirty, setDirty] = useState(false);

  // Re-baseline only on an actual successful save (see savedVersion doc
  // above) — not on every render/prop change. Deliberately keyed on
  // `savedVersion` alone; `props.settings` is read fresh inside the effect.
  useEffect(() => {
    setValues(toFormValues(props.settings));
    setDirty(false);
    // Deliberately depends on savedVersion only — see comment above.
  }, [props.savedVersion]);

  const errors: Partial<Record<FieldKey, string>> = {};
  for (const spec of [...SCANNING_FIELDS, ...TESTING_FIELDS]) {
    const message = validateField(spec.key, values[spec.key]);
    if (message) errors[spec.key] = message;
  }
  const hasErrors = Object.keys(errors).length > 0;

  function handleChange(key: FieldKey, next: string) {
    setValues((prev) => ({ ...prev, [key]: next }));
    setDirty(true);
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!dirty || hasErrors || props.saving) return;
    props.onSave(toPayload(values));
  }

  return (
    <form onSubmit={handleSubmit} noValidate className="flex w-full max-w-measure-form flex-col gap-8">
      <fieldset className="flex flex-col gap-4">
        <legend className="text-label text-muted-foreground">Scanning</legend>
        {SCANNING_FIELDS.map((spec) => (
          <SettingsField
            key={spec.key}
            spec={spec}
            value={values[spec.key]}
            error={errors[spec.key]}
            disabled={props.saving}
            onChange={(next) => handleChange(spec.key, next)}
          />
        ))}
      </fieldset>

      <fieldset className="flex flex-col gap-4">
        <legend className="text-label text-muted-foreground">Testing</legend>
        {TESTING_FIELDS.map((spec) => (
          <SettingsField
            key={spec.key}
            spec={spec}
            value={values[spec.key]}
            error={errors[spec.key]}
            disabled={props.saving}
            onChange={(next) => handleChange(spec.key, next)}
          />
        ))}
      </fieldset>

      <div className="flex justify-end">
        <button
          type="submit"
          disabled={!dirty || hasErrors || props.saving}
          aria-busy={props.saving}
          className="inline-flex h-touch items-center justify-center gap-2 rounded-md bg-accent px-4 text-label text-accent-foreground transition-colors duration-fast hover:bg-accent-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background active:scale-[0.98] disabled:cursor-not-allowed disabled:bg-surface-raised disabled:text-faint-foreground"
        >
          {props.saving && (
            <span
              aria-hidden="true"
              className="h-3 w-3 shrink-0 rounded-full border-2 border-accent-foreground border-t-transparent motion-safe:animate-spin"
            />
          )}
          Save
        </button>
      </div>
    </form>
  );
}
