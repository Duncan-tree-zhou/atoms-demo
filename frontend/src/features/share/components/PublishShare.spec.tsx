import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { PublishPanel } from '@/features/console/components/PublishPanel';
import type { SessionStatus } from '@/features/console/types';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeHistory,
  makeMessage,
  makeSession,
  makeSiteShareKit,
  messagesUrl,
  publishedUrl,
  SESSION_ID,
  sessionsUrl,
  sessionUrl,
  shareUrl,
  stubClipboard,
  worker,
} from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

const notAuthenticated = () =>
  HttpResponse.json(
    {
      error: { code: 'not_authenticated', message: 'Authentication required.' },
    },
    { status: 401 },
  );

function seedPublishedSession() {
  const session = makeSession({
    id: SESSION_ID,
    title: 'Petal & Pine',
    published_url: publishedUrl(SESSION_ID),
    published_at: '2026-12-20T12:00:00Z',
  });
  seedMockSession({
    session,
    routeNames: ['petal-pine'],
    share: {
      title: 'Petal & Pine',
      description: 'Hand-poured candles and seasonal gifts.',
      image_url: null,
      favicon_url: null,
      published_at: '2026-12-20T12:00:00Z',
    },
  });
  return session;
}

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('PublishPanel Share & QR entry point', () => {
  test('Should show Share & QR for non-deletion statuses with a published_url and hide it for deletion statuses', () => {
    const { rerender } = render(
      <PublishPanel
        publishedAt="2026-12-20T12:00:00Z"
        sessionId={SESSION_ID}
        sessionTitle="Petal & Pine"
        status="idle"
        url={publishedUrl(SESSION_ID)}
      />,
    );
    expect(
      screen.getByRole('button', { name: 'Share & QR' }),
    ).toBeInTheDocument();
    // Existing PublishPanel behavior is preserved: link + Copy remain.
    const panel = screen.getByRole('region', { name: 'Published site' });
    expect(within(panel).getByRole('link')).toHaveAttribute(
      'href',
      publishedUrl(SESSION_ID),
    );
    expect(
      within(panel).getByRole('button', { name: 'Copy published URL' }),
    ).toBeInTheDocument();

    for (const status of [
      'idle',
      'queued',
      'generating',
      'awaiting_plan',
      'publishing',
      'failed',
    ] satisfies SessionStatus[]) {
      rerender(
        <PublishPanel
          publishedAt="2026-12-20T12:00:00Z"
          sessionId={SESSION_ID}
          sessionTitle="Petal & Pine"
          status={status}
          url={publishedUrl(SESSION_ID)}
        />,
      );
      expect(
        screen.getByRole('button', { name: 'Share & QR' }),
      ).toBeInTheDocument();
    }

    for (const status of [
      'deleting',
      'delete_ready',
      'delete_failed',
    ] satisfies SessionStatus[]) {
      rerender(
        <PublishPanel
          publishedAt="2026-12-20T12:00:00Z"
          sessionId={SESSION_ID}
          sessionTitle="Petal & Pine"
          status={status}
          url={publishedUrl(SESSION_ID)}
        />,
      );
      expect(
        screen.queryByRole('button', { name: 'Share & QR' }),
      ).not.toBeInTheDocument();
      expect(
        screen.getByRole('region', { name: 'Published site' }),
      ).toBeInTheDocument();
    }

    rerender(
      <PublishPanel
        publishedAt={null}
        sessionId={SESSION_ID}
        sessionTitle="Petal & Pine"
        status="idle"
        url=""
      />,
    );
    expect(
      screen.queryByRole('button', { name: 'Share & QR' }),
    ).not.toBeInTheDocument();
  });

  test('Should open the reusable Share & QR dialog from PublishPanel, load share data and restore focus on close', async () => {
    seedPublishedSession();
    let shareCalls = 0;
    worker.use(
      http.get(shareUrl(SESSION_ID), () => {
        shareCalls += 1;
        return HttpResponse.json(
          makeSiteShareKit({
            session_id: SESSION_ID,
            image_url: null,
            favicon_url: null,
          }),
        );
      }),
    );
    const user = userEvent.setup();
    render(
      <PublishPanel
        publishedAt="2026-12-20T12:00:00Z"
        sessionId={SESSION_ID}
        sessionTitle="Petal & Pine"
        status="idle"
        url={publishedUrl(SESSION_ID)}
      />,
    );
    const trigger = screen.getByRole('button', { name: 'Share & QR' });
    trigger.focus();
    await user.click(trigger);
    const dialog = await screen.findByRole('dialog', { name: 'Share & QR' });
    expect(dialog).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Share & QR' })).toHaveFocus();
    expect(
      await screen.findByRole('heading', { name: 'Share link' }),
    ).toBeInTheDocument();
    expect(shareCalls).toBe(1);
    const select = screen.getByLabelText(
      'Share link route',
    ) as HTMLSelectElement;
    expect(Array.from(select.options).map((option) => option.value)).toEqual([
      'petal-pine',
      SESSION_ID,
    ]);
    expect(select.value).toBe(SESSION_ID);

    await user.keyboard('{Escape}');
    expect(
      screen.queryByRole('dialog', { name: 'Share & QR' }),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(trigger).toHaveFocus());
  });

  test('Should preserve existing PublishPanel copy behavior alongside Share & QR', async () => {
    const user = userEvent.setup();
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockResolvedValue();
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);
    render(
      <PublishPanel
        publishedAt="2026-12-20T12:00:00Z"
        sessionId={SESSION_ID}
        sessionTitle="Petal & Pine"
        status="idle"
        url={publishedUrl(SESSION_ID)}
      />,
    );
    await user.click(
      screen.getByRole('button', { name: 'Copy published URL' }),
    );
    expect(writeText).toHaveBeenCalledExactlyOnceWith(publishedUrl(SESSION_ID));
    expect(screen.getByText('Link copied to clipboard.')).toBeInTheDocument();
  });
});

