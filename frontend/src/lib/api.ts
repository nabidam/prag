// lib/api.ts — the ONLY place REST calls are made (CONVENTIONS.md: "no fetch
// in components"). Every endpoint gets a typed TanStack Query hook here;
// components consume the hook, never `fetch` directly.

import { useQuery, type UseQueryResult } from "@tanstack/react-query";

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
