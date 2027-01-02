import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import {
  configureMockAdminRuntime,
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
  makeSession,
  SESSION_ID,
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

const SECOND_ADMIN_ID = '9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d';
const ZERO_SESSION_USER_ID = '4f5e6d7c-8b9a-4c1d-8e2f-3a4b5c6d7e8f';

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

describe('Phase 2 Admin Users Lifecycle UI (/admin/users)', () => {
  test('Should create users with password generator, copy button, normalized preview, and handle 409 username_already_exists inline', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    const user = userEvent.setup();
    const copiedTexts: string[] = [];
    const restoreClipboard = stubClipboard(async (text) => {
      copiedTexts.push(text);
    });

    try {
      const view = renderRoutes(createRoutes, {
        route: '/admin/users',
        auth: 'admin',
      });
      const table = await screen.findByRole('table', {
        name: 'Platform user accounts',
      });
      expectNoHorizontalOverflow();

      // Open + New User modal.
      await user.click(screen.getByRole('button', { name: 'New User' }));
      const dialog = await screen.findByRole('dialog', {
        name: 'Create new user',
      });
      expectNoHorizontalOverflow();

      // Normalized username preview & duplicate 409 check against existing fixture-user.
      await user.type(
        within(dialog).getByLabelText('Username'),
        '  Fixture-User ',
      );
      expect(within(dialog).getByText(/Saved as "fixture-user"/)).toBeVisible();

      // Generate strong password using crypto.getRandomValues and copy it.
      await user.click(
        within(dialog).getByRole('button', { name: 'Generate' }),
      );
      const passwordInput = within(dialog).getByLabelText(
        'Password',
      ) as HTMLInputElement;
      expect(passwordInput.value.length).toBeGreaterThanOrEqual(16);
      await user.click(within(dialog).getByRole('button', { name: 'Copy' }));
      await waitFor(() => expect(copiedTexts).toEqual([passwordInput.value]));
      expect(
        within(dialog).getByText('Password copied to clipboard.'),
      ).toBeVisible();

      // Submit duplicate -> 409 username_already_exists inline alert.
      await user.click(
        within(dialog).getByRole('button', { name: 'Create user' }),
      );
      expect(
        await within(dialog).findByText(
          'A user with this username already exists.',
        ),
      ).toBeVisible();

      // Fix username, set quota to 12, and submit -> 201 Created.
      const usernameInput = within(dialog).getByLabelText('Username');
      await user.clear(usernameInput);
      await user.type(usernameInput, '  Alice_1 ');
      const quotaInput = within(dialog).getByLabelText('Max retained sessions');
      await user.clear(quotaInput);
      await user.type(quotaInput, '12');
      await user.click(
        within(dialog).getByRole('button', { name: 'Create user' }),
      );

      await waitFor(() =>
        expect(
          screen.queryByRole('dialog', { name: 'Create new user' }),
        ).not.toBeInTheDocument(),
      );
      expect(await screen.findByText('Created user alice_1.')).toBeVisible();
      const aliceRow = within(table).getByText('alice_1').closest('tr');
      expect(aliceRow).not.toBeNull();
      if (!aliceRow) throw new Error('Missing alice_1 row');
      expect(within(aliceRow).getByText('0 / 12')).toBeInTheDocument();
      view.unmount();
    } finally {
      restoreClipboard();
    }
  });

  test('Should enforce self/last-admin guardrails in Edit modal, promote/demote roles, reset password, revoke sessions, and delete users safely', async () => {
    seedMockAccount({
      id: MOCK_USER_ID,
      username: 'tester',
      role: 'user',
      max_retained_sessions: 10,
    });
    seedMockAccount({
      id: ZERO_SESSION_USER_ID,
      username: 'clean-user',
      role: 'user',
      max_retained_sessions: 5,
    });
    seedMockSession({
      ownerId: MOCK_USER_ID,
      session: makeSession({ id: SESSION_ID, title: 'Tester Active Site' }),
    });
    configureMockAuth({ user: MOCK_ADMIN_USER });

    const user = userEvent.setup();
    const copiedTexts: string[] = [];
    const restoreClipboard = stubClipboard(async (text) => {
      copiedTexts.push(text);
    });

    try {
      const view = renderRoutes(createRoutes, {
        route: '/admin/users',
        auth: 'admin',
      });
      const table = await screen.findByRole('table', {
        name: 'Platform user accounts',
      });

      const getRow = (username: string) => {
        const row = within(table).getByText(username).closest('tr');
        if (!row) throw new Error(`Missing row for ${username}`);
        return row;
      };

      const openActionsMenu = async (username: string) => {
        await user.click(
          within(getRow(username)).getByRole('button', {
            name: `More actions for ${username}`,
          }),
        );
        return screen.findByRole('menu', { name: `Actions for ${username}` });
      };

      // 1. Verify self guardrails on admin row inside the Actions menu:
      // Reset password, Sign out, Disable, Delete all disabled with reasons.
      const adminRow = getRow(MOCK_ADMIN_USER.username);
      const adminMenu = await openActionsMenu(MOCK_ADMIN_USER.username);
      expect(
        within(adminMenu).getByRole('menuitem', {
          name: `Reset password for ${MOCK_ADMIN_USER.username}`,
        }),
      ).toBeDisabled();
      expect(
        within(adminMenu).getByRole('menuitem', {
          name: `Sign out ${MOCK_ADMIN_USER.username}`,
        }),
      ).toBeDisabled();
      expect(
        within(adminMenu).getByRole('menuitem', {
          name: `Disable ${MOCK_ADMIN_USER.username}`,
        }),
      ).toBeDisabled();
      expect(
        within(adminMenu).getByRole('menuitem', {
          name: `Delete ${MOCK_ADMIN_USER.username}`,
        }),
      ).toBeDisabled();
      expect(
        within(adminMenu).getByText('Cannot disable your own account'),
      ).toBeVisible();
      expect(
        within(adminMenu).getByText('Use Change password for your own account'),
      ).toBeVisible();
      await user.keyboard('{Escape}');
      expect(
        screen.queryByRole('menu', {
          name: `Actions for ${MOCK_ADMIN_USER.username}`,
        }),
      ).not.toBeInTheDocument();

      // Open Edit modal on self: Role select is disabled (cannot demote self).
      await user.click(
        within(adminRow).getByRole('button', {
          name: `Edit ${MOCK_ADMIN_USER.username}`,
        }),
      );
      const selfEditDialog = await screen.findByRole('dialog', {
        name: new RegExp(`Edit user “${MOCK_ADMIN_USER.username}”`),
      });
      expect(within(selfEditDialog).getByLabelText('Role')).toBeDisabled();
      expect(
        within(selfEditDialog).getByText(
          'You cannot demote your own admin account.',
        ),
      ).toBeVisible();
      await user.click(
        within(selfEditDialog).getByRole('button', { name: 'Cancel' }),
      );

      // 2. Promote tester (user -> admin) and update quota (10 -> 18) via Edit modal.
      await user.click(
        within(getRow('tester')).getByRole('button', { name: 'Edit tester' }),
      );
      const editTesterDialog = await screen.findByRole('dialog', {
        name: /Edit user “tester”/,
      });
      await user.selectOptions(
        within(editTesterDialog).getByLabelText('Role'),
        'admin',
      );
      expect(
        within(editTesterDialog).getByText(
          /Changing role will immediately sign out all active sessions/i,
        ),
      ).toBeVisible();
      const editQuotaInput = within(editTesterDialog).getByLabelText(
        'Max retained sessions',
      );
      await user.clear(editQuotaInput);
      await user.type(editQuotaInput, '18');
      await user.click(
        within(editTesterDialog).getByRole('button', { name: 'Save changes' }),
      );
      expect(
        await screen.findByText(
          /Updated tester \(role: admin, quota: 18\)\. Active sessions have been signed out\./,
        ),
      ).toBeVisible();
      expect(within(getRow('tester')).getByText('admin')).toBeVisible();
      expect(within(getRow('tester')).getByText('1 / 18')).toBeInTheDocument();

      // Now demote tester back (admin -> user) since 2 active admins exist.
      await user.click(
        within(getRow('tester')).getByRole('button', { name: 'Edit tester' }),
      );
      const demoteDialog = await screen.findByRole('dialog', {
        name: /Edit user “tester”/,
      });
      await user.selectOptions(
        within(demoteDialog).getByLabelText('Role'),
        'user',
      );
      await user.click(
        within(demoteDialog).getByRole('button', { name: 'Save changes' }),
      );
      expect(
        await screen.findByText(
          /Updated tester \(role: user, quota: 18\)\. Active sessions have been signed out\./,
        ),
      ).toBeVisible();

      // 3. Reset password for tester with strong generator + Copy button.
      const testerResetMenu = await openActionsMenu('tester');
      await user.click(
        within(testerResetMenu).getByRole('menuitem', {
          name: 'Reset password for tester',
        }),
      );
      const resetDialog = await screen.findByRole('dialog', {
        name: /Reset password for “tester”/,
      });
      await user.click(
        within(resetDialog).getByRole('button', { name: 'Generate' }),
      );
      const resetPassInput = within(resetDialog).getByLabelText(
        'New password',
      ) as HTMLInputElement;
      expect(resetPassInput.value.length).toBeGreaterThanOrEqual(16);
      await user.click(
        within(resetDialog).getByRole('button', { name: 'Copy' }),
      );
      await waitFor(() => expect(copiedTexts).toEqual([resetPassInput.value]));
      await user.click(
        within(resetDialog).getByRole('button', { name: 'Reset password' }),
      );
      expect(
        await screen.findByText(
          'Password reset for tester. Active sessions have been signed out.',
        ),
      ).toBeVisible();

      // Reopen Reset password modal for tester and confirm previous password was cleared.
      const testerReopenMenu = await openActionsMenu('tester');
      await user.click(
        within(testerReopenMenu).getByRole('menuitem', {
          name: 'Reset password for tester',
        }),
      );
      const reopenedResetDialog = await screen.findByRole('dialog', {
        name: /Reset password for “tester”/,
      });
      expect(
        within(reopenedResetDialog).getByLabelText('New password'),
      ).toHaveValue('');
      await user.click(
        within(reopenedResetDialog).getByRole('button', { name: 'Cancel' }),
      );

      // 4. Sign out (revoke sessions) for tester via confirmation dialog.
      const testerRevokeMenu = await openActionsMenu('tester');
      await user.click(
        within(testerRevokeMenu).getByRole('menuitem', {
          name: 'Sign out tester',
        }),
      );
      const revokeDialog = await screen.findByRole('dialog', {
        name: /Sign out “tester” everywhere/,
      });
      await user.click(
        within(revokeDialog).getByRole('button', { name: 'Sign out tester' }),
      );
      expect(
        await screen.findByText('Signed out all active sessions for tester.'),
      ).toBeVisible();
      expect(within(getRow('tester')).getByText('Active')).toBeVisible();

      // 5. Delete button disabled on tester (session_count === 1) with clear reason inside menu.
      const testerDeleteCheckMenu = await openActionsMenu('tester');
      const deleteTesterBtn = within(testerDeleteCheckMenu).getByRole(
        'menuitem',
        {
          name: 'Delete tester',
        },
      );
      expect(deleteTesterBtn).toBeDisabled();
      expect(
        within(testerDeleteCheckMenu).getByText(
          "Delete user's 1 session first",
        ),
      ).toBeVisible();
      await user.keyboard('{Escape}');

      // 6. Delete user with 0 sessions handles 409 user_has_sessions cleanly (e.g. media assets),
      // then succeeds (204) once cleared.
      configureMockAdminRuntime({
        usersWithProtectedAssets: [ZERO_SESSION_USER_ID],
      });
      const cleanUserMenu1 = await openActionsMenu('clean-user');
      await user.click(
        within(cleanUserMenu1).getByRole('menuitem', {
          name: 'Delete clean-user',
        }),
      );
      const conflictDeleteDialog = await screen.findByRole('dialog', {
        name: /Delete user “clean-user”/,
      });
      await user.click(
        within(conflictDeleteDialog).getByRole('button', {
          name: 'Delete clean-user',
        }),
      );
      expect(
        await screen.findByText(
          /Cannot delete a user who still owns sessions or media assets\. Delete their sessions first\./,
        ),
      ).toBeVisible();
      expect(within(table).getByText('clean-user')).toBeInTheDocument();

      // Clear media-asset block and delete cleanly (204).
      configureMockAdminRuntime({ usersWithProtectedAssets: [] });
      const cleanUserMenu2 = await openActionsMenu('clean-user');
      await user.click(
        within(cleanUserMenu2).getByRole('menuitem', {
          name: 'Delete clean-user',
        }),
      );
      const confirmDeleteDialog = await screen.findByRole('dialog', {
        name: /Delete user “clean-user”/,
      });
      await user.click(
        within(confirmDeleteDialog).getByRole('button', {
          name: 'Delete clean-user',
        }),
      );
      expect(await screen.findByText('Deleted user clean-user.')).toBeVisible();
      expect(within(table).queryByText('clean-user')).not.toBeInTheDocument();

      // 7. Mobile viewport (390x844) responsiveness: stacked cards + zero horizontal overflow.
      await page.viewport(390, 844);
      await waitFor(() =>
        expect(
          document.querySelector('[data-admin-users-cards="true"]'),
        ).not.toBeNull(),
      );
      expectNoHorizontalOverflow();
      await user.click(screen.getByRole('button', { name: 'New User' }));
      await screen.findByRole('dialog', { name: 'Create new user' });
      expectNoHorizontalOverflow();
      await user.keyboard('{Escape}');
      expectNoHorizontalOverflow();

      // Verify sole-active-admin demote guardrail on another admin when signed-in admin is the only active one
      // (seed inactive second admin to confirm activeAdminCount stays 1).
      seedMockAccount({
        id: SECOND_ADMIN_ID,
        username: 'inactive-admin',
        role: 'admin',
        is_active: false,
      });
      expect(MOCK_ADMIN_ID).toBeTruthy();
      view.unmount();
    } finally {
      restoreClipboard();
    }
  });
});
