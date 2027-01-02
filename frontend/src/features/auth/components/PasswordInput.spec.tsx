import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import {
  configureMockAuth,
  MOCK_ADMIN_USER,
  MOCK_FIXTURE_PASSWORD,
  MOCK_FIXTURE_USER,
  seedMockAccount,
} from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import { installMockWebSocket } from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';
import { PasswordInput } from './PasswordInput';

const LOCALE_KEY = 'atoms.login.locale.v1';

beforeEach(async () => {
  installMockWebSocket();
  localStorage.clear();
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

function expectNoHorizontalOverflow() {
  expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
    window.innerWidth,
  );
}

describe('Reusable PasswordInput component and full app coverage (Issue #233)', () => {
  test('Should toggle type="password" <-> "text" with type="button", accessible aria-label/aria-pressed, >=36x36px touch target, and reset on resetKey change', async () => {
    await page.viewport(390, 844);
    const user = userEvent.setup();
    let submitted = 0;

    function Harness() {
      const [value, setValue] = useState('SecretValue123!');
      const [resetKey, setResetKey] = useState(0);
      return (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            submitted += 1;
          }}
        >
          <label htmlFor="pw-harness">Password</label>
          <PasswordInput
            autoComplete="current-password"
            className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
            id="pw-harness"
            name="password"
            onChange={(event) => setValue(event.target.value)}
            resetKey={resetKey}
            value={value}
          />
          <button
            onClick={() => {
              setValue('');
              setResetKey((k) => k + 1);
            }}
            type="button"
          >
            Clear form
          </button>
          <button type="submit">Submit</button>
        </form>
      );
    }

    const view = render(<Harness />);
    const input = screen.getByLabelText('Password') as HTMLInputElement;
    const toggle = screen.getByRole('button', { name: 'Show password' });

    expect(input.type).toBe('password');
    expect(input.autocomplete).toBe('current-password');
    expect(toggle).toHaveAttribute('type', 'button');
    expect(toggle).toHaveAttribute('aria-pressed', 'false');

    // Touch target >= 36x36px on mobile
    const rect = toggle.getBoundingClientRect();
    expect(rect.width).toBeGreaterThanOrEqual(36);
    expect(rect.height).toBeGreaterThanOrEqual(36);

    // Clicking toggle reveals text and never submits enclosing form
    await user.click(toggle);
    expect(submitted).toBe(0);
    expect(input.type).toBe('text');
    expect(toggle).toHaveAttribute('aria-label', 'Hide password');
    expect(toggle).toHaveAttribute('aria-pressed', 'true');

    // Form clear resets visibility back to hidden
    await user.click(screen.getByRole('button', { name: 'Clear form' }));
    expect(input.type).toBe('password');
    expect(toggle).toHaveAttribute('aria-label', 'Show password');
    expect(toggle).toHaveAttribute('aria-pressed', 'false');

    view.unmount();
  });

  test('Should provide bilingual show/hide password toggles on /login and independent toggles on /register across desktop and mobile', async () => {
    configureMockAuth({ user: null, registrationMode: 'invite_only' });
    const user = userEvent.setup();

    // 1. /login default Chinese labels
    const loginView = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    const zhPassword = screen.getByLabelText('密码') as HTMLInputElement;
    const zhToggle = screen.getByRole('button', { name: '显示密码' });
    expect(zhPassword.type).toBe('password');
    expect(zhToggle).toHaveAttribute('aria-pressed', 'false');
    await user.click(zhToggle);
    expect(zhPassword.type).toBe('text');
    expect(zhToggle).toHaveAttribute('aria-label', '隐藏密码');
    expect(zhToggle).toHaveAttribute('aria-pressed', 'true');

    // Switch to English -> aria-label updates to "Hide password" / "Show password"
    const localeToggle = document.querySelector<HTMLElement>(
      '[data-login-locale-toggle]',
    );
    if (!localeToggle) throw new Error('Missing locale toggle');
    await user.click(
      within(localeToggle).getByRole('button', { name: 'English' }),
    );
    expect(zhToggle).toHaveAttribute('aria-label', 'Hide password');
    await user.click(zhToggle);
    expect(zhPassword.type).toBe('password');
    expect(zhToggle).toHaveAttribute('aria-label', 'Show password');

    await page.viewport(390, 844);
    expectNoHorizontalOverflow();
    const mobileLoginRect = zhToggle.getBoundingClientRect();
    expect(mobileLoginRect.width).toBeGreaterThanOrEqual(36);
    expect(mobileLoginRect.height).toBeGreaterThanOrEqual(36);
    loginView.unmount();

    // 2. /register independent toggles for password and confirm_password
    await page.viewport(1280, 900);
    localStorage.setItem(LOCALE_KEY, 'en');
    const registerView = renderRoutes(createRoutes, {
      route: '/register',
      auth: 'unauthenticated',
    });
    const regPassword = (await screen.findByLabelText(
      'Password',
    )) as HTMLInputElement;
    const regConfirm = screen.getByLabelText(
      'Confirm password',
    ) as HTMLInputElement;
    const toggles = screen.getAllByRole('button', { name: 'Show password' });
    expect(toggles).toHaveLength(2);
    const [pwToggle, confirmToggle] = toggles;
    if (!pwToggle || !confirmToggle)
      throw new Error('Missing register toggles');

    await user.click(pwToggle);
    expect(regPassword.type).toBe('text');
    expect(regConfirm.type).toBe('password');
    expect(pwToggle).toHaveAttribute('aria-pressed', 'true');
    expect(confirmToggle).toHaveAttribute('aria-pressed', 'false');

    await user.click(confirmToggle);
    expect(regPassword.type).toBe('text');
    expect(regConfirm.type).toBe('text');

    await user.click(pwToggle);
    expect(regPassword.type).toBe('password');
    expect(regConfirm.type).toBe('text');
    expectNoHorizontalOverflow();

    await page.viewport(390, 844);
    expectNoHorizontalOverflow();
    registerView.unmount();
  });

  test('Should provide 3 independent toggles in ChangePasswordDialog and unified PasswordInput toggles in Admin Create User & Reset Password dialogs', async () => {
    localStorage.setItem(LOCALE_KEY, 'en');
    seedMockAccount({
      id: '33333333-3333-4333-8333-333333333333',
      username: 'tester',
      role: 'user',
    });
    configureMockAuth({ user: MOCK_FIXTURE_USER });
    const user = userEvent.setup();

    // 1. ChangePasswordDialog (3 independent toggles + reset on close)
    const userView = renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', { name: 'Change password' }),
    );
    const changeDialog = await screen.findByRole('dialog', {
      name: 'Change password',
    });
    const currentInput = within(changeDialog).getByLabelText(
      'Current password',
    ) as HTMLInputElement;
    const newInput = within(changeDialog).getByLabelText(
      'New password',
    ) as HTMLInputElement;
    const confirmInput = within(changeDialog).getByLabelText(
      'Confirm new password',
    ) as HTMLInputElement;
    const changeToggles = within(changeDialog).getAllByRole('button', {
      name: 'Show password',
    });
    expect(changeToggles).toHaveLength(3);

    await user.type(currentInput, MOCK_FIXTURE_PASSWORD);
    await user.click(changeToggles[0] as HTMLElement);
    expect(currentInput.type).toBe('text');
    expect(newInput.type).toBe('password');
    expect(confirmInput.type).toBe('password');

    await user.click(changeToggles[2] as HTMLElement);
    expect(currentInput.type).toBe('text');
    expect(newInput.type).toBe('password');
    expect(confirmInput.type).toBe('text');

    // Close modal -> reopening resets all 3 back to hidden
    await user.click(
      within(changeDialog).getByRole('button', { name: 'Cancel' }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Change password' }),
      ).not.toBeInTheDocument(),
    );
    await user.click(screen.getByRole('button', { name: 'Change password' }));
    const reopenedDialog = await screen.findByRole('dialog', {
      name: 'Change password',
    });
    expect(
      (
        within(reopenedDialog).getByLabelText(
          'Current password',
        ) as HTMLInputElement
      ).type,
    ).toBe('password');
    expect(
      (
        within(reopenedDialog).getByLabelText(
          'New password',
        ) as HTMLInputElement
      ).type,
    ).toBe('password');
    expect(
      (
        within(reopenedDialog).getByLabelText(
          'Confirm new password',
        ) as HTMLInputElement
      ).type,
    ).toBe('password');
    userView.unmount();

    // 2. Admin Create User & Reset Password dialogs
    configureMockAuth({ user: MOCK_ADMIN_USER });
    const adminView = renderRoutes(createRoutes, {
      route: '/admin/users',
      auth: 'admin',
    });
    await screen.findByRole('table', { name: 'Platform user accounts' });

    // Create User dialog
    await user.click(screen.getByRole('button', { name: 'New User' }));
    const createDialog = await screen.findByRole('dialog', {
      name: 'Create new user',
    });
    expect(
      within(createDialog).queryByRole('button', { name: /^(Show|Hide)$/ }),
    ).not.toBeInTheDocument();
    const createPwInput = within(createDialog).getByLabelText(
      'Password',
    ) as HTMLInputElement;
    const createPwToggle = within(createDialog).getByRole('button', {
      name: 'Show password',
    });
    expect(createPwInput.type).toBe('password');
    await user.click(
      within(createDialog).getByRole('button', { name: 'Generate' }),
    );
    // Generate reveals password via controlled visibility
    expect(createPwInput.type).toBe('text');
    expect(createPwToggle).toHaveAttribute('aria-label', 'Hide password');
    expect(createPwToggle).toHaveAttribute('aria-pressed', 'true');
    await user.click(createPwToggle);
    expect(createPwInput.type).toBe('password');
    await user.click(
      within(createDialog).getByRole('button', { name: 'Cancel' }),
    );

    // Reset Password dialog
    const testerRow = screen.getByText('tester').closest('tr');
    if (!testerRow) throw new Error('Missing tester row');
    await user.click(
      within(testerRow).getByRole('button', {
        name: 'More actions for tester',
      }),
    );
    await user.click(
      within(
        await screen.findByRole('menu', { name: 'Actions for tester' }),
      ).getByRole('menuitem', { name: 'Reset password for tester' }),
    );
    const resetDialog = await screen.findByRole('dialog', {
      name: /Reset password for “tester”/,
    });
    expect(
      within(resetDialog).queryByRole('button', { name: /^(Show|Hide)$/ }),
    ).not.toBeInTheDocument();
    const resetPwInput = within(resetDialog).getByLabelText(
      'New password',
    ) as HTMLInputElement;
    const resetPwToggle = within(resetDialog).getByRole('button', {
      name: 'Show password',
    });
    expect(resetPwInput.type).toBe('password');
    await user.click(
      within(resetDialog).getByRole('button', { name: 'Generate' }),
    );
    expect(resetPwInput.type).toBe('text');
    expect(resetPwToggle).toHaveAttribute('aria-label', 'Hide password');
    await user.click(resetPwToggle);
    expect(resetPwInput.type).toBe('password');
    adminView.unmount();
  });
});
