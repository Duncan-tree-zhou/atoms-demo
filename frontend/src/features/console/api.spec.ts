import { setUnauthorizedHandler } from '@/features/auth/auth-session';
import {
  createConsoleApi,
  resolveTranscriptFilename,
  sanitizeTranscriptFilename,
  transcriptFallbackFilename,
} from './api';
import { ConsoleApiError } from './errors';
import type { Session } from './types';

const session: Session = {
  id: 's/1',
  title: 'New session',
  status: 'idle',
  published_url: null,
  published_at: null,
  last_error: null,
  created_at: '2026-12-18T12:00:00Z',
  updated_at: '2026-12-18T12:00:00Z',
};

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

describe('Console REST client', () => {
  test('Should list sessions with the contract limit from the endpoint', async () => {
    const { api, calls } = setupFetch(() =>
      jsonResponse({ sessions: [session], limit: 10 }),
    );
    await expect(api.listSessions()).resolves.toEqual({
      sessions: [session],
      limit: 10,
    });
    expect(calls[0]?.url).toBe('/api/sessions');
    expect(calls[0]?.init?.method).toBeUndefined();
  });

  test('Should accept a dynamic session limit and fall back to 10 when missing or invalid', async () => {
    const dynamic = setupFetch(() =>
      jsonResponse({ sessions: [session], limit: 3 }),
    ).api;
    await expect(dynamic.listSessions()).resolves.toEqual({
      sessions: [session],
      limit: 3,
    });

    for (const payload of [
      { sessions: [session] },
      { sessions: [session], limit: 0 },
      { sessions: [session], limit: -2 },
      { sessions: [session], limit: 1.5 },
      { sessions: [session], limit: '10' },
      { sessions: [session], limit: null },
    ]) {
      const fallback = setupFetch(() => jsonResponse(payload)).api;
      await expect(fallback.listSessions()).resolves.toEqual({
        sessions: [session],
        limit: 10,
      });
    }
  });

  test('Should map create 409 session_limit_reached to a typed error', async () => {
    const message =
      'Session limit reached (10). Delete a session before creating a new one.';
    const { api } = setupFetch(() =>
      jsonResponse({ error: { code: 'session_limit_reached', message } }, 409),
    );
    await expect(api.createSession()).rejects.toMatchObject({
      name: 'ConsoleApiError',
      code: 'session_limit_reached',
      status: 409,
      serverMessage: message,
      message,
    });
  });

  test('Should create a session with an empty JSON object', async () => {
    const { api, calls } = setupFetch(() => jsonResponse(session, 201));
    await expect(api.createSession()).resolves.toEqual(session);
    expect(calls[0]?.url).toBe('/api/sessions');
    expect(calls[0]?.init?.method).toBe('POST');
    expect(calls[0]?.init?.body).toBe('{}');
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
      'Content-Type': 'application/json',
    });
  });

  test('Should fetch one session and its messages with an encoded id', async () => {
    const { api, calls } = setupFetch((url) =>
      url.endsWith('/messages')
        ? jsonResponse({
            messages: [
              {
                id: 'm1',
                role: 'user',
                content: 'Hi',
                created_at: '2026-12-18T12:01:00Z',
              },
            ],
          })
        : jsonResponse(session),
    );
    await expect(api.getSession('s/1')).resolves.toEqual(session);
    await expect(api.getMessages('s/1')).resolves.toHaveLength(1);
    expect(calls[0]?.url).toBe('/api/sessions/s%2F1');
    expect(calls[1]?.url).toBe('/api/sessions/s%2F1/messages');
  });

  test('Should publish with a body-less POST and return the 202 session', async () => {
    const publishing = { ...session, status: 'publishing' as const };
    const { api, calls } = setupFetch(() => jsonResponse(publishing, 202));
    await expect(api.publishSession('s/1')).resolves.toEqual(publishing);
    expect(calls[0]?.url).toBe('/api/sessions/s%2F1/publish');
    expect(calls[0]?.init?.method).toBe('POST');
    expect(calls[0]?.init?.body).toBeUndefined();
  });

  test('Should start staged deletion with a body-less POST and return the 202 session', async () => {
    const deleting = { ...session, status: 'deleting' as const };
    const { api, calls } = setupFetch(() => jsonResponse(deleting, 202));
    await expect(api.startSessionDeletion('s/1')).resolves.toEqual(deleting);
    expect(calls[0]?.url).toBe('/api/sessions/s%2F1/delete');
    expect(calls[0]?.init?.method).toBe('POST');
    expect(calls[0]?.init?.body).toBeUndefined();
    expect(calls[0]?.init?.headers).not.toMatchObject({
      'Content-Type': 'application/json',
    });
  });

  test('Should finalize deletion with a body-less DELETE and accept 204', async () => {
    const { api, calls } = setupFetch(
      () => new Response(null, { status: 204 }),
    );
    await expect(api.deleteSession('s/1')).resolves.toBeUndefined();
    expect(calls[0]?.url).toBe('/api/sessions/s%2F1');
    expect(calls[0]?.init?.method).toBe('DELETE');
    expect(calls[0]?.init?.body).toBeUndefined();
  });

  test('Should reject malformed staged deletion payloads', async () => {
    const { api } = setupFetch(() => jsonResponse({ id: 'missing' }, 202));
    await expect(api.startSessionDeletion('s1')).rejects.toMatchObject({
      code: 'internal_error',
    });
  });

  test('Should map REST error envelopes with their status and code', async () => {
    const cases = [
      ['turn_in_progress', 409],
      ['publish_in_progress', 409],
      ['publish_busy', 409],
      ['session_deleting', 409],
      ['delete_in_progress', 409],
      ['cleanup_required', 409],
      ['cleanup_already_complete', 409],
      ['session_not_found', 404],
      ['invalid_request', 400],
      ['internal_error', 500],
    ] as const;

    for (const [code, status] of cases) {
      const { api } = setupFetch(() =>
        jsonResponse({ error: { code, message: 'server detail' } }, status),
      );
      await expect(api.publishSession('s1')).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code,
        status,
        serverMessage: 'server detail',
      });
    }
  });

  test('Should treat a malformed error body as an internal error', async () => {
    const { api } = setupFetch(() => new Response('not json', { status: 500 }));
    await expect(api.listSessions()).rejects.toMatchObject({
      code: 'internal_error',
      status: 500,
    });
  });

  test('Should reject malformed successful payloads', async () => {
    const listApi = setupFetch(() => jsonResponse({ sessions: 'nope' })).api;
    await expect(listApi.listSessions()).rejects.toBeInstanceOf(
      ConsoleApiError,
    );
    await expect(listApi.listSessions()).rejects.toMatchObject({
      code: 'internal_error',
    });

    const createApi = setupFetch(() => jsonResponse({ id: 'missing' })).api;
    await expect(createApi.createSession()).rejects.toMatchObject({
      code: 'internal_error',
    });
  });

  test('Should map fetch failures to network errors and rethrow aborts', async () => {
    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(network.api.listSessions()).rejects.toMatchObject({
      code: 'network_error',
      status: 0,
    });

    const abortError = new DOMException('Aborted', 'AbortError');
    const aborted = setupFetch(() => {
      throw abortError;
    });
    await expect(aborted.api.listSessions()).rejects.toBe(abortError);
  });

  test('Should fetch and parse turn history with an encoded session id', async () => {
    const turn = {
      turn_id: 't1',
      kind: 'planning',
      status: 'completed',
      plan: {
        plan_id: 'plan-1',
        turn_id: 't1',
        title: 'Plan title',
        summary: 'Plan summary',
        steps: [{ id: 'step-1', title: 'Step one', detail: null }],
        status: 'pending',
        created_at: '2026-12-19T04:00:00Z',
        decided_at: null,
      },
      progress: {
        stage: 'planning',
        title: 'Planning',
        detail: null,
        plan: [],
        status: 'done',
        source: 'derived',
        updated_at: '2026-12-19T04:00:08Z',
      },
      activity: [{ kind: 'thinking', step: 1, text: 'Thought' }],
      truncated: false,
      created_at: '2026-12-19T04:00:00Z',
      updated_at: '2026-12-19T04:00:08Z',
    };
    const { api, calls } = setupFetch(() => jsonResponse({ turns: [turn] }));
    await expect(api.getTurns('s/1')).resolves.toEqual([turn]);
    expect(calls[0]?.url).toBe('/api/sessions/s%2F1/turns');
    expect(calls[0]?.init?.method).toBeUndefined();

    const empty = setupFetch(() => jsonResponse({ turns: [] })).api;
    await expect(empty.getTurns('s1')).resolves.toEqual([]);

    const malformedShapes = [
      {},
      { turns: 'nope' },
      { turns: [{ id: 'missing' }] },
      { turns: [{ ...turn, plan: { ...turn.plan, steps: [] } }] },
      {
        turns: [
          {
            ...turn,
            activity: [{ kind: 'tool_call', step: 1 }],
          },
        ],
      },
    ];
    for (const payload of malformedShapes) {
      const malformed = setupFetch(() => jsonResponse(payload)).api;
      await expect(malformed.getTurns('s1')).rejects.toMatchObject({
        code: 'internal_error',
      });
    }
  });

  test('Should map GET turns 404, 500 and network errors', async () => {
    for (const [status, code] of [
      [404, 'session_not_found'],
      [500, 'internal_error'],
    ] as const) {
      const { api } = setupFetch(() =>
        jsonResponse({ error: { code, message: 'detail' } }, status),
      );
      await expect(api.getTurns('s1')).rejects.toMatchObject({
        code,
        status,
      });
    }
    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(network.api.getTurns('s1')).rejects.toMatchObject({
      code: 'network_error',
      status: 0,
    });
  });

  test('Should fetch session data with an encoded id and optional collection/limit query', async () => {
    const payload = {
      collections: [
        {
          name: 'submissions',
          file: 'submissions.jsonl',
          record_count: 1,
          size_bytes: 512,
          updated_at: '2026-12-19T08:00:00Z',
        },
      ],
      records: [
        {
          collection: 'submissions',
          file: 'submissions.jsonl',
          line: 1,
          id: 'record-1',
          submitted_at: '2026-12-19T08:00:00Z',
          data: { name: 'Ada', profile: { city: 'Paris' } },
        },
      ],
      total_records: 1,
      truncated: false,
    };

    const defaults = setupFetch(() => jsonResponse(payload));
    await expect(defaults.api.getSessionData('s/1')).resolves.toEqual(payload);
    expect(defaults.calls[0]?.url).toBe('/api/sessions/s%2F1/data');
    expect(defaults.calls[0]?.init?.method).toBeUndefined();
    expect(defaults.calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
    });

    const controller = new AbortController();
    const filtered = setupFetch(() => jsonResponse(payload));
    await expect(
      filtered.api.getSessionData('session-1', {
        collection: 'contact',
        limit: 500,
        signal: controller.signal,
      }),
    ).resolves.toEqual(payload);
    expect(filtered.calls[0]?.url).toBe(
      '/api/sessions/session-1/data?collection=contact&limit=500',
    );
    expect(filtered.calls[0]?.init?.signal).toBe(controller.signal);

    const limitOnly = setupFetch(() => jsonResponse(payload));
    await expect(
      limitOnly.api.getSessionData('s1', { limit: 1 }),
    ).resolves.toEqual(payload);
    expect(limitOnly.calls[0]?.url).toBe('/api/sessions/s1/data?limit=1');
  });

  test('Should reject invalid collection/limit query values before fetching', async () => {
    for (const collection of [
      '',
      'Submissions',
      'bad slug',
      '-contact',
      'a'.repeat(33),
      'contact.json',
    ]) {
      const { api, calls } = setupFetch(() => jsonResponse({}));
      await expect(
        api.getSessionData('s1', { collection }),
      ).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code: 'invalid_request',
        status: 0,
      });
      expect(calls).toHaveLength(0);
    }
    for (const limit of [
      0,
      501,
      -1,
      1.5,
      Number.NaN,
      Number.POSITIVE_INFINITY,
    ]) {
      const { api, calls } = setupFetch(() => jsonResponse({}));
      await expect(api.getSessionData('s1', { limit })).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code: 'invalid_request',
        status: 0,
      });
      expect(calls).toHaveLength(0);
    }
  });

  test('Should reject malformed session data responses without crashing', async () => {
    const malformedPayloads: unknown[] = [
      null,
      {},
      { collections: [], records: [], total_records: 0 },
      { collections: [], records: [], total_records: 0, truncated: 'no' },
      {
        collections: [
          {
            name: 'submissions',
            file: 'submissions.jsonl',
            record_count: -1,
            size_bytes: 0,
            updated_at: null,
          },
        ],
        records: [],
        total_records: 0,
        truncated: false,
      },
      {
        collections: [],
        records: [
          {
            collection: 'submissions',
            file: 'submissions.jsonl',
            line: 0,
            id: 'record-1',
            submitted_at: '2026-12-19T08:00:00Z',
            data: {},
          },
        ],
        total_records: 1,
        truncated: false,
      },
      {
        collections: [],
        records: [
          {
            collection: 'submissions',
            file: 'submissions.jsonl',
            line: 1,
            id: 'record-1',
            submitted_at: '2026-12-19T08:00:00Z',
          },
        ],
        total_records: 1,
        truncated: false,
      },
    ];
    for (const payload of malformedPayloads) {
      const { api } = setupFetch(() => jsonResponse(payload));
      await expect(api.getSessionData('s1')).rejects.toBeInstanceOf(
        ConsoleApiError,
      );
      await expect(api.getSessionData('s1')).rejects.toMatchObject({
        code: 'internal_error',
      });
    }
  });

  test('Should map GET data 400/404/500, network and abort errors', async () => {
    for (const [status, code] of [
      [400, 'invalid_request'],
      [404, 'session_not_found'],
      [500, 'internal_error'],
    ] as const) {
      const { api } = setupFetch(() =>
        jsonResponse({ error: { code, message: 'server detail' } }, status),
      );
      await expect(api.getSessionData('s1')).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code,
        status,
        serverMessage: 'server detail',
      });
    }

    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(network.api.getSessionData('s1')).rejects.toMatchObject({
      code: 'network_error',
      status: 0,
    });

    const abortError = new DOMException('Aborted', 'AbortError');
    const aborted = setupFetch(() => {
      throw abortError;
    });
    await expect(aborted.api.getSessionData('s1')).rejects.toBe(abortError);
  });

  test('Should approve a plan with a body-less POST and return the 202 session', async () => {
    const generating = {
      ...session,
      status: 'generating' as const,
      updated_at: '2026-12-19T04:05:00Z',
    };
    const { api, calls } = setupFetch(() => jsonResponse(generating, 202));
    await expect(api.approvePlan('s/1', 'plan/2')).resolves.toEqual(generating);
    expect(calls[0]?.url).toBe('/api/sessions/s%2F1/plans/plan%2F2/approve');
    expect(calls[0]?.init?.method).toBe('POST');
    expect(calls[0]?.init?.body).toBeUndefined();
    expect(calls[0]?.init?.headers).not.toMatchObject({
      'Content-Type': 'application/json',
    });
  });

  test('Should map approve endpoint error envelopes and malformed payloads', async () => {
    const cases = [
      ['session_not_found', 404],
      ['plan_not_found', 404],
      ['plan_not_pending', 409],
      ['turn_in_progress', 409],
      ['publish_in_progress', 409],
      ['session_deleting', 409],
      ['internal_error', 500],
    ] as const;
    for (const [code, status] of cases) {
      const { api } = setupFetch(() =>
        jsonResponse({ error: { code, message: 'server detail' } }, status),
      );
      await expect(api.approvePlan('s1', 'p1')).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code,
        status,
        serverMessage: 'server detail',
      });
    }

    const malformed = setupFetch(() =>
      jsonResponse({ id: 'missing' }, 202),
    ).api;
    await expect(malformed.approvePlan('s1', 'p1')).rejects.toMatchObject({
      code: 'internal_error',
    });

    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(network.api.approvePlan('s1', 'p1')).rejects.toMatchObject({
      code: 'network_error',
      status: 0,
    });
  });
});

