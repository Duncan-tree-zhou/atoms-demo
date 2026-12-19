import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import type { Message, Session } from '@/features/console/types';
import { createRoutes } from '@/routes';
import {
  closeSocketFromServer,
  connectSocket,
  deleteCleanupUrl,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeDeleteProgress,
  makeDeleteProgressFrame,
  makeHistory,
  makeSession,
  makeSessionDeletedFrame,
  OTHER_SESSION_ID,
  publishedUrl,
  SESSION_ID,
  sessionsUrl,
  sessionUrl,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';
import { DeleteDialog } from './DeleteDialog';

vi.mock('@/features/console/timing', () => ({
  timing: {
    pollIntervalMs: 5000,
    reconnectBaseMs: 20,
    reconnectMaxMs: 40,
    copiedFeedbackMs: 30,
  },
  reconnectDelay: (attempt: number) =>
    Math.min(20 * 2 ** Math.max(0, attempt), 40),
}));

beforeEach(() => {
  installMockWebSocket();
});

function baseHandlers(
  getSessions: () => Session[],
  getMessagesById: (sessionId: string) => Message[] = () => [],
) {
  return [
    http.get(sessionsUrl, () => HttpResponse.json({ sessions: getSessions() })),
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
    http.get(`${sessionsUrl}/:id/messages`, ({ params }) =>
      HttpResponse.json({ messages: getMessagesById(String(params.id)) }),
    ),
  ];
}

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: Session,
  options: {
    messages?: Message[];
    getSessions?: () => Session[];
    getMessagesById?: (sessionId: string) => Message[];
  } = {},
) {
  const messages = options.messages ?? makeHistory();
  worker.use(
    ...baseHandlers(
      options.getSessions ?? (() => [session]),
      options.getMessagesById ??
        ((sessionId) => (sessionId === session.id ? messages : [])),
    ),
  );
  renderRoutes(createRoutes, { route: '/' });
  const sidebar = await screen.findByRole('complementary', {
    name: 'Session sidebar',
  });
  await user.click(
    await within(sidebar).findByRole('button', {
      name: new RegExp(`^${session.title}`, 'i'),
    }),
  );
  await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
  const socket = latestSocket();
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return { socket, sidebar };
}

function stepRows(dialog: HTMLElement) {
  return Array.from(dialog.querySelectorAll<HTMLElement>('[data-step-id]')).map(
    (element) => ({
      id: element.dataset.stepId ?? '',
      status: element.dataset.stepStatus ?? '',
      text: element.textContent ?? '',
    }),
  );
}

function socketAt(index: number): MockWebSocket {
  const socket = MockWebSocket.instances[index];
  if (!socket) throw new Error(`Missing WebSocket instance ${index}`);
  return socket;
}

function stepRow(dialog: HTMLElement, id: string) {
  const row = dialog.querySelector<HTMLElement>(`[data-step-id="${id}"]`);
  if (!row) throw new Error(`Missing step row ${id}`);
  return row;
}

function makeFailedProgress() {
  return makeDeleteProgress({
    status: 'delete_failed',
    steps: [
      {
        id: 'take_site_offline',
        label: 'Take website offline',
        status: 'done',
      },
      {
        id: 'clean_files',
        label: 'Clean session files',
        status: 'error',
        error: 'Permission denied while removing files',
      },
      {
        id: 'remove_config',
        label: 'Remove publication config',
        status: 'pending',
      },
    ],
    current_step: 'clean_files',
    error: {
      step: 'clean_files',
      message: 'Permission denied while removing files',
    },
  });
}

function makeReadyProgress() {
  return makeDeleteProgress({
    status: 'delete_ready',
    steps: [
      {
        id: 'take_site_offline',
        label: 'Take website offline',
        status: 'done',
      },
      { id: 'clean_files', label: 'Clean session files', status: 'done' },
      {
        id: 'remove_config',
        label: 'Remove publication config',
        status: 'done',
      },
    ],
    current_step: null,
  });
}

