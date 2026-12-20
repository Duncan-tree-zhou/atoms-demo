import {
  bumpAuthEpoch,
  currentAuthEpoch,
  setUnauthorizedHandler,
} from '@/features/auth/auth-session';
import { makeSiteShareKit } from '@/test/fixtures';
import { createConsoleApi } from './api';

const SESSION_ID = '11111111-1111-4111-8111-111111111111';

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

const errorEnvelope = (status: number, code: string, message: string) =>
  jsonResponse({ error: { code, message } }, status);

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

const unauthorized = () =>
  jsonResponse(
    {
      error: { code: 'not_authenticated', message: 'Authentication required.' },
    },
    401,
  );

describe('Share kit REST client methods', () => {
  test('fetches and parses the share kit with no-store caching, credentials and an abort signal', async () => {
    const controller = new AbortController();
    const payload = makeSiteShareKit({ session_id: SESSION_ID });
    const { api, calls } = setupFetch(() => jsonResponse(payload));
    await expect(
      api.getSessionShare(SESSION_ID, { signal: controller.signal }),
    ).resolves.toEqual(payload);
    expect(calls[0]?.url).toBe(`/api/sessions/${SESSION_ID}/share`);
    expect(calls[0]?.init?.method).toBeUndefined();
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.signal).toBe(controller.signal);
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
    });
  });

  test('applies title and session-id fallbacks from options while parsing the share kit', async () => {
    const { api } = setupFetch(() =>
      jsonResponse({ published: false, title: '', urls: [] }),
    );
    await expect(
      api.getSessionShare('s/1', { fallbackTitle: 'Session title' }),
    ).resolves.toEqual({
      session_id: 's/1',
      published: false,
      title: 'Session title',
      description: null,
      image_url: null,
      favicon_url: null,
      published_at: null,
      urls: [],
    });
  });

  test('rejects malformed share payloads and maps share error envelopes', async () => {
    for (const payload of [null, [], 'text']) {
      const { api } = setupFetch(() => jsonResponse(payload));
      await expect(api.getSessionShare(SESSION_ID)).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code: 'internal_error',
        status: 200,
      });
    }
    for (const [status, code] of [
      [404, 'session_not_found'],
      [500, 'internal_error'],
    ] as const) {
      const { api } = setupFetch(() =>
        errorEnvelope(status, code, 'Share server detail.'),
      );
      await expect(api.getSessionShare(SESSION_ID)).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code,
        status,
        serverMessage: 'Share server detail.',
      });
    }
  });

  test('signals unauthorized listeners on share 401s for the current auth epoch', async () => {
    const calls: string[] = [];
    const unregister = setUnauthorizedHandler(() => calls.push('current'));
    const staleEpoch = currentAuthEpoch();
    bumpAuthEpoch();
    const { api } = setupFetch(() => unauthorized());
    await expect(api.getSessionShare(SESSION_ID)).rejects.toMatchObject({
      name: 'ConsoleApiError',
      code: 'not_authenticated',
      status: 401,
    });
    expect(calls).toEqual(['current']);
    unregister();

    const staleCalls: number[] = [];
    const unregisterStale = setUnauthorizedHandler(() =>
      staleCalls.push(staleEpoch),
    );
    await expect(api.getSessionShare(SESSION_ID)).rejects.toMatchObject({
      status: 401,
    });
    expect(staleCalls).toHaveLength(1);
    unregisterStale();
  });

  test('maps share network failures and rethrows aborts', async () => {
    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(network.api.getSessionShare(SESSION_ID)).rejects.toMatchObject(
      {
        code: 'network_error',
        status: 0,
      },
    );

    const abortError = new DOMException('Aborted', 'AbortError');
    const aborted = setupFetch(() => {
      throw abortError;
    });
    await expect(aborted.api.getSessionShare(SESSION_ID)).rejects.toBe(
      abortError,
    );
  });
});