describe('Console plan approve token limit error', () => {
  test('Should map plan approve 409 session_token_limit_reached preserving the server message', async () => {
    const serverMessage =
      'This session has reached its 100M token limit. Start a new session to continue.';
    const { api } = setupFetch(() =>
      jsonResponse(
        {
          error: {
            code: 'session_token_limit_reached',
            message: serverMessage,
          },
        },
        409,
      ),
    );
    await expect(api.approvePlan('s1', 'p1')).rejects.toMatchObject({
      name: 'ConsoleApiError',
      code: 'session_token_limit_reached',
      status: 409,
      serverMessage,
      message: serverMessage,
    });
  });
});

const transcriptMarkdown = '# Test Bakery Site\n\n> Session s/1\n';

function transcriptResponse(headers: Record<string, string> = {}): Response {
  return new Response(transcriptMarkdown, {
    status: 200,
    headers: {
      'Content-Type': 'text/markdown; charset=utf-8',
      'Content-Disposition':
        'attachment; filename="aether-11111111-transcript.md"',
      ...headers,
    },
  });
}

describe('Console session rename client', () => {
  test('Should rename a session with PATCH JSON and return the validated session', async () => {
    const renamed = {
      ...session,
      title: 'Renamed app',
      updated_at: '2026-12-20T08:00:00Z',
    };
    const controller = new AbortController();
    const { api, calls } = setupFetch(() => jsonResponse(renamed));
    await expect(
      api.renameSession('s/1', '  Renamed app  ', controller.signal),
    ).resolves.toEqual(renamed);
    expect(calls[0]?.url).toBe('/api/sessions/s%2F1');
    expect(calls[0]?.init?.method).toBe('PATCH');
    expect(calls[0]?.init?.body).toBe(
      JSON.stringify({ title: '  Renamed app  ' }),
    );
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.signal).toBe(controller.signal);
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
      'Content-Type': 'application/json',
    });
  });

  test('Should map rename 400/401/404/409/500, network, abort and malformed payload errors', async () => {
    const cases = [
      [400, 'invalid_request'],
      [401, 'not_authenticated'],
      [404, 'session_not_found'],
      [409, 'session_deleting'],
      [500, 'internal_error'],
    ] as const;
    for (const [status, code] of cases) {
      const { api } = setupFetch(() =>
        jsonResponse({ error: { code, message: 'server detail' } }, status),
      );
      await expect(api.renameSession('s1', 'Title')).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code,
        status,
        serverMessage: 'server detail',
      });
    }

    const malformed = setupFetch(() => jsonResponse({ id: 'missing' })).api;
    await expect(malformed.renameSession('s1', 'Title')).rejects.toMatchObject({
      code: 'internal_error',
    });

    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(
      network.api.renameSession('s1', 'Title'),
    ).rejects.toMatchObject({ code: 'network_error', status: 0 });

    const abortError = new DOMException('Aborted', 'AbortError');
    const aborted = setupFetch(() => {
      throw abortError;
    });
    await expect(aborted.api.renameSession('s1', 'Title')).rejects.toBe(
      abortError,
    );
  });
});

