import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { useState } from 'react';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { AuthProvider, useAuth } from '@/features/auth/AuthProvider';
import { consoleApi } from '@/features/console/api';
import {
  configureMockAuth,
  MOCK_ADMIN_USER,
  MOCK_FIXTURE_PASSWORD,
  MOCK_FIXTURE_USER,
  seedMockSession,
} from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  adminOverviewUrl,
  authMeUrl,
  connectSocket,
  dataExportCsvUrl,
  installMockWebSocket,
  latestSocket,
  makeSession,
  messagesUrl,
  notificationsUrl,
  OTHER_SESSION_ID,
  sessionsUrl,
  sessionUrl,
  usageUrl,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';

vi.mock('@/features/console/timing', () => ({
  timing: {
    pollIntervalMs: 30,
    reconnectBaseMs: 15,
    reconnectMaxMs: 30,
    copiedFeedbackMs: 30,
  },
  reconnectDelay: (attempt: number) =>
    Math.min(15 * 2 ** Math.max(0, attempt), 30),
}));

const notAuthenticated = () =>
  HttpResponse.json(
    {
      error: { code: 'not_authenticated', message: 'Authentication required.' },
    },
    { status: 401, headers: { 'Cache-Control': 'no-store' } },
  );

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: ReturnType<typeof makeSession>,
) {
  await user.click(
    await screen.findByRole('button', {
      name: new RegExp(`^${session.title}`, 'i'),
    }),
  );
  await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
  const socket = latestSocket();
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return socket;
}

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 800);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Runtime 401 handling', () => {
  test('Should clear state, redirect with current path+search and replace on a sessions list 401 without showing the raw error', async () => {
    worker.use(http.get(sessionsUrl, notAuthenticated));
    const { router } = renderRoutes(createRoutes, {
      route: '/?from=session',
    });

    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(document.title).toBe('登录 | Aether');
    expect(document.documentElement.lang).toBe('zh-Hans');
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2F%3Ffrom%3Dsession');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('Could not load sessions'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Loading sessions…')).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('not_authenticated');
  });

  test('Should redirect on a messages 401 and never open a WebSocket or show the raw error', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Message expiry app' });
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [session], limit: 10 }),
      ),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), notAuthenticated),
    );
    const { router } = renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', { name: /^Message expiry app/ }),
    );

    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2F');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(MockWebSocket.instances).toHaveLength(0);
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('Could not load this session'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Session unavailable')).not.toBeInTheDocument();
  });

  test('Should disconnect the WebSocket and redirect on a Data tab 401 without showing a raw error', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Data expiry app' });
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [session], limit: 10 }),
      ),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
      http.get(`${sessionUrl(session.id)}/data`, notAuthenticated),
    );
    const { router } = renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Data' }));

    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2F');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(socket.closedByClient).toBe(true);
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Could not load data')).not.toBeInTheDocument();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 60));
    });
    expect(MockWebSocket.instances).toHaveLength(1);
  });

  test('Should disconnect the WebSocket and redirect on a notifications 401 without showing a raw error', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Notifications expiry app' });
    seedMockSession({ session, messages: [], turns: [] });
    worker.use(http.get(notificationsUrl(session.id), notAuthenticated));
    const { router } = renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Data' }));
    await user.click(
      await screen.findByRole('button', { name: 'Notifications' }),
    );
    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2F');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(socket.closedByClient).toBe(true);
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('Could not load notification settings'),
    ).not.toBeInTheDocument();
  });

  test('Should disconnect the WebSocket and redirect on an Export CSV 401 without showing a raw error', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Export expiry app' });
    seedMockSession({ session, messages: [], turns: [] });
    worker.use(http.get(dataExportCsvUrl(session.id), notAuthenticated));
    const { router } = renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Data' }));
    await user.click(await screen.findByRole('button', { name: 'Export CSV' }));
    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2F');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(socket.closedByClient).toBe(true);
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Could not export CSV')).not.toBeInTheDocument();
  });

  test('Should redirect on publish and create-session 401s without displaying console errors', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Publish expiry app' });
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [session], limit: 10 }),
      ),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
      http.post(`${sessionUrl(session.id)}/publish`, notAuthenticated),
    );
    const publishView = renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    await user.click(screen.getByRole('button', { name: 'Publish' }));
    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(publishView.router.state.location.pathname).toBe('/login');
    expect(publishView.router.state.location.search).toBe('?next=%2F');
    expect(publishView.router.state.historyAction).toBe('REPLACE');
    expect(socket.closedByClient).toBe(true);
    expect(screen.queryByText('Publish failed')).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    publishView.unmount();

    worker.resetHandlers();
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [], limit: 10 }),
      ),
      http.post(sessionsUrl, notAuthenticated),
    );
    const createView = renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', { name: 'Start a new session' }),
    );
    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(createView.router.state.location.pathname).toBe('/login');
    expect(createView.router.state.location.search).toBe('?next=%2F');
    expect(
      screen.queryByText('Could not create a session'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
  });

  test('Should redirect on staged cleanup and final delete 401s without showing the raw error', async () => {
    const user = userEvent.setup();
    const idle = makeSession({ title: 'Cleanup expiry app' });
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [idle], limit: 10 }),
      ),
      http.get(sessionUrl(idle.id), () => HttpResponse.json(idle)),
      http.get(messagesUrl(idle.id), () => HttpResponse.json({ messages: [] })),
      http.post(`${sessionUrl(idle.id)}/delete`, notAuthenticated),
    );
    const cleanupView = renderRoutes(createRoutes, { route: '/' });
    await openSession(user, idle);
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${idle.title}`,
      }),
    );
    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(cleanupView.router.state.location.pathname).toBe('/login');
    expect(cleanupView.router.state.location.search).toBe('?next=%2F');
    expect(
      screen.queryByRole('dialog', { name: 'Delete session' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    cleanupView.unmount();

    worker.resetHandlers();
    const ready = makeSession({
      title: 'Final delete expiry app',
      status: 'delete_ready',
    });
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [ready], limit: 10 }),
      ),
      http.get(sessionUrl(ready.id), () => HttpResponse.json(ready)),
      http.delete(sessionUrl(ready.id), notAuthenticated),
    );
    const finalView = renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', {
        name: `Delete session ${ready.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    await user.click(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    );
    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(finalView.router.state.location.pathname).toBe('/login');
    expect(finalView.router.state.location.search).toBe('?next=%2F');
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
  });
});

