import {
  DEFAULT_VISIBLE_SESSION_COLUMNS,
  getSessionColumn,
  getToggleableSessionColumns,
  isSessionColumnId,
  isSessionColumnLocked,
  isSessionColumnVisible,
  LEGACY_SESSION_COLUMNS_STORAGE_KEYS,
  LOCKED_SESSION_COLUMN_IDS,
  orderedVisibleSessionColumns,
  parseStoredSessionColumns,
  readStoredSessionColumns,
  resetStoredSessionColumns,
  SESSION_COLUMN_IDS,
  SESSION_COLUMNS,
  SESSION_COLUMNS_STORAGE_KEY,
  SESSION_COLUMNS_STORAGE_VERSION,
  type SessionColumnId,
  sanitizeSessionColumns,
  sanitizeStoredSessionColumns,
  toggleSessionColumn,
  writeStoredSessionColumns,
} from './session-columns';
import {
  DEFAULT_VISIBLE_USAGE_COLUMNS,
  readStoredUsageColumns,
  resetStoredUsageColumns,
  toggleUsageColumn,
  USAGE_COLUMNS_STORAGE_KEY,
  writeStoredUsageColumns,
} from './usage-columns';

function memoryStorage() {
  const data = new Map<string, string>();
  return {
    data,
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => {
      data.set(key, value);
    },
    removeItem: (key: string) => {
      data.delete(key);
    },
  };
}

const throwingStorage = {
  getItem: () => {
    throw new Error('denied');
  },
  setItem: () => {
    throw new Error('denied');
  },
  removeItem: () => {
    throw new Error('denied');
  },
};

const DEFAULT_COLUMNS = [...DEFAULT_VISIBLE_SESSION_COLUMNS];