describe('Console transcript export client', () => {
  test('Should fetch the transcript blob with authenticated GET and parsed filename', async () => {
    const controller = new AbortController();
    const { api, calls } = setupFetch(() =>
      transcriptResponse({
        'Content-Disposition':
          "attachment; filename*=UTF-8''custom%20transcript.md",
      }),
    );
    const result = await api.exportSessionTranscript('s/1', controller.signal);
    expect(calls[0]?.url).toBe('/api/sessions/s%2F1/transcript.md');
    expect(calls[0]?.init?.method).toBe('GET');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.signal).toBe(controller.signal);
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'text/markdown',
    });
    expect(result.filename).toBe('custom-transcript.md');
    expect(result.blob).toBeInstanceOf(Blob);
    await expect(result.blob.text()).resolves.toBe(transcriptMarkdown);
  });

  test('Should sanitize Content-Disposition filenames and fall back to the contract name', async () => {
    const cases: {
      headers: Record<string, string>;
      expected: string;
    }[] = [
      {
        headers: { 'Content-Disposition': 'attachment; filename="report.md"' },
        expected: 'report.md',
      },
      {
        headers: {
          'Content-Disposition': 'attachment; filename="../../evil.md"',
        },
        expected: 'evil.md',
      },
      {
        headers: { 'Content-Disposition': 'attachment; filename="CON.md"' },
        expected: 'aether-11111111-transcript.md',
      },
      {
        headers: {
          'Content-Disposition':
            "attachment; filename*=UTF-8''%E6%8A%A5%E5%91%8A.md",
        },
        expected: 'aether-11111111-transcript.md',
      },
      {
        headers: {},
        expected: 'aether-11111111-transcript.md',
      },
    ];
    for (const testCase of cases) {
      const { api } = setupFetch(() => transcriptResponse(testCase.headers));
      const result = await api.exportSessionTranscript(
        '11111111-1111-4111-8111-111111111111',
      );
      expect(result.filename).toBe(testCase.expected);
    }
  });

  test('Should map transcript export errors and reject malformed or empty responses', async () => {
    for (const [status, code] of [
      [401, 'not_authenticated'],
      [404, 'session_not_found'],
      [500, 'internal_error'],
    ] as const) {
      const { api } = setupFetch(() =>
        jsonResponse({ error: { code, message: 'server detail' } }, status),
      );
      await expect(api.exportSessionTranscript('s1')).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code,
        status,
        serverMessage: 'server detail',
      });
    }

    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(
      network.api.exportSessionTranscript('s1'),
    ).rejects.toMatchObject({ code: 'network_error', status: 0 });

    const abortError = new DOMException('Aborted', 'AbortError');
    const aborted = setupFetch(() => {
      throw abortError;
    });
    await expect(aborted.api.exportSessionTranscript('s1')).rejects.toBe(
      abortError,
    );

    const wrongContentType = setupFetch(
      () =>
        new Response(transcriptMarkdown, {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
    );
    await expect(
      wrongContentType.api.exportSessionTranscript('s1'),
    ).rejects.toMatchObject({ code: 'internal_error' });

    const emptyBlob = setupFetch(
      () =>
        new Response('', {
          status: 200,
          headers: { 'Content-Type': 'text/markdown; charset=utf-8' },
        }),
    );
    await expect(
      emptyBlob.api.exportSessionTranscript('s1'),
    ).rejects.toMatchObject({ code: 'internal_error' });
  });
});

