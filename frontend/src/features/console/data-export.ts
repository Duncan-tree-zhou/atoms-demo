import { isDataCollectionSlug } from './data';

const MAX_FILENAME_LENGTH = 120;
const PATH_SEPARATOR_PATTERN = /[\\/]+/g;
const UNSAFE_FILENAME_CHAR_PATTERN = /[^A-Za-z0-9._-]+/g;
const MULTIPLE_HYPHEN_PATTERN = /-{2,}/g;
const SAFE_STEM_CHAR_PATTERN = /[A-Za-z0-9]/;
const RESERVED_WINDOWS_NAME_PATTERN = /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i;
const SAFE_CSV_FILENAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]*\.csv$/;

function isStrippedControlCode(code: number): boolean {
  return (
    code <= 0x1f ||
    (code >= 0x7f && code <= 0x9f) ||
    code === 0x06_1c ||
    (code >= 0x20_0b && code <= 0x20_0f) ||
    (code >= 0x20_2a && code <= 0x20_2e) ||
    (code >= 0x20_60 && code <= 0x20_6f) ||
    code === 0xfe_ff
  );
}

function stripControlCharacters(value: string): string {
  let result = '';
  for (const character of value) {
    const code = character.charCodeAt(0);
    if (isStrippedControlCode(code)) continue;
    result += character;
  }
  return result;
}

export interface ExportedSessionDataCsv {
  blob: Blob;
  filename: string;
}

/**
 * Builds the authenticated CSV export path. `collection` is added as a
 * URL-encoded query parameter only when a specific collection is selected.
 */
export function buildDataExportCsvPath(
  sessionId: string,
  collection: string | null | undefined,
): string {
  const base = `/sessions/${encodeURIComponent(sessionId)}/data/export.csv`;
  if (collection === undefined || collection === null) return base;
  const params = new URLSearchParams();
  params.set('collection', collection);
  return `${base}?${params.toString()}`;
}

/** First 8 hex characters of a session id, or a sanitized short fallback. */
export function exportCsvShortSessionId(sessionId: string): string {
  const trimmed = sessionId.trim();
  const hex = trimmed.replace(/-/g, '');
  if (/^[0-9a-fA-F]{8}/.test(hex)) return hex.slice(0, 8).toLowerCase();
  const safe = trimmed.replace(/[^A-Za-z0-9]/g, '');
  if (safe !== '') return safe.slice(0, 8).toLowerCase();
  return 'session';
}

/** Contract fallback filename `aether-<short-id>-<collection|all>.csv`. */
export function exportCsvFallbackFilename(
  sessionId: string,
  collection: string | null | undefined,
): string {
  const segment =
    typeof collection === 'string' && isDataCollectionSlug(collection)
      ? collection
      : 'all';
  return `aether-${exportCsvShortSessionId(sessionId)}-${segment}.csv`;
}

function safeFallbackFilename(fallback: string): string {
  const stripped = stripControlCharacters(fallback)
    .replace(PATH_SEPARATOR_PATTERN, '-')
    .trim()
    .replace(UNSAFE_FILENAME_CHAR_PATTERN, '-')
    .replace(/\.{2,}/g, '.')
    .replace(MULTIPLE_HYPHEN_PATTERN, '-')
    .replace(/^[.-]+/, '')
    .replace(/[.-]+$/, '');
  const stem = /\.csv$/i.test(stripped) ? stripped.slice(0, -4) : stripped;
  if (!SAFE_STEM_CHAR_PATTERN.test(stem)) return 'download.csv';
  let value = `${stem.slice(0, MAX_FILENAME_LENGTH - 4).replace(/[.-]+$/, '')}.csv`;
  if (!SAFE_STEM_CHAR_PATTERN.test(value.slice(0, -4))) return 'download.csv';
  if (!SAFE_CSV_FILENAME_PATTERN.test(value)) value = 'download.csv';
  return value;
}

/**
 * Sanitizes a candidate download filename into a single safe `.csv` basename:
 * removes control/bidi/format characters and path separators, strips/replaces
 * unsafe characters, rejects dot-only/traversal/reserved device-name results,
 * requires a meaningful ASCII stem (otherwise falls back), forces a `.csv`
 * extension, and caps the length. Invalid candidates fall back to `fallback`.
 */
