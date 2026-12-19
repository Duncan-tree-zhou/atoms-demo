import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { consoleApi } from '@/features/console/api';
import type { Session } from '@/features/console/types';
import { configureMockSessions, seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeSession,
  makeSessionDeletedFrame,
  sessionsUrl,
  sessionUrl,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';

const LIMIT_MESSAGE_10 =
  'Session limit reached (10). Delete a session before creating a new one.';

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 800);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

function rowName(title: string): RegExp {
  const escaped = title.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`^${escaped}(?:\\s|$)`);
}

function sessionAt(sessions: Session[], index: number): Session {
  const session = sessions[index];
  if (!session) throw new Error(`Missing session at index ${index}`);
  return session;
}

function makeSessions(count: number): Session[] {
  return Array.from({ length: count }, (_, index) =>
    makeSession({
      id: `00000000-0000-4000-8000-${String(index + 1).padStart(12, '0')}`,
      title: `Session ${index + 1}`,
      updated_at: `2026-12-18T12:${String(30 - index).padStart(2, '0')}:00Z`,
    }),
  );
}

function sessionLookupHandlers(getSessions: () => Session[]) {
  return [
    http.get(`${sessionsUrl}/:id/messages`, () =>
      HttpResponse.json({ messages: [] }),
    ),
    http.get(`${sessionsUrl}/:id/turns`, () =>
      HttpResponse.json({ turns: [] }),
    ),
    http.get(`${sessionsUrl}/:id`, ({ params }) => {
      const found = getSessions().find(
        (session) => session.id === String(params.id),
      );
      if (!found) {
        return HttpResponse.json(
          {
            error: { code: 'session_not_found', message: 'Session not found.' },
          },
          { status: 404 },
        );
      }
      return HttpResponse.json(found);
    }),
  ];
}

async function selectSession(
  user: ReturnType<typeof userEvent.setup>,
  session: Session,
) {
  const sidebar = screen.getByRole('complementary', {
    name: 'Session sidebar',
  });
  await user.click(
    await within(sidebar).findByRole('button', {
      name: rowName(session.title),
    }),
  );
  await waitFor(() =>
    expect(MockWebSocket.instances.length).toBeGreaterThan(0),
  );
  const socket = latestSocket();
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return { sidebar, socket };
}

