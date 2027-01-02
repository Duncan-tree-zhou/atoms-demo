import {
  makeMessage,
  makeSession,
  makeSessionRouteConfig,
  publishedUrl,
  SESSION_ID,
} from '@/test/fixtures';
import { chatReducer, createInitialChatState } from './chat-state';
import {
  buildSafePreviewIframeSrc,
  hasUnpublishedSiteChanges,
  parsePublishedSiteUrl,
  resolveCanonicalPublishedUrl,
} from './published-url';

describe('Published URL normalization and custom short slug priority', () => {
  test('Should parse valid relative and absolute /p/<slug>/ URLs and reject unsafe inputs', () => {
    expect(parsePublishedSiteUrl('/p/spain-guide')).toEqual({
      origin: null,
      path: '/p/spain-guide/',
      slug: 'spain-guide',
      canonicalUrl: '/p/spain-guide/',
    });
    expect(
      parsePublishedSiteUrl('/p/Spain-Guide/', 'https://aether.treezh.com/'),
    ).toEqual({
      origin: null,
      path: '/p/spain-guide/',
      slug: 'spain-guide',
      canonicalUrl: 'https://aether.treezh.com/p/spain-guide/',
    });
    expect(
      parsePublishedSiteUrl(`https://atoms.treezh.com/p/${SESSION_ID}/`),
    ).toEqual({
      origin: 'https://atoms.treezh.com',
      path: `/p/${SESSION_ID}/`,
      slug: SESSION_ID,
      canonicalUrl: `https://atoms.treezh.com/p/${SESSION_ID}/`,
    });

    // Reject dangerous / non-published URLs
    expect(parsePublishedSiteUrl(null)).toBeNull();
    expect(parsePublishedSiteUrl('')).toBeNull();
    expect(parsePublishedSiteUrl('javascript:alert(1)')).toBeNull();
    expect(parsePublishedSiteUrl('data:text/html,<h1>hi</h1>')).toBeNull();
    expect(parsePublishedSiteUrl('//evil.example/p/spain-guide/')).toBeNull();
    expect(parsePublishedSiteUrl('/p/../api/sessions')).toBeNull();
    expect(parsePublishedSiteUrl('/p/spain-guide/extra')).toBeNull();
    expect(parsePublishedSiteUrl('/p/spain-guide/?x=1')).toBeNull();
    expect(parsePublishedSiteUrl('/api/sessions')).toBeNull();
    expect(parsePublishedSiteUrl('https://evil.example/not-p/foo/')).toBeNull();
    expect(
      parsePublishedSiteUrl(
        'https://user:pass@atoms.treezh.com/p/spain-guide/',
      ),
    ).toBeNull();
  });

  test('Should prioritize custom short slug over default UUID route across all input sources', () => {
    const defaultUrl = publishedUrl(SESSION_ID);

    // 1. From SessionRouteConfig routes
    const withRouteConfig = resolveCanonicalPublishedUrl({
      publishedUrl: defaultUrl,
      sessionId: SESSION_ID,
      routeConfig: makeSessionRouteConfig({
        session_id: SESSION_ID,
        route_names: ['spain-guide'],
      }),
    });
    expect(withRouteConfig).toEqual({
      canonicalUrl: 'https://atoms.treezh.com/p/spain-guide/',
      previewPath: '/p/spain-guide/',
      isCustomRoute: true,
      routeName: 'spain-guide',
    });

    // 2. From customRouteName override (normalizing uppercase/whitespace)
    const withCustomName = resolveCanonicalPublishedUrl({
      publishedUrl: defaultUrl,
      sessionId: SESSION_ID,
      customRouteName: '  My-Cafe  ',
    });
    expect(withCustomName).toEqual({
      canonicalUrl: 'https://atoms.treezh.com/p/my-cafe/',
      previewPath: '/p/my-cafe/',
      isCustomRoute: true,
      routeName: 'my-cafe',
    });

    // 3. From publishedCustomUrl override
    const withCustomUrl = resolveCanonicalPublishedUrl({
      publishedUrl: defaultUrl,
      publishedCustomUrl: '/p/travel-2027/',
    });
    expect(withCustomUrl).toEqual({
      canonicalUrl: 'https://atoms.treezh.com/p/travel-2027/',
      previewPath: '/p/travel-2027/',
      isCustomRoute: true,
      routeName: 'travel-2027',
    });

    // 4. Fallback to default UUID URL when no custom route exists
    const withoutCustom = resolveCanonicalPublishedUrl({
      publishedUrl: defaultUrl,
      sessionId: SESSION_ID,
      routeConfig: makeSessionRouteConfig({
        session_id: SESSION_ID,
        route_names: [],
      }),
    });
    expect(withoutCustom).toEqual({
      canonicalUrl: defaultUrl,
      previewPath: `/p/${SESSION_ID}/`,
      isCustomRoute: false,
      routeName: SESSION_ID,
    });

    // 5. Ignores invalid custom slug and falls back cleanly
    const withInvalidCustom = resolveCanonicalPublishedUrl({
      publishedUrl: defaultUrl,
      customRouteName: 'javascript:alert(1)',
      publishedCustomUrl: 'javascript:alert(1)',
    });
    expect(withInvalidCustom).toEqual({
      canonicalUrl: defaultUrl,
      previewPath: `/p/${SESSION_ID}/`,
      isCustomRoute: false,
      routeName: SESSION_ID,
    });

    // 6. Unpublished or unsafe publishedUrl returns null
    expect(
      resolveCanonicalPublishedUrl({
        publishedUrl: null,
        customRouteName: 'spain-guide',
      }),
    ).toBeNull();
    expect(
      resolveCanonicalPublishedUrl({
        publishedUrl: 'javascript:alert(1)',
        customRouteName: 'spain-guide',
      }),
    ).toBeNull();
  });

  test('Should build strictly same-origin iframe src with cache-busting nonce and block unsafe/cross-origin URLs', () => {
    expect(
      buildSafePreviewIframeSrc(
        '/p/spain-guide/',
        1,
        'https://aether.treezh.com',
      ),
    ).toBe('/p/spain-guide/?_preview=1');
    expect(
      buildSafePreviewIframeSrc(
        '/p/spain-guide',
        4,
        'https://aether.treezh.com',
      ),
    ).toBe('/p/spain-guide/?_preview=4');
    expect(
      buildSafePreviewIframeSrc(
        'https://aether.treezh.com/p/spain-guide/',
        2,
        'https://aether.treezh.com',
      ),
    ).toBe('/p/spain-guide/?_preview=2');
    // Non-positive or NaN nonce normalizes safely to 1
    expect(
      buildSafePreviewIframeSrc(
        '/p/spain-guide/',
        0,
        'https://aether.treezh.com',
      ),
    ).toBe('/p/spain-guide/?_preview=1');
    expect(
      buildSafePreviewIframeSrc(
        '/p/spain-guide/',
        Number.NaN,
        'https://aether.treezh.com',
      ),
    ).toBe('/p/spain-guide/?_preview=1');

    // Cross-origin blocked!
    expect(
      buildSafePreviewIframeSrc(
        'https://evil.example/p/spain-guide/',
        1,
        'https://aether.treezh.com',
      ),
    ).toBeNull();
    // Unsafe schemes and paths blocked!
    expect(
      buildSafePreviewIframeSrc(
        'javascript:alert(1)',
        1,
        'https://aether.treezh.com',
      ),
    ).toBeNull();
    expect(
      buildSafePreviewIframeSrc(
        'data:text/html,<script>alert(1)</script>',
        1,
        'https://aether.treezh.com',
      ),
    ).toBeNull();
    expect(
      buildSafePreviewIframeSrc(
        '//evil.example/p/spain-guide/',
        1,
        'https://aether.treezh.com',
      ),
    ).toBeNull();
    expect(
      buildSafePreviewIframeSrc(
        '/p/../api/sessions',
        1,
        'https://aether.treezh.com',
      ),
    ).toBeNull();
    expect(
      buildSafePreviewIframeSrc(
        '/api/sessions',
        1,
        'https://aether.treezh.com',
      ),
    ).toBeNull();
  });
});