export function sanitizeCsvFilename(
  raw: string | null | undefined,
  fallback: string,
): string {
  const safeFallback = safeFallbackFilename(fallback);
  if (typeof raw !== 'string') return safeFallback;
  const cleaned = stripControlCharacters(raw)
    .replace(PATH_SEPARATOR_PATTERN, '-')
    .trim();
  if (cleaned === '') return safeFallback;
  const withoutExtension = /\.csv$/i.test(cleaned)
    ? cleaned.slice(0, -4)
    : cleaned;
  let stem = withoutExtension
    .replace(UNSAFE_FILENAME_CHAR_PATTERN, '-')
    .replace(/\.{2,}/g, '.')
    .replace(MULTIPLE_HYPHEN_PATTERN, '-')
    .replace(/^[.-]+/, '')
    .replace(/[.-]+$/, '');
  if (!SAFE_STEM_CHAR_PATTERN.test(stem)) return safeFallback;
  const reservedCandidate = stem.split('.')[0] ?? '';
  if (RESERVED_WINDOWS_NAME_PATTERN.test(reservedCandidate.trim())) {
    return safeFallback;
  }
  if (stem.length > MAX_FILENAME_LENGTH - 4) {
    stem = stem.slice(0, MAX_FILENAME_LENGTH - 4).replace(/[.-]+$/, '');
  }
  if (!SAFE_STEM_CHAR_PATTERN.test(stem)) return safeFallback;
  const value = `${stem}.csv`;
  if (!SAFE_CSV_FILENAME_PATTERN.test(value)) return safeFallback;
  return value;
}

function decodeExtValue(value: string): string {
  const trimmed = value.trim();
  const parts = trimmed.split("'");
  let encoded = trimmed;
  if (parts.length >= 3) {
    encoded = parts.slice(2).join("'");
  }
  try {
    return decodeURIComponent(encoded);
  } catch {
    return encoded;
  }
}

/**
 * Extracts a filename from a `Content-Disposition` header. Handles
 * case-insensitive `filename` / `filename*`, quoted/unquoted values, escaped
 * quotes, and semicolons inside quoted values. Prefers `filename*` when both
 * are present.
 */
export function parseContentDispositionFilename(
  header: string | null | undefined,
): string | null {
  if (typeof header !== 'string' || header.trim() === '') return null;
  const tokens: string[] = [];
  let current = '';
  let inQuotes = false;
  for (let index = 0; index < header.length; index += 1) {
    const char = header[index];
    if (char === undefined) continue;
    if (char === '\\' && inQuotes && index + 1 < header.length) {
      const next = header[index + 1];
      if (next !== undefined) {
        current += char + next;
        index += 1;
        continue;
      }
    }
    if (char === '"') {
      inQuotes = !inQuotes;
      current += char;
      continue;
    }
    if (char === ';' && !inQuotes) {
      tokens.push(current);
      current = '';
      continue;
    }
    current += char;
  }
  tokens.push(current);

  let plain: string | null = null;
  let extended: string | null = null;
  for (const token of tokens) {
    const equals = token.indexOf('=');
    if (equals === -1) continue;
    const key = token.slice(0, equals).trim().toLowerCase();
    if (key !== 'filename' && key !== 'filename*') continue;
    const rawValue = token.slice(equals + 1).trim();
    let value: string;
    if (
      rawValue.startsWith('"') &&
      rawValue.endsWith('"') &&
      rawValue.length >= 2
    ) {
      value = rawValue.slice(1, -1).replace(/\\(["\\])/g, '$1');
    } else {
      value = rawValue;
    }
    if (key === 'filename*') {
      extended = decodeExtValue(value);
    } else {
      plain = value;
    }
  }
  const chosen = extended ?? plain;
  if (chosen === null) return null;
  const trimmed = chosen.trim();
  return trimmed === '' ? null : trimmed;
}

/**
 * Resolves the downloaded CSV filename from the response header, sanitizing it
 * and falling back to the contract filename when missing/unsafe.
 */
export function resolveExportCsvFilename(
  header: string | null | undefined,
  sessionId: string,
  collection: string | null | undefined,
): string {
  const fallback = exportCsvFallbackFilename(sessionId, collection);
  const parsed = parseContentDispositionFilename(header);
  return sanitizeCsvFilename(parsed, fallback);
}
