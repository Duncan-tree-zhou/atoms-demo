import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import type { UsageSessionsResponse } from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import { configureMockAdmin, seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  configUrl,
  makeProviderUsage,
  makeSession,
  makeSessionRouteConfig,
  makeSessionUsage,
  makeUsageSessionsResponse,
  OTHER_SESSION_ID,
  publishedUrl,
  SESSION_ID,
  sessionsUrl,
  usageUrl,
  worker,
} from '@/test/console-test-utils';
import { renderRoutes, renderWithProviders } from '@/test/render';
import AdminPage from './AdminPage';

const errorEnvelope = (status: number, code: string, message: string) =>
  HttpResponse.json(
    { error: { code, message } },
    { status, headers: { 'Cache-Control': 'no-store' } },
  );

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const originalVisibility = Object.getOwnPropertyDescriptor(
  Document.prototype,
  'visibilityState',
);

function setDocumentVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', {
    configurable: true,
    get: () => state,
  });
  document.dispatchEvent(new Event('visibilitychange'));
}

function restoreDocumentVisibility() {
  if (originalVisibility) {
    Object.defineProperty(document, 'visibilityState', originalVisibility);
  } else {
    Reflect.deleteProperty(document, 'visibilityState');
  }
}

function sessionCard(title: string): HTMLElement {
  const heading = screen.getByRole('heading', { name: title });
  const card = heading.closest('li');
  if (!card) throw new Error(`No session card for ${title}`);
  return card;
}

beforeEach(async () => {
  await page.viewport(1280, 900);
  setDocumentVisibility('visible');
});

afterEach(() => {
  vi.useRealTimers();
  restoreDocumentVisibility();
});

afterAll(async () => {
  restoreDocumentVisibility();
  await page.viewport(1280, 800);
});

