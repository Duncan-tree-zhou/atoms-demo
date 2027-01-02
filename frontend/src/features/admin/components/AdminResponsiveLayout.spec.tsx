import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import {
  configureMockAuth,
  MOCK_ADMIN_ID,
  MOCK_ADMIN_USER,
  MOCK_USER_ID,
  seedMockAccount,
  seedMockSession,
} from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  installMockWebSocket,
  makeProviderUsage,
  makeSession,
  makeSiteDataRecord,
  OTHER_SESSION_ID,
  publishedUrl,
  SESSION_ID,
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

const HEAVY_USER_ID = '22222222-2222-4222-8222-222222222222';
const IDLE_USER_ID = '33333333-3333-4333-8333-333333333333';
const DISABLED_USER_ID = '44444444-4444-4444-8444-444444444444';

beforeEach(async () => {
  installMockWebSocket();
  localStorage.setItem('atoms.login.locale.v1', 'en');
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

function expectDocumentNoHorizontalOverflow() {
  expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
    window.innerWidth,
  );
}

function expectRectInsideViewport(rect: DOMRect) {
  expect(rect.left).toBeGreaterThanOrEqual(0);
  expect(rect.top).toBeGreaterThanOrEqual(0);
  expect(rect.right).toBeLessThanOrEqual(window.innerWidth + 1);
  expect(rect.bottom).toBeLessThanOrEqual(window.innerHeight + 1);
}

function expectHorizontallyInsideViewport(rect: DOMRect) {
  expect(rect.left).toBeGreaterThanOrEqual(0);
  expect(rect.right).toBeLessThanOrEqual(window.innerWidth + 1);
}

describe('Admin responsive layout & portalled user actions menu (Issue #217)', () => {
  test('Should render /admin/users with zero clipping and zero horizontal scroll at 1280x900 & 1440x900, and run all portalled menu actions', async () => {
    seedMockAccount({
      id: HEAVY_USER_ID,
      username: 'heavy-builder',
      role: 'user',
      max_retained_sessions: 10,
      last_login_at: '2026-12-31T10:15:00Z',
    });
    seedMockAccount({
      id: IDLE_USER_ID,
      username: 'zero-sessions',
      role: 'user',
      max_retained_sessions: 8,
      last_login_at: '2026-12-30T14:20:00Z',
    });
    seedMockAccount({
      id: DISABLED_USER_ID,
      username: 'paused-account',
      role: 'user',
      is_active: false,
      max_retained_sessions: 5,
      last_login_at: null,
    });
    for (let i = 1; i <= 6; i += 1) {
      const id = `aaaaaaaa-aaaa-4aaa-8aaa-${String(i).padStart(12, '0')}`;
      seedMockSession({
        ownerId: HEAVY_USER_ID,
        session: makeSession({
          id,
          title: `Heavy Site ${i}`,
          updated_at: '2026-12-31T09:00:00Z',
        }),
        usage: {
          by_provider: [
            makeProviderUsage({
              provider: 'deepseek',
              input_tokens: 10_000,
              output_tokens: 5000,
              total_tokens: 15_000,
              request_count: 3,
            }),
          ],
        },
      });
    }
    configureMockAuth({ user: MOCK_ADMIN_USER });

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, {
      route: '/admin/users',
      auth: 'admin',
    });

    const table = await screen.findByRole('table', {
      name: 'Platform user accounts',
    });
    const scrollWrapper = table.closest<HTMLElement>(
      '[data-admin-users-scroll="true"]',
    );
    expect(scrollWrapper).not.toBeNull();
    if (!scrollWrapper) throw new Error('Missing users scroll wrapper');

    // Programmatic zero-clipping & zero-horizontal-scroll check at 1280x900
    expectDocumentNoHorizontalOverflow();
    expect(scrollWrapper.scrollWidth).toBeLessThanOrEqual(
      scrollWrapper.clientWidth,
    );

    // No redundant inline "Edit quota" buttons anywhere in the table
    expect(
      within(table).queryByRole('button', { name: /edit.*quota/i }),
    ).not.toBeInTheDocument();

    const heavyRow = within(table).getByText('heavy-builder').closest('tr');
    const adminRow = within(table)
      .getByText(MOCK_ADMIN_USER.username)
      .closest('tr');
    const zeroRow = within(table).getByText('zero-sessions').closest('tr');
    if (!heavyRow || !adminRow || !zeroRow) {
      throw new Error('Missing expected user rows');
    }

    expect(within(heavyRow).getByText('6 / 10')).toBeVisible();
    const heavyEditBtn = within(heavyRow).getByRole('button', {
      name: 'Edit heavy-builder',
    });
    const heavyTrigger = within(heavyRow).getByRole('button', {
      name: 'More actions for heavy-builder',
    });
    expect(heavyTrigger).toHaveAttribute('aria-haspopup', 'menu');
    expect(heavyTrigger).toHaveAttribute('aria-expanded', 'false');
    expectRectInsideViewport(heavyEditBtn.getBoundingClientRect());
    expectRectInsideViewport(heavyTrigger.getBoundingClientRect());

    // Open heavy-builder menu: portalled into document.body, completely inside viewport,
    // and displays "Delete user's 6 sessions first" under disabled Delete.
    await user.click(heavyTrigger);
    expect(heavyTrigger).toHaveAttribute('aria-expanded', 'true');
    const heavyMenu = await screen.findByRole('menu', {
      name: 'Actions for heavy-builder',
    });
    expect(heavyMenu.parentElement).toBe(document.body);
    expect(getComputedStyle(heavyMenu).position).toBe('fixed');
    expectRectInsideViewport(heavyMenu.getBoundingClientRect());
    expect(
      within(heavyMenu).getByRole('menuitem', {
        name: 'Delete heavy-builder',
      }),
    ).toBeDisabled();
    expect(
      within(heavyMenu).getByText("Delete user's 6 sessions first"),
    ).toBeVisible();

    // Keyboard ArrowDown / ArrowUp navigates enabled items cleanly (skipping disabled Delete)
    const resetItem = within(heavyMenu).getByRole('menuitem', {
      name: 'Reset password for heavy-builder',
    });
    const signOutItem = within(heavyMenu).getByRole('menuitem', {
      name: 'Sign out heavy-builder',
    });
    const disableItem = within(heavyMenu).getByRole('menuitem', {
      name: 'Disable heavy-builder',
    });
    expect(resetItem).toHaveFocus();
    await user.keyboard('{ArrowDown}');
    expect(signOutItem).toHaveFocus();
    await user.keyboard('{ArrowDown}');
    expect(disableItem).toHaveFocus();
    await user.keyboard('{ArrowDown}');
    expect(resetItem).toHaveFocus();
    await user.keyboard('{ArrowUp}');
    expect(disableItem).toHaveFocus();

    // Single open menu at a time: clicking admin's trigger closes heavy-builder's menu
    const adminTrigger = within(adminRow).getByRole('button', {
      name: `More actions for ${MOCK_ADMIN_USER.username}`,
    });
    await user.click(adminTrigger);
    expect(
      screen.queryByRole('menu', { name: 'Actions for heavy-builder' }),
    ).not.toBeInTheDocument();
    const adminMenu = await screen.findByRole('menu', {
      name: `Actions for ${MOCK_ADMIN_USER.username}`,
    });
    expect(document.querySelectorAll('[role="menu"]')).toHaveLength(1);
    expectRectInsideViewport(adminMenu.getBoundingClientRect());
    expect(
      within(adminMenu).getByText('Use Change password for your own account'),
    ).toBeVisible();
    expect(
      within(adminMenu).getByText(
        'Use Sign out in the header for your own session',
      ),
    ).toBeVisible();
    expect(
      within(adminMenu).getByText('Cannot disable your own account'),
    ).toBeVisible();
    expect(
      within(adminMenu).getByText('Cannot delete your own account'),
    ).toBeVisible();

    // Escape closes menu and returns focus to trigger
    await user.keyboard('{Escape}');
    expect(
      screen.queryByRole('menu', {
        name: `Actions for ${MOCK_ADMIN_USER.username}`,
      }),
    ).not.toBeInTheDocument();
    expect(adminTrigger).toHaveFocus();

    // Click-outside closes open menu
    await user.click(heavyTrigger);
    await screen.findByRole('menu', { name: 'Actions for heavy-builder' });
    await user.click(screen.getByRole('heading', { name: 'Users' }));
    expect(
      screen.queryByRole('menu', { name: 'Actions for heavy-builder' }),
    ).not.toBeInTheDocument();

    // Execute Reset password via menu
    await user.click(heavyTrigger);
    await user.click(
      within(
        await screen.findByRole('menu', { name: 'Actions for heavy-builder' }),
      ).getByRole('menuitem', { name: 'Reset password for heavy-builder' }),
    );
    const resetDialog = await screen.findByRole('dialog', {
      name: /Reset password for “heavy-builder”/,
    });
    await user.click(
      within(resetDialog).getByRole('button', { name: 'Generate' }),
    );
    await user.click(
      within(resetDialog).getByRole('button', { name: 'Reset password' }),
    );
    expect(
      await screen.findByText(
        'Password reset for heavy-builder. Active sessions have been signed out.',
      ),
    ).toBeVisible();

    // Execute Sign out via menu
    await user.click(heavyTrigger);
    await user.click(
      within(
        await screen.findByRole('menu', { name: 'Actions for heavy-builder' }),
      ).getByRole('menuitem', { name: 'Sign out heavy-builder' }),
    );
    const revokeDialog = await screen.findByRole('dialog', {
      name: /Sign out “heavy-builder” everywhere/,
    });
    await user.click(
      within(revokeDialog).getByRole('button', {
        name: 'Sign out heavy-builder',
      }),
    );
    expect(
      await screen.findByText(
        'Signed out all active sessions for heavy-builder.',
      ),
    ).toBeVisible();

    // Execute Disable -> Enable via menu
    await user.click(heavyTrigger);
    await user.click(
      within(
        await screen.findByRole('menu', { name: 'Actions for heavy-builder' }),
      ).getByRole('menuitem', { name: 'Disable heavy-builder' }),
    );
    const disableDialog = await screen.findByRole('dialog', {
      name: /Disable account “heavy-builder”/,
    });
    await user.click(
      within(disableDialog).getByRole('button', {
        name: 'Disable heavy-builder',
      }),
    );
    expect(await screen.findByText(/Disabled heavy-builder\./)).toBeVisible();

    await user.click(
      within(
        within(table).getByText('heavy-builder').closest('tr') as HTMLElement,
      ).getByRole('button', { name: 'More actions for heavy-builder' }),
    );
    await user.click(
      within(
        await screen.findByRole('menu', { name: 'Actions for heavy-builder' }),
      ).getByRole('menuitem', { name: 'Enable heavy-builder' }),
    );
    expect(await screen.findByText(/Re-enabled heavy-builder\./)).toBeVisible();

    // Execute Delete via menu on 0-session user
    const zeroTrigger = within(zeroRow).getByRole('button', {
      name: 'More actions for zero-sessions',
    });
    await user.click(zeroTrigger);
    await user.click(
      within(
        await screen.findByRole('menu', { name: 'Actions for zero-sessions' }),
      ).getByRole('menuitem', { name: 'Delete zero-sessions' }),
    );
    const deleteDialog = await screen.findByRole('dialog', {
      name: /Delete user “zero-sessions”/,
    });
    await user.click(
      within(deleteDialog).getByRole('button', {
        name: 'Delete zero-sessions',
      }),
    );
    expect(
      await screen.findByText('Deleted user zero-sessions.'),
    ).toBeVisible();
    expect(within(table).queryByText('zero-sessions')).not.toBeInTheDocument();

    // Verify 1440x900 also has zero horizontal scroll
    await page.viewport(1440, 900);
    await waitFor(() => {
      expectDocumentNoHorizontalOverflow();
      expect(scrollWrapper.scrollWidth).toBeLessThanOrEqual(
        scrollWrapper.clientWidth,
      );
    });

    view.unmount();
  });

  test('Should flip the portalled Actions menu upward near the bottom edge of the viewport and close on scroll or resize', async () => {
    for (let i = 1; i <= 14; i += 1) {
      seedMockAccount({
        id: `bbbbbbbb-bbbb-4bbb-8bbb-${String(i).padStart(12, '0')}`,
        username: `user-${String(i).padStart(2, '0')}`,
        role: 'user',
        max_retained_sessions: 10,
      });
    }
    configureMockAuth({ user: MOCK_ADMIN_USER });

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, {
      route: '/admin/users',
      auth: 'admin',
    });

    const table = await screen.findByRole('table', {
      name: 'Platform user accounts',
    });
    const lastRow = within(table).getByText('user-14').closest('tr');
    if (!lastRow) throw new Error('Missing user-14 row');

    // Scroll so user-14 sits near the bottom of the 900px viewport and let scroll settle
    lastRow.scrollIntoView({ block: 'end' });
    await new Promise((resolve) =>
      requestAnimationFrame(() => resolve(undefined)),
    );
    await new Promise((resolve) =>
      requestAnimationFrame(() => resolve(undefined)),
    );
    const lastTrigger = within(lastRow).getByRole('button', {
      name: 'More actions for user-14',
    });
    await user.click(lastTrigger);

    const menu = await screen.findByRole('menu', {
      name: 'Actions for user-14',
    });
    expect(menu).toHaveAttribute('data-menu-placement', 'top');
    expectRectInsideViewport(menu.getBoundingClientRect());

    // External scroll closes the open menu
    act(() => {
      window.dispatchEvent(new Event('scroll'));
    });
    await waitFor(() =>
      expect(
        screen.queryByRole('menu', { name: 'Actions for user-14' }),
      ).not.toBeInTheDocument(),
    );

    // Resize closes the open menu
    await user.click(lastTrigger);
    await screen.findByRole('menu', { name: 'Actions for user-14' });
    act(() => {
      window.dispatchEvent(new Event('resize'));
    });
    await waitFor(() =>
      expect(
        screen.queryByRole('menu', { name: 'Actions for user-14' }),
      ).not.toBeInTheDocument(),
    );

    view.unmount();
  });

  test('Should render stacked mobile cards on 390x844 for /admin/users and /admin/sessions with zero horizontal overflow and working actions', async () => {
    await page.viewport(390, 844);
    seedMockAccount({
      id: MOCK_USER_ID,
      username: 'mobile-tester',
      role: 'user',
      max_retained_sessions: 10,
      last_login_at: '2026-12-31T08:00:00Z',
    });
    seedMockAccount({
      id: IDLE_USER_ID,
      username: 'mobile-removable',
      role: 'user',
      max_retained_sessions: 5,
    });
    seedMockSession({
      ownerId: MOCK_USER_ID,
      session: makeSession({
        id: SESSION_ID,
        title: 'Neighborhood Coffee Roasters',
        status: 'idle',
        published_url: publishedUrl(SESSION_ID),
        published_at: '2026-12-31T09:00:00Z',
        updated_at: '2026-12-31T09:10:00Z',
      }),
      routeNames: ['coffee-roasters'],
      data: {
        records: [
          makeSiteDataRecord({
            id: 'rec-mobile-1',
            collection: 'orders',
            line: 1,
            submitted_at: '2026-12-31T09:15:00Z',
            data: { customer: 'Lin' },
          }),
        ],
      },
      usage: {
        by_provider: [
          makeProviderUsage({
            provider: 'deepseek',
            input_tokens: 20_000,
            output_tokens: 5000,
            total_tokens: 25_000,
            request_count: 4,
          }),
        ],
      },
    });
    seedMockSession({
      ownerId: MOCK_ADMIN_ID,
      session: makeSession({
        id: OTHER_SESSION_ID,
        title: 'Internal Draft Workspace',
        status: 'idle',
        published_url: null,
        updated_at: '2026-12-31T07:00:00Z',
      }),
    });
    configureMockAuth({ user: MOCK_ADMIN_USER });

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, {
      route: '/admin/users',
      auth: 'admin',
    });

    // 1. Mobile /admin/users stacked cards (desktop table hidden/unmounted)
    const usersCardList = await waitFor(() => {
      const list = document.querySelector<HTMLElement>(
        '[data-admin-users-cards="true"]',
      );
      expect(list).not.toBeNull();
      return list as HTMLElement;
    });
    expect(
      screen.queryByRole('table', { name: 'Platform user accounts' }),
    ).not.toBeInTheDocument();
    expectDocumentNoHorizontalOverflow();

    const userCards = Array.from(
      usersCardList.querySelectorAll<HTMLElement>('[data-admin-user-card]'),
    );
    expect(userCards.length).toBeGreaterThanOrEqual(3);
    for (const card of userCards) {
      expect(card.scrollWidth).toBeLessThanOrEqual(card.clientWidth);
      expectHorizontallyInsideViewport(card.getBoundingClientRect());
    }

    const adminCard = usersCardList.querySelector<HTMLElement>(
      `[data-admin-user-card="${MOCK_ADMIN_USER.username}"]`,
    );
    const mobileTesterCard = usersCardList.querySelector<HTMLElement>(
      '[data-admin-user-card="mobile-tester"]',
    );
    if (!adminCard || !mobileTesterCard) {
      throw new Error('Missing expected mobile user cards');
    }
    expect(within(adminCard).getByText('You')).toBeVisible();
    expect(within(adminCard).getByText('admin')).toBeVisible();
    expect(within(adminCard).getByText('Active')).toBeVisible();
    expect(within(mobileTesterCard).getByText('1 / 10')).toBeVisible();
    expect(within(mobileTesterCard).getByText('25k')).toBeVisible();

    // Mobile Edit modal works cleanly
    await user.click(
      within(mobileTesterCard).getByRole('button', {
        name: 'Edit mobile-tester',
      }),
    );
    const editDialog = await screen.findByRole('dialog', {
      name: /Edit user “mobile-tester”/,
    });
    const quotaInput = within(editDialog).getByLabelText(
      'Max retained sessions',
    );
    await user.clear(quotaInput);
    await user.type(quotaInput, '12');
    await user.click(
      within(editDialog).getByRole('button', { name: 'Save changes' }),
    );
    expect(
      await screen.findByText('Updated session quota for mobile-tester to 12.'),
    ).toBeVisible();
    expect(within(mobileTesterCard).getByText('1 / 12')).toBeVisible();
    expectDocumentNoHorizontalOverflow();

    // Mobile ⋯ Actions menu stays inside 390x844 viewport and executes actions
    await user.click(
      within(mobileTesterCard).getByRole('button', {
        name: 'More actions for mobile-tester',
      }),
    );
    const mobileMenu = await screen.findByRole('menu', {
      name: 'Actions for mobile-tester',
    });
    expectRectInsideViewport(mobileMenu.getBoundingClientRect());
    expect(
      within(mobileMenu).getByRole('menuitem', {
        name: 'Delete mobile-tester',
      }),
    ).toBeDisabled();
    expect(
      within(mobileMenu).getByText("Delete user's 1 session first"),
    ).toBeVisible();
    await user.click(
      within(mobileMenu).getByRole('menuitem', {
        name: 'Sign out mobile-tester',
      }),
    );
    const mobileRevokeDialog = await screen.findByRole('dialog', {
      name: /Sign out “mobile-tester” everywhere/,
    });
    await user.click(
      within(mobileRevokeDialog).getByRole('button', {
        name: 'Sign out mobile-tester',
      }),
    );
    expect(
      await screen.findByText(
        'Signed out all active sessions for mobile-tester.',
      ),
    ).toBeVisible();
    expectDocumentNoHorizontalOverflow();

    // 2. Mobile /admin/sessions stacked cards
    await user.click(screen.getByRole('tab', { name: 'All Sessions' }));
    await waitFor(() =>
      expect(view.router.state.location.pathname).toBe('/admin/sessions'),
    );
    const sessionsCardList = await waitFor(() => {
      const list = document.querySelector<HTMLElement>(
        '[data-admin-sessions-cards="true"]',
      );
      expect(list).not.toBeNull();
      return list as HTMLElement;
    });
    expect(
      screen.queryByRole('table', { name: 'All retained sessions' }),
    ).not.toBeInTheDocument();
    expectDocumentNoHorizontalOverflow();

    const sessionCards = Array.from(
      sessionsCardList.querySelectorAll<HTMLElement>(
        '[data-admin-session-card]',
      ),
    );
    expect(sessionCards).toHaveLength(2);
    for (const card of sessionCards) {
      expect(card.scrollWidth).toBeLessThanOrEqual(card.clientWidth);
      expectHorizontallyInsideViewport(card.getBoundingClientRect());
    }

    const coffeeCard = sessionsCardList.querySelector<HTMLElement>(
      `[data-admin-session-card="${SESSION_ID}"]`,
    );
    const draftCard = sessionsCardList.querySelector<HTMLElement>(
      `[data-admin-session-card="${OTHER_SESSION_ID}"]`,
    );
    if (!coffeeCard || !draftCard) {
      throw new Error('Missing expected mobile session cards');
    }

    // Verify metadata and preferred short-slug published link
    expect(
      within(coffeeCard).getByText('Neighborhood Coffee Roasters'),
    ).toBeVisible();
    expect(within(coffeeCard).getByText('mobile-tester')).toBeVisible();
    expect(within(coffeeCard).getByText('25k')).toBeVisible();
    const publishedLink = within(coffeeCard).getByRole('link', {
      name: 'Open published site for Neighborhood Coffee Roasters',
    });
    expect(publishedLink).toHaveTextContent('/p/coffee-roasters/');
    expect(publishedLink.getAttribute('href')).toMatch(
      /\/p\/coffee-roasters\/$/,
    );

    // Unpublished session displays "—" in Published field
    expect(within(draftCard).getByText('—')).toBeVisible();

    // Mobile Delete button opens Force delete dialog
    await user.click(
      within(draftCard).getByRole('button', {
        name: 'Force delete Internal Draft Workspace',
      }),
    );
    const deleteSessionDialog = await screen.findByRole('dialog', {
      name: 'Force delete session',
    });
    expectDocumentNoHorizontalOverflow();
    await user.click(
      within(deleteSessionDialog).getByRole('button', { name: 'Close' }),
    );

    // Mobile Inspect link navigates to read-only inspector
    await user.click(
      within(coffeeCard).getByRole('link', {
        name: 'Inspect Neighborhood Coffee Roasters',
      }),
    );
    await waitFor(() =>
      expect(view.router.state.location.pathname).toBe(
        `/admin/sessions/${SESSION_ID}`,
      ),
    );
    expect(await screen.findByText('Read-only admin view')).toBeVisible();
    expectDocumentNoHorizontalOverflow();

    view.unmount();
  });
});
