import {
  bumpAuthEpoch,
  setUnauthorizedHandler,
} from '@/features/auth/auth-session';
import { createConsoleApi } from './api';
import type { NotificationsPutBody } from './types';

const SESSION_ID = '11111111-1111-4111-8111-111111111111';
const OTHER_SESSION_ID = '22222222-2222-4222-8222-222222222222';

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

const errorEnvelope = (status: number, code: string, message: string) =>
  jsonResponse({ error: { code, message } }, status);

const unauthorized = () =>
  errorEnvelope(401, 'not_authenticated', 'Authentication required.');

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

const validStats = {
  session_id: SESSION_ID,
  total_records: 2,
  total_last_24h: 1,
  total_last_7d: 2,
  last_submitted_at: '2026-12-20T11:59:00Z',
  collections: [
    {
      name: 'submissions',
      record_count: 2,
      size_bytes: 128,
      last_submitted_at: '2026-12-20T11:59:00Z',
      last_24h: 1,
      last_7d: 2,
    },
  ],
};

const savedNotifications = {
  session_id: SESSION_ID,
  webhooks: [
    { url: 'https://hooks.example.com/aether-submissions', enabled: true },
  ],
  email: { enabled: false, recipients: ['owner@example.com'] },
  available: { webhook: true, email: false },
};

describe('Data stats REST client method', () => {
  test('Should fetch and parse stats with no-store caching, credentials and abort signal', async () => {
    const controller = new AbortController();
    const { api, calls } = setupFetch(() => jsonResponse(validStats));
    await expect(
      api.getSessionDataStats(SESSION_ID, controller.signal),
    ).resolves.toEqual(validStats);
    expect(calls[0]?.url).toBe(`/api/sessions/${SESSION_ID}/data/stats`);
    expect(calls[0]?.init?.method).toBeUndefined();
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.signal).toBe(controller.signal);
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
    });
  });

  test('Should reject malformed stats payloads and mismatched session ids', async () => {
    for (const payload of [null, [], 'nope', {}, { session_id: '' }]) {
      const { api } = setupFetch(() => jsonResponse(payload));
      await expect(api.getSessionDataStats(SESSION_ID)).rejects.toMatchObject({
        code: 'internal_error',
        status: 200,
      });
    }
    const mismatch = setupFetch(() =>
      jsonResponse({ ...validStats, session_id: OTHER_SESSION_ID }),
    );
    await expect(
      mismatch.api.getSessionDataStats(SESSION_ID),
    ).rejects.toMatchObject({ code: 'internal_error', status: 200 });
  });

  test('Should map stats error envelopes, 401 auth epochs, network failures and aborts', async () => {
    for (const [status, code] of [
      [404, 'session_not_found'],
      [500, 'internal_error'],
    ] as const) {
      const { api } = setupFetch(() =>
        errorEnvelope(status, code, 'Stats detail.'),
      );
      await expect(api.getSessionDataStats(SESSION_ID)).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code,
        status,
        serverMessage: 'Stats detail.',
      });
    }

    const calls: string[] = [];
    const unregister = setUnauthorizedHandler(() => calls.push('current'));
    bumpAuthEpoch();
    const unauthorizedApi = setupFetch(() => unauthorized()).api;
    await expect(
      unauthorizedApi.getSessionDataStats(SESSION_ID),
    ).rejects.toMatchObject({ code: 'not_authenticated', status: 401 });
    expect(calls).toEqual(['current']);
    unregister();

    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(
      network.api.getSessionDataStats(SESSION_ID),
    ).rejects.toMatchObject({ code: 'network_error', status: 0 });

    const abortError = new DOMException('Aborted', 'AbortError');
    const aborted = setupFetch(() => {
      throw abortError;
    });
    await expect(aborted.api.getSessionDataStats(SESSION_ID)).rejects.toBe(
      abortError,
    );
  });
});

