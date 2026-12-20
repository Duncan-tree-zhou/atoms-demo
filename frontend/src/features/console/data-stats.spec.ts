import { parseSiteDataStats } from './data';

const SESSION_ID = '11111111-1111-4111-8111-111111111111';

const validStats = {
  session_id: SESSION_ID,
  total_records: 12,
  total_last_24h: 3,
  total_last_7d: 10,
  last_submitted_at: '2026-12-20T11:59:00Z',
  collections: [
    {
      name: 'contact',
      record_count: 5,
      size_bytes: 1024,
      last_submitted_at: '2026-12-19T09:00:00Z',
      last_24h: 0,
      last_7d: 4,
    },
    {
      name: 'submissions',
      record_count: 7,
      size_bytes: 2048,
      last_submitted_at: '2026-12-20T11:59:00Z',
      last_24h: 3,
      last_7d: 6,
    },
  ],
};

describe('Site data stats parsing', () => {
  test('Should parse a valid stats payload with multiple collections', () => {
    expect(parseSiteDataStats(validStats, { sessionId: SESSION_ID })).toEqual(
      validStats,
    );
    const withExtras = parseSiteDataStats({
      ...validStats,
      extra: 'ignored',
      collections: [{ ...validStats.collections[0], extra: 1 }],
    });
    expect(withExtras).toEqual({
      ...validStats,
      collections: [validStats.collections[0]],
    });
  });

  test('Should parse zeros, empty collections and null timestamps', () => {
    expect(
      parseSiteDataStats({
        session_id: SESSION_ID,
        total_records: 0,
        total_last_24h: 0,
        total_last_7d: 0,
        last_submitted_at: null,
        collections: [],
      }),
    ).toEqual({
      session_id: SESSION_ID,
      total_records: 0,
      total_last_24h: 0,
      total_last_7d: 0,
      last_submitted_at: null,
      collections: [],
    });
    expect(
      parseSiteDataStats({
        ...validStats,
        last_submitted_at: null,
        collections: [
          {
            name: 'empty',
            record_count: 0,
            size_bytes: 0,
            last_submitted_at: null,
            last_24h: 0,
            last_7d: 0,
          },
        ],
      }),
    ).toMatchObject({
      last_submitted_at: null,
      collections: [{ name: 'empty', last_submitted_at: null }],
    });
  });

  test('Should fall back safely for missing/malformed fields without NaN or negatives', () => {
    const parsed = parseSiteDataStats({
      session_id: SESSION_ID,
      total_records: '12',
      total_last_24h: -4,
      total_last_7d: Number.NaN,
      last_submitted_at: 42,
      collections: [
        null,
        [],
        { name: '' },
        { name: 5 },
        {
          name: '  safe  ',
          record_count: -2,
          size_bytes: '3',
          last_submitted_at: '   ',
          last_24h: 1.9,
          last_7d: Number.POSITIVE_INFINITY,
        },
        { name: 'safe', record_count: 9, size_bytes: 9 },
      ],
    });
    expect(parsed).toEqual({
      session_id: SESSION_ID,
      total_records: 0,
      total_last_24h: 0,
      total_last_7d: 0,
      last_submitted_at: null,
      collections: [
        {
          name: 'safe',
          record_count: 0,
          size_bytes: 0,
          last_submitted_at: null,
          last_24h: 1,
          last_7d: 0,
        },
      ],
    });
    expect(Number.isNaN(parsed?.total_records ?? Number.NaN)).toBe(false);
    expect(parsed?.collections.every((item) => item.record_count >= 0)).toBe(
      true,
    );

    expect(parseSiteDataStats({ session_id: SESSION_ID })).toEqual({
      session_id: SESSION_ID,
      total_records: 0,
      total_last_24h: 0,
      total_last_7d: 0,
      last_submitted_at: null,
      collections: [],
    });
    expect(
      parseSiteDataStats({
        session_id: SESSION_ID,
        collections: 'not-an-array',
        total_records: Number.MAX_SAFE_INTEGER + 100,
        total_last_24h: 0,
      }),
    ).toEqual({
      session_id: SESSION_ID,
      total_records: Number.MAX_SAFE_INTEGER,
      total_last_24h: 0,
      total_last_7d: 0,
      last_submitted_at: null,
      collections: [],
    });
  });

  test('Should require a valid session id matching the requested session', () => {
    for (const payload of [null, [], 'text', 5, {}, { session_id: '' }]) {
      expect(parseSiteDataStats(payload)).toBeNull();
    }
    expect(
      parseSiteDataStats(validStats, { sessionId: SESSION_ID }),
    ).not.toBeNull();
    expect(
      parseSiteDataStats(
        { ...validStats, session_id: '22222222-2222-4222-8222-222222222222' },
        { sessionId: SESSION_ID },
      ),
    ).toBeNull();
    expect(
      parseSiteDataStats(
        { ...validStats, session_id: 42 },
        { sessionId: SESSION_ID },
      ),
    ).toBeNull();
  });
});
