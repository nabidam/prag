// lib/types.ts — shared REST response/error shapes (mirror ARCHITECTURE.md §4).
// Kept minimal for T2; grows one shape per task as each route lands.

/** GET /api/health response (ARCH §4). */
export interface Health {
  ok: boolean;
}

/** The single error shape every non-2xx REST response uses (ARCH §4 / §7). */
export interface ApiErrorPayload {
  code: string;
  message: string;
  retry_after?: number;
}

/** The envelope wrapping ApiErrorPayload on the wire: `{error:{...}}`. */
export interface ApiErrorEnvelope {
  error: ApiErrorPayload;
}