describe('Session deletion flow', () => {
  test('Should run staged cleanup with a live flowchart, gate the final button, and delete on explicit confirmation', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Published shop',
      published_url: publishedUrl(SESSION_ID),
      published_at: '2026-12-18T12:05:00Z',
    });
    const { socket, sidebar } = await openSession(user, session);

    let startCalls = 0;
    let startBody: string | null = null;
    let finalCalls = 0;
    let finalBody: string | null = null;
    worker.use(
      http.post(deleteCleanupUrl(SESSION_ID), async ({ request }) => {
        startCalls += 1;
        startBody = await request.text();
        return HttpResponse.json(
          {
            ...session,
            status: 'deleting',
            last_error: null,
            updated_at: '2026-12-18T12:10:00Z',
          },
          { status: 202 },
        );
      }),
      http.delete(sessionUrl(SESSION_ID), async ({ request }) => {
        finalCalls += 1;
        finalBody = await request.text();
        return new HttpResponse(null, { status: 204 });
      }),
    );

    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    await waitFor(() => expect(startCalls).toBe(1));
    await waitFor(() => expect(startBody).toBe(''));
    expect(MockWebSocket.instances).toHaveLength(1);

    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(within(dialog).getByText(session.title)).toBeInTheDocument();
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    expect(within(sidebar).getByText('Deleting')).toBeInTheDocument();
    await emitFrame(socket, {
      type: 'session',
      session: {
        ...session,
        status: 'deleting',
        last_error: null,
        updated_at: '2026-12-18T12:10:00Z',
      },
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'deleting',
    });
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();
    expect(
      screen.queryByRole('button', { name: 'Publish' }),
    ).not.toBeInTheDocument();

    const finalButton = within(dialog).getByRole('button', {
      name: 'Final cleanup / Delete session',
    });
    expect(finalButton).toBeDisabled();
    expect(
      within(dialog).queryByRole('button', { name: 'Retry cleanup' }),
    ).not.toBeInTheDocument();
    expect(
      stepRows(dialog).map((step) => ({ id: step.id, status: step.status })),
    ).toEqual([
      { id: 'take_site_offline', status: 'pending' },
      { id: 'clean_files', status: 'pending' },
      { id: 'remove_config', status: 'pending' },
    ]);
    const orderedList = within(dialog).getByRole('list', {
      name: 'Deletion cleanup steps',
    });
    expect(orderedList.tagName).toBe('OL');
    expect(
      within(orderedList)
        .getAllByRole('listitem')
        .map((item) => item.dataset.stepId),
    ).toEqual(['take_site_offline', 'clean_files', 'remove_config']);

    await emitFrame(socket, makeDeleteProgressFrame());
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'active',
      'pending',
      'pending',
    ]);
    expect(stepRow(dialog, 'take_site_offline')).toHaveAttribute(
      'aria-current',
      'step',
    );
    expect(stepRow(dialog, 'take_site_offline')).toMatchTextContent(
      /Take website offline.*In progress/,
    );
    expect(finalButton).toBeDisabled();

    await emitFrame(
      socket,
      makeDeleteProgressFrame({
        status: 'deleting',
        steps: [
          {
            id: 'take_site_offline',
            label: 'Take website offline',
            status: 'done',
          },
          {
            id: 'clean_files',
            label: 'Clean session files',
            status: 'active',
          },
          {
            id: 'remove_config',
            label: 'Remove publication config',
            status: 'pending',
          },
        ],
        current_step: 'clean_files',
      }),
    );
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'active',
      'pending',
    ]);
    expect(stepRow(dialog, 'take_site_offline')).toMatchTextContent(/Done/);
    expect(stepRow(dialog, 'clean_files')).toMatchTextContent(/In progress/);

    await emitFrame(
      socket,
      makeDeleteProgressFrame({ ...makeReadyProgress() }),
    );
    await emitFrame(socket, {
      type: 'session',
      session: {
        ...session,
        status: 'delete_ready',
        published_url: null,
        published_at: null,
        last_error: null,
        updated_at: '2026-12-18T12:11:00Z',
      },
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'delete_ready',
    });
    expect(
      await within(dialog).findByText('Cleanup complete'),
    ).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'done',
      'done',
    ]);
    expect(stepRow(dialog, 'remove_config')).toMatchTextContent(/Done/);
    expect(within(sidebar).getByText('Ready to delete')).toBeInTheDocument();
    expect(within(sidebar).queryByText('Published')).not.toBeInTheDocument();
    expect(finalButton).toBeEnabled();
    expect(finalCalls).toBe(0);
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();
    expect(
      screen.queryByRole('button', { name: 'Publish' }),
    ).not.toBeInTheDocument();

    await user.click(finalButton);
    await waitFor(() => expect(finalCalls).toBe(1));
    await waitFor(() => expect(finalBody).toBe(''));
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByRole('button', { name: /^Published shop/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(socket.closedByClient).toBe(true);
  });

  test('Should show 409 turn_in_progress and publish_in_progress conflicts instead of deleting', async () => {
    const user = userEvent.setup();
    const generating = makeSession({
      title: 'Generating app',
      status: 'generating',
    });
    const { sidebar } = await openSession(user, generating);
    let startCalls = 0;
    worker.use(
      http.post(deleteCleanupUrl(SESSION_ID), () => {
        startCalls += 1;
        return HttpResponse.json(
          {
            error: {
              code: 'turn_in_progress',
              message: 'A turn is already in progress for this session.',
            },
          },
          { status: 409 },
        );
      }),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${generating.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(
      await within(dialog).findByText('Could not start cleanup'),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText(/turn is already in progress/i),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();
    expect(startCalls).toBe(1);
    expect(within(sidebar).getByText(generating.title)).toBeInTheDocument();
  });

  test('Should show a 409 publish_in_progress conflict distinctly', async () => {
    const user = userEvent.setup();
    const publishing = makeSession({
      title: 'Publishing app',
      status: 'publishing',
    });
    const { sidebar } = await openSession(user, publishing);
    worker.use(
      http.post(deleteCleanupUrl(SESSION_ID), () =>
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
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${publishing.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(
      await within(dialog).findByText(/already publishing/i),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();
  });

  test('Should open a progressing dialog on 409 delete_in_progress after refresh', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Already cleaning app' });
    const { sidebar } = await openSession(user, session);
    const deleting = {
      ...session,
      status: 'deleting' as const,
      last_error: null,
      updated_at: '2026-12-18T12:12:00Z',
    };
    worker.use(
      http.post(deleteCleanupUrl(SESSION_ID), () =>
        HttpResponse.json(
          {
            error: {
              code: 'delete_in_progress',
              message: 'Staged deletion cleanup is already running.',
            },
          },
          { status: 409 },
        ),
      ),
      http.get(sessionUrl(SESSION_ID), () => HttpResponse.json(deleting)),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(
      await within(dialog).findByText(/cleanup is already running/i),
    ).toBeInTheDocument();
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'pending',
      'pending',
      'pending',
    ]);
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();
    expect(within(sidebar).getByText('Deleting')).toBeInTheDocument();
  });

  test('Should tell the user cleanup is complete on 409 cleanup_already_complete and enable the final button', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Already cleaned app' });
    const { sidebar } = await openSession(user, session);
    const ready = {
      ...session,
      status: 'delete_ready' as const,
      published_url: null,
      published_at: null,
      last_error: null,
      updated_at: '2026-12-18T12:13:00Z',
    };
    worker.use(
      http.post(deleteCleanupUrl(SESSION_ID), () =>
        HttpResponse.json(
          {
            error: {
              code: 'cleanup_already_complete',
              message: 'Cleanup already complete; use DELETE to finalize.',
            },
          },
          { status: 409 },
        ),
      ),
      http.get(sessionUrl(SESSION_ID), () => HttpResponse.json(ready)),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    const alert = await within(dialog).findByRole('alert');
    expect(
      within(alert).getByText(/cleanup is already complete/i),
    ).toBeInTheDocument();
    expect(
      within(alert).getByText(
        /Use the Final cleanup \/ Delete session button/i,
      ),
    ).toBeInTheDocument();
    expect(
      await within(dialog).findByText('Cleanup complete'),
    ).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'done',
      'done',
    ]);
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeEnabled();
    expect(within(sidebar).getByText('Ready to delete')).toBeInTheDocument();
  });

  test('Should remove a session gracefully on a 404 staged deletion response', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Gone app' });
    const { sidebar } = await openSession(user, session);
    worker.use(
      http.post(deleteCleanupUrl(SESSION_ID), () =>
        HttpResponse.json(
          {
            error: {
              code: 'session_not_found',
              message: 'Session not found.',
            },
          },
          { status: 404 },
        ),
      ),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByRole('button', { name: /^Gone app/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
  });

  test('Should surface retryable 500 and network errors on staged cleanup start', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Unlucky cleanup app' });
    const { sidebar } = await openSession(user, session);
    let startCalls = 0;
    worker.use(
      http.post(
        deleteCleanupUrl(SESSION_ID),
        () => {
          startCalls += 1;
          return HttpResponse.json(
            {
              error: {
                code: 'internal_error',
                message: 'Server exploded.',
              },
            },
            { status: 500 },
          );
        },
        { once: true },
      ),
      http.post(
        deleteCleanupUrl(SESSION_ID),
        () => {
          startCalls += 1;
          return HttpResponse.error();
        },
        { once: true },
      ),
      http.post(
        deleteCleanupUrl(SESSION_ID),
        () => {
          startCalls += 1;
          return HttpResponse.json(
            {
              ...session,
              status: 'deleting',
              last_error: null,
              updated_at: '2026-12-18T12:14:00Z',
            },
            { status: 202 },
          );
        },
        { once: true },
      ),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(
      await within(dialog).findByText(/unexpected error/i),
    ).toBeInTheDocument();
    const retry = within(dialog).getByRole('button', {
      name: 'Retry cleanup',
    });
    expect(retry).toBeEnabled();
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();
    expect(startCalls).toBe(1);

    await user.click(retry);
    expect(
      await within(dialog).findByText(/could not reach/i),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByRole('button', { name: 'Retry cleanup' }),
    ).toBeEnabled();
    expect(startCalls).toBe(2);

    await user.click(
      within(dialog).getByRole('button', { name: 'Retry cleanup' }),
    );
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    expect(
      within(dialog).queryByRole('button', { name: 'Retry cleanup' }),
    ).not.toBeInTheDocument();
    expect(startCalls).toBe(3);
  });

  test('Should show the failing step and retry from delete_failed back through pending to ready', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Retry cleanup app' });
    const { socket, sidebar } = await openSession(user, session);
    let startCalls = 0;
    worker.use(
      http.post(deleteCleanupUrl(SESSION_ID), async ({ request }) => {
        startCalls += 1;
        expect(await request.text()).toBe('');
        return HttpResponse.json(
          {
            ...session,
            status: 'deleting',
            last_error: null,
            updated_at: `2026-12-18T12:1${startCalls}:00Z`,
          },
          { status: 202 },
        );
      }),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    expect(startCalls).toBe(1);

    await emitFrame(
      socket,
      makeDeleteProgressFrame({ ...makeFailedProgress() }),
    );
    expect(
      await within(dialog).findByText('Deletion failed'),
    ).toBeInTheDocument();
    expect(
      within(dialog).getAllByText(/Permission denied while removing files/)
        .length,
    ).toBeGreaterThanOrEqual(1);
    expect(stepRow(dialog, 'clean_files')).toHaveAttribute(
      'data-step-status',
      'error',
    );
    expect(stepRow(dialog, 'clean_files')).toMatchTextContent(
      /Permission denied while removing files/,
    );
    expect(stepRow(dialog, 'remove_config')).toHaveAttribute(
      'data-step-status',
      'pending',
    );
    const finalButton = within(dialog).getByRole('button', {
      name: 'Final cleanup / Delete session',
    });
    expect(finalButton).toBeDisabled();
    expect(within(sidebar).getByText('Delete failed')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();
    expect(
      screen.queryByRole('button', { name: 'Publish' }),
    ).not.toBeInTheDocument();

    const retry = within(dialog).getByRole('button', {
      name: 'Retry cleanup',
    });
    await user.click(retry);
    await waitFor(() => expect(startCalls).toBe(2));
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'pending',
      'pending',
      'pending',
    ]);
    expect(finalButton).toBeDisabled();
    expect(
      within(dialog).queryByRole('button', { name: 'Retry cleanup' }),
    ).not.toBeInTheDocument();

    await emitFrame(socket, makeDeleteProgressFrame());
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'active',
      'pending',
      'pending',
    ]);
    await emitFrame(
      socket,
      makeDeleteProgressFrame({ ...makeReadyProgress() }),
    );
    expect(
      await within(dialog).findByText('Cleanup complete'),
    ).toBeInTheDocument();
    expect(finalButton).toBeEnabled();
    expect(startCalls).toBe(2);
  });

  test('Should fall back to session.last_error for delete_failed when no snapshot exists and enable Retry', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Failed delete app',
      status: 'delete_failed',
      last_error: 'Disk full while cleaning files',
    });
    const { sidebar } = await openSession(user, session);
    let startCalls = 0;
    worker.use(
      http.post(deleteCleanupUrl(SESSION_ID), () => {
        startCalls += 1;
        return HttpResponse.json(
          {
            ...session,
            status: 'deleting',
            last_error: null,
            updated_at: '2026-12-18T12:15:00Z',
          },
          { status: 202 },
        );
      }),
    );
    expect(
      await screen.findByText('Disk full while cleaning files'),
    ).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();
    expect(
      screen.queryByRole('button', { name: 'Publish' }),
    ).not.toBeInTheDocument();

    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    expect(startCalls).toBe(0);
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(within(dialog).getByText('Deletion failed')).toBeInTheDocument();
    expect(
      within(dialog).getByText('Disk full while cleaning files'),
    ).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'pending',
      'pending',
      'pending',
    ]);
    expect(
      within(dialog).getByText(/Step details are unavailable/i),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();
    const retry = within(dialog).getByRole('button', {
      name: 'Retry cleanup',
    });
    expect(retry).toBeEnabled();

    await user.click(retry);
    await waitFor(() => expect(startCalls).toBe(1));
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
  });

  test('Should derive deleting fallback progress from status without inventing per-step progress', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Deleting fallback app',
      status: 'deleting',
    });
    const { socket, sidebar } = await openSession(user, session);
    let startCalls = 0;
    worker.use(
      http.post(deleteCleanupUrl(SESSION_ID), () => {
        startCalls += 1;
        return HttpResponse.json(session, { status: 202 });
      }),
    );
    expect(
      await screen.findByText(
        'Deleting — taking the site offline and cleaning up files.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();
    expect(
      screen.queryByRole('button', { name: 'Publish' }),
    ).not.toBeInTheDocument();

    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    expect(startCalls).toBe(0);
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(within(dialog).getByText('Deleting…')).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'pending',
      'pending',
      'pending',
    ]);
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();
    expect(
      within(dialog).queryByRole('button', { name: 'Retry cleanup' }),
    ).not.toBeInTheDocument();
    expect(
      within(dialog).getByRole('list', { name: 'Deletion cleanup steps' }),
    ).toHaveAttribute('data-deletion-fallback', 'true');

    await emitFrame(socket, makeDeleteProgressFrame());
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'active',
      'pending',
      'pending',
    ]);
    expect(
      within(dialog).getByRole('list', { name: 'Deletion cleanup steps' }),
    ).not.toHaveAttribute('data-deletion-fallback');
  });

  test('Should select another remaining session after deleting the selected one', async () => {
    const user = userEvent.setup();
    const first = makeSession({ title: 'Delete me' });
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Keep me',
      updated_at: '2026-12-18T11:55:00Z',
    });
    let sessions = [first, second];
    const { socket, sidebar } = await openSession(user, first, {
      getSessions: () => sessions,
      getMessagesById: () => [],
    });
    let finalCalls = 0;
    worker.use(
      http.post(deleteCleanupUrl(first.id), () =>
        HttpResponse.json(
          {
            ...first,
            status: 'deleting',
            updated_at: '2026-12-18T12:10:00Z',
          },
          { status: 202 },
        ),
      ),
      http.delete(sessionUrl(first.id), () => {
        finalCalls += 1;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${first.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    await emitFrame(
      socket,
      makeDeleteProgressFrame({ ...makeReadyProgress() }),
    );
    const finalButton = within(dialog).getByRole('button', {
      name: 'Final cleanup / Delete session',
    });
    expect(finalButton).toBeEnabled();
    sessions = [second];
    await user.click(finalButton);
    await waitFor(() => expect(finalCalls).toBe(1));
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      within(sidebar).queryByRole('button', { name: /^Delete me/ }),
    ).not.toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { level: 1, name: 'Keep me' }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        within(sidebar).getByRole('button', { name: /^Keep me/ }),
      ).toHaveFocus(),
    );
  });

  test('Should keep the current selection when deleting a non-selected session', async () => {
    const user = userEvent.setup();
    const current = makeSession({ title: 'Current app' });
    const other = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Other app',
      status: 'delete_ready',
      updated_at: '2026-12-18T11:55:00Z',
    });
    let sessions = [current, other];
    const { sidebar } = await openSession(user, current, {
      getSessions: () => sessions,
      getMessagesById: () => [],
    });
    let finalCalls = 0;
    let startCalls = 0;
    worker.use(
      http.post(deleteCleanupUrl(other.id), () => {
        startCalls += 1;
        return HttpResponse.json(other, { status: 202 });
      }),
      http.delete(sessionUrl(other.id), () => {
        finalCalls += 1;
        sessions = [current];
        return new HttpResponse(null, { status: 204 });
      }),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${other.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(within(dialog).getByText('Cleanup complete')).toBeInTheDocument();
    expect(startCalls).toBe(0);
    const finalButton = within(dialog).getByRole('button', {
      name: 'Final cleanup / Delete session',
    });
    expect(finalButton).toBeEnabled();
    await user.click(finalButton);
    await waitFor(() => expect(finalCalls).toBe(1));
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.getByRole('heading', { level: 1, name: 'Current app' }),
    ).toBeInTheDocument();
    expect(
      within(sidebar).queryByRole('button', { name: /^Other app/ }),
    ).not.toBeInTheDocument();
    expect(MockWebSocket.instances).toHaveLength(2);
    const targetSocket = socketAt(1);
    expect(targetSocket.url).toBe(
      `ws://${location.host}/api/sessions/${OTHER_SESSION_ID}/ws`,
    );
    expect(targetSocket.closedByClient).toBe(true);
    expect(MockWebSocket.instances[0]?.closedByClient).toBe(false);
    await waitFor(() =>
      expect(
        within(sidebar).getByRole('button', { name: /^Current app/ }),
      ).toHaveFocus(),
    );
  });

  test('Should subscribe to the target WebSocket and stream live progress for a non-selected idle session', async () => {
    const user = userEvent.setup();
    const current = makeSession({ title: 'Current app' });
    const other = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Other app',
      updated_at: '2026-12-18T11:55:00Z',
    });
    let sessions = [current, other];
    const { sidebar } = await openSession(user, current, {
      getSessions: () => sessions,
      getMessagesById: () => [],
    });
    expect(MockWebSocket.instances).toHaveLength(1);
    let startCalls = 0;
    let startBody: string | null = null;
    let finalCalls = 0;
    worker.use(
      http.post(deleteCleanupUrl(other.id), async ({ request }) => {
        startCalls += 1;
        startBody = await request.text();
        return HttpResponse.json(
          {
            ...other,
            status: 'deleting',
            updated_at: '2026-12-18T12:30:00Z',
          },
          { status: 202 },
        );
      }),
      http.delete(sessionUrl(other.id), () => {
        finalCalls += 1;
        sessions = [current];
        return new HttpResponse(null, { status: 204 });
      }),
    );

    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${other.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(
      await within(dialog).findByText('Starting cleanup…'),
    ).toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    const targetSocket = socketAt(1);
    expect(targetSocket.url).toBe(
      `ws://${location.host}/api/sessions/${other.id}/ws`,
    );
    expect(startCalls).toBe(0);
    await connectSocket(targetSocket, other);
    await waitFor(() => expect(startCalls).toBe(1));
    await waitFor(() => expect(startBody).toBe(''));
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    await emitFrame(targetSocket, {
      type: 'session',
      session: {
        ...other,
        status: 'deleting',
        last_error: null,
        updated_at: '2026-12-18T12:30:01Z',
      },
    });
    await emitFrame(targetSocket, {
      type: 'status',
      session_id: other.id,
      status: 'deleting',
    });
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'pending',
      'pending',
      'pending',
    ]);
    const finalButton = within(dialog).getByRole('button', {
      name: 'Final cleanup / Delete session',
    });
    expect(finalButton).toBeDisabled();

    await emitFrame(
      targetSocket,
      makeDeleteProgressFrame({ session_id: other.id }),
    );
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'active',
      'pending',
      'pending',
    ]);
    expect(stepRow(dialog, 'take_site_offline')).toHaveAttribute(
      'aria-current',
      'step',
    );
    await emitFrame(
      targetSocket,
      makeDeleteProgressFrame({
        session_id: other.id,
        status: 'deleting',
        steps: [
          {
            id: 'take_site_offline',
            label: 'Take website offline',
            status: 'done',
          },
          {
            id: 'clean_files',
            label: 'Clean session files',
            status: 'active',
          },
          {
            id: 'remove_config',
            label: 'Remove publication config',
            status: 'pending',
          },
        ],
        current_step: 'clean_files',
      }),
    );
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'active',
      'pending',
    ]);
    expect(finalButton).toBeDisabled();

    await emitFrame(
      targetSocket,
      makeDeleteProgressFrame({
        session_id: other.id,
        ...makeReadyProgress(),
      }),
    );
    expect(
      await within(dialog).findByText('Cleanup complete'),
    ).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'done',
      'done',
    ]);
    expect(finalButton).toBeEnabled();
    expect(
      screen.getByRole('heading', { level: 1, name: 'Current app' }),
    ).toBeInTheDocument();

    await user.click(finalButton);
    await waitFor(() => expect(finalCalls).toBe(1));
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      within(sidebar).queryByRole('button', { name: /^Other app/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 1, name: 'Current app' }),
    ).toBeInTheDocument();
    await waitFor(() => expect(targetSocket.closedByClient).toBe(true));
    expect(MockWebSocket.instances).toHaveLength(2);
  });

  test('Should show live progress for viewing a non-selected deleting session', async () => {
    const user = userEvent.setup();
    const current = makeSession({ title: 'Current app' });
    const other = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Deleting other app',
      status: 'deleting',
      updated_at: '2026-12-18T11:55:00Z',
    });
    const sessions = [current, other];
    const { sidebar } = await openSession(user, current, {
      getSessions: () => sessions,
      getMessagesById: () => [],
    });
    let startCalls = 0;
    worker.use(
      http.post(deleteCleanupUrl(other.id), () => {
        startCalls += 1;
        return HttpResponse.json(other, { status: 202 });
      }),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${other.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    const targetSocket = socketAt(1);
    expect(startCalls).toBe(0);
    await connectSocket(targetSocket, other);
    await emitFrame(
      targetSocket,
      makeDeleteProgressFrame({
        session_id: other.id,
        status: 'deleting',
        steps: [
          {
            id: 'take_site_offline',
            label: 'Take website offline',
            status: 'done',
          },
          {
            id: 'clean_files',
            label: 'Clean session files',
            status: 'active',
          },
          {
            id: 'remove_config',
            label: 'Remove publication config',
            status: 'pending',
          },
        ],
        current_step: 'clean_files',
      }),
    );
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'active',
      'pending',
    ]);
    expect(stepRow(dialog, 'clean_files')).toHaveAttribute(
      'data-step-status',
      'active',
    );
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(targetSocket.closedByClient).toBe(true);
  });

  test('Should show live error and Retry progress for a non-selected delete_failed session', async () => {
    const user = userEvent.setup();
    const current = makeSession({ title: 'Current app' });
    const other = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Failed other app',
      status: 'delete_failed',
      last_error: 'Disk full while cleaning files',
      updated_at: '2026-12-18T11:55:00Z',
    });
    const sessions = [current, other];
    const { sidebar } = await openSession(user, current, {
      getSessions: () => sessions,
      getMessagesById: () => [],
    });
    let startCalls = 0;
    worker.use(
      http.post(deleteCleanupUrl(other.id), async ({ request }) => {
        startCalls += 1;
        expect(await request.text()).toBe('');
        return HttpResponse.json(
          {
            ...other,
            status: 'deleting',
            last_error: null,
            updated_at: `2026-12-18T12:3${startCalls}:00Z`,
          },
          { status: 202 },
        );
      }),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${other.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(within(dialog).getByText('Deletion failed')).toBeInTheDocument();
    expect(
      within(dialog).getByText('Disk full while cleaning files'),
    ).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'pending',
      'pending',
      'pending',
    ]);
    const finalButton = within(dialog).getByRole('button', {
      name: 'Final cleanup / Delete session',
    });
    expect(finalButton).toBeDisabled();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    const targetSocket = socketAt(1);
    await connectSocket(targetSocket, other);

    await user.click(
      within(dialog).getByRole('button', { name: 'Retry cleanup' }),
    );
    await waitFor(() => expect(startCalls).toBe(1));
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'pending',
      'pending',
      'pending',
    ]);
    expect(finalButton).toBeDisabled();

    await emitFrame(
      targetSocket,
      makeDeleteProgressFrame({
        session_id: other.id,
        ...makeFailedProgress(),
      }),
    );
    expect(
      await within(dialog).findByText('Deletion failed'),
    ).toBeInTheDocument();
    expect(stepRow(dialog, 'clean_files')).toHaveAttribute(
      'data-step-status',
      'error',
    );
    expect(stepRow(dialog, 'clean_files')).toMatchTextContent(
      /Permission denied while removing files/,
    );
    expect(finalButton).toBeDisabled();

    await user.click(
      within(dialog).getByRole('button', { name: 'Retry cleanup' }),
    );
    await waitFor(() => expect(startCalls).toBe(2));
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    await emitFrame(
      targetSocket,
      makeDeleteProgressFrame({
        session_id: other.id,
        ...makeReadyProgress(),
      }),
    );
    expect(
      await within(dialog).findByText('Cleanup complete'),
    ).toBeInTheDocument();
    expect(finalButton).toBeEnabled();
  });

  test('Should remove a non-selected session on target WebSocket session_deleted without reconnecting', async () => {
    const user = userEvent.setup();
    const current = makeSession({ title: 'Current app' });
    const other = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Remote other app',
      status: 'delete_ready',
      updated_at: '2026-12-18T11:55:00Z',
    });
    let sessions = [current, other];
    const { sidebar } = await openSession(user, current, {
      getSessions: () => sessions,
      getMessagesById: () => [],
    });
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${other.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(within(dialog).getByText('Cleanup complete')).toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    const targetSocket = socketAt(1);
    await connectSocket(targetSocket, other);
    sessions = [current];

    await act(async () => {
      targetSocket.emitAndServerClose(makeSessionDeletedFrame(other.id));
    });
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      within(sidebar).queryByRole('button', { name: /^Remote other app/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 1, name: 'Current app' }),
    ).toBeInTheDocument();
    expect(targetSocket.closedByClient).toBe(true);
    const instanceCount = MockWebSocket.instances.length;
    await new Promise((resolve) => setTimeout(resolve, 120));
    expect(MockWebSocket.instances).toHaveLength(instanceCount);
  });

  test('Should clear stale target progress on dedicated socket reconnect and then accept fresh frames', async () => {
    const user = userEvent.setup();
    const current = makeSession({ title: 'Current app' });
    const other = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Reconnect other app',
      status: 'deleting',
      updated_at: '2026-12-18T11:55:00Z',
    });
    let sessions = [current, other];
    const { sidebar } = await openSession(user, current, {
      getSessions: () => sessions,
      getMessagesById: () => [],
    });
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${other.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    const firstTarget = socketAt(1);
    await connectSocket(firstTarget, other);
    await emitFrame(
      firstTarget,
      makeDeleteProgressFrame({
        session_id: other.id,
        status: 'deleting',
        steps: [
          {
            id: 'take_site_offline',
            label: 'Take website offline',
            status: 'done',
          },
          {
            id: 'clean_files',
            label: 'Clean session files',
            status: 'active',
          },
          {
            id: 'remove_config',
            label: 'Remove publication config',
            status: 'pending',
          },
        ],
        current_step: 'clean_files',
      }),
    );
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'active',
      'pending',
    ]);

    const refreshedOther = {
      ...other,
      status: 'delete_failed' as const,
      last_error: 'Reconnect fallback failure',
      updated_at: '2026-12-18T12:40:00Z',
    };
    sessions = [current, refreshedOther];
    await closeSocketFromServer(firstTarget);
    await waitFor(() =>
      expect(stepRows(dialog).map((step) => step.status)).toEqual([
        'pending',
        'pending',
        'pending',
      ]),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(3), {
      timeout: 1500,
    });
    const secondTarget = latestSocket();
    expect(secondTarget.url).toBe(
      `ws://${location.host}/api/sessions/${other.id}/ws`,
    );
    await connectSocket(secondTarget, refreshedOther);
    expect(
      await within(dialog).findByText('Deletion failed'),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText('Reconnect fallback failure'),
    ).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'pending',
      'pending',
      'pending',
    ]);
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();
    expect(
      within(dialog).getByRole('button', { name: 'Retry cleanup' }),
    ).toBeEnabled();

    await emitFrame(
      secondTarget,
      makeDeleteProgressFrame({
        session_id: other.id,
        ...makeFailedProgress(),
      }),
    );
    expect(stepRow(dialog, 'clean_files')).toHaveAttribute(
      'data-step-status',
      'error',
    );
    await emitFrame(
      secondTarget,
      makeDeleteProgressFrame({
        session_id: other.id,
        ...makeReadyProgress(),
      }),
    );
    expect(
      await within(dialog).findByText('Cleanup complete'),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeEnabled();
  });

  test('Should close and reset the dialog when its target disappears from a list refresh', async () => {
    const user = userEvent.setup();
    const current = makeSession({ title: 'Current app' });
    const pending = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Vanishing app',
      updated_at: '2026-12-18T11:55:00Z',
    });
    const third = makeSession({
      id: '33333333-3333-4333-8333-333333333333',
      title: 'Third failed app',
      status: 'delete_failed',
      last_error: 'Third app cleanup failed',
      updated_at: '2026-12-18T11:54:00Z',
    });
    let sessions = [current, pending, third];
    const { sidebar } = await openSession(user, current, {
      getSessions: () => sessions,
      getMessagesById: () => [],
    });
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${pending.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(
      await within(dialog).findByText('Starting cleanup…'),
    ).toBeInTheDocument();

    sessions = [current, third];
    await act(async () => {
      window.dispatchEvent(new Event('focus'));
    });
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      within(sidebar).queryByRole('button', { name: /^Vanishing app/ }),
    ).not.toBeInTheDocument();

    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${third.title}`,
      }),
    );
    const nextDialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(within(nextDialog).getByText('Deletion failed')).toBeInTheDocument();
    expect(
      within(nextDialog).getByText('Third app cleanup failed'),
    ).toBeInTheDocument();
    expect(
      within(nextDialog).queryByText('Starting cleanup…'),
    ).not.toBeInTheDocument();
  });

  test('Should show refresh loading and error feedback for a non-selected deletion-status target', async () => {
    const user = userEvent.setup();
    const current = makeSession({ title: 'Current app' });
    const other = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Deleting other app',
      status: 'deleting',
      updated_at: '2026-12-18T11:55:00Z',
    });
    const sessions = [current, other];
    const { sidebar } = await openSession(user, current, {
      getSessions: () => sessions,
      getMessagesById: () => [],
    });
    let refreshCalls = 0;
    let releaseRefresh: (() => void) | undefined;
    worker.use(
      http.get(sessionUrl(other.id), async () => {
        refreshCalls += 1;
        if (refreshCalls === 1) {
          await new Promise<void>((resolve) => {
            releaseRefresh = resolve;
          });
          return HttpResponse.json(
            {
              error: {
                code: 'internal_error',
                message: 'Server exploded.',
              },
            },
            { status: 500 },
          );
        }
        return HttpResponse.json(other);
      }),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${other.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(
      await within(dialog).findByText('Refreshing session state…'),
    ).toBeInTheDocument();
    await waitFor(() => expect(releaseRefresh).toBeDefined());
    await act(async () => {
      releaseRefresh?.();
    });
    expect(
      await within(dialog).findByText('Could not refresh session state'),
    ).toBeInTheDocument();
    expect(within(dialog).getByText(/unexpected error/i)).toBeInTheDocument();
    await user.click(
      within(dialog).getByRole('button', { name: 'Retry refresh' }),
    );
    await waitFor(() => expect(refreshCalls).toBe(2));
    await waitFor(() =>
      expect(
        within(dialog).queryByText('Could not refresh session state'),
      ).not.toBeInTheDocument(),
    );
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
  });

  test('Should move focus to the welcome heading after final deletion of the last session', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Last app',
      status: 'delete_ready',
    });
    const { sidebar } = await openSession(user, session);
    worker.use(
      http.delete(
        sessionUrl(SESSION_ID),
        () => new HttpResponse(null, { status: 204 }),
      ),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    await user.click(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    const heading = await screen.findByRole('heading', {
      name: 'Build a site with Aether',
    });
    await waitFor(() => expect(heading).toHaveFocus());
  });

  test('Should remove a session locally when DELETE returns 404', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Already gone app',
      status: 'delete_ready',
    });
    const { sidebar } = await openSession(user, session);
    let finalCalls = 0;
    worker.use(
      http.delete(sessionUrl(SESSION_ID), () => {
        finalCalls += 1;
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
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(within(dialog).getByText('Cleanup complete')).toBeInTheDocument();
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeEnabled();
    await user.click(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    );
    await waitFor(() => expect(finalCalls).toBe(1));
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByRole('button', { name: /^Already gone app/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
  });

  test('Should refresh state and show a message on 409 cleanup_required without removing the session', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Not actually ready app',
      status: 'delete_ready',
    });
    const { sidebar } = await openSession(user, session);
    const refreshed = {
      ...session,
      status: 'delete_failed' as const,
      last_error: 'Cleanup interrupted on server',
      updated_at: '2026-12-18T12:16:00Z',
    };
    let getCalls = 0;
    worker.use(
      http.get(sessionUrl(SESSION_ID), () => {
        getCalls += 1;
        return HttpResponse.json(refreshed);
      }),
      http.delete(sessionUrl(SESSION_ID), () =>
        HttpResponse.json(
          {
            error: {
              code: 'cleanup_required',
              message: 'Staged cleanup has not completed.',
            },
          },
          { status: 409 },
        ),
      ),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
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
    await waitFor(() => expect(getCalls).toBe(1));
    expect(
      await within(dialog).findByText(/cleanup has not completed/i),
    ).toBeInTheDocument();
    expect(
      await within(dialog).findByText('Cleanup interrupted on server'),
    ).toBeInTheDocument();
    expect(finalButton).toBeDisabled();
    expect(
      within(dialog).getByRole('button', { name: 'Retry cleanup' }),
    ).toBeEnabled();
    expect(within(sidebar).getByText('Delete failed')).toBeInTheDocument();
    expect(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    ).toBeInTheDocument();
  });

  test('Should keep the dialog progressing on DELETE 409 delete_in_progress', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Still cleaning app',
      status: 'delete_ready',
    });
    const { sidebar } = await openSession(user, session);
    const deleting = {
      ...session,
      status: 'deleting' as const,
      last_error: null,
      updated_at: '2026-12-18T12:17:00Z',
    };
    worker.use(
      http.get(sessionUrl(SESSION_ID), () => HttpResponse.json(deleting)),
      http.delete(sessionUrl(SESSION_ID), () =>
        HttpResponse.json(
          {
            error: {
              code: 'delete_in_progress',
              message: 'Staged deletion cleanup is still running.',
            },
          },
          { status: 409 },
        ),
      ),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    await user.click(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    );
    expect(
      await within(dialog).findByText(/already running/i),
    ).toBeInTheDocument();
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();
    expect(within(sidebar).getByText('Deleting')).toBeInTheDocument();
  });

  test('Should keep the session and allow retrying final DELETE after 500 and network errors', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Stubborn final app',
      status: 'delete_ready',
    });
    const { sidebar } = await openSession(user, session);
    let finalCalls = 0;
    let finalBody: string | null = null;
    worker.use(
      http.delete(
        sessionUrl(SESSION_ID),
        async ({ request }) => {
          finalCalls += 1;
          finalBody = await request.text();
          return HttpResponse.json(
            {
              error: {
                code: 'internal_error',
                message: 'Residual file cleanup failed.',
              },
            },
            { status: 500 },
          );
        },
        { once: true },
      ),
      http.delete(
        sessionUrl(SESSION_ID),
        () => {
          finalCalls += 1;
          return HttpResponse.error();
        },
        { once: true },
      ),
      http.delete(
        sessionUrl(SESSION_ID),
        async ({ request }) => {
          finalCalls += 1;
          finalBody = await request.text();
          return new HttpResponse(null, { status: 204 });
        },
        { once: true },
      ),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    const finalButton = within(dialog).getByRole('button', {
      name: 'Final cleanup / Delete session',
    });
    await user.click(finalButton);
    expect(
      await within(dialog).findByText('Could not delete session'),
    ).toBeInTheDocument();
    expect(within(dialog).getByText(/unexpected error/i)).toBeInTheDocument();
    expect(finalButton).toBeEnabled();
    expect(within(sidebar).getByText(session.title)).toBeInTheDocument();
    expect(finalBody).toBe('');

    await user.click(finalButton);
    expect(
      await within(dialog).findByText(/could not reach/i),
    ).toBeInTheDocument();
    expect(finalButton).toBeEnabled();
    expect(finalCalls).toBe(2);

    await user.click(finalButton);
    await waitFor(() => expect(finalCalls).toBe(3));
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.getByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
  });

  test('Should close, remove and not reconnect on a session_deleted WebSocket frame', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Deleted elsewhere app',
      status: 'delete_ready',
    });
    const { socket, sidebar } = await openSession(user, session);
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    expect(
      await screen.findByRole('dialog', { name: 'Delete session' }),
    ).toBeInTheDocument();
    const instanceCount = MockWebSocket.instances.length;

    await act(async () => {
      socket.emitAndServerClose(makeSessionDeletedFrame(SESSION_ID));
    });

    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByRole('button', { name: /^Deleted elsewhere app/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(socket.closedByClient).toBe(true);
    await new Promise((resolve) => setTimeout(resolve, 120));
    expect(MockWebSocket.instances).toHaveLength(instanceCount);
  });

  test('Should preserve live progress while closed and refresh state when reopening after switching sessions', async () => {
    const user = userEvent.setup();
    const first = makeSession({ title: 'Active cleanup app' });
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Switched app',
      updated_at: '2026-12-18T11:55:00Z',
    });
    let sessions = [first, second];
    const { socket, sidebar } = await openSession(user, first, {
      getSessions: () => sessions,
      getMessagesById: () => [],
    });
    worker.use(
      http.post(deleteCleanupUrl(first.id), () =>
        HttpResponse.json(
          {
            ...first,
            status: 'deleting',
            updated_at: '2026-12-18T12:20:00Z',
          },
          { status: 202 },
        ),
      ),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${first.title}`,
      }),
    );
    let dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    await emitFrame(
      socket,
      makeDeleteProgressFrame({
        status: 'deleting',
        steps: [
          {
            id: 'take_site_offline',
            label: 'Take website offline',
            status: 'done',
          },
          {
            id: 'clean_files',
            label: 'Clean session files',
            status: 'active',
          },
          {
            id: 'remove_config',
            label: 'Remove publication config',
            status: 'pending',
          },
        ],
        current_step: 'clean_files',
      }),
    );
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'active',
      'pending',
    ]);

    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(within(sidebar).getByText('Deleting')).toBeInTheDocument();

    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${first.title}`,
      }),
    );
    dialog = await screen.findByRole('dialog', { name: 'Delete session' });
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'active',
      'pending',
    ]);

    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    await user.click(
      within(sidebar).getByRole('button', { name: /^Switched app/ }),
    );
    expect(
      await screen.findByRole('heading', { level: 1, name: 'Switched app' }),
    ).toBeInTheDocument();
    await waitFor(() => expect(socket.closedByClient).toBe(true));

    const readyFirst = {
      ...first,
      status: 'delete_ready' as const,
      published_url: null,
      published_at: null,
      updated_at: '2026-12-18T12:21:00Z',
    };
    sessions = [readyFirst, second];
    worker.use(
      http.get(sessionUrl(first.id), () => HttpResponse.json(readyFirst)),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${first.title}`,
      }),
    );
    dialog = await screen.findByRole('dialog', { name: 'Delete session' });
    expect(
      await within(dialog).findByText('Cleanup complete'),
    ).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'done',
      'done',
    ]);
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeEnabled();
    expect(
      screen.getByRole('heading', { level: 1, name: 'Switched app' }),
    ).toBeInTheDocument();
  });

  test('Should trap focus, expose dialog ARIA, close with Escape and restore focus', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Focus app',
      status: 'delete_ready',
    });
    const { sidebar } = await openSession(user, session);
    const trigger = within(sidebar).getByRole('button', {
      name: `Delete session ${session.title}`,
    });
    await user.click(trigger);
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAccessibleDescription(session.title);
    const closeButton = within(dialog).getByRole('button', {
      name: 'Close delete dialog',
    });
    const finalButton = within(dialog).getByRole('button', {
      name: 'Final cleanup / Delete session',
    });
    expect(closeButton).toHaveFocus();

    await user.tab();
    expect(finalButton).toHaveFocus();
    await user.tab();
    expect(closeButton).toHaveFocus();
    await user.tab({ shift: true });
    expect(finalButton).toHaveFocus();

    const orderedList = within(dialog).getByRole('list', {
      name: 'Deletion cleanup steps',
    });
    expect(
      within(orderedList)
        .getAllByRole('listitem')
        .map((item) => item.textContent),
    ).toEqual([
      'Take website offlineDone',
      'Clean session filesDone',
      'Remove publication configDone',
    ]);

    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
    expect(trigger).toHaveFocus();

    await user.click(trigger);
    await screen.findByRole('dialog', { name: 'Delete session' });
    await user.click(
      screen.getByRole('button', { name: 'Close delete dialog overlay' }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Delete session' }),
      ).not.toBeInTheDocument(),
    );
  });

  test('Should expose a session delete action in the mobile sessions drawer and close the drawer', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Mobile delete app' });
    let startCalls = 0;
    worker.use(
      ...baseHandlers(() => [session]),
      http.post(deleteCleanupUrl(SESSION_ID), async ({ request }) => {
        startCalls += 1;
        expect(await request.text()).toBe('');
        return HttpResponse.json(
          {
            ...session,
            status: 'deleting',
            updated_at: '2026-12-18T12:22:00Z',
          },
          { status: 202 },
        );
      }),
    );
    renderRoutes(createRoutes, { route: '/' });
    await screen.findByText(session.title);
    await user.click(screen.getByRole('button', { name: 'Open sessions' }));
    const drawer = await screen.findByRole('dialog', { name: 'Sessions' });
    await user.click(
      within(drawer).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(
      screen.queryByRole('dialog', { name: 'Sessions' }),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const targetSocket = latestSocket();
    expect(targetSocket.url).toBe(
      `ws://${location.host}/api/sessions/${SESSION_ID}/ws`,
    );
    expect(startCalls).toBe(0);
    await connectSocket(targetSocket, session);
    await waitFor(() => expect(startCalls).toBe(1));
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    expect(dialog).toHaveClass('max-h-[90dvh]');
  });

  test('Should render new deletion statuses in the sidebar with delete controls', async () => {
    const user = userEvent.setup();
    const deleting = makeSession({
      id: SESSION_ID,
      title: 'Deleting app',
      status: 'deleting',
      updated_at: '2026-12-18T12:30:00Z',
    });
    const ready = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Ready app',
      status: 'delete_ready',
      updated_at: '2026-12-18T12:29:00Z',
    });
    const failed = makeSession({
      id: '33333333-3333-4333-8333-333333333333',
      title: 'Failed delete app',
      status: 'delete_failed',
      last_error: 'Disk error',
      updated_at: '2026-12-18T12:28:00Z',
    });
    worker.use(
      ...baseHandlers(() => [deleting, ready, failed]),
      http.post(deleteCleanupUrl(SESSION_ID), () =>
        HttpResponse.json(deleting, { status: 202 }),
      ),
    );
    renderRoutes(createRoutes, { route: '/' });
    const sidebar = await screen.findByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(await within(sidebar).findByText('Deleting')).toBeInTheDocument();
    expect(within(sidebar).getByText('Ready to delete')).toBeInTheDocument();
    expect(within(sidebar).getByText('Delete failed')).toBeInTheDocument();
    expect(
      within(sidebar).getByRole('button', {
        name: 'Delete session Deleting app',
      }),
    ).toBeInTheDocument();
    expect(
      within(sidebar).getByRole('button', {
        name: 'Delete session Ready app',
      }),
    ).toBeInTheDocument();
    expect(
      within(sidebar).getByRole('button', {
        name: 'Delete session Failed delete app',
      }),
    ).toBeInTheDocument();
    // Opening the dialog for an already-deleting session must not re-POST.
    let postCalls = 0;
    worker.use(
      http.post(deleteCleanupUrl(SESSION_ID), () => {
        postCalls += 1;
        return HttpResponse.json(deleting, { status: 202 });
      }),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: 'Delete session Deleting app',
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(postCalls).toBe(0);
    expect(within(dialog).getByText('Deleting…')).toBeInTheDocument();
  });

  test('Should clear transient deletion progress on reconnect and derive the flowchart from refreshed status', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Reconnect delete app' });
    const { socket, sidebar } = await openSession(user, session);
    worker.use(
      http.post(deleteCleanupUrl(SESSION_ID), () =>
        HttpResponse.json(
          {
            ...session,
            status: 'deleting',
            last_error: null,
            updated_at: '2026-12-18T12:20:00Z',
          },
          { status: 202 },
        ),
      ),
    );
    await user.click(
      within(sidebar).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    expect(await within(dialog).findByText('Deleting…')).toBeInTheDocument();
    await emitFrame(
      socket,
      makeDeleteProgressFrame({
        status: 'deleting',
        steps: [
          {
            id: 'take_site_offline',
            label: 'Take website offline',
            status: 'done',
          },
          {
            id: 'clean_files',
            label: 'Clean session files',
            status: 'active',
          },
          {
            id: 'remove_config',
            label: 'Remove publication config',
            status: 'pending',
          },
        ],
        current_step: 'clean_files',
      }),
    );
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'active',
      'pending',
    ]);

    const readySession = {
      ...session,
      status: 'delete_ready' as const,
      published_url: null,
      published_at: null,
      updated_at: '2026-12-18T12:21:00Z',
    };
    worker.use(
      http.get(sessionUrl(SESSION_ID), () => HttpResponse.json(readySession)),
    );
    await closeSocketFromServer(socket);
    await waitFor(() =>
      expect(stepRows(dialog).map((step) => step.status)).toEqual([
        'pending',
        'pending',
        'pending',
      ]),
    );
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();

    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2), {
      timeout: 1500,
    });
    const second = latestSocket();
    await connectSocket(second, readySession);
    expect(
      await within(dialog).findByText('Cleanup complete'),
    ).toBeInTheDocument();
    expect(stepRows(dialog).map((step) => step.status)).toEqual([
      'done',
      'done',
      'done',
    ]);
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeEnabled();
  });
});

