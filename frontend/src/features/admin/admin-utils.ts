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

export function formatTokenCount(value: number): string {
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

export function formatUpdatedTime(timestamp: number | null): string | null {
  if (timestamp === null) return null;
  return new Date(timestamp).toISOString().slice(11, 19);
}
