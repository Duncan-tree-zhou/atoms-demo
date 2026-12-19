import { act, cleanup, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import type {
  Message,
  Plan,
  Session,
  TurnRecord,
} from '@/features/console/types';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  approvePlanUrl,
  closeSocketFromServer,
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeActivitySnapshotFrame,
  makeDeleteProgressFrame,
  makeMessage,
  makePersistedThinking,
  makePersistedToolCall,
  makePersistedToolResult,
  makePlan,
  makePlanFrame,
  makeProgress,
  makeProgressFrame,
  makeSession,
  makeTurnRecord,
  messagesUrl,
  OTHER_SESSION_ID,
  PLAN_ID,
  SESSION_ID,
  sessionsUrl,
  sessionUrl,
  turnsUrl,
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

beforeEach(() => {
  installMockWebSocket();
});

const BASE_TIME = '2026-12-19T04:00:00Z';

function turnMessage(
  id: string,
  role: 'user' | 'assistant',
  content: string,
  turnId: string,
  createdAt = BASE_TIME,
): Message {
  return makeMessage(id, role, content, createdAt, turnId);
}

function doneProgress(title: string, updatedAt = '2026-12-19T04:00:08Z') {
  return {
    ...makeProgress({
      stage: 'wrapping_up',
      title,
      status: 'done',
      source: 'model',
      updated_at: updatedAt,
    }),
  };
}

function runningProgress(title: string, updatedAt = '2026-12-19T04:00:02Z') {
  return {
    ...makeProgress({
      stage: 'analyzing',
      title,
      status: 'running',
      source: 'derived',
      updated_at: updatedAt,
    }),
  };
}

const pendingPlan = (overrides: Partial<Plan> = {}) =>
  makePlan({
    plan_id: PLAN_ID,
    turn_id: 't1',
    title: 'Cozy tea shop layout',
    summary: 'A responsive landing page with hero, menu and hours.',
    status: 'pending',
    ...overrides,
  });

function planningTurn(overrides: Partial<TurnRecord> = {}): TurnRecord {
  return makeTurnRecord({
    turn_id: 't1',
    kind: 'planning',
    status: 'completed',
    plan: pendingPlan(),
    progress: doneProgress('Plan ready'),
    activity: [],
    truncated: false,
    created_at: BASE_TIME,
    updated_at: '2026-12-19T04:00:08Z',
    ...overrides,
  });
}

function executionTurn(overrides: Partial<TurnRecord> = {}): TurnRecord {
  return makeTurnRecord({
    turn_id: 't2',
    kind: 'execution',
    status: 'completed',
    plan: null,
    progress: doneProgress('Site built', '2026-12-19T04:02:00Z'),
    activity: [],
    truncated: false,
    created_at: '2026-12-19T04:01:00Z',
    updated_at: '2026-12-19T04:02:00Z',
    ...overrides,
  });
}

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: Session,
  readySession: Session = session,
  expectedSocketCount = 1,
) {
  await user.click(
    await screen.findByRole('button', {
      name: new RegExp(`^${session.title}`, 'i'),
    }),
  );
  await waitFor(
    () => expect(MockWebSocket.instances).toHaveLength(expectedSocketCount),
    { timeout: 1500 },
  );
  const socket = latestSocket();
  await connectSocket(socket, readySession);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return socket;
}

async function enableTechnicalDetails(
  user: ReturnType<typeof userEvent.setup>,
) {
  const toggle = screen.getByRole('switch', { name: /Technical details/i });
  if (toggle.getAttribute('aria-checked') !== 'true') {
    await user.click(toggle);
  }
  expect(toggle).toHaveAttribute('aria-checked', 'true');
}