describe('DeleteDialog gating and presentation', () => {
  test('Should enable final delete only for delete_ready and never auto-trigger it', () => {
    const onFinalDelete = vi.fn();
    const onRetryCleanup = vi.fn();
    const onClose = vi.fn();
    const disabledStatuses: Session['status'][] = [
      'idle',
      'queued',
      'generating',
      'publishing',
      'failed',
      'deleting',
      'delete_failed',
    ];
    for (const status of disabledStatuses) {
      const view = render(
        <DeleteDialog
          finalError={null}
          finalPending={false}
          onClose={onClose}
          onFinalDelete={onFinalDelete}
          onRetryCleanup={onRetryCleanup}
          session={makeSession({
            status,
            last_error: status === 'delete_failed' ? 'Cleanup failed' : null,
          })}
          snapshot={null}
          startError={null}
          startPending={false}
        />,
      );
      const dialog = screen.getByRole('dialog', { name: 'Delete session' });
      expect(
        within(dialog).getByRole('button', {
          name: 'Final cleanup / Delete session',
        }),
      ).toBeDisabled();
      expect(onFinalDelete).not.toHaveBeenCalled();
      expect(onRetryCleanup).not.toHaveBeenCalled();
      view.unmount();
    }

    const readyView = render(
      <DeleteDialog
        finalError={null}
        finalPending={false}
        onClose={onClose}
        onFinalDelete={onFinalDelete}
        onRetryCleanup={onRetryCleanup}
        session={makeSession({ status: 'delete_ready' })}
        snapshot={null}
        startError={null}
        startPending={false}
      />,
    );
    expect(
      screen.getByRole('button', { name: 'Final cleanup / Delete session' }),
    ).toBeEnabled();
    expect(onFinalDelete).not.toHaveBeenCalled();

    readyView.rerender(
      <DeleteDialog
        finalError={null}
        finalPending
        onClose={onClose}
        onFinalDelete={onFinalDelete}
        onRetryCleanup={onRetryCleanup}
        session={makeSession({ status: 'delete_ready' })}
        snapshot={null}
        startError={null}
        startPending={false}
      />,
    );
    expect(
      screen.getByRole('button', { name: 'Final cleanup / Delete session' }),
    ).toBeDisabled();

    // Even a ready-looking snapshot must not unlock final delete unless the
    // session status itself is delete_ready.
    readyView.rerender(
      <DeleteDialog
        finalError={null}
        finalPending={false}
        onClose={onClose}
        onFinalDelete={onFinalDelete}
        onRetryCleanup={onRetryCleanup}
        session={makeSession({ status: 'deleting' })}
        snapshot={makeReadyProgress()}
        startError={null}
        startPending={false}
      />,
    );
    expect(
      screen.getByRole('button', { name: 'Final cleanup / Delete session' }),
    ).toBeDisabled();
    readyView.rerender(
      <DeleteDialog
        finalError={null}
        finalPending={false}
        onClose={onClose}
        onFinalDelete={onFinalDelete}
        onRetryCleanup={onRetryCleanup}
        session={makeSession({ status: 'idle' })}
        snapshot={makeReadyProgress()}
        startError={null}
        startPending={false}
      />,
    );
    expect(
      screen.getByRole('button', { name: 'Final cleanup / Delete session' }),
    ).toBeDisabled();
    expect(onFinalDelete).not.toHaveBeenCalled();
    readyView.rerender(
      <DeleteDialog
        finalError={null}
        finalPending={false}
        onClose={onClose}
        onFinalDelete={onFinalDelete}
        onRetryCleanup={onRetryCleanup}
        session={makeSession({ status: 'delete_ready' })}
        snapshot={{
          ...makeReadyProgress(),
          steps: [
            {
              id: 'take_site_offline',
              label: 'Take website offline',
              status: 'pending',
            },
            {
              id: 'clean_files',
              label: 'Clean session files',
              status: 'pending',
            },
            {
              id: 'remove_config',
              label: 'Remove publication config',
              status: 'pending',
            },
          ],
          current_step: 'take_site_offline',
        }}
        startError={null}
        startPending={false}
      />,
    );
    const fallbackDialog = screen.getByRole('dialog', {
      name: 'Delete session',
    });
    expect(stepRows(fallbackDialog).map((step) => step.status)).toEqual([
      'done',
      'done',
      'done',
    ]);
    expect(
      screen.getByRole('button', { name: 'Final cleanup / Delete session' }),
    ).toBeEnabled();
    expect(onFinalDelete).not.toHaveBeenCalled();
    readyView.unmount();
  });

  test('Should preserve server labels, render connectors and gate Retry controls', () => {
    const props = {
      finalError: null,
      finalPending: false,
      onClose: vi.fn(),
      onFinalDelete: vi.fn(),
      onRetryCleanup: vi.fn(),
      startError: null,
      startPending: false,
    };
    const snapshot = makeDeleteProgress({
      status: 'deleting',
      steps: [
        {
          id: 'take_site_offline',
          label: 'Server label: offline',
          status: 'active',
        },
        {
          id: 'clean_files',
          label: 'Server label: clean files',
          status: 'pending',
        },
        {
          id: 'remove_config',
          label: 'Server label: config',
          status: 'pending',
        },
      ],
      current_step: 'take_site_offline',
    });
    const view = render(
      <DeleteDialog
        {...props}
        session={makeSession({ status: 'deleting' })}
        snapshot={snapshot}
      />,
    );
    const dialog = screen.getByRole('dialog', { name: 'Delete session' });
    expect(
      within(dialog).getByText('Server label: offline'),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText('Server label: clean files'),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText('Server label: config'),
    ).toBeInTheDocument();
    expect(
      dialog.querySelectorAll('[data-flow-connector="true"]'),
    ).toHaveLength(2);
    expect(stepRow(dialog, 'take_site_offline')).toHaveAttribute(
      'aria-current',
      'step',
    );
    expect(
      within(dialog).queryByRole('button', { name: 'Retry cleanup' }),
    ).not.toBeInTheDocument();

    view.rerender(
      <DeleteDialog
        {...props}
        session={makeSession({
          status: 'delete_failed',
          last_error: 'Falling over',
        })}
        snapshot={null}
      />,
    );
    expect(
      within(dialog).getByRole('button', { name: 'Retry cleanup' }),
    ).toBeEnabled();
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();

    view.rerender(
      <DeleteDialog
        {...props}
        session={makeSession({
          status: 'delete_failed',
          last_error: 'Falling over',
        })}
        snapshot={null}
        startPending
      />,
    );
    expect(
      within(dialog).getByRole('button', { name: 'Retry cleanup' }),
    ).toBeDisabled();

    view.rerender(
      <DeleteDialog
        {...props}
        session={makeSession({ status: 'idle' })}
        snapshot={null}
        startError={{ message: 'Server exploded.', retryable: true }}
      />,
    );
    expect(
      within(dialog).getByRole('button', { name: 'Retry cleanup' }),
    ).toBeEnabled();
    expect(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    ).toBeDisabled();

    // Retry from cleanup_required after refreshing to idle/failed stays
    // available even though the session has no deletion status.
    view.rerender(
      <DeleteDialog
        {...props}
        finalError="Cleanup has not completed yet."
        session={makeSession({ status: 'failed' })}
        snapshot={null}
        startError={null}
      />,
    );
    expect(
      within(dialog).getByRole('button', { name: 'Retry cleanup' }),
    ).toBeEnabled();
    view.unmount();
  });
});
