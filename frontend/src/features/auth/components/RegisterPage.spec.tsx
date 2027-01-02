import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import {
  configureMockAuth,
  MOCK_ADMIN_USER,
  MOCK_FIXTURE_USER,
  seedMockInvite,
} from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  authRegisterUrl,
  authRegistrationConfigUrl,
  installMockWebSocket,
  worker,
} from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

const LOCALE_KEY = 'atoms.login.locale.v1';
const VALID_INVITE_CODE = 'AETH-9K2MP-4P7QR-8R3XT-6V5NW';

beforeEach(async () => {
  installMockWebSocket();
  localStorage.clear();
  sessionStorage.clear();
  document.documentElement.lang = 'en';
  document.title = 'Aether';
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

describe('Public /register page and conditional /login registration link (Issue #226)', () => {
  test('Should show /register link on /login only when mode is invite_only and hide it when disabled or on config failure', async () => {
    localStorage.setItem(LOCALE_KEY, 'en');
    configureMockAuth({ user: null, registrationMode: 'invite_only' });
    const user = userEvent.setup();

    const enabledView = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    const registerLink = await screen.findByRole('link', {
      name: 'Create account with invite code',
    });
    expect(registerLink).toBeVisible();
    expect(registerLink).toHaveAttribute('href', '/register');
    expectNoHorizontalOverflow();

    await user.click(registerLink);
    await waitFor(() =>
      expect(enabledView.router.state.location.pathname).toBe('/register'),
    );
    expect(
      await screen.findByRole('heading', { name: 'Create an Aether account' }),
    ).toBeVisible();
    enabledView.unmount();

    // When disabled, /login hides the /register link completely.
    configureMockAuth({ user: null, registrationMode: 'disabled' });
    const disabledView = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeVisible();
    await waitFor(() =>
      expect(
        screen.queryByRole('link', { name: 'Create account with invite code' }),
      ).not.toBeInTheDocument(),
    );
    expect(document.querySelector('a[href="/register"]')).toBeNull();
    disabledView.unmount();

    // When registration-config fails, /login stays usable and hides the link.
    worker.use(http.get(authRegistrationConfigUrl, () => HttpResponse.error()));
    const errorView = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeVisible();
    expect(document.querySelector('a[href="/register"]')).toBeNull();
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled();
    errorView.unmount();
  });

  test('Should prefill ?invite code, validate inputs, surface contract errors inline, and auto-login to / on 201', async () => {
    localStorage.setItem(LOCALE_KEY, 'en');
    configureMockAuth({ user: null, registrationMode: 'invite_only' });
    seedMockInvite({
      code: VALID_INVITE_CODE,
      note: 'Beta invite',
      max_uses: 2,
      default_max_retained_sessions: 3,
      default_max_total_tokens: 5_000_000,
    });

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, {
      route: `/register?invite=${encodeURIComponent(`  ${VALID_INVITE_CODE}  `)}`,
      auth: 'unauthenticated',
    });

    const inviteInput = (await screen.findByLabelText(
      'Invite code',
    )) as HTMLInputElement;
    expect(inviteInput.value).toBe(VALID_INVITE_CODE);
    // Invite code is never persisted to browser storage.
    expect(localStorage.getItem('invite')).toBeNull();
    expect(sessionStorage.length).toBe(0);
    expect(document.title).toBe('Create account | Aether');
    expect(document.documentElement.lang).toBe('en');
    expectNoHorizontalOverflow();

    // Client-side validation: invalid username, short password, mismatched confirm.
    await user.type(screen.getByLabelText('Username'), 'a');
    await user.type(screen.getByLabelText('Password'), 'short');
    await user.type(screen.getByLabelText('Confirm password'), 'different');
    await user.click(screen.getByRole('button', { name: 'Create account' }));

    expect(
      await screen.findByText(/Use 2–64 lowercase letters/i),
    ).toBeVisible();
    expect(
      screen.getByText('Password must be 8–128 characters.'),
    ).toBeVisible();
    expect(screen.getByText('Passwords do not match.')).toBeVisible();

    // 1. invalid_invite_code (400)
    await user.clear(inviteInput);
    await user.type(inviteInput, 'AETH-WRONG-CODE');
    await user.clear(screen.getByLabelText('Username'));
    await user.type(screen.getByLabelText('Username'), '  Alice_1 ');
    expect(screen.getByText(/Saved as "alice_1"/)).toBeVisible();
    await user.clear(screen.getByLabelText('Password'));
    await user.type(screen.getByLabelText('Password'), 'StrongPass2027!');
    await user.clear(screen.getByLabelText('Confirm password'));
    await user.type(
      screen.getByLabelText('Confirm password'),
      'StrongPass2027!',
    );
    await user.click(screen.getByRole('button', { name: 'Create account' }));
    expect(
      await screen.findByText('Invalid or expired invite code.'),
    ).toBeVisible();

    // 2. username_already_exists (409) against fixture-user
    await user.clear(inviteInput);
    await user.type(inviteInput, VALID_INVITE_CODE);
    await user.clear(screen.getByLabelText('Username'));
    await user.type(screen.getByLabelText('Username'), 'Fixture-User');
    await user.click(screen.getByRole('button', { name: 'Create account' }));
    expect(
      await screen.findByText('A user with this username already exists.'),
    ).toBeVisible();

    // 3. 429 rate_limited with Retry-After + bilingual ZH/EN toggle
    worker.use(
      http.post(authRegisterUrl, () =>
        HttpResponse.json(
          { error: { code: 'rate_limited', message: 'Too many attempts.' } },
          { status: 429, headers: { 'Retry-After': '45' } },
        ),
      ),
    );
    await user.clear(screen.getByLabelText('Username'));
    await user.type(screen.getByLabelText('Username'), 'alice_1');
    await user.click(screen.getByRole('button', { name: 'Create account' }));
    expect(
      await screen.findByText(
        'Too many registration attempts. Please wait 45 seconds and try again.',
      ),
    ).toBeVisible();

    // Switch to ZH and confirm localized error + heading + mobile viewport zero overflow
    const toggle = document.querySelector<HTMLElement>(
      '[data-login-locale-toggle]',
    );
    if (!toggle) throw new Error('Missing locale toggle');
    await user.click(within(toggle).getByRole('button', { name: 'Chinese' }));
    expect(document.documentElement.lang).toBe('zh-Hans');
    expect(document.title).toBe('创建账号 | Aether');
    expect(
      screen.getByText('注册尝试过于频繁，请在 45 秒后重试。'),
    ).toBeVisible();

    await page.viewport(390, 844);
    expectNoHorizontalOverflow();
    await page.viewport(1280, 900);

    // Switch back to EN and test registration_capacity_reached (409)
    await user.click(within(toggle).getByRole('button', { name: 'English' }));
    worker.resetHandlers();
    configureMockAuth({
      user: null,
      registrationMode: 'invite_only',
      registerFailure: 'capacity_reached',
    });
    await user.click(screen.getByRole('button', { name: 'Create account' }));
    expect(
      await screen.findByText(
        'Registration is currently at capacity. Please contact an administrator.',
      ),
    ).toBeVisible();

    // 4. 201 Created -> auto sign-in -> redirect to / with quota meter visible
    configureMockAuth({
      user: null,
      registrationMode: 'invite_only',
      registerFailure: 'none',
    });
    await user.click(screen.getByRole('button', { name: 'Create account' }));

    await waitFor(() => expect(view.router.state.location.pathname).toBe('/'));
    const sidebar = await screen.findByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(within(sidebar).getByText('alice_1')).toBeVisible();
    expect(within(sidebar).getByText('0 / 5M tokens')).toBeVisible();
    view.unmount();
  });

  test('Should show closed-registration notice with link back to /login when mode is disabled', async () => {
    localStorage.setItem(LOCALE_KEY, 'en');
    configureMockAuth({ user: null, registrationMode: 'disabled' });
    const user = userEvent.setup();

    const view = renderRoutes(createRoutes, {
      route: '/register',
      auth: 'unauthenticated',
    });

    expect(
      await screen.findByRole('heading', {
        name: 'Registration is currently closed',
      }),
    ).toBeVisible();
    expect(screen.queryByLabelText('Invite code')).not.toBeInTheDocument();
    const backLink = screen.getByRole('link', { name: 'Back to sign in' });
    expect(backLink).toHaveAttribute('href', '/login');
    expectNoHorizontalOverflow();

    await user.click(backLink);
    await waitFor(() =>
      expect(view.router.state.location.pathname).toBe('/login'),
    );
    view.unmount();
  });

  test('Should redirect already-authenticated users away from /register by role', async () => {
    configureMockAuth({ user: MOCK_FIXTURE_USER });
    const userView = renderRoutes(createRoutes, {
      route: '/register',
      auth: 'authenticated',
    });
    await waitFor(() =>
      expect(userView.router.state.location.pathname).toBe('/'),
    );
    userView.unmount();

    configureMockAuth({ user: MOCK_ADMIN_USER });
    const adminView = renderRoutes(createRoutes, {
      route: '/register',
      auth: 'admin',
    });
    await waitFor(() =>
      expect(adminView.router.state.location.pathname).toBe('/admin'),
    );
    adminView.unmount();
  });
});
