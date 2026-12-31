import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import {
  configureMockAuth,
  MOCK_ADMIN_USER,
  MOCK_FIXTURE_USER,
  seedMockSession,
} from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  adminOverviewUrl,
  adminSessionsUrl,
  adminUsersUrl,
  authLogoutUrl,
  installMockWebSocket,
  makeSession,
  SESSION_ID,
  sessionsUrl,
  usageUrl,
  worker,
} from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Admin routes, auth gate and navigation', () => {
  test.each([
    ['/admin', '?next=%2Fadmin'],
    ['/admin/sessions', '?next=%2Fadmin%2Fsessions'],
    ['/admin/users', '?next=%2Fadmin%2Fusers'],
    [
      `/admin/sessions/${SESSION_ID}`,
      `?next=${encodeURIComponent(`/admin/sessions/${SESSION_ID}`)}`,
    ],
  ])(
    'Should redirect unauthenticated %s to /login with encoded next and replace without admin API calls',
    async (route, expectedSearch) => {
      configureMockAuth({ user: null });
      let adminCalls = 0;
      worker.use(
        http.get(sessionsUrl, () => {
          adminCalls += 1;
          return HttpResponse.json({ sessions: [], limit: 10 });
        }),
        http.get(usageUrl, () => {
          adminCalls += 1;
          return HttpResponse.json({ providers: [], sessions: [] });
        }),
        http.get(adminOverviewUrl, () => {
          adminCalls += 1;
          return HttpResponse.json({});
        }),
        http.get(adminSessionsUrl, () => {
          adminCalls += 1;
          return HttpResponse.json({ sessions: [], total: 0 });
        }),
        http.get(adminUsersUrl, () => {
          adminCalls += 1;
          return HttpResponse.json({ users: [], total: 0 });
        }),
      );
      const { router } = renderRoutes(createRoutes, {
        route,
        auth: 'boot',
      });
      await waitFor(() =>
        expect(router.state.location.pathname).toBe('/login'),
      );
      expect(router.state.location.search).toBe(expectedSearch);
      expect(router.state.historyAction).toBe('REPLACE');
      expect(
        await screen.findByRole('heading', { name: '登录 Aether' }),
      ).toBeInTheDocument();
      expect(
        screen.queryByRole('heading', { name: 'Admin console' }),
      ).not.toBeInTheDocument();
      expect(adminCalls).toBe(0);
    },
  );

  test('Should reload deep links for /admin and /admin/sessions/:id for an admin account', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    seedMockSession({
      ownerId: MOCK_FIXTURE_USER.id,
      session: makeSession({ title: 'Deep link app' }),
      routeNames: ['deep-shop'],
    });
    const adminView = renderRoutes(createRoutes, {
      route: '/admin',
      auth: 'boot',
    });
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: 'Token usage' }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole('table', { name: 'Token usage by session' }),
    ).toBeInTheDocument();
    expect(await screen.findByText('Deep link app')).toBeInTheDocument();
    expect(adminView.router.state.location.pathname).toBe('/admin');
    adminView.unmount();

    const inspectorView = renderRoutes(createRoutes, {
      route: `/admin/sessions/${SESSION_ID}`,
      auth: 'boot',
    });
    expect(await screen.findByText('Read-only admin view')).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: 'Deep link app' }),
    ).toBeInTheDocument();
    expect(inspectorView.router.state.location.pathname).toBe(
      `/admin/sessions/${SESSION_ID}`,
    );
    inspectorView.unmount();
  });

  test('Should render Session not found cleanly in the inspector for a missing session id', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    const view = renderRoutes(createRoutes, {
      route: '/admin/sessions/missing-session',
      auth: 'admin',
    });
    expect(await screen.findByText('Session not found')).toBeInTheDocument();
    expect(
      screen.getByRole('link', { name: 'Back to All Sessions' }),
    ).toHaveAttribute('href', '/admin/sessions');
    view.unmount();
  });

  test('Should keep unknown admin routes as NotFound without admin API calls', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    let adminCalls = 0;
    worker.use(
      http.get(adminOverviewUrl, () => {
        adminCalls += 1;
        return HttpResponse.json({});
      }),
      http.get(usageUrl, () => {
        adminCalls += 1;
        return HttpResponse.json({ providers: [], sessions: [] });
      }),
    );
    const view = renderRoutes(createRoutes, {
      route: '/admin/unknown',
      auth: 'admin',
    });
    expect(
      await screen.findByRole('heading', { name: /page not found/i }),
    ).toBeInTheDocument();
    expect(view.router.state.location.pathname).toBe('/admin/unknown');
    view.unmount();
    expect(adminCalls).toBe(0);
  });

  test('Should navigate from Builder chrome to /admin and back for admin accounts on desktop', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/', auth: 'admin' });
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    const sidebarAdminLink = sidebar.querySelector('a[href="/admin"]');
    expect(sidebarAdminLink).not.toBeNull();
    if (!sidebarAdminLink) throw new Error('Missing sidebar admin link');
    expect(sidebarAdminLink.className).toContain('focus-visible:ring');
    (sidebarAdminLink as HTMLElement).focus();
    expect(sidebarAdminLink).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    expect(await screen.findByText('No token usage yet')).toBeInTheDocument();
    const builderLink = screen.getByRole('link', { name: 'Switch to Builder' });
    expect(builderLink.className).toContain('focus-visible:ring');
    builderLink.focus();
    expect(builderLink).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
  });

  test('Should expose the mobile admin link for admin accounts and avoid horizontal overflow at 390px', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    await page.viewport(390, 844);
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/',
      auth: 'admin',
    });
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    const mobileAdminLink = screen.getByRole('link', {
      name: 'Admin console',
    });
    expect(mobileAdminLink).toBeVisible();
    expect(mobileAdminLink).toHaveAttribute('href', '/admin');
    expect(mobileAdminLink.className).toContain('focus-visible:ring');
    mobileAdminLink.focus();
    expect(mobileAdminLink).toHaveFocus();
    await user.click(mobileAdminLink);
    await waitFor(() => expect(router.state.location.pathname).toBe('/admin'));
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    expect(await screen.findByText('No token usage yet')).toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should sign out from the admin chrome and surface logout errors inline', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    worker.use(
      http.post(authLogoutUrl, () =>
        HttpResponse.json(
          { error: { code: 'internal_error', message: 'Logout failed.' } },
          { status: 500 },
        ),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Sign out is temporarily unavailable. Please try again.',
    );
    expect(view.router.state.location.pathname).toBe('/admin');
    expect(
      screen.getByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();

    worker.resetHandlers();
    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(view.router.state.location.pathname).toBe('/login');
    expect(view.router.state.location.search).toBe('');
    expect(view.router.state.historyAction).toBe('REPLACE');
    expect(
      screen.queryByRole('heading', { name: 'Admin console' }),
    ).not.toBeInTheDocument();
  });
});
