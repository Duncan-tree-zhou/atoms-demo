import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { authApi } from '@/features/auth/auth-api';
import {
  configureMockAuth,
  MOCK_ADMIN_USER,
  MOCK_FIXTURE_PASSWORD,
  MOCK_FIXTURE_USER,
  MOCK_USER_ID,
  seedMockSession,
} from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  adminOverviewUrl,
  authChangePasswordUrl,
  authMeUrl,
  connectSocket,
  installMockWebSocket,
  latestSocket,
  makeSession,
  messagesUrl,
  OTHER_SESSION_ID,
  SESSION_ID,
  sessionsUrl,
  sessionUrl,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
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

function expectNoHorizontalOverflow() {
  expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
    document.documentElement.clientWidth + 1,
  );
}

describe('Self-service Change Password modal (User UI and Admin Console)', () => {
  test('Should open from User UI on desktop and mobile with zero overflow, validate inputs, keep session on invalid_current_password/rate_limited, and succeed cleanly', async () => {
    const session = makeSession({ id: SESSION_ID, title: 'My Coffee Shop' });
    seedMockSession({
      ownerId: MOCK_USER_ID,
      session,
      messages: [],
      turns: [],
    });
    configureMockAuth({ user: MOCK_FIXTURE_USER });

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, { route: '/' });

    // Open session so an active WebSocket exists.
    await user.click(
      await screen.findByRole('button', { name: /^My Coffee Shop/ }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = latestSocket();
    await connectSocket(socket, session);
    expect(await screen.findByText('Connected')).toBeInTheDocument();
    expectNoHorizontalOverflow();

    // Open Change Password modal from desktop sidebar.
    const trigger = screen.getByRole('button', { name: 'Change password' });
    await user.click(trigger);
    const dialog = await screen.findByRole('dialog', {
      name: 'Change password',
    });
    expectNoHorizontalOverflow();

    // Client-side validation: short password & mismatch.
    await user.type(
      within(dialog).getByLabelText('Current password'),
      MOCK_FIXTURE_PASSWORD,
    );
    await user.type(within(dialog).getByLabelText('New password'), 'short');
    await user.type(
      within(dialog).getByLabelText('Confirm new password'),
      'different',
    );
    await user.click(
      within(dialog).getByRole('button', { name: 'Update password' }),
    );
    expect(
      within(dialog).getByText(/Password must be 8–128 characters/i),
    ).toBeVisible();
    expect(
      within(dialog).getByText(/New password and confirmation do not match/i),
    ).toBeVisible();

    // Server 401 invalid_current_password MUST stay in modal and MUST NOT log out or close WS.
    await user.clear(within(dialog).getByLabelText('Current password'));
    await user.type(
      within(dialog).getByLabelText('Current password'),
      'wrong-current-pass',
    );
    await user.clear(within(dialog).getByLabelText('New password'));
    await user.type(
      within(dialog).getByLabelText('New password'),
      'NewStrongPassword-2027!',
    );
    await user.clear(within(dialog).getByLabelText('Confirm new password'));
    await user.type(
      within(dialog).getByLabelText('Confirm new password'),
      'NewStrongPassword-2027!',
    );
    await user.click(
      within(dialog).getByRole('button', { name: 'Update password' }),
    );

    expect(
      await within(dialog).findByText('Current password is incorrect.'),
    ).toBeVisible();
    expect(view.router.state.location.pathname).toBe('/');
    expect(socket.closedByClient).toBe(false);
    expect(
      screen.getByRole('dialog', { name: 'Change password' }),
    ).toBeVisible();

    // 429 rate_limited stays in modal with Retry-After message.
    configureMockAuth({
      changePasswordFailure: 'rate_limited',
      retryAfterSeconds: 42,
    });
    await user.clear(within(dialog).getByLabelText('Current password'));
    await user.type(
      within(dialog).getByLabelText('Current password'),
      MOCK_FIXTURE_PASSWORD,
    );
    await user.click(
      within(dialog).getByRole('button', { name: 'Update password' }),
    );
    expect(await within(dialog).findByText(/wait 42 seconds/i)).toBeVisible();
    expect(view.router.state.location.pathname).toBe('/');

    // 200 OK closes modal, keeps session alive, and shows polite status notice.
    configureMockAuth({ changePasswordFailure: 'none' });
    await user.click(
      within(dialog).getByRole('button', { name: 'Update password' }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Change password' }),
      ).not.toBeInTheDocument(),
    );
    expect(view.router.state.location.pathname).toBe('/');
    expect(
      await screen.findByText(
        'Password updated. Other sessions have been signed out.',
      ),
    ).toBeVisible();

    // Verify mobile viewport (390x844): button reachable from mobile header and modal has zero overflow.
    await page.viewport(390, 844);
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: 'Change password' }),
      ).toBeVisible(),
    );
    expectNoHorizontalOverflow();
    await user.click(screen.getByRole('button', { name: 'Change password' }));
    const mobileDialog = await screen.findByRole('dialog', {
      name: 'Change password',
    });
    expectNoHorizontalOverflow();
    // Inputs must have been cleared after previous success.
    expect(within(mobileDialog).getByLabelText('Current password')).toHaveValue(
      '',
    );
    expect(within(mobileDialog).getByLabelText('New password')).toHaveValue('');
    // Escape closes modal cleanly.
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Change password' }),
      ).not.toBeInTheDocument(),
    );
    view.unmount();
  });

  test('Should open and succeed from Admin Console header on desktop (1280x900) and mobile (390x844) with zero overflow', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });

    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    expectNoHorizontalOverflow();

    await user.click(screen.getByRole('button', { name: 'Change password' }));
    const dialog = await screen.findByRole('dialog', {
      name: 'Change password',
    });
    expectNoHorizontalOverflow();

    await user.type(
      within(dialog).getByLabelText('Current password'),
      MOCK_FIXTURE_PASSWORD,
    );
    await user.type(
      within(dialog).getByLabelText('New password'),
      'AdminNewPass-2027!',
    );
    await user.type(
      within(dialog).getByLabelText('Confirm new password'),
      'AdminNewPass-2027!',
    );
    await user.click(
      within(dialog).getByRole('button', { name: 'Update password' }),
    );

    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Change password' }),
      ).not.toBeInTheDocument(),
    );
    expect(view.router.state.location.pathname).toBe('/admin');
    expect(
      await screen.findByText(
        'Password updated. Other sessions have been signed out.',
      ),
    ).toBeVisible();

    // Mobile Admin header check (390x844)
    await page.viewport(390, 844);
    expect(
      screen.getByRole('button', { name: 'Change password' }),
    ).toBeVisible();
    expectNoHorizontalOverflow();
    await user.click(screen.getByRole('button', { name: 'Change password' }));
    await screen.findByRole('dialog', { name: 'Change password' });
    expectNoHorizontalOverflow();
    view.unmount();
  });

  test('Should abort in-flight change-password request cleanly on unmount and redirect on 401 not_authenticated', async () => {
    configureMockAuth({ user: MOCK_FIXTURE_USER });
    let capturedSignal: AbortSignal | undefined;
    const spy = vi
      .spyOn(authApi, 'changePassword')
      .mockImplementation((_body, signal) => {
        capturedSignal = signal;
        return new Promise((_resolve, reject) => {
          signal?.addEventListener('abort', () => {
            reject(new DOMException('Aborted', 'AbortError'));
          });
        });
      });

    try {
      const user = userEvent.setup();
      const abortView = renderRoutes(createRoutes, { route: '/' });
      await screen.findByText('No sessions yet');
      await user.click(screen.getByRole('button', { name: 'Change password' }));
      const dialog = await screen.findByRole('dialog', {
        name: 'Change password',
      });
      await user.type(
        within(dialog).getByLabelText('Current password'),
        MOCK_FIXTURE_PASSWORD,
      );
      await user.type(
        within(dialog).getByLabelText('New password'),
        'NewStrongPassword-2027!',
      );
      await user.type(
        within(dialog).getByLabelText('Confirm new password'),
        'NewStrongPassword-2027!',
      );
      await user.click(
        within(dialog).getByRole('button', { name: 'Update password' }),
      );
      await waitFor(() =>
        expect(
          within(dialog).getByRole('button', { name: 'Updating…' }),
        ).toBeDisabled(),
      );
      expect(capturedSignal).toBeDefined();
      expect(capturedSignal?.aborted).toBe(false);
      // Escape must be ignored while submitting.
      await user.keyboard('{Escape}');
      expect(
        screen.getByRole('dialog', { name: 'Change password' }),
      ).toBeVisible();
      abortView.unmount();
      expect(capturedSignal?.aborted).toBe(true);
    } finally {
      spy.mockRestore();
    }

    // 401 not_authenticated during change-password MUST redirect to /login.
    configureMockAuth({
      user: MOCK_FIXTURE_USER,
      changePasswordFailure: 'unauthorized',
    });
    const user = userEvent.setup();
    const expiredView = renderRoutes(createRoutes, { route: '/' });
    await screen.findByText('No sessions yet');
    await user.click(screen.getByRole('button', { name: 'Change password' }));
    const dialog = await screen.findByRole('dialog', {
      name: 'Change password',
    });
    await user.type(
      within(dialog).getByLabelText('Current password'),
      MOCK_FIXTURE_PASSWORD,
    );
    await user.type(
      within(dialog).getByLabelText('New password'),
      'NewStrongPassword-2027!',
    );
    await user.type(
      within(dialog).getByLabelText('Confirm new password'),
      'NewStrongPassword-2027!',
    );
    await user.click(
      within(dialog).getByRole('button', { name: 'Update password' }),
    );
    await waitFor(() =>
      expect(expiredView.router.state.location.pathname).toBe('/login'),
    );
    expiredView.unmount();
  });
});