describe('Admin console page', () => {
  test('Should render sessions, custom routes, provider-aware usage and safe links', async () => {
    const shop = makeSession({
      id: SESSION_ID,
      title: 'Shop app',
      status: 'idle',
      published_url: publishedUrl(SESSION_ID),
      updated_at: '2026-12-20T09:00:00Z',
    });
    const fresh = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Fresh app',
      status: 'delete_ready',
      published_url: null,
      updated_at: '2026-12-20T08:00:00Z',
    });
    configureMockAdmin({ providers: ['deepseek', 'future-provider'] });
    seedMockSession({
      session: shop,
      routeNames: ['my-shop', 'landing'],
      usage: {
        by_provider: [
          makeProviderUsage({
            provider: 'deepseek',
            input_tokens: 1_250_000,
            output_tokens: 750_000,
            cached_input_tokens: 400_000,
            total_tokens: 2_000_000,
            request_count: 1234,
            last_used_at: '2026-12-20T08:00:00Z',
          }),
          makeProviderUsage({
            provider: 'future-provider',
            input_tokens: 50,
            output_tokens: 25,
            cached_input_tokens: 0,
            total_tokens: 75,
            request_count: 2,
            last_used_at: '2026-12-19T07:30:00Z',
          }),
        ],
      },
    });
    seedMockSession({ session: fresh });

    renderRoutes(createRoutes, { route: '/admin' });

    expect(screen.getByText('Loading sessions…')).toBeInTheDocument();
    expect(screen.getByText('Loading token usage…')).toBeInTheDocument();

    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Sessions' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Token usage' }),
    ).toBeInTheDocument();
    expect(await screen.findByText('Shop app')).toBeInTheDocument();
    expect(screen.getByText('Fresh app')).toBeInTheDocument();
    expect(
      await screen.findByText(
        'Configured providers: DeepSeek, Future-provider',
      ),
    ).toBeInTheDocument();

    const shopCard = sessionCard('Shop app');
    expect(within(shopCard).getByText('Idle')).toBeInTheDocument();
    expect(
      within(shopCard).getByRole('link', {
        name: /Open published site for Shop app/,
      }),
    ).toHaveAttribute('href', publishedUrl(SESSION_ID));
    expect(
      await within(shopCard).findByText('2 custom routes'),
    ).toBeInTheDocument();
    expect(within(shopCard).getByText('/p/my-shop/')).toBeInTheDocument();
    expect(within(shopCard).getByText('/p/landing/')).toBeInTheDocument();
    expect(
      within(shopCard).getByRole('link', {
        name: 'Manage routes for Shop app',
      }),
    ).toHaveAttribute('href', `/admin/sessions/${SESSION_ID}`);

    const freshCard = sessionCard('Fresh app');
    expect(within(freshCard).getByText('Ready to delete')).toBeInTheDocument();
    expect(within(freshCard).getByText('Not published')).toBeInTheDocument();
    expect(
      await within(freshCard).findByText('0 custom routes'),
    ).toBeInTheDocument();

    const shopUsage = (
      await screen.findByRole('heading', { name: 'Token usage for Shop app' })
    ).closest('li');
    expect(shopUsage).not.toBeNull();
    if (!shopUsage) throw new Error('Missing usage card');
    expect(within(shopUsage).getByText('2,000,075')).toBeInTheDocument();
    expect(within(shopUsage).getByText('1,250,050')).toBeInTheDocument();
    expect(within(shopUsage).getByText('750,025')).toBeInTheDocument();
    expect(within(shopUsage).getAllByText('400,000').length).toBeGreaterThan(0);
    expect(within(shopUsage).getByText('1,236')).toBeInTheDocument();
    const deepseekRow = within(shopUsage).getByText('DeepSeek').closest('tr');
    expect(deepseekRow).not.toBeNull();
    if (!deepseekRow) throw new Error('Missing DeepSeek row');
    expect(within(deepseekRow).getByText('2,000,000')).toBeInTheDocument();
    expect(within(deepseekRow).getByText('1,250,000')).toBeInTheDocument();
    expect(within(deepseekRow).getByText('750,000')).toBeInTheDocument();
    expect(within(deepseekRow).getByText('400,000')).toBeInTheDocument();
    expect(within(deepseekRow).getByText('1,234')).toBeInTheDocument();
    const futureRow = within(shopUsage)
      .getByText('Future-provider')
      .closest('tr');
    expect(futureRow).not.toBeNull();
    if (!futureRow) throw new Error('Missing future-provider row');
    expect(within(futureRow).getByText('75')).toBeInTheDocument();
    expect(
      within(shopUsage).getAllByText('Dec 20, 2026, 8:00 AM UTC').length,
    ).toBeGreaterThan(0);
    expect(within(shopUsage).getByText('DeepSeek')).toBeInTheDocument();
    expect(within(shopUsage).getByText('Future-provider')).toBeInTheDocument();
    expect(within(shopUsage).getAllByRole('row')).toHaveLength(3);

    const freshUsage = (
      await screen.findByRole('heading', { name: 'Token usage for Fresh app' })
    ).closest('li');
    expect(freshUsage).not.toBeNull();
    if (!freshUsage) throw new Error('Missing usage card');
    expect(
      within(freshUsage).getByText('No token usage yet'),
    ).toBeInTheDocument();
    expect(within(freshUsage).getByText('Never')).toBeInTheDocument();
    expect(within(freshUsage).getAllByText('0')).toHaveLength(5);
  });

  test('Should show empty states and keep unsafe URLs as plain text', async () => {
    renderRoutes(createRoutes, { route: '/admin' });
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(await screen.findByText('No token usage yet')).toBeInTheDocument();
    expect(
      await screen.findByText('Configured providers: DeepSeek'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled();

    const unsafe = makeSession({
      id: SESSION_ID,
      title: '<img src=x onerror=alert(1)>',
      published_url: 'javascript:alert(1)',
    });
    seedMockSession({ session: unsafe });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(
      await screen.findByText('<img src=x onerror=alert(1)>'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('link', { name: /Open published/ }),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Not published')).toBeInTheDocument();
  });

  test('Should keep sessions and usage independent when each request fails and recover on Retry', async () => {
    const session = makeSession({ id: SESSION_ID, title: 'Retry app' });
    seedMockSession({
      session,
      usage: {
        by_provider: [makeProviderUsage({ provider: 'deepseek' })],
      },
    });
    let sessionCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => {
        sessionCalls += 1;
        if (sessionCalls === 1) {
          return errorEnvelope(500, 'internal_error', 'Internal server error.');
        }
        return HttpResponse.json({ sessions: [session], limit: 10 });
      }),
    );
    const view = renderRoutes(createRoutes, { route: '/admin' });
    expect(
      await screen.findByRole('heading', {
        name: `Token usage for ${SESSION_ID}`,
      }),
    ).toBeInTheDocument();
    expect(
      await screen.findByText('Could not load sessions'),
    ).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(
      screen.getByRole('button', { name: 'Retry loading sessions' }),
    );
    expect(await screen.findByText('Retry app')).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: 'Token usage for Retry app' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('Could not load sessions'),
    ).not.toBeInTheDocument();
    expect(sessionCalls).toBe(2);
    view.unmount();

    worker.resetHandlers();
    let usageCalls = 0;
    worker.use(
      http.get(usageUrl, () => {
        usageCalls += 1;
        if (usageCalls === 1) {
          return errorEnvelope(500, 'internal_error', 'Usage failed.');
        }
        return HttpResponse.json(
          makeUsageSessionsResponse({
            sessions: [
              makeSessionUsage({
                session_id: session.id,
                by_provider: [makeProviderUsage({ provider: 'deepseek' })],
              }),
            ],
          }),
        );
      }),
    );
    const usageView = renderRoutes(createRoutes, { route: '/admin' });
    expect(await screen.findByText('Retry app')).toBeInTheDocument();
    expect(
      await screen.findByText('Could not load token usage'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('link', { name: 'Manage routes for Retry app' }),
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole('button', { name: 'Retry loading token usage' }),
    );
    expect(
      await screen.findByRole('heading', { name: 'Token usage for Retry app' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('Could not load token usage'),
    ).not.toBeInTheDocument();
    expect(usageCalls).toBe(2);
    usageView.unmount();
  });

  test('Should keep the page working when one session config fails', async () => {
    const first = makeSession({
      id: SESSION_ID,
      title: 'Config error app',
      updated_at: '2026-12-20T09:00:00Z',
    });
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Healthy config app',
      updated_at: '2026-12-20T08:00:00Z',
    });
    seedMockSession({
      session: first,
      usage: { by_provider: [makeProviderUsage({ provider: 'deepseek' })] },
    });
    seedMockSession({
      session: second,
      routeNames: ['healthy-shop'],
      usage: { by_provider: [makeProviderUsage({ provider: 'deepseek' })] },
    });
    worker.use(
      http.get(configUrl(SESSION_ID), () =>
        errorEnvelope(500, 'internal_error', 'Config failed.'),
      ),
    );
    renderRoutes(createRoutes, { route: '/admin' });

    expect(await screen.findByText('Healthy config app')).toBeInTheDocument();
    expect(screen.getByText('Config error app')).toBeInTheDocument();
    expect(
      await screen.findByText('Could not load custom routes.'),
    ).toBeInTheDocument();
    expect(await screen.findByText('1 custom route')).toBeInTheDocument();
    expect(screen.getByText('/p/healthy-shop/')).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', {
        name: 'Token usage for Config error app',
      }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', {
        name: 'Token usage for Healthy config app',
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('link', { name: 'Manage routes for Config error app' }),
    ).toHaveAttribute('href', `/admin/sessions/${SESSION_ID}`);
  });

  test('Should auto-refresh every 10s while visible, avoid overlaps, pause hidden and resume', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
    vi.setSystemTime(new Date('2026-12-20T08:15:00Z'));
    const session = makeSession({ id: SESSION_ID, title: 'Poll app' });
    const config = makeSessionRouteConfig({ session_id: SESSION_ID });
    let usageCalls = 0;
    let listCalls = 0;
    let configCalls = 0;
    const pendingSecond = deferred<UsageSessionsResponse>();
    const listSessions = vi
      .fn<ConsoleApi['listSessions']>()
      .mockImplementation(async () => {
        listCalls += 1;
        return { sessions: [session], limit: 10 };
      });
    const getSessionConfig = vi
      .fn<ConsoleApi['getSessionConfig']>()
      .mockImplementation(async () => {
        configCalls += 1;
        return config;
      });
    const getUsageSessions = vi
      .fn<ConsoleApi['getUsageSessions']>()
      .mockImplementation(() => {
        usageCalls += 1;
        if (usageCalls === 1) {
          return Promise.resolve(
            makeUsageSessionsResponse({
              sessions: [
                makeSessionUsage({
                  session_id: SESSION_ID,
                  by_provider: [makeProviderUsage({ total_tokens: 100 })],
                  total_tokens: 100,
                }),
              ],
            }),
          );
        }
        if (usageCalls === 2) return pendingSecond.promise;
        return Promise.resolve(
          makeUsageSessionsResponse({
            sessions: [
              makeSessionUsage({
                session_id: SESSION_ID,
                by_provider: [makeProviderUsage({ total_tokens: 300 })],
                total_tokens: 300,
              }),
            ],
          }),
        );
      });
    const api: ConsoleApi = {
      ...consoleApi,
      listSessions,
      getUsageSessions,
      getSessionConfig,
    };
    renderWithProviders(<AdminPage api={api} />);

    expect((await screen.findAllByText('100')).length).toBeGreaterThan(0);
    expect(listCalls).toBe(1);
    expect(usageCalls).toBe(1);
    expect(configCalls).toBe(1);

    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(usageCalls).toBe(2);
    expect(screen.getByText('Refreshing…')).toBeInTheDocument();
    expect(screen.getAllByText('100').length).toBeGreaterThan(0);

    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(usageCalls).toBe(2);

    await act(async () => {
      pendingSecond.resolve(
        makeUsageSessionsResponse({
          sessions: [
            makeSessionUsage({
              session_id: SESSION_ID,
              by_provider: [makeProviderUsage({ total_tokens: 250 })],
              total_tokens: 250,
            }),
          ],
        }),
      );
    });
    expect((await screen.findAllByText('250')).length).toBeGreaterThan(0);
    expect(screen.queryByText('Refreshing…')).not.toBeInTheDocument();

    await act(async () => {
      setDocumentVisibility('hidden');
    });
    expect(
      screen.getByText(/Auto-refresh paused while hidden/),
    ).toBeInTheDocument();
    await act(async () => {
      vi.advanceTimersByTime(20_000);
    });
    expect(usageCalls).toBe(2);

    await act(async () => {
      setDocumentVisibility('visible');
    });
    expect((await screen.findAllByText('300')).length).toBeGreaterThan(0);
    expect(usageCalls).toBe(3);
    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(usageCalls).toBe(4);

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    });
    await waitFor(() => expect(usageCalls).toBe(5));
  });

  test('Should keep last good data and show a refresh warning when a refresh fails', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
    vi.setSystemTime(new Date('2026-12-20T08:15:00Z'));
    const session = makeSession({ id: SESSION_ID, title: 'Stale app' });
    const config = makeSessionRouteConfig({ session_id: SESSION_ID });
    let usageCalls = 0;
    const listSessions = vi
      .fn<ConsoleApi['listSessions']>()
      .mockResolvedValue({ sessions: [session], limit: 10 });
    const getSessionConfig = vi
      .fn<ConsoleApi['getSessionConfig']>()
      .mockResolvedValue(config);
    const getUsageSessions = vi
      .fn<ConsoleApi['getUsageSessions']>()
      .mockImplementation(async () => {
        usageCalls += 1;
        if (usageCalls === 1) {
          return makeUsageSessionsResponse({
            sessions: [
              makeSessionUsage({
                session_id: SESSION_ID,
                by_provider: [makeProviderUsage({ total_tokens: 90 })],
                total_tokens: 90,
              }),
            ],
          });
        }
        if (usageCalls === 2) {
          throw new Error('offline refresh');
        }
        return makeUsageSessionsResponse({
          sessions: [
            makeSessionUsage({
              session_id: SESSION_ID,
              by_provider: [makeProviderUsage({ total_tokens: 200 })],
              total_tokens: 200,
            }),
          ],
        });
      });
    const api: ConsoleApi = {
      ...consoleApi,
      listSessions,
      getUsageSessions,
      getSessionConfig,
    };
    renderWithProviders(<AdminPage api={api} />);
    expect((await screen.findAllByText('90')).length).toBeGreaterThan(0);

    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(
      await screen.findByText('Could not refresh token usage'),
    ).toBeInTheDocument();
    expect(screen.getAllByText('90').length).toBeGreaterThan(0);
    expect(screen.queryByText('Refreshing…')).not.toBeInTheDocument();

    await act(async () => {
      fireEvent.click(
        screen.getByRole('button', { name: 'Retry refreshing token usage' }),
      );
    });
    expect((await screen.findAllByText('200')).length).toBeGreaterThan(0);
    expect(
      screen.queryByText('Could not refresh token usage'),
    ).not.toBeInTheDocument();
  });

  test('Should abort in-flight admin requests on unmount', async () => {
    const session = makeSession({ id: SESSION_ID, title: 'Abort app' });
    const listSignal = deferred<{
      sessions: ReturnType<typeof makeSession>[];
      limit: number;
    }>();
    const usageSignal = deferred<UsageSessionsResponse>();
    const configSignal = deferred<ReturnType<typeof makeSessionRouteConfig>>();
    const signals: AbortSignal[] = [];
    let configStarted = false;
    const api: ConsoleApi = {
      ...consoleApi,
      listSessions: (signal?: AbortSignal) => {
        if (signal) signals.push(signal);
        return listSignal.promise;
      },
      getUsageSessions: (signal?: AbortSignal) => {
        if (signal) signals.push(signal);
        return usageSignal.promise;
      },
      getSessionConfig: (_id: string, signal?: AbortSignal) => {
        if (signal) signals.push(signal);
        configStarted = true;
        return configSignal.promise;
      },
    };
    const { unmount } = renderWithProviders(<AdminPage api={api} />);
    await act(async () => {
      listSignal.resolve({ sessions: [session], limit: 10 });
    });
    await waitFor(() => expect(configStarted).toBe(true));
    expect(signals.length).toBeGreaterThanOrEqual(3);
    unmount();
    expect(signals.every((signal) => signal.aborted)).toBe(true);
    await act(async () => {
      configSignal.resolve(makeSessionRouteConfig({ session_id: SESSION_ID }));
      usageSignal.resolve(makeUsageSessionsResponse());
    });
  });

  test('Should expose accessible keyboard-operable navigation and no mobile overflow', async () => {
    await page.viewport(390, 844);
    const session = makeSession({
      id: SESSION_ID,
      title:
        'Very long session title that should wrap without horizontal overflow on small screens',
      published_url: publishedUrl(SESSION_ID),
    });
    seedMockSession({
      session,
      routeNames: ['long-route-alias-name'],
      usage: { by_provider: [makeProviderUsage({ provider: 'deepseek' })] },
    });
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/admin' });
    expect(await screen.findByText(session.title)).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', {
        name: `Token usage for ${session.title}`,
      }),
    ).toBeInTheDocument();

    const chatLink = screen.getByRole('link', { name: 'Chat console' });
    const adminLink = screen.getByRole('link', { name: 'Admin console' });
    expect(adminLink).toHaveAttribute('aria-current', 'page');
    expect(adminLink.className).toContain('focus-visible:ring');
    chatLink.focus();
    expect(chatLink).toHaveFocus();
    await user.click(chatLink);
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();

    await user.click(
      await screen.findByRole('link', { name: 'Admin console' }),
    );
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should redirect to login with the admin path when admin requests return 401', async () => {
    worker.use(
      http.get(sessionsUrl, () =>
        errorEnvelope(401, 'not_authenticated', 'Authentication required.'),
      ),
    );
    const { router } = renderRoutes(createRoutes, {
      route: '/admin?view=usage',
    });
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2Fadmin%3Fview%3Dusage');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(
      screen.queryByText('Could not load sessions'),
    ).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('not_authenticated');
  });
});
