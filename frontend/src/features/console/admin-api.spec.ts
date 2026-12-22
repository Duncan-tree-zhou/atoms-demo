import {
  bumpAuthEpoch,
  currentAuthEpoch,
  setUnauthorizedHandler,
} from '@/features/auth/auth-session';
import {
  type ProviderUsage,
  parseSessionRouteConfig,
  parseUsageSessionsResponse,
  type SessionRouteConfig,
  type SessionUsage,
  type UsageSessionsResponse,
} from './admin-types';
import { createConsoleApi } from './api';

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

function setupFetch(
  handler: (url: string, init?: RequestInit) => Response | Promise<Response>,
) {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fetchImpl: typeof fetch = async (input, init) => {
    const url =
      typeof input === 'string'
        ? input
        : input instanceof URL
          ? input.toString()
          : input.url;
    calls.push({ url, init });
    return handler(url, init);
  };
  return { api: createConsoleApi('/api', fetchImpl), calls };
}

const deepseekUsage: ProviderUsage = {
  provider: 'deepseek',
  input_tokens: 1000,
  output_tokens: 250,
  cached_input_tokens: 400,
  total_tokens: 1250,
  request_count: 3,
  last_used_at: '2026-12-20T08:00:00Z',
};

const usageRow: SessionUsage = {
  session_id: '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f',
  input_tokens: 1000,
  output_tokens: 250,
  cached_input_tokens: 400,
  total_tokens: 1250,
  request_count: 3,
  last_used_at: '2026-12-20T08:00:00Z',
  by_provider: [deepseekUsage],
};

const usagePayload: UsageSessionsResponse = {
  providers: ['deepseek'],
  sessions: [usageRow],
  session_token_limit: 100_000_000,
};

const configPayload: SessionRouteConfig = {
  session_id: '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f',
  route_names: ['my-shop'],
  default_route_name: '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f',
  default_url:
    'https://aether.treezh.com/p/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/',
  routes: [
    {
      name: 'my-shop',
      url: 'https://aether.treezh.com/p/my-shop/',
      is_default: false,
    },
    {
      name: '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f',
      url: 'https://aether.treezh.com/p/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/',
      is_default: true,
    },
  ],
};

