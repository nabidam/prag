// components/LoginSteps.tsx — the three S4 wizard steps (PhoneStep,
// CodeStep, PasswordStep) plus their shared field/button primitives and
// error handling. Split out of pages/Login.tsx (TASKS.md T5: "co-located...
// or a small components file if a split past ~250 lines demands it") — the
// exported step components remain the single implementation of S4's
// "one field per step" pattern; Login.tsx only owns the step machine + card
// chrome.
import { type FormEvent, useEffect, useId, useState } from "react";

import { ApiError, useSendCode, useVerifyCode, useVerifyPassword } from "@/lib/api";

export type WizardStep = "phone" | "code" | "password";

/** Inline field error (UX.md S4 States: "inline message under the field...
 * field stays filled for correction" — inputs are never cleared on error,
 * only this message is shown alongside them). */
interface FieldError {
  code: string;
  message: string;
  /** Present only for `flood_wait` (EC-3) — seconds until retry is allowed. */
  retryAfter?: number;
}

// EC-1/2/3 copy mapping. `invalid_phone`/generic codes fall back to the
// backend's own message text (routes.py already returns human copy there).
function toFieldError(err: unknown, fallback: string): FieldError {
  if (err instanceof ApiError) {
    switch (err.code) {
      case "invalid_code":
        return { code: err.code, message: "Invalid code" };
      case "code_expired":
        return { code: err.code, message: "Code expired — request a new code." };
      case "wrong_password":
        return { code: err.code, message: "Wrong password" };
      case "flood_wait":
        return { code: err.code, message: "FloodWait", retryAfter: err.retryAfter };
      default:
        return { code: err.code, message: err.message || fallback };
    }
  }
  return { code: "unknown_error", message: fallback };
}

/** Ticks a FloodWait's retry_after down to 0 once per second (EC-3: "retry
 * allowed after it elapses"). A discrete text update, not a CSS animation —
 * prefers-reduced-motion (DESIGN.md §4) has nothing to degrade here. Note:
 * if the exact same retry_after arrives twice in a row the effect won't
 * re-fire (dependency unchanged); acceptable — a fresh submit always yields
 * a new countdown in practice. */
function useCountdown(retryAfterSeconds: number | undefined): number {
  const [remaining, setRemaining] = useState(retryAfterSeconds ?? 0);

  useEffect(() => {
    setRemaining(retryAfterSeconds ?? 0);
    if (!retryAfterSeconds) return undefined;
    const interval = window.setInterval(() => {
      setRemaining((prev) => Math.max(0, prev - 1));
    }, 1000);
    return () => window.clearInterval(interval);
  }, [retryAfterSeconds]);

  return remaining;
}

/** Local error + FloodWait-countdown state shared by all three steps. */
function useFieldError() {
  const [error, setError] = useState<FieldError | null>(null);
  const retryAfter = error?.code === "flood_wait" ? error.retryAfter : undefined;
  const remaining = useCountdown(retryAfter);
  const isFloodWaiting = retryAfter !== undefined && remaining > 0;
  const message =
    error?.code === "flood_wait" ? `FloodWait — try again in ${remaining}s` : error?.message;
  return { setError, message, isFloodWaiting };
}

function inputClassName(hasError: boolean): string {
  const border = hasError
    ? "border-danger"
    : "border-border hover:border-border-strong focus-visible:border-border-strong";
  return [
    "h-touch w-full rounded-sm border bg-surface px-3 text-body text-foreground",
    "placeholder:text-faint-foreground transition-colors duration-fast",
    "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring",
    "focus-visible:ring-offset-2 focus-visible:ring-offset-background",
    "disabled:cursor-not-allowed disabled:text-faint-foreground",
    border,
  ].join(" ");
}

interface FieldProps {
  id: string;
  label: string;
  type: string;
  value: string;
  onChange: (value: string) => void;
  error?: string;
  disabled: boolean;
  autoComplete?: string;
  inputMode?: "tel" | "numeric";
  placeholder?: string;
  maxLength?: number;
}

function Field(props: FieldProps) {
  const errorId = `${props.id}-error`;
  return (
    <div className="flex flex-col gap-2">
      <label htmlFor={props.id} className="text-label text-foreground">
        {props.label}
      </label>
      <input
        id={props.id}
        type={props.type}
        inputMode={props.inputMode}
        autoComplete={props.autoComplete}
        placeholder={props.placeholder}
        maxLength={props.maxLength}
        value={props.value}
        onChange={(e) => props.onChange(e.target.value)}
        disabled={props.disabled}
        aria-invalid={props.error ? true : undefined}
        aria-describedby={props.error ? errorId : undefined}
        required
        className={inputClassName(Boolean(props.error))}
      />
      {props.error && (
        <p id={errorId} role="alert" className="text-label text-danger">
          {props.error}
        </p>
      )}
    </div>
  );
}

