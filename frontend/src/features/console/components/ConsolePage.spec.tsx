import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import type { Message, Session } from '@/features/console/types';
import { createRoutes } from '@/routes';
import {
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeHistory,
  makeMessage,
  makeSession,
  messagesUrl,
  OTHER_SESSION_ID,
  publishedUrl,
  SESSION_ID,
  sessionsUrl,
  sessionUrl,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';

beforeEach(() => {
  installMockWebSocket();
});

function sessionHandlers(session: Session, messages: Message[] = []) {
  return [
    http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
    http.get(messagesUrl(session.id), () => HttpResponse.json({ messages })),
  ];
}

describe('Console page', () => {
  test('Should show a loading skeleton, then the empty console with welcome CTA', async () => {
    let resolveSessions: (() => void) | undefined;
    worker.use(
      http.get(sessionsUrl, async () => {
        await new Promise<void>((resolve) => {
          resolveSessions = resolve;
        });
        return HttpResponse.json({ sessions: [] });
      }),
    );
    renderRoutes(createRoutes, { route: '/' });

    expect(screen.getByText('Loading sessions…')).toBeInTheDocument();
    await waitFor(() => expect(resolveSessions).toBeDefined());

    await act(async () => {
      resolveSessions?.();
    });

    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Start a new session' }),
    ).toBeInTheDocument();
    expect(document.title).toBe('Aether console');
    expect(screen.queryByText(/Hello Marco/i)).not.toBeInTheDocument();
    expect(screen.queryByText('Subscriptions')).not.toBeInTheDocument();
  });

  test('Should show an error with retry when the session list fails', async () => {
    const user = userEvent.setup();
    let calls = 0;
    worker.use(
      http.get(sessionsUrl, () => {
        calls += 1;
        if (calls === 1) {
          return HttpResponse.json(
            {
              error: {
                code: 'internal_error',
                message: 'Database unavailable',
              },
            },
            { status: 500 },
          );
        }
        return HttpResponse.json({
          sessions: [makeSession({ title: 'Recovered session' })],
        });
      }),
    );
    renderRoutes(createRoutes, { route: '/' });
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    const main = screen.getByRole('main');

    expect(
      await within(sidebar).findByText('Could not load sessions'),
    ).toBeInTheDocument();
    expect(
      within(main).getByText('Could not load sessions'),
    ).toBeInTheDocument();
    expect(within(main).getByText(/unexpected error/i)).toBeInTheDocument();
    expect(screen.queryByText('No sessions yet')).not.toBeInTheDocument();

    await user.click(within(main).getByRole('button', { name: 'Retry' }));
    expect(
      await within(sidebar).findByText('Recovered session'),
    ).toBeInTheDocument();
    expect(
      within(sidebar).queryByText('Could not load sessions'),
    ).not.toBeInTheDocument();
    expect(
      within(main).queryByText('Could not load sessions'),
    ).not.toBeInTheDocument();
  });

  test('Should surface create-session errors in the sidebar and mobile main banner and allow retrying', async () => {
    const user = userEvent.setup();
    const created = makeSession({
      id: '77777777-7777-4777-8777-777777777777',
      title: 'New session',
    });
    let attempts = 0;
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [] })),
      http.post(sessionsUrl, () => {
        attempts += 1;
        if (attempts === 1) {
          return HttpResponse.json(
            {
              error: {
                code: 'internal_error',
                message: 'Could not initialize workspace.',
              },
            },
            { status: 500 },
          );
        }
        return HttpResponse.json(created, { status: 201 });
      }),
      ...sessionHandlers(created, []),
    );
    renderRoutes(createRoutes, { route: '/' });
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    const main = screen.getByRole('main');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Start a new session' }),
    );
    expect(
      await within(main).findByText('Could not create a session'),
    ).toBeInTheDocument();
    expect(within(main).getByText(/unexpected error/i)).toBeInTheDocument();
    expect(
      within(sidebar).getByText('Could not create a session'),
    ).toBeInTheDocument();
    expect(attempts).toBe(1);

    await user.click(
      screen.getByRole('button', { name: 'Start a new session' }),
    );
    expect(
      await screen.findByRole('heading', { level: 1, name: 'New session' }),
    ).toBeInTheDocument();
    expect(
      within(main).queryByText('Could not create a session'),
    ).not.toBeInTheDocument();
    expect(
      within(sidebar).queryByText('Could not create a session'),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await connectSocket(latestSocket(), created);
  });

  test('Should open the mobile drawer with focus management, trap, Escape/overlay close, and ARIA wiring', async () => {
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    await screen.findByText('No sessions yet');

    const openButton = screen.getByRole('button', { name: 'Open sessions' });
    expect(openButton).toHaveAttribute('aria-expanded', 'false');
    expect(openButton).not.toHaveAttribute('aria-controls');

    await user.click(openButton);
    const dialog = await screen.findByRole('dialog', { name: 'Sessions' });
    expect(openButton).toHaveAttribute('aria-expanded', 'true');
    expect(openButton).toHaveAttribute('aria-controls', 'sessions-drawer');
    expect(dialog).toHaveAttribute('id', 'sessions-drawer');

    const closeButton = within(dialog).getByRole('button', {
      name: 'Close sessions',
    });
    const newSessionInDrawer = within(dialog).getByRole('button', {
      name: 'New session',
    });
    expect(document.activeElement).toBe(closeButton);

    newSessionInDrawer.focus();
    expect(document.activeElement).toBe(newSessionInDrawer);
    await user.tab();
    expect(document.activeElement).toBe(closeButton);

    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Sessions' }),
      ).not.toBeInTheDocument(),
    );
    expect(document.activeElement).toBe(openButton);
    expect(openButton).toHaveAttribute('aria-expanded', 'false');
    expect(openButton).not.toHaveAttribute('aria-controls');

    await user.click(openButton);
    await screen.findByRole('dialog', { name: 'Sessions' });
    await user.click(
      screen.getByRole('button', { name: 'Close sessions overlay' }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Sessions' }),
      ).not.toBeInTheDocument(),
    );
    expect(document.activeElement).toBe(openButton);
  });

  test('Should select a session from the mobile drawer and close it', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Drawer session' });
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
      ...sessionHandlers(session, makeHistory()),
    );
    renderRoutes(createRoutes, { route: '/' });
    await screen.findByText('Drawer session');

    const openButton = screen.getByRole('button', { name: 'Open sessions' });
    await user.click(openButton);
    const dialog = await screen.findByRole('dialog', { name: 'Sessions' });
    await user.click(
      within(dialog).getByRole('button', { name: /^Drawer session/ }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Sessions' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      await screen.findByRole('heading', { level: 1, name: 'Drawer session' }),
    ).toBeInTheDocument();
    expect(document.activeElement).toBe(openButton);
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await connectSocket(latestSocket(), session);
  });

  test('Should create a session with POST {} and open its chat', async () => {
    const user = userEvent.setup();
    const created = makeSession({
      id: '33333333-3333-4333-8333-333333333333',
      title: 'New session',
    });
    let postedBody: unknown = null;
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [] })),
      http.post(sessionsUrl, async ({ request }) => {
        postedBody = await request.text();
        return HttpResponse.json(created, { status: 201 });
      }),
      ...sessionHandlers(created, []),
    );
    renderRoutes(createRoutes, { route: '/' });

    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'New session' }));

    expect(
      await screen.findByRole('heading', { level: 1, name: 'New session' }),
    ).toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = latestSocket();
    expect(socket.url).toBe(
      `ws://${location.host}/api/sessions/${created.id}/ws`,
    );
    expect(postedBody).toBe('{}');

    await connectSocket(socket, created);
    expect(await screen.findByText('Connected')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
  });

  test('Should list sessions with all statuses and published indicators, and open a selected chat', async () => {
    const user = userEvent.setup();
    const published = makeSession({
      id: SESSION_ID,
      title: 'Published shop',
      published_url: publishedUrl(SESSION_ID),
      published_at: '2026-12-18T12:05:00Z',
    });
    const queued = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Queued app',
      status: 'queued',
      updated_at: '2026-12-18T12:04:00Z',
    });
    const generating = makeSession({
      id: '44444444-4444-4444-8444-444444444444',
      title: 'Generating app',
      status: 'generating',
      updated_at: '2026-12-18T12:03:00Z',
    });
    const publishing = makeSession({
      id: '55555555-5555-4555-8555-555555555555',
      title: 'Publishing app',
      status: 'publishing',
      updated_at: '2026-12-18T12:02:00Z',
    });
    const failed = makeSession({
      id: '66666666-6666-4666-8666-666666666666',
      title: 'Failed app',
      status: 'failed',
      last_error: 'Build failed',
      updated_at: '2026-12-18T12:01:00Z',
    });
    const history = makeHistory();

    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({
          sessions: [published, queued, generating, publishing, failed],
        }),
      ),
      ...sessionHandlers(published, history),
    );
    renderRoutes(createRoutes, { route: '/' });

    const nav = await screen.findByRole('navigation', { name: 'Sessions' });
    expect(within(nav).getByText('Published shop')).toBeInTheDocument();
    expect(within(nav).getByText('Idle')).toBeInTheDocument();
    expect(within(nav).getByText('Queued')).toBeInTheDocument();
    expect(within(nav).getByText('Generating')).toBeInTheDocument();
    expect(within(nav).getByText('Publishing')).toBeInTheDocument();
    expect(within(nav).getByText('Failed')).toBeInTheDocument();
    expect(within(nav).getByText('Published')).toBeInTheDocument();

    const publishedLink = within(nav).getByRole('link', {
      name: 'Open published site for Published shop',
    });
    expect(publishedLink).toHaveAttribute('href', publishedUrl(SESSION_ID));
    expect(publishedLink).toHaveAttribute('target', '_blank');
    expect(publishedLink).toHaveAttribute('rel', 'noopener noreferrer');

    await user.click(
      within(nav).getByRole('button', { name: /^Published shop/ }),
    );

    expect(
      await screen.findByRole('heading', { level: 1, name: 'Published shop' }),
    ).toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances.length).toBe(1));
    const socket = latestSocket();
    expect(socket.url).toBe(
      `ws://${location.host}/api/sessions/${SESSION_ID}/ws`,
    );
    await connectSocket(socket, published);

    const chat = screen.getByRole('region', { name: 'Session chat' });
    const articles = await within(chat).findAllByRole('article');
    expect(
      articles.map((article) => article.getAttribute('aria-label')),
    ).toEqual(['Your message', 'Aether message']);
    expect(articles[0]).toMatchTextContent(/Build a coffee shop landing page/);
    expect(articles[1]).toMatchTextContent(/I built a coffee shop page\./);
  });

  test('Should send messages, show queued/generating/streaming statuses, replace streaming with the final message, and handle error frames', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Coffee shop' });
    const history = [
      makeMessage('u0', 'user', 'Old message'),
      makeMessage('a0', 'assistant', 'Old reply'),
    ];

    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
      ...sessionHandlers(session, history),
    );
    renderRoutes(createRoutes, { route: '/' });

    await user.click(
      await screen.findByRole('button', { name: /^Coffee shop/ }),
    );
    await waitFor(() => expect(MockWebSocket.instances.length).toBe(1));
    const socket = latestSocket();

    const chat = await screen.findByRole('region', { name: 'Session chat' });
    expect(within(chat).getByText('Connecting…')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();

    await connectSocket(socket, session);
    expect(await screen.findByText('Connected')).toBeInTheDocument();
    const textbox = screen.getByRole('textbox', { name: 'Message' });
    expect(textbox).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();

    await user.type(textbox, '   ');
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    await user.clear(textbox);

    await user.type(textbox, 'Build a café');
    await user.keyboard('{Shift>}{Enter}{/Shift}');
    await user.type(textbox, 'with a menu');
    expect(textbox).toHaveValue('Build a café\nwith a menu');
    await user.keyboard('{Enter}');

    expect(socket.parseSent()).toContainEqual({
      type: 'user_message',
      text: 'Build a café\nwith a menu',
    });
    expect(textbox).toBeDisabled();

    const userMessage = makeMessage(
      'u1',
      'user',
      'Build a café\nwith a menu',
      '2026-12-18T12:02:00Z',
    );
    const generatingSession = makeSession({
      title: 'Build a café',
      status: 'generating',
      updated_at: '2026-12-18T12:02:01Z',
    });
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: userMessage,
    });
    expect(
      await screen.findByText(/Build a café\s+with a menu/),
    ).toBeInTheDocument();

    await emitFrame(socket, { type: 'session', session: generatingSession });
    expect(
      await screen.findByRole('heading', { level: 1, name: 'Build a café' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText('Generating — Aether is building your site.'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeEnabled();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();
    // The Progress placeholder card is the only waiting indicator; the old
    // standalone typing/ellipsis bubble is gone.
    expect(
      screen.getByRole('region', {
        name: 'Progress: Working on your request…',
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByLabelText('Aether is working'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Aether is working…')).not.toBeInTheDocument();
    expect(chat.querySelector('.animate-bounce')).toBeNull();

    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'queued',
    });
    expect(
      await screen.findByText('Queued — waiting for a free generation slot.'),
    ).toBeInTheDocument();

    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'generating',
    });
    expect(
      await screen.findByText('Generating — Aether is building your site.'),
    ).toBeInTheDocument();

    await emitFrame(socket, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'Here is ',
    });
    await emitFrame(socket, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'your site.',
    });
    const streaming = await screen.findByRole('article', {
      name: 'Aether is responding',
    });
    expect(streaming).toMatchTextContent(/Here is your site\./);

    await emitFrame(socket, {
      type: 'assistant_message',
      turn_id: 't1',
      message: makeMessage(
        'a1',
        'assistant',
        'Here is your final site.',
        '2026-12-18T12:03:00Z',
      ),
    });
    expect(
      await screen.findByText('Here is your final site.'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('article', { name: 'Aether is responding' }),
    ).not.toBeInTheDocument();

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
        title: 'Build a café',
        status: 'idle',
        updated_at: '2026-12-18T12:03:01Z',
      }),
    });

    expect(
      await screen.findByText('Ready for your next message.'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Cancel' }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Publish' })).toBeEnabled();
    expect(
      screen.queryByLabelText('Aether is working'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Aether is working…')).not.toBeInTheDocument();
    expect(chat.querySelector('.animate-bounce')).toBeNull();

    const messages = within(chat).getAllByRole('article');
    expect(messages).toHaveLength(4);
    expect(messages[2]).toMatchTextContent(/Build a café with a menu/);
    expect(messages[3]).toMatchTextContent(/Here is your final site\./);

    await emitFrame(socket, {
      type: 'error',
      code: 'invalid_request',
      message: 'Message text is required.',
    });
    expect(
      await screen.findByText('Message text is required.'),
    ).toBeInTheDocument();
    expect(screen.getByText('Connected')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();

    await user.click(screen.getByRole('button', { name: 'Dismiss error' }));
    expect(
      screen.queryByText('Message text is required.'),
    ).not.toBeInTheDocument();
  });

  test('Should cancel an active turn best-effort without creating a fake assistant row', async () => {
    const user = userEvent.setup();
    const session = makeSession({ status: 'generating', title: 'Running app' });
    const history = [makeMessage('u1', 'user', 'Make a portfolio')];

    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
      ...sessionHandlers(session, history),
    );
    renderRoutes(createRoutes, { route: '/' });

    await user.click(
      await screen.findByRole('button', { name: /^Running app/ }),
    );
    await waitFor(() => expect(MockWebSocket.instances.length).toBe(1));
    const socket = latestSocket();
    await connectSocket(socket, session);

    const cancel = await screen.findByRole('button', { name: 'Cancel' });
    expect(cancel).toBeEnabled();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();

    await user.click(cancel);
    expect(socket.parseSent()).toContainEqual({ type: 'cancel' });
    expect(screen.getByRole('button', { name: 'Cancelling…' })).toBeDisabled();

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
      session: makeSession({ status: 'idle', title: 'Running app' }),
    });

    expect(
      await screen.findByText('Ready for your next message.'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: /Cancel/ }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
    expect(screen.getAllByRole('article')).toHaveLength(1);
  });

  test('Should surface a failed turn and keep the chat usable', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Flaky app' });

    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
      ...sessionHandlers(session, []),
    );
    renderRoutes(createRoutes, { route: '/' });

    await user.click(await screen.findByRole('button', { name: /^Flaky app/ }));
    await waitFor(() => expect(MockWebSocket.instances.length).toBe(1));
    const socket = latestSocket();
    await connectSocket(socket, session);

    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Build a dashboard'),
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'generating',
    });
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'error',
      error: { code: 'model_error', message: 'Model timed out' },
    });
    await emitFrame(socket, {
      type: 'session',
      session: makeSession({
        title: 'Flaky app',
        status: 'failed',
        last_error: 'Model timed out',
      }),
    });

    expect(await screen.findByText('Last action failed')).toBeInTheDocument();
    expect(screen.getByText('Model timed out')).toBeInTheDocument();
    const chat = screen.getByRole('region', { name: 'Session chat' });
    expect(within(chat).getByText('Failed')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Publish' })).toBeEnabled();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
    expect(screen.getAllByRole('article')).toHaveLength(1);

    const textbox = screen.getByRole('textbox', { name: 'Message' });
    await user.type(textbox, 'Try again');
    await user.keyboard('{Enter}');
    expect(socket.parseSent()).toContainEqual({
      type: 'user_message',
      text: 'Try again',
    });
  });
});