describe('Session limit UI', () => {
  test('Should show the retained count against the limit including deletion statuses', async () => {
    const sessions = [
      makeSession({
        id: '00000000-0000-4000-8000-000000000001',
        title: 'Idle app',
        status: 'idle',
        updated_at: '2026-12-18T12:04:00Z',
      }),
      makeSession({
        id: '00000000-0000-4000-8000-000000000002',
        title: 'Deleting app',
        status: 'deleting',
        updated_at: '2026-12-18T12:03:00Z',
      }),
      makeSession({
        id: '00000000-0000-4000-8000-000000000003',
        title: 'Cleanup ready app',
        status: 'delete_ready',
        updated_at: '2026-12-18T12:02:00Z',
      }),
      makeSession({
        id: '00000000-0000-4000-8000-000000000004',
        title: 'Cleanup failed app',
        status: 'delete_failed',
        updated_at: '2026-12-18T12:01:00Z',
      }),
    ];
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions, limit: 10 })),
      ...sessionLookupHandlers(() => sessions),
    );
    renderRoutes(createRoutes, { route: '/' });

    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(
      await within(sidebar).findByText('Sessions 4/10'),
    ).toBeInTheDocument();
    const nav = await within(sidebar).findByRole('navigation', {
      name: 'Sessions',
    });
    expect(within(nav).getByText('Deleting app')).toBeInTheDocument();
    expect(within(nav).getByText('Cleanup ready app')).toBeInTheDocument();
    expect(within(nav).getByText('Cleanup failed app')).toBeInTheDocument();
  });

  test('Should fall back to a limit of 10 when the list response lacks limit', async () => {
    const sessions = makeSessions(2);
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions })),
      ...sessionLookupHandlers(() => sessions),
    );
    renderRoutes(createRoutes, { route: '/' });

    expect(await screen.findByText('Sessions 2/10')).toBeInTheDocument();
  });

  test('Should update the limit from a refreshed GET /api/sessions response', async () => {
    let currentSessions = makeSessions(1);
    let currentLimit = 10;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: currentSessions, limit: currentLimit }),
      ),
      ...sessionLookupHandlers(() => currentSessions),
    );
    renderRoutes(createRoutes, { route: '/' });
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(
      await within(sidebar).findByText('Sessions 1/10'),
    ).toBeInTheDocument();

    currentSessions = makeSessions(3);
    currentLimit = 3;
    await act(async () => {
      window.dispatchEvent(new Event('focus'));
    });

    expect(
      await within(sidebar).findByText('Sessions 3/3'),
    ).toBeInTheDocument();
    const newButton = within(sidebar).getByRole('button', {
      name: 'New session',
    });
    expect(newButton).toHaveAttribute('aria-disabled', 'true');
    expect(
      document.getElementById(newButton.getAttribute('aria-describedby') ?? '')
        ?.textContent,
    ).toContain('Maximum 3 sessions');
  });

  test('Should show the exact dynamic limit message without POST when at the limit', async () => {
    const sessions = makeSessions(3);
    let postCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions, limit: 3 })),
      http.post(sessionsUrl, () => {
        postCalls += 1;
        return HttpResponse.json(sessions[0], { status: 201 });
      }),
      ...sessionLookupHandlers(() => sessions),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(
      await within(sidebar).findByText('Sessions 3/3'),
    ).toBeInTheDocument();

    const newButton = within(sidebar).getByRole('button', {
      name: 'New session',
    });
    expect(newButton).toHaveAttribute('aria-disabled', 'true');
    const describedBy = newButton.getAttribute('aria-describedby');
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy ?? '')).toHaveTextContent(
      'Maximum 3 sessions. Delete a session before creating a new one.',
    );
    expect(newButton).not.toHaveAttribute('disabled');
    newButton.focus();
    expect(document.activeElement).toBe(newButton);

    await user.keyboard('{Enter}');
    const message =
      'Session limit reached (3). Delete a session before creating a new one.';
    expect(await within(sidebar).findByText(message)).toBeInTheDocument();
    const status = within(sidebar).getByRole('status');
    expect(status).toHaveTextContent(message);
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(postCalls).toBe(0);
    expect(
      screen.getByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(within(sidebar).getByText('Sessions 3/3')).toBeInTheDocument();

    await user.keyboard(' ');
    await user.click(newButton);
    expect(postCalls).toBe(0);
    expect(within(sidebar).getAllByText(message)).toHaveLength(1);
  });

  test('Should keep the current session stable and show the limit message at 10', async () => {
    const sessions = makeSessions(10);
    let postCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions, limit: 10 })),
      http.post(sessionsUrl, () => {
        postCalls += 1;
        return HttpResponse.json(sessions[0], { status: 201 });
      }),
      ...sessionLookupHandlers(() => sessions),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    const first = sessionAt(sessions, 0);
    const { sidebar } = await selectSession(user, first);

    await user.click(
      within(sidebar).getByRole('button', { name: 'New session' }),
    );
    expect(
      await within(sidebar).findByText(LIMIT_MESSAGE_10),
    ).toBeInTheDocument();
    expect(postCalls).toBe(0);
    expect(
      screen.getByRole('heading', { level: 1, name: first.title }),
    ).toBeInTheDocument();
    expect(
      within(sidebar).getByRole('button', {
        name: rowName(first.title),
      }),
    ).toHaveAttribute('aria-current', 'page');
    expect(within(sidebar).getByText('Sessions 10/10')).toBeInTheDocument();
    expect(MockWebSocket.instances).toHaveLength(1);
  });

  test('Should create normally below the limit without showing limit guidance', async () => {
    const sessions = makeSessions(9);
    const created = makeSession({
      id: '33333333-3333-4333-8333-333333333333',
      title: 'Tenth session',
      updated_at: '2026-12-18T12:31:00Z',
    });
    let currentSessions = sessions;
    let postCalls = 0;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: currentSessions, limit: 10 }),
      ),
      http.post(sessionsUrl, () => {
        postCalls += 1;
        currentSessions = [created, ...currentSessions];
        return HttpResponse.json(created, { status: 201 });
      }),
      ...sessionLookupHandlers(() => currentSessions),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(
      await within(sidebar).findByText('Sessions 9/10'),
    ).toBeInTheDocument();
    const newButton = within(sidebar).getByRole('button', {
      name: 'New session',
    });
    expect(newButton).toHaveAttribute('aria-disabled', 'false');
    expect(newButton).not.toHaveAttribute('aria-describedby');

    await user.click(newButton);
    await waitFor(() =>
      expect(
        screen.getByRole('heading', { level: 1, name: 'Tenth session' }),
      ).toBeInTheDocument(),
    );
    expect(postCalls).toBe(1);
    expect(
      await within(sidebar).findByText('Sessions 10/10'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Session limit reached/)).not.toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await connectSocket(latestSocket(), created);
  });

  test('Should re-enable creation and clear the message after a final DELETE 204', async () => {
    const sessions = makeSessions(10);
    const deleteReady = makeSession({
      ...sessionAt(sessions, 0),
      status: 'delete_ready',
      updated_at: '2026-12-18T12:31:00Z',
    });
    sessions[0] = deleteReady;
    const created = makeSession({
      id: '33333333-3333-4333-8333-333333333333',
      title: 'New again',
      updated_at: '2026-12-18T12:32:00Z',
    });
    let currentSessions = sessions;
    let postCalls = 0;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: currentSessions, limit: 10 }),
      ),
      http.post(sessionsUrl, () => {
        postCalls += 1;
        currentSessions = [created, ...currentSessions];
        return HttpResponse.json(created, { status: 201 });
      }),
      http.delete(sessionUrl(deleteReady.id), () => {
        currentSessions = currentSessions.filter(
          (session) => session.id !== deleteReady.id,
        );
        return new HttpResponse(null, { status: 204 });
      }),
      ...sessionLookupHandlers(() => currentSessions),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    const { sidebar, socket } = await selectSession(user, deleteReady);

    const newButton = within(sidebar).getByRole('button', {
      name: 'New session',
    });
    await user.click(newButton);
    expect(
      await within(sidebar).findByText(LIMIT_MESSAGE_10),
    ).toBeInTheDocument();
    expect(newButton).toHaveAttribute('aria-disabled', 'true');

    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${deleteReady.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    const finalButton = within(dialog).getByRole('button', {
      name: 'Final cleanup / Delete session',
    });
    expect(finalButton).toBeEnabled();
    await user.click(finalButton);

    expect(
      await within(sidebar).findByText('Sessions 9/10'),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        within(sidebar).queryByText(LIMIT_MESSAGE_10),
      ).not.toBeInTheDocument(),
    );
    expect(newButton).toHaveAttribute('aria-disabled', 'false');
    expect(postCalls).toBe(0);

    await user.click(newButton);
    await waitFor(() =>
      expect(
        screen.getByRole('heading', { level: 1, name: 'New again' }),
      ).toBeInTheDocument(),
    );
    expect(postCalls).toBe(1);
    expect(
      await within(sidebar).findByText('Sessions 10/10'),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(MockWebSocket.instances.length).toBeGreaterThan(1),
    );
    expect(socket).toBeDefined();
  });

  test('Should decrement the count and clear the message on a session_deleted frame', async () => {
    const sessions = makeSessions(10);
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions, limit: 10 })),
      ...sessionLookupHandlers(() => sessions),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    const first = sessionAt(sessions, 0);
    const { sidebar, socket } = await selectSession(user, first);
    const newButton = within(sidebar).getByRole('button', {
      name: 'New session',
    });
    await user.click(newButton);
    expect(
      await within(sidebar).findByText(LIMIT_MESSAGE_10),
    ).toBeInTheDocument();

    await emitFrame(socket, makeSessionDeletedFrame(first.id));
    expect(
      await within(sidebar).findByText('Sessions 9/10'),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        within(sidebar).queryByText(LIMIT_MESSAGE_10),
      ).not.toBeInTheDocument(),
    );
    expect(newButton).toHaveAttribute('aria-disabled', 'false');
  });

  test('Should keep the limit message across session switching and clear it on a refreshed list', async () => {
    let currentSessions = makeSessions(10);
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: currentSessions, limit: 10 }),
      ),
      ...sessionLookupHandlers(() => currentSessions),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    const first = sessionAt(currentSessions, 0);
    const second = sessionAt(currentSessions, 1);
    const { sidebar } = await selectSession(user, first);
    const newButton = within(sidebar).getByRole('button', {
      name: 'New session',
    });
    await user.click(newButton);
    expect(
      await within(sidebar).findByText(LIMIT_MESSAGE_10),
    ).toBeInTheDocument();

    await user.click(
      within(sidebar).getByRole('button', {
        name: rowName(second.title),
      }),
    );
    await waitFor(() =>
      expect(
        screen.getByRole('heading', {
          level: 1,
          name: second.title,
        }),
      ).toBeInTheDocument(),
    );
    expect(within(sidebar).getByText(LIMIT_MESSAGE_10)).toBeInTheDocument();
    expect(within(sidebar).getByText('Sessions 10/10')).toBeInTheDocument();

    currentSessions = currentSessions.slice(0, 9);
    await act(async () => {
      window.dispatchEvent(new Event('focus'));
    });
    expect(
      await within(sidebar).findByText('Sessions 9/10'),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        within(sidebar).queryByText(LIMIT_MESSAGE_10),
      ).not.toBeInTheDocument(),
    );
    expect(newButton).toHaveAttribute('aria-disabled', 'false');
    expect(
      screen.getByRole('heading', {
        level: 1,
        name: second.title,
      }),
    ).toBeInTheDocument();
  });

  test('Should handle a 409 session_limit_reached by refreshing the list and keeping the current session stable', async () => {
    const initial = makeSessions(9);
    const remoteTenth = makeSession({
      id: '99999999-9999-4999-8999-999999999999',
      title: 'Other tab session',
      updated_at: '2026-12-18T12:31:00Z',
    });
    const refreshed = [remoteTenth, ...initial];
    let currentSessions = initial;
    let listCalls = 0;
    let postCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => {
        listCalls += 1;
        return HttpResponse.json({
          sessions: currentSessions,
          limit: 10,
        });
      }),
      http.post(sessionsUrl, () => {
        postCalls += 1;
        currentSessions = refreshed;
        return HttpResponse.json(
          {
            error: {
              code: 'session_limit_reached',
              message: LIMIT_MESSAGE_10,
            },
          },
          { status: 409 },
        );
      }),
      ...sessionLookupHandlers(() => refreshed),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    const first = sessionAt(initial, 0);
    const { sidebar } = await selectSession(user, first);
    expect(within(sidebar).getByText('Sessions 9/10')).toBeInTheDocument();

    await user.click(
      within(sidebar).getByRole('button', { name: 'New session' }),
    );
    expect(
      await within(sidebar).findByText(LIMIT_MESSAGE_10),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(within(sidebar).getByText('Sessions 10/10')).toBeInTheDocument(),
    );
    expect(listCalls).toBeGreaterThanOrEqual(2);
    expect(postCalls).toBe(1);
    expect(
      screen.getByRole('heading', { level: 1, name: first.title }),
    ).toBeInTheDocument();
    expect(
      within(sidebar).getByRole('button', {
        name: rowName(first.title),
      }),
    ).toHaveAttribute('aria-current', 'page');
    const newButton = within(sidebar).getByRole('button', {
      name: 'New session',
    });
    expect(newButton).toHaveAttribute('aria-disabled', 'true');
    expect(within(sidebar).queryByText(remoteTenth.title)).toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: 'New session' }),
    ).not.toBeInTheDocument();
  });

  test('Should keep the 409 message visible when the follow-up refresh fails and stay safe', async () => {
    const initial = makeSessions(9);
    let listCalls = 0;
    let postCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => {
        listCalls += 1;
        if (listCalls > 1) {
          return HttpResponse.json(
            {
              error: {
                code: 'internal_error',
                message: 'Temporary list failure',
              },
            },
            { status: 500 },
          );
        }
        return HttpResponse.json({ sessions: initial, limit: 10 });
      }),
      http.post(sessionsUrl, () => {
        postCalls += 1;
        return HttpResponse.json(
          {
            error: {
              code: 'session_limit_reached',
              message: LIMIT_MESSAGE_10,
            },
          },
          { status: 409 },
        );
      }),
      ...sessionLookupHandlers(() => initial),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(
      await within(sidebar).findByText('Sessions 9/10'),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Start a new session' }),
    );
    expect(await screen.findByText(LIMIT_MESSAGE_10)).toBeInTheDocument();
    await waitFor(() => expect(listCalls).toBe(2));
    expect(postCalls).toBe(1);
    expect(
      screen.getByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(within(sidebar).getByText('Sessions 9/10')).toBeInTheDocument();
    const newButton = within(sidebar).getByRole('button', {
      name: 'New session',
    });
    expect(newButton).toHaveAttribute('aria-disabled', 'true');

    await user.click(newButton);
    expect(postCalls).toBe(1);
    expect(screen.getAllByText(LIMIT_MESSAGE_10).length).toBeGreaterThanOrEqual(
      1,
    );
  });

  test('Should keep the mobile drawer and limit message within a 390px viewport', async () => {
    await page.viewport(390, 844);
    const sessions = makeSessions(10);
    let postCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions, limit: 10 })),
      http.post(sessionsUrl, () => {
        postCalls += 1;
        return HttpResponse.json(sessions[0], { status: 201 });
      }),
      ...sessionLookupHandlers(() => sessions),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();

    const welcomeCta = screen.getByRole('button', {
      name: 'Start a new session',
    });
    await waitFor(() =>
      expect(welcomeCta).toHaveAttribute('aria-disabled', 'true'),
    );
    await user.click(welcomeCta);
    expect(await screen.findByText(LIMIT_MESSAGE_10)).toBeVisible();
    expect(postCalls).toBe(0);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );

    await user.click(screen.getByRole('button', { name: 'Open sessions' }));
    const dialog = await screen.findByRole('dialog', { name: 'Sessions' });
    expect(within(dialog).getByText('Sessions 10/10')).toBeVisible();
    await user.click(
      within(dialog).getByRole('button', { name: 'New session' }),
    );
    expect(await within(dialog).findByText(LIMIT_MESSAGE_10)).toBeVisible();
    expect(postCalls).toBe(0);
    expect(dialog.scrollWidth).toBeLessThanOrEqual(dialog.clientWidth + 1);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    const notice = within(dialog).getByText(LIMIT_MESSAGE_10);
    expect(notice.scrollWidth).toBeLessThanOrEqual(notice.clientWidth + 1);
  });

  test('Should enforce the configurable mock session limit and response shape', async () => {
    const sessions = makeSessions(3);
    for (const session of sessions) {
      seedMockSession({ session, messages: [], turns: [] });
    }
    configureMockSessions({ limit: 3 });

    const listed = await consoleApi.listSessions();
    expect(listed.limit).toBe(3);
    expect(listed.sessions).toHaveLength(3);
    await expect(consoleApi.createSession()).rejects.toMatchObject({
      name: 'ConsoleApiError',
      code: 'session_limit_reached',
      status: 409,
      serverMessage:
        'Session limit reached (3). Delete a session before creating a new one.',
    });

    configureMockSessions({ responseLimit: 5 });
    expect((await consoleApi.listSessions()).limit).toBe(5);

    configureMockSessions({
      limit: 10,
      responseLimit: null,
      includeLimit: false,
    });
    const older = await consoleApi.listSessions();
    expect(older.sessions).toHaveLength(3);
    expect(older.limit).toBe(10);

    configureMockSessions({ includeLimit: true, forceLimitReached: true });
    await expect(consoleApi.createSession()).rejects.toMatchObject({
      code: 'session_limit_reached',
      status: 409,
    });
  });

  test('Should close the mobile drawer and keep one usable desktop sidebar when resizing to desktop', async () => {
    await page.viewport(390, 844);
    const sessions = makeSessions(10);
    let postCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions, limit: 10 })),
      http.post(sessionsUrl, () => {
        postCalls += 1;
        return HttpResponse.json(sessions[0], { status: 201 });
      }),
      ...sessionLookupHandlers(() => sessions),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });

    const openButton = await screen.findByRole('button', {
      name: 'Open sessions',
    });
    await user.click(openButton);
    const dialog = await screen.findByRole('dialog', { name: 'Sessions' });
    expect(dialog).toBeVisible();
    expect(await within(dialog).findByText('Sessions 10/10')).toBeVisible();
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();

    await act(async () => {
      await page.viewport(1280, 800);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await waitFor(() => {
      expect(
        screen.queryByRole('dialog', { name: 'Sessions' }),
      ).not.toBeInTheDocument();
      expect(
        screen.getAllByRole('complementary', { name: 'Session sidebar' }),
      ).toHaveLength(1);
    });
    expect(
      screen.queryByRole('button', { name: 'Close sessions overlay' }),
    ).not.toBeInTheDocument();
    const sidebars = screen.getAllByRole('complementary', {
      name: 'Session sidebar',
    });
    const sidebar = sidebars[0];
    if (!sidebar) throw new Error('Missing desktop sidebar');
    expect(within(sidebar).getByText('Sessions 10/10')).toBeVisible();

    const newButton = within(sidebar).getByRole('button', {
      name: 'New session',
    });
    expect(newButton).toBeVisible();
    newButton.focus();
    await user.tab();
    expect(sidebar.contains(document.activeElement)).toBe(true);

    await user.click(newButton);
    expect(await within(sidebar).findByText(LIMIT_MESSAGE_10)).toBeVisible();
    expect(postCalls).toBe(0);

    await user.click(
      within(sidebar).getByRole('button', { name: rowName('Session 1') }),
    );
    await waitFor(() =>
      expect(
        screen.getByRole('heading', { level: 1, name: 'Session 1' }),
      ).toBeInTheDocument(),
    );

    await act(async () => {
      await page.viewport(390, 844);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await waitFor(() =>
      expect(
        screen.queryByRole('complementary', { name: 'Session sidebar' }),
      ).not.toBeInTheDocument(),
    );
    const mobileOpenButton = screen.getByRole('button', {
      name: 'Open sessions',
    });
    expect(mobileOpenButton).toBeVisible();
    expect(window.matchMedia('(min-width: 768px)').matches).toBe(false);
    await user.click(mobileOpenButton);
    expect(mobileOpenButton).toHaveAttribute('aria-expanded', 'true');
    const mobileDrawer = await screen.findByRole('dialog', {
      name: 'Sessions',
    });
    expect(mobileDrawer).toBeVisible();
    expect(within(mobileDrawer).getByText('Sessions 10/10')).toBeVisible();
  });

  test('Should keep the exact limit message visible on Welcome after closing the mobile drawer', async () => {
    await page.viewport(390, 844);
    const sessions = makeSessions(10);
    let postCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions, limit: 10 })),
      http.post(sessionsUrl, () => {
        postCalls += 1;
        return HttpResponse.json(sessions[0], { status: 201 });
      }),
      ...sessionLookupHandlers(() => sessions),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });

    await user.click(
      await screen.findByRole('button', { name: 'Open sessions' }),
    );
    const dialog = await screen.findByRole('dialog', { name: 'Sessions' });
    expect(await within(dialog).findByText('Sessions 10/10')).toBeVisible();
    await user.click(
      within(dialog).getByRole('button', { name: 'New session' }),
    );
    expect(await within(dialog).findByText(LIMIT_MESSAGE_10)).toBeVisible();
    expect(postCalls).toBe(0);

    await user.click(
      within(dialog).getByRole('button', { name: 'Close sessions' }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Sessions' }),
      ).not.toBeInTheDocument(),
    );
    const message = await screen.findByText(LIMIT_MESSAGE_10);
    expect(message).toBeVisible();
    expect(screen.getAllByText(LIMIT_MESSAGE_10)).toHaveLength(1);
    expect(screen.getByRole('status')).toHaveTextContent(LIMIT_MESSAGE_10);
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();
    expect(postCalls).toBe(0);
  });
});
