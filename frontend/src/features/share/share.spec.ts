import {
  buildShareQrUrl,
  buildShareText,
  defaultShareUrl,
  findShareUrlByName,
  parseSiteShareKit,
  resolveShareSelection,
  SHARE_DOWNLOAD_URL_REVOKE_DELAY_MS,
  type SiteShareKit,
  sanitizeShareQrName,
  shareQrAltText,
  shareQrFilename,
  shareRouteOptionLabel,
  shortShareRouteName,
} from './share';

const SESSION_ID = '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f';

function publishedPayload(overrides: Record<string, unknown> = {}) {
  return {
    session_id: SESSION_ID,
    published: true,
    title: 'Petal & Pine',
    description: 'Hand-poured candles and seasonal gifts.',
    image_url: `https://aether.treezh.com/p/${SESSION_ID}/share-card.png`,
    favicon_url: `https://aether.treezh.com/p/${SESSION_ID}/favicon.svg`,
    published_at: '2026-12-20T12:00:00Z',
    urls: [
      {
        name: 'petal-pine',
        url: 'https://aether.treezh.com/p/petal-pine/',
        is_default: false,
      },
      {
        name: SESSION_ID,
        url: `https://aether.treezh.com/p/${SESSION_ID}/`,
        is_default: true,
      },
    ],
    ...overrides,
  };
}

describe('Site share kit parser', () => {
  test('parses a complete published share kit and preserves alias order plus default last', () => {
    const kit = parseSiteShareKit(publishedPayload());
    expect(kit).toEqual({
      session_id: SESSION_ID,
      published: true,
      title: 'Petal & Pine',
      description: 'Hand-poured candles and seasonal gifts.',
      image_url: `https://aether.treezh.com/p/${SESSION_ID}/share-card.png`,
      favicon_url: `https://aether.treezh.com/p/${SESSION_ID}/favicon.svg`,
      published_at: '2026-12-20T12:00:00Z',
      urls: [
        {
          name: 'petal-pine',
          url: 'https://aether.treezh.com/p/petal-pine/',
          is_default: false,
        },
        {
          name: SESSION_ID,
          url: `https://aether.treezh.com/p/${SESSION_ID}/`,
          is_default: true,
        },
      ],
    });
  });

  test('defensively reorders the default route last, trims legacy extra custom aliases and skips malformed entries', () => {
    const kit = parseSiteShareKit(
      publishedPayload({
        urls: [
          {
            name: SESSION_ID,
            url: `https://aether.treezh.com/p/${SESSION_ID}/`,
            is_default: true,
          },
          {
            name: 'second',
            url: 'https://aether.treezh.com/p/second/',
            is_default: false,
          },
          {
            name: 'first',
            url: 'https://aether.treezh.com/p/first/',
            is_default: 0,
          },
          'not-an-object',
          { name: 'missing-url', url: null, is_default: false },
          {
            name: '',
            url: 'https://aether.treezh.com/p/empty/',
            is_default: false,
          },
          {
            name: 'first',
            url: 'https://aether.treezh.com/p/duplicate/',
            is_default: false,
          },
          {
            name: 'unsafe',
            url: 'javascript:alert(1)',
            is_default: false,
          },
        ],
      }),
    );
    expect(kit?.urls.map((route) => route.name)).toEqual([
      'second',
      SESSION_ID,
    ]);
    expect(kit?.urls.map((route) => route.is_default)).toEqual([false, true]);
  });

  test('keeps only the first custom alias from legacy multi-alias share kits', () => {
    const kit = parseSiteShareKit(
      publishedPayload({
        urls: [
          {
            name: 'petal-pine',
            url: 'https://aether.treezh.com/p/petal-pine/',
            is_default: false,
          },
          {
            name: 'landing',
            url: 'https://aether.treezh.com/p/landing/',
            is_default: false,
          },
          {
            name: SESSION_ID,
            url: `https://aether.treezh.com/p/${SESSION_ID}/`,
            is_default: true,
          },
        ],
      }),
    );
    expect(kit?.urls.map((route) => route.name)).toEqual([
      'petal-pine',
      SESSION_ID,
    ]);
  });

  test('falls back for title and session id and rejects non-object payloads', () => {
    const fromFallback = parseSiteShareKit(
      { published: true, title: '   ' },
      { sessionId: SESSION_ID, fallbackTitle: 'Session title' },
    );
    expect(fromFallback?.session_id).toBe(SESSION_ID);
    expect(fromFallback?.title).toBe('Session title');

    const fromSessionId = parseSiteShareKit(
      { published: true, title: 42 },
      { sessionId: SESSION_ID },
    );
    expect(fromSessionId?.title).toBe(SESSION_ID);

    const explicitTitle = parseSiteShareKit(
      { session_id: SESSION_ID, published: true, title: '  Real title  ' },
      { fallbackTitle: 'Ignored fallback' },
    );
    expect(explicitTitle?.title).toBe('Real title');

    expect(parseSiteShareKit(null)).toBeNull();
    expect(parseSiteShareKit('text')).toBeNull();
    expect(parseSiteShareKit([])).toBeNull();
    expect(parseSiteShareKit({ published: true })).toBeNull();
    expect(
      parseSiteShareKit({ published: true }, { sessionId: '   ' }),
    ).toBeNull();
  });

  test('treats unpublished and non-boolean published payloads as offline with no aliases or metadata', () => {
    for (const published of [false, 'true', 1, null, undefined]) {
      const kit = parseSiteShareKit(
        publishedPayload({ published, urls: null }),
        { sessionId: SESSION_ID, fallbackTitle: 'Draft site' },
      );
      expect(kit).toEqual({
        session_id: SESSION_ID,
        published: false,
        title: 'Petal & Pine',
        description: null,
        image_url: null,
        favicon_url: null,
        published_at: null,
        urls: [],
      });
    }

    const noTitle = parseSiteShareKit(
      {
        session_id: SESSION_ID,
        published: false,
        title: '',
        urls: [
          {
            name: 'leaked',
            url: 'https://aether.treezh.com/p/leaked/',
            is_default: false,
          },
        ],
      },
      { fallbackTitle: 'Draft site' },
    );
    expect(noTitle?.title).toBe('Draft site');
    expect(noTitle?.urls).toEqual([]);
  });

  test('filters unsafe or relative image, favicon and url values to null/0 without crashing', () => {
    const unsafeValues = [
      'javascript:alert(1)',
      'data:image/png;base64,AAAA',
      'vbscript:msgbox(1)',
      '/p/session/share-card.png',
      '//evil.example/x.png',
      'not a url',
      'https://',
      '',
      '   ',
      null,
      123,
    ];
    for (const unsafe of unsafeValues) {
      const kit = parseSiteShareKit(
        publishedPayload({
          image_url: unsafe,
          favicon_url: unsafe,
          urls: [
            {
              name: 'alias',
              url: unsafe,
              is_default: false,
            },
          ],
        }),
      );
      expect(kit).not.toBeNull();
      expect(kit?.image_url).toBeNull();
      expect(kit?.favicon_url).toBeNull();
      expect(kit?.urls).toEqual([]);
    }

    const httpKit = parseSiteShareKit(
      publishedPayload({
        image_url: 'http://cdn.example/card.png',
        favicon_url: 'https://cdn.example/fav.ico',
      }),
    );
    expect(httpKit?.image_url).toBe('http://cdn.example/card.png');
    expect(httpKit?.favicon_url).toBe('https://cdn.example/fav.ico');
  });

  test('normalizes optional description and published_at safely', () => {
    expect(
      parseSiteShareKit(
        publishedPayload({ description: '   ', published_at: 'not-a-date' }),
      ),
    ).toMatchObject({ description: null, published_at: null });
    expect(
      parseSiteShareKit(
        publishedPayload({ description: 12, published_at: 99 }),
      ),
    ).toMatchObject({ description: null, published_at: null });
    expect(
      parseSiteShareKit(
        publishedPayload({
          description: '  Trimmed summary  ',
          published_at: '2026-12-20T12:00:00.000Z',
        }),
      ),
    ).toMatchObject({
      description: 'Trimmed summary',
      published_at: '2026-12-20T12:00:00.000Z',
    });
    expect(
      parseSiteShareKit(publishedPayload({ urls: 'not-an-array' })),
    ).toMatchObject({ urls: [] });
  });
});

