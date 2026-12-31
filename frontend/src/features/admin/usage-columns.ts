/**
 * Single source of truth for the Token usage table columns on /admin.
 *
 * Column order, labels, formatting metadata and the default visible set live
 * here so defaults and persisted configuration rules can change in one place.
 * The persisted selection is stored under a versioned localStorage key and is
 * always sanitized before use.
 */

export type UsageColumnId =
  | 'session'
  | 'owner'
  | 'total_tokens'
  | 'input_tokens'
  | 'output_tokens'
  | 'cached_input_tokens'
  | 'request_count'
  | 'last_used_at'
  | 'providers';

export type UsageTokenField =
  | 'total_tokens'
  | 'input_tokens'
  | 'output_tokens'
  | 'cached_input_tokens'
  | 'request_count';

export type UsageColumnFormat =
  'session' | 'owner' | 'token' | 'number' | 'last_used' | 'providers';

export interface UsageColumnDefinition {
  readonly id: UsageColumnId;
  readonly label: string;
  readonly align: 'left' | 'right';
  readonly format: UsageColumnFormat;
  readonly field?: UsageTokenField | 'last_used_at';
  readonly locked: boolean;
  readonly defaultVisible: boolean;
}

/** Column definitions in canonical display order. */
export const USAGE_COLUMNS: readonly UsageColumnDefinition[] = [
  {
    id: 'session',
    label: 'Session',
    align: 'left',
    format: 'session',
    locked: true,
    defaultVisible: true,
  },
  {
    id: 'owner',
    label: 'Owner',
    align: 'left',
    format: 'owner',
    locked: false,
    defaultVisible: true,
  },
  {
    id: 'total_tokens',
    label: 'Total tokens',
    align: 'right',
    format: 'token',
    field: 'total_tokens',
    locked: false,
    defaultVisible: true,
  },
  {
    id: 'input_tokens',
    label: 'Input tokens',
    align: 'right',
    format: 'token',
    field: 'input_tokens',
    locked: false,
    defaultVisible: true,
  },
  {
    id: 'output_tokens',
    label: 'Output tokens',
    align: 'right',
    format: 'token',
    field: 'output_tokens',
    locked: false,
    defaultVisible: true,
  },
  {
    id: 'cached_input_tokens',
    label: 'Cached input tokens',
    align: 'right',
    format: 'token',
    field: 'cached_input_tokens',
    locked: false,
    defaultVisible: false,
  },
  {
    id: 'request_count',
    label: 'Requests',
    align: 'right',
    format: 'number',
    field: 'request_count',
    locked: false,
    defaultVisible: true,
  },
  {
    id: 'last_used_at',
    label: 'Last used',
    align: 'left',
    format: 'last_used',
    field: 'last_used_at',
    locked: false,
    defaultVisible: true,
  },
  {
    id: 'providers',
    label: 'Providers',
    align: 'left',
    format: 'providers',
    locked: false,
    defaultVisible: false,
  },
];

/** Default visible columns: the common, compact set. */
export const DEFAULT_VISIBLE_USAGE_COLUMNS: readonly UsageColumnId[] = [
  'session',
  'owner',
  'total_tokens',
  'input_tokens',
  'output_tokens',
  'request_count',
  'last_used_at',
];

export const LOCKED_USAGE_COLUMN_ID: UsageColumnId = 'session';

export const USAGE_COLUMNS_STORAGE_VERSION = 2;

/** Versioned localStorage key; bump the version when the rules change. */
export const USAGE_COLUMNS_STORAGE_KEY = 'atoms.admin.usage-columns.v2';

/** Older/removed storage keys that must never be honored. */
export const LEGACY_USAGE_COLUMNS_STORAGE_KEYS: readonly string[] = [
  'atoms.admin.usage-columns',
  'atoms.admin.usage-columns.v1',
];

export const USAGE_COLUMN_IDS: readonly UsageColumnId[] = USAGE_COLUMNS.map(
  (column) => column.id,
);

const USAGE_COLUMN_ID_SET: ReadonlySet<string> = new Set(USAGE_COLUMN_IDS);

export interface UsageColumnsStorageLike {
  getItem: (key: string) => string | null;
  setItem: (key: string, value: string) => void;
  removeItem: (key: string) => void;
}

export interface StoredUsageColumns {
  version: typeof USAGE_COLUMNS_STORAGE_VERSION;
  visible: UsageColumnId[];
}

export function isUsageColumnId(value: unknown): value is UsageColumnId {
  return typeof value === 'string' && USAGE_COLUMN_ID_SET.has(value);
}

export function isUsageColumnLocked(id: UsageColumnId): boolean {
  return USAGE_COLUMNS.some((column) => column.id === id && column.locked);
}

export function getUsageColumn(
  id: UsageColumnId,
): UsageColumnDefinition | undefined {
  return USAGE_COLUMNS.find((column) => column.id === id);
}

