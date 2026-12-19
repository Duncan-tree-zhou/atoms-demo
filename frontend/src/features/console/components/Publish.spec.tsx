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
  publishedUrl,
  publishUrl,
  SESSION_ID,
  sessionsUrl,
  sessionUrl,
  stubClipboard,
  worker,
} from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

beforeEach(() => {
  installMockWebSocket();
});

function sessionHandlers(session: Session, messages: Message[]) {
  return [
    http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
    http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
    http.get(messagesUrl(session.id), () => HttpResponse.json({ messages })),
  ];
}

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: Session,
  messages: Message[] = makeHistory(),
) {
  worker.use(...sessionHandlers(session, messages));
  renderRoutes(createRoutes, { route: '/' });
  await user.click(
    await screen.findByRole('button', {
      name: new RegExp(`^${session.title}`, 'i'),
    }),
  );
  await waitFor(() => expect(latestSocket).not.toThrow());
  const socket = latestSocket();
  await connectSocket(socket, session);
  await screen.findByText('Connected');
  return socket;
}

describe('Manual publish flow', () => {
  test('Should publish, show publishing feedback, then show the published link with copy affordance', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Publishable app' });
    let publishCalls = 0;
    let requestBody: string | null = null;
    worker.use(
      http.post(publishUrl(session.id), async ({ request }) => {
        publishCalls += 1;
        requestBody = await request.text();
        return HttpResponse.json(
          {
            ...session,
            status: 'publishing',
            updated_at: '2026-12-18T12:05:00Z',
          },
          { status: 202 },
        );
      }),
    );
    const socket = await openSession(user, session);

    const chat = screen.getByRole('region', { name: 'Session chat' });
    const publishButton = within(chat).getByRole('button', {
      name: 'Publish',
    });
    expect(publishButton).toBeEnabled();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();

    await user.click(publishButton);

    await waitFor(() => {
      expect(publishCalls).toBe(1);
      expect(requestBody).toBe('');
    });
    expect(
      await within(chat).findByText(
        'Publishing — building and uploading your site.',
      ),
    ).toBeInTheDocument();
    expect(
      within(chat).queryByRole('button', { name: 'Publish' }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();

    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'publishing',
    });
    await emitFrame(socket, {
      type: 'session',
      session: {
        ...session,
        status: 'publishing',
        updated_at: '2026-12-18T12:05:01Z',
      },
    });

    const url = publishedUrl(SESSION_ID);
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockResolvedValue();
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);

    await emitFrame(socket, {
      type: 'published',
      session_id: SESSION_ID,
      published_url: url,
      published_at: '2026-12-18T12:06:00Z',
    });
    await emitFrame(socket, {
      type: 'session',
      session: {
        ...session,
        status: 'idle',
        published_url: url,
        published_at: '2026-12-18T12:06:00Z',
        updated_at: '2026-12-18T12:06:00Z',
      },
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'idle',
    });

    const panel = await within(chat).findByRole('region', {
      name: 'Published site',
    });
    const link = within(panel).getByRole('link');
    expect(link.textContent).toContain(url);
    expect(link).toHaveAttribute('href', url);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');

    await user.click(
      within(panel).getByRole('button', { name: 'Copy published URL' }),
    );
    expect(writeText).toHaveBeenCalledExactlyOnceWith(url);
    expect(await within(panel).findByText('Copied')).toBeInTheDocument();
    expect(
      within(panel).getByText('Link copied to clipboard.'),
    ).toBeInTheDocument();

    expect(
      within(chat).getByText('Ready for your next message.'),
    ).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
    expect(within(chat).getByRole('button', { name: 'Publish' })).toBeEnabled();

    const nav = screen.getByRole('navigation', { name: 'Sessions' });
    expect(within(nav).getByText('Published')).toBeInTheDocument();
    expect(
      within(nav).getByRole('link', {
        name: `Open published site for ${session.title}`,
      }),
    ).toHaveAttribute('href', url);
  });

  test('Should not let a stale publish 202 response overwrite newer published/status WS frames', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Fast publish app' });
    let releasePublishResponse: (() => void) | undefined;
    let publishStarted = false;
    let publishReturned = false;

    worker.use(
      http.post(publishUrl(session.id), async () => {
        publishStarted = true;
        await new Promise<void>((resolve) => {
          releasePublishResponse = resolve;
        });
        publishReturned = true;
        // Deliberately equal updated_at with no published_url: this proves the
        // WS-epoch guard, not only the updated_at comparison.
        return HttpResponse.json(
          {
            ...session,
            status: 'publishing',
            updated_at: '2026-12-18T12:06:00Z',
          },
          { status: 202 },
        );
      }),
    );

    const socket = await openSession(user, session);
    const chat = screen.getByRole('region', { name: 'Session chat' });
    await user.click(within(chat).getByRole('button', { name: 'Publish' }));
    await waitFor(() => expect(publishStarted).toBe(true));

    const url = publishedUrl(SESSION_ID);
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'publishing',
    });
    await emitFrame(socket, {
      type: 'session',
      session: { ...session, status: 'publishing' },
    });
    await emitFrame(socket, {
      type: 'published',
      session_id: SESSION_ID,
      published_url: url,
      published_at: '2026-12-18T12:06:00Z',
    });
    await emitFrame(socket, {
      type: 'session',
      session: {
        ...session,
        status: 'idle',
        published_url: url,
        published_at: '2026-12-18T12:06:00Z',
        updated_at: '2026-12-18T12:06:00Z',
      },
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'idle',
    });

    expect(
      await screen.findByText('Ready for your next message.'),
    ).toBeInTheDocument();
    const panel = within(chat).getByRole('region', { name: 'Published site' });
    expect(within(panel).getByRole('link')).toHaveAttribute('href', url);
    expect(within(chat).getByRole('button', { name: 'Publish' })).toBeEnabled();

    await act(async () => {
      releasePublishResponse?.();
    });
    await waitFor(() => expect(publishReturned).toBe(true));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 40));
    });

    expect(
      screen.getByText('Ready for your next message.'),
    ).toBeInTheDocument();
    expect(
      within(chat).queryByText(
        'Publishing — building and uploading your site.',
      ),
    ).not.toBeInTheDocument();
    const panelAfter = within(chat).getByRole('region', {
      name: 'Published site',
    });
    expect(within(panelAfter).getByRole('link')).toHaveAttribute('href', url);
    expect(within(chat).getByRole('button', { name: 'Publish' })).toBeEnabled();
    expect(within(chat).getByText('Idle')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
  });

  test('Should keep the previous published URL and the chat when a later publish fails', async () => {
    const user = userEvent.setup();
    const previousUrl = publishedUrl(SESSION_ID);
    const session = makeSession({
      title: 'Republishing app',
      published_url: previousUrl,
      published_at: '2026-12-18T11:00:00Z',
    });
    const history = makeHistory();
    worker.use(
      http.post(publishUrl(session.id), () =>
        HttpResponse.json(
          {
            ...session,
            status: 'publishing',
            updated_at: '2026-12-18T12:05:00Z',
          },
          { status: 202 },
        ),
      ),
    );
    const socket = await openSession(user, session, history);

    const chat = screen.getByRole('region', { name: 'Session chat' });
    await user.click(within(chat).getByRole('button', { name: 'Publish' }));

    expect(
      await within(chat).findByText(
        'Publishing — building and uploading your site.',
      ),
    ).toBeInTheDocument();

    await emitFrame(socket, {
      type: 'session',
      session: {
        ...session,
        status: 'failed',
        last_error: 'Build failed: missing index.html',
        updated_at: '2026-12-18T12:07:00Z',
      },
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'failed',
    });

    expect(await screen.findByText('Last action failed')).toBeInTheDocument();
    expect(
      screen.getByText('Build failed: missing index.html'),
    ).toBeInTheDocument();
    expect(within(chat).getByText('Failed')).toBeInTheDocument();
    expect(
      within(chat).getByText('Build failed: missing index.html'),
    ).toBeInTheDocument();

    const panel = within(chat).getByRole('region', {
      name: 'Published site',
    });
    expect(within(panel).getByRole('link')).toHaveAttribute(
      'href',
      previousUrl,
    );

    expect(within(chat).getByRole('button', { name: 'Publish' })).toBeEnabled();
    const textbox = screen.getByRole('textbox', { name: 'Message' });
    expect(textbox).toBeEnabled();
    await user.type(textbox, 'Fix it');
    await user.keyboard('{Enter}');
    expect(socket.parseSent()).toContainEqual({
      type: 'user_message',
      text: 'Fix it',
    });
    expect(screen.getAllByRole('article')).toHaveLength(history.length);
  });

  test('Should report a clipboard failure gracefully while keeping the published link', async () => {
    const user = userEvent.setup();
    const url = publishedUrl(SESSION_ID);
    const session = makeSession({
      title: 'Clipboard app',
      published_url: url,
      published_at: '2026-12-18T11:00:00Z',
    });
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockRejectedValue(new Error('Clipboard blocked'));
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);

    await openSession(user, session);
    const panel = await screen.findByRole('region', {
      name: 'Published site',
    });

    await user.click(
      within(panel).getByRole('button', { name: 'Copy published URL' }),
    );

    expect(await within(panel).findByText('Copy failed')).toBeInTheDocument();
    expect(
      within(panel).getByText(
        "Couldn't copy the link automatically. Select and copy it manually.",
      ),
    ).toBeInTheDocument();
    expect(within(panel).getByRole('link')).toHaveAttribute('href', url);
  });

  test('Should surface a 409 turn_in_progress publish message and keep the chat', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Busy turn app' });
    worker.use(
      http.post(publishUrl(session.id), () =>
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
    await openSession(user, session);
    const chat = screen.getByRole('region', { name: 'Session chat' });

    await user.click(within(chat).getByRole('button', { name: 'Publish' }));

    expect(await screen.findByText('Publish failed')).toBeInTheDocument();
    expect(
      screen.getByText(/turn is already in progress/i),
    ).toBeInTheDocument();
    expect(screen.getByText('I built a coffee shop page.')).toBeInTheDocument();
    expect(within(chat).getByRole('button', { name: 'Publish' })).toBeEnabled();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
  });

  test('Should surface a 409 publish_in_progress publish message and keep the chat', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Publishing conflict app' });
    worker.use(
      http.post(publishUrl(session.id), () =>
        HttpResponse.json(
          {
            error: {
              code: 'publish_in_progress',
              message: 'This session is already publishing.',
            },
          },
          { status: 409 },
        ),
      ),
    );
    await openSession(user, session);
    const chat = screen.getByRole('region', { name: 'Session chat' });

    await user.click(within(chat).getByRole('button', { name: 'Publish' }));

    expect(await screen.findByText('Publish failed')).toBeInTheDocument();
    expect(screen.getByText(/already publishing/i)).toBeInTheDocument();
    expect(
      screen.getByText('Build a coffee shop landing page'),
    ).toBeInTheDocument();
    expect(within(chat).getByRole('button', { name: 'Publish' })).toBeEnabled();
  });

  test('Should surface a 409 publish_busy retry message and keep the chat', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Busy publish app' });
    worker.use(
      http.post(publishUrl(session.id), () =>
        HttpResponse.json(
          {
            error: {
              code: 'publish_busy',
              message: 'Another publish build is running.',
            },
          },
          { status: 409 },
        ),
      ),
    );
    await openSession(user, session);
    const chat = screen.getByRole('region', { name: 'Session chat' });

    await user.click(within(chat).getByRole('button', { name: 'Publish' }));

    expect(await screen.findByText('Publish failed')).toBeInTheDocument();
    expect(
      screen.getByText(/another session is publishing right now/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/retry after that publish finishes/i),
    ).toBeInTheDocument();
    expect(screen.getByText('I built a coffee shop page.')).toBeInTheDocument();
    expect(within(chat).getByRole('button', { name: 'Publish' })).toBeEnabled();
  });

  test('Should show 404, 500 and network publish errors without losing the chat', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Unlucky app' });
    worker.use(
      http.post(
        publishUrl(session.id),
        () =>
          HttpResponse.json(
            {
              error: {
                code: 'session_not_found',
                message: 'Session not found.',
              },
            },
            { status: 404 },
          ),
        { once: true },
      ),
      http.post(
        publishUrl(session.id),
        () =>
          HttpResponse.json(
            {
              error: {
                code: 'internal_error',
                message: 'Server exploded.',
              },
            },
            { status: 500 },
          ),
        { once: true },
      ),
      http.post(publishUrl(session.id), () => HttpResponse.error(), {
        once: true,
      }),
    );
    await openSession(user, session);
    const chat = screen.getByRole('region', { name: 'Session chat' });
    const publishButton = within(chat).getByRole('button', {
      name: 'Publish',
    });

    await user.click(publishButton);
    expect(
      await screen.findByText(/no longer exists\. start a new session/i),
    ).toBeInTheDocument();
    expect(screen.getByText('I built a coffee shop page.')).toBeInTheDocument();

    await user.click(within(chat).getByRole('button', { name: 'Publish' }));
    expect(
      await screen.findByText(/unexpected error\. please try again/i),
    ).toBeInTheDocument();
    expect(screen.getByText('I built a coffee shop page.')).toBeInTheDocument();

    await user.click(within(chat).getByRole('button', { name: 'Publish' }));
    expect(
      await screen.findByText(/could not reach the aether server/i),
    ).toBeInTheDocument();
    expect(screen.getByText('I built a coffee shop page.')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
  });

  test('Should only offer Publish when the session is idle or failed', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Generating app',
      status: 'generating',
    });
    const socket = await openSession(user, session, [
      makeMessage('u1', 'user', 'Building'),
    ]);
    const chat = screen.getByRole('region', { name: 'Session chat' });

    expect(
      within(chat).queryByRole('button', { name: 'Publish' }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();

    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'idle',
    });
    expect(
      await within(chat).findByRole('button', { name: 'Publish' }),
    ).toBeEnabled();

    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'publishing',
    });
    expect(
      within(chat).queryByRole('button', { name: 'Publish' }),
    ).not.toBeInTheDocument();
    expect(
      within(chat).getByText('Publishing — building and uploading your site.'),
    ).toBeInTheDocument();
  });
});