describe('Share route selection helpers', () => {
  const custom = {
    name: 'petal-pine',
    url: 'https://aether.treezh.com/p/petal-pine/',
    is_default: false,
  };
  const customTwo = {
    name: 'shop',
    url: 'https://aether.treezh.com/p/shop/',
    is_default: false,
  };
  const defaultRoute = {
    name: SESSION_ID,
    url: `https://aether.treezh.com/p/${SESSION_ID}/`,
    is_default: true,
  };

  test('selects the default route by is_default, falling back to the last route', () => {
    expect(defaultShareUrl([])).toBeNull();
    expect(defaultShareUrl([custom, defaultRoute])).toBe(defaultRoute);
    expect(defaultShareUrl([custom, customTwo])).toBe(customTwo);
    expect(defaultShareUrl([defaultRoute, custom, customTwo])).toBe(
      defaultRoute,
    );
  });

  test('resolves a preferred route by trimmed name, otherwise falls back to default', () => {
    const urls = [custom, customTwo, defaultRoute];
    expect(findShareUrlByName(urls, 'shop')).toBe(customTwo);
    expect(findShareUrlByName(urls, '  shop  ')).toBe(customTwo);
    expect(findShareUrlByName(urls, 'missing')).toBeNull();
    expect(findShareUrlByName(urls, null)).toBeNull();
    expect(findShareUrlByName(urls, '')).toBeNull();
    expect(resolveShareSelection(urls, 'shop')).toBe(customTwo);
    expect(resolveShareSelection(urls, 'missing')).toBe(defaultRoute);
    expect(resolveShareSelection(urls, null)).toBe(defaultRoute);
    expect(resolveShareSelection([], 'shop')).toBeNull();
  });
});

