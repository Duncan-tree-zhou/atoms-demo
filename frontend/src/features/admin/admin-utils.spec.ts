import {
  formatExactTokenCount,
  formatLastUsed,
  formatNumber,
  formatTokenCount,
  formatUpdatedTime,
  isSessionTokenLimitReached,
  MISSING_COUNT_LABEL,
  NEVER_USED_LABEL,
  providerLabel,
  safeHttpUrl,
  shortSessionId,
} from './admin-utils';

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

    // No larger suffix (T) is invented; large values remain compact in B up to
    // the documented display bound (1e15 tokens -> 1000000B).
    expect(formatTokenCount(1_000_000_000_000)).toBe('1000B');
    expect(formatTokenCount(1_000_000_000_000_000)).toBe('1000000B');
    expect(formatTokenCount(999_950_000_000)).toBe('1000B');
  });

  test('Should clamp huge finite token counts without scientific notation while preserving exact values', () => {
    // Boundary around the 1e15 display limit: at/below stays in B, above
    // saturates to 1000000B+.
    expect(formatTokenCount(999_999_999_999_999)).toBe('1000000B');
    expect(formatTokenCount(1_000_000_000_000_000)).toBe('1000000B');
    expect(formatTokenCount(1_000_000_000_000_001)).toBe('1000000B+');
    expect(formatTokenCount(1_000_000_000_100_000)).toBe('1000000B+');
    expect(formatTokenCount(-999_999_999_999_999)).toBe('-1000000B');
    expect(formatTokenCount(-1_000_000_000_000_000)).toBe('-1000000B');
    expect(formatTokenCount(-1_000_000_000_000_001)).toBe('-1000000B+');

    for (const huge of [1e21, 1e24, 1e30, Number.MAX_VALUE]) {
      const compact = formatTokenCount(huge);
      expect(compact, String(huge)).toBe('1000000B+');
      expect(compact, String(huge)).not.toMatch(/[eE][+-]?/);
      expect(formatTokenCount(-huge), `-${String(huge)}`).toBe('-1000000B+');
    }

    // Exact grouped integers stay complete for huge finite values and never
    // fall back to scientific notation/Infinity/NaN.
    expect(formatExactTokenCount(1e21)).toBe('1,000,000,000,000,000,000,000');
    expect(formatExactTokenCount(1e24)).toBe(
      '1,000,000,000,000,000,000,000,000',
    );
    expect(formatExactTokenCount(1e30)).toBe(
      '1,000,000,000,000,000,000,000,000,000,000',
    );
    expect(formatExactTokenCount(-1e21)).toBe('-1,000,000,000,000,000,000,000');
    expect(formatExactTokenCount(-1e30)).toBe(
      '-1,000,000,000,000,000,000,000,000,000,000',
    );

    const maxExact = formatExactTokenCount(Number.MAX_VALUE);
    expect(maxExact).toBe(
      new Intl.NumberFormat('en-US').format(Number.MAX_VALUE),
    );
    expect(maxExact).toMatch(/^\d{1,3}(,\d{3})*$/);
    expect(maxExact.startsWith('179,769,313,486,231,570,')).toBe(true);
    expect(maxExact).toHaveLength(411);
    expect(maxExact).not.toMatch(/[eE][+-]?|Infinity|NaN/);
    expect(formatExactTokenCount(-Number.MAX_VALUE)).toBe(`-${maxExact}`);

    for (const huge of [1e21, 1e24, 1e30, Number.MAX_VALUE]) {
      expect(formatExactTokenCount(huge), String(huge)).not.toMatch(
        /[eE][+-]?|Infinity|NaN/,
      );
      expect(formatExactTokenCount(huge), String(huge)).toMatch(
        /^\d{1,3}(,\d{3})*$/,
      );
    }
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

describe('Admin fixed token limit helper', () => {
  test('Should treat totals greater than or equal to the server limit as reached', () => {
    expect(isSessionTokenLimitReached(100_000_000, 100_000_000)).toBe(true);
    expect(isSessionTokenLimitReached(100_000_001, 100_000_000)).toBe(true);
    expect(isSessionTokenLimitReached(160_000_000, 100_000_000)).toBe(true);
    expect(isSessionTokenLimitReached(99_999_999, 100_000_000)).toBe(false);
    expect(isSessionTokenLimitReached(0, 100_000_000)).toBe(false);
    expect(isSessionTokenLimitReached(100, 100)).toBe(true);
    expect(isSessionTokenLimitReached(99, 100)).toBe(false);
  });

  test('Should not report reached when the limit or total is missing or non-finite', () => {
    expect(isSessionTokenLimitReached(100_000_000, undefined)).toBe(false);
    expect(isSessionTokenLimitReached(100_000_000, null)).toBe(false);
    expect(isSessionTokenLimitReached(null, 100_000_000)).toBe(false);
    expect(isSessionTokenLimitReached(undefined, 100_000_000)).toBe(false);
    expect(isSessionTokenLimitReached(Number.NaN, 100_000_000)).toBe(false);
    expect(
      isSessionTokenLimitReached(Number.POSITIVE_INFINITY, 100_000_000),
    ).toBe(false);
    expect(isSessionTokenLimitReached(100_000_000, Number.NaN)).toBe(false);
    expect(
      isSessionTokenLimitReached(100_000_000, Number.POSITIVE_INFINITY),
    ).toBe(false);
  });
});