describe('PublishPanel Share & QR integration in console and runtime auth', () => {
  async function openSession(
    user: ReturnType<typeof userEvent.setup>,
    session: ReturnType<typeof makeSession>,
  ) {
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [session], limit: 10 }),
      ),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({ messages: makeHistory() }),
      ),
    );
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

  test('Should open Share & QR from the console published panel and hide it when session enters deletion', async () => {
    const session = seedPublishedSession();
    const user = userEvent.setup();
    const socket = await openSession(user, session);
    const panel = await screen.findByRole('region', { name: 'Published site' });
    await user.click(within(panel).getByRole('button', { name: 'Share & QR' }));
    expect(
      await screen.findByRole('dialog', { name: 'Share & QR' }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: 'Share link' }),
    ).toBeInTheDocument();

    await emitFrame(socket, {
      type: 'session',
      session: {
        ...session,
        status: 'deleting',
        updated_at: '2026-12-20T12:05:00Z',
      },
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'deleting',
    });
    await waitFor(() =>
      expect(
        within(
          screen.getByRole('region', { name: 'Published site' }),
        ).queryByRole('button', { name: 'Share & QR' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByRole('dialog', { name: 'Share & QR' }),
    ).not.toBeInTheDocument();
  });

  test('Should handle a share endpoint runtime 401 via the existing auth redirect without showing raw errors', async () => {
    const session = seedPublishedSession();
    worker.use(
      http.get(shareUrl(SESSION_ID), notAuthenticated),
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [session], limit: 10 }),
      ),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({ messages: [makeMessage('u1', 'user', 'Hi')] }),
      ),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', {
        name: new RegExp(`^${session.title}`, 'i'),
      }),
    );
    await waitFor(() => expect(latestSocket).not.toThrow());
    const socket = latestSocket();
    await connectSocket(socket, session);
    await screen.findByText('Connected');
    const panel = await screen.findByRole('region', { name: 'Published site' });
    await user.click(within(panel).getByRole('button', { name: 'Share & QR' }));

    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2F');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('Could not load share kit'),
    ).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('not_authenticated');
  });
});
