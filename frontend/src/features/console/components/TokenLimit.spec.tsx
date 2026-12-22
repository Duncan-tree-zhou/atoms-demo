import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { consoleApi } from '@/features/console/api';
import { SESSION_TOKEN_LIMIT_REACHED_MESSAGE } from '@/features/console/errors';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  connectSocket,
  dataUrl,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeMessage,
  makePlan,
  makeProgress,
  makeProviderUsage,
  makeSession,
  makeTurnRecord,
  PLAN_ID,
  publishUrl,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';

const CAP_MESSAGE = SESSION_TOKEN_LIMIT_REACHED_MESSAGE;
const CAP_TOKENS = 100_000_000;

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

function capUsage(totalTokens = CAP_TOKENS) {
  return {
    total_tokens: totalTokens,
    input_tokens: totalTokens,
    output_tokens: 0,
    cached_input_tokens: 0,
    request_count: 1,
    last_used_at: '2026-12-20T08:00:00Z',
    by_provider: [
      makeProviderUsage({
        provider: 'deepseek',
        input_tokens: totalTokens,
        output_tokens: 0,
        cached_input_tokens: 0,
        total_tokens: totalTokens,
        request_count: 1,
        last_used_at: '2026-12-20T08:00:00Z',
      }),
    ],
  };
}

function pendingPlan() {
  return makePlan({
    plan_id: PLAN_ID,
    turn_id: 't1',
    title: 'Cap plan',
    summary: 'A responsive landing page with hero, menu and hours.',
    status: 'pending',
  });
}

function planningTurn() {
  return makeTurnRecord({
    turn_id: 't1',
    kind: 'planning',
    status: 'completed',
    plan: pendingPlan(),
    progress: makeProgress({
      stage: 'wrapping_up',
      title: 'Plan ready',
      status: 'done',
      source: 'model',
      updated_at: '2026-12-19T04:00:08Z',
    }),
    activity: [],
    truncated: false,
    created_at: '2026-12-19T04:00:00Z',
    updated_at: '2026-12-19T04:00:08Z',
  });
}

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: ReturnType<typeof makeSession>,
) {
  await user.click(
    await screen.findByRole('button', {
      name: new RegExp(`^${session.title}`, 'i'),
    }),
  );
  await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
  const socket = latestSocket();
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return socket;
}

const emptyData = () =>
  HttpResponse.json({
    collections: [],
    records: [],
    total_records: 0,
    truncated: false,
  });