describe('CSV export REST client method', () => {
  const csvBytes = () => new TextEncoder().encode('\uFEFFcollection,id\r\n');

  const csvResponse = (headers: Record<string, string> = {}) =>
    new Response(csvBytes(), {
      status: 200,
      headers: {
        'Content-Type': 'text/csv; charset=utf-8',
        'Content-Disposition':
          'attachment; filename="aether-11111111-submissions.csv"',
        ...headers,
      },
    });

  test('Should export all collections without a query and a specific collection with an encoded query', async () => {
    const controller = new AbortController();
    const { api, calls } = setupFetch(() => csvResponse());
    const all = await api.exportSessionDataCsv(SESSION_ID, {
      signal: controller.signal,
    });
    expect(all.filename).toBe('aether-11111111-submissions.csv');
    expect(await all.blob.text()).toContain('collection,id');
    expect(calls[0]?.url).toBe(`/api/sessions/${SESSION_ID}/data/export.csv`);
    expect(calls[0]?.init?.method).toBe('GET');
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.signal).toBe(controller.signal);
    expect(calls[0]?.init?.headers).toMatchObject({ Accept: 'text/csv' });

    const specific = await api.exportSessionDataCsv(SESSION_ID, {
      collection: 'contact',
    });
    expect(specific.filename).toBe('aether-11111111-submissions.csv');
    expect(calls[1]?.url).toBe(
      `/api/sessions/${SESSION_ID}/data/export.csv?collection=contact`,
    );
  });

  test('Should reject invalid collections before fetching', async () => {
    const { api, calls } = setupFetch(() => csvResponse());
    for (const collection of ['', 'Bad', 'a b', 'contact.json']) {
      await expect(
        api.exportSessionDataCsv(SESSION_ID, { collection }),
      ).rejects.toMatchObject({ code: 'invalid_request', status: 0 });
    }
    expect(calls).toHaveLength(0);
  });

  test('Should parse Content-Disposition filenames, prefer filename*, sanitize and fall back', async () => {
    const cases: [Record<string, string>, string][] = [
      [
        {
          'Content-Disposition':
            "attachment; filename*=UTF-8''aether%2D11111111%2Dcontact.csv",
        },
        'aether-11111111-contact.csv',
      ],
      [
        {
          'Content-Disposition': 'ATTACHMENT; FILENAME="../../evil path.csv"',
        },
        'evil-path.csv',
      ],
      [{ 'Content-Disposition': '' }, 'aether-11111111-contact.csv'],
      [
        {
          'Content-Disposition': 'attachment; filename="bad<name>.csv"',
        },
        'bad-name.csv',
      ],
    ];
    for (const [headers, expected] of cases) {
      const { api } = setupFetch(() => csvResponse(headers));
      const result = await api.exportSessionDataCsv(SESSION_ID, {
        collection: 'contact',
      });
      expect(result.filename).toBe(expected);
      expect(result.filename).not.toContain('/');
      expect(result.filename).not.toContain('\\');
    }
  });

  test('Should map export error envelopes including 400/401/404/500 and notify 401 listeners', async () => {
    for (const [status, code] of [
      [400, 'invalid_request'],
      [404, 'session_not_found'],
      [500, 'internal_error'],
    ] as const) {
      const { api } = setupFetch(() =>
        errorEnvelope(status, code, 'Export detail.'),
      );
      await expect(
        api.exportSessionDataCsv(SESSION_ID, { collection: 'contact' }),
      ).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code,
        status,
        serverMessage: 'Export detail.',
      });
    }

    const calls: string[] = [];
    const unregister = setUnauthorizedHandler(() => calls.push('current'));
    bumpAuthEpoch();
    const unauthorizedApi = setupFetch(() => unauthorized()).api;
    await expect(
      unauthorizedApi.exportSessionDataCsv(SESSION_ID),
    ).rejects.toMatchObject({ code: 'not_authenticated', status: 401 });
    expect(calls).toEqual(['current']);
    unregister();
  });

  test('Should reject wrong content types, empty bodies and blob failures, and map network/abort', async () => {
    const wrongType = setupFetch(
      () =>
        new Response('{}', {
          headers: { 'Content-Type': 'application/json' },
        }),
    );
    await expect(
      wrongType.api.exportSessionDataCsv(SESSION_ID),
    ).rejects.toMatchObject({ code: 'internal_error', status: 200 });

    const empty = setupFetch(
      () =>
        new Response(new Uint8Array(), {
          headers: { 'Content-Type': 'text/csv' },
        }),
    );
    await expect(
      empty.api.exportSessionDataCsv(SESSION_ID),
    ).rejects.toMatchObject({ code: 'internal_error', status: 200 });

    const blobFailure = setupFetch(
      () =>
        ({
          ok: true,
          status: 200,
          headers: new Headers({ 'Content-Type': 'text/csv' }),
          blob: () => Promise.reject(new Error('read failed')),
        }) as unknown as Response,
    );
    await expect(
      blobFailure.api.exportSessionDataCsv(SESSION_ID),
    ).rejects.toMatchObject({ code: 'internal_error' });

    const abortError = new DOMException('Aborted', 'AbortError');
    const abortedBlob = setupFetch(
      () =>
        ({
          ok: true,
          status: 200,
          headers: new Headers({ 'Content-Type': 'text/csv' }),
          blob: () => Promise.reject(abortError),
        }) as unknown as Response,
    );
    await expect(abortedBlob.api.exportSessionDataCsv(SESSION_ID)).rejects.toBe(
      abortError,
    );

    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(
      network.api.exportSessionDataCsv(SESSION_ID),
    ).rejects.toMatchObject({ code: 'network_error', status: 0 });

    const aborted = setupFetch(() => {
      throw abortError;
    });
    await expect(aborted.api.exportSessionDataCsv(SESSION_ID)).rejects.toBe(
      abortError,
    );
  });
});

