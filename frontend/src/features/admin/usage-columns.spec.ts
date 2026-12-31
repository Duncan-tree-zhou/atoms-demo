import {
  DEFAULT_VISIBLE_USAGE_COLUMNS,
  getToggleableUsageColumns,
  getUsageColumn,
  isUsageColumnId,
  isUsageColumnLocked,
  isUsageColumnVisible,
  LEGACY_USAGE_COLUMNS_STORAGE_KEYS,
  orderedVisibleUsageColumns,
  parseStoredUsageColumns,
  readStoredUsageColumns,
  resetStoredUsageColumns,
  sanitizeStoredUsageColumns,
  sanitizeUsageColumns,
  toggleUsageColumn,
  USAGE_COLUMN_IDS,
  USAGE_COLUMNS,
  USAGE_COLUMNS_STORAGE_KEY,
  USAGE_COLUMNS_STORAGE_VERSION,
  type UsageColumnId,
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

describe('Token usage column configuration', () => {
  test('Should define all usage fields in one config and default to the common fields only', () => {
    expect(DEFAULT_VISIBLE_USAGE_COLUMNS).toEqual([
      'session',
      'owner',
      'total_tokens',
      'input_tokens',
      'output_tokens',
      'request_count',
      'last_used_at',
    ]);
    expect(USAGE_COLUMN_IDS).toEqual([
      'session',
      'owner',
      'total_tokens',
      'input_tokens',
      'output_tokens',
      'cached_input_tokens',
      'request_count',
      'last_used_at',
      'providers',
    ]);
    expect(USAGE_COLUMNS).toHaveLength(9);
    const byId = new Map(USAGE_COLUMNS.map((column) => [column.id, column]));
    expect(byId.get('session')).toMatchObject({
      label: 'Session',
      locked: true,
      defaultVisible: true,
      format: 'session',
    });
    expect(byId.get('owner')).toMatchObject({
      label: 'Owner',
      locked: false,
      defaultVisible: true,
      format: 'owner',
    });
    expect(byId.get('total_tokens')).toMatchObject({
      label: 'Total tokens',
      align: 'right',
      format: 'token',
      field: 'total_tokens',
      defaultVisible: true,
    });
    expect(byId.get('input_tokens')).toMatchObject({
      label: 'Input tokens',
      field: 'input_tokens',
      defaultVisible: true,
    });
    expect(byId.get('output_tokens')).toMatchObject({
      label: 'Output tokens',
      field: 'output_tokens',
      defaultVisible: true,
    });
    expect(byId.get('cached_input_tokens')).toMatchObject({
      label: 'Cached input tokens',
      field: 'cached_input_tokens',
      defaultVisible: false,
    });
    expect(byId.get('request_count')).toMatchObject({
      label: 'Requests',
      format: 'number',
      field: 'request_count',
      defaultVisible: true,
    });
    expect(byId.get('last_used_at')).toMatchObject({
      label: 'Last used',
      format: 'last_used',
      field: 'last_used_at',
      defaultVisible: true,
    });
    expect(byId.get('providers')).toMatchObject({
      label: 'Providers',
      format: 'providers',
      defaultVisible: false,
    });
    expect(
      USAGE_COLUMNS.filter((column) => column.defaultVisible).map(
        (column) => column.id,
      ),
    ).toEqual([...DEFAULT_VISIBLE_USAGE_COLUMNS]);
    expect(USAGE_COLUMNS_STORAGE_KEY).toMatch(
      /^atoms\.admin\.usage-columns\.v\d+$/,
    );
    expect(USAGE_COLUMNS_STORAGE_VERSION).toBe(2);
    expect(
      getToggleableUsageColumns().map((column) => column.id),
    ).not.toContain('session');
    expect(getToggleableUsageColumns()).toHaveLength(8);
    expect(isUsageColumnLocked('session')).toBe(true);
    expect(isUsageColumnLocked('total_tokens')).toBe(false);
    expect(isUsageColumnId('providers')).toBe(true);
    expect(isUsageColumnId('unknown')).toBe(false);
    expect(isUsageColumnId(null)).toBe(false);
    expect(getUsageColumn('requests' as UsageColumnId)).toBeUndefined();
    expect(getUsageColumn('cached_input_tokens')?.label).toBe(
      'Cached input tokens',
    );
    expect(isUsageColumnVisible(['total_tokens'], 'session')).toBe(true);
    expect(isUsageColumnVisible(['total_tokens'], 'total_tokens')).toBe(true);
    expect(
      isUsageColumnVisible(['total_tokens'], 'requests' as UsageColumnId),
    ).toBe(false);
  });

  test('Should order visible column definitions canonically and always include Session', () => {
    expect(
      orderedVisibleUsageColumns([
        'last_used_at',
        'session',
        'cached_input_tokens',
      ]).map((column) => column.id),
    ).toEqual(['session', 'cached_input_tokens', 'last_used_at']);
    expect(
      orderedVisibleUsageColumns([
        'total_tokens',
        'total_tokens',
      ] as UsageColumnId[]).map((column) => column.id),
    ).toEqual(['session', 'total_tokens']);
    expect(orderedVisibleUsageColumns([]).map((column) => column.id)).toEqual([
      ...DEFAULT_VISIBLE_USAGE_COLUMNS,
    ]);
  });

  test('Should sanitize invalid, unknown, duplicate and incomplete selections', () => {
    const defaults = [...DEFAULT_VISIBLE_USAGE_COLUMNS];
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
      expect(sanitizeUsageColumns(invalid), JSON.stringify(invalid)).toEqual(
        defaults,
      );
    }
    expect(
      sanitizeUsageColumns([
        'session',
        'future_column',
        'total_tokens',
        'total_tokens',
        'bogus',
      ]),
    ).toEqual(['session', 'total_tokens']);
    expect(sanitizeUsageColumns(['total_tokens', 'request_count'])).toEqual([
      'session',
      'total_tokens',
      'request_count',
    ]);
    expect(sanitizeUsageColumns(['session'])).toEqual(['session']);
    expect(
      sanitizeUsageColumns(['total_tokens', 'cached_input_tokens']),
    ).toEqual(['session', 'total_tokens', 'cached_input_tokens']);
  });

  test('Should validate stored payload shape, version and JSON safely', () => {
    const defaults = [...DEFAULT_VISIBLE_USAGE_COLUMNS];
    for (const invalid of [
      null,
      'session',
      1,
      [],
      {},
      { version: 2 },
      { version: 2, visible: 'session' },
      { version: 1, visible: ['session'] },
      { version: '2', visible: ['session'] },
      { visible: ['session'] },
      { version: null, visible: ['session'] },
    ]) {
      expect(
        sanitizeStoredUsageColumns(invalid),
        JSON.stringify(invalid),
      ).toEqual(defaults);
    }
    expect(
      sanitizeStoredUsageColumns({ version: 2, visible: ['session'] }),
    ).toEqual(['session']);
    expect(
      sanitizeStoredUsageColumns({
        version: 2,
        visible: ['bogus', 'request_count', 'request_count'],
      }),
    ).toEqual(['session', 'request_count']);
    expect(parseStoredUsageColumns(null)).toEqual(defaults);
    expect(parseStoredUsageColumns('')).toEqual(defaults);
    expect(parseStoredUsageColumns('   ')).toEqual(defaults);
    expect(parseStoredUsageColumns('not json')).toEqual(defaults);
    expect(
      parseStoredUsageColumns('{"version":1,"visible":["session"]}'),
    ).toEqual(defaults);
    expect(
      parseStoredUsageColumns(
        JSON.stringify({
          version: 2,
          visible: ['session', 'cached_input_tokens'],
        }),
      ),
    ).toEqual(['session', 'cached_input_tokens']);
  });

  test('Should toggle columns, keep Session locked and leave only Session when all optional columns are hidden', () => {
    expect(toggleUsageColumn(DEFAULT_VISIBLE_USAGE_COLUMNS, 'session')).toEqual(
      [...DEFAULT_VISIBLE_USAGE_COLUMNS],
    );
    expect(
      toggleUsageColumn(DEFAULT_VISIBLE_USAGE_COLUMNS, 'cached_input_tokens'),
    ).toEqual([
      'session',
      'owner',
      'total_tokens',
      'input_tokens',
      'output_tokens',
      'cached_input_tokens',
      'request_count',
      'last_used_at',
    ]);
    expect(
      toggleUsageColumn(
        toggleUsageColumn(DEFAULT_VISIBLE_USAGE_COLUMNS, 'total_tokens'),
        'total_tokens',
      ),
    ).toEqual([...DEFAULT_VISIBLE_USAGE_COLUMNS]);
    expect(
      toggleUsageColumn(
        toggleUsageColumn(DEFAULT_VISIBLE_USAGE_COLUMNS, 'providers'),
        'providers',
      ),
    ).toEqual([...DEFAULT_VISIBLE_USAGE_COLUMNS]);
    let onlySession: UsageColumnId[] = ['session'];
    for (const id of [
      'total_tokens',
      'input_tokens',
      'output_tokens',
      'cached_input_tokens',
      'request_count',
      'last_used_at',
      'providers',
    ] as UsageColumnId[]) {
      onlySession = toggleUsageColumn(onlySession, id);
      onlySession = toggleUsageColumn(onlySession, id);
    }
    expect(onlySession).toEqual(['session']);
    expect(toggleUsageColumn(['session'], 'session')).toEqual(['session']);
    expect(
      toggleUsageColumn(['session', 'request_count'], 'providers'),
    ).toEqual(['session', 'request_count', 'providers']);
  });

  test('Should persist, read and reset a versioned selection with localStorage', () => {
    const storage = memoryStorage();
    expect(readStoredUsageColumns(storage)).toEqual([
      ...DEFAULT_VISIBLE_USAGE_COLUMNS,
    ]);
    const wrote = writeStoredUsageColumns(
      ['session', 'total_tokens', 'cached_input_tokens'],
      storage,
    );
    expect(wrote).toEqual(['session', 'total_tokens', 'cached_input_tokens']);
    expect(
      JSON.parse(storage.data.get(USAGE_COLUMNS_STORAGE_KEY) ?? '{}'),
    ).toEqual({
      version: 2,
      visible: ['session', 'total_tokens', 'cached_input_tokens'],
    });
    expect(readStoredUsageColumns(storage)).toEqual([
      'session',
      'total_tokens',
      'cached_input_tokens',
    ]);

    // Sanitizes before persisting.
    writeStoredUsageColumns(
      ['request_count', 'request_count', 'bogus'] as unknown as UsageColumnId[],
      storage,
    );
    expect(readStoredUsageColumns(storage)).toEqual([
      'session',
      'request_count',
    ]);

    // Reset removes the versioned key, legacy keys and returns defaults.
    storage.data.set(LEGACY_USAGE_COLUMNS_STORAGE_KEYS[0] ?? '', 'legacy');
    expect(resetStoredUsageColumns(storage)).toEqual([
      ...DEFAULT_VISIBLE_USAGE_COLUMNS,
    ]);
    expect(storage.data.has(USAGE_COLUMNS_STORAGE_KEY)).toBe(false);
    expect(storage.data.has(LEGACY_USAGE_COLUMNS_STORAGE_KEYS[0] ?? '')).toBe(
      false,
    );
    expect(readStoredUsageColumns(storage)).toEqual([
      ...DEFAULT_VISIBLE_USAGE_COLUMNS,
    ]);
  });

  test('Should use global localStorage by default and ignore invalid values and old keys', () => {
    expect(readStoredUsageColumns()).toEqual([
      ...DEFAULT_VISIBLE_USAGE_COLUMNS,
    ]);
    writeStoredUsageColumns(['session', 'providers']);
    expect(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY)).toContain(
      '"providers"',
    );
    expect(readStoredUsageColumns()).toEqual(['session', 'providers']);

    localStorage.setItem(USAGE_COLUMNS_STORAGE_KEY, '{bad json');
    expect(readStoredUsageColumns()).toEqual([
      ...DEFAULT_VISIBLE_USAGE_COLUMNS,
    ]);

    localStorage.clear();
    localStorage.setItem(
      LEGACY_USAGE_COLUMNS_STORAGE_KEYS[0] ?? 'atoms.admin.usage-columns',
      JSON.stringify({ version: 1, visible: ['session', 'providers'] }),
    );
    expect(readStoredUsageColumns()).toEqual([
      ...DEFAULT_VISIBLE_USAGE_COLUMNS,
    ]);
    resetStoredUsageColumns();
    expect(localStorage.length).toBe(0);
  });

  test('Should handle unavailable or throwing storage safely', () => {
    expect(readStoredUsageColumns(throwingStorage)).toEqual([
      ...DEFAULT_VISIBLE_USAGE_COLUMNS,
    ]);
    expect(
      writeStoredUsageColumns(['session', 'providers'], throwingStorage),
    ).toEqual(['session', 'providers']);
    expect(resetStoredUsageColumns(throwingStorage)).toEqual([
      ...DEFAULT_VISIBLE_USAGE_COLUMNS,
    ]);
    expect(readStoredUsageColumns(null)).toEqual([
      ...DEFAULT_VISIBLE_USAGE_COLUMNS,
    ]);
    expect(
      writeStoredUsageColumns(DEFAULT_VISIBLE_USAGE_COLUMNS, null),
    ).toEqual([...DEFAULT_VISIBLE_USAGE_COLUMNS]);
    expect(resetStoredUsageColumns(null)).toEqual([
      ...DEFAULT_VISIBLE_USAGE_COLUMNS,
    ]);
  });
});