describe('Console session token cap handling', () => {
  test('Should return HTTP 409 session_token_limit_reached from MSW for plan approve at/above the cap without changing state', async () => {
    const capped = makeSession({
      title: 'HTTP cap app',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    seedMockSession({
      session: capped,
      messages: [
        makeMessage(
          'u1',
          'user',
          'Build a tea shop',
          '2026-12-19T04:00:00Z',
          't1',
        ),
      ],
      turns: [planningTurn()],
      usage: capUsage(),
    });

    await expect(
      consoleApi.approvePlan(capped.id, PLAN_ID),
    ).rejects.toMatchObject({
      name: 'ConsoleApiError',
      code: 'session_token_limit_reached',
      status: 409,
      message: CAP_MESSAGE,
      serverMessage: CAP_MESSAGE,
    });

    const unchangedSession = await consoleApi.getSession(capped.id);
    expect(unchangedSession.status).toBe('awaiting_plan');
    const unchangedTurns = await consoleApi.getTurns(capped.id);
    expect(unchangedTurns).toHaveLength(1);
    expect(unchangedTurns[0]?.plan?.status).toBe('pending');
    expect(unchangedSession.last_error).toBeNull();

    const overCap = makeSession({
      id: '55555555-5555-4555-8555-555555555555',
      title: 'Over cap app',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    seedMockSession({
      session: overCap,
      messages: [
        makeMessage(
          'u1',
          'user',
          'Build a tea shop',
          '2026-12-19T04:00:00Z',
          't1',
        ),
      ],
      turns: [planningTurn()],
      usage: capUsage(CAP_TOKENS + 1),
    });
    await expect(
      consoleApi.approvePlan(overCap.id, PLAN_ID),
    ).rejects.toMatchObject({
      code: 'session_token_limit_reached',
      status: 409,
      message: CAP_MESSAGE,
    });
    expect((await consoleApi.getSession(overCap.id)).status).toBe(
      'awaiting_plan',
    );

    const underCap = makeSession({
      id: '66666666-6666-4666-8666-666666666666',
      title: 'Under cap app',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    seedMockSession({
      session: underCap,
      messages: [
        makeMessage(
          'u1',
          'user',
          'Build a tea shop',
          '2026-12-19T04:00:00Z',
          't1',
        ),
      ],
      turns: [planningTurn()],
      usage: capUsage(CAP_TOKENS - 1),
    });
    await expect(
      consoleApi.approvePlan(underCap.id, PLAN_ID),
    ).resolves.toMatchObject({ status: 'generating' });
    expect((await consoleApi.getSession(underCap.id)).status).toBe(
      'generating',
    );
  });

  test('Should display a WS session_token_limit_reached error in role=alert, clear pending send and keep the session usable', async () => {
    const session = makeSession({ title: 'Cap send app' });
    seedMockSession({ session, messages: [], turns: [] });
    let dataCalls = 0;
    let publishCalls = 0;
    worker.use(
      http.get(dataUrl(session.id), () => {
        dataCalls += 1;
        return emptyData();
      }),
      http.post(publishUrl(session.id), () => {
        publishCalls += 1;
        return HttpResponse.json(
          {
            ...session,
            status: 'publishing',
            updated_at: '2026-12-20T09:05:00Z',
          },
          { status: 202 },
        );
      }),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    const chat = screen.getByRole('region', { name: 'Session chat' });
    const textbox = screen.getByRole('textbox', { name: 'Message' });

    await user.type(textbox, 'One more message');
    await user.keyboard('{Enter}');
    expect(socket.parseSent()).toContainEqual({
      type: 'user_message',
      text: 'One more message',
    });
    expect(
      await screen.findByText('Sending your message…'),
    ).toBeInTheDocument();
    expect(textbox).toBeDisabled();

    await emitFrame(socket, {
      type: 'error',
      code: 'session_token_limit_reached',
      message: CAP_MESSAGE,
    });
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText(CAP_MESSAGE)).toBeVisible();
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(screen.queryByText('Sending your message…')).not.toBeInTheDocument();
    expect(textbox).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();

    // Not stuck: a second send is accepted by the composer/WS path and the
    // error clears cleanly.
    await user.type(textbox, 'Try again');
    await user.keyboard('{Enter}');
    expect(socket.parseSent()).toContainEqual({
      type: 'user_message',
      text: 'Try again',
    });
    await emitFrame(socket, {
      type: 'error',
      code: 'session_token_limit_reached',
      message: CAP_MESSAGE,
    });
    const secondAlert = await screen.findByRole('alert');
    expect(within(secondAlert).getByText(CAP_MESSAGE)).toBeVisible();
    expect(textbox).toBeEnabled();

    // Session remains usable for read (Data), delete, publish and new session.
    await user.click(screen.getByRole('tab', { name: 'Data' }));
    await waitFor(() => expect(dataCalls).toBe(1));
    expect(await screen.findByText('No data yet')).toBeInTheDocument();
    expect(screen.queryByText('Could not load data')).not.toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Chat' }));

    await user.click(
      within(chat).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const deleteDialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    await user.click(
      within(deleteDialog).getByRole('button', {
        name: 'Close delete dialog',
      }),
    );

    await user.click(screen.getByRole('button', { name: 'Publish' }));
    await waitFor(() => expect(publishCalls).toBe(1));
    expect(
      await screen.findByText('Publishing — building and uploading your site.'),
    ).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'New session' }));
    await waitFor(
      () => {
        expect(
          screen.getByRole('heading', { level: 1, name: 'New session' }),
        ).toBeVisible();
        expect(
          screen.getByRole('textbox', { name: 'Message' }),
        ).toBeInTheDocument();
      },
      { timeout: 3000 },
    );
  });

  test('Should surface plan approve 409 session_token_limit_reached, clear pending approval and keep the session usable and new-session startable', async () => {
    const session = makeSession({
      title: 'Cap plan app',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    seedMockSession({
      session,
      messages: [
        makeMessage(
          'u1',
          'user',
          'Build a tea shop',
          '2026-12-19T04:00:00Z',
          't1',
        ),
      ],
      turns: [planningTurn()],
      usage: capUsage(),
    });
    let dataCalls = 0;
    worker.use(
      http.get(dataUrl(session.id), () => {
        dataCalls += 1;
        return emptyData();
      }),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    await openSession(user, session);

    const chat = await screen.findByRole('region', { name: 'Session chat' });
    const planCard = await within(chat).findByRole('region', {
      name: 'Plan: Cap plan',
    });
    await user.click(
      within(planCard).getByRole('button', { name: 'Start implementation' }),
    );

    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText(CAP_MESSAGE)).toBeVisible();
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    await waitFor(() =>
      expect(
        within(planCard).getByRole('button', { name: 'Start implementation' }),
      ).toBeEnabled(),
    );
    expect(
      within(planCard).queryByText('Starting implementation…'),
    ).not.toBeInTheDocument();
    expect(within(planCard).getByText('Pending')).toBeInTheDocument();
    const textbox = screen.getByRole('textbox', { name: 'Message' });
    expect(textbox).toBeEnabled();
    expect(
      within(chat).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    ).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Publish' })).toBeDisabled();

    await user.click(screen.getByRole('tab', { name: 'Data' }));
    await waitFor(() => expect(dataCalls).toBe(1));
    expect(await screen.findByText('No data yet')).toBeInTheDocument();
    expect(screen.queryByText('Could not load data')).not.toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Chat' }));

    await user.click(screen.getByRole('button', { name: 'New session' }));
    await waitFor(
      () => {
        expect(
          screen.getByRole('heading', { level: 1, name: 'New session' }),
        ).toBeVisible();
        expect(
          screen.getByRole('textbox', { name: 'Message' }),
        ).toBeInTheDocument();
      },
      { timeout: 3000 },
    );
    expect(
      within(
        screen.getByRole('complementary', { name: 'Session sidebar' }),
      ).getByText('Cap plan app'),
    ).toBeInTheDocument();
  });

  test('Should handle turn_finished session_token_limit_reached with last_error through the existing failure UI and keep publish/new session usable', async () => {
    const session = makeSession({ title: 'Cap turn app' });
    seedMockSession({ session, messages: [], turns: [] });
    let publishCalls = 0;
    worker.use(
      http.post(publishUrl(session.id), () => {
        publishCalls += 1;
        return HttpResponse.json(
          {
            ...session,
            status: 'publishing',
            updated_at: '2026-12-20T09:06:00Z',
          },
          { status: 202 },
        );
      }),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    const chat = screen.getByRole('region', { name: 'Session chat' });
    const textbox = screen.getByRole('textbox', { name: 'Message' });

    await user.type(textbox, 'Build a site');
    await user.keyboard('{Enter}');
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage(
        'u1',
        'user',
        'Build a site',
        '2026-12-20T09:05:00Z',
        't1',
      ),
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: session.id,
      status: 'generating',
    });
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'error',
      error: { code: 'session_token_limit_reached', message: CAP_MESSAGE },
    });
    await emitFrame(socket, {
      type: 'session',
      session: {
        ...session,
        status: 'failed',
        last_error: CAP_MESSAGE,
        updated_at: '2026-12-20T09:05:10Z',
      },
    });

    expect(await screen.findByText('Last action failed')).toBeInTheDocument();
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText(CAP_MESSAGE)).toBeVisible();
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(within(chat).getByText('Failed')).toBeInTheDocument();
    expect(textbox).toBeEnabled();
    const publish = screen.getByRole('button', { name: 'Publish' });
    expect(publish).toBeEnabled();
    expect(
      within(chat).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    ).toBeEnabled();

    await user.click(publish);
    await waitFor(() => expect(publishCalls).toBe(1));
    expect(
      await screen.findByText('Publishing — building and uploading your site.'),
    ).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'New session' }));
    await waitFor(
      () => {
        expect(
          screen.getByRole('heading', { level: 1, name: 'New session' }),
        ).toBeVisible();
        expect(
          screen.getByRole('textbox', { name: 'Message' }),
        ).toBeInTheDocument();
      },
      { timeout: 3000 },
    );
  });
});