describe('Share QR URL and download helpers', () => {
  test('builds the QR URL with encoded session id and route, format and size defaulting to png/512', () => {
    expect(buildShareQrUrl('/api/', 's/1')).toBe(
      '/api/sessions/s%2F1/share/qr?format=png&size=512',
    );
    expect(
      buildShareQrUrl('https://aether.treezh.com/api', SESSION_ID, {
        route: '  petal-pine  ',
        format: 'png',
        size: 512,
      }),
    ).toBe(
      `https://aether.treezh.com/api/sessions/${SESSION_ID}/share/qr?route=petal-pine&format=png&size=512`,
    );
    expect(
      buildShareQrUrl('/api', SESSION_ID, {
        route: 'bad/name & more',
        format: 'svg',
        size: 1024,
      }),
    ).toBe(
      `/api/sessions/${SESSION_ID}/share/qr?route=bad%2Fname+%26+more&format=svg&size=1024`,
    );
    expect(buildShareQrUrl('/api', SESSION_ID, { route: '' })).toBe(
      `/api/sessions/${SESSION_ID}/share/qr?format=png&size=512`,
    );
    expect(buildShareQrUrl('/api', SESSION_ID, { route: '   ' })).toBe(
      `/api/sessions/${SESSION_ID}/share/qr?format=png&size=512`,
    );
  });

  test('builds safe deterministic QR download filenames', () => {
    expect(shareQrFilename('petal-pine', SESSION_ID, 'png')).toBe(
      'qr-petal-pine.png',
    );
    expect(shareQrFilename(SESSION_ID, SESSION_ID, 'svg')).toBe(
      `qr-${SESSION_ID}.svg`,
    );
    expect(shareQrFilename('', SESSION_ID, 'png')).toBe(`qr-${SESSION_ID}.png`);
    expect(shareQrFilename('../../etc/passwd', SESSION_ID, 'png')).toBe(
      'qr-etc-passwd.png',
    );
    expect(shareQrFilename('..', SESSION_ID, 'png')).toBe('qr-site.png');
    expect(shareQrFilename('   ', '', 'png')).toBe('qr-site.png');
    expect(shareQrFilename('a'.repeat(120), SESSION_ID, 'png')).toHaveLength(
      'qr-'.length + 80 + '.png'.length,
    );
    expect(sanitizeShareQrName('///', '')).toBe('site');
    expect(sanitizeShareQrName('  My_shop-1 ', SESSION_ID)).toBe('My_shop-1');
  });

  test('builds share text and QR alt text from title and selected route', () => {
    const custom = {
      name: 'petal-pine',
      url: 'https://aether.treezh.com/p/petal-pine/',
      is_default: false,
    };
    const defaultRoute = {
      name: SESSION_ID,
      url: `https://aether.treezh.com/p/${SESSION_ID}/`,
      is_default: true,
    };
    expect(buildShareText('Petal & Pine', custom.url)).toBe(
      `Petal & Pine\n${custom.url}`,
    );
    expect(shareQrAltText(custom)).toBe(
      `QR code for route petal-pine (${custom.url})`,
    );
    expect(shareQrAltText(defaultRoute)).toBe(
      `QR code for default route ${SESSION_ID} (${defaultRoute.url})`,
    );
  });

  test('builds concise route select labels while keeping real route names for values', () => {
    const custom = {
      name: 'petal-pine',
      url: 'https://aether.treezh.com/p/petal-pine/',
      is_default: false,
    };
    const defaultRoute = {
      name: SESSION_ID,
      url: `https://aether.treezh.com/p/${SESSION_ID}/`,
      is_default: true,
    };
    expect(shareRouteOptionLabel(defaultRoute)).toBe(
      'Default route (8d0c9f0e…)',
    );
    expect(shareRouteOptionLabel(custom)).toBe('petal-pine (custom alias)');
    expect(shareRouteOptionLabel({ name: '  ', is_default: false })).toBe(
      'Custom alias',
    );
    expect(shareRouteOptionLabel({ name: 'short-id', is_default: true })).toBe(
      'Default route (short-id)',
    );
    expect(shareRouteOptionLabel({ name: '', is_default: true })).toBe(
      'Default route',
    );
    expect(defaultRoute.name).toBe(SESSION_ID);
    expect(custom.name).toBe('petal-pine');
    expect(shortShareRouteName(SESSION_ID)).toBe('8d0c9f0e…');
    expect(shortShareRouteName('  short-id  ')).toBe('short-id');
    expect(shortShareRouteName('')).toBe('');
    expect(shortShareRouteName('abcdefgh', 4)).toBe('abcd…');
    expect(shortShareRouteName('abcdefgh', 0)).toBe('a…');
    expect(SHARE_DOWNLOAD_URL_REVOKE_DELAY_MS).toBeGreaterThanOrEqual(500);
    expect(SHARE_DOWNLOAD_URL_REVOKE_DELAY_MS).toBeLessThanOrEqual(1000);
  });

  test('keeps the printed published share kit type stable for callers', () => {
    const kit: SiteShareKit | null = parseSiteShareKit(publishedPayload());
    expect(kit?.published).toBe(true);
  });
});