export function getToggleableUsageColumns(): UsageColumnDefinition[] {
  return USAGE_COLUMNS.filter((column) => !column.locked);
}

function defaults(): UsageColumnId[] {
  return [...DEFAULT_VISIBLE_USAGE_COLUMNS];
}

/**
 * Normalizes any list of column ids: drops unknown ids and duplicates,
 * restores canonical display order, always includes the locked Session column
 * and falls back to the defaults when nothing valid remains.
 */
export function sanitizeUsageColumns(value: unknown): UsageColumnId[] {
  if (!Array.isArray(value)) return defaults();
  const selected = new Set<UsageColumnId>();
  for (const item of value) {
    if (isUsageColumnId(item)) selected.add(item);
  }
  if (selected.size === 0) return defaults();
  selected.add(LOCKED_USAGE_COLUMN_ID);
  return USAGE_COLUMN_IDS.filter((id) => selected.has(id));
}

/**
 * Validates the shape/version of a parsed persisted value. Stale versions,
 * wrong shapes, non-arrays and non-objects fall back to the defaults.
 */
export function sanitizeStoredUsageColumns(payload: unknown): UsageColumnId[] {
  if (
    typeof payload !== 'object' ||
    payload === null ||
    Array.isArray(payload)
  ) {
    return defaults();
  }
  const record = payload as Record<string, unknown>;
  if (record.version !== USAGE_COLUMNS_STORAGE_VERSION) return defaults();
  if (!Array.isArray(record.visible)) return defaults();
  return sanitizeUsageColumns(record.visible);
}

/** Parses a raw localStorage string; invalid JSON falls back to defaults. */
export function parseStoredUsageColumns(
  raw: string | null | undefined,
): UsageColumnId[] {
  if (typeof raw !== 'string' || raw.trim() === '') return defaults();
  try {
    return sanitizeStoredUsageColumns(JSON.parse(raw));
  } catch {
    return defaults();
  }
}

function resolveStorage(
  storage?: UsageColumnsStorageLike | null,
): UsageColumnsStorageLike | null {
  if (storage !== undefined) return storage;
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}

/** Reads and sanitizes the persisted column selection. Never throws. */
export function readStoredUsageColumns(
  storage?: UsageColumnsStorageLike | null,
): UsageColumnId[] {
  try {
    const target = resolveStorage(storage);
    if (!target) return defaults();
    return parseStoredUsageColumns(target.getItem(USAGE_COLUMNS_STORAGE_KEY));
  } catch {
    return defaults();
  }
}

/**
 * Persists a sanitized selection immediately. Storage failures are ignored so
 * the page keeps working with the in-memory selection.
 */
export function writeStoredUsageColumns(
  visible: readonly UsageColumnId[],
  storage?: UsageColumnsStorageLike | null,
): UsageColumnId[] {
  const sanitized = sanitizeUsageColumns(visible);
  try {
    const target = resolveStorage(storage);
    if (target) {
      const payload: StoredUsageColumns = {
        version: USAGE_COLUMNS_STORAGE_VERSION,
        visible: sanitized,
      };
      target.setItem(USAGE_COLUMNS_STORAGE_KEY, JSON.stringify(payload));
    }
  } catch {
    // Storage may be unavailable/read-only; selection still works in memory.
  }
  return sanitized;
}

/** Clears the persisted selection and returns the defaults. Never throws. */
export function resetStoredUsageColumns(
  storage?: UsageColumnsStorageLike | null,
): UsageColumnId[] {
  try {
    const target = resolveStorage(storage);
    if (target) {
      target.removeItem(USAGE_COLUMNS_STORAGE_KEY);
      for (const legacyKey of LEGACY_USAGE_COLUMNS_STORAGE_KEYS) {
        target.removeItem(legacyKey);
      }
    }
  } catch {
    // Ignore storage errors; defaults are still returned.
  }
  return defaults();
}

/**
 * Toggles one column. Session is locked, duplicates collapse and the result is
 * always sanitized; hiding all optional columns leaves only Session.
 */
export function toggleUsageColumn(
  visible: readonly UsageColumnId[],
  id: UsageColumnId,
): UsageColumnId[] {
  const current = sanitizeUsageColumns(visible);
  if (isUsageColumnLocked(id)) return current;
  const next = new Set(current);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  return sanitizeUsageColumns([...next]);
}

/** Returns visible column definitions in canonical display order. */
export function orderedVisibleUsageColumns(
  visible: readonly UsageColumnId[],
): UsageColumnDefinition[] {
  const selected = new Set(sanitizeUsageColumns(visible));
  return USAGE_COLUMNS.filter((column) => selected.has(column.id));
}

export function isUsageColumnVisible(
  visible: readonly UsageColumnId[],
  id: UsageColumnId,
): boolean {
  if (isUsageColumnLocked(id)) return true;
  return visible.includes(id);
}