describe('Sessions column configuration', () => {
  test('Should define all session columns in one config with locked and default sets', () => {
    expect(DEFAULT_VISIBLE_SESSION_COLUMNS).toEqual([
      'session',
      'status',
      'published',
      'routes',
      'updated',
      'actions',
    ]);
    expect(SESSION_COLUMN_IDS).toEqual([
      'session',
      'status',
      'published',
      'routes',
      'updated',
      'created',
      'last_error',
      'actions',
    ]);
    expect(SESSION_COLUMNS).toHaveLength(8);
    const byId = new Map(SESSION_COLUMNS.map((column) => [column.id, column]));
    expect(byId.get('session')).toMatchObject({
      label: 'Session',
      locked: true,
      defaultVisible: true,
      format: 'session',
    });
    expect(byId.get('status')).toMatchObject({
      label: 'Status',
      locked: false,
      defaultVisible: true,
      format: 'status',
    });
    expect(byId.get('published')).toMatchObject({
      label: 'Published site',
      locked: false,
      defaultVisible: true,
      format: 'published',
    });
    expect(byId.get('routes')).toMatchObject({
      label: 'Custom routes',
      locked: false,
      defaultVisible: true,
      format: 'routes',
    });
    expect(byId.get('updated')).toMatchObject({
      label: 'Updated',
      locked: false,
      defaultVisible: true,
      format: 'updated',
    });
    expect(byId.get('created')).toMatchObject({
      label: 'Created',
      locked: false,
      defaultVisible: false,
      format: 'created',
    });
    expect(byId.get('last_error')).toMatchObject({
      label: 'Last error',
      locked: false,
      defaultVisible: false,
      format: 'last_error',
    });
    expect(byId.get('actions')).toMatchObject({
      label: 'Manage',
      locked: true,
      defaultVisible: true,
      format: 'actions',
    });
    expect(
      SESSION_COLUMNS.filter((column) => column.defaultVisible).map(
        (column) => column.id,
      ),
    ).toEqual(DEFAULT_COLUMNS);
    expect(LOCKED_SESSION_COLUMN_IDS).toEqual(['session', 'actions']);
    expect(SESSION_COLUMNS_STORAGE_KEY).toBe('atoms.admin.session-columns.v1');
    expect(SESSION_COLUMNS_STORAGE_KEY).not.toBe(USAGE_COLUMNS_STORAGE_KEY);
    expect(SESSION_COLUMNS_STORAGE_VERSION).toBe(1);
    expect(getToggleableSessionColumns().map((column) => column.id)).toEqual([
      'status',
      'published',
      'routes',
      'updated',
      'created',
      'last_error',
    ]);
    expect(isSessionColumnLocked('session')).toBe(true);
    expect(isSessionColumnLocked('actions')).toBe(true);
    expect(isSessionColumnLocked('status')).toBe(false);
    expect(isSessionColumnId('last_error')).toBe(true);
    expect(isSessionColumnId('unknown')).toBe(false);
    expect(isSessionColumnId(null)).toBe(false);
    expect(getSessionColumn('unknown' as SessionColumnId)).toBeUndefined();
    expect(getSessionColumn('actions')?.label).toBe('Manage');
    expect(isSessionColumnVisible([], 'session')).toBe(true);
    expect(isSessionColumnVisible([], 'actions')).toBe(true);
    expect(isSessionColumnVisible(['status'], 'status')).toBe(true);
    expect(
      isSessionColumnVisible(['status'], 'created' as SessionColumnId),
    ).toBe(false);
  });

  test('Should order visible session columns canonically and always include locked columns', () => {
    expect(
      orderedVisibleSessionColumns([
        'last_error',
        'actions',
        'routes',
        'created',
      ]).map((column) => column.id),
    ).toEqual(['session', 'routes', 'created', 'last_error', 'actions']);
    expect(
      orderedVisibleSessionColumns([
        'session',
        'status',
        'status',
      ] as SessionColumnId[]).map((column) => column.id),
    ).toEqual(['session', 'status', 'actions']);
    expect(orderedVisibleSessionColumns([]).map((column) => column.id)).toEqual(
      DEFAULT_COLUMNS,
    );
  });

  test('Should sanitize invalid, unknown, duplicate, missing-locked and locked-only selections', () => {
    for (const invalid of [
      null,
      undefined,
      'session',
      42,
      true,
      {},
      [],
      ['unknown-column'],
      ['unknown', 'also-unknown'],
    ]) {
      expect(sanitizeSessionColumns(invalid), JSON.stringify(invalid)).toEqual(
        DEFAULT_COLUMNS,
      );
    }
    expect(
      sanitizeSessionColumns([
        'session',
        'future_column',
        'status',
        'status',
        'bogus',
      ]),
    ).toEqual(['session', 'status', 'actions']);
    // Missing locked columns are restored in canonical order.
    expect(sanitizeSessionColumns(['published', 'routes'])).toEqual([
      'session',
      'published',
      'routes',
      'actions',
    ]);
    // A selection with every optional column hidden keeps only locked columns.
    expect(sanitizeSessionColumns(['actions', 'session'])).toEqual([
      'session',
      'actions',
    ]);
    expect(sanitizeSessionColumns(['session', 'actions'])).toEqual([
      'session',
      'actions',
    ]);
    expect(sanitizeSessionColumns(['last_error'])).toEqual([
      'session',
      'last_error',
      'actions',
    ]);
  });

  test('Should validate stored payload shape, version and JSON safely', () => {
    for (const invalid of [
      null,
      'session',
      1,
      [],
      {},
      { version: 1 },
      { version: 1, visible: 'session' },
      { version: 2, visible: ['session'] },
      { version: '1', visible: ['session'] },
      { visible: ['session'] },
      { version: null, visible: ['session'] },
    ]) {
      expect(
        sanitizeStoredSessionColumns(invalid),
        JSON.stringify(invalid),
      ).toEqual(DEFAULT_COLUMNS);
    }
    expect(
      sanitizeStoredSessionColumns({
        version: 1,
        visible: ['session', 'actions'],
      }),
    ).toEqual(['session', 'actions']);
    expect(
      sanitizeStoredSessionColumns({
        version: 1,
        visible: ['bogus', 'status', 'status'],
      }),
    ).toEqual(['session', 'status', 'actions']);
    expect(
      sanitizeStoredSessionColumns({
        version: 1,
        visible: ['created', 'last_error'],
      }),
    ).toEqual(['session', 'created', 'last_error', 'actions']);
    expect(parseStoredSessionColumns(null)).toEqual(DEFAULT_COLUMNS);
    expect(parseStoredSessionColumns('')).toEqual(DEFAULT_COLUMNS);
    expect(parseStoredSessionColumns('   ')).toEqual(DEFAULT_COLUMNS);
    expect(parseStoredSessionColumns('not json')).toEqual(DEFAULT_COLUMNS);
    expect(
      parseStoredSessionColumns('{"version":2,"visible":["session"]}'),
    ).toEqual(DEFAULT_COLUMNS);
    expect(
      parseStoredSessionColumns(
        JSON.stringify({
          version: 1,
          visible: ['session', 'created', 'last_error'],
        }),
      ),
    ).toEqual(['session', 'created', 'last_error', 'actions']);
  });

  test('Should toggle columns, keep locked columns and leave only Session and Manage when all optional are hidden', () => {
    expect(toggleSessionColumn(DEFAULT_COLUMNS, 'session')).toEqual(
      DEFAULT_COLUMNS,
    );
    expect(toggleSessionColumn(DEFAULT_COLUMNS, 'actions')).toEqual(
      DEFAULT_COLUMNS,
    );
    expect(toggleSessionColumn(DEFAULT_COLUMNS, 'created')).toEqual([
      'session',
      'status',
      'published',
      'routes',
      'updated',
      'created',
      'actions',
    ]);
    expect(
      toggleSessionColumn(
        toggleSessionColumn(DEFAULT_COLUMNS, 'created'),
        'created',
      ),
    ).toEqual(DEFAULT_COLUMNS);
    expect(
      toggleSessionColumn(
        toggleSessionColumn(DEFAULT_COLUMNS, 'last_error'),
        'last_error',
      ),
    ).toEqual(DEFAULT_COLUMNS);

    let onlyLocked: SessionColumnId[] = [...DEFAULT_COLUMNS];
    for (const optional of [
      'status',
      'published',
      'routes',
      'updated',
    ] as SessionColumnId[]) {
      onlyLocked = toggleSessionColumn(onlyLocked, optional);
      expect(onlyLocked).not.toContain(optional);
    }
    expect(onlyLocked).toEqual(['session', 'actions']);
    // Toggling an optional column back on from the locked-only state works.
    const withCreated = toggleSessionColumn(onlyLocked, 'created');
    expect(withCreated).toEqual(['session', 'created', 'actions']);
    expect(toggleSessionColumn(withCreated, 'created')).toEqual([
      'session',
      'actions',
    ]);
    expect(toggleSessionColumn(onlyLocked, 'session')).toEqual([
      'session',
      'actions',
    ]);
    expect(toggleSessionColumn(onlyLocked, 'actions')).toEqual([
      'session',
      'actions',
    ]);
    expect(toggleSessionColumn(onlyLocked, 'status')).toEqual([
      'session',
      'status',
      'actions',
    ]);
  });

  test('Should persist, read and reset a versioned session selection with localStorage', () => {
    const storage = memoryStorage();
    expect(readStoredSessionColumns(storage)).toEqual(DEFAULT_COLUMNS);
    const wrote = writeStoredSessionColumns(
      ['session', 'status', 'created', 'last_error', 'actions'],
      storage,
    );
    expect(wrote).toEqual([
      'session',
      'status',
      'created',
      'last_error',
      'actions',
    ]);
    expect(
      JSON.parse(storage.data.get(SESSION_COLUMNS_STORAGE_KEY) ?? '{}'),
    ).toEqual({
      version: 1,
      visible: ['session', 'status', 'created', 'last_error', 'actions'],
    });
    expect(readStoredSessionColumns(storage)).toEqual([
      'session',
      'status',
      'created',
      'last_error',
      'actions',
    ]);

    // Sanitizes before persisting and restores missing locked columns.
    writeStoredSessionColumns(
      ['last_error', 'last_error', 'bogus'] as unknown as SessionColumnId[],
      storage,
    );
    expect(readStoredSessionColumns(storage)).toEqual([
      'session',
      'last_error',
      'actions',
    ]);

    // Reset removes only session column keys and returns defaults.
    storage.data.set(
      LEGACY_SESSION_COLUMNS_STORAGE_KEYS[0] ?? 'atoms.admin.session-columns',
      'legacy',
    );
    expect(resetStoredSessionColumns(storage)).toEqual(DEFAULT_COLUMNS);
    expect(storage.data.has(SESSION_COLUMNS_STORAGE_KEY)).toBe(false);
    expect(
      storage.data.has(
        LEGACY_SESSION_COLUMNS_STORAGE_KEYS[0] ?? 'atoms.admin.session-columns',
      ),
    ).toBe(false);
    expect(readStoredSessionColumns(storage)).toEqual(DEFAULT_COLUMNS);
  });

  test('Should isolate the session columns storage key from the Token usage columns key', () => {
    const storage = memoryStorage();
    writeStoredUsageColumns(['session', 'providers'], storage);
    const usagePayload = storage.data.get(USAGE_COLUMNS_STORAGE_KEY);

    writeStoredSessionColumns(['session', 'created', 'actions'], storage);
    expect(readStoredUsageColumns(storage)).toEqual(['session', 'providers']);
    expect(storage.data.get(USAGE_COLUMNS_STORAGE_KEY)).toBe(usagePayload);
    expect(readStoredSessionColumns(storage)).toEqual([
      'session',
      'created',
      'actions',
    ]);

    resetStoredSessionColumns(storage);
    expect(storage.data.has(SESSION_COLUMNS_STORAGE_KEY)).toBe(false);
    expect(storage.data.get(USAGE_COLUMNS_STORAGE_KEY)).toBe(usagePayload);
    expect(readStoredUsageColumns(storage)).toEqual(['session', 'providers']);
    expect(readStoredSessionColumns(storage)).toEqual(DEFAULT_COLUMNS);

    writeStoredSessionColumns(['session', 'last_error', 'actions'], storage);
    const sessionPayload = storage.data.get(SESSION_COLUMNS_STORAGE_KEY);
    resetStoredUsageColumns(storage);
    expect(storage.data.has(USAGE_COLUMNS_STORAGE_KEY)).toBe(false);
    expect(storage.data.get(SESSION_COLUMNS_STORAGE_KEY)).toBe(sessionPayload);
    expect(readStoredSessionColumns(storage)).toEqual([
      'session',
      'last_error',
      'actions',
    ]);

    // Toggling one config never changes the other persisted selection.
    const toggledUsage = toggleUsageColumn(
      DEFAULT_VISIBLE_USAGE_COLUMNS,
      'providers',
    );
    writeStoredUsageColumns(toggledUsage, storage);
    expect(readStoredUsageColumns(storage)).toContain('providers');
    expect(readStoredSessionColumns(storage)).toEqual([
      'session',
      'last_error',
      'actions',
    ]);
    const toggledSession = toggleSessionColumn(DEFAULT_COLUMNS, 'created');
    writeStoredSessionColumns(toggledSession, storage);
    expect(readStoredSessionColumns(storage)).toContain('created');
    expect(readStoredUsageColumns(storage)).toContain('providers');
  });

  test('Should use global localStorage by default and ignore invalid values and old keys', () => {
    localStorage.clear();
    expect(readStoredSessionColumns()).toEqual(DEFAULT_COLUMNS);
    writeStoredSessionColumns(['session', 'created', 'actions']);
    expect(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY)).toContain(
      '"created"',
    );
    expect(readStoredSessionColumns()).toEqual([
      'session',
      'created',
      'actions',
    ]);

    localStorage.setItem(SESSION_COLUMNS_STORAGE_KEY, '{bad json');
    expect(readStoredSessionColumns()).toEqual(DEFAULT_COLUMNS);

    localStorage.clear();
    localStorage.setItem(
      LEGACY_SESSION_COLUMNS_STORAGE_KEYS[0] ?? 'atoms.admin.session-columns',
      JSON.stringify({ version: 1, visible: ['session', 'created'] }),
    );
    expect(readStoredSessionColumns()).toEqual(DEFAULT_COLUMNS);

    writeStoredUsageColumns(['session', 'providers']);
    resetStoredSessionColumns();
    expect(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY)).not.toBeNull();
    expect(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY)).toBeNull();
    expect(
      localStorage.getItem(
        LEGACY_SESSION_COLUMNS_STORAGE_KEYS[0] ?? 'atoms.admin.session-columns',
      ),
    ).toBeNull();
    localStorage.clear();
  });

  test('Should handle unavailable or throwing storage safely', () => {
    expect(readStoredSessionColumns(throwingStorage)).toEqual(DEFAULT_COLUMNS);
    expect(
      writeStoredSessionColumns(
        ['session', 'created', 'actions'],
        throwingStorage,
      ),
    ).toEqual(['session', 'created', 'actions']);
    expect(resetStoredSessionColumns(throwingStorage)).toEqual(DEFAULT_COLUMNS);
    expect(readStoredSessionColumns(null)).toEqual(DEFAULT_COLUMNS);
    expect(writeStoredSessionColumns(DEFAULT_COLUMNS, null)).toEqual(
      DEFAULT_COLUMNS,
    );
    expect(resetStoredSessionColumns(null)).toEqual(DEFAULT_COLUMNS);
  });
});
