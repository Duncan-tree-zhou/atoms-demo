import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { seedMockSession, setMockAuthUser } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import { env } from '@/shared/config/env';
import {
  connectSocket,
  installMockWebSocket,
  latestSocket,
  makeHistory,
  makeMessage,
  makeSession,
  SESSION_ID,
  sessionUrl,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';
import type { Session, SessionStatus } from '../types';
import { ChatView } from './ChatView';

const transcriptUrl = (id = SESSION_ID) =>
  `${env.API_URL}/sessions/${id}/transcript.md`;

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function renderChatView({
  session,
  messages = [],
  onSessionSnapshot = vi.fn(),
}: {
  session: Session;
  messages?: ReturnType<typeof makeMessage>[];
  onSessionSnapshot?: (session: Session) => void;
}) {
  seedMockSession({ session, messages });
  return render(
    <div style={{ display: 'flex', height: '800px', width: '100%' }}>
      <ChatView
        activeTab="chat"
        onDeleteSession={vi.fn()}
        onPublished={vi.fn()}
        onSessionSnapshot={onSessionSnapshot}
        onStatus={vi.fn()}
        onTabChange={vi.fn()}
        sessionId={session.id}
      />
    </div>,
  );
}

async function waitForHeading(title: string) {
  return screen.findByRole('heading', { level: 1, name: title });
}

function spyDownloads() {
  const clicks: { download: string; href: string; rel: string }[] = [];
  const blobs: Blob[] = [];
  const createSpy = vi
    .spyOn(URL, 'createObjectURL')
    .mockImplementation((blob) => {
      blobs.push(blob as Blob);
      return 'blob:transcript-download';
    });
  const revokeSpy = vi
    .spyOn(URL, 'revokeObjectURL')
    .mockImplementation(() => undefined);
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    clicks.push({
      download: this.download,
      href: this.getAttribute('href') ?? '',
      rel: this.rel,
    });
  });
  return { clicks, blobs, createSpy, revokeSpy };
}

function transcriptResponse(
  markdown = '# Bakery\n\n## You\n\nHello\n',
  headers: Record<string, string> = {},
): Response {
  return new Response(markdown, {
    status: 200,
    headers: {
      'Content-Type': 'text/markdown; charset=utf-8',
      'Content-Disposition':
        'attachment; filename="aether-11111111-transcript.md"',
      ...headers,
    },
  });
}