describe('Admin REST client methods', () => {
  test('Should fetch usage sessions with no-store caching, credentials and an abort signal', async () => {
    const controller = new AbortController();
    const { api, calls } = setupFetch(() => jsonResponse(usagePayload));
    await expect(api.getUsageSessions(controller.signal)).resolves.toEqual(
      usagePayload,
    );
    expect(calls[0]?.url).toBe('/api/usage/sessions');
    expect(calls[0]?.init?.method).toBeUndefined();
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.signal).toBe(controller.signal);
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
    });
  });

  test('Should fetch a session route config from the encoded config URL', async () => {
    const controller = new AbortController();
    const { api, calls } = setupFetch(() => jsonResponse(configPayload));
    await expect(
      api.getSessionConfig('s/1', controller.signal),
    ).resolves.toEqual(configPayload);
    expect(calls[0]?.url).toBe('/api/sessions/s%2F1/config');
    expect(calls[0]?.init?.method).toBeUndefined();
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.signal).toBe(controller.signal);
  });

  test('Should PUT the full route_names list as JSON and return the parsed config', async () => {
    const controller = new AbortController();
    const { api, calls } = setupFetch(() => jsonResponse(configPayload));
    await expect(
      api.updateSessionConfig('s/1', ['my-shop'], controller.signal),
    ).resolves.toEqual(configPayload);
    expect(calls[0]?.url).toBe('/api/sessions/s%2F1/config');
    expect(calls[0]?.init?.method).toBe('PUT');
    expect(calls[0]?.init?.body).toBe(
      JSON.stringify({ route_names: ['my-shop'] }),
    );
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.signal).toBe(controller.signal);
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
      'Content-Type': 'application/json',
    });
  });

  test('Should reject malformed usage and route config payloads as internal errors', async () => {
    for (const payload of [
      { providers: ['deepseek'], sessions: [{ session_id: 'x' }] },
      { providers: 'deepseek', sessions: [] },
    ]) {
      const { api } = setupFetch(() => jsonResponse(payload));
      await expect(api.getUsageSessions()).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code: 'internal_error',
      });
    }
    for (const payload of [
      { ...configPayload, default_url: '' },
      { ...configPayload, routes: [{ name: 'x', url: 'u', is_default: 'no' }] },
    ]) {
      const { api } = setupFetch(() => jsonResponse(payload));
      await expect(api.getSessionConfig('s1')).rejects.toMatchObject({
        code: 'internal_error',
      });
      await expect(
        api.updateSessionConfig('s1', ['my-shop']),
      ).rejects.toMatchObject({ code: 'internal_error' });
    }
  });

  test('Should map admin error envelopes with status, code and server message', async () => {
    const cases = [
      [400, 'invalid_request', 'Invalid route name.'],
      [404, 'session_not_found', 'Session not found.'],
      [409, 'route_name_conflict', 'Route name is already in use.'],
      [409, 'session_deleting', 'Session is in deletion.'],
      [500, 'internal_error', 'Internal server error.'],
    ] as const;
    for (const [status, code, message] of cases) {
      const { api } = setupFetch(() =>
        jsonResponse({ error: { code, message } }, status),
      );
      await expect(
        api.updateSessionConfig('s1', ['my-shop']),
      ).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code,
        status,
        serverMessage: message,
      });
    }
  });

  test('Should signal unauthorized listeners on admin 401s and ignore errors from stale epochs', async () => {
    const calls: string[] = [];
    const unregister = setUnauthorizedHandler(() => calls.push('current'));
    const staleEpoch = currentAuthEpoch();
    bumpAuthEpoch();
    const { api } = setupFetch(() =>
      jsonResponse(
        {
          error: {
            code: 'not_authenticated',
            message: 'Authentication required.',
          },
        },
        401,
      ),
    );
    await expect(api.getUsageSessions()).rejects.toMatchObject({
      status: 401,
      code: 'not_authenticated',
    });
    expect(calls).toEqual(['current']);

    unregister();
    const stale = setupFetch(() =>
      jsonResponse(
        {
          error: {
            code: 'not_authenticated',
            message: 'Authentication required.',
          },
        },
        401,
      ),
    );
    // Stale epoch notifications are ignored inside notifyUnauthorized.
    const staleCalls: number[] = [];
    const unregisterStale = setUnauthorizedHandler(() =>
      staleCalls.push(staleEpoch),
    );
    await expect(stale.api.getSessionConfig('s1')).rejects.toMatchObject({
      status: 401,
    });
    expect(staleCalls).toHaveLength(1);
    unregisterStale();
  });

  test('Should map network failures and rethrow aborts for admin requests', async () => {
    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(network.api.getSessionConfig('s1')).rejects.toMatchObject({
      code: 'network_error',
      status: 0,
    });

    const abortError = new DOMException('Aborted', 'AbortError');
    const aborted = setupFetch(() => {
      throw abortError;
    });
    await expect(aborted.api.updateSessionConfig('s1', [])).rejects.toBe(
      abortError,
    );
  });
});