describe('WebSocket auth expiry handling', () => {
  test('Should stop reconnecting and redirect when a selected session WS closes and /me returns 401', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'WS expiry app' });
    let meCalls = 0;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [session], limit: 10 }),
      ),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
      http.get(authMeUrl, () => {
        meCalls += 1;
        return notAuthenticated();
      }),
    );
    const { router } = renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);

    await act(async () => {
      socket.serverClose();
    });
    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2F');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(meCalls).toBe(1);
    expect(socket.readyState).toBe(MockWebSocket.CLOSED);
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 80));
    });
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(meCalls).toBe(1);
  });

  test('Should keep bounded-backoff reconnect when WS close /me returns 200 or a non-401 error', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'WS reconnect app' });
    let meCalls = 0;
    let meStatus = 200;
    let releaseFirstMe: (() => void) | undefined;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [session], limit: 10 }),
      ),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
      http.get(authMeUrl, async () => {
        meCalls += 1;
        if (meStatus === 200) {
          if (meCalls === 1) {
            await new Promise<void>((resolve) => {
              releaseFirstMe = resolve;
            });
          }
          return HttpResponse.json({ user: MOCK_FIXTURE_USER });
        }
        return HttpResponse.json(
          { error: { code: 'internal_error', message: 'Temporary' } },
          { status: 500 },
        );
      }),
    );
    const { router } = renderRoutes(createRoutes, { route: '/' });
    const first = await openSession(user, session);

    await act(async () => {
      first.serverClose();
    });
    expect(await screen.findByText('Reconnecting…')).toBeInTheDocument();
    await waitFor(() => expect(meCalls).toBe(1));
    await waitFor(() => expect(releaseFirstMe).toBeDefined());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 40));
    });
    // No reconnect is scheduled until the /me check resolves.
    expect(MockWebSocket.instances).toHaveLength(1);
    await act(async () => {
      releaseFirstMe?.();
    });
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    const second = latestSocket();
    await connectSocket(second, session);
    expect(await screen.findByText('Connected')).toBeInTheDocument();

    meStatus = 500;
    await act(async () => {
      second.serverClose();
    });
    await waitFor(() => expect(meCalls).toBe(2));
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(3));
    const third = latestSocket();
    await connectSocket(third, session);
    expect(await screen.findByText('Connected')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
  });

  test('Should ignore a pending WS /me check after unmount or cleanup', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'WS unmount app' });
    let releaseMe: (() => void) | undefined;
    let meCalls = 0;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [session], limit: 10 }),
      ),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
      http.get(authMeUrl, async () => {
        meCalls += 1;
        await new Promise<void>((resolve) => {
          releaseMe = resolve;
        });
        return notAuthenticated();
      }),
    );
    const { router, unmount } = renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    await act(async () => {
      socket.serverClose();
    });
    await waitFor(() => expect(meCalls).toBe(1));
    unmount();
    await act(async () => {
      releaseMe?.();
      await new Promise((resolve) => setTimeout(resolve, 40));
    });
    expect(router.state.location.pathname).toBe('/');
    expect(MockWebSocket.instances).toHaveLength(1);
  });

  test('Should stop reconnecting a non-selected deletion socket on /me 401 and redirect', async () => {
    const user = userEvent.setup();
    const current = makeSession({ title: 'Current app' });
    const other = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Other deleting app',
      status: 'deleting',
    });
    let meStatus = 'ok';
    let meCalls = 0;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [current, other], limit: 10 }),
      ),
      http.get(sessionUrl(current.id), () => HttpResponse.json(current)),
      http.get(sessionUrl(other.id), () => HttpResponse.json(other)),
      http.get(messagesUrl(current.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
      http.get(authMeUrl, () => {
        meCalls += 1;
        if (meStatus === 'ok') {
          return HttpResponse.json({ user: MOCK_FIXTURE_USER });
        }
        return notAuthenticated();
      }),
    );
    const { router } = renderRoutes(createRoutes, { route: '/' });
    await openSession(user, current);
    await user.click(
      screen.getByRole('button', { name: `Delete session ${other.title}` }),
    );
    await screen.findByRole('dialog', { name: 'Delete session' });
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    const targetSocket = MockWebSocket.instances[1];
    if (!targetSocket) throw new Error('Target socket missing');
    await connectSocket(targetSocket, other);
    meStatus = 'unauthorized';
    await act(async () => {
      targetSocket.serverClose();
    });
    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2F');
    expect(meCalls).toBe(1);
    expect(targetSocket.readyState).toBe(MockWebSocket.CLOSED);
    expect(
      screen.queryByRole('dialog', { name: 'Delete session' }),
    ).not.toBeInTheDocument();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 80));
    });
    expect(MockWebSocket.instances).toHaveLength(2);
    expect(meCalls).toBe(1);
  });
});

