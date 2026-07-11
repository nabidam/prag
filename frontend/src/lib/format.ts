// lib/format.ts — small, pure display-formatting utils shared across pages
// (CONVENTIONS.md: "lib/format.ts is a camelCase util", FILE_STRUCTURE.md:
// "relative time, latency tier, flag helpers"). T19 adds the flag-glyph
// helper (ARCH §2 geo row: "ip -> country_code via GeoLite2 mmdb, cached
// (flag glyph derived in frontend lib/format.ts)") — this file grows one
// helper per task that needs one, same pattern lib/api.ts already follows.

const REGIONAL_INDICATOR_BASE = 0x1f1e6; // Unicode codepoint for flag "A" (🇦)
const ASCII_UPPER_A = "A".charCodeAt(0);
const ISO2_RE = /^[A-Z]{2}$/;

/** Neutral placeholder flag (ARCH §7 EC-10 "geo miss ... rendered as
 * neutral flag; never raises") — a plain white flag, deliberately not any
 * real country's flag, used whenever `countryFlag` has no valid ISO-2 code
 * to derive a real one from.
 */
export const NEUTRAL_FLAG = "\u{1F3F3}\u{FE0F}"; // 🏳️

/** ISO-2 `countryCode` -> its two-letter regional-indicator flag emoji
 * (e.g. `"DE"` -> 🇩🇪), or `NEUTRAL_FLAG` on any geo-miss: `countryCode` is
 * `null`/empty (backend stored NULL, ARCH §3), or isn't exactly two A-Z
 * letters (defensive — a malformed value must still render, never throw,
 * matching the backend's own "never raises" contract for this column).
 *
 * Built purely from the two per-letter Unicode regional-indicator symbols
 * (`code point = 0x1F1E6 + (letter - 'A')`) — no image asset, no icon
 * font, so this never needs a network fetch or bundled flag sprite sheet.
 */
export function countryFlag(countryCode: string | null): string {
  if (!countryCode) return NEUTRAL_FLAG;
  const code = countryCode.toUpperCase();
  if (!ISO2_RE.test(code)) return NEUTRAL_FLAG;
  const codePoints = [...code].map(
    (letter) => REGIONAL_INDICATOR_BASE + (letter.charCodeAt(0) - ASCII_UPPER_A),
  );
  return String.fromCodePoint(...codePoints);
}

/** `proxies.last_tested` (epoch seconds, ARCH §3) -> S1 table's relative-time
 * cell (TASKS.md T21 AC: "last-tested relative-time column"). Same
 * bucketing `ChannelTable.tsx`'s local `formatLastScanned` already used for
 * `channels.last_scanned` (T7) — promoted here now that a second caller
 * (ProxyTable, T21) needs the identical behavior, per this file's own
 * one-helper-per-task-that-needs-one pattern.
 */
export function relativeTime(epochSeconds: number | null): string {
  if (epochSeconds === null) return "never";
  const deltaMin = Math.round((Date.now() - epochSeconds * 1000) / 60_000);
  if (deltaMin < 1) return "just now";
  if (deltaMin < 60) return `${deltaMin}m`;
  const deltaHr = Math.round(deltaMin / 60);
  if (deltaHr < 24) return `${deltaHr}h`;
  const deltaDay = Math.round(deltaHr / 24);
  return `${deltaDay}d`;
}

/** DESIGN.md §2 latency heat tiers: fast <=150ms, mid 151-400ms, slow
 * >400ms, or `null` for an untested/unknown latency (T13's `latencyClass`
 * promoted here now that ProxyTable.tsx (T21) needs the tier alongside the
 * Tailwind class it maps to, e.g. for the latency cell's heat underbar).
 */
export type LatencyTier = "fast" | "mid" | "slow" | null;

export function latencyTier(ms: number | null): LatencyTier {
  if (ms === null) return null;
  if (ms <= 150) return "fast";
  if (ms <= 400) return "mid";
  return "slow";
}

/** Tailwind text-color utility for a latency value (DESIGN.md §2 `--lat-*`
 * tokens); `--faint-foreground` for the untested "—" case (DESIGN.md §2
 * role table).
 */
export function latencyTextClass(tier: LatencyTier): string {
  switch (tier) {
    case "fast":
      return "text-lat-fast";
    case "mid":
      return "text-lat-mid";
    case "slow":
      return "text-lat-slow";
    default:
      return "text-faint-foreground";
  }
}

/** Tailwind background utility for the latency cell's 2px heat underbar
 * (DESIGN.md §6: "Latency cell = tabular value tinted by --lat-* tier with
 * a 2px heat underbar of the same token"); `transparent` when untested so
 * the "—" cell renders no underbar at all.
 */
export function latencyBarClass(tier: LatencyTier): string {
  switch (tier) {
    case "fast":
      return "bg-lat-fast";
    case "mid":
      return "bg-lat-mid";
    case "slow":
      return "bg-lat-slow";
    default:
      return "bg-transparent";
  }
}
