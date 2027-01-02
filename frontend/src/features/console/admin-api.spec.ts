import {
  bumpAuthEpoch,
  currentAuthEpoch,
  runAuthRotation,
  setForbiddenHandler,
  setUnauthorizedHandler,
} from '@/features/auth/auth-session';
import {
  type AdminInviteCreateResponse,
  type AdminInviteRequestActionResponse,
  type AdminInviteRequestSummary,
  type AdminInviteRequestsResponse,
  type AdminInviteSummary,
  type AdminOverviewResponse,
  type AdminSessionSummary,
  type AdminUserPatchResponse,
  type AdminUserSummary,
  type ProviderUsage,
  parseAdminInviteCreateResponse,
  parseAdminInviteRequestActionResponse,
  parseAdminInviteRequestRejectResponse,
  parseAdminInviteRequestsResponse,
  parseAdminInviteRevokeResponse,
  parseAdminInvitesResponse,
  parseAdminOverviewResponse,
  parseAdminSessionsResponse,
  parseAdminUserPatchResponse,
  parseAdminUserResponse,
  parseAdminUsersResponse,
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

  test('Should call all Phase 1 /api/admin/* endpoints, parse responses, and fire forbidden handler on 403', async () => {
    const overviewPayload: AdminOverviewResponse = {
      users: { total: 2, active: 2, admins: 1, active_admins: 1 },
      sessions: { total: 3, published: 1, deleting: 0, global_limit: 100 },
      runtime: {
        generating_turns: 1,
        queued_turns: 0,
        max_concurrent_turns: 3,
        publish_busy: false,
        publishing_session_id: null,
      },
      usage: {
        total_tokens: 12_500,
        input_tokens: 10_000,
        output_tokens: 2500,
        cached_input_tokens: 4000,
        request_count: 5,
        session_token_limit: 100_000_000,
      },
      storage: {
        host_disk_free_pct: 68.4,
        host_disk_free_bytes: 29_360_128_000,
        host_disk_total_bytes: 42_949_672_960,
        host_disk_min_free_pct: 20.0,
        media_backend: 'aliyun_oss',
        media_blob_count: 4,
        media_physical_bytes: 1_048_576,
        media_logical_bytes: 2_097_152,
        media_asset_count: 4,
      },
    };
    const adminSession: AdminSessionSummary = {
      id: '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f',
      title: 'Coffee Shop Landing',
      status: 'idle',
      published_url:
        'https://aether.treezh.com/p/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/',
      published_at: '2026-12-31T09:00:00Z',
      last_error: null,
      created_at: '2026-12-31T08:30:00Z',
      updated_at: '2026-12-31T09:00:00Z',
      owner_id: '2c5f9b8a-7e4d-4c1b-9a0f-3e6d8c1b2a4f',
      owner_username: 'tester',
      owner_is_active: true,
      route_names: ['coffee-shop'],
      total_tokens: 12_500,
      media_count: 2,
      media_bytes: 512_000,
      submission_count: 3,
    };
    const adminUser: AdminUserSummary = {
      id: '2c5f9b8a-7e4d-4c1b-9a0f-3e6d8c1b2a4f',
      username: 'tester',
      role: 'user',
      is_active: false,
      max_retained_sessions: 15,
      session_count: 1,
      total_tokens: 12_500,
      lifetime_tokens_used: 18_500,
      max_total_tokens: 5_000_000,
      invited_by_code_prefix: 'AETH-9K2MP',
      last_login_at: '2026-12-31T10:15:00Z',
      created_at: '2026-12-31T08:00:00Z',
      updated_at: '2026-12-31T11:00:00Z',
    };
    const patchResponse: AdminUserPatchResponse = {
      user: adminUser,
      offline_enforcement: { sites_taken_offline: 1, failed_session_ids: [] },
    };

    expect(parseAdminOverviewResponse(overviewPayload)).toEqual(
      overviewPayload,
    );
    expect(
      parseAdminOverviewResponse({ ...overviewPayload, storage: null }),
    ).toBeNull();
    expect(
      parseAdminSessionsResponse({ sessions: [adminSession], total: 1 }),
    ).toEqual({ sessions: [adminSession], total: 1 });
    expect(parseAdminSessionsResponse({ sessions: [{}], total: 1 })).toBeNull();
    expect(parseAdminUsersResponse({ users: [adminUser], total: 1 })).toEqual({
      users: [adminUser],
      total: 1,
    });
    expect(parseAdminUserPatchResponse(patchResponse)).toEqual(patchResponse);

    const overviewClient = setupFetch(() => jsonResponse(overviewPayload));
    await expect(overviewClient.api.getAdminOverview()).resolves.toEqual(
      overviewPayload,
    );
    expect(overviewClient.calls[0]?.url).toBe('/api/admin/overview');

    const usageFiltered = setupFetch(() => jsonResponse(usagePayload));
    await usageFiltered.api.getUsageSessions({ ownerId: adminUser.id });
    expect(usageFiltered.calls[0]?.url).toBe(
      `/api/usage/sessions?owner_id=${adminUser.id}`,
    );

    const sessionsClient = setupFetch(() =>
      jsonResponse({ sessions: [adminSession], total: 1 }),
    );
    await expect(
      sessionsClient.api.listAdminSessions({
        ownerId: adminUser.id,
        status: 'idle',
        q: 'coffee',
        sort: 'tokens_desc',
      }),
    ).resolves.toEqual({ sessions: [adminSession], total: 1 });
    expect(sessionsClient.calls[0]?.url).toBe(
      `/api/admin/sessions?owner_id=${adminUser.id}&status=idle&q=coffee&sort=tokens_desc`,
    );

    const patchClient = setupFetch(() => jsonResponse(patchResponse));
    await expect(
      patchClient.api.updateAdminUser(adminUser.id, {
        is_active: false,
        max_retained_sessions: 15,
      }),
    ).resolves.toEqual(patchResponse);
    expect(patchClient.calls[0]?.url).toBe(`/api/admin/users/${adminUser.id}`);
    expect(patchClient.calls[0]?.init?.method).toBe('PATCH');

    const forbiddenEvents: string[] = [];
    const unregisterForbidden = setForbiddenHandler(() =>
      forbiddenEvents.push('forbidden'),
    );
    const forbiddenClient = setupFetch(() =>
      jsonResponse(
        { error: { code: 'forbidden', message: 'Admin access required.' } },
        403,
      ),
    );
    await expect(forbiddenClient.api.getAdminOverview()).rejects.toMatchObject({
      status: 403,
      code: 'forbidden',
    });
    expect(forbiddenEvents).toEqual(['forbidden']);
    unregisterForbidden();
  });

  test('Should call all Phase 2 admin user lifecycle endpoints and coordinate 401s with in-flight auth rotation', async () => {
    const aliceUser: AdminUserSummary = {
      id: '3f8a1c2d-9b4e-4d7a-8c1e-5a6b7c8d9e0f',
      username: 'alice',
      role: 'user',
      is_active: true,
      max_retained_sessions: 10,
      session_count: 0,
      total_tokens: 0,
      lifetime_tokens_used: 0,
      max_total_tokens: null,
      invited_by_code_prefix: null,
      last_login_at: null,
      created_at: '2027-01-01T09:00:00Z',
      updated_at: '2027-01-01T09:00:00Z',
    };

    expect(parseAdminUserResponse({ user: aliceUser })).toEqual({
      user: aliceUser,
    });
    expect(parseAdminUserResponse({ user: null })).toBeNull();

    const createClient = setupFetch(() =>
      jsonResponse({ user: aliceUser }, 201),
    );
    await expect(
      createClient.api.createAdminUser({
        username: 'alice',
        password: 'Example-NewUser-2027!',
        role: 'user',
        max_retained_sessions: 10,
        is_active: true,
      }),
    ).resolves.toEqual(aliceUser);
    expect(createClient.calls[0]?.url).toBe('/api/admin/users');
    expect(createClient.calls[0]?.init?.method).toBe('POST');

    const patchRoleClient = setupFetch(() =>
      jsonResponse({
        user: { ...aliceUser, role: 'admin' },
        offline_enforcement: { sites_taken_offline: 0, failed_session_ids: [] },
      }),
    );
    await expect(
      patchRoleClient.api.updateAdminUser(aliceUser.id, { role: 'admin' }),
    ).resolves.toMatchObject({ user: { ...aliceUser, role: 'admin' } });
    expect(patchRoleClient.calls[0]?.init?.body).toBe(
      JSON.stringify({ role: 'admin' }),
    );

    const resetClient = setupFetch(() => jsonResponse({ user: aliceUser }));
    await expect(
      resetClient.api.resetAdminUserPassword(aliceUser.id, {
        new_password: 'Example-ResetPass-2027!',
      }),
    ).resolves.toEqual(aliceUser);
    expect(resetClient.calls[0]?.url).toBe(
      `/api/admin/users/${aliceUser.id}/reset-password`,
    );
    expect(resetClient.calls[0]?.init?.method).toBe('POST');

    const revokeClient = setupFetch(() => jsonResponse({ user: aliceUser }));
    await expect(
      revokeClient.api.revokeAdminUserSessions(aliceUser.id),
    ).resolves.toEqual(aliceUser);
    expect(revokeClient.calls[0]?.url).toBe(
      `/api/admin/users/${aliceUser.id}/revoke-sessions`,
    );
    expect(revokeClient.calls[0]?.init?.method).toBe('POST');
    expect(revokeClient.calls[0]?.init?.body).toBeUndefined();

    const deleteClient = setupFetch(() => new Response(null, { status: 204 }));
    await expect(
      deleteClient.api.deleteAdminUser(aliceUser.id),
    ).resolves.toBeUndefined();
    expect(deleteClient.calls[0]?.url).toBe(`/api/admin/users/${aliceUser.id}`);
    expect(deleteClient.calls[0]?.init?.method).toBe('DELETE');

    // Concurrent background 401 while auth rotation is in flight MUST wait and suppress logout on success.
    const unauthorizedEvents: string[] = [];
    const unregister = setUnauthorizedHandler(() =>
      unauthorizedEvents.push('logout'),
    );
    let releaseRotation: (() => void) | undefined;
    const rotationSuccess = runAuthRotation(async () => {
      await new Promise<void>((resolve) => {
        releaseRotation = resolve;
      });
    });
    const bgClient = setupFetch(() =>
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
    const bgReq = bgClient.api.getAdminOverview();
    // Let the background request reach the 401 handler and await rotation.
    await Promise.resolve();
    await Promise.resolve();
    releaseRotation?.();
    await rotationSuccess;
    await expect(bgReq).rejects.toMatchObject({
      status: 401,
      code: 'not_authenticated',
    });
    expect(unauthorizedEvents).toEqual([]);

    // When auth rotation fails, a concurrent background 401 MUST still trigger logout.
    let rejectRotation: ((err: Error) => void) | undefined;
    const rotationFailure = runAuthRotation(async () => {
      await new Promise<void>((_resolve, reject) => {
        rejectRotation = reject;
      });
    });
    const bgFailReq = bgClient.api.getAdminOverview();
    await Promise.resolve();
    await Promise.resolve();
    rejectRotation?.(new Error('rotation failed'));
    await expect(rotationFailure).rejects.toThrow('rotation failed');
    await expect(bgFailReq).rejects.toMatchObject({
      status: 401,
      code: 'not_authenticated',
    });
    expect(unauthorizedEvents).toEqual(['logout']);
    unregister();
  });

  test('Should list, create, and revoke admin invite codes and parse lifetime token user fields', async () => {
    const invite: AdminInviteSummary = {
      id: '7b2e4c9a-1d3f-4e8a-9c5b-2a6d8e0f1c3b',
      code_prefix: 'AETH-9K2MP',
      note: 'Beta cohort wave 1',
      status: 'active',
      max_uses: 5,
      used_count: 2,
      default_max_retained_sessions: 3,
      default_max_total_tokens: 5_000_000,
      expires_at: '2027-01-09T12:00:00Z',
      revoked_at: null,
      created_by_username: 'duncan',
      created_at: '2027-01-02T12:00:00Z',
    };
    const createPayload: AdminInviteCreateResponse = {
      invite,
      code: 'AETH-9K2MP-4P7QR-8R3XT-6V5NW',
      invite_path: '/register?invite=AETH-9K2MP-4P7QR-8R3XT-6V5NW',
    };
    const revokedInvite: AdminInviteSummary = {
      ...invite,
      status: 'revoked',
      revoked_at: '2027-01-02T13:00:00Z',
    };

    expect(parseAdminInvitesResponse({ invites: [invite], total: 1 })).toEqual({
      invites: [invite],
      total: 1,
    });
    expect(parseAdminInvitesResponse({ invites: [{}], total: 1 })).toBeNull();
    expect(parseAdminInviteCreateResponse(createPayload)).toEqual(
      createPayload,
    );
    expect(
      parseAdminInviteCreateResponse({ invite, code: '', invite_path: '/' }),
    ).toBeNull();
    expect(parseAdminInviteRevokeResponse({ invite: revokedInvite })).toEqual({
      invite: revokedInvite,
    });

    const listClient = setupFetch(() =>
      jsonResponse({ invites: [invite], total: 1 }),
    );
    await expect(listClient.api.listAdminInvites()).resolves.toEqual({
      invites: [invite],
      total: 1,
    });
    expect(listClient.calls[0]?.url).toBe('/api/admin/invites');

    const createClient = setupFetch(() => jsonResponse(createPayload, 201));
    await expect(
      createClient.api.createAdminInvite({
        note: 'Beta cohort wave 1',
        max_uses: 5,
        expires_in_hours: null,
        default_max_retained_sessions: 3,
        default_max_total_tokens: null,
      }),
    ).resolves.toEqual(createPayload);
    expect(createClient.calls[0]?.url).toBe('/api/admin/invites');
    expect(createClient.calls[0]?.init?.method).toBe('POST');
    expect(createClient.calls[0]?.init?.body).toBe(
      JSON.stringify({
        note: 'Beta cohort wave 1',
        max_uses: 5,
        expires_in_hours: null,
        default_max_retained_sessions: 3,
        default_max_total_tokens: null,
      }),
    );

    const revokeClient = setupFetch(() =>
      jsonResponse({ invite: revokedInvite }),
    );
    await expect(
      revokeClient.api.revokeAdminInvite(invite.id),
    ).resolves.toEqual(revokedInvite);
    expect(revokeClient.calls[0]?.url).toBe(
      `/api/admin/invites/${invite.id}/revoke`,
    );
    expect(revokeClient.calls[0]?.init?.method).toBe('POST');
  });

  test('Should list, approve, resend, reject, and delete admin invite requests per contract', async () => {
    const invite: AdminInviteSummary = {
      id: '7b2e4c9a-1d3f-4e8a-9c5b-2a6d8e0f1c3b',
      code_prefix: 'AETH-9K2MP',
      note: 'Approved for beta testing',
      status: 'active',
      max_uses: 1,
      used_count: 0,
      default_max_retained_sessions: 3,
      default_max_total_tokens: 5_000_000,
      expires_at: '2027-01-09T12:00:00Z',
      revoked_at: null,
      created_by_username: 'duncan',
      created_at: '2027-01-02T12:04:58Z',
    };
    const pendingReq: AdminInviteRequestSummary = {
      id: '9a1c3e5b-2d4f-4a6c-8e0b-1d3f5a7c9e2b',
      applicant_name: 'Ada Lovelace',
      email: 'ada@example.com',
      reason: 'Evaluating Aether for building our studio portfolio site.',
      status: 'pending',
      admin_note: null,
      issued_invite_id: null,
      issued_invite: null,
      email_delivery_status: 'not_sent',
      email_sent_at: null,
      email_error: null,
      reviewed_by_username: null,
      reviewed_at: null,
      created_at: '2027-01-02T11:30:00Z',
      updated_at: '2027-01-02T11:30:00Z',
    };
    const approvedReq: AdminInviteRequestSummary = {
      ...pendingReq,
      status: 'approved',
      admin_note: 'Approved for beta testing',
      issued_invite_id: invite.id,
      issued_invite: {
        id: invite.id,
        code_prefix: invite.code_prefix,
        status: 'active',
        used_count: 0,
        max_uses: 1,
        default_max_retained_sessions: 3,
        default_max_total_tokens: 5_000_000,
        expires_at: invite.expires_at,
        revoked_at: null,
      },
      email_delivery_status: 'sent',
      email_sent_at: '2027-01-02T12:05:00Z',
      reviewed_by_username: 'duncan',
      reviewed_at: '2027-01-02T12:04:58Z',
      updated_at: '2027-01-02T12:05:00Z',
    };
    const rejectedReq: AdminInviteRequestSummary = {
      ...pendingReq,
      status: 'rejected',
      admin_note: 'Outside current beta scope',
      reviewed_by_username: 'duncan',
      reviewed_at: '2027-01-02T12:10:00Z',
      updated_at: '2027-01-02T12:10:00Z',
    };
    const listResponse: AdminInviteRequestsResponse = {
      requests: [pendingReq],
      total: 1,
      pending_count: 1,
      smtp_configured: true,
    };
    const actionResponse: AdminInviteRequestActionResponse = {
      request: approvedReq,
      invite,
      code: 'AETH-9K2MP-4P7QR-8R3XT-6V5NW',
      invite_url:
        'https://aether.treezh.com/register?invite=AETH-9K2MP-4P7QR-8R3XT-6V5NW',
      email_sent: true,
      email_error: null,
    };

    expect(parseAdminInviteRequestsResponse(listResponse)).toEqual(
      listResponse,
    );
    expect(
      parseAdminInviteRequestsResponse({
        ...listResponse,
        smtp_configured: 'yes',
      }),
    ).toBeNull();
    expect(parseAdminInviteRequestActionResponse(actionResponse)).toEqual(
      actionResponse,
    );
    expect(
      parseAdminInviteRequestActionResponse({
        ...actionResponse,
        code: '',
      }),
    ).toBeNull();
    expect(
      parseAdminInviteRequestRejectResponse({ request: rejectedReq }),
    ).toEqual({ request: rejectedReq });

    const listClient = setupFetch(() => jsonResponse(listResponse));
    await expect(
      listClient.api.listAdminInviteRequests({ status: 'pending' }),
    ).resolves.toEqual(listResponse);
    expect(listClient.calls[0]?.url).toBe(
      '/api/admin/invite-requests?status=pending',
    );

    const listAllClient = setupFetch(() => jsonResponse(listResponse));
    await expect(
      listAllClient.api.listAdminInviteRequests({ status: 'all' }),
    ).resolves.toEqual(listResponse);
    expect(listAllClient.calls[0]?.url).toBe('/api/admin/invite-requests');

    const approveClient = setupFetch(() => jsonResponse(actionResponse));
    await expect(
      approveClient.api.approveAdminInviteRequest(pendingReq.id, {
        max_retained_sessions: 3,
        max_total_tokens: 5_000_000,
        expires_in_days: 7,
        admin_note: 'Approved for beta testing',
        send_email: true,
      }),
    ).resolves.toEqual(actionResponse);
    expect(approveClient.calls[0]?.url).toBe(
      `/api/admin/invite-requests/${pendingReq.id}/approve`,
    );
    expect(approveClient.calls[0]?.init?.method).toBe('POST');

    const resendClient = setupFetch(() => jsonResponse(actionResponse));
    await expect(
      resendClient.api.resendAdminInviteRequest(pendingReq.id, {
        expires_in_days: 14,
      }),
    ).resolves.toEqual(actionResponse);
    expect(resendClient.calls[0]?.url).toBe(
      `/api/admin/invite-requests/${pendingReq.id}/resend`,
    );
    expect(resendClient.calls[0]?.init?.body).toBe(
      JSON.stringify({ expires_in_days: 14 }),
    );

    const rejectClient = setupFetch(() =>
      jsonResponse({ request: rejectedReq }),
    );
    await expect(
      rejectClient.api.rejectAdminInviteRequest(pendingReq.id, {
        admin_note: 'Outside current beta scope',
      }),
    ).resolves.toEqual(rejectedReq);
    expect(rejectClient.calls[0]?.url).toBe(
      `/api/admin/invite-requests/${pendingReq.id}/reject`,
    );

    const deleteClient = setupFetch(() => new Response(null, { status: 204 }));
    await expect(
      deleteClient.api.deleteAdminInviteRequest(pendingReq.id),
    ).resolves.toBeUndefined();
    expect(deleteClient.calls[0]?.url).toBe(
      `/api/admin/invite-requests/${pendingReq.id}`,
    );
    expect(deleteClient.calls[0]?.init?.method).toBe('DELETE');
  });
});
