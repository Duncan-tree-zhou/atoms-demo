import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { configureMockAuth, MOCK_FIXTURE_PASSWORD } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  authLogoutUrl,
  connectSocket,
  installMockWebSocket,
  latestSocket,
  makeSession,
  messagesUrl,
  SESSION_ID,
  sessionsUrl,
  sessionUrl,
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

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 800);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Sign out', () => {
  test('Should POST /api/auth/logout with same-origin credentials, clear state and navigate to /login with replace', async () => {
    let logoutUrl = '';
    let logoutMethod = '';
    let logoutBody: string | null = null;
    let logoutAuthorization: string | null = null;
    let logoutCredentials: RequestCredentials | null = null;
    worker.use(
      http.post(authLogoutUrl, async ({ request }) => {
        logoutUrl = request.url;
        logoutMethod = request.method;
        logoutBody = await request.text();
        logoutAuthorization = request.headers.get('authorization');
        logoutCredentials = request.credentials;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, { route: '/' });
    await screen.findByText('No sessions yet');
    await user.click(screen.getByRole('button', { name: 'Sign out' }));

    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(screen.queryByText('No sessions yet')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);

    const parsed = new URL(logoutUrl);
    expect(parsed.pathname).toBe('/api/auth/logout');
    expect(parsed.search).toBe('');
    expect(logoutMethod).toBe('POST');
    expect(logoutBody).toBe('');
    expect(logoutAuthorization).toBeNull();
    expect(logoutCredentials).toBe('same-origin');
  });

  test('Should treat a 401 logout response as success and navigate to /login', async () => {
    configureMockAuth({ logoutFailure: 'unauthorized' });
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, { route: '/' });
    await screen.findByText('No sessions yet');
    await user.click(screen.getByRole('button', { name: 'Sign out' }));

    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  test('Should sign out from the mobile header at 390px', async () => {
    await page.viewport(390, 844);
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, { route: '/' });
    await screen.findByText('No sessions yet');
    const signOut = screen.getByRole('button', { name: 'Sign out' });
    expect(signOut).toBeVisible();
    await user.click(signOut);
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should show a busy disabled Sign out control while the request is pending', async () => {
    let releaseLogout: (() => void) | undefined;
    worker.use(
      http.post(authLogoutUrl, async () => {
        await new Promise<void>((resolve) => {
          releaseLogout = resolve;
        });
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, { route: '/' });
    await screen.findByText('No sessions yet');
    await user.click(screen.getByRole('button', { name: 'Sign out' }));

    const pending = await screen.findByRole('button', {
      name: /Signing out/,
    });
    expect(pending).toBeDisabled();
    expect(pending).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByText('No sessions yet')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');

    await waitFor(() => expect(releaseLogout).toBeDefined());
    await act(async () => {
      releaseLogout?.();
    });
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
  });

  test('Should show an inline error on 5xx/503/network logout failures, stay signed in and allow retry', async () => {
    const cases = [
      {
        name: '500',
        failure: 'internal' as const,
        expected: /Sign out is temporarily unavailable\. Please try again\./,
      },
      {
        name: '503',
        failure: 'unavailable' as const,
        expected: /Sign out is temporarily unavailable\. Please try again\./,
      },
      {
        name: 'network',
        failure: 'network' as const,
        expected:
          /Could not reach the server\. Check your connection and try again\./,
      },
    ];
    for (const scenario of cases) {
      configureMockAuth({
        user: { username: 'fixture-user' },
        logoutFailure: scenario.failure,
      });
      const user = userEvent.setup();
      const view = renderRoutes(createRoutes, { route: '/' });
      await screen.findByText('No sessions yet');
      await user.click(screen.getByRole('button', { name: 'Sign out' }));

      const alert = await screen.findByRole('alert');
      expect(alert.textContent, scenario.name).toMatch(scenario.expected);
      expect(screen.getAllByRole('alert'), scenario.name).toHaveLength(1);
      expect(screen.getByText('No sessions yet'), scenario.name).toBeVisible();
      expect(
        within(
          screen.getByRole('complementary', { name: 'Session sidebar' }),
        ).getByText('fixture-user'),
        scenario.name,
      ).toBeVisible();
      expect(view.router.state.location.pathname, scenario.name).toBe('/');
      const retryButton = screen.getByRole('button', { name: 'Sign out' });
      expect(retryButton, scenario.name).toBeEnabled();
      expect(retryButton, scenario.name).toHaveAttribute(
        'aria-describedby',
        expect.any(String),
      );

      configureMockAuth({ logoutFailure: 'none' });
      await user.click(retryButton);
      expect(
        await screen.findByRole('heading', { name: 'Sign in to Aether' }),
        scenario.name,
      ).toBeInTheDocument();
      expect(view.router.state.location.pathname, scenario.name).toBe('/login');
      view.unmount();
    }
  });

  test('Should clear WebSocket, chat and session state on sign out so re-login shows no stale previous-user data', async () => {
    const user = userEvent.setup();
    const session = makeSession({ id: SESSION_ID, title: 'Old app' });
    let listCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => {
        listCalls += 1;
        return HttpResponse.json({
          sessions: listCalls === 1 ? [session] : [],
          limit: 10,
        });
      }),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({
          messages: [
            {
              id: 'm1',
              role: 'assistant',
              content: 'Old secret message',
              created_at: '2026-12-18T12:01:00Z',
            },
          ],
        }),
      ),
    );
    const { router } = renderRoutes(createRoutes, { route: '/' });
    await user.click(await screen.findByRole('button', { name: /^Old app/ }));
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = latestSocket();
    await connectSocket(socket, session);
    expect(await screen.findByText('Old secret message')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(socket.closedByClient).toBe(true);
    expect(screen.queryByText('Old secret message')).not.toBeInTheDocument();
    expect(screen.queryByText('Old app')).not.toBeInTheDocument();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 60));
    });
    expect(MockWebSocket.instances).toHaveLength(1);

    await user.type(screen.getByLabelText('Username'), 'fixture-user');
    await user.type(screen.getByLabelText('Password'), MOCK_FIXTURE_PASSWORD);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
    expect(screen.queryByText('Old secret message')).not.toBeInTheDocument();
    expect(screen.queryByText('Old app')).not.toBeInTheDocument();
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(listCalls).toBe(2);
  });
});