describe('Auth-rotation coordination across REST and both WebSocket clients (P1-3)', () => {
  test('Should suppress concurrent background Admin Overview 401 during password change and keep admin signed in', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    let releaseChangePassword: (() => void) | undefined;
    let overviewCalls = 0;
    let overview401Fired = false;
    let rotated = false;

    worker.use(
      http.post(authChangePasswordUrl, async () => {
        await new Promise<void>((resolve) => {
          releaseChangePassword = resolve;
        });
        rotated = true;
        return HttpResponse.json({ user: MOCK_ADMIN_USER });
      }),
      http.get(adminOverviewUrl, () => {
        overviewCalls += 1;
        // Second call (manual Refresh / background poll while change-password is in flight)
        // simulates a stale pre-rotation cookie returning 401 not_authenticated.
        if (overviewCalls === 2 && !rotated) {
          overview401Fired = true;
          return HttpResponse.json(
            {
              error: {
                code: 'not_authenticated',
                message: 'Authentication required.',
              },
            },
            { status: 401 },
          );
        }
        return HttpResponse.json({
          users: { total: 2, active: 2, admins: 1, active_admins: 1 },
          sessions: { total: 0, published: 0, deleting: 0, global_limit: 100 },
          runtime: {
            generating_turns: 0,
            queued_turns: 0,
            max_concurrent_turns: 3,
            publish_busy: false,
            publishing_session_id: null,
          },
          usage: {
            total_tokens: 0,
            input_tokens: 0,
            output_tokens: 0,
            cached_input_tokens: 0,
            request_count: 0,
            session_token_limit: 100_000_000,
          },
          storage: {
            host_disk_free_pct: 68.4,
            host_disk_free_bytes: 29_360_128_000,
            host_disk_total_bytes: 42_949_672_960,
            host_disk_min_free_pct: 20.0,
            media_backend: 'aliyun_oss',
            media_blob_count: 0,
            media_physical_bytes: 0,
            media_logical_bytes: 0,
            media_asset_count: 0,
          },
        });
      }),
    );

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    await waitFor(() => expect(overviewCalls).toBe(1));

    // Start Change Password (in-flight rotation).
    await user.click(screen.getByRole('button', { name: 'Change password' }));
    const dialog = await screen.findByRole('dialog', {
      name: 'Change password',
    });
    await user.type(
      within(dialog).getByLabelText('Current password'),
      MOCK_FIXTURE_PASSWORD,
    );
    await user.type(
      within(dialog).getByLabelText('New password'),
      'AdminRotated-2027!',
    );
    await user.type(
      within(dialog).getByLabelText('Confirm new password'),
      'AdminRotated-2027!',
    );
    await user.click(
      within(dialog).getByRole('button', { name: 'Update password' }),
    );
    await waitFor(() => expect(releaseChangePassword).toBeDefined());

    // Trigger concurrent background Admin Overview request while rotation is in flight.
    // It receives 401 with pre-rotation cookie, awaits rotation, and MUST NOT log out!
    const { consoleApi } = await import('@/features/console/api');
    const bgOverviewPromise = consoleApi.getAdminOverview().catch((e) => e);
    await waitFor(() => expect(overview401Fired).toBe(true));

    // Complete password rotation 200 OK.
    await act(async () => {
      releaseChangePassword?.();
      await bgOverviewPromise;
      await Promise.resolve();
    });

    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Change password' }),
      ).not.toBeInTheDocument(),
    );
    expect(view.router.state.location.pathname).toBe('/admin');
    expect(
      await screen.findByText(
        'Password updated. Other sessions have been signed out.',
      ),
    ).toBeVisible();
    view.unmount();
  });

  test('Should make BOTH useSessionChat and useTargetDeletionSocket await in-flight auth rotation before /api/auth/me and reconnect cleanly without logging out', async () => {
    const primary = makeSession({ id: SESSION_ID, title: 'Primary Chat App' });
    const other = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Other Deleting App',
      status: 'deleting',
    });
    configureMockAuth({ user: MOCK_FIXTURE_USER });

    const events: string[] = [];
    let releaseChangePassword: (() => void) | undefined;
    let rotated = false;

    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [primary, other], limit: 10 }),
      ),
      http.get(sessionUrl(primary.id), () => HttpResponse.json(primary)),
      http.get(sessionUrl(other.id), () => HttpResponse.json(other)),
      http.get(messagesUrl(primary.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
      http.get(`${sessionUrl(primary.id)}/turns`, () =>
        HttpResponse.json({ turns: [] }),
      ),
      http.post(authChangePasswordUrl, async () => {
        events.push('change_password:start');
        await new Promise<void>((resolve) => {
          releaseChangePassword = resolve;
        });
        rotated = true;
        events.push('change_password:done');
        return HttpResponse.json({ user: MOCK_FIXTURE_USER });
      }),
      http.get(authMeUrl, () => {
        events.push(`me:rotated=${String(rotated)}`);
        if (!rotated) {
          return HttpResponse.json(
            {
              error: {
                code: 'not_authenticated',
                message: 'Authentication required.',
              },
            },
            { status: 401 },
          );
        }
        return HttpResponse.json({ user: MOCK_FIXTURE_USER });
      }),
    );

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, { route: '/' });

    // 1. Open primary session (starts useSessionChat WS)
    await user.click(
      await screen.findByRole('button', { name: /^Primary Chat App/ }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const chatSocket = MockWebSocket.instances[0];
    if (!chatSocket) throw new Error('Chat socket missing');
    await connectSocket(chatSocket, primary);
    expect(await screen.findByText('Connected')).toBeInTheDocument();

    // 2. Open non-selected deletion dialog (starts useTargetDeletionSocket WS)
    await user.click(
      screen.getByRole('button', { name: `Delete session ${other.title}` }),
    );
    await screen.findByRole('dialog', { name: 'Delete session' });
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    const targetSocket = MockWebSocket.instances[1];
    if (!targetSocket) throw new Error('Target socket missing');
    await connectSocket(targetSocket, other);

    // 3. Start auth-rotating password change in flight.
    const changePromise = authApi.changePassword({
      current_password: MOCK_FIXTURE_PASSWORD,
      new_password: 'RotatedWsPass-2027!',
    });
    await waitFor(() => expect(releaseChangePassword).toBeDefined());

    // 4. Simulate server-initiated Close 1008 on BOTH sockets while rotation is in flight!
    await act(async () => {
      chatSocket.serverClose();
      targetSocket.serverClose();
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 30));
    });

    // Neither socket may call GET /api/auth/me before change-password finishes!
    expect(events).toEqual(['change_password:start']);

    // 5. Release change-password 200 OK; both sockets wake up, call /me with rotated cookie, and reconnect!
    await act(async () => {
      releaseChangePassword?.();
      await changePromise;
    });

    await waitFor(() =>
      expect(MockWebSocket.instances.length).toBeGreaterThanOrEqual(4),
    );
    expect(events[0]).toBe('change_password:start');
    expect(events[1]).toBe('change_password:done');
    expect(events.slice(2)).toEqual(['me:rotated=true', 'me:rotated=true']);
    expect(view.router.state.location.pathname).toBe('/');
    expect(
      screen.queryByRole('heading', { name: /Sign in|登录/ }),
    ).not.toBeInTheDocument();
    view.unmount();
  });

  test('Should still redirect to /login if change-password itself fails with 401 not_authenticated while a background 401 is awaiting rotation', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    let releaseChangePassword: (() => void) | undefined;
    let overviewCalls = 0;

    worker.use(
      http.post(authChangePasswordUrl, async () => {
        await new Promise<void>((resolve) => {
          releaseChangePassword = resolve;
        });
        return HttpResponse.json(
          {
            error: {
              code: 'not_authenticated',
              message: 'Authentication required.',
            },
          },
          { status: 401 },
        );
      }),
      http.get(adminOverviewUrl, () => {
        overviewCalls += 1;
        if (overviewCalls === 2) {
          return HttpResponse.json(
            {
              error: {
                code: 'not_authenticated',
                message: 'Authentication required.',
              },
            },
            { status: 401 },
          );
        }
        return HttpResponse.json({
          users: { total: 2, active: 2, admins: 1, active_admins: 1 },
          sessions: { total: 0, published: 0, deleting: 0, global_limit: 100 },
          runtime: {
            generating_turns: 0,
            queued_turns: 0,
            max_concurrent_turns: 3,
            publish_busy: false,
            publishing_session_id: null,
          },
          usage: {
            total_tokens: 0,
            input_tokens: 0,
            output_tokens: 0,
            cached_input_tokens: 0,
            request_count: 0,
            session_token_limit: 100_000_000,
          },
          storage: {
            host_disk_free_pct: 68.4,
            host_disk_free_bytes: 29_360_128_000,
            host_disk_total_bytes: 42_949_672_960,
            host_disk_min_free_pct: 20.0,
            media_backend: 'aliyun_oss',
            media_blob_count: 0,
            media_physical_bytes: 0,
            media_logical_bytes: 0,
            media_asset_count: 0,
          },
        });
      }),
    );

    const view = renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    await waitFor(() => expect(overviewCalls).toBe(1));

    const rotationPromise = authApi
      .changePassword({
        current_password: MOCK_FIXTURE_PASSWORD,
        new_password: 'WillFailRevoked-2027!',
      })
      .catch((e) => e);
    await waitFor(() => expect(releaseChangePassword).toBeDefined());

    const { consoleApi } = await import('@/features/console/api');
    const bgPromise = consoleApi.getAdminOverview().catch((e) => e);
    await waitFor(() => expect(overviewCalls).toBe(2));

    await act(async () => {
      releaseChangePassword?.();
      await Promise.all([rotationPromise, bgPromise]);
      await Promise.resolve();
    });

    await waitFor(() =>
      expect(view.router.state.location.pathname).toBe('/login'),
    );
    view.unmount();
  });
});
