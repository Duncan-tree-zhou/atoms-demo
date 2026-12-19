import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { createRoutes } from '@/routes';
import {
  closeSocketFromServer,
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeHistory,
  makeMessage,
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

beforeEach(() => {
  installMockWebSocket();
});

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: ReturnType<typeof makeSession>,
  socketCount = 1,
) {
  renderRoutes(createRoutes, { route: '/' });
  await user.click(
    await screen.findByRole('button', {
      name: new RegExp(`^${session.title}`, 'i'),
    }),
  );
  await waitFor(() =>
    expect(MockWebSocket.instances).toHaveLength(socketCount),
  );
  const socket = latestSocket();
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return socket;
}

describe('Reconnect and race safety', () => {
  test('Should reconnect, refetch session and messages, restore status and avoid duplicate messages', async () => {
    const user = userEvent.setup();
    let session = makeSession({ title: 'Reconnect app' });
    let messages = makeHistory();
    let sessionFetches = 0;
    let messageFetches = 0;

    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
      http.get(sessionUrl(SESSION_ID), () => {
        sessionFetches += 1;
        return HttpResponse.json(session);
      }),
      http.get(messagesUrl(SESSION_ID), () => {
        messageFetches += 1;
        return HttpResponse.json({ messages });
      }),
    );

    const first = await openSession(user, session);
    const chat = screen.getByRole('region', { name: 'Session chat' });
    expect(await within(chat).findAllByRole('article')).toHaveLength(2);

    session = makeSession({
      title: 'Reconnect app',
      status: 'failed',
      last_error: 'Recovered last error',
      updated_at: '2026-12-18T12:10:00Z',
    });
    messages = [
      ...messages,
      makeMessage('a2', 'assistant', 'Recovered reply', '2026-12-18T12:09:00Z'),
    ];
    const fetchesBefore = sessionFetches;
    const messageFetchesBefore = messageFetches;

    await closeSocketFromServer(first);
    expect(await screen.findByText('Reconnecting…')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();

    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2), {
      timeout: 1500,
    });
    const second = latestSocket();
    expect(second.url).toBe(first.url);
    expect(sessionFetches).toBeGreaterThan(fetchesBefore);
    expect(second).not.toBe(first);

    await connectSocket(second, session);
    expect(await screen.findByText('Recovered reply')).toBeInTheDocument();
    expect(await screen.findByText('Recovered last error')).toBeInTheDocument();
    await waitFor(() =>
      expect(messageFetches).toBeGreaterThan(messageFetchesBefore),
    );

    expect(await screen.findByText('Connected')).toBeInTheDocument();
    expect(within(chat).getByText('Failed')).toBeInTheDocument();
    const articles = within(chat).getAllByRole('article');
    expect(articles).toHaveLength(3);
    expect(articles[2]).toMatchTextContent(/Recovered reply/);
    expect(
      within(chat).getAllByText('I built a coffee shop page.'),
    ).toHaveLength(1);
  });

  test('Should ignore a stale reconnect session refresh that resolves after WS turn completion', async () => {
    const user = userEvent.setup();
    const generatingSession = makeSession({
      title: 'Reconnect race',
      status: 'generating',
      updated_at: '2026-12-18T12:00:00Z',
    });
    const idleSession = makeSession({
      title: 'Reconnect race',
      status: 'idle',
      updated_at: '2026-12-18T12:05:00Z',
    });
    let sessionCalls = 0;
    let releaseStaleRefresh: (() => void) | undefined;
    let staleRefreshStarted = false;
    let staleRefreshReturned = false;

    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [generatingSession] }),
      ),
      http.get(sessionUrl(SESSION_ID), async () => {
        sessionCalls += 1;
        if (sessionCalls <= 2) {
          return HttpResponse.json(generatingSession);
        }
        staleRefreshStarted = true;
        await new Promise<void>((resolve) => {
          releaseStaleRefresh = resolve;
        });
        staleRefreshReturned = true;
        // Deliberately use a timestamp equal to the newer WS snapshot so this
        // proves the WS-epoch guard, not only the updated_at comparison.
        return HttpResponse.json({
          ...generatingSession,
          updated_at: idleSession.updated_at,
        });
      }),
      http.get(messagesUrl(SESSION_ID), () =>
        HttpResponse.json({
          messages: [makeMessage('u1', 'user', 'Build a race')],
        }),
      ),
    );

    const first = await openSession(user, generatingSession);
    expect(
      await screen.findByText('Generating — Aether is building your site.'),
    ).toBeInTheDocument();

    await closeSocketFromServer(first);
    expect(await screen.findByText('Reconnecting…')).toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2), {
      timeout: 1500,
    });
    const second = latestSocket();
    await connectSocket(second, generatingSession);
    await waitFor(() => expect(staleRefreshStarted).toBe(true));

    await emitFrame(second, {
      type: 'assistant_message',
      turn_id: 't1',
      message: makeMessage(
        'a1',
        'assistant',
        'Finished after reconnect',
        '2026-12-18T12:05:00Z',
      ),
    });
    await emitFrame(second, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    await emitFrame(second, { type: 'session', session: idleSession });
    await emitFrame(second, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'idle',
    });

    expect(
      await screen.findByText('Ready for your next message.'),
    ).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
    expect(
      screen.queryByRole('button', { name: /Cancel/ }),
    ).not.toBeInTheDocument();

    await act(async () => {
      releaseStaleRefresh?.();
    });
    await waitFor(() => expect(staleRefreshReturned).toBe(true));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 40));
    });

    expect(
      screen.getByText('Ready for your next message.'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('Generating — Aether is building your site.'),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
    expect(
      screen.queryByRole('button', { name: /Cancel/ }),
    ).not.toBeInTheDocument();
    const chat = screen.getByRole('region', { name: 'Session chat' });
    expect(within(chat).getByText('Idle')).toBeInTheDocument();
    expect(sessionCalls).toBeGreaterThanOrEqual(3);
  });

  test('Should not let a stale session list refresh overwrite newer sidebar WS patches or order', async () => {
    const user = userEvent.setup();
    const sessionAOld = makeSession({
      id: SESSION_ID,
      title: 'Old A',
      status: 'generating',
      updated_at: '2026-12-18T12:00:00Z',
    });
    const sessionB = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Session B',
      status: 'idle',
      updated_at: '2026-12-18T12:05:00Z',
    });
    let listCalls = 0;
    let releaseStaleList: (() => void) | undefined;
    let staleListStarted = false;

    worker.use(
      http.get(sessionsUrl, async () => {
        listCalls += 1;
        if (listCalls === 1) {
          return HttpResponse.json({ sessions: [sessionB, sessionAOld] });
        }
        staleListStarted = true;
        await new Promise<void>((resolve) => {
          releaseStaleList = resolve;
        });
        return HttpResponse.json({ sessions: [sessionB, sessionAOld] });
      }),
      http.get(sessionUrl(SESSION_ID), () => HttpResponse.json(sessionAOld)),
      http.get(messagesUrl(SESSION_ID), () =>
        HttpResponse.json({ messages: [] }),
      ),
    );

    renderRoutes(createRoutes, { route: '/' });
    const nav = await screen.findByRole('navigation', { name: 'Sessions' });
    const rowTitles = () =>
      within(nav)
        .getAllByRole('button')
        .filter((button) => (button.textContent ?? '').trim() !== '')
        .map((button) => button.textContent ?? '');
    expect(rowTitles()[0]).toContain('Session B');
    expect(rowTitles()[1]).toContain('Old A');

    await user.click(within(nav).getByRole('button', { name: /^Old A/ }));
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = latestSocket();
    await connectSocket(socket, sessionAOld);

    await act(async () => {
      window.dispatchEvent(new Event('focus'));
    });
    await waitFor(() => expect(staleListStarted).toBe(true));

    const sessionANew = makeSession({
      id: SESSION_ID,
      title: 'New A',
      status: 'idle',
      updated_at: '2026-12-18T12:10:00Z',
    });
    await emitFrame(socket, { type: 'session', session: sessionANew });
    await waitFor(() => expect(rowTitles()[0]).toContain('New A'));
    expect(within(nav).getByText('New A')).toBeInTheDocument();

    await act(async () => {
      releaseStaleList?.();
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 40));
    });

    expect(listCalls).toBeGreaterThanOrEqual(2);
    expect(within(nav).getByText('New A')).toBeInTheDocument();
    expect(within(nav).queryByText('Old A')).not.toBeInTheDocument();
    expect(rowTitles()[0]).toContain('New A');
    expect(rowTitles()[1]).toContain('Session B');
    expect(within(nav).getAllByText('Idle').length).toBeGreaterThanOrEqual(2);
  });

  test('Should stop reconnecting and remove a vanished session after a 404 on reconnect', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Vanishing app' });
    let gone = false;
    let sessionFetches = 0;

    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
      http.get(sessionUrl(SESSION_ID), () => {
        sessionFetches += 1;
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
      http.get(messagesUrl(SESSION_ID), () =>
        HttpResponse.json({ messages: [] }),
      ),
    );

    const first = await openSession(user, session);
    gone = true;
    await closeSocketFromServer(first);

    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Start a new session' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: /^Vanishing app/ }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Session unavailable')).not.toBeInTheDocument();
    expect(sessionFetches).toBeGreaterThanOrEqual(2);

    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 120));
    });
    expect(MockWebSocket.instances).toHaveLength(1);
  });

  test('Should close the old socket and ignore stale events when switching sessions', async () => {
    const user = userEvent.setup();
    const firstSession = makeSession({
      id: SESSION_ID,
      title: 'First app',
    });
    const secondSession = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Second app',
    });

    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [firstSession, secondSession] }),
      ),
      http.get(sessionUrl(SESSION_ID), () => HttpResponse.json(firstSession)),
      http.get(messagesUrl(SESSION_ID), () =>
        HttpResponse.json({
          messages: [makeMessage('u1', 'user', 'First app history')],
        }),
      ),
      http.get(sessionUrl(OTHER_SESSION_ID), () =>
        HttpResponse.json(secondSession),
      ),
      http.get(messagesUrl(OTHER_SESSION_ID), () =>
        HttpResponse.json({
          messages: [makeMessage('u2', 'user', 'Second app history')],
        }),
      ),
    );

    const firstSocket = await openSession(user, firstSession);
    expect(await screen.findByText('First app history')).toBeInTheDocument();

    const nav = screen.getByRole('navigation', { name: 'Sessions' });
    await user.click(within(nav).getByRole('button', { name: /^Second app/ }));

    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    expect(firstSocket.closedByClient).toBe(true);
    const secondSocket = latestSocket();
    expect(secondSocket.url).toBe(
      `ws://${location.host}/api/sessions/${OTHER_SESSION_ID}/ws`,
    );
    await connectSocket(secondSocket, secondSession);
    expect(
      await screen.findByRole('heading', { level: 1, name: 'Second app' }),
    ).toBeInTheDocument();
    expect(await screen.findByText('Second app history')).toBeInTheDocument();
    expect(screen.queryByText('First app history')).not.toBeInTheDocument();

    await act(async () => {
      firstSocket.emit({
        type: 'user_message',
        turn_id: 'stale-turn',
        message: makeMessage('stale', 'user', 'Stale leak'),
      });
      firstSocket.emit({
        type: 'session',
        session: makeSession({
          id: OTHER_SESSION_ID,
          title: 'Hijacked title',
        }),
      });
      firstSocket.serverClose();
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 60));
    });

    expect(screen.queryByText('Stale leak')).not.toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 1, name: 'Second app' }),
    ).toBeInTheDocument();
    expect(MockWebSocket.instances).toHaveLength(2);
  });

  test('Should ignore a stale session load when switching before the first load finishes', async () => {
    const user = userEvent.setup();
    const slow = makeSession({ id: SESSION_ID, title: 'Slow first' });
    const fast = makeSession({ id: OTHER_SESSION_ID, title: 'Fast second' });
    let releaseSlow: (() => void) | undefined;
    let slowStarted = false;
    const slowGate = new Promise<void>((resolve) => {
      releaseSlow = resolve;
    });

    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [slow, fast] }),
      ),
      http.get(sessionUrl(SESSION_ID), async () => {
        slowStarted = true;
        await slowGate;
        return HttpResponse.json(slow);
      }),
      http.get(messagesUrl(SESSION_ID), async () => {
        await slowGate;
        return HttpResponse.json({
          messages: [makeMessage('u1', 'user', 'Slow first history')],
        });
      }),
      http.get(sessionUrl(OTHER_SESSION_ID), () => HttpResponse.json(fast)),
      http.get(messagesUrl(OTHER_SESSION_ID), () =>
        HttpResponse.json({
          messages: [makeMessage('u2', 'user', 'Fast second history')],
        }),
      ),
    );

    renderRoutes(createRoutes, { route: '/' });
    const nav = await screen.findByRole('navigation', { name: 'Sessions' });
    await user.click(within(nav).getByRole('button', { name: /^Slow first/ }));
    await waitFor(() => expect(slowStarted).toBe(true));

    await user.click(within(nav).getByRole('button', { name: /^Fast second/ }));
    expect(await screen.findByText('Fast second history')).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 1, name: 'Fast second' }),
    ).toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = latestSocket();
    expect(socket.url).toBe(
      `ws://${location.host}/api/sessions/${OTHER_SESSION_ID}/ws`,
    );
    await connectSocket(socket, fast);
    expect(screen.getByText('Fast second history')).toBeInTheDocument();

    await act(async () => {
      releaseSlow?.();
      await new Promise((resolve) => setTimeout(resolve, 40));
    });

    expect(screen.queryByText('Slow first history')).not.toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 1, name: 'Fast second' }),
    ).toBeInTheDocument();
    expect(MockWebSocket.instances).toHaveLength(1);
  });

  test('Should poll the session list while a session is active and stop after idle', async () => {
    let listCalls = 0;
    let sessions = [makeSession({ title: 'Active app', status: 'generating' })];
    worker.use(
      http.get(sessionsUrl, () => {
        listCalls += 1;
        return HttpResponse.json({ sessions });
      }),
    );

    renderRoutes(createRoutes, { route: '/' });
    expect(await screen.findByText('Active app')).toBeInTheDocument();

    sessions = [makeSession({ title: 'Updated by poll', status: 'idle' })];
    expect(
      await screen.findByText('Updated by poll', {}, { timeout: 1500 }),
    ).toBeInTheDocument();
    expect(listCalls).toBeGreaterThanOrEqual(2);

    const callsAfterIdle = listCalls;
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 120));
    });
    expect(listCalls).toBe(callsAfterIdle);
  });

  test('Should poll the session list while a session is deleting and stop after delete_ready', async () => {
    let listCalls = 0;
    let sessions = [makeSession({ title: 'Deleting app', status: 'deleting' })];
    worker.use(
      http.get(sessionsUrl, () => {
        listCalls += 1;
        return HttpResponse.json({ sessions });
      }),
    );

    renderRoutes(createRoutes, { route: '/' });
    expect(await screen.findByText('Deleting app')).toBeInTheDocument();

    sessions = [
      makeSession({ title: 'Ready to delete app', status: 'delete_ready' }),
    ];
    expect(
      await screen.findByText('Ready to delete app', {}, { timeout: 1500 }),
    ).toBeInTheDocument();
    expect(listCalls).toBeGreaterThanOrEqual(2);

    const callsAfterReady = listCalls;
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 120));
    });
    expect(listCalls).toBe(callsAfterReady);
  });

  test('Should clear the polling timer on unmount', async () => {
    let listCalls = 0;
    const session = makeSession({ title: 'Long running', status: 'queued' });
    worker.use(
      http.get(sessionsUrl, () => {
        listCalls += 1;
        return HttpResponse.json({ sessions: [session] });
      }),
    );

    const view = renderRoutes(createRoutes, { route: '/' });
    expect(await screen.findByText('Long running')).toBeInTheDocument();
    await waitFor(() => expect(listCalls).toBeGreaterThanOrEqual(2), {
      timeout: 1500,
    });

    view.unmount();
    const callsAtUnmount = listCalls;
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 120));
    });
    expect(listCalls).toBe(callsAtUnmount);
  });

  test('Should refresh the session list on window focus', async () => {
    let sessions = [makeSession({ title: 'Focus old', status: 'idle' })];
    worker.use(http.get(sessionsUrl, () => HttpResponse.json({ sessions })));

    renderRoutes(createRoutes, { route: '/' });
    expect(await screen.findByText('Focus old')).toBeInTheDocument();

    sessions = [makeSession({ title: 'Focus new', status: 'idle' })];
    await act(async () => {
      window.dispatchEvent(new Event('focus'));
    });
    expect(await screen.findByText('Focus new')).toBeInTheDocument();
    expect(screen.queryByText('Focus old')).not.toBeInTheDocument();
  });
});
