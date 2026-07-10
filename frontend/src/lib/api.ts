// lib/api.ts — the ONLY place REST calls are made (CONVENTIONS.md: "no fetch
// in components"). Every endpoint gets a typed TanStack Query hook here;
// components consume the hook, never `fetch` directly.

import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseMutationResult,
  type UseQueryResult,
} from "@tanstack/react-query";

import type { ApiErrorEnvelope, Health } from "./types";

/** Thrown for any non-2xx response. Carries the parsed ARCH §4 error
 * envelope (`{error:{code,message,retry_after?}}`) when the backend sent
 * one; falls back to a generic shape otherwise (e.g. a non-JSON 500). */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly retryAfter?: number;

  constructor(status: number, code: string, message: string, retryAfter?: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.retryAfter = retryAfter;
  }
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });

  if (!res.ok) {
    let envelope: ApiErrorEnvelope | undefined;
    try {
      envelope = (await res.json()) as ApiErrorEnvelope;
    } catch {
      // Non-JSON error body (e.g. a proxy/500 page) — fall through below.
      envelope = undefined;
    }
    if (envelope?.error) {
      throw new ApiError(res.status, envelope.error.code, envelope.error.message, envelope.error.retry_after);
    }
    throw new ApiError(res.status, "unknown_error", res.statusText || "Request failed");
  }

  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

/** GET /api/health — proves backend connectivity on shell mount (ARCH §4). */
export function useHealth(): UseQueryResult<Health, ApiError> {
  return useQuery({
    queryKey: ["health"],
    queryFn: () => apiFetch<Health>("/api/health"),
  });
}

// ---------------------------------------------------------------------------
// Auth (ARCH §4 "Auth / Telegram session" table; S4 login wizard, App.tsx
// guard). Shapes defined here rather than lib/types.ts — T5 only touches
// this file, App.tsx and Login.tsx (TASKS.md T5).

/** GET /api/auth/status response. `phone` is present once authenticated. */
export interface AuthStatus {
  authenticated: boolean;
  phone?: string;
}

/** Shared response shape of every login-step endpoint — which step the S4
 * wizard should show next. `send-code` resolves to "code"|"password";
 * `verify-code` to "password"|"done"; `verify-password` to "done". */
export interface AuthStepResponse {
  step: "code" | "password" | "done";
}

const AUTH_STATUS_KEY = ["auth", "status"] as const;

/** GET /api/auth/status — the single source the App.tsx guard reads to
 * decide Login (S4) vs. the AppShell. */
export function useAuthStatus(): UseQueryResult<AuthStatus, ApiError> {
  return useQuery({
    queryKey: AUTH_STATUS_KEY,
    queryFn: () => apiFetch<AuthStatus>("/api/auth/status"),
  });
}

/** POST /api/auth/send-code {phone} — S4 step 1 ("Send code"). */
export function useSendCode(): UseMutationResult<AuthStepResponse, ApiError, { phone: string }> {
  return useMutation({
    mutationFn: (body) =>
      apiFetch<AuthStepResponse>("/api/auth/send-code", {
        method: "POST",
        body: JSON.stringify(body),
      }),
  });
}

/** POST /api/auth/verify-code {code} — S4 step 2 ("Verify"). On `step:"done"`
 * (no 2FA on the account) invalidates auth status so App.tsx's guard
 * re-evaluates and redirects to S1. */
export function useVerifyCode(): UseMutationResult<AuthStepResponse, ApiError, { code: string }> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body) =>
      apiFetch<AuthStepResponse>("/api/auth/verify-code", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: (data) => {
      if (data.step === "done") {
        void queryClient.invalidateQueries({ queryKey: AUTH_STATUS_KEY });
      }
    },
  });
}

/** POST /api/auth/verify-password {password} — S4 step 3 ("Sign in", 2FA
 * accounts only). Always terminal (`step:"done"`); invalidates auth status
 * so App.tsx's guard redirects to S1. */
export function useVerifyPassword(): UseMutationResult<
  AuthStepResponse,
  ApiError,
  { password: string }
> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body) =>
      apiFetch<AuthStepResponse>("/api/auth/verify-password", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: (data) => {
      if (data.step === "done") {
        void queryClient.invalidateQueries({ queryKey: AUTH_STATUS_KEY });
      }
    },
  });
}

/** POST /api/auth/logout — 204. Tears down the session (F5 re-login entry
 * point); invalidates auth status so the guard sends the user back to S4. */
export function useLogout(): UseMutationResult<void, ApiError, void> {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<void>("/api/auth/logout", { method: "POST" }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: AUTH_STATUS_KEY });
    },
  });
}