describe('Admin contract response parsers', () => {
  test('Should parse the optional fixed session_token_limit and fall back when absent', () => {
    expect(
      parseUsageSessionsResponse({ providers: ['deepseek'], sessions: [] }),
    ).toEqual({ providers: ['deepseek'], sessions: [] });
    expect(
      parseUsageSessionsResponse({
        providers: ['deepseek'],
        sessions: [],
        session_token_limit: 100_000_000,
      }),
    ).toEqual({
      providers: ['deepseek'],
      sessions: [],
      session_token_limit: 100_000_000,
    });
  });

  test('Should parse multi-provider, unknown-provider and zero usage responses', () => {
    const payload: UsageSessionsResponse = {
      providers: ['deepseek', 'future-provider'],
      sessions: [
        usageRow,
        {
          session_id: 'empty-session',
          input_tokens: 0,
          output_tokens: 0,
          cached_input_tokens: 0,
          total_tokens: 0,
          request_count: 0,
          last_used_at: null,
          by_provider: [],
        },
      ],
    };
    expect(parseUsageSessionsResponse(payload)).toEqual(payload);
  });

  test('Should reject every malformed usage response shape', () => {
    const invalidPayloads: unknown[] = [
      null,
      [],
      'text',
      { providers: null, sessions: [] },
      { providers: [''], sessions: [] },
      { providers: [1], sessions: [] },
      { providers: ['deepseek'], sessions: null },
      { providers: ['deepseek'], sessions: [null] },
      { providers: ['deepseek'], sessions: [], session_token_limit: 0 },
      { providers: ['deepseek'], sessions: [], session_token_limit: -1 },
      { providers: ['deepseek'], sessions: [], session_token_limit: 1.5 },
      { providers: ['deepseek'], sessions: [], session_token_limit: '100' },
      { providers: ['deepseek'], sessions: [], session_token_limit: null },
      { providers: ['deepseek'], sessions: [{ ...usageRow, session_id: '' }] },
      {
        providers: ['deepseek'],
        sessions: [{ ...usageRow, input_tokens: -1 }],
      },
      {
        providers: ['deepseek'],
        sessions: [{ ...usageRow, output_tokens: 1.5 }],
      },
      {
        providers: ['deepseek'],
        sessions: [{ ...usageRow, cached_input_tokens: '4' }],
      },
      {
        providers: ['deepseek'],
        sessions: [{ ...usageRow, total_tokens: Number.NaN }],
      },
      {
        providers: ['deepseek'],
        sessions: [{ ...usageRow, request_count: -2 }],
      },
      {
        providers: ['deepseek'],
        sessions: [{ ...usageRow, last_used_at: 123 }],
      },
      {
        providers: ['deepseek'],
        sessions: [{ ...usageRow, by_provider: null }],
      },
      {
        providers: ['deepseek'],
        sessions: [{ ...usageRow, by_provider: [null] }],
      },
      {
        providers: ['deepseek'],
        sessions: [
          {
            ...usageRow,
            by_provider: [{ ...deepseekUsage, provider: '' }],
          },
        ],
      },
      {
        providers: ['deepseek'],
        sessions: [
          {
            ...usageRow,
            by_provider: [{ ...deepseekUsage, input_tokens: -1 }],
          },
        ],
      },
      {
        providers: ['deepseek'],
        sessions: [
          {
            ...usageRow,
            by_provider: [{ ...deepseekUsage, last_used_at: 123 }],
          },
        ],
      },
    ];
    for (const payload of invalidPayloads) {
      expect(
        parseUsageSessionsResponse(payload),
        JSON.stringify(payload),
      ).toBeNull();
    }
    // A provider row with null last_used_at is valid (no recorded usage).
    expect(
      parseUsageSessionsResponse({
        providers: ['custom'],
        sessions: [
          {
            ...usageRow,
            last_used_at: null,
            by_provider: [
              { ...deepseekUsage, provider: 'custom', last_used_at: null },
            ],
          },
        ],
      }),
    ).not.toBeNull();
  });

  test('Should validate every malformed route config shape and accept empty aliases', () => {
    expect(parseSessionRouteConfig(configPayload)).toEqual(configPayload);
    const legacy: SessionRouteConfig = {
      ...configPayload,
      route_names: ['my-shop', 'landing'],
      routes: [
        ...configPayload.routes.slice(0, 1),
        {
          name: 'landing',
          url: 'https://aether.treezh.com/p/landing/',
          is_default: false,
        },
        ...configPayload.routes.slice(1),
      ],
    };
    expect(parseSessionRouteConfig(legacy)).toEqual(legacy);
    const empty: SessionRouteConfig = {
      ...configPayload,
      route_names: [],
      routes: [configPayload.routes[1] as SessionRouteConfig['routes'][number]],
    };
    expect(parseSessionRouteConfig(empty)).toEqual(empty);

    const invalid: unknown[] = [
      null,
      [],
      { ...configPayload, session_id: '' },
      { ...configPayload, default_route_name: ' ' },
      { ...configPayload, default_url: null },
      { ...configPayload, route_names: null },
      { ...configPayload, route_names: ['ok', 2] },
      { ...configPayload, routes: null },
      { ...configPayload, routes: [null] },
      {
        ...configPayload,
        routes: [{ name: '', url: 'https://x/', is_default: false }],
      },
      {
        ...configPayload,
        routes: [{ name: 'x', url: '', is_default: false }],
      },
      {
        ...configPayload,
        routes: [{ name: 'x', url: 'https://x/', is_default: 'false' }],
      },
    ];
    for (const payload of invalid) {
      expect(
        parseSessionRouteConfig(payload),
        JSON.stringify(payload),
      ).toBeNull();
    }
  });
});