function expectFollowing(node: Node, reference: Node) {
  expect(
    reference.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
}

function getChat() {
  return screen.getByRole('region', { name: 'Session chat' });
}

describe('Plan-first console flow', () => {
  test('Should show planning turn layout order, awaiting_plan badge/publish explanation and pending plan actions', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Plan flow',
      status: 'idle',
      updated_at: '2026-12-19T04:00:00Z',
    });
    seedMockSession({ session, messages: [], turns: [] });
    renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    const chat = getChat();

    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      turn_kind: 'planning',
      message: turnMessage('u1', 'user', 'Build a tea shop site', 't1'),
    });
    await emitFrame(socket, {
      type: 'session',
      session: {
        ...session,
        status: 'generating',
        updated_at: '2026-12-19T04:00:01Z',
      },
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: session.id,
      status: 'generating',
    });
    await emitFrame(
      socket,
      makeProgressFrame({
        session_id: session.id,
        turn_id: 't1',
        seq: 1,
        progress: {
          stage: 'analyzing',
          title: 'Reading requirements',
          status: 'running',
        },
      }),
    );
    await emitFrame(
      socket,
      makePlanFrame({
        session_id: session.id,
        turn_id: 't1',
        plan: pendingPlan(),
      }),
    );
    await emitFrame(socket, {
      type: 'assistant_message',
      turn_id: 't1',
      message: turnMessage(
        'a1',
        'assistant',
        'Here is my proposed plan.',
        't1',
        '2026-12-19T04:00:05Z',
      ),
    });
    await emitFrame(
      socket,
      makeProgressFrame({
        session_id: session.id,
        turn_id: 't1',
        seq: 2,
        progress: doneProgress('Plan ready'),
      }),
    );
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      turn_kind: 'planning',
      finish_reason: 'completed',
    });
    const awaitingSession = {
      ...session,
      status: 'awaiting_plan' as const,
      updated_at: '2026-12-19T04:00:10Z',
    };
    await emitFrame(socket, { type: 'session', session: awaitingSession });
    await emitFrame(socket, {
      type: 'status',
      session_id: session.id,
      status: 'awaiting_plan',
    });

    // Header and sidebar badges show the plan-ready state.
    expect(
      within(chat).getAllByText('Plan ready').length,
    ).toBeGreaterThanOrEqual(1);
    const nav = screen.getByRole('navigation', { name: 'Sessions' });
    expect(within(nav).getByText('Plan ready')).toBeInTheDocument();

    // Per-turn layout order: user message -> progress -> plan -> answer.
    const userMessage = within(chat).getByRole('article', {
      name: 'Your message',
    });
    const progressCard = within(chat).getByRole('region', {
      name: 'Progress: Plan ready',
    });
    const planCard = within(chat).getByRole('region', {
      name: 'Plan: Cozy tea shop layout',
    });
    const answer = within(chat).getByRole('article', {
      name: 'Aether message',
    });
    expectFollowing(progressCard, userMessage);
    expectFollowing(planCard, progressCard);
    expectFollowing(answer, planCard);
    expect(within(progressCard).queryByRole('timer')).not.toBeInTheDocument();

    const planSteps = within(planCard).getByRole('list', {
      name: 'Plan steps',
    });
    expect(within(planSteps).getAllByRole('listitem')).toHaveLength(3);
    expect(within(planCard).getByText('Pending')).toBeInTheDocument();
    expect(
      within(planCard).getByRole('button', { name: 'Start implementation' }),
    ).toBeEnabled();
    expect(
      within(planCard).getByRole('button', { name: 'Modify plan' }),
    ).toBeEnabled();

    // Composer and delete remain enabled; publish is disabled with explanation.
    const textbox = screen.getByRole('textbox', { name: 'Message' });
    expect(textbox).toBeEnabled();
    const publishButton = within(chat).getByRole('button', { name: 'Publish' });
    expect(publishButton).toBeDisabled();
    expect(publishButton).toHaveAttribute(
      'title',
      'Approve the plan first before publishing.',
    );
    expect(
      within(chat).getByText(/Approve the plan first before publishing\./),
    ).toBeInTheDocument();
    const deleteButton = within(chat).getByRole('button', {
      name: 'Delete session Plan flow',
    });
    expect(deleteButton).toBeEnabled();

    // No standalone ellipsis/typing bubble exists anywhere.
    expect(
      screen.queryByLabelText('Aether is working'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('…')).not.toBeInTheDocument();
  });

  test('Should focus composer with a hint, then handle a revision superseding the old plan and rendering a new one', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Revision flow',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    const turns = [
      planningTurn({
        activity: [makePersistedThinking(1, 'Initial planning')],
      }),
    ];
    const messages = [
      turnMessage('u1', 'user', 'Build a tea shop site', 't1'),
      turnMessage('a1', 'assistant', 'Here is my plan.', 't1'),
    ];
    seedMockSession({ session, messages, turns });
    renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    const chat = getChat();

    const oldPlanCard = await within(chat).findByRole('region', {
      name: 'Plan: Cozy tea shop layout',
    });
    expect(within(oldPlanCard).getByText('Pending')).toBeInTheDocument();
    const textbox = screen.getByRole('textbox', { name: 'Message' });
    expect(textbox).toHaveAttribute(
      'placeholder',
      'Describe the site you want to build…',
    );

    await user.click(
      within(oldPlanCard).getByRole('button', { name: 'Modify plan' }),
    );
    expect(document.activeElement).toBe(textbox);
    expect(textbox).toHaveAttribute(
      'placeholder',
      'Describe changes to the plan…',
    );
    expect(
      within(chat).getByText('Describe changes to the plan…'),
    ).toBeInTheDocument();

    await user.type(textbox, 'Make it simpler and brighter');
    await user.keyboard('{Enter}');
    expect(socket.parseSent()).toContainEqual({
      type: 'user_message',
      text: 'Make it simpler and brighter',
    });

    // Server broadcasts the superseded plan frame before the new turn frames.
    await emitFrame(
      socket,
      makePlanFrame({
        session_id: session.id,
        turn_id: 't1',
        plan: {
          plan_id: PLAN_ID,
          status: 'superseded',
          decided_at: '2026-12-19T04:11:00Z',
        },
      }),
    );
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't2',
      turn_kind: 'planning',
      message: turnMessage(
        'u2',
        'user',
        'Make it simpler and brighter',
        't2',
        '2026-12-19T04:11:00Z',
      ),
    });
    const generatingSession = {
      ...session,
      status: 'generating' as const,
      title: 'Make it simpler and brighter',
      updated_at: '2026-12-19T04:11:01Z',
    };
    await emitFrame(socket, {
      type: 'session',
      session: generatingSession,
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: session.id,
      status: 'generating',
    });

    await waitFor(() =>
      expect(textbox).toHaveAttribute(
        'placeholder',
        'Describe the site you want to build…',
      ),
    );
    expect(within(oldPlanCard).getByText('Superseded')).toBeInTheDocument();
    expect(
      within(oldPlanCard).queryByRole('button', {
        name: 'Start implementation',
      }),
    ).not.toBeInTheDocument();
    expect(
      within(oldPlanCard).queryByRole('button', { name: 'Modify plan' }),
    ).not.toBeInTheDocument();
    const userArticles = within(chat).getAllByRole('article', {
      name: 'Your message',
    });
    expect(userArticles).toHaveLength(2);
    expect(userArticles[1]).toMatchTextContent(/Make it simpler and brighter/);

    // New pending plan while the planning turn is still generating has no
    // active approve buttons.
    const newPlan = makePlan({
      plan_id: '6c2d9a2e-6f14-4c3b-9d1a-2b7e8f0a1c24',
      turn_id: 't2',
      title: 'Simpler tea shop layout',
      summary: 'A shorter page with a bright hero and menu.',
      status: 'pending',
    });
    await emitFrame(
      socket,
      makePlanFrame({
        session_id: session.id,
        turn_id: 't2',
        plan: newPlan,
      }),
    );
    const newPlanCard = await within(chat).findByRole('region', {
      name: 'Plan: Simpler tea shop layout',
    });
    expect(within(newPlanCard).getByText('Pending')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Start implementation' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Modify plan' }),
    ).not.toBeInTheDocument();
    expect(
      within(newPlanCard).getByText(
        'This plan is not awaiting approval right now.',
      ),
    ).toBeInTheDocument();

    await emitFrame(
      socket,
      makeProgressFrame({
        session_id: session.id,
        turn_id: 't2',
        seq: 1,
        progress: doneProgress('Revised plan ready'),
      }),
    );
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't2',
      turn_kind: 'planning',
      finish_reason: 'completed',
    });
    const awaitingAgain = {
      ...generatingSession,
      status: 'awaiting_plan' as const,
      updated_at: '2026-12-19T04:12:00Z',
    };
    await emitFrame(socket, {
      type: 'session',
      session: awaitingAgain,
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: session.id,
      status: 'awaiting_plan',
    });

    expect(
      await within(newPlanCard).findByRole('button', {
        name: 'Start implementation',
      }),
    ).toBeEnabled();
    expect(
      within(newPlanCard).getByRole('button', { name: 'Modify plan' }),
    ).toBeEnabled();
    // The old superseded plan stays historical without active buttons.
    expect(within(oldPlanCard).getByText('Superseded')).toBeInTheDocument();
    expect(
      within(oldPlanCard).queryByRole('button', { name: 'Modify plan' }),
    ).not.toBeInTheDocument();
  });

  test('Should approve a pending plan with pending state, approved frame, approval message and execution turn', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Approve flow',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    const initialMessages = [
      turnMessage('u1', 'user', 'Build a tea shop site', 't1'),
      turnMessage('a1', 'assistant', 'Here is my plan.', 't1'),
    ];
    const initialTurns = [planningTurn({ plan: pendingPlan() })];
    let currentSession = session;
    let currentMessages = initialMessages;
    let currentTurns = initialTurns;
    let releaseApprove: (() => void) | undefined;
    let approveStarted = false;
    let requestUrl = '';
    let requestMethod = '';
    let requestBody: string | null = null;

    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [currentSession] }),
      ),
      http.get(sessionUrl(session.id), () => HttpResponse.json(currentSession)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({ messages: currentMessages }),
      ),
      http.get(turnsUrl(session.id), () =>
        HttpResponse.json({ turns: currentTurns }),
      ),
      http.post(approvePlanUrl(PLAN_ID, session.id), async ({ request }) => {
        approveStarted = true;
        requestUrl = request.url;
        requestMethod = request.method;
        requestBody = await request.text();
        await new Promise<void>((resolve) => {
          releaseApprove = resolve;
        });
        const approvedAt = '2026-12-19T04:12:00Z';
        const approvedPlan: Plan = {
          ...pendingPlan(),
          status: 'approved',
          decided_at: approvedAt,
        };
        const approvalMessage = turnMessage(
          'u2',
          'user',
          'Approve plan: Cozy tea shop layout',
          't2',
          approvedAt,
        );
        currentTurns = [
          planningTurn({ plan: approvedPlan }),
          executionTurn({
            status: 'running',
            progress: runningProgress('Working on your request'),
            created_at: approvedAt,
            updated_at: approvedAt,
          }),
        ];
        currentMessages = [...initialMessages, approvalMessage];
        currentSession = {
          ...session,
          status: 'generating',
          updated_at: approvedAt,
        };
        return HttpResponse.json(currentSession, { status: 202 });
      }),
    );

    renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    const chat = getChat();
    const planCard = await within(chat).findByRole('region', {
      name: 'Plan: Cozy tea shop layout',
    });
    await user.click(
      within(planCard).getByRole('button', { name: 'Start implementation' }),
    );

    await waitFor(() => expect(approveStarted).toBe(true));
    expect(
      within(planCard).getByRole('button', { name: 'Start implementation' }),
    ).toBeDisabled();
    expect(
      within(planCard).getByRole('button', { name: 'Modify plan' }),
    ).toBeDisabled();
    expect(
      within(planCard).getByText('Starting implementation…'),
    ).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();

    await act(async () => {
      releaseApprove?.();
    });

    await waitFor(() =>
      expect(requestUrl).toContain(
        `/api/sessions/${session.id}/plans/${PLAN_ID}/approve`,
      ),
    );
    expect(requestMethod).toBe('POST');
    expect(requestBody).toBe('');

    // The 202 + refreshed history update the card, approval message and
    // execution turn even before the remaining live frames arrive.
    await waitFor(() =>
      expect(within(planCard).getByText('Approved')).toBeInTheDocument(),
    );
    expect(
      within(planCard).queryByRole('button', {
        name: 'Start implementation',
      }),
    ).not.toBeInTheDocument();
    expect(
      await within(chat).findByText('Approve plan: Cozy tea shop layout'),
    ).toBeInTheDocument();
    expect(
      within(chat).getByRole('region', {
        name: 'Progress: Working on your request',
      }),
    ).toBeInTheDocument();

    // Live execution frames arrive in contract order.
    const approvedPlan = {
      ...pendingPlan(),
      status: 'approved' as const,
      decided_at: '2026-12-19T04:12:00Z',
    };
    await emitFrame(
      socket,
      makePlanFrame({
        session_id: session.id,
        turn_id: 't1',
        plan: approvedPlan,
      }),
    );
    const approvalMessage = turnMessage(
      'u2',
      'user',
      'Approve plan: Cozy tea shop layout',
      't2',
      '2026-12-19T04:12:00Z',
    );
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't2',
      turn_kind: 'execution',
      message: approvalMessage,
    });
    const generating = {
      ...session,
      status: 'generating' as const,
      updated_at: '2026-12-19T04:12:01Z',
    };
    await emitFrame(socket, { type: 'session', session: generating });
    await emitFrame(socket, {
      type: 'status',
      session_id: session.id,
      status: 'generating',
    });
    await emitFrame(
      socket,
      makeProgressFrame({
        session_id: session.id,
        turn_id: 't2',
        seq: 2,
        progress: {
          stage: 'building',
          title: 'Building the site',
          status: 'running',
          source: 'model',
        },
      }),
    );
    await emitFrame(socket, {
      type: 'assistant_message',
      turn_id: 't2',
      message: turnMessage(
        'a2',
        'assistant',
        'Your tea shop site is ready.',
        't2',
        '2026-12-19T04:13:00Z',
      ),
    });
    await emitFrame(
      socket,
      makeProgressFrame({
        session_id: session.id,
        turn_id: 't2',
        seq: 3,
        progress: doneProgress('Site built', '2026-12-19T04:13:00Z'),
      }),
    );
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't2',
      turn_kind: 'execution',
      finish_reason: 'completed',
    });
    const idle = {
      ...session,
      status: 'idle' as const,
      updated_at: '2026-12-19T04:13:05Z',
    };
    await emitFrame(socket, { type: 'session', session: idle });
    await emitFrame(socket, {
      type: 'status',
      session_id: session.id,
      status: 'idle',
    });

    await waitFor(() =>
      expect(
        within(chat).getByText('Your tea shop site is ready.'),
      ).toBeInTheDocument(),
    );
    // Approval message appears exactly once (merged from refresh + echo).
    expect(
      within(chat).getAllByText('Approve plan: Cozy tea shop layout'),
    ).toHaveLength(1);
    expect(
      within(chat).getByRole('region', { name: 'Progress: Site built' }),
    ).toBeInTheDocument();
    expect(within(chat).queryAllByRole('timer')).toHaveLength(0);
    expect(within(chat).getByText('Idle')).toBeInTheDocument();
    expect(within(chat).getByRole('button', { name: 'Publish' })).toBeEnabled();

    // Turn layout order: planning group (user -> progress -> plan -> answer)
    // followed by execution group (approval user message -> progress -> answer).
    const articles = within(chat).getAllByRole('article');
    expect(articles).toHaveLength(4);
    expect(articles[0]).toMatchTextContent(/Build a tea shop site/);
    expect(articles[1]).toMatchTextContent(/Here is my plan\./);
    expect(articles[2]).toMatchTextContent(
      /Approve plan: Cozy tea shop layout/,
    );
    expect(articles[3]).toMatchTextContent(/Your tea shop site is ready\./);
    const planningProgress = within(chat).getByRole('region', {
      name: 'Progress: Plan ready',
    });
    const approvedCard = within(chat).getByRole('region', {
      name: 'Plan: Cozy tea shop layout',
    });
    const executionProgress = within(chat).getByRole('region', {
      name: 'Progress: Site built',
    });
    expectFollowing(planningProgress, articles[0] as Node);
    expectFollowing(approvedCard, planningProgress);
    expectFollowing(articles[1] as Node, approvedCard);
    expectFollowing(articles[2] as Node, articles[1] as Node);
    expectFollowing(executionProgress, articles[2] as Node);
    expectFollowing(articles[3] as Node, executionProgress);
  });

  test('Should surface approve conflicts and refresh session/turns state so stale buttons are not left enabled', async () => {
    const user = userEvent.setup();
    const cases = [
      {
        code: 'plan_not_pending',
        status: 409,
        refreshedStatus: 'idle' as const,
        refreshedPlanStatus: 'superseded' as const,
        message: /no longer awaiting approval/i,
        composerEnabled: true,
        publish: 'enabled',
      },
      {
        code: 'turn_in_progress',
        status: 409,
        refreshedStatus: 'generating' as const,
        refreshedPlanStatus: 'pending' as const,
        message: /turn is already in progress/i,
        composerEnabled: false,
        publish: 'hidden',
      },
      {
        code: 'publish_in_progress',
        status: 409,
        refreshedStatus: 'publishing' as const,
        refreshedPlanStatus: 'pending' as const,
        message: /already publishing/i,
        composerEnabled: false,
        publish: 'hidden',
      },
      {
        code: 'session_deleting',
        status: 409,
        refreshedStatus: 'deleting' as const,
        refreshedPlanStatus: 'superseded' as const,
        message: /in deletion/i,
        composerEnabled: false,
        publish: 'hidden',
      },
      {
        code: 'plan_not_found',
        status: 404,
        refreshedStatus: 'idle' as const,
        refreshedPlanStatus: 'superseded' as const,
        message: /could not be found/i,
        composerEnabled: true,
        publish: 'enabled',
      },
    ];

    for (const scenario of cases) {
      cleanup();
      installMockWebSocket();
      worker.resetHandlers();
      const session = makeSession({
        title: `Conflict ${scenario.code}`,
        status: 'awaiting_plan',
        updated_at: '2026-12-19T04:10:00Z',
      });
      const initialMessages = [
        turnMessage('u1', 'user', 'Build a tea shop site', 't1'),
      ];
      const initialTurns = [planningTurn({ plan: pendingPlan() })];
      const refreshedPlan =
        scenario.refreshedPlanStatus === 'superseded'
          ? {
              ...pendingPlan(),
              status: 'superseded' as const,
              decided_at: '2026-12-19T04:11:00Z',
            }
          : pendingPlan();
      const refreshedTurns = [planningTurn({ plan: refreshedPlan })];
      const refreshedSession = {
        ...session,
        status: scenario.refreshedStatus,
        updated_at: '2026-12-19T04:11:00Z',
      };
      let refreshed = false;
      let sessionFetches = 0;
      let turnsFetches = 0;
      worker.use(
        http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
        http.get(sessionUrl(session.id), () => {
          sessionFetches += 1;
          return HttpResponse.json(refreshed ? refreshedSession : session);
        }),
        http.get(messagesUrl(session.id), () =>
          HttpResponse.json({ messages: initialMessages }),
        ),
        http.get(turnsUrl(session.id), () => {
          turnsFetches += 1;
          return HttpResponse.json({
            turns: refreshed ? refreshedTurns : initialTurns,
          });
        }),
        http.post(approvePlanUrl(PLAN_ID, session.id), () => {
          refreshed = true;
          return HttpResponse.json(
            {
              error: {
                code: scenario.code,
                message: `Server detail for ${scenario.code}`,
              },
            },
            { status: scenario.status },
          );
        }),
      );
      renderRoutes(createRoutes, { route: '/' });
      await openSession(user, session);
      const chat = getChat();
      const planCard = await within(chat).findByRole('region', {
        name: 'Plan: Cozy tea shop layout',
      });
      const beforeSession = sessionFetches;
      const beforeTurns = turnsFetches;
      await user.click(
        within(planCard).getByRole('button', { name: 'Start implementation' }),
      );

      expect(await screen.findByText(scenario.message)).toBeInTheDocument();
      await waitFor(() => {
        expect(sessionFetches).toBeGreaterThan(beforeSession);
        expect(turnsFetches).toBeGreaterThan(beforeTurns);
      });
      // Refreshed state updates the card and removes stale approve buttons.
      await waitFor(() => {
        expect(
          screen.queryByRole('button', { name: 'Start implementation' }),
        ).not.toBeInTheDocument();
      });
      expect(
        screen.queryByRole('button', { name: 'Modify plan' }),
      ).not.toBeInTheDocument();
      expect(
        within(planCard).getByText(
          scenario.refreshedPlanStatus === 'superseded'
            ? 'Superseded'
            : 'Pending',
        ),
      ).toBeInTheDocument();
      const textbox = screen.getByRole('textbox', { name: 'Message' });
      if (scenario.composerEnabled) {
        expect(textbox).toBeEnabled();
      } else {
        expect(textbox).toBeDisabled();
      }
      if (scenario.publish === 'enabled') {
        expect(
          within(chat).getByRole('button', { name: 'Publish' }),
        ).toBeEnabled();
      } else {
        expect(
          within(chat).queryByRole('button', { name: 'Publish' }),
        ).not.toBeInTheDocument();
      }
    }
  });

  test('Should refresh and keep the UI consistent after 404 session_not_found, 500 and network approve errors', async () => {
    const user = userEvent.setup();
    // 404 session_not_found turns into an unavailable session.
    cleanup();
    installMockWebSocket();
    worker.resetHandlers();
    {
      const session = makeSession({
        title: 'Gone approve session',
        status: 'awaiting_plan',
        updated_at: '2026-12-19T04:10:00Z',
      });
      let gone = false;
      const turns = [planningTurn({ plan: pendingPlan() })];
      worker.use(
        http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
        http.get(sessionUrl(session.id), () => {
          if (gone) {
            return HttpResponse.json(
              {
                error: {
                  code: 'session_not_found',
                  message: 'Session not found.',
                },
              },
              { status: 404 },
            );
          }
          return HttpResponse.json(session);
        }),
        http.get(messagesUrl(session.id), () =>
          HttpResponse.json({
            messages: [turnMessage('u1', 'user', 'Build site', 't1')],
          }),
        ),
        http.get(turnsUrl(session.id), () => HttpResponse.json({ turns })),
        http.post(approvePlanUrl(PLAN_ID, session.id), () => {
          gone = true;
          return HttpResponse.json(
            {
              error: {
                code: 'session_not_found',
                message: 'Session not found.',
              },
            },
            { status: 404 },
          );
        }),
      );
      renderRoutes(createRoutes, { route: '/' });
      await openSession(user, session);
      const chat = getChat();
      const planCard = await within(chat).findByRole('region', {
        name: 'Plan: Cozy tea shop layout',
      });
      await user.click(
        within(planCard).getByRole('button', { name: 'Start implementation' }),
      );
      // A 404 session_not_found is routed through deletion cleanup: the
      // session leaves the sidebar and the console returns to welcome.
      expect(
        await screen.findByRole('heading', {
          name: 'Build a site with Aether',
        }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole('button', { name: 'Start a new session' }),
      ).toBeInTheDocument();
      expect(
        screen.queryByRole('button', { name: /^Gone approve session/ }),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByRole('button', { name: 'Start implementation' }),
      ).not.toBeInTheDocument();
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 80));
      });
      expect(MockWebSocket.instances).toHaveLength(1);
    }

    // 500 internal error refreshes state (still pending -> retryable buttons).
    cleanup();
    installMockWebSocket();
    worker.resetHandlers();
    {
      const session = makeSession({
        title: 'Server error approve',
        status: 'awaiting_plan',
        updated_at: '2026-12-19T04:10:00Z',
      });
      const turns = [planningTurn({ plan: pendingPlan() })];
      let sessionFetches = 0;
      let turnsFetches = 0;
      worker.use(
        http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
        http.get(sessionUrl(session.id), () => {
          sessionFetches += 1;
          return HttpResponse.json(session);
        }),
        http.get(messagesUrl(session.id), () =>
          HttpResponse.json({
            messages: [turnMessage('u1', 'user', 'Build site', 't1')],
          }),
        ),
        http.get(turnsUrl(session.id), () => {
          turnsFetches += 1;
          return HttpResponse.json({ turns });
        }),
        http.post(approvePlanUrl(PLAN_ID, session.id), () =>
          HttpResponse.json(
            {
              error: {
                code: 'internal_error',
                message: 'Server exploded on approve.',
              },
            },
            { status: 500 },
          ),
        ),
      );
      renderRoutes(createRoutes, { route: '/' });
      await openSession(user, session);
      const chat = getChat();
      const planCard = await within(chat).findByRole('region', {
        name: 'Plan: Cozy tea shop layout',
      });
      const beforeSession = sessionFetches;
      const beforeTurns = turnsFetches;
      await user.click(
        within(planCard).getByRole('button', { name: 'Start implementation' }),
      );
      expect(
        await screen.findByText(/unexpected error\. please try again/i),
      ).toBeInTheDocument();
      await waitFor(() => {
        expect(sessionFetches).toBeGreaterThan(beforeSession);
        expect(turnsFetches).toBeGreaterThan(beforeTurns);
      });
      expect(
        await within(planCard).findByRole('button', {
          name: 'Start implementation',
        }),
      ).toBeEnabled();
    }

    // Network failure shows a clear message and refreshes.
    cleanup();
    installMockWebSocket();
    worker.resetHandlers();
    {
      const session = makeSession({
        title: 'Network approve',
        status: 'awaiting_plan',
        updated_at: '2026-12-19T04:10:00Z',
      });
      const turns = [planningTurn({ plan: pendingPlan() })];
      let turnsFetches = 0;
      worker.use(
        http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
        http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
        http.get(messagesUrl(session.id), () =>
          HttpResponse.json({
            messages: [turnMessage('u1', 'user', 'Build site', 't1')],
          }),
        ),
        http.get(turnsUrl(session.id), () => {
          turnsFetches += 1;
          return HttpResponse.json({ turns });
        }),
        http.post(approvePlanUrl(PLAN_ID, session.id), () =>
          HttpResponse.error(),
        ),
      );
      renderRoutes(createRoutes, { route: '/' });
      await openSession(user, session);
      const chat = getChat();
      const planCard = await within(chat).findByRole('region', {
        name: 'Plan: Cozy tea shop layout',
      });
      const beforeTurns = turnsFetches;
      await user.click(
        within(planCard).getByRole('button', { name: 'Start implementation' }),
      );
      expect(
        await screen.findByText(/could not reach the aether server/i),
      ).toBeInTheDocument();
      await waitFor(() => expect(turnsFetches).toBeGreaterThan(beforeTurns));
      expect(
        await within(planCard).findByRole('button', {
          name: 'Start implementation',
        }),
      ).toBeEnabled();
    }
  });

  test('Should hydrate persisted plan, progress and Technical details on reload without timers or fabricated content', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'History app',
      status: 'idle',
      updated_at: '2026-12-19T04:02:00Z',
    });
    const approvedPlan = pendingPlan({
      status: 'approved',
      decided_at: '2026-12-19T04:01:00Z',
    });
    const messages = [
      turnMessage('u1', 'user', 'Build a tea shop site', 't1'),
      turnMessage('a1', 'assistant', 'Plan shared.', 't1'),
      turnMessage(
        'u2',
        'user',
        'Approve plan: Cozy tea shop layout',
        't2',
        '2026-12-19T04:01:00Z',
      ),
      turnMessage(
        'a2',
        'assistant',
        'Built the tea shop site.',
        't2',
        '2026-12-19T04:02:00Z',
      ),
    ];
    const turns = [
      planningTurn({
        plan: approvedPlan,
        progress: doneProgress('Plan ready'),
        activity: [
          makePersistedThinking(1, 'Planning thought'),
          makePersistedToolCall({
            step: 2,
            call_id: 'c1',
            name: 'read',
            arguments: '{"path":"README.md"}',
          }),
          makePersistedToolResult({
            step: 2,
            call_id: 'c1',
            name: 'read',
            summary: 'Read README',
          }),
          makePersistedToolCall({
            step: 2,
            call_id: 'hidden-rp',
            name: 'report_progress',
            arguments: '{}',
          }),
          makePersistedToolResult({
            step: 2,
            call_id: 'hidden-rp',
            name: 'report_progress',
            summary: '{"ok":true}',
          }),
          makePersistedToolCall({
            step: 3,
            call_id: 'unmatched',
            name: 'write',
            arguments: '{"path":"src/App.tsx"}',
          }),
        ],
        truncated: true,
      }),
      executionTurn({
        activity: [
          makePersistedThinking(1, 'Build thought'),
          makePersistedToolCall({
            step: 2,
            call_id: 'c3',
            name: 'write',
            arguments: '{"path":"src/App.tsx"}',
          }),
          makePersistedToolResult({
            step: 2,
            call_id: 'c3',
            name: 'write',
            summary: 'Wrote src/App.tsx',
          }),
        ],
      }),
    ];
    seedMockSession({ session, messages, turns });
    renderRoutes(createRoutes, { route: '/' });
    await openSession(user, session);
    const chat = getChat();

    const planCard = await within(chat).findByRole('region', {
      name: 'Plan: Cozy tea shop layout',
    });
    expect(within(planCard).getByText('Approved')).toBeInTheDocument();
    expect(
      within(planCard).queryByRole('button', { name: 'Start implementation' }),
    ).not.toBeInTheDocument();
    expect(
      within(planCard).queryByRole('button', { name: 'Modify plan' }),
    ).not.toBeInTheDocument();
    const progressCards = within(chat).getAllByRole('region', {
      name: /^Progress:/,
    });
    expect(progressCards).toHaveLength(2);
    expect(within(chat).queryAllByRole('timer')).toHaveLength(0);
    expect(
      within(chat).getByRole('region', { name: 'Progress: Plan ready' }),
    ).toMatchTextContent(/Done/);
    expect(
      within(chat).getByRole('region', { name: 'Progress: Site built' }),
    ).toMatchTextContent(/Done/);

    await enableTechnicalDetails(user);
    const panels = within(chat).getAllByRole('region', {
      name: 'Technical details',
    });
    expect(panels).toHaveLength(2);
    for (const panel of panels) {
      expect(
        within(panel).getByRole('button', { name: /Technical details/i }),
      ).toHaveAttribute('aria-expanded', 'false');
    }
    const planningPanel =
      panels.find((panel) => panel.textContent?.includes('Planning thought')) ??
      panels[0];
    const executionPanel =
      panels.find((panel) => panel.textContent?.includes('Build thought')) ??
      panels[1];
    if (!planningPanel || !executionPanel) {
      throw new Error('Missing technical details panels');
    }
    await user.click(
      within(planningPanel).getByRole('button', {
        name: /Technical details/i,
      }),
    );
    expect(planningPanel).toMatchTextContent(
      /Activity truncated — some details were omitted\./,
    );
    expect(
      within(planningPanel).getByText('Planning thought'),
    ).toBeInTheDocument();
    expect(within(planningPanel).getByText('read')).toBeInTheDocument();
    expect(within(planningPanel).getByText('write')).toBeInTheDocument();
    expect(planningPanel).toMatchTextContent(/src\/App\.tsx/);
    expect(
      within(planningPanel).getByText('Activity truncated'),
    ).toBeInTheDocument();
    expect(
      within(planningPanel).queryByText('Running'),
    ).not.toBeInTheDocument();
    expect(planningPanel).not.toMatchTextContent(/report_progress/);
    expect(planningPanel).not.toMatchTextContent(/propose_plan/);
    const thinkingButton = within(planningPanel).getByRole('button', {
      name: /Thinking.*step 1/i,
    });
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'false');
    expect(
      within(planningPanel).queryByText('Streaming'),
    ).not.toBeInTheDocument();

    // Layout order per turn.
    const articles = within(chat).getAllByRole('article');
    expect(articles).toHaveLength(4);
    expect(articles[0]).toMatchTextContent(/Build a tea shop site/);
    expect(articles[1]).toMatchTextContent(/Plan shared\./);
    expect(articles[2]).toMatchTextContent(
      /Approve plan: Cozy tea shop layout/,
    );
    expect(articles[3]).toMatchTextContent(/Built the tea shop site\./);
    const planningProgress = within(chat).getByRole('region', {
      name: 'Progress: Plan ready',
    });
    const executionProgress = within(chat).getByRole('region', {
      name: 'Progress: Site built',
    });
    expectFollowing(planningProgress, articles[0] as Node);
    expectFollowing(planCard, planningProgress);
    expectFollowing(planningPanel, planCard);
    expectFollowing(articles[1] as Node, planningPanel);
    expectFollowing(articles[2] as Node, articles[1] as Node);
    expectFollowing(executionProgress, articles[2] as Node);
    expectFollowing(executionPanel, executionProgress);
    expectFollowing(articles[3] as Node, executionPanel);
  });

  test('Should restore a persisted pending plan and enabled buttons on awaiting_plan reload', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Pending reload',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    seedMockSession({
      session,
      messages: [turnMessage('u1', 'user', 'Build a tea shop site', 't1')],
      turns: [
        planningTurn({
          plan: pendingPlan(),
          progress: doneProgress('Plan ready'),
          activity: [makePersistedThinking(1, 'Persisted thought')],
          truncated: false,
        }),
      ],
    });
    renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    const chat = getChat();
    // Server snapshot plan frame after ready updates/confirms the card.
    await emitFrame(
      socket,
      makePlanFrame({
        session_id: session.id,
        turn_id: 't1',
        plan: pendingPlan(),
      }),
    );
    const planCard = await within(chat).findByRole('region', {
      name: 'Plan: Cozy tea shop layout',
    });
    expect(within(planCard).getByText('Pending')).toBeInTheDocument();
    expect(
      within(planCard).getByRole('button', { name: 'Start implementation' }),
    ).toBeEnabled();
    expect(
      within(planCard).getByRole('button', { name: 'Modify plan' }),
    ).toBeEnabled();
    expect(
      within(chat).getAllByText('Plan ready').length,
    ).toBeGreaterThanOrEqual(2);
    const doneCard = within(chat).getByRole('region', {
      name: 'Progress: Plan ready',
    });
    expect(within(doneCard).queryByRole('timer')).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
    const publishButton = within(chat).getByRole('button', { name: 'Publish' });
    expect(publishButton).toBeDisabled();
    expect(
      within(chat).getByText(/Approve the plan first before publishing\./),
    ).toBeInTheDocument();

    await enableTechnicalDetails(user);
    const panel = within(chat).getByRole('region', {
      name: 'Technical details',
    });
    const panelButton = within(panel).getByRole('button', {
      name: /Technical details/i,
    });
    expect(panelButton).toHaveAttribute('aria-expanded', 'false');
    await user.click(panelButton);
    expect(
      within(panel).getByRole('button', { name: /Thinking.*step 1/i }),
    ).toHaveAttribute('aria-expanded', 'false');
    expect(within(panel).queryByText('Streaming')).not.toBeInTheDocument();
  });

  test('Should render legacy sessions and turns with no plan/progress/history as no fabricated cards', async () => {
    const user = userEvent.setup();
    const legacySession = makeSession({
      title: 'Legacy app',
      status: 'idle',
    });
    const historySession = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Sparse history',
      status: 'idle',
      updated_at: '2026-12-19T04:09:00Z',
    });
    seedMockSession({
      session: legacySession,
      messages: [
        makeMessage('u1', 'user', 'Legacy ask'),
        makeMessage('a1', 'assistant', 'Legacy answer'),
      ],
      turns: [],
    });
    seedMockSession({
      session: historySession,
      messages: [
        turnMessage('u2', 'user', 'Sparse ask', 't9'),
        turnMessage('a2', 'assistant', 'Sparse answer', 't9'),
      ],
      turns: [
        makeTurnRecord({
          turn_id: 't9',
          kind: 'planning',
          status: 'completed',
          plan: null,
          progress: null,
          activity: [],
          truncated: false,
        }),
      ],
    });
    renderRoutes(createRoutes, { route: '/' });

    await openSession(user, legacySession);
    let chat = getChat();
    expect(await within(chat).findByText('Legacy ask')).toBeInTheDocument();
    expect(within(chat).getByText('Legacy answer')).toBeInTheDocument();
    expect(
      within(chat).queryByRole('region', { name: /^Progress:/ }),
    ).not.toBeInTheDocument();
    expect(
      within(chat).queryByRole('region', { name: /^Plan:/ }),
    ).not.toBeInTheDocument();
    await enableTechnicalDetails(user);
    expect(
      within(chat).queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();

    const secondSocket = await openSession(user, historySession, undefined, 2);
    expect(secondSocket.url).toContain(OTHER_SESSION_ID);
    chat = getChat();
    expect(await within(chat).findByText('Sparse ask')).toBeInTheDocument();
    expect(within(chat).getByText('Sparse answer')).toBeInTheDocument();
    expect(
      within(chat).queryByRole('region', { name: /^Progress:/ }),
    ).not.toBeInTheDocument();
    expect(
      within(chat).queryByRole('region', { name: /^Plan:/ }),
    ).not.toBeInTheDocument();
    expect(
      within(chat).queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
  });

  test('Should show cached history immediately on switch-back, refresh latest persisted history, and keep one socket', async () => {
    const user = userEvent.setup();
    const sessionA = makeSession({
      title: 'Cache A',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    const sessionB = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Cache B',
      status: 'idle',
      updated_at: '2026-12-19T04:09:00Z',
    });
    let turnsA = [
      planningTurn({
        plan: pendingPlan(),
        progress: doneProgress('Cached plan progress'),
        activity: [makePersistedThinking(1, 'Cached thought')],
      }),
    ];
    const messagesA = [
      turnMessage('u1', 'user', 'Build a tea shop site', 't1'),
      turnMessage('a1', 'assistant', 'Cached answer.', 't1'),
    ];
    let releaseATurns: (() => void) | undefined;
    let deferATurns = false;
    let aTurnsFetchCount = 0;
    seedMockSession({ session: sessionB, messages: [], turns: [] });
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [sessionA, sessionB] }),
      ),
      http.get(sessionUrl(sessionA.id), () => HttpResponse.json(sessionA)),
      http.get(messagesUrl(sessionA.id), () =>
        HttpResponse.json({ messages: messagesA }),
      ),
      http.get(turnsUrl(sessionA.id), async () => {
        aTurnsFetchCount += 1;
        if (deferATurns && aTurnsFetchCount > 1) {
          await new Promise<void>((resolve) => {
            releaseATurns = resolve;
          });
        }
        return HttpResponse.json({ turns: turnsA });
      }),
    );

    renderRoutes(createRoutes, { route: '/' });
    const socketA = await openSession(user, sessionA);
    const chat = getChat();
    await enableTechnicalDetails(user);
    const cachedPlan = await within(chat).findByRole('region', {
      name: 'Plan: Cozy tea shop layout',
    });
    expect(cachedPlan).toBeInTheDocument();
    const cachedProgress = within(chat).getByRole('region', {
      name: 'Progress: Cached plan progress',
    });
    expect(cachedProgress).toBeInTheDocument();
    const cachedPanel = within(chat).getByRole('region', {
      name: 'Technical details',
    });
    const cachedPanelButton = within(cachedPanel).getByRole('button', {
      name: /Technical details/i,
    });
    await user.click(cachedPanelButton);
    expect(cachedPanelButton).toHaveAttribute('aria-expanded', 'true');
    expect(cachedPanel).toMatchTextContent(/Cached thought/);

    // Switch to session B.
    await user.click(
      within(screen.getByRole('navigation', { name: 'Sessions' })).getByRole(
        'button',
        { name: /^Cache B/ },
      ),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    const socketB = latestSocket();
    expect(socketA.closedByClient).toBe(true);
    await connectSocket(socketB, sessionB);
    expect(
      await within(getChat()).findByText(/Start building with Aether/),
    ).toBeInTheDocument();
    expect(screen.queryByText('Cached plan progress')).not.toBeInTheDocument();

    // Prepare a latest persisted history for A and gate its refresh.
    turnsA = [
      planningTurn({
        plan: pendingPlan(),
        progress: doneProgress('Refreshed plan progress'),
        activity: [makePersistedThinking(1, 'Refreshed thought')],
        truncated: true,
      }),
    ];
    deferATurns = true;
    await user.click(
      within(screen.getByRole('navigation', { name: 'Sessions' })).getByRole(
        'button',
        { name: /^Cache A/ },
      ),
    );
    // Cached history is rendered immediately while the refresh is still in
    // flight.
    const restoredChat = getChat();
    expect(
      await within(restoredChat).findByText('Cached answer.'),
    ).toBeInTheDocument();
    expect(
      within(restoredChat).getByRole('region', {
        name: 'Progress: Cached plan progress',
      }),
    ).toBeInTheDocument();
    const restoredPanel = within(restoredChat).getByRole('region', {
      name: 'Technical details',
    });
    expect(
      within(restoredPanel).getByRole('button', {
        name: /Technical details/i,
      }),
    ).toHaveAttribute('aria-expanded', 'true');
    expect(restoredPanel).toMatchTextContent(/Cached thought/);
    await waitFor(() => expect(releaseATurns).toBeDefined());

    // Release the latest history refresh.
    await act(async () => {
      releaseATurns?.();
    });
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(3));
    const socketA2 = latestSocket();
    await connectSocket(socketA2, sessionA);
    await waitFor(() =>
      expect(
        within(restoredChat).getByRole('region', {
          name: 'Progress: Refreshed plan progress',
        }),
      ).toBeInTheDocument(),
    );
    expect(
      within(restoredChat).queryByText('Cached plan progress'),
    ).not.toBeInTheDocument();
    expect(restoredPanel).toMatchTextContent(/Refreshed thought/);
    expect(
      within(restoredPanel).getByRole('button', {
        name: /Technical details/i,
      }),
    ).toHaveAttribute('aria-expanded', 'true');
    expect(
      within(restoredChat).getByRole('region', {
        name: 'Plan: Cozy tea shop layout',
      }),
    ).toBeInTheDocument();
    expect(MockWebSocket.instances).toHaveLength(3);
  });

  test('Should merge an active reconnect activity_snapshot without duplicates and ignore a stale GET response', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Reconnect snapshot',
      status: 'generating',
      updated_at: '2026-12-19T04:10:00Z',
    });
    const messages = [turnMessage('u1', 'user', 'Long task', 't1')];
    const initialTurns = [
      executionTurn({
        turn_id: 't1',
        kind: 'planning',
        status: 'running',
        plan: null,
        progress: runningProgress('Working on it'),
        activity: [],
        created_at: BASE_TIME,
        updated_at: '2026-12-19T04:10:01Z',
      }),
    ];
    const staleTurns = [
      executionTurn({
        turn_id: 't1',
        kind: 'planning',
        status: 'running',
        plan: null,
        progress: runningProgress('Stale progress', '2026-12-19T04:10:02Z'),
        activity: [makePersistedThinking(1, 'Stale thought')],
        created_at: BASE_TIME,
        updated_at: '2026-12-19T04:10:02Z',
      }),
    ];
    let turnsFetchCount = 0;
    let releaseStaleTurns: (() => void) | undefined;
    seedMockSession({ session, messages, turns: initialTurns });
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () => HttpResponse.json({ messages })),
      http.get(turnsUrl(session.id), async () => {
        turnsFetchCount += 1;
        if (turnsFetchCount === 1) {
          return HttpResponse.json({ turns: initialTurns });
        }
        await new Promise<void>((resolve) => {
          releaseStaleTurns = resolve;
        });
        return HttpResponse.json({ turns: staleTurns });
      }),
    );

    renderRoutes(createRoutes, { route: '/' });
    const firstSocket = await openSession(user, session);
    await enableTechnicalDetails(user);
    const chat = getChat();
    expect(
      await within(chat).findByRole('region', {
        name: 'Progress: Working on it',
      }),
    ).toBeInTheDocument();
    await emitFrame(firstSocket, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Live transient',
    });
    expect(
      await within(chat).findByRole('region', { name: 'Technical details' }),
    ).toBeInTheDocument();

    await closeSocketFromServer(firstSocket);
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2), {
      timeout: 1500,
    });
    const secondSocket = latestSocket();
    await connectSocket(secondSocket, session);
    await waitFor(() => expect(releaseStaleTurns).toBeDefined());

    // Active snapshots arrive before the stale GET resolves.
    await emitFrame(
      secondSocket,
      makeProgressFrame({
        session_id: session.id,
        turn_id: 't1',
        seq: 3,
        progress: {
          stage: 'building',
          title: 'Server snapshot progress',
          source: 'model',
        },
      }),
    );
    await emitFrame(
      secondSocket,
      makeActivitySnapshotFrame({
        session_id: session.id,
        turn_id: 't1',
        activity: [
          makePersistedThinking(1, 'Persisted '),
          makePersistedToolCall({
            step: 2,
            call_id: 'c1',
            name: 'read',
            arguments: '{"path":"a.ts"}',
          }),
          makePersistedToolResult({
            step: 2,
            call_id: 'c1',
            name: 'read',
            summary: 'Read a.ts',
          }),
          makePersistedToolCall({
            step: 3,
            call_id: 'c2',
            name: 'write',
            arguments: '{"path":"b.ts"}',
          }),
        ],
        truncated: false,
      }),
    );

    await act(async () => {
      releaseStaleTurns?.();
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 40));
    });

    // Stale GET history did not overwrite the active snapshot.
    expect(
      within(chat).getByRole('region', {
        name: 'Progress: Server snapshot progress',
      }),
    ).toBeInTheDocument();
    expect(within(chat).queryByText('Stale progress')).not.toBeInTheDocument();
    expect(chat).not.toMatchTextContent(/Stale thought/);

    await emitFrame(secondSocket, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'more',
    });
    await emitFrame(secondSocket, {
      type: 'thinking_end',
      turn_id: 't1',
      step: 1,
    });
    await emitFrame(secondSocket, {
      type: 'tool_result',
      turn_id: 't1',
      step: 3,
      call_id: 'c2',
      name: 'write',
      is_error: false,
      summary: 'Wrote b.ts',
    });

    const panel = within(chat).getByRole('region', {
      name: 'Technical details',
    });
    await user.click(
      within(panel).getByRole('button', { name: /Technical details/i }),
    );
    const rows = within(panel).getAllByRole('listitem');
    expect(rows).toHaveLength(3);
    expect(panel).toMatchTextContent(/Persisted more/);
    expect(panel).not.toMatchTextContent(/Persisted Persisted/);
    expect(panel).not.toMatchTextContent(/Stale thought/);
    expect(within(panel).queryByText('Running')).not.toBeInTheDocument();
    expect(panel).toMatchTextContent(/Wrote b\.ts/);
    expect(within(panel).getAllByText('read')).toHaveLength(1);
    expect(within(panel).getByText('write')).toBeInTheDocument();
  });

  test('Should ignore malformed plan and activity snapshot frames without breaking the page', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Malformed frames',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    seedMockSession({
      session,
      messages: [turnMessage('u1', 'user', 'Build a site', 't1')],
      turns: [planningTurn({ plan: pendingPlan() })],
    });
    renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, session);
    const chat = getChat();
    const planCard = await within(chat).findByRole('region', {
      name: 'Plan: Cozy tea shop layout',
    });

    await act(async () => {
      socket.emit('{bad json');
      socket.emit({
        type: 'plan',
        session_id: session.id,
        turn_id: 't1',
        plan: { ...pendingPlan(), steps: [] },
      });
      socket.emit({
        type: 'plan',
        session_id: session.id,
        turn_id: 't1',
        plan: { ...pendingPlan(), title: 'x'.repeat(121) },
      });
      socket.emit({
        type: 'plan',
        session_id: session.id,
        turn_id: 'other-turn',
        plan: pendingPlan({ turn_id: 't1' }),
      });
      socket.emit({
        type: 'activity_snapshot',
        session_id: session.id,
        turn_id: 't1',
        activity: 'nope',
        truncated: false,
      });
      socket.emit({
        type: 'activity_snapshot',
        session_id: session.id,
        turn_id: 't1',
        activity: [{ kind: 'tool_call', step: 1 }],
        truncated: false,
      });
      socket.emit({
        type: 'activity_snapshot',
        session_id: session.id,
        turn_id: 't1',
        activity: [],
        truncated: 'yes',
      });
      socket.emit({
        type: 'progress',
        session_id: session.id,
        turn_id: 't1',
        seq: 1,
        progress: {
          stage: 'analyzing',
          title: 'x',
          status: 'running',
          source: 'derived',
          updated_at: '2026-12-19T04:00:00Z',
          extra: true,
        },
      });
    });

    expect(within(chat).getByText('Pending')).toBeInTheDocument();
    expect(
      within(planCard).getByRole('button', { name: 'Start implementation' }),
    ).toBeEnabled();
    expect(
      within(planCard).getByRole('button', { name: 'Modify plan' }),
    ).toBeEnabled();
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument();
  });

  test('Should allow deletion from awaiting_plan, supersede the plan, disable approve actions, and clear its cache', async () => {
    const user = userEvent.setup();
    const sessionA = makeSession({
      title: 'Delete plan app',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    const sessionB = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Remaining app',
      status: 'idle',
      updated_at: '2026-12-19T04:09:00Z',
    });
    let deleted = false;
    let createdFresh = false;
    const freshSession: Session = {
      ...sessionA,
      title: 'Fresh app',
      status: 'idle',
      updated_at: '2026-12-19T04:20:00Z',
    };
    let currentSessionA = sessionA;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({
          sessions: createdFresh ? [sessionB] : [sessionA, sessionB],
        }),
      ),
      http.get(sessionUrl(sessionA.id), () =>
        HttpResponse.json(currentSessionA),
      ),
      http.get(messagesUrl(sessionA.id), () =>
        HttpResponse.json({
          messages: createdFresh
            ? []
            : [turnMessage('u1', 'user', 'Build a tea shop', 't1')],
        }),
      ),
      http.get(turnsUrl(sessionA.id), () =>
        HttpResponse.json({
          turns: createdFresh
            ? []
            : [
                planningTurn({
                  plan: deleted
                    ? {
                        ...pendingPlan(),
                        status: 'superseded',
                        decided_at: '2026-12-19T04:11:00Z',
                      }
                    : pendingPlan(),
                }),
              ],
        }),
      ),
      http.post(`${sessionUrl(sessionA.id)}/delete`, () =>
        HttpResponse.json(
          {
            ...sessionA,
            status: 'deleting',
            updated_at: '2026-12-19T04:11:00Z',
          },
          { status: 202 },
        ),
      ),
      http.delete(sessionUrl(sessionA.id), () => {
        deleted = true;
        return new HttpResponse(null, { status: 204 });
      }),
      http.post(sessionsUrl, () => {
        createdFresh = true;
        currentSessionA = freshSession;
        return HttpResponse.json(freshSession, { status: 201 });
      }),
      http.get(sessionUrl(sessionB.id), () => HttpResponse.json(sessionB)),
      http.get(messagesUrl(sessionB.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
      http.get(turnsUrl(sessionB.id), () => HttpResponse.json({ turns: [] })),
    );
    renderRoutes(createRoutes, { route: '/' });
    const socket = await openSession(user, sessionA);
    const chat = getChat();
    const planCard = await within(chat).findByRole('region', {
      name: 'Plan: Cozy tea shop layout',
    });
    expect(
      within(planCard).getByRole('button', { name: 'Start implementation' }),
    ).toBeEnabled();

    const deleteButton = within(chat).getByRole('button', {
      name: 'Delete session Delete plan app',
    });
    expect(deleteButton).toBeEnabled();
    await user.click(deleteButton);
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(dialog).toBeInTheDocument();

    // Cleanup start supersedes the pending plan over WS; approve buttons go.
    deleted = true;
    await emitFrame(
      socket,
      makePlanFrame({
        session_id: sessionA.id,
        turn_id: 't1',
        plan: {
          plan_id: PLAN_ID,
          status: 'superseded',
          decided_at: '2026-12-19T04:11:00Z',
        },
      }),
    );
    const deletingSession = {
      ...sessionA,
      status: 'deleting' as const,
      updated_at: '2026-12-19T04:11:00Z',
    };
    await emitFrame(socket, { type: 'session', session: deletingSession });
    await emitFrame(socket, {
      type: 'status',
      session_id: sessionA.id,
      status: 'deleting',
    });
    await emitFrame(
      socket,
      makeDeleteProgressFrame({
        session_id: sessionA.id,
        status: 'deleting',
      }),
    );
    await waitFor(() =>
      expect(within(planCard).getByText('Superseded')).toBeInTheDocument(),
    );
    expect(
      within(planCard).queryByRole('button', {
        name: 'Start implementation',
      }),
    ).not.toBeInTheDocument();
    expect(
      within(planCard).queryByRole('button', { name: 'Modify plan' }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();

    const readySession = {
      ...sessionA,
      status: 'delete_ready' as const,
      published_url: null,
      published_at: null,
      last_error: null,
      updated_at: '2026-12-19T04:12:00Z',
    };
    await emitFrame(socket, { type: 'session', session: readySession });
    await emitFrame(socket, {
      type: 'status',
      session_id: sessionA.id,
      status: 'delete_ready',
    });
    await emitFrame(
      socket,
      makeDeleteProgressFrame({
        session_id: sessionA.id,
        status: 'delete_ready',
        steps: [
          {
            id: 'take_site_offline',
            label: 'Take website offline',
            status: 'done',
          },
          {
            id: 'clean_files',
            label: 'Clean session files',
            status: 'done',
          },
          {
            id: 'remove_config',
            label: 'Remove publication config',
            status: 'done',
          },
        ],
        current_step: null,
      }),
    );
    const finalButton = await within(dialog).findByRole('button', {
      name: 'Final cleanup / Delete session',
    });
    await waitFor(() => expect(finalButton).toBeEnabled());
    await user.click(finalButton);
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByRole('button', {
        name: 'Delete session Delete plan app',
      }),
    ).not.toBeInTheDocument();
    expect(
      (await screen.findAllByText('Remaining app')).length,
    ).toBeGreaterThanOrEqual(1);

    // Re-creating a session with the same id starts from a clean cache.
    await user.click(screen.getByRole('button', { name: 'New session' }));
    expect(
      await screen.findByRole('heading', { level: 1, name: 'Fresh app' }),
    ).toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(3), {
      timeout: 1500,
    });
    await connectSocket(latestSocket(), freshSession);
    const freshChat = getChat();
    expect(
      within(freshChat).queryByRole('region', { name: /^Plan:/ }),
    ).not.toBeInTheDocument();
    expect(
      within(freshChat).queryByRole('region', { name: /^Progress:/ }),
    ).not.toBeInTheDocument();
    expect(
      within(freshChat).queryByText('Build a tea shop'),
    ).not.toBeInTheDocument();
    expect(
      within(freshChat).getByText(/Start building with Aether/),
    ).toBeInTheDocument();
  });
  test('Should refresh turns on window focus, apply latest persisted history and preserve manual Technical details state', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Focus refresh',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    const messages = [turnMessage('u1', 'user', 'Build a tea shop', 't1')];
    const initialTurns = [
      planningTurn({
        plan: pendingPlan(),
        progress: doneProgress('Focus initial progress'),
        activity: [makePersistedThinking(1, 'Initial focus thought')],
      }),
    ];
    const refreshedTurns = [
      planningTurn({
        plan: pendingPlan(),
        progress: doneProgress('Focus refreshed progress'),
        activity: [makePersistedThinking(1, 'Refreshed focus thought')],
        truncated: true,
      }),
    ];
    let turnsFetches = 0;
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () => HttpResponse.json({ messages })),
      http.get(turnsUrl(session.id), () => {
        turnsFetches += 1;
        return HttpResponse.json({
          turns: turnsFetches === 1 ? initialTurns : refreshedTurns,
        });
      }),
    );
    renderRoutes(createRoutes, { route: '/' });
    await openSession(user, session);
    const chat = getChat();
    await enableTechnicalDetails(user);
    expect(
      await within(chat).findByRole('region', {
        name: 'Progress: Focus initial progress',
      }),
    ).toBeInTheDocument();
    const panel = within(chat).getByRole('region', {
      name: 'Technical details',
    });
    const panelButton = within(panel).getByRole('button', {
      name: /Technical details/i,
    });
    await user.click(panelButton);
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
    expect(panel).toMatchTextContent(/Initial focus thought/);
    const fetchesBefore = turnsFetches;

    await act(async () => {
      window.dispatchEvent(new Event('focus'));
    });
    await waitFor(() => expect(turnsFetches).toBeGreaterThan(fetchesBefore));
    await waitFor(() =>
      expect(
        within(chat).getByRole('region', {
          name: 'Progress: Focus refreshed progress',
        }),
      ).toBeInTheDocument(),
    );
    expect(panel).toMatchTextContent(/Refreshed focus thought/);
    expect(panel).toMatchTextContent(
      /Activity truncated — some details were omitted\./,
    );
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
    expect(
      within(chat).getByRole('region', { name: 'Plan: Cozy tea shop layout' }),
    ).toBeInTheDocument();
  });

  test('Should surface a 409 plan_pending publish race with a clear explanation', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Publish plan race',
      status: 'idle',
      updated_at: '2026-12-19T04:00:00Z',
    });
    seedMockSession({ session, messages: [], turns: [] });
    worker.use(
      http.post(`${sessionUrl(session.id)}/publish`, () =>
        HttpResponse.json(
          {
            error: {
              code: 'plan_pending',
              message: 'Approve the plan first before publishing.',
            },
          },
          { status: 409 },
        ),
      ),
    );
    renderRoutes(createRoutes, { route: '/' });
    await openSession(user, session);
    const chat = getChat();
    await user.click(within(chat).getByRole('button', { name: 'Publish' }));
    expect(await screen.findByText('Publish failed')).toBeInTheDocument();
    expect(
      screen.getByText(/Approve the plan first before publishing/i),
    ).toBeInTheDocument();
    expect(within(chat).getByText('Idle')).toBeInTheDocument();
  });
  test('Should keep approve actions pending/disabled until the post-error refresh settles', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Deferred approve error',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    const turns = [planningTurn({ plan: pendingPlan() })];
    const messages = [turnMessage('u1', 'user', 'Build site', 't1')];
    let sessionCalls = 0;
    let refreshStarted = false;
    let releaseRefresh: (() => void) | undefined;
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
      http.get(sessionUrl(session.id), async () => {
        sessionCalls += 1;
        if (sessionCalls === 1) return HttpResponse.json(session);
        refreshStarted = true;
        await new Promise<void>((resolve) => {
          releaseRefresh = resolve;
        });
        return HttpResponse.json({
          ...session,
          status: 'generating',
          updated_at: '2026-12-19T04:11:00Z',
        });
      }),
      http.get(messagesUrl(session.id), () => HttpResponse.json({ messages })),
      http.get(turnsUrl(session.id), () => HttpResponse.json({ turns })),
      http.post(approvePlanUrl(PLAN_ID, session.id), () =>
        HttpResponse.json(
          {
            error: {
              code: 'turn_in_progress',
              message: 'A turn is already in progress.',
            },
          },
          { status: 409 },
        ),
      ),
    );
    renderRoutes(createRoutes, { route: '/' });
    await openSession(user, session);
    const chat = getChat();
    const planCard = await within(chat).findByRole('region', {
      name: 'Plan: Cozy tea shop layout',
    });
    await user.click(
      within(planCard).getByRole('button', { name: 'Start implementation' }),
    );
    await waitFor(() => expect(refreshStarted).toBe(true));
    expect(
      await within(chat).findByText(/turn is already in progress/i),
    ).toBeInTheDocument();
    const startButton = within(planCard).getByRole('button', {
      name: 'Start implementation',
    });
    expect(startButton).toBeDisabled();
    expect(startButton).toHaveAttribute('aria-busy', 'true');
    expect(
      within(planCard).getByRole('button', { name: 'Modify plan' }),
    ).toBeDisabled();
    expect(
      within(planCard).getByText('Starting implementation…'),
    ).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();

    await act(async () => {
      releaseRefresh?.();
    });
    await waitFor(() =>
      expect(
        within(getChat()).queryByRole('button', {
          name: 'Start implementation',
        }),
      ).not.toBeInTheDocument(),
    );
    expect(
      within(getChat()).getByText(/turn is already in progress/i),
    ).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();
  });

  test('Should ignore an older out-of-order refresh response after a newer focus/visibility refresh', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Refresh race',
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:10:00Z',
    });
    const messages = [turnMessage('u1', 'user', 'Build site', 't1')];
    const initialTurns = [
      planningTurn({
        plan: pendingPlan({ title: 'Initial plan' }),
        progress: doneProgress('Initial progress'),
        activity: [makePersistedThinking(1, 'Initial thought')],
      }),
    ];
    const olderTurns = [
      planningTurn({
        plan: pendingPlan({ title: 'Older stale plan' }),
        progress: doneProgress('Older stale progress'),
        activity: [makePersistedThinking(1, 'Older stale thought')],
      }),
    ];
    const newerTurns = [
      planningTurn({
        plan: pendingPlan({ title: 'Newer fresh plan' }),
        progress: doneProgress('Newer fresh progress'),
        activity: [makePersistedThinking(1, 'Newer fresh thought')],
      }),
    ];
    let turnsCalls = 0;
    let olderStarted = false;
    let releaseOlder: (() => void) | undefined;
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () => HttpResponse.json({ messages })),
      http.get(turnsUrl(session.id), async () => {
        turnsCalls += 1;
        if (turnsCalls === 1) {
          return HttpResponse.json({ turns: initialTurns });
        }
        if (turnsCalls === 2) {
          olderStarted = true;
          await new Promise<void>((resolve) => {
            releaseOlder = resolve;
          });
          return HttpResponse.json({ turns: olderTurns });
        }
        return HttpResponse.json({ turns: newerTurns });
      }),
    );
    renderRoutes(createRoutes, { route: '/' });
    await openSession(user, session);
    const chat = getChat();
    await enableTechnicalDetails(user);
    expect(
      await within(chat).findByRole('region', {
        name: 'Progress: Initial progress',
      }),
    ).toBeInTheDocument();
    expect(
      await within(chat).findByRole('region', { name: 'Plan: Initial plan' }),
    ).toBeInTheDocument();

    await act(async () => {
      window.dispatchEvent(new Event('focus'));
    });
    await waitFor(() => expect(olderStarted).toBe(true));
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await waitFor(() =>
      expect(
        within(chat).getByRole('region', {
          name: 'Progress: Newer fresh progress',
        }),
      ).toBeInTheDocument(),
    );
    expect(
      within(chat).getByRole('region', { name: 'Plan: Newer fresh plan' }),
    ).toBeInTheDocument();
    expect(chat).toMatchTextContent(/Newer fresh thought/);
    expect(turnsCalls).toBeGreaterThanOrEqual(3);

    await act(async () => {
      releaseOlder?.();
      await new Promise((resolve) => setTimeout(resolve, 40));
    });
    expect(
      within(getChat()).getByRole('region', {
        name: 'Progress: Newer fresh progress',
      }),
    ).toBeInTheDocument();
    expect(
      within(getChat()).getByRole('region', { name: 'Plan: Newer fresh plan' }),
    ).toBeInTheDocument();
    expect(getChat()).toMatchTextContent(/Newer fresh thought/);
    expect(getChat()).not.toMatchTextContent(/Older stale/);
    expect(
      within(getChat()).queryByRole('region', { name: /^Progress: Older/ }),
    ).not.toBeInTheDocument();
  });

  test('Should route a 404 session_not_found on load, reconnect and focus to session removal and another session', async () => {
    const user = userEvent.setup();
    const scenarios = ['load', 'reconnect', 'focus'] as const;
    for (const scenario of scenarios) {
      cleanup();
      installMockWebSocket();
      worker.resetHandlers();
      const sessionA = makeSession({
        id: SESSION_ID,
        title: 'Gone app',
        status: 'idle',
        updated_at: '2026-12-19T04:10:00Z',
      });
      const sessionB = makeSession({
        id: OTHER_SESSION_ID,
        title: 'Survivor app',
        status: 'idle',
        updated_at: '2026-12-19T04:09:00Z',
      });
      const notFound = () =>
        HttpResponse.json(
          {
            error: {
              code: 'session_not_found',
              message: 'Session not found.',
            },
          },
          { status: 404 },
        );
      let gone = scenario === 'load';
      worker.use(
        http.get(sessionsUrl, () =>
          HttpResponse.json({ sessions: [sessionA, sessionB] }),
        ),
        http.get(sessionUrl(sessionA.id), () =>
          gone ? notFound() : HttpResponse.json(sessionA),
        ),
        http.get(messagesUrl(sessionA.id), () =>
          gone ? notFound() : HttpResponse.json({ messages: [] }),
        ),
        http.get(turnsUrl(sessionA.id), () =>
          gone ? notFound() : HttpResponse.json({ turns: [] }),
        ),
        http.get(sessionUrl(sessionB.id), () => HttpResponse.json(sessionB)),
        http.get(messagesUrl(sessionB.id), () =>
          HttpResponse.json({ messages: [] }),
        ),
        http.get(turnsUrl(sessionB.id), () => HttpResponse.json({ turns: [] })),
      );
      renderRoutes(createRoutes, { route: '/' });
      const nav = await screen.findByRole('navigation', { name: 'Sessions' });
      let firstSocket: ReturnType<typeof latestSocket> | null = null;
      if (scenario !== 'load') {
        await user.click(
          within(nav).getByRole('button', { name: /^Gone app/ }),
        );
        await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
        firstSocket = latestSocket();
        await connectSocket(firstSocket, sessionA);
        expect(await screen.findByText('Connected')).toBeInTheDocument();
        gone = true;
        if (scenario === 'reconnect') {
          await closeSocketFromServer(firstSocket);
        } else {
          await act(async () => {
            window.dispatchEvent(new Event('focus'));
          });
        }
      } else {
        await user.click(
          within(nav).getByRole('button', { name: /^Gone app/ }),
        );
      }

      expect(
        await screen.findByRole('heading', { level: 1, name: 'Survivor app' }),
      ).toBeInTheDocument();
      expect(
        screen.queryByRole('button', { name: /^Gone app/ }),
      ).not.toBeInTheDocument();
      expect(screen.queryByText('Session unavailable')).not.toBeInTheDocument();
      const expectedSockets = scenario === 'load' ? 1 : 2;
      await waitFor(() =>
        expect(MockWebSocket.instances).toHaveLength(expectedSockets),
      );
      if (firstSocket) {
        expect(firstSocket.readyState).toBe(MockWebSocket.CLOSED);
      }
      await connectSocket(latestSocket(), sessionB);
      expect(await screen.findByText('Connected')).toBeInTheDocument();
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 120));
      });
      expect(MockWebSocket.instances).toHaveLength(expectedSockets);
    }
  });

  test('Should restrict legacy fallback user-message pairing to unassigned legacy messages in mixed turns', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Mixed turns',
      status: 'idle',
      updated_at: '2026-12-19T04:10:00Z',
    });
    const messages = [
      makeMessage(
        'm-legacy-user',
        'user',
        'Legacy user',
        '2026-12-18T12:00:00Z',
        null,
      ),
      makeMessage(
        'm-legacy-assistant',
        'assistant',
        'Legacy answer',
        '2026-12-18T12:00:01Z',
        null,
      ),
      turnMessage(
        'm-assigned-user',
        'user',
        'Assigned user',
        't-a',
        '2026-12-18T12:01:00Z',
      ),
      turnMessage(
        'm-assigned-assistant',
        'assistant',
        'Assigned answer',
        't-a',
        '2026-12-18T12:01:01Z',
      ),
    ];
    const turns = [
      makeTurnRecord({
        turn_id: 't-a',
        kind: 'planning',
        status: 'completed',
        plan: makePlan({
          plan_id: PLAN_ID,
          turn_id: 't-a',
          title: 'Assigned plan',
          status: 'approved',
        }),
        progress: null,
        activity: [],
        truncated: false,
        created_at: '2026-12-18T12:01:00Z',
        updated_at: '2026-12-18T12:01:01Z',
      }),
      makeTurnRecord({
        turn_id: 't-b',
        kind: 'execution',
        status: 'completed',
        plan: null,
        progress: doneProgress('Legacy progress'),
        activity: [],
        truncated: false,
        created_at: '2026-12-18T12:00:00Z',
        updated_at: '2026-12-18T12:00:01Z',
      }),
    ];
    seedMockSession({ session, messages, turns });
    renderRoutes(createRoutes, { route: '/' });
    await openSession(user, session);
    const chat = getChat();
    const planCard = await within(chat).findByRole('region', {
      name: 'Plan: Assigned plan',
    });
    const legacyProgress = await within(chat).findByRole('region', {
      name: 'Progress: Legacy progress',
    });
    const articles = within(chat).getAllByRole('article');
    expect(articles).toHaveLength(4);
    expect(within(chat).getAllByText('Assigned user')).toHaveLength(1);
    expect(within(chat).getAllByText('Legacy user')).toHaveLength(1);
    expect(within(chat).getAllByText('Assigned answer')).toHaveLength(1);
    expect(within(chat).getAllByText('Legacy answer')).toHaveLength(1);
    expectFollowing(planCard, articles[2] as Node);
    expectFollowing(articles[3] as Node, planCard);
    expectFollowing(legacyProgress, articles[3] as Node);
  });
});
