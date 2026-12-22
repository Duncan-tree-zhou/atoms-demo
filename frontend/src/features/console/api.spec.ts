import { createConsoleApi } from './api';
import { ConsoleApiError, SESSION_TOKEN_LIMIT_REACHED_MESSAGE } from './errors';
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

describe('Console message send endpoint', () => {
  test('Should POST a trimmed message body and map HTTP 409 session_token_limit_reached without swallowing the server message', async () => {
    const message = SESSION_TOKEN_LIMIT_REACHED_MESSAGE;
    const { api, calls } = setupFetch(() =>
      jsonResponse({ message: { id: 'm1' } }, 202),
    );
    await expect(
      api.sendMessage('s/1', '  hello there  '),
    ).resolves.toBeUndefined();
    expect(calls[0]?.url).toBe('/api/sessions/s%2F1/messages');
    expect(calls[0]?.init?.method).toBe('POST');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.body).toBe(JSON.stringify({ text: 'hello there' }));
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
      'Content-Type': 'application/json',
    });

    const serverMessage = 'Custom server token limit copy.';
    const limited = setupFetch(() =>
      jsonResponse(
        {
          error: {
            code: 'session_token_limit_reached',
            message: serverMessage,
          },
        },
        409,
      ),
    ).api;
    await expect(limited.sendMessage('s1', 'hello')).rejects.toMatchObject({
      name: 'ConsoleApiError',
      code: 'session_token_limit_reached',
      status: 409,
      serverMessage,
      message: serverMessage,
    });

    const blankMessage = setupFetch(() =>
      jsonResponse(
        {
          error: {
            code: 'session_token_limit_reached',
            message: '',
          },
        },
        409,
      ),
    ).api;
    await expect(blankMessage.sendMessage('s1', 'hello')).rejects.toMatchObject(
      {
        code: 'session_token_limit_reached',
        status: 409,
        message,
      },
    );

    const exact = setupFetch(() =>
      jsonResponse(
        {
          error: {
            code: 'session_token_limit_reached',
            message,
          },
        },
        409,
      ),
    ).api;
    await expect(exact.sendMessage('s1', 'hello')).rejects.toMatchObject({
      code: 'session_token_limit_reached',
      status: 409,
      message,
    });

    const empty = setupFetch(() => jsonResponse({}, 202)).api;
    await expect(empty.sendMessage('s1', '   ')).rejects.toMatchObject({
      code: 'invalid_request',
      status: 0,
    });
  });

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
