import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { createRoutes } from '@/routes';
import {
  configureMockAdminRuntime,
  configureMockAuth,
  installMockWebSocket,
  MOCK_ADMIN_USER,
  seedMockInvite,
  seedMockInviteRequest,
  stubClipboard,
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

describe('Admin Invite Requests UI & 390px AdminShell 4-tab polish (Issue #233)', () => {
  test('Should fit all 4 AdminShell tabs cleanly inside 390x844 mobile without clipping Invites and show full labels on 1280x900 desktop', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });

    // 1. Desktop 1280x900
    const view = renderRoutes(createRoutes, {
      route: '/admin/invites',
      auth: 'admin',
    });
    const tablist = await screen.findByRole('tablist', {
      name: 'Admin console sections',
    });
    const tabs = within(tablist).getAllByRole('tab');
    expect(tabs).toHaveLength(4);
    expect(
      within(tablist).getByRole('tab', { name: 'Overview & Usage' }),
    ).toBeVisible();
    expect(
      within(tablist).getByRole('tab', { name: 'All Sessions' }),
    ).toBeVisible();
    expect(within(tablist).getByRole('tab', { name: 'Users' })).toBeVisible();
    expect(within(tablist).getByRole('tab', { name: 'Invites' })).toBeVisible();
    expect(await screen.findByText('No invite codes yet')).toBeVisible();

    // 2. Mobile 390x844: all 4 tabs visible, unclipped, zero horizontal overflow
    await page.viewport(390, 844);
    await waitFor(() => {
      expectDocumentNoHorizontalOverflow();
      expect(tablist.scrollWidth).toBeLessThanOrEqual(tablist.clientWidth + 1);
      for (const tab of within(tablist).getAllByRole('tab')) {
        const rect = tab.getBoundingClientRect();
        expect(rect.left).toBeGreaterThanOrEqual(0);
        expect(rect.right).toBeLessThanOrEqual(390);
      }
    });
    view.unmount();
  });

  test('Should manage invite requests in /admin/invites segmented sub-view at 1280x900 (approve sent/failed/not_sent, reissue & resend, used-invite guard, reject, delete)', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    configureMockAdminRuntime({
      smtpConfigured: true,
      inviteEmailFailure: null,
    });

    const unusedInvite = seedMockInvite({
      id: '77777777-7777-4777-8777-777777777701',
      code: 'AETH-UNUSD-22222-33333-44444',
      note: 'Prior approved invite',
      max_uses: 1,
      used_count: 0,
    });
    const usedInvite = seedMockInvite({
      id: '77777777-7777-4777-8777-777777777702',
      code: 'AETH-USED1-22222-33333-44444',
      note: 'Already redeemed invite',
      max_uses: 1,
      used_count: 1,
    });

    const pendingAda = seedMockInviteRequest({
      id: '88888888-8888-4888-8888-888888888801',
      applicant_name: 'Ada Lovelace',
      email: 'ada@example.com',
      reason: 'Evaluating Aether for building our studio portfolio site.',
      status: 'pending',
      created_at: '2027-01-02T12:00:00Z',
    });
    const pendingGrace = seedMockInviteRequest({
      id: '88888888-8888-4888-8888-888888888802',
      applicant_name: 'Grace Hopper',
      email: 'grace@example.com',
      reason: 'Testing compiler docs landing page workflow.',
      status: 'pending',
      created_at: '2027-01-02T11:50:00Z',
    });
    const pendingAlan = seedMockInviteRequest({
      id: '88888888-8888-4888-8888-888888888803',
      applicant_name: 'Alan Turing',
      email: 'alan@example.com',
      reason: 'Small research group website.',
      status: 'pending',
      created_at: '2027-01-02T11:40:00Z',
    });
    const approvedUnused = seedMockInviteRequest({
      id: '88888888-8888-4888-8888-888888888804',
      applicant_name: 'Linus Torvalds',
      email: 'linus@example.com',
      reason: 'Kernel conference micro-site.',
      status: 'approved',
      issued_invite_id: unusedInvite.id,
      email_delivery_status: 'failed',
      email_error: 'Email delivery timed out.',
      reviewed_by_username: 'mock-admin',
      reviewed_at: '2027-01-02T11:00:00Z',
      created_at: '2027-01-02T10:30:00Z',
    });
    const approvedUsed = seedMockInviteRequest({
      id: '88888888-8888-4888-8888-888888888805',
      applicant_name: 'Margaret Hamilton',
      email: 'margaret@example.com',
      reason: 'Mission dashboard demo.',
      status: 'approved',
      issued_invite_id: usedInvite.id,
      email_delivery_status: 'sent',
      email_sent_at: '2027-01-02T10:05:00Z',
      reviewed_by_username: 'mock-admin',
      reviewed_at: '2027-01-02T10:04:00Z',
      created_at: '2027-01-02T10:00:00Z',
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

      // Top-level nav stays at 4 tabs; segmented switch shows live pending badge (3)
      const badge = await waitFor(() => {
        const el = document.querySelector<HTMLElement>(
          '[data-pending-requests-badge="true"]',
        );
        expect(el).not.toBeNull();
        expect(el?.textContent).toBe('3');
        return el as HTMLElement;
      });
      expect(badge).toBeVisible();

      // Switch to Requests sub-view -> URL syncs ?view=requests
      const requestsSwitch = document.querySelector<HTMLButtonElement>(
        '[data-invites-subview="requests"]',
      );
      if (!requestsSwitch) throw new Error('Missing Requests subview switch');
      await user.click(requestsSwitch);
      await waitFor(() =>
        expect(view.router.state.location.search).toBe('?view=requests'),
      );

      const table = await screen.findByRole('table', {
        name: 'Invite requests',
      });
      const scrollWrapper = table.closest<HTMLElement>(
        '[data-admin-invite-requests-scroll="true"]',
      );
      if (!scrollWrapper) throw new Error('Missing requests scroll wrapper');

      // Zero horizontal scroll at 1280x900
      expectDocumentNoHorizontalOverflow();
      expect(scrollWrapper.scrollWidth).toBeLessThanOrEqual(
        scrollWrapper.clientWidth,
      );

      // Verify used invite disables Reissue & Resend, unused enables it
      const usedRow = table.querySelector<HTMLElement>(
        `[data-admin-invite-request-row="${approvedUsed.id}"]`,
      );
      const unusedRow = table.querySelector<HTMLElement>(
        `[data-admin-invite-request-row="${approvedUnused.id}"]`,
      );
      if (!usedRow || !unusedRow) throw new Error('Missing approved rows');
      expect(
        within(usedRow).getByRole('button', {
          name: 'Reissue and resend invite for Margaret Hamilton',
        }),
      ).toBeDisabled();
      expect(
        within(unusedRow).getByRole('button', {
          name: 'Reissue and resend invite for Linus Torvalds',
        }),
      ).toBeEnabled();
      expect(
        within(unusedRow).getByText('Email delivery timed out.'),
      ).toBeVisible();

      // 1. Approve Ada with official email enabled (default checked) -> "sent" one-time result modal
      const adaRow = table.querySelector<HTMLElement>(
        `[data-admin-invite-request-row="${pendingAda.id}"]`,
      );
      if (!adaRow) throw new Error('Missing Ada row');
      await user.click(
        within(adaRow).getByRole('button', {
          name: 'Approve request from Ada Lovelace',
        }),
      );
      const approveDialog = await screen.findByRole('dialog', {
        name: 'Approve invite request',
      });
      const sendEmailCheckbox = within(approveDialog).getByLabelText(
        'Send invite via official email',
      ) as HTMLInputElement;
      expect(sendEmailCheckbox.checked).toBe(true);
      await user.type(
        within(approveDialog).getByLabelText('Admin note (optional)'),
        'Welcome beta tester',
      );
      await user.click(
        within(approveDialog).getByRole('button', {
          name: 'Approve & issue invite',
        }),
      );

      const issuedDialog = await screen.findByRole('dialog', {
        name: 'Invite request approved',
      });
      expect(
        issuedDialog.querySelector('[data-email-delivery-banner="sent"]'),
      ).toBeVisible();
      const adaCode =
        issuedDialog.querySelector('[data-issued-invite-code="true"]')
          ?.textContent ?? '';
      const adaUrl =
        issuedDialog.querySelector('[data-issued-invite-url="true"]')
          ?.textContent ?? '';
      expect(adaCode).toMatch(/^AETH-/);
      expect(adaUrl).toContain(`/register?invite=${adaCode}`);

      await user.click(
        within(issuedDialog).getByRole('button', { name: 'Copy Invite Link' }),
      );
      await waitFor(() => expect(copiedTexts).toEqual([adaUrl]));
      await user.click(
        within(issuedDialog).getByRole('button', { name: 'Copy Code' }),
      );
      await waitFor(() => expect(copiedTexts).toEqual([adaUrl, adaCode]));
      await user.click(
        within(issuedDialog).getByRole('button', { name: 'Done' }),
      );
      await waitFor(() =>
        expect(
          screen.queryByRole('dialog', { name: 'Invite request approved' }),
        ).not.toBeInTheDocument(),
      );
      // Raw code cleared after close
      expect(document.body.textContent).not.toContain(adaCode);
      await waitFor(() =>
        expect(
          document.querySelector('[data-pending-requests-badge="true"]')
            ?.textContent,
        ).toBe('2'),
      );

      // 2. Approve Grace with simulated SMTP failure -> resilient 200 OK with failed banner + copyable code
      configureMockAdminRuntime({
        smtpConfigured: true,
        inviteEmailFailure: 'SMTP server refused the recipient.',
      });
      const graceRow = table.querySelector<HTMLElement>(
        `[data-admin-invite-request-row="${pendingGrace.id}"]`,
      );
      if (!graceRow) throw new Error('Missing Grace row');
      await user.click(
        within(graceRow).getByRole('button', {
          name: 'Approve request from Grace Hopper',
        }),
      );
      const graceDialog = await screen.findByRole('dialog', {
        name: 'Approve invite request',
      });
      await user.click(
        within(graceDialog).getByRole('button', {
          name: 'Approve & issue invite',
        }),
      );
      const failedResult = await screen.findByRole('dialog', {
        name: 'Invite request approved',
      });
      expect(
        failedResult.querySelector('[data-email-delivery-banner="failed"]'),
      ).toBeVisible();
      expect(
        within(failedResult).getByText('SMTP server refused the recipient.'),
      ).toBeVisible();
      await user.click(
        within(failedResult).getByRole('button', { name: 'Done' }),
      );

      // 3. Reissue & Resend on Linus (approved unused) -> clears SMTP failure -> sent banner with new code
      configureMockAdminRuntime({
        smtpConfigured: true,
        inviteEmailFailure: null,
      });
      await user.click(
        within(
          table.querySelector<HTMLElement>(
            `[data-admin-invite-request-row="${approvedUnused.id}"]`,
          ) as HTMLElement,
        ).getByRole('button', {
          name: 'Reissue and resend invite for Linus Torvalds',
        }),
      );
      const resendDialog = await screen.findByRole('dialog', {
        name: /Reissue & resend invite for Linus Torvalds/,
      });
      expect(
        within(resendDialog).getByText(/revoke the previous unused invite/i),
      ).toBeVisible();
      await user.click(
        within(resendDialog).getByRole('button', { name: 'Reissue & Resend' }),
      );
      const reissuedDialog = await screen.findByRole('dialog', {
        name: 'Invite reissued',
      });
      expect(
        reissuedDialog.querySelector('[data-email-delivery-banner="sent"]'),
      ).toBeVisible();
      const reissuedCode =
        reissuedDialog.querySelector('[data-issued-invite-code="true"]')
          ?.textContent ?? '';
      expect(reissuedCode).toMatch(/^AETH-/);
      expect(reissuedCode).not.toBe(unusedInvite.code);
      await user.click(
        within(reissuedDialog).getByRole('button', { name: 'Done' }),
      );

      // 4. Reject Alan -> Rejected status pill + pending badge gone (0)
      await user.click(
        within(
          table.querySelector<HTMLElement>(
            `[data-admin-invite-request-row="${pendingAlan.id}"]`,
          ) as HTMLElement,
        ).getByRole('button', {
          name: 'Reject request from Alan Turing',
        }),
      );
      const rejectDialog = await screen.findByRole('dialog', {
        name: /Reject request from Alan Turing/,
      });
      await user.type(
        within(rejectDialog).getByLabelText('Admin note (optional)'),
        'Outside beta scope',
      );
      await user.click(
        within(rejectDialog).getByRole('button', { name: 'Reject request' }),
      );
      expect(
        await screen.findByText('Rejected invite request from Alan Turing.'),
      ).toBeVisible();
      await waitFor(() =>
        expect(
          document.querySelector('[data-pending-requests-badge="true"]'),
        ).toBeNull(),
      );

      // 5. Status filter pills work cleanly
      await user.click(
        document.querySelector<HTMLButtonElement>(
          '[data-request-filter="rejected"]',
        ) as HTMLButtonElement,
      );
      await waitFor(() => {
        expect(
          table.querySelectorAll('[data-admin-invite-request-row]'),
        ).toHaveLength(1);
      });
      expect(within(table).getByText('Alan Turing')).toBeVisible();

      // 6. Delete Alan's rejected request
      await user.click(
        within(table).getByRole('button', {
          name: 'Delete request from Alan Turing',
        }),
      );
      const deleteDialog = await screen.findByRole('dialog', {
        name: /Delete request from “Alan Turing”/,
      });
      await user.click(
        within(deleteDialog).getByRole('button', { name: 'Delete request' }),
      );
      expect(
        await screen.findByText('Deleted invite request from Alan Turing.'),
      ).toBeVisible();
      expect(
        await screen.findByText('No rejected invite requests'),
      ).toBeVisible();

      expectDocumentNoHorizontalOverflow();
      view.unmount();
    } finally {
      restoreClipboard();
    }
  });

  test('Should render stacked mobile cards at 390x844 with zero overflow and support send_email: false when SMTP is unconfigured', async () => {
    await page.viewport(390, 844);
    configureMockAuth({ user: MOCK_ADMIN_USER });
    configureMockAdminRuntime({ smtpConfigured: false });

    const req = seedMockInviteRequest({
      id: '99999999-9999-4999-8999-999999999901',
      applicant_name: 'Katherine Johnson',
      email: 'katherine.johnson@orbital.example.com',
      reason: 'Building an interactive orbital mechanics visualizer site.',
      status: 'pending',
    });

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, {
      route: '/admin/invites?view=requests',
      auth: 'admin',
    });

    const cardList = await waitFor(() => {
      const el = document.querySelector<HTMLElement>(
        '[data-admin-invite-requests-cards="true"]',
      );
      expect(el).not.toBeNull();
      return el as HTMLElement;
    });
    expect(
      screen.queryByRole('table', { name: 'Invite requests' }),
    ).not.toBeInTheDocument();
    expectDocumentNoHorizontalOverflow();

    const card = cardList.querySelector<HTMLElement>(
      `[data-admin-invite-request-card="${req.id}"]`,
    );
    if (!card) throw new Error('Missing mobile request card');
    expect(card.scrollWidth).toBeLessThanOrEqual(card.clientWidth);
    expect(within(card).getByText('Katherine Johnson')).toBeVisible();
    expect(
      document.querySelector('[data-requests-smtp-warning="true"]'),
    ).toBeVisible();

    // Open Approve modal -> SMTP unconfigured notice shown & Send email unchecked by default
    await user.click(
      within(card).getByRole('button', {
        name: 'Approve request from Katherine Johnson',
      }),
    );
    const approveDialog = await screen.findByRole('dialog', {
      name: 'Approve invite request',
    });
    expect(
      approveDialog.querySelector('[data-smtp-unconfigured-notice="true"]'),
    ).toBeVisible();
    const sendEmailCheckbox = within(approveDialog).getByLabelText(
      'Send invite via official email',
    ) as HTMLInputElement;
    expect(sendEmailCheckbox.checked).toBe(false);
    expectDocumentNoHorizontalOverflow();

    // Toggle Unlimited token cap and Never expires, then approve
    await user.click(within(approveDialog).getByLabelText('Unlimited'));
    await user.click(within(approveDialog).getByLabelText('Never'));
    await user.click(
      within(approveDialog).getByRole('button', {
        name: 'Approve & issue invite',
      }),
    );

    const resultDialog = await screen.findByRole('dialog', {
      name: 'Invite request approved',
    });
    expect(
      resultDialog.querySelector('[data-email-delivery-banner="not_sent"]'),
    ).toBeVisible();
    expectDocumentNoHorizontalOverflow();
    await user.click(
      within(resultDialog).getByRole('button', { name: 'Done' }),
    );
    expectDocumentNoHorizontalOverflow();
    view.unmount();
  });
});