function SubmitButton(props: { pending: boolean; disabled: boolean; children: string }) {
  return (
    <button
      type="submit"
      disabled={props.disabled}
      aria-busy={props.pending}
      className="inline-flex h-touch items-center justify-center gap-2 rounded-md bg-accent px-4 text-label text-accent-foreground transition-colors duration-fast hover:bg-accent-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background active:scale-[0.98] disabled:cursor-not-allowed disabled:bg-surface-raised disabled:text-faint-foreground"
    >
      {props.pending && (
        <span
          aria-hidden="true"
          className="h-3 w-3 shrink-0 rounded-full border-2 border-accent-foreground border-t-transparent motion-safe:animate-spin"
        />
      )}
      {props.children}
    </button>
  );
}

function BackLink(props: { onClick: () => void; disabled: boolean }) {
  return (
    <button
      type="button"
      onClick={props.onClick}
      disabled={props.disabled}
      className="text-label text-muted-foreground underline-offset-2 transition-colors duration-fast hover:text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background disabled:cursor-not-allowed disabled:text-faint-foreground"
    >
      ← Back
    </button>
  );
}

export function PhoneStep(props: {
  onAdvance: (step: WizardStep) => void;
  /** T27, F5: prefilled from `GET /api/auth/status`'s `phone` field on a
   * relogin after a mid-session expiry — `undefined` (fresh login, never
   * authenticated this process) falls back to the original empty field. */
  initialPhone?: string;
}) {
  const [phone, setPhone] = useState(props.initialPhone ?? "");
  const { message, setError, isFloodWaiting } = useFieldError();
  const sendCode = useSendCode();
  const fieldId = useId();

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    sendCode.mutate(
      { phone },
      {
        onSuccess: (data) => props.onAdvance(data.step === "password" ? "password" : "code"),
        onError: (err) => setError(toFieldError(err, "Could not send code. Try again.")),
      },
    );
  }

  return (
    <form onSubmit={handleSubmit} className="flex w-full flex-col gap-4" noValidate>
      <Field
        id={fieldId}
        label="Phone number"
        type="tel"
        inputMode="tel"
        autoComplete="tel"
        placeholder="+15551234567"
        value={phone}
        onChange={setPhone}
        error={message}
        disabled={sendCode.isPending}
      />
      <SubmitButton
        pending={sendCode.isPending}
        disabled={sendCode.isPending || isFloodWaiting || phone.trim().length === 0}
      >
        Send code →
      </SubmitButton>
    </form>
  );
}

export function CodeStep(props: { onAdvance: (step: WizardStep) => void; onBack: () => void }) {
  const [code, setCode] = useState("");
  const { message, setError, isFloodWaiting } = useFieldError();
  const verifyCode = useVerifyCode();
  const fieldId = useId();

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    verifyCode.mutate(
      { code },
      {
        onSuccess: (data) => {
          if (data.step === "password") props.onAdvance("password");
          // step === "done": useVerifyCode already invalidated auth status;
          // App.tsx's guard redirects away from /login on its own.
        },
        onError: (err) => setError(toFieldError(err, "Could not verify code. Try again.")),
      },
    );
  }

  return (
    <form onSubmit={handleSubmit} className="flex w-full flex-col gap-4" noValidate>
      <Field
        id={fieldId}
        label="Code"
        type="text"
        inputMode="numeric"
        autoComplete="one-time-code"
        placeholder="12345"
        maxLength={5}
        value={code}
        onChange={setCode}
        error={message}
        disabled={verifyCode.isPending}
      />
      <div className="flex items-center justify-between gap-4">
        <BackLink onClick={props.onBack} disabled={verifyCode.isPending} />
        <SubmitButton
          pending={verifyCode.isPending}
          disabled={verifyCode.isPending || isFloodWaiting || code.trim().length === 0}
        >
          Verify
        </SubmitButton>
      </div>
    </form>
  );
}

export function PasswordStep(props: { onBack: () => void }) {
  const [password, setPassword] = useState("");
  const { message, setError, isFloodWaiting } = useFieldError();
  const verifyPassword = useVerifyPassword();
  const fieldId = useId();

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    verifyPassword.mutate(
      { password },
      {
        onError: (err) => setError(toFieldError(err, "Could not sign in. Try again.")),
        // onSuccess (always step:"done"): useVerifyPassword already
        // invalidated auth status; App.tsx's guard takes it from there.
      },
    );
  }

  return (
    <form onSubmit={handleSubmit} className="flex w-full flex-col gap-4" noValidate>
      <Field
        id={fieldId}
        label="Password"
        type="password"
        autoComplete="current-password"
        placeholder="2FA password"
        value={password}
        onChange={setPassword}
        error={message}
        disabled={verifyPassword.isPending}
      />
      <div className="flex items-center justify-between gap-4">
        <BackLink onClick={props.onBack} disabled={verifyPassword.isPending} />
        <SubmitButton
          pending={verifyPassword.isPending}
          disabled={verifyPassword.isPending || isFloodWaiting || password.length === 0}
        >
          Sign in
        </SubmitButton>
      </div>
    </form>
  );
}