beforeEach(async () => {
  await page.viewport(1280, 800);
  installMockWebSocket();
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Chat header session rename', () => {
  test('Should rename a session inline and update both the header and sidebar title', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Old bakery' });
    seedMockSession({ session, messages: makeHistory() });
    const postedBodies: unknown[] = [];
    worker.use(
      http.patch(sessionUrl(SESSION_ID), async ({ request }) => {
        const text = await request.text();
        postedBodies.push(text);
        const body = JSON.parse(text) as { title?: string };
        const updated: Session = {
          ...session,
          title: (body.title ?? '').trim(),
          updated_at: '2026-12-20T08:00:00Z',
        };
        seedMockSession({ session: updated, messages: makeHistory() });
        return HttpResponse.json(updated);
      }),
    );

    renderRoutes(createRoutes, { route: '/' });
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    await user.click(
      await within(sidebar).findByRole('button', { name: /^Old bakery/ }),
    );
    await waitForHeading('Old bakery');
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await connectSocket(latestSocket(), session);

    const renameButton = screen.getByRole('button', {
      name: 'Rename session',
    });
    expect(renameButton).toBeEnabled();
    await user.click(renameButton);

    const input = screen.getByLabelText('Session title');
    expect(input).toHaveValue('Old bakery');
    expect(input).toHaveAttribute('maxLength', '200');
    await waitFor(() => expect(input).toHaveFocus());

    await user.clear(input);
    await user.type(input, '  New bakery  ');
    await user.keyboard('{Enter}');

    expect(
      await screen.findByRole('heading', { level: 1, name: 'New bakery' }),
    ).toBeInTheDocument();
    expect(input).not.toBeInTheDocument();
    expect(within(sidebar).getByText('New bakery')).toBeInTheDocument();
    expect(within(sidebar).queryByText('Old bakery')).not.toBeInTheDocument();
    expect(postedBodies).toEqual([JSON.stringify({ title: 'New bakery' })]);
    expect(
      screen.getByRole('button', { name: 'Rename session' }),
    ).toBeEnabled();
  });

  test('Should block empty, whitespace-only and unchanged titles, and recover after a server error while preserving the input', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Bakery' });
    const pending = deferred<Response>();
    const bodies: string[] = [];
    let calls = 0;
    worker.use(
      http.patch(sessionUrl(SESSION_ID), async ({ request }) => {
        calls += 1;
        const text = await request.text();
        bodies.push(text);
        if (calls === 1) return pending.promise;
        const body = JSON.parse(text) as { title: string };
        return HttpResponse.json({
          ...session,
          title: body.title.trim(),
          updated_at: '2026-12-20T08:00:00Z',
        });
      }),
    );

    const onSessionSnapshot = vi.fn<(session: Session) => void>();
    renderChatView({ session, onSessionSnapshot });
    await waitForHeading('Bakery');
    onSessionSnapshot.mockClear();

    await user.click(screen.getByRole('button', { name: 'Rename session' }));
    const input = screen.getByLabelText('Session title');
    const save = screen.getByRole('button', { name: 'Save' });

    expect(save).toBeDisabled();
    await user.keyboard('{Enter}');
    await user.clear(input);
    expect(save).toBeDisabled();
    await user.keyboard('{Enter}');
    await user.type(input, '   ');
    expect(save).toBeDisabled();
    await user.keyboard('{Enter}');
    await user.clear(input);
    await user.type(input, 'Bakery');
    expect(save).toBeDisabled();
    await user.keyboard('{Enter}');
    expect(calls).toBe(0);

    await user.clear(input);
    await user.type(input, '  Renamed bakery  ');
    expect(save).toBeEnabled();
    await user.click(save);

    expect(
      await screen.findByRole('button', { name: 'Saving…' }),
    ).toBeDisabled();
    await waitFor(() => expect(calls).toBe(1));
    expect(bodies).toEqual([JSON.stringify({ title: 'Renamed bakery' })]);

    await act(async () => {
      pending.resolve(
        HttpResponse.json(
          { error: { code: 'internal_error', message: 'Rename failed.' } },
          { status: 500 },
        ),
      );
    });

    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText('Could not rename session')).toBeVisible();
    expect(
      within(alert).getByText(
        'The Aether server hit an unexpected error. Please try again.',
      ),
    ).toBeVisible();
    expect(input).toHaveValue('  Renamed bakery  ');
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
    expect(onSessionSnapshot).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(
      await screen.findByRole('heading', { level: 1, name: 'Renamed bakery' }),
    ).toBeInTheDocument();
    expect(screen.queryByLabelText('Session title')).not.toBeInTheDocument();
    expect(onSessionSnapshot).toHaveBeenLastCalledWith(
      expect.objectContaining({ title: 'Renamed bakery' }),
    );
  });

  test('Should cancel rename with Escape or Cancel without sending a request', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Bakery' });
    let calls = 0;
    worker.use(
      http.patch(sessionUrl(SESSION_ID), () => {
        calls += 1;
        return HttpResponse.json({ ...session, title: 'Changed' });
      }),
    );
    renderChatView({ session });
    await waitForHeading('Bakery');

    const renameButton = screen.getByRole('button', {
      name: 'Rename session',
    });
    await user.click(renameButton);
    const input = screen.getByLabelText('Session title');
    await user.clear(input);
    await user.type(input, 'Discarded title');
    await user.keyboard('{Escape}');

    expect(screen.queryByLabelText('Session title')).not.toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 1, name: 'Bakery' }),
    ).toBeInTheDocument();
    expect(calls).toBe(0);
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: 'Rename session' }),
      ).toHaveFocus(),
    );

    await user.click(screen.getByRole('button', { name: 'Rename session' }));
    await user.type(screen.getByLabelText('Session title'), 'More changes');
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByLabelText('Session title')).not.toBeInTheDocument();
    expect(calls).toBe(0);
  });

  test('Should disable the rename button for deletion statuses while keeping transcript export enabled', async () => {
    const statuses: SessionStatus[] = [
      'deleting',
      'delete_ready',
      'delete_failed',
    ];
    for (const status of statuses) {
      const session = makeSession({
        title: `Session ${status}`,
        status,
      });
      const { unmount } = renderChatView({ session });
      await waitForHeading(session.title);
      const renameButton = screen.getByRole('button', {
        name: 'Rename session',
      });
      expect(renameButton).toBeDisabled();
      expect(
        screen.getByRole('button', { name: 'Export transcript' }),
      ).toBeEnabled();
      unmount();
    }
  });

  test('Should support keyboard activation and cancel with Escape from the input, Save and Cancel', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Keyboard bakery' });
    let patchCalls = 0;
    worker.use(
      http.patch(sessionUrl(SESSION_ID), () => {
        patchCalls += 1;
        return HttpResponse.json({ ...session, title: 'Should not happen' });
      }),
    );
    renderChatView({ session });
    await waitForHeading('Keyboard bakery');
    const getRenameButton = () =>
      screen.getByRole('button', { name: 'Rename session' });

    getRenameButton().focus();
    expect(getRenameButton()).toHaveFocus();
    await user.keyboard('{Enter}');
    let input = await screen.findByLabelText('Session title');
    await waitFor(() => expect(input).toHaveFocus());
    expect(input).toHaveValue('Keyboard bakery');
    await user.keyboard('{Escape}');
    expect(screen.queryByLabelText('Session title')).not.toBeInTheDocument();
    await waitFor(() => expect(getRenameButton()).toHaveFocus());

    await user.keyboard('{Enter}');
    input = await screen.findByLabelText('Session title');
    await waitFor(() => expect(input).toHaveFocus());
    await user.clear(input);
    await user.type(input, 'Updated from Save');
    await user.tab();
    expect(screen.getByRole('button', { name: 'Save' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(screen.queryByLabelText('Session title')).not.toBeInTheDocument();
    await waitFor(() => expect(getRenameButton()).toHaveFocus());

    await user.keyboard('{Enter}');
    input = await screen.findByLabelText('Session title');
    await waitFor(() => expect(input).toHaveFocus());
    await user.clear(input);
    await user.type(input, 'Updated from Cancel');
    await user.tab();
    await user.tab();
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(screen.queryByLabelText('Session title')).not.toBeInTheDocument();
    await waitFor(() => expect(getRenameButton()).toHaveFocus());
    expect(patchCalls).toBe(0);
  });

  test('Should ignore Enter and Escape while an IME composition is active', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'IME bakery' });
    let patchCalls = 0;
    worker.use(
      http.patch(sessionUrl(SESSION_ID), () => {
        patchCalls += 1;
        return HttpResponse.json({
          ...session,
          title: 'Committed title',
          updated_at: '2026-12-20T08:00:00Z',
        });
      }),
    );
    renderChatView({ session });
    await waitForHeading('IME bakery');
    await user.click(screen.getByRole('button', { name: 'Rename session' }));
    const input = screen.getByLabelText('Session title');
    await user.clear(input);
    await user.type(input, '新しい');
    fireEvent.keyDown(input, { key: 'Enter', isComposing: true });
    expect(screen.getByLabelText('Session title')).toBeInTheDocument();
    expect(patchCalls).toBe(0);
    fireEvent.keyDown(input, { key: 'Escape', isComposing: true });
    expect(screen.getByLabelText('Session title')).toBeInTheDocument();
    expect(patchCalls).toBe(0);

    await user.keyboard('{Enter}');
    await waitFor(() => expect(patchCalls).toBe(1));
    expect(
      await screen.findByRole('heading', {
        level: 1,
        name: 'Committed title',
      }),
    ).toBeInTheDocument();
  });
});

