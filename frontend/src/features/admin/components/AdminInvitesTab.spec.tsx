import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { createRoutes } from '@/routes';
import {
  adminInvitesUrl,
  adminUsersUrl,
  configureMockAuth,
  installMockWebSocket,
  MOCK_ADMIN_USER,
  MOCK_USER_ID,
  seedMockAccount,
  seedMockInvite,
  stubClipboard,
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

describe('Admin Invites tab (/admin/invites) & Users lifetime token quota (Issue #226)', () => {
  test('Should guard /admin/invites for unauthenticated and non-admin callers and support keyboard tab navigation across all 4 tabs', async () => {
    configureMockAuth({ user: null });
    let inviteCalls = 0;
    worker.use(
      http.get(adminInvitesUrl, () => {
        inviteCalls += 1;
        return HttpResponse.json({ invites: [], total: 0 });
      }),
    );

    const unauthView = renderRoutes(createRoutes, {
      route: '/admin/invites',
      auth: 'boot',
    });
    await waitFor(() =>
      expect(unauthView.router.state.location.pathname).toBe('/login'),
    );
    expect(unauthView.router.state.location.search).toBe(
      '?next=%2Fadmin%2Finvites',
    );
    unauthView.unmount();

    const nonAdminView = renderRoutes(createRoutes, {
      route: '/admin/invites',
      auth: 'authenticated',
    });
    expect(
      await screen.findByRole('heading', { name: 'Admin access required' }),
    ).toBeVisible();
    expect(inviteCalls).toBe(0);
    nonAdminView.unmount();

    // Admin keyboard navigation reaches Invites tab via ArrowRight / End.
    worker.resetHandlers();
    configureMockAuth({ user: MOCK_ADMIN_USER });
    const user = userEvent.setup();
    const adminView = renderRoutes(createRoutes, {
      route: '/admin/users',
      auth: 'admin',
    });
    const usersTab = await screen.findByRole('tab', { name: 'Users' });
    usersTab.focus();
    expect(usersTab).toHaveFocus();
    await user.keyboard('{ArrowRight}');
    await waitFor(() =>
      expect(adminView.router.state.location.pathname).toBe('/admin/invites'),
    );
    const invitesTab = screen.getByRole('tab', { name: 'Invites' });
    expect(invitesTab).toHaveFocus();
    expect(invitesTab).toHaveAttribute('aria-selected', 'true');
    expect(
      await screen.findByRole('heading', { name: 'Invites' }),
    ).toBeVisible();
    adminView.unmount();
  });

  test('Should render /admin/invites with zero horizontal scroll at 1280x900, create invite with one-time copy link/code, and revoke with confirmation', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    seedMockInvite({
      id: '11111111-1111-4111-8111-111111111101',
      code: 'AETH-ACTV1-22222-33333-44444',
      note: 'Beta cohort wave 1 with a longer descriptive label',
      max_uses: 5,
      used_count: 2,
      default_max_retained_sessions: 3,
      default_max_total_tokens: 5_000_000,
      expires_at: '2027-02-01T12:00:00Z',
      created_at: '2027-01-02T12:00:00Z',
    });
    seedMockInvite({
      id: '11111111-1111-4111-8111-111111111102',
      code: 'AETH-EXHST-22222-33333-44444',
      note: 'Single use claimed',
      max_uses: 1,
      used_count: 1,
      default_max_retained_sessions: 3,
      default_max_total_tokens: null,
      expires_at: null,
      created_at: '2027-01-02T11:00:00Z',
    });
    seedMockInvite({
      id: '11111111-1111-4111-8111-111111111103',
      code: 'AETH-EXPRD-22222-33333-44444',
      note: 'Old trial',
      max_uses: 3,
      used_count: 0,
      expires_at: '2026-01-01T00:00:00Z',
      created_at: '2027-01-02T10:00:00Z',
    });
    seedMockInvite({
      id: '11111111-1111-4111-8111-111111111104',
      code: 'AETH-REVKD-22222-33333-44444',
      note: 'Revoked batch',
      max_uses: 10,
      used_count: 0,
      revoked_at: '2027-01-02T09:30:00Z',
      created_at: '2027-01-02T09:00:00Z',
    });

    const user = userEvent.setup();
    const copiedTexts: string[] = [];
    const restoreClipboard = stubClipboard(async (text) => {
      copiedTexts.push(text);
    });

    try {
      const view = renderRoutes(createRoutes, {
        route: '/admin/invites',
        auth: 'admin',
      });

      const table = await screen.findByRole('table', {
        name: 'Admin invite codes',
      });
      const scrollWrapper = table.closest<HTMLElement>(
        '[data-admin-invites-scroll="true"]',
      );
      if (!scrollWrapper) throw new Error('Missing invites scroll wrapper');

      // Zero horizontal scroll at 1280x900
      expectDocumentNoHorizontalOverflow();
      expect(scrollWrapper.scrollWidth).toBeLessThanOrEqual(
        scrollWrapper.clientWidth,
      );

      // Verify all 4 statuses and Revoke button states
      const activeRow = table.querySelector<HTMLElement>(
        '[data-admin-invite-row="AETH-ACTV1"]',
      );
      const exhaustedRow = table.querySelector<HTMLElement>(
        '[data-admin-invite-row="AETH-EXHST"]',
      );
      const expiredRow = table.querySelector<HTMLElement>(
        '[data-admin-invite-row="AETH-EXPRD"]',
      );
      const revokedRow = table.querySelector<HTMLElement>(
        '[data-admin-invite-row="AETH-REVKD"]',
      );
      if (!activeRow || !exhaustedRow || !expiredRow || !revokedRow) {
        throw new Error('Missing invite rows');
      }

      expect(within(activeRow).getByText('Active')).toBeVisible();
      expect(within(activeRow).getByText('2 / 5')).toBeVisible();
      expect(
        within(activeRow).getByText('3 sessions · 5M tokens'),
      ).toBeVisible();
      expect(
        within(activeRow).getByRole('button', {
          name: 'Revoke invite AETH-ACTV1',
        }),
      ).toBeEnabled();

      expect(within(exhaustedRow).getByText('Exhausted')).toBeVisible();
      expect(
        within(exhaustedRow).getByText('3 sessions · Unlimited'),
      ).toBeVisible();
      expect(within(exhaustedRow).getByText('Never')).toBeVisible();
      expect(
        within(exhaustedRow).getByRole('button', {
          name: 'Revoke invite AETH-EXHST',
        }),
      ).toBeDisabled();

      expect(within(expiredRow).getByText('Expired')).toBeVisible();
      expect(
        within(expiredRow).getByRole('button', {
          name: 'Revoke invite AETH-EXPRD',
        }),
      ).toBeDisabled();

      expect(within(revokedRow).getByText('Revoked')).toBeVisible();
      expect(
        within(revokedRow).getByRole('button', {
          name: 'Revoke invite AETH-REVKD',
        }),
      ).toBeDisabled();

      // Open + Create Invite modal and create an invite
      await user.click(screen.getByRole('button', { name: 'Create Invite' }));
      const createDialog = await screen.findByRole('dialog', {
        name: 'Create invite code',
      });
      await user.type(
        within(createDialog).getByLabelText('Note (optional)'),
        'Design partner VIP',
      );
      const maxUsesInput = within(createDialog).getByLabelText('Max uses');
      await user.clear(maxUsesInput);
      await user.type(maxUsesInput, '3');
      await user.selectOptions(
        within(createDialog).getByLabelText('Expires in'),
        'never',
      );
      await user.click(
        within(createDialog).getByRole('button', { name: 'Create invite' }),
      );

      // One-time post-create display with Copy Invite Link & Copy Code
      const createdPanel = await waitFor(() => {
        const panel = createDialog.querySelector<HTMLElement>(
          '[data-invite-created-panel="true"]',
        );
        expect(panel).not.toBeNull();
        return panel as HTMLElement;
      });
      expect(createdPanel.textContent).toContain('shown once only');
      const createdCode =
        createdPanel.querySelector('[data-created-invite-code="true"]')
          ?.textContent ?? '';
      const createdLink =
        createdPanel.querySelector('[data-created-invite-link="true"]')
          ?.textContent ?? '';
      expect(createdCode).toMatch(/^AETH-/);
      expect(createdLink).toBe(
        `${window.location.origin}/register?invite=${createdCode}`,
      );

      await user.click(
        within(createdPanel).getByRole('button', { name: 'Copy Invite Link' }),
      );
      await waitFor(() => expect(copiedTexts).toEqual([createdLink]));
      expect(
        within(createdPanel).getByText('Invite link copied to clipboard.'),
      ).toBeVisible();

      await user.click(
        within(createdPanel).getByRole('button', { name: 'Copy Code' }),
      );
      await waitFor(() =>
        expect(copiedTexts).toEqual([createdLink, createdCode]),
      );
      expect(
        within(createdPanel).getByText('Invite code copied to clipboard.'),
      ).toBeVisible();

      await user.click(
        within(createdPanel).getByRole('button', { name: 'Done' }),
      );
      await waitFor(() =>
        expect(
          screen.queryByRole('dialog', { name: 'Invite code created' }),
        ).not.toBeInTheDocument(),
      );
      // Full code is no longer rendered anywhere in the page
      expect(document.body.textContent).not.toContain(createdCode);
      expect(within(table).getByText('Design partner VIP')).toBeVisible();

      // Revoke active invite with confirmation dialog
      await user.click(
        within(activeRow).getByRole('button', {
          name: 'Revoke invite AETH-ACTV1',
        }),
      );
      const revokeDialog = await screen.findByRole('dialog', {
        name: /Revoke invite “AETH-ACTV1…”\?/,
      });
      expect(
        within(revokeDialog).getByText(/Beta cohort wave 1/),
      ).toBeVisible();
      await user.click(
        within(revokeDialog).getByRole('button', { name: 'Revoke invite' }),
      );

      expect(
        await screen.findByText('Revoked invite AETH-ACTV1….'),
      ).toBeVisible();
      expect(within(activeRow).getByText('Revoked')).toBeVisible();
      expect(
        within(activeRow).getByRole('button', {
          name: 'Revoke invite AETH-ACTV1',
        }),
      ).toBeDisabled();

      expectDocumentNoHorizontalOverflow();
      expect(scrollWrapper.scrollWidth).toBeLessThanOrEqual(
        scrollWrapper.clientWidth,
      );
      view.unmount();
    } finally {
      restoreClipboard();
    }
  });

  test('Should render stacked mobile cards on 390x844 for /admin/invites with zero horizontal overflow', async () => {
    await page.viewport(390, 844);
    configureMockAuth({ user: MOCK_ADMIN_USER });
    seedMockInvite({
      id: '11111111-1111-4111-8111-111111111199',
      code: 'AETH-MOBL1-22222-33333-44444',
      note: 'Mobile cohort invite',
      max_uses: 5,
      used_count: 1,
      default_max_retained_sessions: 3,
      default_max_total_tokens: 5_000_000,
    });

    const view = renderRoutes(createRoutes, {
      route: '/admin/invites',
      auth: 'admin',
    });

    const cardList = await waitFor(() => {
      const el = document.querySelector<HTMLElement>(
        '[data-admin-invites-cards="true"]',
      );
      expect(el).not.toBeNull();
      return el as HTMLElement;
    });
    expect(
      screen.queryByRole('table', { name: 'Admin invite codes' }),
    ).not.toBeInTheDocument();
    expectDocumentNoHorizontalOverflow();

    const card = cardList.querySelector<HTMLElement>(
      '[data-admin-invite-card="AETH-MOBL1"]',
    );
    if (!card) throw new Error('Missing mobile invite card');
    expect(card.scrollWidth).toBeLessThanOrEqual(card.clientWidth);
    expect(within(card).getByText('Active')).toBeVisible();
    expect(within(card).getByText('1 / 5')).toBeVisible();
    expect(within(card).getByText('3 sessions · 5M tokens')).toBeVisible();
    view.unmount();
  });

  test('Should display lifetime_tokens_used / max_total_tokens and invited_by_code_prefix on /admin/users with zero clipping at 1280x900 and send explicit null vs omitted max_total_tokens on PATCH', async () => {
    seedMockAccount({
      id: MOCK_USER_ID,
      username: 'invited-builder-01',
      role: 'user',
      max_retained_sessions: 3,
      lifetime_tokens_used: 1_200_000,
      max_total_tokens: 5_000_000,
      invited_by_code_prefix: 'AETH-9K2MP',
      last_login_at: '2027-01-02T10:15:00Z',
    });
    seedMockAccount({
      id: '55555555-5555-4555-8555-555555555555',
      username: 'power-unlimited',
      role: 'user',
      max_retained_sessions: 10,
      lifetime_tokens_used: 71_500_000,
      max_total_tokens: null,
      invited_by_code_prefix: null,
      last_login_at: '2027-01-02T11:00:00Z',
    });
    configureMockAuth({ user: MOCK_ADMIN_USER });

    const capturedPatches: Record<string, unknown>[] = [];
    worker.use(
      http.patch(`${adminUsersUrl}/:userId`, async ({ request }) => {
        const clone = request.clone();
        capturedPatches.push((await clone.json()) as Record<string, unknown>);
        return undefined;
      }),
    );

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
    if (!scrollWrapper) throw new Error('Missing users scroll wrapper');

    // Strict zero-clipping & zero horizontal scroll at 1280x900
    expectDocumentNoHorizontalOverflow();
    expect(scrollWrapper.scrollWidth).toBeLessThanOrEqual(
      scrollWrapper.clientWidth,
    );

    const invitedRow = table.querySelector<HTMLElement>(
      '[data-admin-user-row="invited-builder-01"]',
    );
    const unlimitedRow = table.querySelector<HTMLElement>(
      '[data-admin-user-row="power-unlimited"]',
    );
    if (!invitedRow || !unlimitedRow) throw new Error('Missing user rows');

    expect(within(invitedRow).getByText('Invite AETH-9K2MP')).toBeVisible();
    expect(within(invitedRow).getByText('1.2M')).toBeVisible();
    expect(within(invitedRow).getByText('5M')).toBeVisible();
    expect(within(unlimitedRow).getByText('71.5M')).toBeVisible();
    expect(within(unlimitedRow).getByText('Unlimited')).toBeVisible();

    // 1. Edit only session quota -> PATCH MUST OMIT max_total_tokens
    await user.click(
      within(invitedRow).getByRole('button', {
        name: 'Edit invited-builder-01',
      }),
    );
    const editDialog1 = await screen.findByRole('dialog', {
      name: /Edit user “invited-builder-01”/,
    });
    const sessionsInput = within(editDialog1).getByLabelText(
      'Max retained sessions',
    );
    await user.clear(sessionsInput);
    await user.type(sessionsInput, '5');
    await user.click(
      within(editDialog1).getByRole('button', { name: 'Save changes' }),
    );
    expect(
      await screen.findByText(
        'Updated session quota for invited-builder-01 to 5.',
      ),
    ).toBeVisible();
    expect(capturedPatches[0]).toEqual({ max_retained_sessions: 5 });
    expect(Object.hasOwn(capturedPatches[0] ?? {}, 'max_total_tokens')).toBe(
      false,
    );

    // 2. Edit token cap to 10,000,000 -> PATCH sends numeric max_total_tokens
    await user.click(
      within(invitedRow).getByRole('button', {
        name: 'Edit invited-builder-01',
      }),
    );
    const editDialog2 = await screen.findByRole('dialog', {
      name: /Edit user “invited-builder-01”/,
    });
    const tokenCapInput =
      within(editDialog2).getByLabelText('Lifetime token cap');
    await user.clear(tokenCapInput);
    await user.type(tokenCapInput, '10000000');
    await user.click(
      within(editDialog2).getByRole('button', { name: 'Save changes' }),
    );
    expect(
      await screen.findByText(
        'Updated token budget for invited-builder-01 to 10M tokens.',
      ),
    ).toBeVisible();
    expect(capturedPatches[1]).toEqual({ max_total_tokens: 10_000_000 });
    expect(within(invitedRow).getByText('10M')).toBeVisible();

    // 3. Switch capped user to Unlimited -> PATCH sends explicit max_total_tokens: null
    await user.click(
      within(invitedRow).getByRole('button', {
        name: 'Edit invited-builder-01',
      }),
    );
    const editDialog3 = await screen.findByRole('dialog', {
      name: /Edit user “invited-builder-01”/,
    });
    await user.click(within(editDialog3).getByLabelText('Unlimited'));
    await user.click(
      within(editDialog3).getByRole('button', { name: 'Save changes' }),
    );
    expect(
      await screen.findByText(
        'Updated token budget for invited-builder-01 to Unlimited.',
      ),
    ).toBeVisible();
    expect(capturedPatches[2]).toEqual({ max_total_tokens: null });
    expect(within(invitedRow).getByText('Unlimited')).toBeVisible();

    // 4. Create new user with a finite lifetime token cap
    await user.click(screen.getByRole('button', { name: 'New User' }));
    const createDialog = await screen.findByRole('dialog', {
      name: 'Create new user',
    });
    await user.type(
      within(createDialog).getByLabelText('Username'),
      'capped_u',
    );
    await user.click(
      within(createDialog).getByRole('button', { name: 'Generate' }),
    );
    await user.click(within(createDialog).getByLabelText('Unlimited'));
    const createTokenInput =
      within(createDialog).getByLabelText('Lifetime token cap');
    await user.clear(createTokenInput);
    await user.type(createTokenInput, '2500000');
    await user.click(
      within(createDialog).getByRole('button', { name: 'Create user' }),
    );
    expect(await screen.findByText('Created user capped_u.')).toBeVisible();
    const cappedRow = table.querySelector<HTMLElement>(
      '[data-admin-user-row="capped_u"]',
    );
    if (!cappedRow) throw new Error('Missing capped_u row');
    expect(within(cappedRow).getByText('2.5M')).toBeVisible();

    expectDocumentNoHorizontalOverflow();
    expect(scrollWrapper.scrollWidth).toBeLessThanOrEqual(
      scrollWrapper.clientWidth,
    );
    view.unmount();
  });
});