describe('Share QR REST client methods', () => {
  test('fetches PNG QR bytes from the contract URL with route, format, size and auth fetch settings', async () => {
    const controller = new AbortController();
    const png = new Uint8Array([0x89, 0x50, 0x4e, 0x47]);
    const { api, calls } = setupFetch(
      () =>
        new Response(png, {
          status: 200,
          headers: { 'Content-Type': 'image/png' },
        }),
    );
    const blob = await api.getSessionShareQr(SESSION_ID, {
      route: 'petal-pine',
      format: 'png',
      size: 512,
      signal: controller.signal,
    });
    expect(blob.size).toBe(4);
    expect(calls[0]?.url).toBe(
      `/api/sessions/${SESSION_ID}/share/qr?route=petal-pine&format=png&size=512`,
    );
    expect(calls[0]?.init?.method).toBe('GET');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.signal).toBe(controller.signal);
    expect(calls[0]?.init?.headers).toMatchObject({ Accept: 'image/png' });
  });

  test('defaults to PNG 512 with no route and requests SVG with the SVG Accept header', async () => {
    const png = setupFetch(
      () =>
        new Response(new Uint8Array([1]), {
          headers: { 'Content-Type': 'image/png' },
        }),
    );
    await png.api.getSessionShareQr(SESSION_ID);
    expect(png.calls[0]?.url).toBe(
      `/api/sessions/${SESSION_ID}/share/qr?format=png&size=512`,
    );

    const svgText =
      '<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512"></svg>';
    const svg = setupFetch(
      () =>
        new Response(svgText, {
          headers: { 'Content-Type': 'image/svg+xml; charset=utf-8' },
        }),
    );
    const blob = await svg.api.getSessionShareQr(SESSION_ID, {
      route: '  my-shop  ',
      format: 'svg',
      size: 1024,
    });
    expect(svg.calls[0]?.url).toBe(
      `/api/sessions/${SESSION_ID}/share/qr?route=my-shop&format=svg&size=1024`,
    );
    expect(svg.calls[0]?.init?.headers).toMatchObject({
      Accept: 'image/svg+xml',
    });
    expect(await blob.text()).toBe(svgText);
  });

  test('maps QR error envelopes including share_unavailable, 404, 400 and 500', async () => {
    const cases = [
      [
        409,
        'share_unavailable',
        'The published site or selected route is not available.',
        'The published site or selected route is not available.',
      ],
      [404, 'session_not_found', 'Session not found.', null],
      [400, 'invalid_request', 'Invalid format.', null],
      [500, 'internal_error', 'Server error.', null],
    ] as const;
    for (const [status, code, serverMessage, expectedMessage] of cases) {
      const { api } = setupFetch(() =>
        errorEnvelope(status, code, serverMessage),
      );
      await expect(
        api.getSessionShareQr(SESSION_ID, { route: 'missing' }),
      ).rejects.toMatchObject({
        name: 'ConsoleApiError',
        code,
        status,
        serverMessage,
        ...(expectedMessage === null ? {} : { message: expectedMessage }),
      });
    }
  });

  test('signals unauthorized listeners on QR 401s', async () => {
    const calls: string[] = [];
    const unregister = setUnauthorizedHandler(() => calls.push('current'));
    bumpAuthEpoch();
    const { api } = setupFetch(() => unauthorized());
    await expect(
      api.getSessionShareQr(SESSION_ID, { format: 'png' }),
    ).rejects.toMatchObject({
      name: 'ConsoleApiError',
      code: 'not_authenticated',
      status: 401,
    });
    expect(calls).toEqual(['current']);
    unregister();
  });

  test('rejects wrong content types, empty QR bodies and blob read failures as internal errors', async () => {
    const wrongType = setupFetch(
      () =>
        new Response('<html></html>', {
          headers: { 'Content-Type': 'text/html' },
        }),
    );
    await expect(
      wrongType.api.getSessionShareQr(SESSION_ID),
    ).rejects.toMatchObject({ code: 'internal_error' });

    const empty = setupFetch(
      () =>
        new Response(new Uint8Array(), {
          headers: { 'Content-Type': 'image/png' },
        }),
    );
    await expect(empty.api.getSessionShareQr(SESSION_ID)).rejects.toMatchObject(
      { code: 'internal_error' },
    );

    const blobFailure = setupFetch(
      () =>
        ({
          ok: true,
          status: 200,
          headers: new Headers({ 'Content-Type': 'image/png' }),
          blob: () => Promise.reject(new Error('read failed')),
        }) as unknown as Response,
    );
    await expect(
      blobFailure.api.getSessionShareQr(SESSION_ID),
    ).rejects.toMatchObject({ code: 'internal_error' });

    const abortError = new DOMException('Aborted', 'AbortError');
    const abortedBlob = setupFetch(
      () =>
        ({
          ok: true,
          status: 200,
          headers: new Headers({ 'Content-Type': 'image/png' }),
          blob: () => Promise.reject(abortError),
        }) as unknown as Response,
    );
    await expect(abortedBlob.api.getSessionShareQr(SESSION_ID)).rejects.toBe(
      abortError,
    );
  });

  test('maps QR network failures and rethrows aborts', async () => {
    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    });
    await expect(
      network.api.getSessionShareQr(SESSION_ID),
    ).rejects.toMatchObject({ code: 'network_error', status: 0 });

    const abortError = new DOMException('Aborted', 'AbortError');
    const aborted = setupFetch(() => {
      throw abortError;
    });
    await expect(aborted.api.getSessionShareQr(SESSION_ID)).rejects.toBe(
      abortError,
    );
  });
});
