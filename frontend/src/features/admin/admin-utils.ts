const KNOWN_PROVIDER_LABELS: Record<string, string> = {
  deepseek: 'DeepSeek',
};

const numberFormatter = new Intl.NumberFormat('en-US');
const dateTimeFormatter = new Intl.DateTimeFormat('en-US', {
  dateStyle: 'medium',
  timeStyle: 'short',
  timeZone: 'UTC',
});
const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export const NEVER_USED_LABEL = 'Never';

/**
 * Friendly display label for a provider id. Known providers get a tuned label
 * (`deepseek` -> `DeepSeek`); unknown/future provider ids render generically
 * without any frontend code change.
 */
export function providerLabel(provider: string): string {
  const trimmed = provider.trim();
  if (trimmed === '') return 'Unknown provider';
  const known = KNOWN_PROVIDER_LABELS[trimmed.toLowerCase()];
  if (known !== undefined) return known;
  return `${trimmed.charAt(0).toUpperCase()}${trimmed.slice(1)}`;
}

/** Placeholder rendered for missing or non-finite token/count values. */
export const MISSING_COUNT_LABEL = '—';

interface CompactTokenUnit {
  readonly suffix: string;
  readonly divisor: number;
  readonly next?: CompactTokenUnit;
}

const COMPACT_B_UNIT: CompactTokenUnit = {
  suffix: 'B',
  divisor: 1_000_000_000,
};
const COMPACT_M_UNIT: CompactTokenUnit = {
  suffix: 'M',
  divisor: 1_000_000,
  next: COMPACT_B_UNIT,
};
const COMPACT_K_UNIT: CompactTokenUnit = {
  suffix: 'k',
  divisor: 1000,
  next: COMPACT_M_UNIT,
};

// Compact token displays saturate above one quadrillion tokens (the largest
// value the current B-only scale presents compactly). This keeps the cell
// bounded and prevents huge finite values such as `1e30` or `Number.MAX_VALUE`
// from rendering JavaScript exponential notation (`1e+21B`). The full grouped
// exact value remains available from `formatExactTokenCount` for tooltips,
// `aria-label`, and screen-reader text.
const COMPACT_TOKEN_DISPLAY_LIMIT = 1_000_000_000_000_000;
const COMPACT_TOKEN_CLAMP_DISPLAY = '1000000B+';

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

/**
 * Formats a finite, non-negative magnitude in the given compact unit with one
 * decimal at most. Rounding is done in integer tenths of the unit so half-up
 * boundaries are exact, and values rounding to `1000.0k`/`1000.0M` promote to
 * the next unit instead of rendering as `1000k`/`1000M`.
 */
function formatCompactUnit(magnitude: number, unit: CompactTokenUnit): string {
  // `divisor / 10` is an exact integer (100, 100_000, 100_000_000), so
  // rounding `magnitude / tenthStep` yields integer tenths without multiplying
  // large token counts by 10 past the safe integer range.
  const tenths = Math.round(magnitude / (unit.divisor / 10));
  if (tenths >= 10_000 && unit.next !== undefined) {
    return formatCompactUnit(magnitude, unit.next);
  }
  const whole = Math.floor(tenths / 10);
  const fraction = tenths % 10;
  return fraction === 0
    ? `${whole}${unit.suffix}`
    : `${whole}.${fraction}${unit.suffix}`;
}

function formatCompactMagnitude(magnitude: number): string {
  if (magnitude > COMPACT_TOKEN_DISPLAY_LIMIT) {
    return COMPACT_TOKEN_CLAMP_DISPLAY;
  }
  if (magnitude < 1000) {
    const rounded = Math.round(magnitude);
    // A value such as 999.6 rounds to 1,000 and belongs in the k range.
    if (rounded < 1000) return String(rounded);
    return formatCompactUnit(rounded, COMPACT_K_UNIT);
  }
  if (magnitude < 1_000_000) {
    return formatCompactUnit(magnitude, COMPACT_K_UNIT);
  }
  if (magnitude < 1_000_000_000) {
    return formatCompactUnit(magnitude, COMPACT_M_UNIT);
  }
  return formatCompactUnit(magnitude, COMPACT_B_UNIT);
}