describe('hasUnpublishedSiteChanges & chatReducer preview state tracking', () => {
  test('Should detect unpublished edits strictly after published_at and ignore unpublished, deleting, or planning turns', () => {
    const publishedSession = makeSession({
      published_url: publishedUrl(SESSION_ID),
      published_at: '2026-12-20T12:00:00Z',
    });

    // Unpublished session -> false
    expect(
      hasUnpublishedSiteChanges({
        session: makeSession({ published_url: null, published_at: null }),
        messages: [
          makeMessage('a1', 'assistant', 'Built it', '2026-12-20T12:05:00Z'),
        ],
      }),
    ).toBe(false);

    // Deleting session -> false
    expect(
      hasUnpublishedSiteChanges({
        session: { ...publishedSession, status: 'deleting' },
        messages: [
          makeMessage('a1', 'assistant', 'Updated it', '2026-12-20T12:05:00Z'),
        ],
      }),
    ).toBe(false);

    // Assistant message older than or equal to published_at -> false
    expect(
      hasUnpublishedSiteChanges({
        session: publishedSession,
        messages: [
          makeMessage('a1', 'assistant', 'Built it', '2026-12-20T11:59:59Z'),
          makeMessage('a2', 'assistant', 'Built it', '2026-12-20T12:00:00Z'),
        ],
      }),
    ).toBe(false);

    // User message newer than published_at without assistant reply -> false
    expect(
      hasUnpublishedSiteChanges({
        session: publishedSession,
        messages: [
          makeMessage('u1', 'user', 'Change colors', '2026-12-20T12:05:00Z'),
        ],
      }),
    ).toBe(false);

    // Assistant message strictly newer than published_at -> true
    expect(
      hasUnpublishedSiteChanges({
        session: publishedSession,
        messages: [
          makeMessage(
            'a1',
            'assistant',
            'Updated hero',
            '2026-12-20T12:00:01Z',
          ),
        ],
      }),
    ).toBe(true);

    // Planning-turn assistant message does not mark unpublished code changes
    expect(
      hasUnpublishedSiteChanges({
        session: publishedSession,
        messages: [
          makeMessage(
            'a-plan',
            'assistant',
            'Proposed a plan',
            '2026-12-20T12:05:00Z',
            'turn-plan',
          ),
        ],
        turnMeta: {
          'turn-plan': {
            kind: 'planning',
            status: 'completed',
            plan: null,
            planEpoch: 1,
            progressEpoch: 1,
            activityEpoch: 1,
            snapshotEpoch: 0,
            metaEpoch: 1,
          },
        },
      }),
    ).toBe(false);

    // Live completedTurnAfterPublish flag -> true
    expect(
      hasUnpublishedSiteChanges({
        session: publishedSession,
        messages: [],
        completedTurnAfterPublish: true,
      }),
    ).toBe(true);
  });

  test('Should track publishSeq and completedTurnAfterPublish cleanly in chatReducer', () => {
    const publishedSession = makeSession({
      published_url: publishedUrl(SESSION_ID),
      published_at: '2026-12-20T12:00:00Z',
    });

    let state = chatReducer(createInitialChatState(), {
      type: 'load_succeeded',
      session: publishedSession,
      messages: [
        makeMessage('a1', 'assistant', 'Initial site', '2026-12-20T11:50:00Z'),
      ],
    });
    expect(state.publishSeq).toBe(0);
    expect(state.completedTurnAfterPublish).toBe(false);

    // Cancelled / error / planning turns do not mark unpublished changes
    state = chatReducer(state, {
      type: 'server_frame',
      frame: {
        type: 'turn_finished',
        turn_id: 't-plan',
        finish_reason: 'completed',
        turn_kind: 'planning',
      },
    });
    expect(state.completedTurnAfterPublish).toBe(false);

    state = chatReducer(state, {
      type: 'server_frame',
      frame: {
        type: 'turn_finished',
        turn_id: 't-cancel',
        finish_reason: 'cancelled',
        turn_kind: 'execution',
      },
    });
    expect(state.completedTurnAfterPublish).toBe(false);

    // Completed execution turn marks unpublished changes
    state = chatReducer(state, {
      type: 'server_frame',
      frame: {
        type: 'turn_finished',
        turn_id: 't-exec',
        finish_reason: 'completed',
        turn_kind: 'execution',
      },
    });
    expect(state.completedTurnAfterPublish).toBe(true);

    // Published WS frame increments publishSeq and clears completedTurnAfterPublish
    state = chatReducer(state, {
      type: 'server_frame',
      frame: {
        type: 'published',
        session_id: SESSION_ID,
        published_url: publishedUrl(SESSION_ID),
        published_at: '2026-12-20T12:10:00Z',
      },
    });
    expect(state.publishSeq).toBe(1);
    expect(state.completedTurnAfterPublish).toBe(false);

    // Subsequent session snapshot with same published_at does not double-increment publishSeq
    state = chatReducer(state, {
      type: 'server_frame',
      frame: {
        type: 'session',
        session: {
          ...publishedSession,
          published_at: '2026-12-20T12:10:00Z',
          updated_at: '2026-12-20T12:10:01Z',
        },
      },
    });
    expect(state.publishSeq).toBe(1);

    // Session snapshot with newer published_at increments publishSeq
    state = chatReducer(state, {
      type: 'server_frame',
      frame: {
        type: 'session',
        session: {
          ...publishedSession,
          published_at: '2026-12-20T12:15:00Z',
          updated_at: '2026-12-20T12:15:00Z',
        },
      },
    });
    expect(state.publishSeq).toBe(2);
  });
});