describe('Console rename and transcript 401 notifications', () => {
  test('Should notify unauthorized listeners on rename and transcript 401s', async () => {
    const events: string[] = [];
    const unregister = setUnauthorizedHandler(() =>
      events.push('unauthorized'),
    );
    const unauthorized = () =>
      jsonResponse(
        {
          error: {
            code: 'not_authenticated',
            message: 'Authentication required.',
          },
        },
        401,
      );

    const rename = setupFetch(unauthorized);
    await expect(rename.api.renameSession('s1', 'Title')).rejects.toMatchObject(
      { status: 401, code: 'not_authenticated' },
    );

    const transcript = setupFetch(unauthorized);
    await expect(
      transcript.api.exportSessionTranscript('s1'),
    ).rejects.toMatchObject({ status: 401, code: 'not_authenticated' });

    expect(events).toEqual(['unauthorized', 'unauthorized']);
    unregister();
  });
});

describe('Transcript export filename helpers', () => {
  test('Should derive the contract fallback filename from the session id', () => {
    expect(
      transcriptFallbackFilename('11111111-1111-4111-8111-111111111111'),
    ).toBe('aether-11111111-transcript.md');
    expect(
      transcriptFallbackFilename('ABCDEF01-1111-4111-8111-111111111111'),
    ).toBe('aether-abcdef01-transcript.md');
    expect(transcriptFallbackFilename('s/1')).toBe('aether-s1-transcript.md');
    expect(transcriptFallbackFilename('///')).toBe(
      'aether-session-transcript.md',
    );
  });

  test('Should sanitize unsafe transcript filenames into a safe .md basename', () => {
    const fallback = 'aether-11111111-transcript.md';
    expect(sanitizeTranscriptFilename('good-name.md', fallback)).toBe(
      'good-name.md',
    );
    expect(sanitizeTranscriptFilename('REPORT.MD', fallback)).toBe('REPORT.md');
    expect(sanitizeTranscriptFilename('no-extension', fallback)).toBe(
      'no-extension.md',
    );
    expect(sanitizeTranscriptFilename('../../etc/passwd', fallback)).toBe(
      'etc-passwd.md',
    );
    expect(
      sanitizeTranscriptFilename('..\\..\\windows\\evil.md', fallback),
    ).toBe('windows-evil.md');
    expect(sanitizeTranscriptFilename('bad\u0000\nname.md', fallback)).toBe(
      'badname.md',
    );
    expect(sanitizeTranscriptFilename('\u202Ereport.md', fallback)).toBe(
      'report.md',
    );
    expect(sanitizeTranscriptFilename('a<b>c?.md', fallback)).toBe('a-b-c.md');
    expect(sanitizeTranscriptFilename('', fallback)).toBe(fallback);
    expect(sanitizeTranscriptFilename(null, fallback)).toBe(fallback);
    expect(sanitizeTranscriptFilename('..', fallback)).toBe(fallback);
    expect(sanitizeTranscriptFilename('报告.md', fallback)).toBe(fallback);
    for (const reserved of ['CON.md', 'con.md', 'COM1.md', 'NUL.report.md']) {
      expect(sanitizeTranscriptFilename(reserved, fallback)).toBe(fallback);
    }
    const long = sanitizeTranscriptFilename(`${'x'.repeat(200)}.md`, fallback);
    expect(long.length).toBeLessThanOrEqual(120);
    expect(long.endsWith('.md')).toBe(true);
  });

  test('Should resolve transcript filenames from Content-Disposition headers', () => {
    expect(
      resolveTranscriptFilename(
        'attachment; filename="aether-11111111-transcript.md"',
        '11111111-1111-4111-8111-111111111111',
      ),
    ).toBe('aether-11111111-transcript.md');
    expect(
      resolveTranscriptFilename(
        "attachment; filename*=UTF-8''custom%20name.md",
        '11111111-1111-4111-8111-111111111111',
      ),
    ).toBe('custom-name.md');
    expect(
      resolveTranscriptFilename(null, '11111111-1111-4111-8111-111111111111'),
    ).toBe('aether-11111111-transcript.md');
    expect(
      resolveTranscriptFilename(
        'attachment; filename="../../evil.sh"',
        '11111111-1111-4111-8111-111111111111',
      ),
    ).toBe('evil.sh.md');
  });
});

