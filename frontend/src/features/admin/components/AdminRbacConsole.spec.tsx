import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { consoleApi } from '@/features/console/api';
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
  makeSiteDataCollection,
  makeSiteDataRecord,
  makeSiteDataResponse,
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

    // Self-disable guardrail inside Actions menu
    await user.click(
      within(adminRow).getByRole('button', {
        name: `More actions for ${MOCK_ADMIN_USER.username}`,
      }),
    );
    const adminActionsMenu = await screen.findByRole('menu', {
      name: `Actions for ${MOCK_ADMIN_USER.username}`,
    });
    expect(
      within(adminActionsMenu).getByRole('menuitem', {
        name: `Disable ${MOCK_ADMIN_USER.username}`,
      }),
    ).toBeDisabled();
    expect(
      within(adminActionsMenu).getByText('Cannot disable your own account'),
    ).toBeVisible();
    await user.keyboard('{Escape}');

    // Quota edit for tester (10 -> 15) via Edit modal (redundant inline Edit quota removed)
    expect(
      within(testerRow).queryByRole('button', { name: /edit quota/i }),
    ).not.toBeInTheDocument();
    await user.click(
      within(testerRow).getByRole('button', { name: 'Edit tester' }),
    );
    const editTesterDialog = await screen.findByRole('dialog', {
      name: /Edit user “tester”/,
    });
    const quotaInput = within(editTesterDialog).getByLabelText(
      'Max retained sessions',
    );
    await user.clear(quotaInput);
    await user.type(quotaInput, '15');
    await user.click(
      within(editTesterDialog).getByRole('button', { name: 'Save changes' }),
    );
    expect(
      await screen.findByText('Updated session quota for tester to 15.'),
    ).toBeVisible();
    expect(within(testerRow).getByText('1 / 15')).toBeInTheDocument();

    // Disable tester via Actions menu with explicit confirmation warning
    await user.click(
      within(testerRow).getByRole('button', {
        name: 'More actions for tester',
      }),
    );
    const testerMenuForDisable = await screen.findByRole('menu', {
      name: 'Actions for tester',
    });
    await user.click(
      within(testerMenuForDisable).getByRole('menuitem', {
        name: 'Disable tester',
      }),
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

    // Re-enable tester via Actions menu
    await user.click(
      within(testerRow).getByRole('button', {
        name: 'More actions for tester',
      }),
    );
    const testerMenuForEnable = await screen.findByRole('menu', {
      name: 'Actions for tester',
    });
    await user.click(
      within(testerMenuForEnable).getByRole('menuitem', {
        name: 'Enable tester',
      }),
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
      within(testerRow).getByRole('button', {
        name: 'More actions for tester',
      }),
    );
    const testerMenu = await screen.findByRole('menu', {
      name: 'Actions for tester',
    });
    await user.click(
      within(testerMenu).getByRole('menuitem', { name: 'Disable tester' }),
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

  test('Should deduplicate concurrent runtime 403 forbidden /api/auth/me re-checks and transition cleanly to 403 Unauthorized', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    let meCalls = 0;
    let releaseMe: () => void = () => {};
    const meGate = new Promise<void>((resolve) => {
      releaseMe = resolve;
    });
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
      http.get(adminUsersUrl, () =>
        HttpResponse.json(
          { error: { code: 'forbidden', message: 'Admin access required.' } },
          { status: 403 },
        ),
      ),
      http.get(authMeUrl, async () => {
        meCalls += 1;
        await meGate;
        return HttpResponse.json({
          user: { id: MOCK_ADMIN_ID, username: 'mock-admin', role: 'user' },
        });
      }),
    );

    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    await waitFor(() => expect(meCalls).toBe(1));
    // Wait briefly so all three concurrent 403s have fired while /me is in flight.
    await new Promise((resolve) => setTimeout(resolve, 40));
    expect(meCalls).toBe(1);
    releaseMe();

    expect(
      await screen.findByRole('heading', { name: 'Admin access required' }),
    ).toBeInTheDocument();
    expect(screen.getByText('403 Unauthorized')).toBeVisible();
    expect(meCalls).toBe(1);
  });

  test('Should interpolate dynamic host_disk_min_free_pct in disk watermark badges', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    configureMockAdminRuntime({
      overviewOverrides: {
        hostDiskMinFreePct: 25,
        hostDiskFreePct: 22.0,
      },
    });

    const criticalView = renderRoutes(createRoutes, {
      route: '/admin',
      auth: 'admin',
    });
    expect(await screen.findByText('Below 25% watermark')).toBeVisible();
    criticalView.unmount();

    configureMockAdminRuntime({
      overviewOverrides: {
        hostDiskMinFreePct: 25,
        hostDiskFreePct: 28.0,
      },
    });
    const warningView = renderRoutes(createRoutes, {
      route: '/admin',
      auth: 'admin',
    });
    expect(await screen.findByText('Near 25% watermark')).toBeVisible();
    warningView.unmount();
  });

  test('Should trigger safe transcript .md and CSV downloads with ARIA keyboard sub-tabs and revoke pending blob URLs on unmount', async () => {
    seedMockAccount({
      id: TESTER_ID,
      username: 'tester',
      role: 'user',
    });
    seedMockSession({
      ownerId: TESTER_ID,
      session: makeSession({ id: SESSION_ID, title: 'Exportable Site' }),
      messages: [makeMessage('m1', 'user', 'Build an exportable site')],
      data: {
        records: [
          makeSiteDataRecord({
            id: 'rec-csv-1',
            collection: 'orders',
            line: 1,
            submitted_at: '2026-12-31T09:30:00Z',
            data: { customer: 'Ada', item: 'Croissant' },
          }),
        ],
      },
    });
    configureMockAuth({ user: MOCK_ADMIN_USER });

    const createdUrls: string[] = [];
    const revokedUrls: string[] = [];
    const clickedAnchors: {
      download: string;
      rel: string;
      display: string;
      href: string;
    }[] = [];

    const createObjectUrlSpy = vi
      .spyOn(URL, 'createObjectURL')
      .mockImplementation(() => {
        const fakeUrl = `blob:mock-${createdUrls.length + 1}`;
        createdUrls.push(fakeUrl);
        return fakeUrl;
      });
    const revokeObjectUrlSpy = vi
      .spyOn(URL, 'revokeObjectURL')
      .mockImplementation((url) => {
        revokedUrls.push(url);
      });
    const anchorClickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function clickStub(this: HTMLAnchorElement) {
        clickedAnchors.push({
          download: this.download,
          rel: this.rel,
          display: this.style.display,
          href: this.href,
        });
      });

    try {
      const user = userEvent.setup();
      const view = renderRoutes(createRoutes, {
        route: `/admin/sessions/${SESSION_ID}`,
        auth: 'admin',
      });
      expect(
        await screen.findByText('Build an exportable site'),
      ).toBeInTheDocument();

      // Verify ARIA wiring & roving tabIndex + keyboard navigation on inspector sub-tabs
      const chatTab = screen.getByRole('tab', { name: 'Chat history' });
      const dataTab = screen.getByRole('tab', { name: 'Form submissions' });
      expect(chatTab).toHaveAttribute('aria-selected', 'true');
      expect(chatTab).toHaveAttribute('tabindex', '0');
      expect(dataTab).toHaveAttribute('aria-selected', 'false');
      expect(dataTab).toHaveAttribute('tabindex', '-1');
      const chatPanelId = chatTab.getAttribute('aria-controls');
      expect(chatPanelId).toBeTruthy();
      expect(document.getElementById(chatPanelId ?? '')).toHaveAttribute(
        'aria-labelledby',
        chatTab.id,
      );

      // Download .md transcript
      await user.click(screen.getByRole('button', { name: 'Download .md' }));
      await waitFor(() => expect(clickedAnchors).toHaveLength(1));
      expect(clickedAnchors[0]).toMatchObject({
        rel: 'noopener',
        display: 'none',
        href: 'blob:mock-1',
      });
      expect(clickedAnchors[0]?.download).toMatch(/\.md$/);
      expect(document.querySelector('a[href="blob:mock-1"]')).toBeNull();

      // Switch to Form submissions via ArrowRight key, then test Home / End / ArrowLeft
      chatTab.focus();
      await user.keyboard('{ArrowRight}');
      expect(dataTab).toHaveFocus();
      expect(dataTab).toHaveAttribute('aria-selected', 'true');
      expect(dataTab).toHaveAttribute('tabindex', '0');
      expect(chatTab).toHaveAttribute('tabindex', '-1');
      const dataPanelId = dataTab.getAttribute('aria-controls');
      expect(dataPanelId).toBeTruthy();
      expect(document.getElementById(dataPanelId ?? '')).toHaveAttribute(
        'aria-labelledby',
        dataTab.id,
      );
      expect(await screen.findByText('Croissant')).toBeInTheDocument();

      await user.keyboard('{Home}');
      expect(chatTab).toHaveFocus();
      expect(chatTab).toHaveAttribute('aria-selected', 'true');
      await user.keyboard('{End}');
      expect(dataTab).toHaveFocus();
      expect(dataTab).toHaveAttribute('aria-selected', 'true');

      // Export CSV and unmount immediately before revoke timeout fires
      await user.click(screen.getByRole('button', { name: 'Export CSV' }));
      await waitFor(() => expect(clickedAnchors).toHaveLength(2));
      expect(clickedAnchors[1]).toMatchObject({
        rel: 'noopener',
        display: 'none',
        href: 'blob:mock-2',
      });
      expect(clickedAnchors[1]?.download).toMatch(/\.csv$/);
      expect(document.querySelector('a[href="blob:mock-2"]')).toBeNull();

      // Unmount immediately: pending revoke timers must be flushed & revoked synchronously
      view.unmount();
      expect(revokedUrls).toContain('blob:mock-1');
      expect(revokedUrls).toContain('blob:mock-2');

      // Verify in-flight transcript download receives an AbortSignal and aborts cleanly on unmount
      let capturedSignal: AbortSignal | undefined;
      const transcriptSpy = vi
        .spyOn(consoleApi, 'exportAdminSessionTranscript')
        .mockImplementation((_id, signal) => {
          capturedSignal = signal;
          return new Promise((_resolve, reject) => {
            signal?.addEventListener('abort', () => {
              reject(new DOMException('Aborted', 'AbortError'));
            });
          });
        });
      try {
        const abortView = renderRoutes(createRoutes, {
          route: `/admin/sessions/${SESSION_ID}`,
          auth: 'admin',
        });
        await screen.findByText('Build an exportable site');
        await user.click(screen.getByRole('button', { name: 'Download .md' }));
        await waitFor(() =>
          expect(
            screen.getByRole('button', { name: 'Downloading…' }),
          ).toBeDisabled(),
        );
        expect(capturedSignal).toBeDefined();
        expect(capturedSignal?.aborted).toBe(false);
        abortView.unmount();
        expect(capturedSignal?.aborted).toBe(true);
      } finally {
        transcriptSpy.mockRestore();
      }
    } finally {
      createObjectUrlSpy.mockRestore();
      revokeObjectUrlSpy.mockRestore();
      anchorClickSpy.mockRestore();
    }
  });

  test('Should prevent stale collection responses from overwriting newer collection records on rapid switching', async () => {
    seedMockAccount({
      id: TESTER_ID,
      username: 'tester',
      role: 'user',
    });
    const orderRecord = makeSiteDataRecord({
      id: 'rec-order-1',
      collection: 'orders',
      line: 1,
      submitted_at: '2026-12-31T09:00:00Z',
      data: { customer: 'Order Bob' },
    });
    const leadRecord = makeSiteDataRecord({
      id: 'rec-lead-1',
      collection: 'leads',
      line: 1,
      submitted_at: '2026-12-31T09:10:00Z',
      data: { customer: 'Lead Alice' },
    });
    seedMockSession({
      ownerId: TESTER_ID,
      session: makeSession({ id: SESSION_ID, title: 'Multi-Collection Site' }),
      data: {
        records: [orderRecord, leadRecord],
      },
    });
    configureMockAuth({ user: MOCK_ADMIN_USER });

    const allCollectionsMeta = [
      makeSiteDataCollection({ name: 'orders', record_count: 1 }),
      makeSiteDataCollection({ name: 'leads', record_count: 1 }),
    ];

    let releaseOrders: () => void = () => {};
    const ordersGate = new Promise<void>((resolve) => {
      releaseOrders = resolve;
    });
    let ordersSignal: AbortSignal | undefined;

    const getDataSpy = vi
      .spyOn(consoleApi, 'getAdminSessionData')
      .mockImplementation(async (_id, options) => {
        const col = options?.collection;
        if (col === 'orders') {
          ordersSignal = options?.signal;
          // Resolve even after abort to verify generation counter ALSO protects state.
          await ordersGate;
          return makeSiteDataResponse({
            collections: allCollectionsMeta,
            records: [orderRecord],
            total_records: 1,
          });
        }
        if (col === 'leads') {
          return makeSiteDataResponse({
            collections: allCollectionsMeta,
            records: [leadRecord],
            total_records: 1,
          });
        }
        return makeSiteDataResponse({
          collections: allCollectionsMeta,
          records: [orderRecord, leadRecord],
          total_records: 2,
        });
      });

    try {
      const user = userEvent.setup();
      renderRoutes(createRoutes, {
        route: `/admin/sessions/${SESSION_ID}`,
        auth: 'admin',
      });
      await screen.findByText('Multi-Collection Site');
      await user.click(screen.getByRole('tab', { name: 'Form submissions' }));
      expect(await screen.findByText('Order Bob')).toBeInTheDocument();
      expect(screen.getByText('Lead Alice')).toBeInTheDocument();

      const select = screen.getByLabelText('Collection');
      // Rapidly switch to orders (slow) then immediately to leads (fast)
      await user.selectOptions(select, 'orders');
      await user.selectOptions(select, 'leads');

      await waitFor(() => {
        expect(screen.queryByText('Order Bob')).not.toBeInTheDocument();
      });
      expect(screen.getByText('Lead Alice')).toBeInTheDocument();
      expect(ordersSignal?.aborted).toBe(true);

      // Resolve the slower stale orders response and confirm it does NOT overwrite leads
      releaseOrders();
      await new Promise((resolve) => setTimeout(resolve, 40));
      expect(screen.getByText('Lead Alice')).toBeInTheDocument();
      expect(screen.queryByText('Order Bob')).not.toBeInTheDocument();
    } finally {
      getDataSpy.mockRestore();
    }
  });

  test('Should reset inspector state and collection filter when navigating directly between two /admin/sessions/:sessionId routes', async () => {
    seedMockAccount({
      id: TESTER_ID,
      username: 'tester',
      role: 'user',
    });
    const firstRecord = makeSiteDataRecord({
      id: 'rec-first',
      collection: 'orders',
      line: 1,
      submitted_at: '2026-12-31T09:00:00Z',
      data: { customer: 'First Customer' },
    });
    const secondRecord = makeSiteDataRecord({
      id: 'rec-second',
      collection: 'signups',
      line: 1,
      submitted_at: '2026-12-31T10:00:00Z',
      data: { email: 'second@example.com' },
    });
    seedMockSession({
      ownerId: TESTER_ID,
      session: makeSession({ id: SESSION_ID, title: 'First Inspected Site' }),
      messages: [makeMessage('m-1', 'user', 'First session prompt')],
      data: { records: [firstRecord] },
    });
    seedMockSession({
      ownerId: MOCK_ADMIN_ID,
      session: makeSession({
        id: OTHER_SESSION_ID,
        title: 'Second Inspected Site',
      }),
      messages: [makeMessage('m-2', 'user', 'Second session prompt')],
      data: { records: [secondRecord] },
    });
    configureMockAuth({ user: MOCK_ADMIN_USER });

    const secondSessionCollectionsRequested: (string | null)[] = [];
    worker.use(
      http.get(
        `${adminSessionsUrl}/${OTHER_SESSION_ID}/data`,
        ({ request }) => {
          const col = new URL(request.url).searchParams.get('collection');
          secondSessionCollectionsRequested.push(col);
          return HttpResponse.json(
            makeSiteDataResponse({
              collections: [
                makeSiteDataCollection({ name: 'signups', record_count: 1 }),
              ],
              records: col === null || col === 'signups' ? [secondRecord] : [],
              total_records: col === null || col === 'signups' ? 1 : 0,
            }),
          );
        },
      ),
    );

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, {
      route: `/admin/sessions/${SESSION_ID}`,
      auth: 'admin',
    });
    expect(await screen.findByText('First Inspected Site')).toBeInTheDocument();

    // Switch to Form submissions and select 'orders' collection on session 1
    await user.click(screen.getByRole('tab', { name: 'Form submissions' }));
    expect(await screen.findByText('First Customer')).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText('Collection'), 'orders');
    expect(screen.getByLabelText('Collection')).toHaveValue('orders');

    // Navigate directly to session 2
    await act(async () => {
      await view.router.navigate(`/admin/sessions/${OTHER_SESSION_ID}`);
    });
    expect(
      await screen.findByText('Second Inspected Site'),
    ).toBeInTheDocument();
    expect(
      await screen.findByText('Second session prompt'),
    ).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Chat history' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(screen.queryByText('First Inspected Site')).not.toBeInTheDocument();

    // Switching to Form submissions on session 2 must NOT carry over 'orders'
    await user.click(screen.getByRole('tab', { name: 'Form submissions' }));
    expect(await screen.findByText('second@example.com')).toBeInTheDocument();
    expect(screen.getByLabelText('Collection')).toHaveValue('');
    expect(secondSessionCollectionsRequested).toEqual([null]);
  });

  test('Should render untrusted chat messages and form submission records safely without XSS execution', async () => {
    const xssMessage =
      '<img src=x onerror="window.__xssMsg=1"><script>window.__xssScript=1</script>Untrusted prompt';
    const xssRecordValue =
      '<img src=x onerror="window.__xssData=1"><script>window.__xssDataScript=1</script>Untrusted field';

    seedMockAccount({
      id: TESTER_ID,
      username: 'tester',
      role: 'user',
    });
    seedMockSession({
      ownerId: TESTER_ID,
      session: makeSession({ id: SESSION_ID, title: 'XSS Safety Site' }),
      messages: [
        makeMessage('m-xss-1', 'user', xssMessage),
        makeMessage('m-xss-2', 'assistant', `Echo: ${xssMessage}`),
      ],
      data: {
        records: [
          makeSiteDataRecord({
            id: 'rec-xss-1',
            collection: 'feedback',
            line: 1,
            submitted_at: '2026-12-31T10:30:00Z',
            data: { note: xssRecordValue },
          }),
        ],
      },
    });
    configureMockAuth({ user: MOCK_ADMIN_USER });

    const user = userEvent.setup();
    renderRoutes(createRoutes, {
      route: `/admin/sessions/${SESSION_ID}`,
      auth: 'admin',
    });
    expect(await screen.findByText('XSS Safety Site')).toBeInTheDocument();
    const inspector = document.querySelector(
      `[data-admin-session-inspector="${SESSION_ID}"]`,
    );
    expect(inspector).not.toBeNull();
    expect(await screen.findByText(xssMessage)).toBeInTheDocument();
    expect(inspector?.querySelector('script')).toBeNull();
    expect(inspector?.querySelector('img[onerror]')).toBeNull();

    // Check Form submissions table + expanded JSON view
    await user.click(screen.getByRole('tab', { name: 'Form submissions' }));
    expect(await screen.findByText(xssRecordValue)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'View JSON' }));
    expect(inspector?.querySelector('script')).toBeNull();
    expect(inspector?.querySelector('img[onerror]')).toBeNull();

    const win = window as unknown as Record<string, unknown>;
    expect(win.__xssMsg).toBeUndefined();
    expect(win.__xssScript).toBeUndefined();
    expect(win.__xssData).toBeUndefined();
    expect(win.__xssDataScript).toBeUndefined();
  });
});
