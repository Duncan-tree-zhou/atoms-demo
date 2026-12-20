/**
 * Single source of truth for the Sessions table columns on /admin.
 *
 * Column order, labels, rendering metadata, locked flags and the default
 * visible set live here so defaults and persisted configuration rules can
 * change in one place. The persisted selection is stored under its own
 * versioned localStorage key (isolated from the Token usage columns key) and is
 * always sanitized before use.
 */

export type SessionColumnId =
  | 'session'
  | 'status'
  | 'published'
  | 'routes'
  | 'updated'
  | 'created'
  | 'last_error'
  | 'actions';

export type SessionColumnFormat =
  | 'session'
  | 'status'
  | 'published'
  | 'routes'
  | 'updated'
  | 'created'
  | 'last_error'
  | 'actions';

export interface SessionColumnDefinition {
  readonly id: SessionColumnId;
  readonly label: string;
  readonly align: 'left';
  readonly format: SessionColumnFormat;
  readonly locked: boolean;
  readonly defaultVisible: boolean;
}

/** Column definitions in canonical display order. */
export const SESSION_COLUMNS: readonly SessionColumnDefinition[] = [
  {
    id: 'session',
    label: 'Session',
    align: 'left',
    format: 'session',
    locked: true,
    defaultVisible: true,
  },
  {
    id: 'status',
    label: 'Status',
    align: 'left',
    format: 'status',
    locked: false,
    defaultVisible: true,
  },
  {
    id: 'published',
    label: 'Published site',
    align: 'left',
    format: 'published',
    locked: false,
    defaultVisible: true,
  },
  {
    id: 'routes',
    label: 'Custom routes',
    align: 'left',
    format: 'routes',
    locked: false,
    defaultVisible: true,
  },
  {
    id: 'updated',
    label: 'Updated',
    align: 'left',
    format: 'updated',
    locked: false,
    defaultVisible: true,
  },
  {
    id: 'created',
    label: 'Created',
    align: 'left',
    format: 'created',
    locked: false,
    defaultVisible: false,
  },
  {
    id: 'last_error',
    label: 'Last error',
    align: 'left',
    format: 'last_error',
    locked: false,
    defaultVisible: false,
  },
  {
    id: 'actions',
    label: 'Manage',
    align: 'left',
    format: 'actions',
    locked: true,
    defaultVisible: true,
  },
];

/** Default visible columns: the common fields only. */
export const DEFAULT_VISIBLE_SESSION_COLUMNS: readonly SessionColumnId[] = [
  'session',
  'status',
  'published',
  'routes',
  'updated',
  'actions',
];

/** Locked columns are always rendered and cannot be hidden. */
export const LOCKED_SESSION_COLUMN_IDS: readonly SessionColumnId[] = [
  'session',
  'actions',
];

export const SESSION_COLUMNS_STORAGE_VERSION = 1;

/** Versioned localStorage key; bump the version when the rules change. */
export const SESSION_COLUMNS_STORAGE_KEY = 'atoms.admin.session-columns.v1';

/** Older/removed storage keys that must never be honored. */
export const LEGACY_SESSION_COLUMNS_STORAGE_KEYS: readonly string[] = [
  'atoms.admin.session-columns',
];

export const SESSION_COLUMN_IDS: readonly SessionColumnId[] =
  SESSION_COLUMNS.map((column) => column.id);

const SESSION_COLUMN_ID_SET: ReadonlySet<string> = new Set(SESSION_COLUMN_IDS);

export interface SessionColumnsStorageLike {
  getItem: (key: string) => string | null;
  setItem: (key: string, value: string) => void;
  removeItem: (key: string) => void;
}

export interface StoredSessionColumns {
  version: typeof SESSION_COLUMNS_STORAGE_VERSION;
  visible: SessionColumnId[];
}

export function isSessionColumnId(value: unknown): value is SessionColumnId {
  return typeof value === 'string' && SESSION_COLUMN_ID_SET.has(value);
}

export function isSessionColumnLocked(id: SessionColumnId): boolean {
  return LOCKED_SESSION_COLUMN_IDS.includes(id);
}

export function getSessionColumn(
  id: SessionColumnId,
): SessionColumnDefinition | undefined {
  return SESSION_COLUMNS.find((column) => column.id === id);
}

export function getToggleableSessionColumns(): SessionColumnDefinition[] {
  return SESSION_COLUMNS.filter((column) => !column.locked);
}

function defaults(): SessionColumnId[] {
  return [...DEFAULT_VISIBLE_SESSION_COLUMNS];
}

/**
 * Normalizes any list of column ids: drops unknown ids and duplicates,
 * restores canonical display order, always includes the locked Session and
 * Manage columns, and falls back to the defaults when nothing valid remains.
 * A selection containing only the locked columns is valid (every optional
 * column hidden).
 */