/**
 * Compact token-count display (single source of truth for token cells):
 * - `< 1,000`: plain integer, no grouping (`0`, `999`).
 * - `1,000 <= value < 1,000,000`: `k` with at most one decimal (`1k`, `1.2k`).
 * - `1,000,000 <= value < 1,000,000,000`: `M` with at most one decimal (`1.3M`).
 * - `>= 1,000,000,000`: `B` with at most one decimal (`1.2B`); no larger unit
 *   is invented, so large values stay in `B` up to the display bound
 *   (`1e12` -> `1000B`, `1e15` -> `1000000B`). Magnitudes above `1e15` clamp
 *   to `1000000B+` so huge finite values (`1e21`, `1e24`, `1e30`,
 *   `Number.MAX_VALUE`) never render JS scientific notation (`1e+21B`) or grow
 *   unbounded; their full grouped exact value stays available via
 *   `formatExactTokenCount` for tooltips and accessible text.
 * Trailing `.0` is trimmed. Values rounding up to a unit boundary roll over
 * cleanly (`999,950` -> `1M`, `999,950,000` -> `1B`). Negative values keep
 * their sign and apply the same magnitude rules; missing/non-finite values
 * render as `—` instead of `NaN`/`Infinity`.
 */
export function formatTokenCount(value: number | null | undefined): string {
  if (!isFiniteNumber(value)) return MISSING_COUNT_LABEL;
  if (value === 0) return '0';
  const negative = value < 0;
  const formatted = formatCompactMagnitude(Math.abs(value));
  return negative ? `-${formatted}` : formatted;
}

/**
 * Full token count with thousands separators for hover/focus exact values and
 * accessible text (`133,624`, `1,250,000`). `Intl.NumberFormat('en-US')`
 * expands huge finite values (`1e21`, `1e24`, `1e30`, `Number.MAX_VALUE`) into
 * fully grouped decimal digits without scientific notation or `Infinity`; the
 * unit tests lock that down. Non-finite/missing values render as `—` rather
 * than `NaN`/`Infinity`.
 */
export function formatExactTokenCount(
  value: number | null | undefined,
): string {
  if (!isFiniteNumber(value)) return MISSING_COUNT_LABEL;
  return numberFormatter.format(value);
}

/**
 * Non-token counts (e.g. Requests, session counts) keep full grouped integer
 * formatting without abbreviation.
 */
export function formatNumber(value: number | null | undefined): string {
  if (!isFiniteNumber(value)) return MISSING_COUNT_LABEL;
  return numberFormatter.format(value);
}

/**
 * Short, readable session id for compact table cells. Full ids stay available
 * through the `title` attribute and screen-reader text.
 */
export function shortSessionId(value: string): string {
  const trimmed = value.trim();
  if (trimmed === '') return 'Unknown session';
  if (UUID_PATTERN.test(trimmed)) return `${trimmed.slice(0, 8)}…`;
  if (trimmed.length <= 12) return trimmed;
  return `${trimmed.slice(0, 8)}…${trimmed.slice(-4)}`;
}

export function formatLastUsed(value: string | null): string {
  if (value === null || value.trim() === '') return NEVER_USED_LABEL;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return `${dateTimeFormatter.format(date)} UTC`;
}

export function safeHttpUrl(value: string | null | undefined): string | null {
  if (value === null || value === undefined || value.trim() === '') return null;
  try {
    const url = new URL(value);
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
    return url.href;
  } catch {
    return null;
  }
}

/**
 * A session has reached the fixed per-session token limit when its cumulative
 * total is greater than or equal to the server-provided limit (inclusive).
 * Missing/invalid limits or non-finite totals are treated as not reached.
 */
export function isSessionTokenLimitReached(
  totalTokens: number | null | undefined,
  sessionTokenLimit: number | null | undefined,
): boolean {
  return (
    isFiniteNumber(totalTokens) &&
    typeof sessionTokenLimit === 'number' &&
    Number.isFinite(sessionTokenLimit) &&
    totalTokens >= sessionTokenLimit
  );
}

export function formatUpdatedTime(timestamp: number | null): string | null {
  if (timestamp === null) return null;
  return new Date(timestamp).toISOString().slice(11, 19);
}
