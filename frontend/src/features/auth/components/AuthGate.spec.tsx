import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { configureMockAuth } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import { authMeUrl, sessionsUrl, worker } from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

beforeEach(async () => {
  await page.viewport(1280, 800);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Auth gate', () => {
  test('Should show an accessible checking state, make no session API calls before /me resolves, then render the console with username and Sign out', async () => {
    let releaseMe: (() => void) | undefined;
    let meCalls = 0;
    let sessionCalls = 0;
    worker.use(
      http.get(authMeUrl, async () => {
        meCalls += 1;
        await new Promise<void>((resolve) => {
          releaseMe = resolve;
        });
        return HttpResponse.json({ user: { username: 'fixture-user' } });
      }),
      http.get(sessionsUrl, () => {
        sessionCalls += 1;
        return HttpResponse.json({ sessions: [], limit: 10 });
      }),
    );

    const { router } = renderRoutes(createRoutes, {
      route: '/',
      auth: 'boot',
    });

    expect(screen.getByRole('status')).toHaveTextContent(
      'Checking your session…',
    );
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Loading sessions…')).not.toBeInTheDocument();
    expect(screen.queryByText('No sessions yet')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('textbox', { name: 'Message' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sign out' })).toBeNull();

    await waitFor(() => expect(releaseMe).toBeDefined());
    expect(meCalls).toBe(1);
    expect(sessionCalls).toBe(0);

    await act(async () => {
      releaseMe?.();
    });

    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    await waitFor(() => expect(sessionCalls).toBe(1));
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(within(sidebar).getByText('fixture-user')).toBeInTheDocument();
    const signOut = screen.getByRole('button', { name: 'Sign out' });
    expect(signOut).toBeVisible();
    expect(signOut).toBeEnabled();
    expect(screen.getAllByRole('button', { name: 'Sign out' })).toHaveLength(1);
    expect(router.state.location.pathname).toBe('/');
  });

  test('Should redirect an unauthenticated protected load to /login with encoded next using replace and no console session calls', async () => {
    configureMockAuth({ user: null });
    let sessionCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => {
        sessionCalls += 1;
        return HttpResponse.json({ sessions: [], limit: 10 });
      }),
    );

    const { router } = renderRoutes(createRoutes, {
      route: '/',
      auth: 'boot',
    });

    expect(screen.queryByText('No sessions yet')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();

    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe('?next=%2F');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Loading sessions…')).not.toBeInTheDocument();
    expect(sessionCalls).toBe(0);
  });

  test('Should preserve the current pathname and search in the login next parameter', async () => {
    configureMockAuth({ user: null });
    const { router } = renderRoutes(createRoutes, {
      route: '/?tab=data',
      auth: 'boot',
    });
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe('?next=%2F%3Ftab%3Ddata');
    expect(router.state.historyAction).toBe('REPLACE');
  });

  test('Should show a retryable auth-check error on 500 without rendering console or redirecting', async () => {
    let meCalls = 0;
    let releaseRetry: (() => void) | undefined;
    let sessionCalls = 0;
    worker.use(
      http.get(authMeUrl, async () => {
        meCalls += 1;
        if (meCalls === 1) {
          return HttpResponse.json(
            { error: { code: 'internal_error', message: 'Database down' } },
            { status: 500 },
          );
        }
        await new Promise<void>((resolve) => {
          releaseRetry = resolve;
        });
        return HttpResponse.json({ user: { username: 'fixture-user' } });
      }),
      http.get(sessionsUrl, () => {
        sessionCalls += 1;
        return HttpResponse.json({ sessions: [], limit: 10 });
      }),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/',
      auth: 'boot',
    });

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/Could not check your session/i);
    expect(alert.textContent).toMatch(
      /The Aether service is temporarily unavailable\. Please try again\./,
    );
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: 'Sign in to Aether' }),
    ).not.toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
    expect(router.state.location.search).toBe('');
    expect(sessionCalls).toBe(0);

    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(screen.getByRole('status')).toHaveTextContent(
      'Checking your session…',
    );
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    await waitFor(() => expect(releaseRetry).toBeDefined());
    await act(async () => {
      releaseRetry?.();
    });
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(meCalls).toBe(2);
    expect(sessionCalls).toBe(1);
    expect(router.state.location.pathname).toBe('/');
  });

  test('Should show retryable auth-check errors for 503 and network failures and recover on Retry', async () => {
    for (const scenario of [
      {
        name: '503',
        failure: 'unavailable' as const,
        expected:
          /The Aether service is temporarily unavailable\. Please try again\./,
      },
      {
        name: 'network',
        failure: 'network' as const,
        expected:
          /Could not reach the server\. Check your connection and try again\./,
      },
    ]) {
      configureMockAuth({
        user: { username: 'fixture-user' },
        meFailure: scenario.failure,
      });
      const user = userEvent.setup();
      const view = renderRoutes(createRoutes, {
        route: '/',
        auth: 'boot',
      });
      const alert = await screen.findByRole('alert');
      expect(alert.textContent, scenario.name).toMatch(scenario.expected);
      expect(view.router.state.location.pathname, scenario.name).toBe('/');
      expect(
        screen.queryByRole('complementary', { name: 'Session sidebar' }),
        scenario.name,
      ).not.toBeInTheDocument();
      expect(
        screen.queryByRole('heading', { name: 'Sign in to Aether' }),
        scenario.name,
      ).not.toBeInTheDocument();

      configureMockAuth({ meFailure: 'none' });
      await user.click(screen.getByRole('button', { name: 'Retry' }));
      expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
      expect(view.router.state.location.pathname).toBe('/');
      view.unmount();
    }
  });

  test('Should expose username and an accessible Sign out control on desktop', async () => {
    configureMockAuth({ user: { username: 'alice' } });
    renderRoutes(createRoutes, { route: '/', auth: 'boot' });

    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(within(sidebar).getByText('alice')).toBeVisible();
    expect(within(sidebar).getByText('Signed in as')).toBeVisible();
    const signOut = screen.getByRole('button', { name: 'Sign out' });
    expect(signOut).toBeVisible();
    expect(signOut).toBeEnabled();
    expect(signOut.className).toContain('focus-visible:ring');
    expect(screen.getAllByRole('button', { name: 'Sign out' })).toHaveLength(1);
    expect(
      screen.queryByRole('button', { name: /Signing out/ }),
    ).not.toBeInTheDocument();
    signOut.focus();
    expect(signOut).toHaveFocus();

    const ids = [...document.querySelectorAll('[id]')].map(
      (element) => element.id,
    );
    expect(new Set(ids).size).toBe(ids.length);
    const rect = signOut.getBoundingClientRect();
    expect(rect.left).toBeGreaterThanOrEqual(0);
    expect(rect.right).toBeLessThanOrEqual(1280);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should keep username and Sign out reachable at 390px without horizontal overflow or duplicate controls', async () => {
    await page.viewport(390, 844);
    configureMockAuth({ user: { username: 'alice' } });
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/', auth: 'boot' });

    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(screen.getByText('alice')).toBeVisible();
    const signOut = screen.getByRole('button', { name: 'Sign out' });
    expect(signOut).toBeVisible();
    expect(signOut).toBeEnabled();
    expect(screen.getAllByRole('button', { name: 'Sign out' })).toHaveLength(1);
    const rect = signOut.getBoundingClientRect();
    expect(rect.left).toBeGreaterThanOrEqual(0);
    expect(rect.right).toBeLessThanOrEqual(390);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );

    await user.click(screen.getByRole('button', { name: 'Open sessions' }));
    expect(
      await screen.findByRole('dialog', { name: 'Sessions' }),
    ).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Sign out' })).toHaveLength(1);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should redirect an unauthenticated /missing to /login?next=%2Fmissing with replace and no session API calls', async () => {
    configureMockAuth({ user: null });
    let sessionCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => {
        sessionCalls += 1;
        return HttpResponse.json({ sessions: [], limit: 10 });
      }),
    );
    const { router } = renderRoutes(createRoutes, {
      route: '/missing',
      auth: 'boot',
    });

    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe('?next=%2Fmissing');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: /page not found/i }),
    ).not.toBeInTheDocument();
    expect(sessionCalls).toBe(0);
  });

  test('Should preserve pathname and search for an unauthenticated unknown path', async () => {
    configureMockAuth({ user: null });
    const { router } = renderRoutes(createRoutes, {
      route: '/missing/deep?tab=data',
      auth: 'boot',
    });
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe(
      '?next=%2Fmissing%2Fdeep%3Ftab%3Ddata',
    );
    expect(router.state.historyAction).toBe('REPLACE');
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
  });

  test('Should render NotFound for authenticated unknown paths without calling session APIs', async () => {
    let sessionCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => {
        sessionCalls += 1;
        return HttpResponse.json({ sessions: [], limit: 10 });
      }),
    );
    for (const route of ['/missing', '/missing?tab=data']) {
      const view = renderRoutes(createRoutes, {
        route,
        auth: 'authenticated',
      });
      expect(
        await screen.findByRole('heading', { name: /page not found/i }),
      ).toBeInTheDocument();
      expect(view.router.state.location.pathname).toBe('/missing');
      expect(view.router.state.location.search).toBe(
        route.includes('?') ? '?tab=data' : '',
      );
      expect(
        screen.queryByRole('complementary', { name: 'Session sidebar' }),
      ).not.toBeInTheDocument();
      view.unmount();
    }
    expect(sessionCalls).toBe(0);
  });

  test('Should show the updated welcome copy that reflects the login requirement', async () => {
    renderRoutes(createRoutes, { route: '/', auth: 'authenticated' });
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        /Signing in with an Aether account is required to use the console\./,
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/No account needed/i)).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Start a new session' }),
    ).toBeInTheDocument();
  });
});