export function sanitizeSessionColumns(value: unknown): SessionColumnId[] {
  if (!Array.isArray(value)) return defaults();
  const selected = new Set<SessionColumnId>();
  for (const item of value) {
    if (isSessionColumnId(item)) selected.add(item);
  }
  if (selected.size === 0) return defaults();
  for (const lockedId of LOCKED_SESSION_COLUMN_IDS) selected.add(lockedId);
  return SESSION_COLUMN_IDS.filter((id) => selected.has(id));
}

/**
 * Validates the shape/version of a parsed persisted value. Stale versions,
 * wrong shapes, non-arrays and non-objects fall back to the defaults.
 */
export function sanitizeStoredSessionColumns(
  payload: unknown,
): SessionColumnId[] {
  if (
    typeof payload !== 'object' ||
    payload === null ||
    Array.isArray(payload)
  ) {
    return defaults();
  }
  const record = payload as Record<string, unknown>;
  if (record.version !== SESSION_COLUMNS_STORAGE_VERSION) return defaults();
  if (!Array.isArray(record.visible)) return defaults();
  return sanitizeSessionColumns(record.visible);
}

/** Parses a raw localStorage string; invalid JSON falls back to defaults. */
export function parseStoredSessionColumns(
  raw: string | null | undefined,
): SessionColumnId[] {
  if (typeof raw !== 'string' || raw.trim() === '') return defaults();
  try {
    return sanitizeStoredSessionColumns(JSON.parse(raw));
  } catch {
    return defaults();
  }
}

function resolveStorage(
  storage?: SessionColumnsStorageLike | null,
): SessionColumnsStorageLike | null {
  if (storage !== undefined) return storage;
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}

/** Reads and sanitizes the persisted column selection. Never throws. */
export function readStoredSessionColumns(
  storage?: SessionColumnsStorageLike | null,
): SessionColumnId[] {
  try {
    const target = resolveStorage(storage);
    if (!target) return defaults();
    return parseStoredSessionColumns(
      target.getItem(SESSION_COLUMNS_STORAGE_KEY),
    );
  } catch {
    return defaults();
  }
}

/**
 * Persists a sanitized selection immediately. Storage failures are ignored so
 * the page keeps working with the in-memory selection.
 */
export function writeStoredSessionColumns(
  visible: readonly SessionColumnId[],
  storage?: SessionColumnsStorageLike | null,
): SessionColumnId[] {
  const sanitized = sanitizeSessionColumns(visible);
  try {
    const target = resolveStorage(storage);
    if (target) {
      const payload: StoredSessionColumns = {
        version: SESSION_COLUMNS_STORAGE_VERSION,
        visible: sanitized,
      };
      target.setItem(SESSION_COLUMNS_STORAGE_KEY, JSON.stringify(payload));
    }
  } catch {
    // Storage may be unavailable/read-only; selection still works in memory.
  }
  return sanitized;
}

/**
 * Clears the persisted session-column selection and returns the defaults. Only
 * the session column keys are touched. Never throws.
 */
export function resetStoredSessionColumns(
  storage?: SessionColumnsStorageLike | null,
): SessionColumnId[] {
  try {
    const target = resolveStorage(storage);
    if (target) {
      target.removeItem(SESSION_COLUMNS_STORAGE_KEY);
      for (const legacyKey of LEGACY_SESSION_COLUMNS_STORAGE_KEYS) {
        target.removeItem(legacyKey);
      }
    }
  } catch {
    // Ignore storage errors; defaults are still returned.
  }
  return defaults();
}

/**
 * Toggles one column. Locked columns cannot be hidden, duplicates collapse and
 * the result is always sanitized; hiding all optional columns leaves only the
 * locked Session and Manage columns.
 */
export function toggleSessionColumn(
  visible: readonly SessionColumnId[],
  id: SessionColumnId,
): SessionColumnId[] {
  const current = sanitizeSessionColumns(visible);
  if (isSessionColumnLocked(id)) return current;
  const next = new Set(current);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  return sanitizeSessionColumns([...next]);
}

/** Returns visible column definitions in canonical display order. */
export function orderedVisibleSessionColumns(
  visible: readonly SessionColumnId[],
): SessionColumnDefinition[] {
  const selected = new Set(sanitizeSessionColumns(visible));
  return SESSION_COLUMNS.filter((column) => selected.has(column.id));
}

export function isSessionColumnVisible(
  visible: readonly SessionColumnId[],
  id: SessionColumnId,
): boolean {
  if (isSessionColumnLocked(id)) return true;
  return visible.includes(id);
}
