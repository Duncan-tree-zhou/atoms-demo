import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { configureMockAuth, MOCK_FIXTURE_PASSWORD } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import { authLoginUrl, authMeUrl, worker } from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

beforeEach(async () => {
  await page.viewport(1280, 800);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

function fillCredentials(username: string, password: string) {
  return async (user: ReturnType<typeof userEvent.setup>) => {
    await user.type(screen.getByLabelText('Username'), username);
    await user.type(screen.getByLabelText('Password'), password);
  };
}

describe('Login page', () => {
  test('Should render an accessible branded login card with labeled inputs and submit button', () => {
    renderRoutes(createRoutes, { route: '/login', auth: 'unauthenticated' });

    expect(
      screen.getByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText('Aether', { selector: 'span' }),
    ).toBeInTheDocument();

    const username = screen.getByLabelText('Username');
    expect(username).toBeVisible();
    expect(username).toHaveAttribute('type', 'text');
    expect(username).toHaveAttribute('autocomplete', 'username');
    expect(username).toHaveAttribute('autocapitalize', 'none');
    expect(username).toHaveAttribute('spellcheck', 'false');
    expect(username).toBeEnabled();

    const password = screen.getByLabelText('Password');
    expect(password).toBeVisible();
    expect(password).toHaveAttribute('type', 'password');
    expect(password).toHaveAttribute('autocomplete', 'current-password');
    expect(password).toBeEnabled();

    const submit = screen.getByRole('button', { name: 'Sign in' });
    expect(submit).toBeVisible();
    expect(submit).toBeEnabled();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: 'Build a site with Aether' }),
    ).not.toBeInTheDocument();
  });

  test('Should support keyboard focus order and submit with Enter, then open the console with username and Sign out', async () => {
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });

    await user.tab();
    expect(screen.getByLabelText('Username')).toHaveFocus();
    await user.tab();
    expect(screen.getByLabelText('Password')).toHaveFocus();
    await user.tab();
    expect(screen.getByRole('button', { name: 'Sign in' })).toHaveFocus();

    await user.type(screen.getByLabelText('Username'), 'fixture-user');
    await user.type(
      screen.getByLabelText('Password'),
      `${MOCK_FIXTURE_PASSWORD}{Enter}`,
    );

    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
    expect(router.state.historyAction).toBe('REPLACE');
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(within(sidebar).getByText('fixture-user')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Sign out' }),
    ).toBeInTheDocument();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    expect(router.state.location.search).not.toContain('fixture-user');
  });

  test('Should POST JSON credentials with same-origin fetch and never put them in the URL or headers', async () => {
    let capturedUrl = '';
    let capturedBody: unknown = null;
    let capturedAuthorization: string | null = null;
    let capturedCredentials: RequestCredentials | null = null;
    worker.use(
      http.post(authLoginUrl, async ({ request }) => {
        capturedUrl = request.url;
        capturedBody = await request.json();
        capturedAuthorization = request.headers.get('authorization');
        capturedCredentials = request.credentials;
        return HttpResponse.json({ user: { username: 'fixture-user' } });
      }),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    const parsed = new URL(capturedUrl);
    expect(parsed.pathname).toBe('/api/auth/login');
    expect(parsed.search).toBe('');
    expect(capturedUrl).not.toContain('fixture-user');
    expect(capturedBody).toEqual({
      username: 'fixture-user',
      password: MOCK_FIXTURE_PASSWORD,
    });
    expect(capturedAuthorization).toBeNull();
    expect(capturedCredentials).toBe('same-origin');
    expect(router.state.location.search).toBe('');
  });

  test('Should disable inputs and show a busy button while signing in', async () => {
    let releaseLogin: (() => void) | undefined;
    worker.use(
      http.post(authLoginUrl, async () => {
        await new Promise<void>((resolve) => {
          releaseLogin = resolve;
        });
        return HttpResponse.json({ user: { username: 'fixture-user' } });
      }),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    const pending = await screen.findByRole('button', {
      name: /Signing in/,
    });
    expect(pending).toBeDisabled();
    expect(pending).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByLabelText('Username')).toBeDisabled();
    expect(screen.getByLabelText('Password')).toBeDisabled();
    const form = screen.getByLabelText('Username').closest('form');
    expect(form).not.toBeNull();
    expect(form).toHaveAttribute('aria-busy', 'true');

    await waitFor(() => expect(releaseLogin).toBeDefined());
    await act(async () => {
      releaseLogin?.();
    });
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
  });

  test('Should show the exact generic invalid-credentials error without echoing credentials and clear it on edit', async () => {
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('ghost-user', 'super-secret-pw')(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe('Invalid username or password.');
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(alert.textContent).not.toContain('ghost-user');
    expect(alert.textContent).not.toContain('super-secret-pw');
    expect(document.body.textContent).not.toContain('ghost-user');
    expect(document.body.textContent).not.toContain('super-secret-pw');
    expect(router.state.location.pathname).toBe('/login');
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled();
    expect(screen.getByLabelText('Username')).toBeEnabled();
    expect(screen.getByLabelText('Password')).toBeEnabled();

    // Editing clears the stale error; retrying with the correct password works.
    const password = screen.getByLabelText('Password');
    await user.clear(password);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    await user.type(password, MOCK_FIXTURE_PASSWORD);
    const username = screen.getByLabelText('Username');
    await user.clear(username);
    await user.type(username, 'fixture-user{Enter}');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
  });

  test('Should map 429, 503, 500, 400 and network errors to clear retryable messages', async () => {
    const cases = [
      {
        name: '429 rate_limited',
        handler: () =>
          HttpResponse.json(
            { error: { code: 'rate_limited', message: 'rate_limited raw' } },
            { status: 429, headers: { 'Retry-After': '30' } },
          ),
        expected:
          /Too many sign-in attempts\. Please wait 30 seconds and try again\./,
        raw: 'rate_limited',
      },
      {
        name: '503 service_unavailable',
        handler: () =>
          HttpResponse.json(
            {
              error: {
                code: 'service_unavailable',
                message: 'service_unavailable raw',
              },
            },
            { status: 503 },
          ),
        expected: /Sign in is temporarily unavailable\. Please try again\./,
        raw: 'service_unavailable',
      },
      {
        name: '500 internal_error',
        handler: () =>
          HttpResponse.json(
            {
              error: { code: 'internal_error', message: 'internal_error raw' },
            },
            { status: 500 },
          ),
        expected: /Sign in is temporarily unavailable\. Please try again\./,
        raw: 'internal_error',
      },
      {
        name: '400 invalid_request',
        handler: () =>
          HttpResponse.json(
            {
              error: {
                code: 'invalid_request',
                message: 'invalid_request raw',
              },
            },
            { status: 400 },
          ),
        expected: /sign-in request was not valid/i,
        raw: 'invalid_request',
      },
      {
        name: 'network failure',
        handler: () => HttpResponse.error(),
        expected:
          /Could not reach the server\. Check your connection and try again\./,
        raw: 'network_error',
      },
    ];

    for (const scenario of cases) {
      worker.resetHandlers();
      worker.use(http.post(authLoginUrl, scenario.handler));
      const user = userEvent.setup();
      const view = renderRoutes(createRoutes, {
        route: '/login',
        auth: 'unauthenticated',
      });
      await fillCredentials('fixture-user', 'wrong-password')(user);
      await user.click(screen.getByRole('button', { name: 'Sign in' }));

      const alert = await screen.findByRole('alert');
      expect(alert.textContent, scenario.name).toMatch(scenario.expected);
      expect(alert.textContent, scenario.name).not.toContain(scenario.raw);
      expect(alert.textContent, scenario.name).not.toContain('wrong-password');
      expect(screen.getAllByRole('alert'), scenario.name).toHaveLength(1);
      expect(view.router.state.location.pathname, scenario.name).toBe('/login');
      expect(
        screen.getByRole('button', { name: 'Sign in' }),
        scenario.name,
      ).toBeEnabled();
      expect(screen.getByLabelText('Username'), scenario.name).toBeEnabled();
      expect(screen.getByLabelText('Password'), scenario.name).toBeEnabled();
      view.unmount();
    }
  });

  test('Should support configurable mock login failures and recover after reset', async () => {
    configureMockAuth({ loginFailure: 'rate_limited', retryAfterSeconds: 12 });
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(
      /Too many sign-in attempts\. Please wait 12 seconds and try again\./,
    );
    expect(router.state.location.pathname).toBe('/login');

    configureMockAuth({ loginFailure: 'none' });
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
  });

  test('Should navigate to a safe next path with replace after login and fall back on unsafe next', async () => {
    const user = userEvent.setup();
    const safe = renderRoutes(createRoutes, {
      route: '/login?next=%2Fsessions%2Fabc%3Ftab%3Ddata',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() =>
      expect(safe.router.state.location.pathname).toBe('/sessions/abc'),
    );
    expect(safe.router.state.location.search).toBe('?tab=data');
    expect(safe.router.state.historyAction).toBe('REPLACE');
    expect(
      await screen.findByRole('heading', { name: /page not found/i }),
    ).toBeInTheDocument();
    safe.unmount();

    worker.resetHandlers();
    const unsafe = renderRoutes(createRoutes, {
      route: '/login?next=https%3A%2F%2Fevil.com',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() =>
      expect(unsafe.router.state.location.pathname).toBe('/'),
    );
    expect(unsafe.router.state.location.search).toBe('');
    expect(unsafe.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
  });

  test('Should redirect an already authenticated user opening /login to / or safe next with replace and no form flash', async () => {
    const root = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'authenticated',
    });
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: 'Sign in to Aether' }),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(root.router.state.location.pathname).toBe('/'));
    expect(root.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    root.unmount();

    const safe = renderRoutes(createRoutes, {
      route: '/login?next=%2Fsessions%2Fabc%3Ftab%3Ddata',
      auth: 'authenticated',
    });
    await waitFor(() =>
      expect(safe.router.state.location.pathname).toBe('/sessions/abc'),
    );
    expect(safe.router.state.location.search).toBe('?tab=data');
    expect(safe.router.state.historyAction).toBe('REPLACE');
    safe.unmount();

    const unsafe = renderRoutes(createRoutes, {
      route: '/login?next=%2F%2Fevil.com',
      auth: 'authenticated',
    });
    await waitFor(() =>
      expect(unsafe.router.state.location.pathname).toBe('/'),
    );
    expect(unsafe.router.state.location.search).toBe('');
    expect(unsafe.router.state.historyAction).toBe('REPLACE');
  });

  test('Should ignore self-referential /login next values for authenticated redirects and after login', async () => {
    const user = userEvent.setup();
    const authenticated = renderRoutes(createRoutes, {
      route: '/login?next=%2Flogin',
      auth: 'authenticated',
    });
    await waitFor(() =>
      expect(authenticated.router.state.location.pathname).toBe('/'),
    );
    expect(authenticated.router.state.location.search).toBe('');
    expect(authenticated.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    authenticated.unmount();

    const afterLogin = renderRoutes(createRoutes, {
      route: '/login?next=%2Flogin%3Fnext%3D%2Fsessions%2Fabc',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() =>
      expect(afterLogin.router.state.location.pathname).toBe('/'),
    );
    expect(afterLogin.router.state.location.search).toBe('');
    expect(afterLogin.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
  });

  test('Should show an auth-checking state while /me resolves on /login, then redirect or show the form', async () => {
    let releaseMe: (() => void) | undefined;
    worker.use(
      http.get(authMeUrl, async () => {
        await new Promise<void>((resolve) => {
          releaseMe = resolve;
        });
        return HttpResponse.json({ user: { username: 'fixture-user' } });
      }),
    );
    const authenticated = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'boot',
    });
    expect(screen.getByRole('status')).toHaveTextContent(
      'Checking your session…',
    );
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: 'Sign in to Aether' }),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(releaseMe).toBeDefined());
    await act(async () => {
      releaseMe?.();
    });
    await waitFor(() =>
      expect(authenticated.router.state.location.pathname).toBe('/'),
    );
    expect(authenticated.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    authenticated.unmount();

    worker.resetHandlers();
    configureMockAuth({ user: null });
    const unauthenticated = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'boot',
    });
    expect(screen.getByRole('status')).toHaveTextContent(
      'Checking your session…',
    );
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('Username')).toBeVisible();
    expect(unauthenticated.router.state.location.pathname).toBe('/login');
  });

  test('Should render the login card at 390px without horizontal overflow', async () => {
    await page.viewport(390, 844);
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/login', auth: 'unauthenticated' });

    expect(screen.getByLabelText('Username')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );

    await fillCredentials('ghost-user', 'wrong-password')(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('alert')).toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    const main = screen.getByRole('main');
    expect(main.scrollWidth).toBeLessThanOrEqual(main.clientWidth + 1);
  });
});
