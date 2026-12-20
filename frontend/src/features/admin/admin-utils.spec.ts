import {
  formatExactTokenCount,
  formatLastUsed,
  formatNumber,
  formatTokenCount,
  formatUpdatedTime,
  MISSING_COUNT_LABEL,
  NEVER_USED_LABEL,
  providerLabel,
  safeHttpUrl,
  shortSessionId,
} from './admin-utils';
import {
  asciiLowercase,
  buildRoutePreview,
  cleanBaselineNames,
  isRouteConfigDirty,
  normalizeRouteName,
  orderedRouteNames,
  routeListsEqual,
  routePathFor,
  validateRouteRows,
} from './route-config';

describe('Admin formatting helpers', () => {
  test('Should map deepseek to a friendly label and render unknown providers generically', () => {
    expect(providerLabel('deepseek')).toBe('DeepSeek');
    expect(providerLabel('DeepSeek')).toBe('DeepSeek');
    expect(providerLabel('  deepseek  ')).toBe('DeepSeek');
    expect(providerLabel('openai')).toBe('Openai');
    expect(providerLabel('future-vendor')).toBe('Future-vendor');
    expect(providerLabel('xAI')).toBe('XAI');
    expect(providerLabel('   ')).toBe('Unknown provider');
  });

  test('Should format exact and non-token counts with grouping separators', () => {
    expect(formatExactTokenCount(0)).toBe('0');
    expect(formatExactTokenCount(999)).toBe('999');
    expect(formatExactTokenCount(1000)).toBe('1,000');
    expect(formatExactTokenCount(1234)).toBe('1,234');
    expect(formatExactTokenCount(133_624)).toBe('133,624');
    expect(formatExactTokenCount(2_000_000_000)).toBe('2,000,000,000');
    expect(formatExactTokenCount(-1234)).toBe('-1,234');
    expect(formatExactTokenCount(1234.5)).toBe('1,234.5');
    expect(formatExactTokenCount(null)).toBe(MISSING_COUNT_LABEL);
    expect(formatExactTokenCount(undefined)).toBe(MISSING_COUNT_LABEL);
    expect(formatExactTokenCount(Number.NaN)).toBe(MISSING_COUNT_LABEL);
    expect(formatExactTokenCount(Number.POSITIVE_INFINITY)).toBe(
      MISSING_COUNT_LABEL,
    );
    expect(formatExactTokenCount(Number.NEGATIVE_INFINITY)).toBe(
      MISSING_COUNT_LABEL,
    );

    // Non-token counts (Requests/session counts) keep full grouping.
    expect(formatNumber(0)).toBe('0');
    expect(formatNumber(999)).toBe('999');
    expect(formatNumber(1234)).toBe('1,234');
    expect(formatNumber(12_345)).toBe('12,345');
    expect(formatNumber(133_624)).toBe('133,624');
    expect(formatNumber(2_000_000_000)).toBe('2,000,000,000');
    expect(formatNumber(Number.NaN)).toBe(MISSING_COUNT_LABEL);
    expect(formatNumber(null)).toBe(MISSING_COUNT_LABEL);
  });

  test('Should format compact token counts with exact k/M/B boundaries', () => {
    expect(formatTokenCount(0)).toBe('0');
    expect(formatTokenCount(1)).toBe('1');
    expect(formatTokenCount(999)).toBe('999');
    expect(formatTokenCount(1000)).toBe('1k');
    expect(formatTokenCount(1234)).toBe('1.2k');
    expect(formatTokenCount(9999)).toBe('10k');
    expect(formatTokenCount(12_345)).toBe('12.3k');
    expect(formatTokenCount(133_624)).toBe('133.6k');
    expect(formatTokenCount(1_000_000)).toBe('1M');
    expect(formatTokenCount(1_250_000)).toBe('1.3M');
    expect(formatTokenCount(133_624_000)).toBe('133.6M');
    expect(formatTokenCount(1_000_000_000)).toBe('1B');
    expect(formatTokenCount(1_234_567_890)).toBe('1.2B');
    expect(formatTokenCount(2_000_000_000)).toBe('2B');

    // Rounding half cases and trailing `.0` trimming.
    expect(formatTokenCount(1005)).toBe('1k');
    expect(formatTokenCount(1050)).toBe('1.1k');
    expect(formatTokenCount(12_349)).toBe('12.3k');
    expect(formatTokenCount(12_350)).toBe('12.4k');
    expect(formatTokenCount(1_250_000_000)).toBe('1.3B');
    expect(formatTokenCount(1_249_999_999)).toBe('1.2B');
  });

  test('Should roll compact units over at boundaries without rendering 1000k or 1000M', () => {
    expect(formatTokenCount(999_949)).toBe('999.9k');
    expect(formatTokenCount(999_950)).toBe('1M');
    expect(formatTokenCount(999_999)).toBe('1M');
    expect(formatTokenCount(999_949_999)).toBe('999.9M');
    expect(formatTokenCount(999_950_000)).toBe('1B');
    expect(formatTokenCount(999_999_999)).toBe('1B');

    // No larger suffix (T) is invented; very large values remain compact in B.
    expect(formatTokenCount(1_000_000_000_000)).toBe('1000B');
    expect(formatTokenCount(1_000_000_000_000_000)).toBe('1000000B');
    expect(formatTokenCount(999_950_000_000)).toBe('1000B');
  });

  test('Should handle decimals, negatives, and non-finite token counts gracefully', () => {
    expect(formatTokenCount(0.4)).toBe('0');
    expect(formatTokenCount(0.5)).toBe('1');
    expect(formatTokenCount(999.4)).toBe('999');
    expect(formatTokenCount(999.6)).toBe('1k');
    expect(formatTokenCount(1234.5)).toBe('1.2k');
    expect(formatTokenCount(-999)).toBe('-999');
    expect(formatTokenCount(-1234)).toBe('-1.2k');
    expect(formatTokenCount(-1_250_000)).toBe('-1.3M');
    expect(formatTokenCount(-2_000_000_000)).toBe('-2B');
    expect(formatTokenCount(-0)).toBe('0');

    for (const missing of [
      null,
      undefined,
      Number.NaN,
      Number.POSITIVE_INFINITY,
      Number.NEGATIVE_INFINITY,
    ]) {
      expect(formatTokenCount(missing), String(missing)).toBe(
        MISSING_COUNT_LABEL,
      );
    }
    // Missing/non-finite placeholders never contain NaN/Infinity/undefined.
    for (const raw of [null, undefined, Number.NaN, Number.POSITIVE_INFINITY]) {
      const compact = formatTokenCount(raw);
      const exact = formatExactTokenCount(raw);
      expect(compact).not.toMatch(/NaN|Infinity|undefined/);
      expect(exact).not.toMatch(/NaN|Infinity|undefined/);
      expect(compact).toBe(MISSING_COUNT_LABEL);
      expect(exact).toBe(MISSING_COUNT_LABEL);
    }
  });

  test('Should retain the exact original token count for tooltips at every boundary', () => {
    for (const value of [
      0, 1, 999, 1000, 1234, 9999, 12_345, 133_624, 999_949, 999_950, 999_999,
      1_000_000, 999_949_999, 999_950_000, 1_000_000_000, 1_234_567_890,
      2_000_000_000, 1_250_000,
    ]) {
      expect(formatExactTokenCount(value)).toBe(
        new Intl.NumberFormat('en-US').format(value),
      );
    }
    expect(formatExactTokenCount(133_624)).toBe('133,624');
    expect(formatExactTokenCount(999_950)).toBe('999,950');
    expect(formatExactTokenCount(1_234_567_890)).toBe('1,234,567,890');
  });

  test('Should shorten readable session ids while keeping short values intact', () => {
    expect(shortSessionId('11111111-1111-4111-8111-111111111111')).toBe(
      '11111111…',
    );
    expect(shortSessionId('  a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d  ')).toBe(
      'a1b2c3d4…',
    );
    expect(shortSessionId('session-1234')).toBe('session-1234');
    expect(shortSessionId('session-1234567890')).toBe('session-…7890');
    expect(shortSessionId('   ')).toBe('Unknown session');
  });

  test('Should format last-used timestamps plainly and handle never/invalid values', () => {
    expect(formatLastUsed(null)).toBe(NEVER_USED_LABEL);
    expect(formatLastUsed('   ')).toBe(NEVER_USED_LABEL);
    expect(formatLastUsed('2026-12-20T08:00:00Z')).toBe(
      'Dec 20, 2026, 8:00 AM UTC',
    );
    expect(formatLastUsed('not-a-date')).toBe('not-a-date');
  });

  test('Should only treat http(s) URLs as safe external links', () => {
    expect(safeHttpUrl('https://atoms.treezh.com/p/id/')).toBe(
      'https://atoms.treezh.com/p/id/',
    );
    expect(safeHttpUrl('http://example.com')).toBe('http://example.com/');
    for (const unsafe of [
      null,
      undefined,
      '',
      '   ',
      'javascript:alert(1)',
      'data:text/html,<script>alert(1)</script>',
      'ftp://example.com',
      'not a url',
    ]) {
      expect(safeHttpUrl(unsafe), String(unsafe)).toBeNull();
    }
  });

  test('Should format last-updated times or return null', () => {
    expect(formatUpdatedTime(null)).toBeNull();
    expect(formatUpdatedTime(Date.parse('2026-12-20T08:09:10Z'))).toBe(
      '08:09:10',
    );
  });
});

