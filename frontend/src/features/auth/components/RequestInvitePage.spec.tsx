import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import {
  configureMockAuth,
  getMockInviteRequests,
  MOCK_ADMIN_USER,
  MOCK_FIXTURE_USER,
} from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  authInviteRequestsUrl,
  installMockWebSocket,
  worker,
} from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

const LOCALE_KEY = 'atoms.login.locale.v1';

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
    window.innerWidth,
  );
}

describe('Public /request-invite page and conditional entry links (Issue #233)', () => {
  test('Should show /request-invite secondary link on /login and /register only when invite_only and hide it when disabled', async () => {
    localStorage.setItem(LOCALE_KEY, 'en');
    configureMockAuth({ user: null, registrationMode: 'invite_only' });
    const user = userEvent.setup();

    // /login shows link to /request-invite
    const loginView = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    const loginReqLink = await screen.findByRole('link', {
      name: 'Request an invite',
    });
    expect(loginReqLink).toBeVisible();
    expect(loginReqLink).toHaveAttribute('href', '/request-invite');
    await user.click(loginReqLink);
    await waitFor(() =>
      expect(loginView.router.state.location.pathname).toBe('/request-invite'),
    );
    expect(
      await screen.findByRole('heading', { name: 'Request an Aether invite' }),
    ).toBeVisible();
    loginView.unmount();

    // /register shows link to /request-invite when invite_only
    const registerView = renderRoutes(createRoutes, {
      route: '/register',
      auth: 'unauthenticated',
    });
    const regReqLink = await screen.findByRole('link', {
      name: 'Request an invite',
    });
    expect(regReqLink).toBeVisible();
    expect(regReqLink).toHaveAttribute('href', '/request-invite');
    registerView.unmount();

    // Disabled mode hides /request-invite links on both /login and /register
    configureMockAuth({ user: null, registrationMode: 'disabled' });
    const disabledLogin = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeVisible();
    await waitFor(() =>
      expect(document.querySelector('a[href="/request-invite"]')).toBeNull(),
    );
    disabledLogin.unmount();

    const disabledRegister = renderRoutes(createRoutes, {
      route: '/register',
      auth: 'unauthenticated',
    });
    expect(
      await screen.findByRole('heading', {
        name: 'Registration is currently closed',
      }),
    ).toBeVisible();
    expect(document.querySelector('a[href="/request-invite"]')).toBeNull();
    disabledRegister.unmount();
  });

  test('Should validate inputs, render offscreen honeypot, handle rate-limit/queue-full/disabled errors, support ZH/EN toggle, and show confirmation state at 1280x900 & 390x844', async () => {
    localStorage.setItem(LOCALE_KEY, 'en');
    configureMockAuth({ user: null, registrationMode: 'invite_only' });
    const user = userEvent.setup();

    const view = renderRoutes(createRoutes, {
      route: '/request-invite',
      auth: 'unauthenticated',
    });

    expect(
      await screen.findByRole('heading', { name: 'Request an Aether invite' }),
    ).toBeVisible();
    expect(document.title).toBe('Request an invite | Aether');
    expect(document.documentElement.lang).toBe('en');
    expectNoHorizontalOverflow();

    // Verify offscreen honeypot attributes
    const honeypot = document.querySelector<HTMLInputElement>(
      'input[name="website"]',
    );
    expect(honeypot).not.toBeNull();
    expect(honeypot).toHaveAttribute('aria-hidden', 'true');
    expect(honeypot).toHaveAttribute('tabindex', '-1');
    expect(honeypot).toHaveAttribute('autocomplete', 'off');

    // Client-side validation for empty / invalid fields
    await user.click(screen.getByRole('button', { name: 'Submit request' }));
    expect(await screen.findByText('Enter your name.')).toBeVisible();
    expect(screen.getByText('Enter your email address.')).toBeVisible();
    expect(
      screen.getByText('Tell us briefly what you plan to build.'),
    ).toBeVisible();

    await user.type(screen.getByLabelText('Your name'), 'Ada Lovelace');
    await user.type(screen.getByLabelText('Email address'), 'not-an-email');
    await user.type(
      screen.getByLabelText('What would you like to build?'),
      'Building our studio site.',
    );
    await user.click(screen.getByRole('button', { name: 'Submit request' }));
    expect(
      await screen.findByText(
        'Enter a valid email address (e.g. name@example.com).',
      ),
    ).toBeVisible();

    // Fix email and test 429 rate_limited with Retry-After
    const emailInput = screen.getByLabelText('Email address');
    await user.clear(emailInput);
    await user.type(emailInput, 'Ada@Example.com');

    worker.use(
      http.post(authInviteRequestsUrl, () =>
        HttpResponse.json(
          { error: { code: 'rate_limited', message: 'Too many requests.' } },
          { status: 429, headers: { 'Retry-After': '90' } },
        ),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Submit request' }));
    expect(
      await screen.findByText(
        'Too many invite requests. Please wait 90 seconds and try again.',
      ),
    ).toBeVisible();

    // Switch to ZH and verify localized 429 + mobile 390x844 zero overflow
    const localeToggle = document.querySelector<HTMLElement>(
      '[data-login-locale-toggle]',
    );
    if (!localeToggle) throw new Error('Missing locale toggle');
    await user.click(
      within(localeToggle).getByRole('button', { name: 'Chinese' }),
    );
    expect(document.documentElement.lang).toBe('zh-Hans');
    expect(document.title).toBe('申请邀请码 | Aether');
    expect(screen.getByText('申请过于频繁，请在 90 秒后重试。')).toBeVisible();

    await page.viewport(390, 844);
    expectNoHorizontalOverflow();
    await page.viewport(1280, 900);

    // Switch back to EN and test 503 invite_request_queue_full
    await user.click(
      within(localeToggle).getByRole('button', { name: 'English' }),
    );
    worker.resetHandlers();
    configureMockAuth({
      user: null,
      registrationMode: 'invite_only',
      inviteRequestFailure: 'queue_full',
    });
    await user.click(screen.getByRole('button', { name: 'Submit request' }));
    expect(
      await screen.findByText(
        'Invite request queue is temporarily full. Please try again later.',
      ),
    ).toBeVisible();

    // Successful 201 submission -> confirmation state + stored pending request
    configureMockAuth({
      user: null,
      registrationMode: 'invite_only',
      inviteRequestFailure: 'none',
    });
    await user.click(screen.getByRole('button', { name: 'Submit request' }));
    expect(
      await screen.findByRole('heading', { name: 'Request received' }),
    ).toBeVisible();
    expect(
      screen.getByRole('link', { name: 'Back to sign in' }),
    ).toHaveAttribute('href', '/login');
    expect(
      screen.getByRole('link', { name: 'Create account with invite code' }),
    ).toHaveAttribute('href', '/register');
    expect(getMockInviteRequests()).toHaveLength(1);
    expect(getMockInviteRequests()[0]?.email).toBe('ada@example.com');
    expectNoHorizontalOverflow();
    view.unmount();

    // Disabled mode renders localized closed notice on /request-invite
    configureMockAuth({ user: null, registrationMode: 'disabled' });
    const disabledView = renderRoutes(createRoutes, {
      route: '/request-invite',
      auth: 'unauthenticated',
    });
    expect(
      await screen.findByRole('heading', {
        name: 'Invite requests are currently closed',
      }),
    ).toBeVisible();
    expect(
      screen.getByRole('link', { name: 'Back to sign in' }),
    ).toHaveAttribute('href', '/login');
    disabledView.unmount();
  });

  test('Should redirect authenticated users visiting /request-invite by role', async () => {
    configureMockAuth({ user: MOCK_FIXTURE_USER });
    const userView = renderRoutes(createRoutes, {
      route: '/request-invite',
      auth: 'authenticated',
    });
    await waitFor(() =>
      expect(userView.router.state.location.pathname).toBe('/'),
    );
    userView.unmount();

    configureMockAuth({ user: MOCK_ADMIN_USER });
    const adminView = renderRoutes(createRoutes, {
      route: '/request-invite',
      auth: 'admin',
    });
    await waitFor(() =>
      expect(adminView.router.state.location.pathname).toBe('/admin'),
    );
    adminView.unmount();
  });
});