function Stale401Harness() {
  const auth = useAuth();
  const [outcome, setOutcome] = useState('idle');
  return (
    <div>
      <p data-testid="auth-state">{`${auth.status}:${auth.user?.username ?? 'none'}`}</p>
      <p data-testid="request-outcome">{outcome}</p>
      <button
        onClick={() => {
          void consoleApi.getSession('race-session').then(
            () => setOutcome('resolved'),
            (error: unknown) =>
              setOutcome(error instanceof Error ? error.name : 'error'),
          );
        }}
        type="button"
      >
        Start stale request
      </button>
      <button
        onClick={() => {
          auth.signOutSucceeded();
          auth.signInSucceeded({
            id: '99999999-9999-4999-8999-999999999999',
            username: 'new-user',
            role: 'user',
          });
        }}
        type="button"
      >
        Sign out and sign back in
      </button>
    </div>
  );
}

describe('Stale 401 after re-login', () => {
  test('Should ignore a deferred 401 from an old auth epoch after sign-out and re-login', async () => {
    let releaseOldRequest: (() => void) | undefined;
    worker.use(
      http.get(sessionUrl('race-session'), async () => {
        await new Promise<void>((resolve) => {
          releaseOldRequest = resolve;
        });
        return HttpResponse.json(
          {
            error: {
              code: 'not_authenticated',
              message: 'Authentication required.',
            },
          },
          { status: 401, headers: { 'Cache-Control': 'no-store' } },
        );
      }),
    );
    const user = userEvent.setup();
    render(
      <AuthProvider
        initialAuth={{
          status: 'authenticated',
          user: MOCK_FIXTURE_USER,
          reason: null,
          errorMessage: null,
        }}
      >
        <Stale401Harness />
      </AuthProvider>,
    );
    expect(screen.getByTestId('auth-state').textContent).toBe(
      'authenticated:fixture-user',
    );
    await user.click(
      screen.getByRole('button', { name: 'Start stale request' }),
    );
    await waitFor(() => expect(releaseOldRequest).toBeDefined());

    await user.click(
      screen.getByRole('button', { name: 'Sign out and sign back in' }),
    );
    expect(screen.getByTestId('auth-state').textContent).toBe(
      'authenticated:new-user',
    );

    await act(async () => {
      releaseOldRequest?.();
      await new Promise((resolve) => setTimeout(resolve, 40));
    });
    await waitFor(() =>
      expect(screen.getByTestId('request-outcome').textContent).not.toBe(
        'idle',
      ),
    );
    expect(screen.getByTestId('auth-state').textContent).toBe(
      'authenticated:new-user',
    );
  });
});