describe('Notification settings REST client methods', () => {
  test('Should GET notifications with no-store caching, credentials, signal and parsing', async () => {
    const controller = new AbortController();
    const { api, calls } = setupFetch(() => jsonResponse(savedNotifications));
    await expect(
      api.getSessionNotifications(SESSION_ID, controller.signal),
    ).resolves.toEqual(savedNotifications);
    expect(calls[0]?.url).toBe(`/api/sessions/${SESSION_ID}/notifications`);
    expect(calls[0]?.init?.method).toBeUndefined();
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.signal).toBe(controller.signal);
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
    });
  });

  test('Should ignore legacy telegram fields in GET payloads safely', async () => {
    const { api } = setupFetch(() =>
      jsonResponse({
        ...savedNotifications,
        telegram: { enabled: true, chat_ids: ['-100123456789'] },
        available: { webhook: true, email: false, telegram: true },
      }),
    );
    const parsed = await api.getSessionNotifications(SESSION_ID);
    expect(parsed).toEqual(savedNotifications);
    expect(parsed).not.toHaveProperty('telegram');
    expect(parsed.available).not.toHaveProperty('telegram');
  });

  test('Should PUT the exact full body and parse the response', async () => {
    const body: NotificationsPutBody = {
      webhooks: [
        { url: 'https://hooks.example.com/aether-submissions', enabled: true },
      ],
      email: { enabled: false, recipients: ['owner@example.com'] },
    };
    const { api, calls } = setupFetch(() =>
      jsonResponse({
        ...savedNotifications,
        session_id: SESSION_ID,
        available: { webhook: true, email: true },
      }),
    );
    const result = await api.updateSessionNotifications(SESSION_ID, body);
    expect(result.available).toEqual({
      webhook: true,
      email: true,
    });
    expect(calls[0]?.url).toBe(`/api/sessions/${SESSION_ID}/notifications`);
    expect(calls[0]?.init?.method).toBe('PUT');
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
      'Content-Type': 'application/json',
    });
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual({
      webhooks: body.webhooks,
      email: body.email,
    });
    const parsedBody = JSON.parse(String(calls[0]?.init?.body)) as Record<
      string,
      unknown
    >;
    expect(Object.keys(parsedBody).sort()).toEqual(['email', 'webhooks']);
    expect(parsedBody).not.toHaveProperty('telegram');
  });

  test('Should map notification load/save failures, malformed payloads, 401 and aborts', async () => {
    for (const payload of [null, [], { session_id: OTHER_SESSION_ID }]) {
      const { api } = setupFetch(() => jsonResponse(payload));
      await expect(
        api.getSessionNotifications(SESSION_ID),
      ).rejects.toMatchObject({ code: 'internal_error', status: 200 });
    }
    const malformedSave = setupFetch(() => jsonResponse({ session_id: '' }));
    await expect(
      malformedSave.api.updateSessionNotifications(SESSION_ID, {
        webhooks: [],
        email: { enabled: false, recipients: [] },
      }),
    ).rejects.toMatchObject({ code: 'internal_error', status: 200 });

    for (const [status, code, message] of [
      [404, 'session_not_found', 'Session not found.'],
      [409, 'session_deleting', 'Session is in deletion.'],
      [
        409,
        'notification_channel_unavailable',
        'Email notifications are not configured on this deployment.',
      ],
      [400, 'invalid_request', 'Bad recipient.'],
      [500, 'internal_error', 'Server error.'],
    ] as const) {
      const { api } = setupFetch(() => errorEnvelope(status, code, message));
      await expect(
        api.updateSessionNotifications(SESSION_ID, {
          webhooks: [],
          email: { enabled: false, recipients: [] },
        }),
      ).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code,
        status,
        serverMessage: message,
      });
    }

    const calls: string[] = [];
    const unregister = setUnauthorizedHandler(() => calls.push('current'));
    bumpAuthEpoch();
    const unauthorizedApi = setupFetch(() => unauthorized()).api;
    await expect(
      unauthorizedApi.getSessionNotifications(SESSION_ID),
    ).rejects.toMatchObject({ code: 'not_authenticated', status: 401 });
    expect(calls).toEqual(['current']);
    unregister();

    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(
      network.api.getSessionNotifications(SESSION_ID),
    ).rejects.toMatchObject({ code: 'network_error', status: 0 });

    const abortError = new DOMException('Aborted', 'AbortError');
    const aborted = setupFetch(() => {
      throw abortError;
    });
    await expect(aborted.api.getSessionNotifications(SESSION_ID)).rejects.toBe(
      abortError,
    );
  });
});