describe('Route config validation and previews', () => {
  test('Should normalize route names with trimming and ASCII lowercasing only', () => {
    expect(asciiLowercase('My-Shop-9')).toBe('my-shop-9');
    expect(asciiLowercase('ÉA')).toBe('Éa');
    expect(normalizeRouteName('  My-Shop  ')).toBe('my-shop');
    expect(
      orderedRouteNames([
        { id: 'a', value: ' My-Shop ' },
        { id: 'b', value: 'LANDING' },
      ]),
    ).toEqual(['my-shop', 'landing']);
  });

  test('Should validate valid rows and preserve submitted order', () => {
    const result = validateRouteRows([
      { id: 'a', value: ' My-Shop ' },
      { id: 'b', value: 'landing' },
      { id: 'c', value: 'a' },
    ]);
    expect(result.hasErrors).toBe(false);
    expect(result.duplicate).toBe(false);
    expect(result.uuid).toBe(false);
    expect(result.pattern).toBe(false);
    expect(result.required).toBe(false);
    expect(result.tooMany).toBe(false);
    expect(result.summary).toBeNull();
    expect(result.rowErrors).toEqual({});
    expect(result.normalizedNames).toEqual(['my-shop', 'landing', 'a']);
    expect(validateRouteRows([])).toMatchObject({
      hasErrors: false,
      normalizedNames: [],
      summary: null,
    });
  });

  test('Should flag required, pattern, and UUID errors per row and in the summary', () => {
    const empty = validateRouteRows([{ id: 'a', value: '   ' }]);
    expect(empty.required).toBe(true);
    expect(empty.rowErrors.a).toMatch(/Enter a route name/);
    expect(empty.summary).toMatch(/Enter a route name/);

    for (const bad of [
      '-starts-with-hyphen',
      'ends-with-hyphen-',
      'bad_underscore',
      'has space',
      'UPPER!',
      'a'.repeat(65),
    ]) {
      const result = validateRouteRows([{ id: 'a', value: bad }]);
      expect(result.pattern, bad).toBe(true);
      expect(result.rowErrors.a, bad).toMatch(/1-64 lowercase letters/);
      expect(result.summary).toMatch(/1-64 lowercase letters/);
    }

    const uuid = validateRouteRows([
      { id: 'a', value: '8D0C9F0E-4B7A-4A41-9F5E-2A1B3C4D5E6F' },
    ]);
    expect(uuid.uuid).toBe(true);
    expect(uuid.rowErrors.a).toMatch(/UUID/);
    expect(uuid.summary).toMatch(/UUID/);
  });

  test('Should reject duplicates after trim/lowercase per row and at request level', () => {
    const result = validateRouteRows([
      { id: 'a', value: 'My-Shop' },
      { id: 'b', value: ' my-shop ' },
      { id: 'c', value: 'landing' },
    ]);
    expect(result.duplicate).toBe(true);
    expect(result.hasErrors).toBe(true);
    expect(result.rowErrors.a).toBe(
      'Duplicate route name. Each route name must be unique.',
    );
    expect(result.rowErrors.b).toBe(
      'Duplicate route name. Each route name must be unique.',
    );
    expect(result.rowErrors.c).toBeUndefined();
    expect(result.summary).toBe(
      'Duplicate route name. Each route name must be unique.',
    );
  });

  test('Should combine row errors and prioritize summary messages', () => {
    const combined = validateRouteRows([
      { id: 'a', value: 'Bad_Name' },
      { id: 'b', value: 'Bad_Name' },
    ]);
    expect(combined.pattern).toBe(true);
    expect(combined.duplicate).toBe(true);
    expect(combined.rowErrors.a).toContain('1-64 lowercase letters');
    expect(combined.rowErrors.a).toContain('Duplicate route name');
    expect(combined.summary).toBe(
      'Duplicate route name. Each route name must be unique.',
    );

    const uuidAndPattern = validateRouteRows([
      { id: 'a', value: '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f' },
      { id: 'b', value: 'Bad_Name' },
    ]);
    expect(uuidAndPattern.summary).toMatch(/UUID/);

    const patternAndRequired = validateRouteRows([
      { id: 'a', value: '' },
      { id: 'b', value: 'Bad_Name' },
    ]);
    expect(patternAndRequired.summary).toMatch(/1-64 lowercase letters/);

    const tooMany = validateRouteRows(
      [
        { id: 'a', value: 'one' },
        { id: 'b', value: 'two' },
        { id: 'c', value: 'three' },
      ],
      2,
    );
    expect(tooMany.tooMany).toBe(true);
    expect(tooMany.summary).toBe('Maximum of 5 custom route names reached.');
    expect(tooMany.hasErrors).toBe(true);
  });

  test('Should compare normalized route lists for dirty tracking', () => {
    expect(routeListsEqual(['a', 'b'], ['a', 'b'])).toBe(true);
    expect(routeListsEqual(['a'], ['a', 'b'])).toBe(false);
    expect(routeListsEqual(['a', 'b'], ['b', 'a'])).toBe(false);
    expect(cleanBaselineNames([' My-Shop ', 'LANDING'])).toEqual([
      'my-shop',
      'landing',
    ]);
    expect(
      isRouteConfigDirty([{ id: 'a', value: ' My-Shop ' }], ['my-shop']),
    ).toBe(false);
    expect(isRouteConfigDirty([{ id: 'a', value: 'other' }], ['my-shop'])).toBe(
      true,
    );
    expect(isRouteConfigDirty([], ['my-shop'])).toBe(true);
  });

  test('Should build route paths and previews from saved routes or default URL origin', () => {
    expect(routePathFor(' my-shop ')).toBe('/p/my-shop/');
    expect(routePathFor('   ')).toBe('/p/');

    expect(
      buildRoutePreview('My-Shop', 'https://aether.treezh.com/p/session/', [
        {
          name: 'my-shop',
          url: 'https://aether.treezh.com/p/my-shop/',
          is_default: false,
        },
      ]),
    ).toEqual({
      path: '/p/my-shop/',
      absoluteUrl: 'https://aether.treezh.com/p/my-shop/',
    });

    expect(
      buildRoutePreview('landing', 'https://aether.treezh.com/p/session/', []),
    ).toEqual({
      path: '/p/landing/',
      absoluteUrl: 'https://aether.treezh.com/p/landing/',
    });

    expect(
      buildRoutePreview('landing', 'not a url', [
        {
          name: 'landing',
          url: 'saved-url',
          is_default: true,
        },
      ]),
    ).toEqual({ path: '/p/landing/', absoluteUrl: null });

    expect(buildRoutePreview('landing', 'ftp://example.com/base', [])).toEqual({
      path: '/p/landing/',
      absoluteUrl: null,
    });

    expect(buildRoutePreview('   ', 'https://x.test/', [])).toEqual({
      path: '/p/',
      absoluteUrl: null,
    });
  });
});