describe('Chat header transcript export', () => {
  test('Should export the transcript with a busy state, sanitized filename, blob content and delayed revoke', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Bakery transcript' });
    const messages = [
      makeMessage('u1', 'user', 'Build a bakery', '2026-12-18T12:01:00Z'),
      makeMessage('a1', 'assistant', 'Built it.', '2026-12-18T12:02:00Z'),
    ];
    const pending = deferred<Response>();
    let calls = 0;
    worker.use(
      http.get(transcriptUrl(SESSION_ID), async () => {
        calls += 1;
        return pending.promise;
      }),
    );
    const { clicks, blobs, createSpy, revokeSpy } = spyDownloads();
    renderChatView({ session, messages });
    await waitForHeading('Bakery transcript');

    const exportButton = screen.getByRole('button', {
      name: 'Export transcript',
    });
    expect(exportButton).toBeEnabled();
    await user.click(exportButton);

    const busyButton = screen.getByRole('button', {
      name: 'Exporting transcript',
    });
    expect(busyButton).toBeDisabled();
    expect(busyButton).toHaveAttribute('aria-busy', 'true');
    expect(busyButton).toHaveTextContent('Exporting…');
    await waitFor(() => expect(calls).toBe(1));
    expect(clicks).toHaveLength(0);

    busyButton.click();
    busyButton.click();
    expect(calls).toBe(1);
    expect(clicks).toHaveLength(0);

    const markdown = '# Bakery transcript\n\n## You\n\nBuild a bakery\n';
    await act(async () => {
      pending.resolve(
        transcriptResponse(markdown, {
          'Content-Disposition':
            'attachment; filename="../../my transcript.md"',
        }),
      );
    });

    await waitFor(() => expect(clicks).toHaveLength(1));
    expect(clicks[0]).toEqual({
      download: 'my-transcript.md',
      href: 'blob:transcript-download',
      rel: 'noopener',
    });
    expect(createSpy).toHaveBeenCalledTimes(1);
    expect(blobs[0]).toBeInstanceOf(Blob);
    expect(blobs[0]?.type).toContain('text/markdown');
    await expect(blobs[0]?.text()).resolves.toBe(markdown);
    expect(document.querySelectorAll('a[download]')).toHaveLength(0);
    expect(
      await screen.findByRole('button', { name: 'Export transcript' }),
    ).toBeEnabled();
    expect(revokeSpy).not.toHaveBeenCalled();
    await waitFor(
      () => expect(revokeSpy).toHaveBeenCalledWith('blob:transcript-download'),
      { timeout: 2000 },
    );
  });

  test('Should show an inline error alert on failure and allow retrying, and suppress UI errors on 401', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Bakery export error' });
    let calls = 0;
    worker.use(
      http.get(transcriptUrl(SESSION_ID), () => {
        calls += 1;
        if (calls === 1) {
          return HttpResponse.json(
            { error: { code: 'internal_error', message: 'Export failed.' } },
            { status: 500 },
          );
        }
        return transcriptResponse('# Bakery export error\n');
      }),
    );
    const { clicks } = spyDownloads();
    renderChatView({ session });
    await waitForHeading('Bakery export error');

    await user.click(screen.getByRole('button', { name: 'Export transcript' }));
    const alert = await screen.findByRole('alert');
    expect(
      within(alert).getByText('Could not export transcript'),
    ).toBeVisible();
    expect(
      within(alert).getByText(
        'The Aether server hit an unexpected error. Please try again.',
      ),
    ).toBeVisible();
    expect(clicks).toHaveLength(0);
    expect(
      screen.getByRole('button', { name: 'Export transcript' }),
    ).toBeEnabled();

    await user.click(screen.getByRole('button', { name: 'Export transcript' }));
    await waitFor(() => expect(clicks).toHaveLength(1));
    expect(clicks[0]?.download).toBe('aether-11111111-transcript.md');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    worker.use(
      http.get(transcriptUrl(SESSION_ID), () =>
        HttpResponse.json(
          {
            error: {
              code: 'not_authenticated',
              message: 'Authentication required.',
            },
          },
          { status: 401 },
        ),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Export transcript' }));
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: 'Export transcript' }),
      ).toBeEnabled(),
    );
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(clicks).toHaveLength(1);
  });

  test('Should clean up the pending object URL timer on unmount', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Bakery cleanup' });
    worker.use(
      http.get(transcriptUrl(SESSION_ID), () =>
        transcriptResponse('# Bakery cleanup\n'),
      ),
    );
    const { clicks, revokeSpy } = spyDownloads();
    const { unmount } = renderChatView({ session });
    await waitForHeading('Bakery cleanup');

    await user.click(screen.getByRole('button', { name: 'Export transcript' }));
    await waitFor(() => expect(clicks).toHaveLength(1));
    expect(revokeSpy).not.toHaveBeenCalled();

    unmount();
    expect(revokeSpy).toHaveBeenCalledWith('blob:transcript-download');
    await new Promise((resolve) => setTimeout(resolve, 850));
    expect(revokeSpy).toHaveBeenCalledTimes(1);
  });

  test('Should fit the chat header rename and export controls without horizontal overflow at mobile width', async () => {
    await page.viewport(390, 844);
    const user = userEvent.setup();
    const session = makeSession({
      title:
        'A very long session title that should truncate or wrap safely on mobile',
    });
    const { unmount } = renderChatView({ session });
    await waitForHeading(session.title);

    const renameButton = screen.getByRole('button', {
      name: 'Rename session',
    });
    const exportButton = screen.getByRole('button', {
      name: 'Export transcript',
    });
    expect(renameButton).toBeVisible();
    expect(exportButton).toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );

    await user.click(renameButton);
    expect(screen.getByLabelText('Session title')).toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    unmount();
  });

  test('Should support keyboard activation of the export control', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Keyboard export' });
    worker.use(
      http.get(transcriptUrl(SESSION_ID), () =>
        transcriptResponse('# Keyboard export\n'),
      ),
    );
    const { clicks } = spyDownloads();
    renderChatView({ session });
    await waitForHeading('Keyboard export');

    const exportButton = screen.getByRole('button', {
      name: 'Export transcript',
    });
    exportButton.focus();
    expect(exportButton).toHaveFocus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(clicks).toHaveLength(1));
    expect(clicks[0]?.download).toBe('aether-11111111-transcript.md');
  });
});

