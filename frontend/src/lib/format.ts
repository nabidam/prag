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
