import {
  asDataObject,
  collectDataColumns,
  formatBytes,
  formatDataPrimitive,
  formatSubmittedAt,
  formatUpdatedTime,
  isDataCollectionSlug,
  isStructuredValue,
  isValidDataLimit,
  parseSiteDataResponse,
  prettyDataJson,
} from './data';
import type { SiteDataRecord } from './types';

const validCollection = {
  name: 'submissions',
  file: 'submissions.jsonl',
  record_count: 2,
  size_bytes: 512,
  updated_at: '2026-12-19T08:00:00Z',
};

const validRecord = {
  collection: 'submissions',
  file: 'submissions.jsonl',
  line: 2,
  id: '7c1e8a52-9d3b-4f0a-8c2e-1a5b6c7d8e9f',
  submitted_at: '2026-12-19T08:00:00Z',
  data: { name: 'Ada', profile: { city: 'Paris' }, tags: ['a', 'b'] },
};

const validPayload = {
  collections: [validCollection],
  records: [validRecord],
  total_records: 2,
  truncated: true,
};

describe('Site data contract parsing', () => {
  test('Should validate and normalize a valid data response', () => {
    const parsed = parseSiteDataResponse(validPayload);
    expect(parsed).toEqual({
      collections: [validCollection],
      records: [validRecord],
      total_records: 2,
      truncated: true,
    });
    const withExtras = parseSiteDataResponse({
      ...validPayload,
      extra: 'ignored',
      collections: [
        { ...validCollection, file: 'submissions.jsonl', extra: 1 },
      ],
      records: [{ ...validRecord, extra: true }],
    });
    expect(withExtras).toEqual({
      collections: [validCollection],
      records: [validRecord],
      total_records: 2,
      truncated: true,
    });
  });

  test('Should accept empty data and nullable/primitive JSON values', () => {
    expect(
      parseSiteDataResponse({
        collections: [],
        records: [],
        total_records: 0,
        truncated: false,
      }),
    ).toEqual({
      collections: [],
      records: [],
      total_records: 0,
      truncated: false,
    });
    expect(
      parseSiteDataResponse({
        collections: [
          {
            ...validCollection,
            name: 'empty',
            file: 'empty.jsonl',
            record_count: 0,
            size_bytes: 0,
            updated_at: null,
          },
        ],
        records: [
          { ...validRecord, data: null },
          { ...validRecord, data: ['array', 1, true] },
          { ...validRecord, data: 'text' },
          { ...validRecord, data: 42 },
        ],
        total_records: 4,
        truncated: false,
      }),
    ).not.toBeNull();
  });

  test('Should reject malformed data responses', () => {
    const malformed: unknown[] = [
      null,
      [],
      'nope',
      { ...validPayload, collections: 'nope' },
      { ...validPayload, records: {} },
      { ...validPayload, total_records: -1 },
      { ...validPayload, total_records: 1.5 },
      { ...validPayload, total_records: '2' },
      { ...validPayload, truncated: 'false' },
      {
        ...validPayload,
        collections: [{ ...validCollection, name: '' }],
      },
      {
        ...validPayload,
        collections: [{ ...validCollection, name: 5 }],
      },
      {
        ...validPayload,
        collections: [{ ...validCollection, file: null }],
      },
      {
        ...validPayload,
        collections: [{ ...validCollection, record_count: -1 }],
      },
      {
        ...validPayload,
        collections: [{ ...validCollection, record_count: 1.5 }],
      },
      {
        ...validPayload,
        collections: [{ ...validCollection, record_count: '2' }],
      },
      {
        ...validPayload,
        collections: [{ ...validCollection, size_bytes: -1 }],
      },
      {
        ...validPayload,
        collections: [{ ...validCollection, size_bytes: null }],
      },
      {
        ...validPayload,
        collections: [{ ...validCollection, updated_at: 123 }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, collection: '' }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, file: 4 }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, line: 0 }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, line: 1.5 }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, line: '2' }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, id: '' }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, submitted_at: '' }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, submitted_at: 123 }],
      },
      {
        ...validPayload,
        records: [{ collection: 'submissions', file: 'f', line: 1, id: 'x' }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, data: Number.NaN }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, data: { bad: Number.POSITIVE_INFINITY } }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, data: [() => undefined] }],
      },
      {
        ...validPayload,
        records: [{ ...validRecord, data: new Date() }],
      },
    ];
    for (const payload of malformed) {
      expect(
        parseSiteDataResponse(payload),
        JSON.stringify(payload),
      ).toBeNull();
    }
  });

  test('Should deeply reject invalid nested JSON values and excessive depth', () => {
    expect(
      parseSiteDataResponse({
        ...validPayload,
        records: [{ ...validRecord, data: { a: { b: undefined } } }],
      }),
    ).toBeNull();
    let deep: unknown = 'leaf';
    for (let index = 0; index < 70; index += 1) {
      deep = { next: deep };
    }
    expect(
      parseSiteDataResponse({
        ...validPayload,
        records: [{ ...validRecord, data: deep }],
      }),
    ).toBeNull();
  });
});