describe('Session rename and transcript MSW handlers', () => {
  test('Should PATCH a session with trimmed title validation, bumped updated_at and no-store', async () => {
    const original = makeSession({
      title: 'Original title',
      updated_at: '2026-12-18T12:00:00Z',
    });
    seedMockSession({ session: original, messages: [] });

    const response = await fetch(sessionUrl(SESSION_ID), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json; charset=utf-8' },
      body: JSON.stringify({
        title: '  Test Bakery Site  ',
        ignored: true,
      }),
    });
    expect(response.status).toBe(200);
    expect(response.headers.get('Cache-Control')).toBe('no-store');
    const updated = (await response.json()) as Session;
    expect(updated.title).toBe('Test Bakery Site');
    expect(updated.updated_at > original.updated_at).toBe(true);
    expect(updated.status).toBe('idle');

    const readBack = await fetch(sessionUrl(SESSION_ID));
    expect(readBack.status).toBe(200);
    expect(((await readBack.json()) as Session).title).toBe('Test Bakery Site');

    const badRequests: { headers?: Record<string, string>; body?: string }[] = [
      { headers: { 'Content-Type': 'text/plain' }, body: '{"title":"x"}' },
      { headers: { 'Content-Type': 'application/json' }, body: '{' },
      { headers: { 'Content-Type': 'application/json' }, body: '[]' },
      { headers: { 'Content-Type': 'application/json' }, body: 'null' },
      { headers: { 'Content-Type': 'application/json' }, body: '{}' },
      {
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: 5 }),
      },
      {
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: '   ' }),
      },
      {
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: 'a'.repeat(201) }),
      },
    ];
    for (const bad of badRequests) {
      const badResponse = await fetch(sessionUrl(SESSION_ID), {
        method: 'PATCH',
        ...(bad.headers ? { headers: bad.headers } : {}),
        ...(bad.body !== undefined ? { body: bad.body } : {}),
      });
      expect(badResponse.status).toBe(400);
      expect(await badResponse.json()).toMatchObject({
        error: { code: 'invalid_request' },
      });
    }

    const missing = await fetch(
      sessionUrl('99999999-9999-4999-8999-999999999999'),
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: 'Missing' }),
      },
    );
    expect(missing.status).toBe(404);
    expect(await missing.json()).toMatchObject({
      error: { code: 'session_not_found' },
    });
  });

  test('Should reject PATCH on deletion statuses with 409 and unauthenticated requests with 401', async () => {
    for (const status of [
      'deleting',
      'delete_ready',
      'delete_failed',
    ] as const) {
      const session = makeSession({ title: `Deleting ${status}`, status });
      seedMockSession({ session, messages: [] });
      const response = await fetch(sessionUrl(session.id), {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: 'Nope' }),
      });
      expect(response.status).toBe(409);
      expect(await response.json()).toMatchObject({
        error: { code: 'session_deleting' },
      });
    }

    setMockAuthUser({
      username: 'fixture-user',
    });
    const session = makeSession({ title: 'Auth required' });
    seedMockSession({ session, messages: [] });
    setMockAuthUser(null);
    const unauthenticated = await fetch(sessionUrl(SESSION_ID), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: 'Nope' }),
    });
    expect(unauthenticated.status).toBe(401);
    expect(await unauthenticated.json()).toMatchObject({
      error: { code: 'not_authenticated' },
    });
  });

  test('Should serve the transcript Markdown attachment with contract headers and errors', async () => {
    const session = makeSession({
      title: 'Bakery\nSite',
      updated_at: '2026-12-18T12:00:00Z',
    });
    const messages = [
      makeMessage('u2', 'user', 'Follow-up', '2026-12-18T12:02:00Z'),
      makeMessage('a2', 'assistant', 'All done.', '2026-12-18T12:03:00Z'),
      makeMessage('a1', 'assistant', 'Built it.', '2026-12-18T12:02:00Z'),
      makeMessage('u1', 'user', 'Build a bakery', '2026-12-18T12:01:00Z'),
    ];
    seedMockSession({ session, messages });

    const response = await fetch(transcriptUrl(SESSION_ID));
    expect(response.status).toBe(200);
    expect(response.headers.get('Content-Type')).toBe(
      'text/markdown; charset=utf-8',
    );
    expect(response.headers.get('Content-Disposition')).toBe(
      'attachment; filename="aether-11111111-transcript.md"',
    );
    expect(response.headers.get('Cache-Control')).toBe('no-store');
    expect(response.headers.get('X-Content-Type-Options')).toBe('nosniff');
    const markdown = await response.text();
    expect(markdown.startsWith('# Bakery Site\n\n')).toBe(true);
    expect(markdown).toContain(`> Session ${SESSION_ID} · Exported `);
    expect(markdown.match(/^## (?:You|Aether)$/gm)).toEqual([
      '## You',
      '## Aether',
      '## You',
      '## Aether',
    ]);
    expect(markdown).toContain(
      '## You\n\n_2026-12-18T12:01:00Z_\n\nBuild a bakery\n\n## Aether\n\n_2026-12-18T12:02:00Z_\n\nBuilt it.',
    );
    expect(markdown).toContain(
      'Built it.\n\n## You\n\n_2026-12-18T12:02:00Z_\n\nFollow-up',
    );
    expect(markdown).toContain(
      'Follow-up\n\n## Aether\n\n_2026-12-18T12:03:00Z_\n\nAll done.\n',
    );
    expect(markdown).not.toContain('\n\n\n');

    seedMockSession({
      session: makeSession({ title: 'Empty session' }),
      messages: [],
    });
    const emptyResponse = await fetch(transcriptUrl(SESSION_ID));
    expect(emptyResponse.status).toBe(200);
    expect(await emptyResponse.text()).toBe(
      '# Empty session\n\n_No messages yet._\n',
    );

    seedMockSession({
      session: makeSession({ title: 'Delete ready', status: 'delete_ready' }),
      messages: [makeMessage('u1', 'user', 'Still here')],
    });
    const deletionResponse = await fetch(transcriptUrl(SESSION_ID));
    expect(deletionResponse.status).toBe(200);
    expect(await deletionResponse.text()).toContain('Still here');

    const missing = await fetch(
      transcriptUrl('99999999-9999-4999-8999-999999999999'),
    );
    expect(missing.status).toBe(404);
    expect(await missing.json()).toMatchObject({
      error: { code: 'session_not_found' },
    });

    setMockAuthUser(null);
    const unauthenticated = await fetch(transcriptUrl(SESSION_ID));
    expect(unauthenticated.status).toBe(401);
    expect(await unauthenticated.json()).toMatchObject({
      error: { code: 'not_authenticated' },
    });
    setMockAuthUser({ username: 'fixture-user' });
  });
});
