import type {
  SessionRoute,
  SessionRouteConfig,
} from '@/features/console/admin-types';
import {
  asciiLowercase,
  buildRoutePreview,
  cleanBaselineNames,
  isRouteConfigDirty,
  LEGACY_ROUTE_NAMES_NOTICE,
  limitRouteConfig,
  limitRouteNames,
  MAX_CUSTOM_ROUTE_NAMES,
  MAX_CUSTOM_ROUTE_NAMES_MESSAGE,
  maxRouteNamesMessage,
  normalizeRouteName,
  orderedRouteNames,
  routeListsEqual,
  routePathFor,
  validateRouteRows,
} from './route-config';

describe('Route config validation and previews', () => {
  test('Should centralize the one-custom-route-name maximum in one constant', () => {
    expect(MAX_CUSTOM_ROUTE_NAMES).toBe(1);
    expect(MAX_CUSTOM_ROUTE_NAMES_MESSAGE).toBe(
      'Maximum of 1 custom route name reached.',
    );
    expect(maxRouteNamesMessage()).toBe(
      'Maximum of 1 custom route name reached.',
    );
    expect(maxRouteNamesMessage(3)).toBe(
      'Maximum of 3 custom route names reached.',
    );
    expect(LEGACY_ROUTE_NAMES_NOTICE).toMatch(
      /Only 1 custom route name is supported/,
    );
  });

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

  test('Should accept zero or one custom route name and preserve normalized order', () => {
    const result = validateRouteRows([{ id: 'a', value: ' My-Shop ' }]);
    expect(result.hasErrors).toBe(false);
    expect(result.duplicate).toBe(false);
    expect(result.uuid).toBe(false);
    expect(result.pattern).toBe(false);
    expect(result.required).toBe(false);
    expect(result.tooMany).toBe(false);
    expect(result.summary).toBeNull();
    expect(result.rowErrors).toEqual({});
    expect(result.normalizedNames).toEqual(['my-shop']);
    expect(validateRouteRows([])).toMatchObject({
      hasErrors: false,
      normalizedNames: [],
      summary: null,
    });
    const ordered = validateRouteRows(
      [
        { id: 'a', value: ' My-Shop ' },
        { id: 'b', value: 'landing' },
        { id: 'c', value: 'a' },
      ],
      3,
    );
    expect(ordered.hasErrors).toBe(false);
    expect(ordered.normalizedNames).toEqual(['my-shop', 'landing', 'a']);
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
    const result = validateRouteRows(
      [
        { id: 'a', value: 'My-Shop' },
        { id: 'b', value: ' my-shop ' },
        { id: 'c', value: 'landing' },
      ],
      3,
    );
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
    const combined = validateRouteRows(
      [
        { id: 'a', value: 'Bad_Name' },
        { id: 'b', value: 'Bad_Name' },
      ],
      2,
    );
    expect(combined.pattern).toBe(true);
    expect(combined.duplicate).toBe(true);
    expect(combined.rowErrors.a).toContain('1-64 lowercase letters');
    expect(combined.rowErrors.a).toContain('Duplicate route name');
    expect(combined.summary).toBe(
      'Duplicate route name. Each route name must be unique.',
    );

    const uuidAndPattern = validateRouteRows(
      [
        { id: 'a', value: '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f' },
        { id: 'b', value: 'Bad_Name' },
      ],
      2,
    );
    expect(uuidAndPattern.summary).toMatch(/UUID/);

    const patternAndRequired = validateRouteRows(
      [
        { id: 'a', value: '' },
        { id: 'b', value: 'Bad_Name' },
      ],
      2,
    );
    expect(patternAndRequired.summary).toMatch(/1-64 lowercase letters/);
  });

  test('Should reject more than one custom route row and prioritize the max summary', () => {
    const tooMany = validateRouteRows([
      { id: 'a', value: 'one' },
      { id: 'b', value: 'two' },
    ]);
    expect(tooMany.tooMany).toBe(true);
    expect(tooMany.hasErrors).toBe(true);
    expect(tooMany.summary).toBe('Maximum of 1 custom route name reached.');

    const tooManyWithPattern = validateRouteRows([
      { id: 'a', value: 'one' },
      { id: 'b', value: 'Bad_Name' },
    ]);
    expect(tooManyWithPattern.tooMany).toBe(true);
    expect(tooManyWithPattern.pattern).toBe(true);
    expect(tooManyWithPattern.summary).toBe(
      'Maximum of 1 custom route name reached.',
    );

    const explicitMax = validateRouteRows(
      [
        { id: 'a', value: 'one' },
        { id: 'b', value: 'two' },
        { id: 'c', value: 'three' },
      ],
      2,
    );
    expect(explicitMax.tooMany).toBe(true);
    expect(explicitMax.summary).toBe(
      'Maximum of 2 custom route names reached.',
    );
  });

  test('Should trim legacy route_names deterministically to the configured maximum', () => {
    expect(limitRouteNames([])).toEqual({
      names: [],
      truncated: false,
      droppedCount: 0,
    });
    expect(limitRouteNames([' My-Shop '])).toEqual({
      names: ['my-shop'],
      truncated: false,
      droppedCount: 0,
    });
    expect(limitRouteNames(['my-shop', 'landing'])).toEqual({
      names: ['my-shop'],
      truncated: true,
      droppedCount: 1,
    });
    expect(limitRouteNames(['a', 'b', 'c'], 2)).toEqual({
      names: ['a', 'b'],
      truncated: true,
      droppedCount: 1,
    });
  });

  test('Should trim legacy route configs to the first custom alias and default route', () => {
    const myShopRoute: SessionRoute = {
      name: 'my-shop',
      url: 'https://atoms.treezh.com/p/my-shop/',
      is_default: false,
    };
    const landingRoute: SessionRoute = {
      name: 'landing',
      url: 'https://atoms.treezh.com/p/landing/',
      is_default: false,
    };
    const defaultRoute: SessionRoute = {
      name: 's1',
      url: 'https://atoms.treezh.com/p/s1/',
      is_default: true,
    };
    const legacyConfig: SessionRouteConfig = {
      session_id: 's1',
      route_names: ['my-shop', 'landing'],
      default_route_name: 's1',
      default_url: 'https://atoms.treezh.com/p/s1/',
      routes: [myShopRoute, landingRoute, defaultRoute],
    };
    const limited = limitRouteConfig(legacyConfig);
    expect(limited.legacyTruncated).toBe(true);
    expect(limited.droppedRouteNames).toBe(1);
    expect(limited.config.route_names).toEqual(['my-shop']);
    expect(limited.config.routes.map((route) => route.name)).toEqual([
      'my-shop',
      's1',
    ]);
    expect(limited.config.routes[1]?.is_default).toBe(true);

    const singleConfig: SessionRouteConfig = {
      ...legacyConfig,
      route_names: ['my-shop'],
      routes: [myShopRoute, defaultRoute],
    };
    const singleLimited = limitRouteConfig(singleConfig);
    expect(singleLimited.legacyTruncated).toBe(false);
    expect(singleLimited.droppedRouteNames).toBe(0);
    expect(singleLimited.config.route_names).toEqual(['my-shop']);
    expect(singleLimited.config.routes.map((route) => route.name)).toEqual([
      'my-shop',
      's1',
    ]);

    const extraSavedRoute = limitRouteConfig({
      ...legacyConfig,
      route_names: ['my-shop'],
    });
    expect(extraSavedRoute.legacyTruncated).toBe(true);
    expect(extraSavedRoute.config.routes.map((route) => route.name)).toEqual([
      'my-shop',
      's1',
    ]);

    const unmatchedName = limitRouteConfig({
      ...legacyConfig,
      route_names: ['renamed-shop'],
    });
    expect(unmatchedName.legacyTruncated).toBe(true);
    expect(unmatchedName.config.routes.map((route) => route.name)).toEqual([
      's1',
    ]);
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
