import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import {
  configureMockAdminRuntime,
  configureMockAuth,
  MOCK_ADMIN_ID,
  MOCK_ADMIN_USER,
  MOCK_FIXTURE_PASSWORD,
  MOCK_USER_ID,
  seedMockAccount,
  seedMockSession,
} from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  adminOverviewUrl,
  adminSessionsUrl,
  adminUsersUrl,
  authMeUrl,
  installMockWebSocket,
  makeMessage,
  makeProviderUsage,
  makeSession,
  makeSiteDataRecord,
  OTHER_SESSION_ID,
  publishedUrl,
  SESSION_ID,
  usageUrl,
  worker,
} from '@/test/console-test-utils';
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

const TESTER_ID = MOCK_USER_ID;
const SECOND_ADMIN_ID = '9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d';

beforeEach(async () => {
  installMockWebSocket();
  localStorage.setItem('atoms.login.locale.v1', 'en');
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

function expectNoHorizontalOverflow() {
  expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
    document.documentElement.clientWidth + 1,
  );
}

describe('Phase 1 RBAC User UI vs Admin Console separation', () => {
  test('Should land standard user on /, hide all Admin links on desktop and mobile, enforce owner isolation, and block /admin/* with 403 and zero admin API calls', async () => {
    seedMockAccount({
      id: TESTER_ID,
      username: 'tester',
      role: 'user',
      max_retained_sessions: 10,
    });
    seedMockSession({
      ownerId: TESTER_ID,
      session: makeSession({ id: SESSION_ID, title: 'Tester Coffee Shop' }),
    });
    seedMockSession({
      ownerId: MOCK_ADMIN_ID,
      session: makeSession({
        id: OTHER_SESSION_ID,
        title: 'Admin Private Site',
      }),
    });
    configureMockAuth({ user: null });

    let adminApiCalls = 0;
    worker.use(
      http.get(adminOverviewUrl, () => {
        adminApiCalls += 1;
        return HttpResponse.json(
          { error: { code: 'forbidden', message: 'Admin access required.' } },
          { status: 403 },
        );
      }),
      http.get(usageUrl, () => {
        adminApiCalls += 1;
        return HttpResponse.json(
          { error: { code: 'forbidden', message: 'Admin access required.' } },
          { status: 403 },
        );
      }),
      http.get(adminSessionsUrl, () => {
        adminApiCalls += 1;
        return HttpResponse.json(
          { error: { code: 'forbidden', message: 'Admin access required.' } },
          { status: 403 },
        );
      }),
      http.get(adminUsersUrl, () => {
        adminApiCalls += 1;
        return HttpResponse.json(
          { error: { code: 'forbidden', message: 'Admin access required.' } },
          { status: 403 },
        );
      }),
    );

    const user = userEvent.setup();
    // Standard user logging in via /admin/login?next=/admin/users must downgrade safely to /
    const loginView = renderRoutes(createRoutes, {
      route: '/admin/login?next=%2Fadmin%2Fusers',
      auth: 'unauthenticated',
    });
    await user.type(screen.getByLabelText('Username'), 'tester');
    await user.type(screen.getByLabelText('Password'), MOCK_FIXTURE_PASSWORD);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    await waitFor(() =>
      expect(loginView.router.state.location.pathname).toBe('/'),
    );
    expect(await screen.findByText('Tester Coffee Shop')).toBeInTheDocument();
    // Owner-scoped: admin's personal session is never shown to tester
    expect(screen.queryByText('Admin Private Site')).not.toBeInTheDocument();
    // ZERO Admin links on desktop sidebar
    expect(
      screen.queryByRole('link', { name: /admin/i }),
    ).not.toBeInTheDocument();
    expect(document.querySelector('a[href="/admin"]')).toBeNull();
    expectNoHorizontalOverflow();

    // Check mobile viewport (390x844): ZERO Admin links in mobile header or drawer
    await page.viewport(390, 844);
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: 'Open sessions' }),
      ).toBeVisible(),
    );
    expect(
      screen.queryByRole('link', { name: /admin/i }),
    ).not.toBeInTheDocument();
    expect(document.querySelector('a[href="/admin"]')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Open sessions' }));
    const drawer = await screen.findByRole('dialog', { name: 'Sessions' });
    expect(
      within(drawer).queryByRole('link', { name: /admin/i }),
    ).not.toBeInTheDocument();
    expectNoHorizontalOverflow();
    loginView.unmount();

    // Direct navigation to any /admin/* route shows 403 Unauthorized with ZERO admin API calls
    await page.viewport(1280, 900);
    for (const adminRoute of [
      '/admin',
      '/admin/sessions',
      `/admin/sessions/${SESSION_ID}`,
      '/admin/users',
    ]) {
      const forbiddenView = renderRoutes(createRoutes, {
        route: adminRoute,
        auth: {
          status: 'authenticated',
          user: { id: TESTER_ID, username: 'tester', role: 'user' },
          reason: null,
          errorMessage: null,
        },
      });
      expect(
        await screen.findByRole('heading', { name: 'Admin access required' }),
      ).toBeInTheDocument();
      expect(screen.getByText('403 Unauthorized')).toBeVisible();
      expect(
        screen.queryByRole('table', { name: 'Token usage by session' }),
      ).not.toBeInTheDocument();
      const backLink = screen.getByRole('link', { name: 'Back to workspace' });
      expect(backLink).toHaveAttribute('href', '/');
      expectNoHorizontalOverflow();
      if (adminRoute === '/admin') {
        await user.click(backLink);
        await waitFor(() =>
          expect(forbiddenView.router.state.location.pathname).toBe('/'),
        );
      }
      forbiddenView.unmount();
    }
    expect(adminApiCalls).toBe(0);
  });

  test('Should land admin on /admin, display Overview KPIs + Usage with Owner filter, inspect cross-user sessions read-only, force delete, manage users, and switch to Builder', async () => {
    seedMockAccount({
      id: TESTER_ID,
      username: 'tester',
      role: 'user',
      max_retained_sessions: 10,
    });
    seedMockSession({
      ownerId: TESTER_ID,
      session: makeSession({
        id: SESSION_ID,
        title: 'Tester Bakery Site',
        status: 'idle',
        published_url: publishedUrl(SESSION_ID),
        published_at: '2026-12-31T09:00:00Z',
        updated_at: '2026-12-31T09:00:00Z',
      }),
      routeNames: ['tester-bakery'],
      messages: [
        makeMessage('m1', 'user', 'Build a bakery landing page'),
        makeMessage('m2', 'assistant', 'I created the bakery website.'),
      ],
      data: {
        records: [
          makeSiteDataRecord({
            id: 'rec-1',
            collection: 'orders',
            line: 1,
            submitted_at: '2026-12-31T09:30:00Z',
            data: { customer: 'Ada', item: 'Sourdough' },
          }),
        ],
      },
      usage: {
        by_provider: [
          makeProviderUsage({
            provider: 'deepseek',
            input_tokens: 40_000,
            output_tokens: 10_000,
            total_tokens: 50_000,
            request_count: 8,
          }),
        ],
      },
    });
    seedMockSession({
      ownerId: MOCK_ADMIN_ID,
      session: makeSession({
        id: OTHER_SESSION_ID,
        title: 'Admin Demo App',
        status: 'idle',
        updated_at: '2026-12-31T08:00:00Z',
      }),
      usage: {
        by_provider: [
          makeProviderUsage({
            provider: 'deepseek',
            input_tokens: 5000,
            output_tokens: 1000,
            total_tokens: 6000,
            request_count: 2,
          }),
        ],
      },
    });
    configureMockAdminRuntime({
      overviewOverrides: { hostDiskFreePct: 18.5 },
      autoReadyAdminDelete: true,
    });
    configureMockAuth({ user: null });

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });

    // 1. Admin login without `next` routes directly to /admin
    await user.type(
      screen.getByLabelText('Username'),
      MOCK_ADMIN_USER.username,
    );
    await user.type(screen.getByLabelText('Password'), MOCK_FIXTURE_PASSWORD);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    await waitFor(() =>
      expect(view.router.state.location.pathname).toBe('/admin'),
    );
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();

    // 2. Overview KPI cards including disk watermark warning + UsageTable with Owner column & Owner filter
    expect(await screen.findByText('2 / 2 active')).toBeInTheDocument();
    expect(screen.getByText('2 / 100')).toBeInTheDocument();
    expect(screen.getByText('18.5% free')).toBeInTheDocument();
    expect(screen.getByText('Below 20% watermark')).toBeVisible();

    const usageTable = await screen.findByRole('table', {
      name: 'Token usage by session',
    });
    expect(
      within(usageTable).getByText('Tester Bakery Site'),
    ).toBeInTheDocument();
    expect(within(usageTable).getByText('Admin Demo App')).toBeInTheDocument();
    expect(within(usageTable).getByText('tester')).toBeInTheDocument();

    // Filter usage by owner = tester
    const ownerFilter = screen.getByLabelText('Filter usage by owner');
    await user.selectOptions(ownerFilter, TESTER_ID);
    await waitFor(() => {
      expect(
        within(usageTable).queryByText('Admin Demo App'),
      ).not.toBeInTheDocument();
    });
    expect(
      within(usageTable).getByText('Tester Bakery Site'),
    ).toBeInTheDocument();
    expectNoHorizontalOverflow();

    // 3. Switch to All Sessions tab, filter/search, open Read-Only Session Inspector
    await user.click(screen.getByRole('tab', { name: 'All Sessions' }));
    await waitFor(() =>
      expect(view.router.state.location.pathname).toBe('/admin/sessions'),
    );
    const sessionsTable = await screen.findByRole('table', {
      name: 'All retained sessions',
    });
    expect(
      within(sessionsTable).getByText('Tester Bakery Site'),
    ).toBeInTheDocument();
    expect(
      within(sessionsTable).getByText('/p/tester-bakery/'),
    ).toBeInTheDocument();

    // Search for "bakery"
    await user.type(screen.getByLabelText('Search'), 'bakery');
    await user.click(screen.getByRole('button', { name: 'Search' }));
    await waitFor(() => {
      expect(
        within(sessionsTable).queryByText('Admin Demo App'),
      ).not.toBeInTheDocument();
    });
    expect(
      within(sessionsTable).getByText('Tester Bakery Site'),
    ).toBeInTheDocument();

    // Open Read-Only Session Inspector for tester's session
    await user.click(
      screen.getByRole('link', { name: 'Inspect Tester Bakery Site' }),
    );
    await waitFor(() =>
      expect(view.router.state.location.pathname).toBe(
        `/admin/sessions/${SESSION_ID}`,
      ),
    );
    expect(await screen.findByText('Read-only admin view')).toBeVisible();
    expect(
      await screen.findByText('Build a bakery landing page'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('I created the bakery website.'),
    ).toBeInTheDocument();
    // Zero chat composer / mutation controls in read-only inspector
    expect(screen.queryByRole('textbox', { name: 'Message' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Publish' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Download .md' })).toBeEnabled();

    // Switch to Form submissions sub-tab
    await user.click(screen.getByRole('tab', { name: 'Form submissions' }));
    expect(await screen.findByText('Sourdough')).toBeInTheDocument();
    expect(screen.getByText('Ada')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Export CSV' })).toBeEnabled();
    expect(
      screen.queryByRole('button', { name: 'Notifications' }),
    ).not.toBeInTheDocument();
    expectNoHorizontalOverflow();

    // 4. Safeguarded two-step Force Delete from All Sessions tab (Admin Demo App)
    await user.click(
      screen.getByRole('link', { name: 'Back to All Sessions' }),
    );
    await waitFor(() =>
      expect(view.router.state.location.pathname).toBe('/admin/sessions'),
    );
    await screen.findByText('Admin Demo App');
    await user.click(
      screen.getByRole('button', { name: 'Force delete Admin Demo App' }),
    );
    const deleteDialog = await screen.findByRole('dialog', {
      name: 'Force delete session',
    });
    const finalDeleteBtn = within(deleteDialog).getByRole('button', {
      name: 'Finalize permanent delete',
    });
    expect(finalDeleteBtn).toBeDisabled();
    await user.click(
      within(deleteDialog).getByRole('button', {
        name: 'Start staged cleanup',
      }),
    );
    // Polling transitions deleting -> delete_ready and enables final delete
    await waitFor(() => expect(finalDeleteBtn).toBeEnabled());
    await user.click(finalDeleteBtn);
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Force delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByText('Admin Demo App')).not.toBeInTheDocument();
    expect(screen.getByText('Session permanently deleted.')).toBeVisible();

    // 5. Switch to Users tab: verify self-disable guardrail, edit quota, disable user with confirmation warning, and re-enable
    await user.click(screen.getByRole('tab', { name: 'Users' }));
    await waitFor(() =>
      expect(view.router.state.location.pathname).toBe('/admin/users'),
    );
    const usersTable = await screen.findByRole('table', {
      name: 'Platform user accounts',
    });
    const adminRow = within(usersTable)
      .getByText(MOCK_ADMIN_USER.username)
      .closest('tr');
    const testerRow = within(usersTable).getByText('tester').closest('tr');
    expect(adminRow).not.toBeNull();
    expect(testerRow).not.toBeNull();
    if (!adminRow || !testerRow) throw new Error('Missing user rows');

    // Self-disable guardrail
    expect(
      within(adminRow).getByRole('button', {
        name: `Disable ${MOCK_ADMIN_USER.username}`,
      }),
    ).toBeDisabled();
    expect(within(adminRow).getByText('Cannot disable self')).toBeVisible();

    // Inline quota edit for tester (10 -> 15)
    await user.click(
      within(testerRow).getByRole('button', {
        name: 'Edit session quota for tester',
      }),
    );
    const quotaInput = screen.getByLabelText(
      'Max retained sessions for tester',
    );
    await user.clear(quotaInput);
    await user.type(quotaInput, '15');
    await user.click(within(testerRow).getByRole('button', { name: 'Save' }));
    expect(
      await screen.findByText('Updated session quota for tester to 15.'),
    ).toBeVisible();
    expect(within(testerRow).getByText('1 / 15')).toBeInTheDocument();

    // Disable tester with explicit confirmation warning
    await user.click(
      within(testerRow).getByRole('button', { name: 'Disable tester' }),
    );
    const disableDialog = await screen.findByRole('dialog', {
      name: /Disable account “tester”/,
    });
    expect(disableDialog.textContent).toMatch(/disconnects all active/i);
    expect(disableDialog.textContent).toMatch(
      /published websites and published media offline/i,
    );
    expect(disableDialog.textContent).toMatch(/public form submissions/i);
    await user.click(
      within(disableDialog).getByRole('button', { name: 'Disable tester' }),
    );
    expect(
      await screen.findByText(
        'Disabled tester. 1 published site taken offline.',
      ),
    ).toBeVisible();
    expect(within(testerRow).getByText('Disabled')).toBeVisible();

    // Re-enable tester
    await user.click(
      within(testerRow).getByRole('button', { name: 'Enable tester' }),
    );
    expect(await screen.findByText(/Re-enabled tester\./)).toBeVisible();
    expect(within(testerRow).getByText('Active')).toBeVisible();

    // 6. Check mobile responsiveness (390x844) across Admin tabs
    await page.viewport(390, 844);
    expectNoHorizontalOverflow();
    await user.click(screen.getByRole('tab', { name: 'All Sessions' }));
    await screen.findByText('Tester Bakery Site');
    expectNoHorizontalOverflow();
    await user.click(screen.getByRole('tab', { name: 'Overview & Usage' }));
    await screen.findByRole('heading', { name: 'Admin console' });
    expectNoHorizontalOverflow();

    // 7. Switch seamlessly to Builder (/) and back to /admin
    await user.click(screen.getByRole('link', { name: 'Switch to Builder' }));
    await waitFor(() => expect(view.router.state.location.pathname).toBe('/'));
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Admin console' })).toBeVisible();
    expectNoHorizontalOverflow();

    await user.click(screen.getByRole('link', { name: 'Admin console' }));
    await waitFor(() =>
      expect(view.router.state.location.pathname).toBe('/admin'),
    );
    view.unmount();
  });

  test('Should show Retry offline cleanup when disabling fails partially and handle last-admin guardrail cleanly', async () => {
    seedMockAccount({
      id: TESTER_ID,
      username: 'tester',
      role: 'user',
    });
    seedMockAccount({
      id: SECOND_ADMIN_ID,
      username: 'second-admin',
      role: 'admin',
      is_active: false,
    });
    seedMockSession({
      ownerId: TESTER_ID,
      session: makeSession({
        id: SESSION_ID,
        title: 'Stubborn Published Site',
        published_url: publishedUrl(SESSION_ID),
      }),
    });
    configureMockAuth({ user: MOCK_ADMIN_USER });
    configureMockAdminRuntime({ failedOfflineSessionIds: [SESSION_ID] });

    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/admin/users', auth: 'admin' });
    const usersTable = await screen.findByRole('table', {
      name: 'Platform user accounts',
    });
    const testerRow = within(usersTable).getByText('tester').closest('tr');
    if (!testerRow) throw new Error('Missing tester row');

    await user.click(
      within(testerRow).getByRole('button', { name: 'Disable tester' }),
    );
    const dialog = await screen.findByRole('dialog');
    await user.click(
      within(dialog).getByRole('button', { name: 'Disable tester' }),
    );
    expect(
      await screen.findByText('Offline enforcement partially failed'),
    ).toBeVisible();

    // Clear simulated failure and click Retry offline cleanup
    configureMockAdminRuntime({ failedOfflineSessionIds: [] });
    await user.click(
      screen.getByRole('button', { name: 'Retry offline cleanup' }),
    );
    expect(
      await screen.findByText(
        'Disabled tester. 1 published site taken offline.',
      ),
    ).toBeVisible();
    expect(
      screen.queryByText('Offline enforcement partially failed'),
    ).not.toBeInTheDocument();
  });

  test('Should re-check /api/auth/me on runtime 403 forbidden from an Admin API call and transition cleanly to 403 Unauthorized', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    worker.use(
      http.get(adminOverviewUrl, () =>
        HttpResponse.json(
          { error: { code: 'forbidden', message: 'Admin access required.' } },
          { status: 403 },
        ),
      ),
      http.get(usageUrl, () =>
        HttpResponse.json(
          { error: { code: 'forbidden', message: 'Admin access required.' } },
          { status: 403 },
        ),
      ),
      http.get(authMeUrl, () =>
        HttpResponse.json({
          user: { id: MOCK_ADMIN_ID, username: 'mock-admin', role: 'user' },
        }),
      ),
    );

    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    expect(
      await screen.findByRole('heading', { name: 'Admin access required' }),
    ).toBeInTheDocument();
    expect(screen.getByText('403 Unauthorized')).toBeVisible();
  });
});