const sampleMediaSha =
  'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855';

const sampleMediaAsset = {
  id: '4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d',
  session_id: 's/1',
  kind: 'image' as const,
  status: 'ready' as const,
  display_name: 'Hero Coffee Pour',
  original_filename: 'hero-coffee.jpg',
  mime_type: 'image/jpeg',
  size_bytes: 1_398_400,
  sha256: sampleMediaSha,
  width: 2400,
  height: 1600,
  duration_ms: null,
  alt_text: 'Barista pouring latte art',
  tags: ['hero', 'coffee'],
  error_code: null,
  error_message: null,
  variants: [
    {
      name: 'thumb' as const,
      mime_type: 'image/webp',
      size_bytes: 24_510,
      width: 480,
      height: 320,
      duration_ms: null,
      content_url:
        '/api/sessions/s%2F1/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=thumb',
    },
  ],
  created_at: '2026-12-30T10:00:00Z',
  updated_at: '2026-12-30T10:00:03Z',
};

describe('Console media assets client and chunked upload', () => {
  test('Should list, get, update, delete assets and build content URLs per contract', async () => {
    const quota = {
      used_bytes: 1_398_400,
      limit_bytes: 314_572_800,
      asset_count: 1,
      max_assets: 100,
    };
    const { api, calls } = setupFetch((url, init) => {
      if (url.includes('/assets/a%2F1') && init?.method === 'PATCH') {
        return jsonResponse({
          ...sampleMediaAsset,
          display_name: 'Updated Hero',
        });
      }
      if (url.includes('/assets/a%2F1') && init?.method === 'DELETE') {
        return jsonResponse({
          deleted: true,
          asset_id: 'a/1',
          still_used_by_published: true,
        });
      }
      if (url.includes('/assets/a%2F1')) {
        return jsonResponse(sampleMediaAsset);
      }
      return jsonResponse({ assets: [sampleMediaAsset], quota });
    });

    await expect(
      api.listSessionAssets('s/1', { kind: 'image', status: 'ready' }),
    ).resolves.toEqual({ assets: [sampleMediaAsset], quota });
    expect(calls[0]?.url).toBe(
      '/api/sessions/s%2F1/assets?kind=image&status=ready',
    );

    await expect(api.getSessionAsset('s/1', 'a/1')).resolves.toEqual(
      sampleMediaAsset,
    );
    await expect(
      api.updateSessionAsset('s/1', 'a/1', {
        display_name: 'Updated Hero',
        tags: ['hero'],
      }),
    ).resolves.toMatchObject({ display_name: 'Updated Hero' });
    await expect(api.deleteSessionAsset('s/1', 'a/1')).resolves.toEqual({
      deleted: true,
      asset_id: 'a/1',
      still_used_by_published: true,
    });
    expect(api.getSessionAssetContentUrl('s/1', 'a/1', 'poster')).toBe(
      '/api/sessions/s%2F1/assets/a%2F1/content?variant=poster',
    );
  });

  test('Should slice files by server part_size_bytes, stream octet-stream parts, report byte progress and accept 201 or 202', async () => {
    const fileBytes = new Uint8Array(10);
    fileBytes.fill(0x41);
    const file = new File([fileBytes], 'banner.png', { type: 'image/png' });
    const receivedParts: {
      partNo: number;
      contentType: string;
      size: number;
    }[] = [];
    const progressEvents: number[] = [];

    const { api, calls } = setupFetch(async (url, init) => {
      if (url.endsWith('/uploads') && init?.method === 'POST') {
        return jsonResponse(
          {
            upload_id: 'up-1',
            asset_id: sampleMediaAsset.id,
            part_size_bytes: 4,
            max_parts: 3,
            expires_at: '2026-12-30T11:00:00Z',
          },
          201,
        );
      }
      if (url.includes('/parts/') && init?.method === 'PUT') {
        const partNo = Number(url.split('/parts/')[1]);
        const headers = new Headers(init.headers);
        const bodyBlob = init.body as Blob;
        receivedParts.push({
          partNo,
          contentType: headers.get('Content-Type') ?? '',
          size: bodyBlob.size,
        });
        return jsonResponse({
          part_no: partNo,
          size_bytes: bodyBlob.size,
          sha256: sampleMediaSha,
        });
      }
      if (url.endsWith('/complete') && init?.method === 'POST') {
        return jsonResponse(
          { ...sampleMediaAsset, status: 'processing', variants: [] },
          202,
        );
      }
      return jsonResponse({}, 404);
    });

    const result = await api.uploadSessionAsset('s1', file, {
      onProgress: (p) => progressEvents.push(p.uploadedBytes),
    });

    expect(result.status).toBe('processing');
    expect(receivedParts).toEqual([
      { partNo: 1, contentType: 'application/octet-stream', size: 4 },
      { partNo: 2, contentType: 'application/octet-stream', size: 4 },
      { partNo: 3, contentType: 'application/octet-stream', size: 2 },
    ]);
    expect(progressEvents).toContain(4);
    expect(progressEvents).toContain(8);
    expect(progressEvents).toContain(10);
    const completeCall = calls.find((c) => c.url.endsWith('/complete'));
    expect(JSON.parse(String(completeCall?.init?.body))).toEqual({
      parts: [
        { part_no: 1, sha256: sampleMediaSha },
        { part_no: 2, sha256: sampleMediaSha },
        { part_no: 3, sha256: sampleMediaSha },
      ],
    });
  });

  test('Should cancel upload via DELETE /uploads/{upload_id} when AbortSignal fires', async () => {
    const file = new File([new Uint8Array(12)], 'photo.jpg', {
      type: 'image/jpeg',
    });
    const controller = new AbortController();
    let deleteCalled = false;

    const { api } = setupFetch((url, init) => {
      if (url.endsWith('/uploads') && init?.method === 'POST') {
        return jsonResponse(
          {
            upload_id: 'up-cancel',
            asset_id: sampleMediaAsset.id,
            part_size_bytes: 4,
            max_parts: 3,
            expires_at: '2026-12-30T11:00:00Z',
          },
          201,
        );
      }
      if (url.endsWith('/parts/1') && init?.method === 'PUT') {
        controller.abort();
        return jsonResponse({
          part_no: 1,
          size_bytes: 4,
          sha256: sampleMediaSha,
        });
      }
      if (url.endsWith('/uploads/up-cancel') && init?.method === 'DELETE') {
        deleteCalled = true;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({}, 404);
    });

    await expect(
      api.uploadSessionAsset('s1', file, { signal: controller.signal }),
    ).rejects.toMatchObject({ name: 'AbortError' });
    expect(deleteCalled).toBe(true);
  });

  test('Should pre-reject SVG client-side without fetching and map contract error codes', async () => {
    const { api: svgApi, calls } = setupFetch(() => jsonResponse({}));
    const svgFile = new File(['<svg></svg>'], 'icon.svg', {
      type: 'image/svg+xml',
    });
    await expect(
      svgApi.uploadSessionAsset('s1', svgFile),
    ).rejects.toMatchObject({
      code: 'unsupported_media_type',
    });
    expect(calls).toHaveLength(0);

    const errorCases = [
      [413, 'payload_too_large'],
      [415, 'unsupported_media_type'],
      [409, 'asset_quota_exceeded'],
      [409, 'session_deleting'],
      [422, 'media_validation_failed'],
      [507, 'insufficient_storage'],
      [429, 'rate_limited'],
    ] as const;
    const validFile = new File([new Uint8Array(8)], 'ok.png', {
      type: 'image/png',
    });
    for (const [status, code] of errorCases) {
      const { api } = setupFetch(() =>
        jsonResponse({ error: { code, message: `Server ${code}` } }, status),
      );
      await expect(
        api.uploadSessionAsset('s1', validFile),
      ).rejects.toMatchObject({
        name: 'ConsoleApiError',
        status,
        code,
        serverMessage: `Server ${code}`,
      });
    }
  });

  test('Should notify unauthorized handler on 401 part uploads', async () => {
    const events: string[] = [];
    const unregister = setUnauthorizedHandler(() => events.push('unauth'));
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
    await expect(
      api.uploadSessionAssetPart('s1', 'up-1', 1, new Uint8Array(4)),
    ).rejects.toMatchObject({ status: 401, code: 'not_authenticated' });
    expect(events).toEqual(['unauth']);
    unregister();
  });

  test('Should abort open server upload on post-init non-abort failures to prevent quota leaks, while skipping redundant aborts', async () => {
    const file = new File([new Uint8Array(8)], 'quota-safe.png', {
      type: 'image/png',
    });

    // 1. PUT part fails with 507 insufficient_storage -> DELETE /uploads/{id} called
    let abortedOnPart507 = false;
    const part507 = setupFetch((url, init) => {
      if (url.endsWith('/uploads') && init?.method === 'POST') {
        return jsonResponse(
          {
            upload_id: 'up-507',
            asset_id: sampleMediaAsset.id,
            part_size_bytes: 4,
            max_parts: 2,
            expires_at: '2026-12-30T11:00:00Z',
          },
          201,
        );
      }
      if (url.endsWith('/parts/1') && init?.method === 'PUT') {
        return jsonResponse(
          {
            error: {
              code: 'insufficient_storage',
              message: 'Disk full.',
            },
          },
          507,
        );
      }
      if (url.endsWith('/uploads/up-507') && init?.method === 'DELETE') {
        abortedOnPart507 = true;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({}, 404);
    });
    await expect(
      part507.api.uploadSessionAsset('s1', file),
    ).rejects.toMatchObject({ status: 507, code: 'insufficient_storage' });
    expect(abortedOnPart507).toBe(true);

    // 2. Complete fails with 409 upload_incomplete -> DELETE /uploads/{id} called
    let abortedOnComplete409 = false;
    const complete409 = setupFetch((url, init) => {
      if (url.endsWith('/uploads') && init?.method === 'POST') {
        return jsonResponse(
          {
            upload_id: 'up-409',
            asset_id: sampleMediaAsset.id,
            part_size_bytes: 8,
            max_parts: 1,
            expires_at: '2026-12-30T11:00:00Z',
          },
          201,
        );
      }
      if (url.endsWith('/parts/1') && init?.method === 'PUT') {
        return jsonResponse({
          part_no: 1,
          size_bytes: 8,
          sha256: sampleMediaSha,
        });
      }
      if (url.endsWith('/complete') && init?.method === 'POST') {
        return jsonResponse(
          {
            error: { code: 'upload_incomplete', message: 'Checksum mismatch' },
          },
          409,
        );
      }
      if (url.endsWith('/uploads/up-409') && init?.method === 'DELETE') {
        abortedOnComplete409 = true;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({}, 404);
    });
    await expect(
      complete409.api.uploadSessionAsset('s1', file),
    ).rejects.toMatchObject({ status: 409, code: 'upload_incomplete' });
    expect(abortedOnComplete409).toBe(true);

    // 3. PUT fails with 409 session_deleting -> should NOT send DELETE
    let abortedOnDeleting = false;
    const deleting409 = setupFetch((url, init) => {
      if (url.endsWith('/uploads') && init?.method === 'POST') {
        return jsonResponse(
          {
            upload_id: 'up-del',
            asset_id: sampleMediaAsset.id,
            part_size_bytes: 8,
            max_parts: 1,
            expires_at: '2026-12-30T11:00:00Z',
          },
          201,
        );
      }
      if (url.endsWith('/parts/1') && init?.method === 'PUT') {
        return jsonResponse(
          { error: { code: 'session_deleting', message: 'Deleting.' } },
          409,
        );
      }
      if (url.endsWith('/uploads/up-del') && init?.method === 'DELETE') {
        abortedOnDeleting = true;
        return new Response(null, { status: 204 });
      }
      return jsonResponse({}, 404);
    });
    await expect(
      deleting409.api.uploadSessionAsset('s1', file),
    ).rejects.toMatchObject({ status: 409, code: 'session_deleting' });
    expect(abortedOnDeleting).toBe(false);
  });
});
