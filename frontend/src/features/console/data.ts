import type {
  JsonValue,
  SiteDataCollection,
  SiteDataRecord,
  SiteDataResponse,
  SiteDataStatsCollection,
  SiteDataStatsResponse,
} from './types';

export const DATA_COLLECTION_SLUG_PATTERN = /^[a-z0-9][a-z0-9_-]{0,31}$/;
export const DATA_LIMIT_MIN = 1;
export const DATA_LIMIT_MAX = 500;
export const DATA_LIMIT_DEFAULT = 200;
export const DATA_REFRESH_INTERVAL_MS = 5000;
export const DATA_VISIBLE_RECORD_COLUMNS = 8;
export const DATA_LONG_VALUE_THRESHOLD = 72;
export const DATA_TABLE_VALUE_PREVIEW_LENGTH = 32;

const MAX_JSON_DEPTH = 64;

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return (
    typeof value === 'object' &&
    value !== null &&
    !Array.isArray(value) &&
    Object.prototype.toString.call(value) === '[object Object]'
  );
}

function isJsonValue(value: unknown, depth = 0): value is JsonValue {
  if (depth > MAX_JSON_DEPTH) return false;
  if (value === null) return true;
  if (typeof value === 'string' || typeof value === 'boolean') return true;
  if (typeof value === 'number') return Number.isFinite(value);
  if (Array.isArray(value)) {
    return value.every((item) => isJsonValue(item, depth + 1));
  }
  if (isPlainObject(value)) {
    return Object.values(value).every((item) => isJsonValue(item, depth + 1));
  }
  return false;
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim() !== '';
}

function isNonNegativeInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0;
}

export function isDataCollectionSlug(value: unknown): value is string {
  return typeof value === 'string' && DATA_COLLECTION_SLUG_PATTERN.test(value);
}

export function isValidDataLimit(value: unknown): value is number {
  return (
    typeof value === 'number' &&
    Number.isInteger(value) &&
    value >= DATA_LIMIT_MIN &&
    value <= DATA_LIMIT_MAX
  );
}

function parseSiteDataCollection(value: unknown): SiteDataCollection | null {
  if (!isPlainObject(value)) return null;
  if (!isNonEmptyString(value.name)) return null;
  if (typeof value.file !== 'string') return null;
  if (!isNonNegativeInteger(value.record_count)) return null;
  if (!isNonNegativeInteger(value.size_bytes)) return null;
  if (value.updated_at !== null && typeof value.updated_at !== 'string') {
    return null;
  }
  return {
    name: value.name,
    file: value.file,
    record_count: value.record_count,
    size_bytes: value.size_bytes,
    updated_at: value.updated_at,
  };
}

function parseSiteDataRecord(value: unknown): SiteDataRecord | null {
  if (!isPlainObject(value)) return null;
  if (!isNonEmptyString(value.collection)) return null;
  if (typeof value.file !== 'string') return null;
  if (
    typeof value.line !== 'number' ||
    !Number.isInteger(value.line) ||
    value.line < 1
  ) {
    return null;
  }
  if (!isNonEmptyString(value.id)) return null;
  if (!isNonEmptyString(value.submitted_at)) return null;
  if (!('data' in value) || !isJsonValue(value.data)) return null;
  return {
    collection: value.collection,
    file: value.file,
    line: value.line,
    id: value.id,
    submitted_at: value.submitted_at,
    data: value.data,
  };
}

/**
 * Strictly validates and normalizes a `GET /api/sessions/{id}/data` success
 * payload. Returns null for malformed payloads so callers can map them to an
 * error instead of crashing the console.
 */
export function parseSiteDataResponse(
  payload: unknown,
): SiteDataResponse | null {
  if (!isPlainObject(payload)) return null;
  if (!Array.isArray(payload.collections)) return null;
  if (!Array.isArray(payload.records)) return null;
  if (!isNonNegativeInteger(payload.total_records)) return null;
  if (typeof payload.truncated !== 'boolean') return null;

  const collections: SiteDataCollection[] = [];
  for (const item of payload.collections) {
    const collection = parseSiteDataCollection(item);
    if (!collection) return null;
    collections.push(collection);
  }

  const records: SiteDataRecord[] = [];
  for (const item of payload.records) {
    const record = parseSiteDataRecord(item);
    if (!record) return null;
    records.push(record);
  }

  return {
    collections,
    records,
    total_records: payload.total_records,
    truncated: payload.truncated,
  };
}

