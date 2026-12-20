import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { configureMockAuth, seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  authLogoutUrl,
  configUrl,
  installMockWebSocket,
  makeSession,
  publishedUrl,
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
    [
      `/admin/sessions/${SESSION_ID}`,
      `?next=${encodeURIComponent(`/admin/sessions/${SESSION_ID}`)}`,
    ],
    [
      `/admin/sessions/${SESSION_ID}?tab=routes`,
      `?next=${encodeURIComponent(`/admin/sessions/${SESSION_ID}?tab=routes`)}`,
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
        http.get(configUrl(SESSION_ID), () => {
          adminCalls += 1;
          return HttpResponse.json({});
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
        await screen.findByRole('heading', { name: 'Sign in to Aether' }),
      ).toBeInTheDocument();
      expect(
        screen.queryByRole('heading', { name: 'Admin console' }),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByRole('heading', { name: 'Route configuration' }),
      ).not.toBeInTheDocument();
      expect(adminCalls).toBe(0);
    },
  );

  test('Should reload deep links for /admin as token usage only and redirect the old session config page to the Site config tab', async () => {
    seedMockSession({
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
    expect(
      screen.queryByRole('heading', { name: 'Sessions' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('table', { name: 'Retained sessions' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Session columns' }),
    ).not.toBeInTheDocument();
    expect(adminView.router.state.location.pathname).toBe('/admin');
    adminView.unmount();

    const configView = renderRoutes(createRoutes, {
      route: `/admin/sessions/${SESSION_ID}`,
      auth: 'boot',
    });
    await waitFor(() =>
      expect(configView.router.state.location.pathname).toBe('/'),
    );
    expect(configView.router.state.location.search).toBe(
      `?session=${SESSION_ID}&tab=site-config`,
    );
    expect(
      await screen.findByRole('heading', { name: 'Site configuration' }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('Route name 1')).toHaveValue('deep-shop');
    expect(screen.getByLabelText('Default route URL')).toHaveValue(
      publishedUrl(SESSION_ID),
    );
    expect(screen.getByRole('tab', { name: 'Site config' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(
      screen.queryByRole('heading', { name: 'Route configuration' }),
    ).not.toBeInTheDocument();
    configView.unmount();
  });

  test('Should fall back cleanly to the console welcome screen when the old session config deep link points at a missing session', async () => {
    const view = renderRoutes(createRoutes, {
      route: '/admin/sessions/missing-session?tab=routes',
    });
    await waitFor(() => expect(view.router.state.location.pathname).toBe('/'));
    expect(view.router.state.location.search).toBe(
      '?session=missing-session&tab=site-config',
    );
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('tablist', { name: 'Console views' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: 'Admin console' }),
    ).not.toBeInTheDocument();
    view.unmount();
  });

  test('Should keep unknown admin routes as NotFound without admin API calls', async () => {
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
    );
    for (const route of ['/admin/unknown', '/admin/sessions']) {
      const view = renderRoutes(createRoutes, {
        route,
        auth: 'authenticated',
      });
      expect(
        await screen.findByRole('heading', { name: /page not found/i }),
      ).toBeInTheDocument();
      expect(view.router.state.location.pathname).toBe(route);
      view.unmount();
    }
    expect(adminCalls).toBe(0);
  });

  test('Should navigate from console chrome to /admin with keyboard accessible focus-visible links on desktop and mobile', async () => {
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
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
    expect(
      screen.queryByRole('heading', { name: 'Sessions' }),
    ).not.toBeInTheDocument();
    const chatLink = screen.getByRole('link', { name: 'Chat console' });
    expect(chatLink.className).toContain('focus-visible:ring');
    chatLink.focus();
    expect(chatLink).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
  });

  test('Should expose the mobile admin link and avoid horizontal overflow at 390px', async () => {
    await page.viewport(390, 844);
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, { route: '/' });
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
    expect(
      screen.queryByRole('heading', { name: 'Sessions' }),
    ).not.toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should sign out from the admin chrome and surface logout errors inline', async () => {
    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, { route: '/admin' });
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
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(view.router.state.location.pathname).toBe('/login');
    expect(view.router.state.location.search).toBe('');
    expect(view.router.state.historyAction).toBe('REPLACE');
    expect(
      screen.queryByRole('heading', { name: 'Admin console' }),
    ).not.toBeInTheDocument();
  });
});
