import { createConsoleApi } from './api';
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
  test('Should list sessions from the contract endpoint', async () => {
    const { api, calls } = setupFetch(() =>
      jsonResponse({ sessions: [session] }),
    );
    await expect(api.listSessions()).resolves.toEqual([session]);
    expect(calls[0]?.url).toBe('/api/sessions');
    expect(calls[0]?.init?.method).toBeUndefined();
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
});