function safeNonNegativeInteger(value: unknown): number {
  if (
    typeof value !== 'number' ||
    !Number.isFinite(value) ||
    value < 0 ||
    Number.isNaN(value)
  ) {
    return 0;
  }
  const floored = Math.floor(value);
  if (!Number.isFinite(floored) || floored <= 0) return 0;
  return Math.min(floored, Number.MAX_SAFE_INTEGER);
}

function safeNullableTimestamp(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed === '' ? null : trimmed;
}

function parseSiteDataStatsCollection(
  value: unknown,
): SiteDataStatsCollection | null {
  if (!isPlainObject(value)) return null;
  if (!isNonEmptyString(value.name)) return null;
  return {
    name: value.name.trim(),
    record_count: safeNonNegativeInteger(value.record_count),
    size_bytes: safeNonNegativeInteger(value.size_bytes),
    last_submitted_at: safeNullableTimestamp(value.last_submitted_at),
    last_24h: safeNonNegativeInteger(value.last_24h),
    last_7d: safeNonNegativeInteger(value.last_7d),
  };
}

export interface ParseSiteDataStatsOptions {
  sessionId?: string;
}

/**
 * Parses `GET /api/sessions/{id}/data/stats` into a safe typed object. The
 * payload must be an object with a matching `session_id`; missing or invalid
 * numeric fields fall back to non-negative integers (never NaN/negative) and
 * malformed collection entries are skipped, so a bad stats payload can never
 * break the records table. Returns null only for non-object payloads or a
 * missing/mismatched session id.
 */
export function parseSiteDataStats(
  payload: unknown,
  options: ParseSiteDataStatsOptions = {},
): SiteDataStatsResponse | null {
  if (!isPlainObject(payload)) return null;
  const sessionId = safeNullableTimestamp(payload.session_id);
  if (sessionId === null) return null;
  const expectedSessionId =
    typeof options.sessionId === 'string'
      ? options.sessionId.trim()
      : undefined;
  if (expectedSessionId !== undefined && sessionId !== expectedSessionId) {
    return null;
  }
  const collections: SiteDataStatsCollection[] = [];
  const seenNames = new Set<string>();
  if (Array.isArray(payload.collections)) {
    for (const item of payload.collections) {
      const collection = parseSiteDataStatsCollection(item);
      if (!collection || seenNames.has(collection.name)) continue;
      seenNames.add(collection.name);
      collections.push(collection);
    }
  }
  return {
    session_id: sessionId,
    total_records: safeNonNegativeInteger(payload.total_records),
    total_last_24h: safeNonNegativeInteger(payload.total_last_24h),
    total_last_7d: safeNonNegativeInteger(payload.total_last_7d),
    last_submitted_at: safeNullableTimestamp(payload.last_submitted_at),
    collections,
  };
}

export function asDataObject(
  data: JsonValue,
): Record<string, JsonValue> | null {
  return isPlainObject(data) ? (data as Record<string, JsonValue>) : null;
}

export function isStructuredValue(value: JsonValue): boolean {
  return typeof value === 'object' && value !== null;
}

/**
 * Collects the first `max` unique top-level data keys in deterministic
 * first-seen order across the visible records (newest-first, as returned by
 * the server).
 */
export function collectDataColumns(
  records: SiteDataRecord[],
  max = DATA_VISIBLE_RECORD_COLUMNS,
): string[] {
  const columns: string[] = [];
  const seen = new Set<string>();
  for (const record of records) {
    const object = asDataObject(record.data);
    if (!object) continue;
    for (const key of Object.keys(object)) {
      if (seen.has(key)) continue;
      seen.add(key);
      columns.push(key);
      if (columns.length >= max) return columns;
    }
  }
  return columns;
}

export function formatDataPrimitive(value: JsonValue): string {
  if (value === null) return 'null';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  return JSON.stringify(value);
}

export function prettyDataJson(data: JsonValue): string {
  return JSON.stringify(data, null, 2);
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function formatSubmittedAt(value: string): string {
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) return value;
  const date = new Date(parsed);
  const pad = (part: number) => String(part).padStart(2, '0');
  return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(
    date.getUTCDate(),
  )} ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(
    date.getUTCSeconds(),
  )} UTC`;
}

export function formatUpdatedTime(timestamp: number): string {
  const date = new Date(timestamp);
  const pad = (part: number) => String(part).padStart(2, '0');
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(
    date.getSeconds(),
  )}`;
}
