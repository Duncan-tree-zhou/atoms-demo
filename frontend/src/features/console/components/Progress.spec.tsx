import { act, cleanup, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import type { Message, Session } from '@/features/console/types';
import { createRoutes } from '@/routes';
import {
  closeSocketFromServer,
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeHistory,
  makeMessage,
  makeProgressFrame,
  makeSession,
  makeThinkingDelta,
  makeToolCall,
  makeToolResult,
  messagesUrl,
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

beforeEach(() => {
  installMockWebSocket();
});

afterEach(() => {
  vi.useRealTimers();
});

function useFakeClock(isoTime: string) {
  vi.useFakeTimers({
    toFake: ['Date', 'setInterval', 'clearInterval'],
  });
  vi.setSystemTime(new Date(isoTime));
}

function mockSessionRoutes(session: Session, messages: Message[] = []) {
  worker.use(
    http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
    http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
    http.get(messagesUrl(session.id), () => HttpResponse.json({ messages })),
  );
}

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: Session,
  messages: Message[] = [],
) {
  mockSessionRoutes(session, messages);
  renderRoutes(createRoutes, { route: '/' });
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

async function enableTechnicalDetails(
  user: ReturnType<typeof userEvent.setup>,
) {
  const technicalDetailsSwitch = screen.getByRole('switch', {
    name: /Technical details/i,
  });
  if (technicalDetailsSwitch.getAttribute('aria-checked') !== 'true') {
    await user.click(technicalDetailsSwitch);
  }
  expect(technicalDetailsSwitch).toHaveAttribute('aria-checked', 'true');
}

async function waitForSocketCount(count: number) {
  for (let attempt = 0; attempt < 150; attempt += 1) {
    if (MockWebSocket.instances.length >= count) return;
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  throw new Error(`Expected ${count} WebSocket instances`);
}

async function startAcceptedTurn(
  socket: MockWebSocket,
  options: {
    turnId?: string;
    messageId?: string;
    text?: string;
    createdAt?: string;
    status?: 'queued' | 'generating';
  } = {},
) {
  const turnId = options.turnId ?? 't1';
  const status = options.status ?? 'generating';
  const createdAt = options.createdAt ?? '2026-12-18T12:01:00Z';
  const session = makeSession({
    status,
    title: 'Progress flow',
    updated_at: '2026-12-18T12:01:01Z',
  });
  await emitFrame(socket, {
    type: 'user_message',
    turn_id: turnId,
    message: makeMessage(
      options.messageId ?? 'u1',
      'user',
      options.text ?? 'Build a landing page',
      createdAt,
    ),
  });
  await emitFrame(socket, { type: 'session', session });
  await emitFrame(socket, {
    type: 'status',
    session_id: SESSION_ID,
    status,
  });
}

function expectFollowing(node: Node, reference: Node) {
  expect(
    reference.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
}

describe('Console progress card', () => {
  test('Should render a friendly running card with checklist, timer, stage live region, live updates and done state above Technical details and final answer', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Progress flow' });
    const socket = await openSession(user, session);
    await enableTechnicalDetails(user);

    useFakeClock('2026-12-18T12:01:00Z');

    await startAcceptedTurn(socket, {
      createdAt: '2026-12-18T12:01:00Z',
    });

    // Before the first progress frame the friendly placeholder shows.
    let card = screen.getByRole('region', {
      name: 'Progress: Working on your request…',
    });
    expect(card).toMatchTextContent(/Aether is reading your request/);
    expect(within(card).queryByRole('list')).not.toBeInTheDocument();
    let timer = within(card).getByRole('timer');
    expect(timer).toHaveTextContent('Elapsed 0:00');
    expect(timer).toHaveAttribute('aria-label', 'Elapsed time 0:00');

    await act(async () => {
      vi.advanceTimersByTime(2000);
    });
    expect(timer).toHaveTextContent('Elapsed 0:02');

    // Initial derived progress replaces the placeholder in place.
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 1,
        progress: {
          stage: 'analyzing',
          title: 'Reading your request',
          detail: 'Looking at what you need',
          plan: [
            {
              id: 'analyze',
              label: 'Understand the request',
              status: 'in_progress',
            },
            { id: 'build', label: 'Build the pages', status: 'pending' },
            { id: 'check', label: 'Check the result', status: 'pending' },
          ],
          source: 'derived',
          updated_at: '2026-12-18T12:01:30Z',
        },
      }),
    );
    card = screen.getByRole('region', {
      name: 'Progress: Reading your request',
    });
    expect(card).toMatchTextContent(/Looking at what you need/);
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent(
      'Reading your request',
    );
    const plan = within(card).getByRole('list', { name: 'Progress plan' });
    const items = within(plan).getAllByRole('listitem');
    expect(items).toHaveLength(3);
    expect(items[0]).toHaveAttribute('aria-current', 'step');
    expect(items[0]).toMatchTextContent(/Understand the request/);
    expect(items[0]).toMatchTextContent(/In progress/);
    expect(items[1]).toMatchTextContent(/Pending/);
    expect(items[2]).toMatchTextContent(/Pending/);

    // progress.updated_at did not reset the timer to its timestamp.
    timer = within(card).getByRole('timer');
    expect(timer).toHaveTextContent('Elapsed 0:02');
    await act(async () => {
      vi.advanceTimersByTime(1000);
    });
    expect(timer).toHaveTextContent('Elapsed 0:03');

    // aria-live only covers title/detail/stage, not timer ticks or checklist.
    const liveRegion = card.querySelector('[aria-live="polite"]');
    expect(liveRegion).not.toBeNull();
    if (!liveRegion) return;
    expect(liveRegion).toHaveAttribute('aria-atomic', 'true');
    expect(liveRegion.textContent).toContain('Stage: Analyzing');
    expect(liveRegion.contains(timer)).toBe(false);
    expect(liveRegion.contains(plan)).toBe(false);
    const liveTextBeforeTick = liveRegion.textContent;
    await act(async () => {
      vi.advanceTimersByTime(1000);
    });
    expect(timer).toHaveTextContent('Elapsed 0:04');
    expect(liveRegion.textContent).toBe(liveTextBeforeTick);

    // Live model progress updates keep the timer running and update the live
    // region without announcing checklist ticks.
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 2,
        progress: {
          stage: 'building',
          title: 'Building your site',
          detail: 'Writing the homepage',
          plan: [
            { id: 'analyze', label: 'Understand the request', status: 'done' },
            { id: 'build', label: 'Build the pages', status: 'in_progress' },
            { id: 'check', label: 'Check the result', status: 'pending' },
          ],
          source: 'model',
          updated_at: '2026-12-18T12:02:00Z',
        },
      }),
    );
    card = screen.getByRole('region', { name: 'Progress: Building your site' });
    const modelPlan = within(card).getByRole('list', {
      name: 'Progress plan',
    });
    const modelItems = within(modelPlan).getAllByRole('listitem');
    expect(modelItems[0]).toMatchTextContent(/Done/);
    expect(modelItems[0]).not.toHaveAttribute('aria-current');
    expect(modelItems[1]).toHaveAttribute('aria-current', 'step');
    expect(modelItems[2]).toMatchTextContent(/Pending/);
    expect(within(card).getByRole('timer')).toHaveTextContent('Elapsed 0:04');
    const updatedLiveRegion = card.querySelector('[aria-live="polite"]');
    expect(updatedLiveRegion?.textContent).toContain('Building your site');
    expect(updatedLiveRegion?.textContent).toContain('Writing the homepage');
    expect(updatedLiveRegion?.textContent).toContain('Stage: Building');
    expect(updatedLiveRegion?.contains(modelPlan)).toBe(false);

    // Stage-only changes are announced through the polite live region.
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 3,
        progress: {
          stage: 'checking',
          title: 'Building your site',
          detail: 'Writing the homepage',
          plan: [
            { id: 'analyze', label: 'Understand the request', status: 'done' },
            { id: 'build', label: 'Build the pages', status: 'in_progress' },
            { id: 'check', label: 'Check the result', status: 'pending' },
          ],
          source: 'model',
          updated_at: '2026-12-18T12:02:05Z',
        },
      }),
    );
    expect(
      screen
        .getByRole('region', { name: 'Progress: Building your site' })
        .querySelector('[aria-live="polite"]')?.textContent,
    ).toContain('Stage: Checking');

    // Activity frames populate Technical details silently while collapsed;
    // report_progress calls never become rows.
    await emitFrame(
      socket,
      makeThinkingDelta({ turn_id: 't1', text: 'Thinking about layout' }),
    );
    await emitFrame(
      socket,
      makeToolCall({
        turn_id: 't1',
        step: 2,
        call_id: 'progress-call',
        name: 'report_progress',
        arguments: '{"stage":"building"}',
      }),
    );
    await emitFrame(
      socket,
      makeToolResult({
        turn_id: 't1',
        step: 2,
        call_id: 'progress-call',
        name: 'report_progress',
        summary: '{"ok":true}',
      }),
    );
    await emitFrame(
      socket,
      makeToolCall({
        turn_id: 't1',
        step: 2,
        call_id: 'call-1',
        name: 'read_file',
        arguments: '{"path":"src/App.tsx"}',
      }),
    );
    await emitFrame(
      socket,
      makeToolResult({
        turn_id: 't1',
        step: 2,
        call_id: 'call-1',
        name: 'read_file',
        summary: 'Read src/App.tsx',
      }),
    );
    let technical = screen.getByRole('region', { name: 'Technical details' });
    const technicalButton = within(technical).getByRole('button', {
      name: /Technical details.*1 thinking step.*1 tool call/i,
    });
    expect(technicalButton).toHaveAttribute('aria-expanded', 'false');

    // Manual expand while generating stays open through finish.
    await act(async () => {
      technicalButton.click();
    });
    expect(technicalButton).toHaveAttribute('aria-expanded', 'true');
    expect(technical).toMatchTextContent(/Thinking about layout/);
    expect(technical).not.toMatchTextContent(/report_progress/);

    // Final done progress closes the card, stops the timer and keeps the plan.
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 4,
        progress: {
          stage: 'wrapping_up',
          title: 'Building your site',
          detail: 'Writing the homepage',
          plan: [
            { id: 'analyze', label: 'Understand the request', status: 'done' },
            { id: 'build', label: 'Build the pages', status: 'done' },
            { id: 'check', label: 'Check the result', status: 'done' },
          ],
          status: 'done',
          source: 'model',
          updated_at: '2026-12-18T12:02:10Z',
        },
      }),
    );
    card = screen.getByRole('region', { name: 'Progress: Building your site' });
    expect(within(card).getAllByText('Done').length).toBeGreaterThanOrEqual(1);
    expect(within(card).queryByRole('timer')).not.toBeInTheDocument();
    expect(card).toMatchTextContent(/Stage: Wrapping up/);

    await emitFrame(socket, {
      type: 'assistant_message',
      turn_id: 't1',
      message: makeMessage('a1', 'assistant', 'Here is your site.'),
    });
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'idle',
    });
    await emitFrame(socket, {
      type: 'session',
      session: makeSession({ status: 'idle', title: 'Progress flow' }),
    });

    // Manual Technical details expansion survives turn_finished and remains
    // collapsed-by-default otherwise; report_progress is still absent.
    technical = screen.getByRole('region', { name: 'Technical details' });
    expect(technical).toBeInTheDocument();
    expect(
      within(technical).getByRole('button', { name: /Technical details/i }),
    ).toHaveAttribute('aria-expanded', 'true');
    expect(technical).not.toMatchTextContent(/report_progress/);

    const chat = screen.getByRole('region', { name: 'Session chat' });
    const userMessage = within(chat).getByRole('article', {
      name: 'Your message',
    });
    const assistantMessage = within(chat).getByRole('article', {
      name: 'Aether message',
    });
    const finalCard = within(chat).getByRole('region', {
      name: 'Progress: Building your site',
    });
    const finalTechnical = within(chat).getByRole('region', {
      name: 'Technical details',
    });
    expectFollowing(finalCard, userMessage);
    expectFollowing(finalTechnical, finalCard);
    expectFollowing(assistantMessage, finalTechnical);
    expect(within(chat).queryByRole('timer')).not.toBeInTheDocument();
  });

  test('Should handle empty plans safely, render server strings as plain text and wrap long content', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Safe app' });
    const socket = await openSession(user, session);
    await startAcceptedTurn(socket);

    const dangerousTitle = '<img src=x onerror="alert(1)"> Plan';
    const dangerousDetail = '<script>alert(1)</script> Build "safe"';
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 1,
        progress: {
          title: dangerousTitle,
          detail: dangerousDetail,
          plan: [],
          source: 'model',
        },
      }),
    );
    let card = screen.getByRole('region', {
      name: /Progress: <img src=x onerror/,
    });
    expect(card).toMatchTextContent(dangerousTitle);
    expect(card).toMatchTextContent(dangerousDetail);
    expect(card.querySelector('img')).toBeNull();
    expect(card.querySelector('script')).toBeNull();
    expect(within(card).queryByRole('list')).not.toBeInTheDocument();
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent(
      dangerousTitle,
    );
    expect(within(card).getByRole('timer')).toBeInTheDocument();
    expect(card.querySelector('[class*="animate-spin"]')).not.toBeNull();

    // Long unbroken strings stay within the card width via wrapping classes.
    const longTitle = 'W'.repeat(80);
    const longDetail = 'D'.repeat(240);
    const longLabel = 'L'.repeat(60);
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 2,
        progress: {
          title: longTitle,
          detail: longDetail,
          plan: [{ id: 'step', label: longLabel, status: 'in_progress' }],
          source: 'model',
        },
      }),
    );
    card = screen.getByRole('region', { name: `Progress: ${longTitle}` });
    card.style.maxWidth = '320px';
    const heading = within(card).getByRole('heading', { level: 2 });
    const detail = within(card).getByText(longDetail);
    const item = within(card).getByRole('listitem');
    const label = within(item).getByText(longLabel);
    expect(heading.className).toContain('wrap-break-word');
    expect(detail.className).toContain('wrap-break-word');
    expect(label.className).toContain('wrap-break-word');
    expect(card).toMatchTextContent(longLabel);
  });

  test('Should render distinct error and cancelled states while preserving plan statuses and stopping animations', async () => {
    for (const outcome of [
      {
        status: 'error' as const,
        finishReason: 'error' as const,
        badge: 'Error',
        tone: 'border-destructive/40',
      },
      {
        status: 'cancelled' as const,
        finishReason: 'cancelled' as const,
        badge: 'Cancelled',
        tone: 'border-warning/40',
      },
    ]) {
      cleanup();
      installMockWebSocket();
      const user = userEvent.setup();
      const session = makeSession({ title: `Outcome ${outcome.status}` });
      const socket = await openSession(user, session);
      await startAcceptedTurn(socket);
      expect(
        screen.queryByLabelText('Aether is working'),
      ).not.toBeInTheDocument();
      expect(screen.queryByText('Aether is working…')).not.toBeInTheDocument();
      expect(document.querySelector('.animate-bounce')).toBeNull();
      expect(
        screen.getAllByRole('region', { name: /^Progress:/ }),
      ).toHaveLength(1);
      await emitFrame(
        socket,
        makeProgressFrame({
          turn_id: 't1',
          seq: 1,
          progress: {
            stage: 'building',
            title: `Turn ${outcome.status}`,
            detail: 'Still building',
            plan: [
              { id: 'a', label: 'Read request', status: 'done' },
              { id: 'b', label: 'Build pages', status: 'in_progress' },
              { id: 'c', label: 'Check result', status: 'pending' },
            ],
            source: 'model',
          },
        }),
      );
      await emitFrame(
        socket,
        makeProgressFrame({
          turn_id: 't1',
          seq: 2,
          progress: {
            stage: 'building',
            title: `Turn ${outcome.status}`,
            detail: 'Still building',
            plan: [
              { id: 'a', label: 'Read request', status: 'done' },
              { id: 'b', label: 'Build pages', status: 'in_progress' },
              { id: 'c', label: 'Check result', status: 'pending' },
            ],
            status: outcome.status,
            source: 'model',
          },
        }),
      );
      const card = screen.getByRole('region', {
        name: `Progress: Turn ${outcome.status}`,
      });
      expect(within(card).getByText(outcome.badge)).toBeInTheDocument();
      expect(card.className).toContain(outcome.tone);
      expect(within(card).queryByRole('timer')).not.toBeInTheDocument();
      expect(card.querySelector('[class*="animate-spin"]')).toBeNull();

      const items = within(card).getAllByRole('listitem');
      expect(items).toHaveLength(3);
      expect(items[0]).toMatchTextContent(/Done/);
      expect(items[1]).toMatchTextContent(/Build pages/);
      expect(items[1]).toMatchTextContent(/In progress, stopped/);
      expect(items[1]).not.toMatchTextContent(/Done/);
      expect(items[1]).not.toHaveAttribute('aria-current');
      expect(items[2]).toMatchTextContent(/Pending/);
      expect(items[2]).not.toMatchTextContent(/Done/);
      expect(items[2]).not.toHaveAttribute('aria-current');
      // Only the server-done item carries a check icon.
      expect(items[0]?.querySelector('svg')).not.toBeNull();
      expect(items[1]?.querySelector('svg')).toBeNull();
      expect(items[2]?.querySelector('svg')).toBeNull();

      if (outcome.finishReason === 'error') {
        await emitFrame(socket, {
          type: 'turn_finished',
          turn_id: 't1',
          finish_reason: 'error',
          error: { code: 'model_error', message: 'Model failed' },
        });
      } else {
        await emitFrame(socket, {
          type: 'turn_finished',
          turn_id: 't1',
          finish_reason: 'cancelled',
        });
        await emitFrame(socket, {
          type: 'status',
          session_id: SESSION_ID,
          status: 'idle',
        });
        await emitFrame(socket, {
          type: 'session',
          session: makeSession({
            title: `Outcome ${outcome.status}`,
            status: 'idle',
          }),
        });
      }
      const persisted = screen.getByRole('region', {
        name: `Progress: Turn ${outcome.status}`,
      });
      expect(within(persisted).getByText(outcome.badge)).toBeInTheDocument();
      expect(
        screen.queryByLabelText('Aether is working'),
      ).not.toBeInTheDocument();
      expect(screen.queryByText('Aether is working…')).not.toBeInTheDocument();
      expect(document.querySelector('.animate-bounce')).toBeNull();
      expect(screen.queryByRole('timer')).not.toBeInTheDocument();
      if (outcome.finishReason === 'error') {
        expect(
          await screen.findByText('Last action failed'),
        ).toBeInTheDocument();
        expect(screen.getByText('Model failed')).toBeInTheDocument();
      } else {
        expect(
          screen.queryByRole('button', { name: /Cancel/ }),
        ).not.toBeInTheDocument();
      }
    }
  });

  test('Should show fallback terminal state from finish_reason without faking checkmarks when no final progress frame arrives', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Fallback app' });
    const socket = await openSession(user, session);
    await startAcceptedTurn(socket);
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 1,
        progress: {
          stage: 'building',
          title: 'Building pages',
          plan: [
            { id: 'a', label: 'Read request', status: 'done' },
            { id: 'b', label: 'Build pages', status: 'in_progress' },
            { id: 'c', label: 'Check result', status: 'pending' },
          ],
          source: 'model',
        },
      }),
    );
    expect(
      screen.getByRole('region', { name: 'Progress: Building pages' }),
    ).toMatchTextContent(/In progress/);
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    const card = screen.getByRole('region', {
      name: 'Progress: Building pages',
    });
    expect(within(card).getAllByText('Done').length).toBeGreaterThanOrEqual(1);
    expect(within(card).queryByRole('timer')).not.toBeInTheDocument();
    expect(card.querySelector('[class*="animate-spin"]')).toBeNull();
    const items = within(card).getAllByRole('listitem');
    expect(items[0]).toMatchTextContent(/Done/);
    expect(items[1]).toMatchTextContent(/In progress, stopped/);
    expect(items[1]).not.toMatchTextContent(/Done/);
    expect(items[2]).toMatchTextContent(/Pending/);
    expect(items[2]).not.toMatchTextContent(/Done/);
    expect(items[1]?.querySelector('svg')).toBeNull();
    expect(items[2]?.querySelector('svg')).toBeNull();
  });

  test('Should show a queued placeholder and update it in place as status and progress arrive', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Queued app' });
    const socket = await openSession(user, session);
    useFakeClock('2026-12-18T12:01:00Z');

    await startAcceptedTurn(socket, { status: 'queued' });
    const queuedCard = screen.getByRole('region', {
      name: 'Progress: Waiting for a generation slot…',
    });
    expect(queuedCard).toMatchTextContent(/Queued/);
    expect(within(queuedCard).getByRole('timer')).toHaveTextContent(
      'Elapsed 0:00',
    );
    expect(within(queuedCard).queryByRole('list')).not.toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(3000);
    });
    expect(within(queuedCard).getByRole('timer')).toHaveTextContent(
      'Elapsed 0:03',
    );

    // Queued -> generating placeholder updates in place before seq 2 progress.
    await emitFrame(socket, {
      type: 'session',
      session: makeSession({
        status: 'generating',
        title: 'Progress flow',
        updated_at: '2026-12-18T12:01:04Z',
      }),
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'generating',
    });
    expect(queuedCard).toHaveAttribute(
      'aria-label',
      'Progress: Working on your request…',
    );
    expect(queuedCard).toMatchTextContent(/Working on your request…/);

    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 2,
        progress: {
          stage: 'analyzing',
          title: 'Reading your request',
          detail: 'Starting now',
          plan: [{ id: 'a', label: 'Understand', status: 'in_progress' }],
          source: 'derived',
        },
      }),
    );
    // Same DOM card node is updated in place.
    const updatedCard = screen.getByRole('region', {
      name: 'Progress: Reading your request',
    });
    expect(updatedCard).toBe(queuedCard);
    expect(updatedCard).toMatchTextContent(/Starting now/);
    expect(within(updatedCard).getByRole('timer')).toHaveTextContent(
      'Elapsed 0:03',
    );
  });

  test('Should start the timer from the persisted user message created_at after a full reload snapshot', async () => {
    useFakeClock('2026-12-18T12:01:10Z');
    const user = userEvent.setup();
    const persistedUser = makeMessage(
      'u1',
      'user',
      'Resume my app',
      '2026-12-18T12:01:00Z',
    );
    const session = makeSession({ title: 'Reload app', status: 'generating' });
    const socket = await openSession(user, session, [persistedUser]);

    // Before the snapshot, a friendly placeholder uses the persisted
    // created_at as its timer reference.
    const placeholder = screen.getByRole('region', {
      name: 'Progress: Working on your request…',
    });
    expect(within(placeholder).getByRole('timer')).toHaveTextContent(
      'Elapsed 0:10',
    );

    await act(async () => {
      vi.advanceTimersByTime(1000);
    });
    expect(
      within(
        screen.getByRole('region', {
          name: 'Progress: Working on your request…',
        }),
      ).getByRole('timer'),
    ).toHaveTextContent('Elapsed 0:11');

    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't9',
        seq: 4,
        progress: {
          stage: 'planning',
          title: 'Server snapshot',
          detail: 'Recovered after reload',
          plan: [
            { id: 'a', label: 'Continue building', status: 'in_progress' },
          ],
          source: 'model',
          updated_at: '2026-12-18T12:01:09Z',
        },
      }),
    );
    const card = screen.getByRole('region', {
      name: 'Progress: Server snapshot',
    });
    expect(card).toMatchTextContent(/Recovered after reload/);
    const timer = within(card).getByRole('timer');
    expect(timer).toHaveTextContent('Elapsed 0:11');
    await act(async () => {
      vi.advanceTimersByTime(1000);
    });
    expect(timer).toHaveTextContent('Elapsed 0:12');
    expect(card).toMatchTextContent(/Continue building/);
  });

  test('Should keep finished cards across new turns and not fabricate cards for historical messages', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Multi turn' });
    const socket = await openSession(user, session);
    await startAcceptedTurn(socket, {
      turnId: 't1',
      messageId: 'u1',
      text: 'First request',
    });
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 1,
        progress: {
          title: 'First card',
          status: 'done',
          plan: [{ id: 'a', label: 'First step', status: 'done' }],
          source: 'model',
        },
      }),
    );
    await emitFrame(socket, {
      type: 'assistant_message',
      turn_id: 't1',
      message: makeMessage('a1', 'assistant', 'First answer'),
    });
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'idle',
    });
    await emitFrame(socket, {
      type: 'session',
      session: makeSession({ status: 'idle', title: 'Multi turn' }),
    });

    // Start a second turn; the first finished card remains in the chat flow.
    await startAcceptedTurn(socket, {
      turnId: 't2',
      messageId: 'u2',
      text: 'Second request',
      createdAt: '2026-12-18T12:05:00Z',
    });
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't2',
        seq: 1,
        progress: {
          stage: 'building',
          title: 'Second card',
          status: 'running',
          plan: [{ id: 'b', label: 'Second step', status: 'in_progress' }],
          source: 'model',
        },
      }),
    );
    const firstCard = screen.getByRole('region', {
      name: 'Progress: First card',
    });
    const secondCard = screen.getByRole('region', {
      name: 'Progress: Second card',
    });
    expect(firstCard).toBeInTheDocument();
    expect(secondCard).toBeInTheDocument();
    const chat = screen.getByRole('region', { name: 'Session chat' });
    const articles = within(chat).getAllByRole('article');
    expect(articles).toHaveLength(3);
    const [firstArticle, secondArticle, thirdArticle] = articles;
    if (!firstArticle || !secondArticle || !thirdArticle) {
      throw new Error('Expected three message articles');
    }
    expectFollowing(firstCard, firstArticle);
    expectFollowing(secondArticle, firstCard);
    expectFollowing(secondCard, thirdArticle);
    expect(within(firstCard).queryByRole('timer')).not.toBeInTheDocument();
    expect(within(secondCard).getByRole('timer')).toBeInTheDocument();
  });

  test('Should not fabricate a progress card for historical messages after reload', async () => {
    const user = userEvent.setup();
    mockSessionRoutes(
      makeSession({ title: 'History app', status: 'idle' }),
      makeHistory(),
    );
    renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', { name: /^History app/i }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const historySocket = latestSocket();
    await connectSocket(
      historySocket,
      makeSession({ title: 'History app', status: 'idle' }),
    );
    expect(
      await screen.findByText('I built a coffee shop page.'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('region', { name: /^Progress:/ }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('timer')).not.toBeInTheDocument();
  });

  test('Should apply a reconnect snapshot after ready to the active turn, keep elapsed time, clear activity and accept later frames', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Reconnect progress' });
    const socket = await openSession(user, session);
    await enableTechnicalDetails(user);
    useFakeClock('2026-12-18T12:01:00Z');

    await startAcceptedTurn(socket, {
      createdAt: '2026-12-18T12:01:00Z',
    });
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 2,
        progress: {
          stage: 'building',
          title: 'Before reconnect',
          plan: [
            { id: 'a', label: 'Understand', status: 'done' },
            { id: 'b', label: 'Build', status: 'in_progress' },
          ],
          source: 'model',
          updated_at: '2026-12-18T12:01:01Z',
        },
      }),
    );
    await emitFrame(
      socket,
      makeThinkingDelta({ turn_id: 't1', text: 'Transient thought' }),
    );
    expect(
      screen.getByRole('region', { name: 'Technical details' }),
    ).toBeInTheDocument();
    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(
      within(
        screen.getByRole('region', { name: 'Progress: Before reconnect' }),
      ).getByRole('timer'),
    ).toHaveTextContent('Elapsed 0:05');

    // Disconnect: transient activity clears, progress card stays.
    await closeSocketFromServer(socket);
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('region', { name: 'Progress: Before reconnect' }),
    ).toBeInTheDocument();

    // Wait for the mocked reconnect delay and async session refresh.
    await waitForSocketCount(2);
    const second = latestSocket();
    await connectSocket(
      second,
      makeSession({ status: 'generating', title: 'Progress flow' }),
    );
    // The reconnect snapshot arrives with a lower/current seq and replaces the
    // active card authoritatively without resetting the elapsed timer.
    await emitFrame(
      second,
      makeProgressFrame({
        turn_id: 't1',
        seq: 1,
        progress: {
          stage: 'checking',
          title: 'Server snapshot after reconnect',
          detail: 'Checking the build',
          plan: [
            { id: 'a', label: 'Understand', status: 'done' },
            { id: 'b', label: 'Build', status: 'in_progress' },
            { id: 'c', label: 'Check', status: 'pending' },
          ],
          source: 'derived',
          updated_at: '2026-12-18T12:01:20Z',
        },
      }),
    );
    const card = screen.getByRole('region', {
      name: 'Progress: Server snapshot after reconnect',
    });
    expect(card).toMatchTextContent(/Checking the build/);
    const timer = within(card).getByRole('timer');
    expect(timer.textContent).toMatch(/Elapsed 0:0[5-9]/);
    await act(async () => {
      vi.advanceTimersByTime(2000);
    });
    expect(timer.textContent).toMatch(/Elapsed 0:0[7-9]/);

    await emitFrame(
      second,
      makeProgressFrame({
        turn_id: 't1',
        seq: 2,
        progress: {
          stage: 'wrapping_up',
          title: 'Live after snapshot',
          status: 'done',
          source: 'model',
          updated_at: '2026-12-18T12:01:30Z',
        },
      }),
    );
    expect(
      screen.getByRole('region', { name: 'Progress: Live after snapshot' }),
    ).toMatchTextContent(/Done/);
    expect(screen.queryByRole('timer')).not.toBeInTheDocument();
  });

  test('Should ignore malformed and wrong-session progress frames without breaking the card', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Malformed app' });
    const socket = await openSession(user, session);
    await startAcceptedTurn(socket);
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 1,
        progress: { title: 'Valid title', source: 'model' },
      }),
    );
    await emitFrame(socket, {
      type: 'progress',
      session_id: SESSION_ID,
      turn_id: 't1',
      seq: 2,
      progress: {
        stage: 'planning',
        title: '',
        status: 'running',
        source: 'model',
        updated_at: '2026-12-18T12:01:02Z',
      },
    });
    await emitFrame(
      socket,
      makeProgressFrame({
        session_id: 'other-session',
        turn_id: 't1',
        seq: 3,
        progress: { title: 'Wrong session' },
      }),
    );
    const card = screen.getByRole('region', { name: 'Progress: Valid title' });
    expect(card).toBeInTheDocument();
    expect(
      screen.queryByRole('region', { name: 'Progress: Wrong session' }),
    ).not.toBeInTheDocument();
    expect(within(card).getByRole('timer')).toBeInTheDocument();
  });

  test('Should show a generating placeholder after only user_message before session and status frames arrive', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Early placeholder' });
    const socket = await openSession(user, session);

    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage(
        'u1',
        'user',
        'Build immediately',
        '2026-12-18T12:01:00Z',
      ),
    });
    // The session is still idle from the initial ready frame, but the
    // accepted turn must not leave a blank progress gap.
    expect(
      screen.getByText('Ready for your next message.'),
    ).toBeInTheDocument();
    const placeholder = screen.getByRole('region', {
      name: 'Progress: Working on your request…',
    });
    expect(within(placeholder).getByRole('timer')).toBeInTheDocument();
    expect(within(placeholder).queryByRole('list')).not.toBeInTheDocument();

    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 1,
        progress: {
          title: 'Started immediately',
          source: 'derived',
        },
      }),
    );
    const progressCard = screen.getByRole('region', {
      name: 'Progress: Started immediately',
    });
    expect(progressCard).toBe(placeholder);
  });

  test('Should synthesize a terminal fallback card for a placeholder-only turn with no progress frames', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Placeholder fallback' });
    const socket = await openSession(user, session);
    await startAcceptedTurn(socket);
    expect(
      screen.getByRole('region', {
        name: 'Progress: Working on your request…',
      }),
    ).toBeInTheDocument();

    await emitFrame(socket, {
      type: 'assistant_message',
      turn_id: 't1',
      message: makeMessage('a1', 'assistant', 'Finished without progress'),
    });
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'idle',
    });
    await emitFrame(socket, {
      type: 'session',
      session: makeSession({
        title: 'Placeholder fallback',
        status: 'idle',
      }),
    });

    const card = screen.getByRole('region', { name: 'Progress: Completed' });
    expect(within(card).getAllByText('Done').length).toBeGreaterThanOrEqual(1);
    expect(within(card).queryByRole('list')).not.toBeInTheDocument();
    expect(within(card).queryByRole('timer')).not.toBeInTheDocument();
    expect(card.querySelector('[class*="animate-spin"]')).toBeNull();
    expect(screen.getByText('Finished without progress')).toBeInTheDocument();
  });

  test('Should use the Progress card as the only waiting indicator and never show a standalone typing or ellipsis bubble', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Waiting app' });
    const socket = await openSession(user, session);
    const chat = screen.getByRole('region', { name: 'Session chat' });
    const expectNoTypingBubble = () => {
      expect(
        screen.queryByLabelText('Aether is working'),
      ).not.toBeInTheDocument();
      expect(screen.queryByText('Aether is working…')).not.toBeInTheDocument();
      expect(chat.querySelector('.animate-bounce')).toBeNull();
      expect(
        screen
          .queryAllByRole('status')
          .filter(
            (element) =>
              element.getAttribute('aria-label') === 'Aether is working',
          ),
      ).toHaveLength(0);
    };

    // Accepted turn before any session/status/progress frame: placeholder.
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Build it'),
    });
    let card = screen.getByRole('region', {
      name: 'Progress: Working on your request…',
    });
    expect(within(card).getByText('Starting')).toBeInTheDocument();
    expect(within(card).getByRole('timer')).toBeInTheDocument();
    expect(within(card).queryByRole('list')).not.toBeInTheDocument();
    expect(screen.getAllByRole('timer')).toHaveLength(1);
    expectNoTypingBubble();

    // Queued phase uses the queued placeholder as the only waiting indicator.
    await emitFrame(socket, {
      type: 'session',
      session: makeSession({ title: 'Waiting app', status: 'queued' }),
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'queued',
    });
    card = screen.getByRole('region', {
      name: 'Progress: Waiting for a generation slot…',
    });
    expect(
      within(card).getByText('Waiting for a free slot'),
    ).toBeInTheDocument();
    expect(within(card).getByRole('timer')).toBeInTheDocument();
    expect(screen.getAllByRole('timer')).toHaveLength(1);
    expectNoTypingBubble();

    // Generating placeholder before progress arrives.
    await emitFrame(socket, {
      type: 'session',
      session: makeSession({ title: 'Waiting app', status: 'generating' }),
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'generating',
    });
    card = screen.getByRole('region', {
      name: 'Progress: Working on your request…',
    });
    expect(within(card).getByText('Starting')).toBeInTheDocument();
    expectNoTypingBubble();

    // Running progress card with checklist shows Working + elapsed timer only.
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 1,
        progress: {
          stage: 'building',
          title: 'Building',
          plan: [{ id: 'build', label: 'Build', status: 'in_progress' }],
          source: 'model',
        },
      }),
    );
    card = screen.getByRole('region', { name: 'Progress: Building' });
    expect(within(card).getByText('Working')).toBeInTheDocument();
    expect(within(card).getByRole('timer')).toBeInTheDocument();
    expect(screen.getAllByRole('timer')).toHaveLength(1);
    expectNoTypingBubble();

    // Streaming assistant text renders normally without reviving a bubble.
    await emitFrame(socket, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'Here is ',
    });
    expect(
      await screen.findByRole('article', { name: 'Aether is responding' }),
    ).toMatchTextContent(/Here is/);
    expectNoTypingBubble();

    // Done phase: no timer and no typing/ellipsis bubble.
    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 2,
        progress: {
          stage: 'wrapping_up',
          title: 'Building',
          plan: [{ id: 'build', label: 'Build', status: 'done' }],
          status: 'done',
          source: 'model',
        },
      }),
    );
    await emitFrame(socket, {
      type: 'assistant_message',
      turn_id: 't1',
      message: makeMessage('a1', 'assistant', 'All done'),
    });
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'idle',
    });
    await emitFrame(socket, {
      type: 'session',
      session: makeSession({ title: 'Waiting app', status: 'idle' }),
    });
    card = screen.getByRole('region', { name: 'Progress: Building' });
    expect(within(card).getAllByText('Done').length).toBeGreaterThanOrEqual(1);
    expect(within(card).queryByRole('timer')).not.toBeInTheDocument();
    expect(screen.queryByRole('timer')).not.toBeInTheDocument();
    expectNoTypingBubble();
  });
});
