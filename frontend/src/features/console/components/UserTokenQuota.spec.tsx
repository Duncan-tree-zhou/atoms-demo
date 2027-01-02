import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { USER_TOKEN_LIMIT_REACHED_MESSAGE } from '@/features/console/errors';
import {
  configureMockAuth,
  MOCK_USER_ID,
  seedMockAccount,
  seedMockSession,
  updateMockAccountRecord,
} from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeMessage,
  makePlan,
  makeProgress,
  makeSession,
  makeTurnRecord,
  PLAN_ID,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Per-user lifetime token quota UI, user_token_limit_reached & silent AuthProvider refresh (Issue #226)', () => {
  test('Should hide sidebar token quota meter for unlimited accounts and show compact meter for capped accounts', async () => {
    // 1. Unlimited account (max_total_tokens: null): zero quota UI clutter
    seedMockAccount({
      id: MOCK_USER_ID,
      username: 'tester',
      role: 'user',
      lifetime_tokens_used: 185_000,
      max_total_tokens: null,
    });
    configureMockAuth({
      user: {
        id: MOCK_USER_ID,
        username: 'tester',
        role: 'user',
        lifetime_tokens_used: 185_000,
        max_total_tokens: null,
      },
    });
    const unlimitedView = renderRoutes(createRoutes, {
      route: '/',
      auth: 'boot',
    });
    const unlimitedSidebar = await screen.findByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(within(unlimitedSidebar).getByText('tester')).toBeVisible();
    expect(
      unlimitedSidebar.querySelector('[data-user-token-quota="true"]'),
    ).toBeNull();
    expect(
      within(unlimitedSidebar).queryByText(/Token budget/i),
    ).not.toBeInTheDocument();
    unlimitedView.unmount();

    // 2. Capped account: compact meter rendered in sidebar account footer
    seedMockAccount({
      id: MOCK_USER_ID,
      username: 'invited-user',
      role: 'user',
      lifetime_tokens_used: 1_200_000,
      max_total_tokens: 5_000_000,
    });
    configureMockAuth({
      user: {
        id: MOCK_USER_ID,
        username: 'invited-user',
        role: 'user',
        lifetime_tokens_used: 1_200_000,
        max_total_tokens: 5_000_000,
      },
    });
    const cappedView = renderRoutes(createRoutes, {
      route: '/',
      auth: 'boot',
    });
    const cappedSidebar = await screen.findByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(within(cappedSidebar).getByText('invited-user')).toBeVisible();
    expect(within(cappedSidebar).getByText('Token budget')).toBeVisible();
    expect(within(cappedSidebar).getByText('1.2M / 5M tokens')).toBeVisible();
    const progress = within(cappedSidebar).getByRole('progressbar', {
      name: /1,200,000 of 5,000,000 tokens/,
    });
    expect(progress).toHaveAttribute('aria-valuenow', '1200000');
    expect(progress).toHaveAttribute('aria-valuemax', '5000000');
    cappedView.unmount();
  });

  test('Should silently refresh user quota in-place on turn_finished and focus without unmounting ChatView or closing WebSocket', async () => {
    seedMockAccount({
      id: MOCK_USER_ID,
      username: 'capped-builder',
      role: 'user',
      lifetime_tokens_used: 1_200_000,
      max_total_tokens: 5_000_000,
    });
    configureMockAuth({
      user: {
        id: MOCK_USER_ID,
        username: 'capped-builder',
        role: 'user',
        lifetime_tokens_used: 1_200_000,
        max_total_tokens: 5_000_000,
      },
    });
    const session = makeSession({ title: 'Quota live app' });
    seedMockSession({
      ownerId: MOCK_USER_ID,
      session,
      messages: [],
      turns: [],
    });

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, {
      route: '/',
      auth: 'boot',
    });

    const sidebar = await screen.findByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(within(sidebar).getByText('1.2M / 5M tokens')).toBeVisible();

    await user.click(
      await screen.findByRole('button', { name: /^Quota live app/i }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = latestSocket();
    await connectSocket(socket, session);
    expect(await screen.findByText('Connected')).toBeInTheDocument();

    // Update backend mock account usage, then emit turn_finished over WS.
    updateMockAccountRecord(MOCK_USER_ID, (cur) => ({
      ...cur,
      lifetime_tokens_used: 2_400_000,
    }));
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });

    // Quota updates silently in-place without unmounting ChatView or cycling WS!
    expect(await within(sidebar).findByText('2.4M / 5M tokens')).toBeVisible();
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(socket.readyState).toBe(MockWebSocket.OPEN);
    expect(
      screen.queryByText('Checking your session…'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Connected')).toBeInTheDocument();

    // Admin raises cap -> focus triggers silent in-place refresh too!
    updateMockAccountRecord(MOCK_USER_ID, (cur) => ({
      ...cur,
      max_total_tokens: 10_000_000,
    }));
    act(() => {
      window.dispatchEvent(new Event('focus'));
    });
    expect(await within(sidebar).findByText('2.4M / 10M tokens')).toBeVisible();
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(socket.readyState).toBe(MockWebSocket.OPEN);

    view.unmount();
  });

  test('Should render user_token_limit_reached on WS error and HTTP 409 plan approve without clearing auth state', async () => {
    seedMockAccount({
      id: MOCK_USER_ID,
      username: 'capped-user',
      role: 'user',
      lifetime_tokens_used: 5_000_000,
      max_total_tokens: 5_000_000,
    });
    configureMockAuth({
      user: {
        id: MOCK_USER_ID,
        username: 'capped-user',
        role: 'user',
        lifetime_tokens_used: 5_000_000,
        max_total_tokens: 5_000_000,
      },
    });
    const session = makeSession({
      title: 'Capped plan app',
      status: 'awaiting_plan',
      updated_at: '2027-01-02T10:00:00Z',
    });
    seedMockSession({
      ownerId: MOCK_USER_ID,
      session,
      messages: [
        makeMessage(
          'u1',
          'user',
          'Build a landing page',
          '2027-01-02T09:59:00Z',
          't1',
        ),
      ],
      turns: [
        makeTurnRecord({
          turn_id: 't1',
          kind: 'planning',
          status: 'completed',
          plan: makePlan({
            plan_id: PLAN_ID,
            turn_id: 't1',
            title: 'Capped site plan',
            status: 'pending',
          }),
          progress: makeProgress({
            stage: 'wrapping_up',
            title: 'Plan ready',
            status: 'done',
            source: 'model',
          }),
        }),
      ],
    });

    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, {
      route: '/',
      auth: 'boot',
    });

    const sidebar = await screen.findByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(within(sidebar).getByText('5M / 5M tokens')).toBeVisible();
    expect(within(sidebar).getByText(/Token limit reached/i)).toBeVisible();

    await user.click(
      await screen.findByRole('button', { name: /^Capped plan app/i }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = latestSocket();
    await connectSocket(socket, session);
    expect(await screen.findByText('Connected')).toBeInTheDocument();

    // 1. Plan approve returns 409 user_token_limit_reached -> inline alert, stays authenticated!
    const chat = screen.getByRole('region', { name: 'Session chat' });
    const planCard = await within(chat).findByRole('region', {
      name: 'Plan: Capped site plan',
    });
    await user.click(
      within(planCard).getByRole('button', { name: 'Start implementation' }),
    );

    const alert = await screen.findByRole('alert');
    expect(
      within(alert).getByText(USER_TOKEN_LIMIT_REACHED_MESSAGE),
    ).toBeVisible();
    await waitFor(() =>
      expect(
        within(planCard).getByRole('button', { name: 'Start implementation' }),
      ).toBeEnabled(),
    );
    expect(view.router.state.location.pathname).toBe('/');
    expect(within(sidebar).getByText('capped-user')).toBeVisible();

    // 2. WS user_message rejected with error frame user_token_limit_reached
    const textbox = screen.getByRole('textbox', { name: 'Message' });
    expect(textbox).toBeEnabled();
    await user.type(textbox, 'Try another revision');
    await user.keyboard('{Enter}');
    await emitFrame(socket, {
      type: 'error',
      code: 'user_token_limit_reached',
      message: USER_TOKEN_LIMIT_REACHED_MESSAGE,
    });
    const wsAlert = await screen.findByRole('alert');
    expect(
      within(wsAlert).getByText(USER_TOKEN_LIMIT_REACHED_MESSAGE),
    ).toBeVisible();
    await waitFor(() => expect(textbox).toBeEnabled());
    expect(view.router.state.location.pathname).toBe('/');
    expect(MockWebSocket.instances).toHaveLength(1);

    view.unmount();
  });
});