describe('Site data query rules', () => {
  test('Should validate collection slugs and limits', () => {
    expect(isDataCollectionSlug('submissions')).toBe(true);
    expect(isDataCollectionSlug('a')).toBe(true);
    expect(isDataCollectionSlug('contact-form_2')).toBe(true);
    expect(isDataCollectionSlug('a'.repeat(32))).toBe(true);
    for (const invalid of [
      '',
      'Submissions',
      '-contact',
      '_contact',
      'contact form',
      'a'.repeat(33),
      'contact.json',
      null,
      5,
    ]) {
      expect(isDataCollectionSlug(invalid)).toBe(false);
    }
    expect(isValidDataLimit(1)).toBe(true);
    expect(isValidDataLimit(500)).toBe(true);
    for (const invalid of [0, 501, -1, 1.5, Number.NaN, '10', null]) {
      expect(isValidDataLimit(invalid)).toBe(false);
    }
  });
});

describe('Data rendering helpers', () => {
  test('Should collect the first 8 unique keys in first-seen order', () => {
    const records: SiteDataRecord[] = [
      {
        collection: 'submissions',
        file: 'submissions.jsonl',
        line: 2,
        id: 'r2',
        submitted_at: '2026-12-19T08:02:00Z',
        data: {
          email: 'ada@example.com',
          name: 'Ada',
          colors: ['warm'],
          profile: { city: 'Paris' },
          region: 'EU',
          plan: 'pro',
          source: 'form',
          notes: 'hi',
          extra9: 'ignored',
        },
      },
      {
        collection: 'submissions',
        file: 'submissions.jsonl',
        line: 1,
        id: 'r1',
        submitted_at: '2026-12-19T08:01:00Z',
        data: { name: 'Grace', extra9: 'also ignored', extra10: 'ignored' },
      },
      {
        collection: 'submissions',
        file: 'submissions.jsonl',
        line: 3,
        id: 'r3',
        submitted_at: '2026-12-19T08:03:00Z',
        data: ['not', 'an', 'object'],
      },
    ];
    expect(collectDataColumns(records)).toEqual([
      'email',
      'name',
      'colors',
      'profile',
      'region',
      'plan',
      'source',
      'notes',
    ]);
    expect(collectDataColumns(records, 2)).toEqual(['email', 'name']);
    expect(collectDataColumns([])).toEqual([]);
    expect(asDataObject(['array'])).toBeNull();
    expect(asDataObject({ a: 1 })).toEqual({ a: 1 });
  });

  test('Should format values, JSON, bytes and timestamps safely', () => {
    expect(formatDataPrimitive(null)).toBe('null');
    expect(formatDataPrimitive('hello')).toBe('hello');
    expect(formatDataPrimitive(12)).toBe('12');
    expect(formatDataPrimitive(false)).toBe('false');
    expect(formatDataPrimitive({ a: 1 })).toBe('{"a":1}');
    expect(formatDataPrimitive([1, 2])).toBe('[1,2]');
    expect(isStructuredValue({})).toBe(true);
    expect(isStructuredValue([])).toBe(true);
    expect(isStructuredValue('text')).toBe(false);
    expect(prettyDataJson({ a: { b: [1, 'x'] } })).toBe(
      '{\n  "a": {\n    "b": [\n      1,\n      "x"\n    ]\n  }\n}',
    );
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(1536)).toBe('1.5 KB');
    expect(formatBytes(2 * 1024 * 1024)).toBe('2.0 MB');
    expect(formatBytes(-1)).toBe('0 B');
    expect(formatBytes(Number.NaN)).toBe('0 B');
    expect(formatSubmittedAt('2026-12-19T08:00:00Z')).toBe(
      '2026-12-19 08:00:00 UTC',
    );
    expect(formatSubmittedAt('not a date')).toBe('not a date');
    const timestamp = new Date(2026, 11, 19, 8, 5, 9).getTime();
    expect(formatUpdatedTime(timestamp)).toBe('08:05:09');
  });
});