describe('Auth gate 401 duplicate suppression', () => {
  test('Should only clear auth once when concurrent protected requests 401', async () => {
    const session = makeSession({ title: 'Concurrent 401 app' });
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [session], limit: 10 }),
      ),
      http.get(sessionUrl(session.id), notAuthenticated),
      http.get(messagesUrl(session.id), notAuthenticated),
      http.get(`${sessionUrl(session.id)}/turns`, notAuthenticated),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', { name: /^Concurrent/ }),
    );
    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 40));
    });
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2F');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(
      screen.getAllByRole('heading', { name: '登录 Aether' }),
    ).toHaveLength(1);
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
  });
});

describe('Login locale metadata across auth redirects', () => {
  test('Should apply the stored login locale on runtime 401 and restore console metadata after re-auth', async () => {
    localStorage.setItem('atoms.login.locale.v1', 'en');
    configureMockAuth({ user: MOCK_ADMIN_USER });
    worker.use(
      http.get(usageUrl, notAuthenticated),
      http.get(adminOverviewUrl, notAuthenticated),
    );
    const { router } = renderRoutes(createRoutes, {
      route: '/admin?view=usage',
      auth: 'admin',
    });

    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2Fadmin%3Fview%3Dusage');
    expect(document.title).toBe('Sign in | Aether');
    expect(document.documentElement.lang).toBe('en');

    worker.resetHandlers();
    const user = userEvent.setup();
    await user.type(
      screen.getByLabelText('Username'),
      MOCK_ADMIN_USER.username,
    );
    await user.type(screen.getByLabelText('Password'), MOCK_FIXTURE_PASSWORD);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    expect(document.title).toBe('Admin console | Aether');
    expect(document.documentElement.lang).toBe('en');
  });
});
