import '@/UI/Layout/global.css';
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import { createRoutes } from '@/routes';
import {
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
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
import { STARTER_TEMPLATES } from '../starter-templates';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function expectNoHorizontalOverflow() {
  expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
    document.documentElement.clientWidth + 1,
  );
}

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Starter site templates on WelcomeScreen and empty ChatView', () => {
  test('Should render curated template cards on WelcomeScreen, create a session on click, and pre-fill and focus the composer', async () => {
    const user = userEvent.setup();
    const created = makeSession({
      id: SESSION_ID,
      title: 'New session',
    });
    let postCalls = 0;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [], limit: 10 }),
      ),
      http.post(sessionsUrl, () => {
        postCalls += 1;
        return HttpResponse.json(created, { status: 201 });
      }),
      http.get(sessionUrl(created.id), () => HttpResponse.json(created)),
      http.get(messagesUrl(created.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
    );

    renderRoutes(createRoutes, { route: '/' });
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();

    const templateSection = screen.getByRole('region', {
      name: 'Starter site templates',
    });
    expect(templateSection).toHaveAttribute(
      'data-starter-templates',
      'welcome',
    );
    expect(within(templateSection).getAllByRole('button')).toHaveLength(
      STARTER_TEMPLATES.length,
    );

    const firstTemplate = STARTER_TEMPLATES[0];
    if (!firstTemplate) throw new Error('Expected at least one template');
    const templateButton = within(templateSection).getByRole('button', {
      name: new RegExp(firstTemplate.title),
    });
    await user.click(templateButton);

    expect(
      await screen.findByRole('heading', { level: 1, name: 'New session' }),
    ).toBeInTheDocument();
    expect(postCalls).toBe(1);

    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = latestSocket();
    await connectSocket(socket, created);
    expect(await screen.findByText('Connected')).toBeInTheDocument();

    const textbox = screen.getByRole('textbox', { name: 'Message' });
    await waitFor(() => {
      expect(textbox).toHaveValue(firstTemplate.prompt);
      expect(textbox).toHaveFocus();
    });
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();

    // Pressing Enter immediately sends the pre-filled starter prompt.
    await user.keyboard('{Enter}');
    expect(socket.parseSent()).toContainEqual({
      type: 'user_message',
      text: firstTemplate.prompt,
    });
  });

  test('Should guard against double-click creation and honor session quota/failure without leaking prompts', async () => {
    const user = userEvent.setup();
    const createGate = deferred<Response>();
    const created = makeSession({
      id: SESSION_ID,
      title: 'Single session',
    });
    let postCalls = 0;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [], limit: 10 }),
      ),
      http.post(sessionsUrl, () => {
        postCalls += 1;
        return createGate.promise;
      }),
      http.get(sessionUrl(created.id), () => HttpResponse.json(created)),
      http.get(messagesUrl(created.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
    );

    const firstRender = renderRoutes(createRoutes, { route: '/' });
    const section = await screen.findByRole('region', {
      name: 'Starter site templates',
    });
    const firstTemplate = STARTER_TEMPLATES[0];
    const secondTemplate = STARTER_TEMPLATES[1];
    if (!firstTemplate || !secondTemplate) {
      throw new Error('Expected at least two templates');
    }
    const cardA = within(section).getByRole('button', {
      name: new RegExp(firstTemplate.title),
    });
    const cardB = within(section).getByRole('button', {
      name: new RegExp(secondTemplate.title),
    });

    await user.click(cardA);
    expect(cardA).toBeDisabled();
    expect(cardB).toBeDisabled();
    await user.click(cardB);
    expect(postCalls).toBe(1);

    await act(async () => {
      createGate.resolve(HttpResponse.json(created, { status: 201 }));
    });
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await connectSocket(latestSocket(), created);
    const textbox = screen.getByRole('textbox', { name: 'Message' });
    await waitFor(() => expect(textbox).toHaveValue(firstTemplate.prompt));
    firstRender.unmount();

    // Quota reached: clicking a template surfaces the limit message without POSTing
    // and never leaks the template prompt into an existing session selected next.
    installMockWebSocket();
    const existing = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Existing empty session',
    });
    let quotaPostCalls = 0;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [existing], limit: 1 }),
      ),
      http.post(sessionsUrl, () => {
        quotaPostCalls += 1;
        return HttpResponse.json(existing, { status: 201 });
      }),
      http.get(sessionUrl(existing.id), () => HttpResponse.json(existing)),
      http.get(messagesUrl(existing.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
    );
    const quotaRender = renderRoutes(createRoutes, { route: '/' });
    const quotaSection = await screen.findByRole('region', {
      name: 'Starter site templates',
    });
    const quotaCard = within(quotaSection).getByRole('button', {
      name: new RegExp(secondTemplate.title),
    });
    await waitFor(() =>
      expect(quotaCard).toHaveAttribute('aria-disabled', 'true'),
    );
    await user.click(quotaCard);
    expect(
      await screen.findByText(
        'Session limit reached (1). Delete a session before creating a new one.',
      ),
    ).toBeInTheDocument();
    expect(quotaPostCalls).toBe(0);

    // Selecting the existing session keeps its composer clean (no leaked prompt).
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    await user.click(
      await within(sidebar).findByRole('button', {
        name: /^Existing empty session/,
      }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await connectSocket(latestSocket(), existing);
    expect(screen.getByRole('textbox', { name: 'Message' })).toHaveValue('');
    quotaRender.unmount();

    // Server error during creation clears pending template prompt cleanly too.
    installMockWebSocket();
    let errorPostCalls = 0;
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [existing], limit: 10 }),
      ),
      http.post(sessionsUrl, () => {
        errorPostCalls += 1;
        return HttpResponse.json(
          { error: { code: 'internal_error', message: 'Creation failed' } },
          { status: 500 },
        );
      }),
      http.get(sessionUrl(existing.id), () => HttpResponse.json(existing)),
      http.get(messagesUrl(existing.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
    );
    renderRoutes(createRoutes, { route: '/' });
    const sidebarAfterError = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    const existingSessionButton = await within(sidebarAfterError).findByRole(
      'button',
      { name: /^Existing empty session/ },
    );
    const errorSection = await screen.findByRole('region', {
      name: 'Starter site templates',
    });
    await user.click(
      within(errorSection).getByRole('button', {
        name: new RegExp(secondTemplate.title),
      }),
    );
    await waitFor(() => expect(errorPostCalls).toBe(1));
    expect(
      await within(sidebarAfterError).findByText('Could not create a session'),
    ).toBeInTheDocument();
    await user.click(existingSessionButton);
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await connectSocket(latestSocket(), existing);
    expect(screen.getByRole('textbox', { name: 'Message' })).toHaveValue('');
  });

  test('Should show starter templates in empty ChatView, fill and focus composer on click, and hide once messages exist', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      id: SESSION_ID,
      title: 'Empty chat session',
    });
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [session], limit: 10 }),
      ),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
    );

    renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', { name: /^Empty chat session/ }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = latestSocket();

    // While connecting, template cards are visible but disabled until connected.
    const chatTemplates = await screen.findByRole('region', {
      name: 'Starter site templates',
    });
    expect(chatTemplates).toHaveAttribute('data-starter-templates', 'chat');
    const secondTemplate = STARTER_TEMPLATES[1];
    const thirdTemplate = STARTER_TEMPLATES[2];
    if (!secondTemplate || !thirdTemplate) {
      throw new Error('Expected at least three templates');
    }
    const card2 = within(chatTemplates).getByRole('button', {
      name: new RegExp(secondTemplate.title),
    });
    expect(card2).toBeDisabled();

    await connectSocket(socket, session);
    expect(await screen.findByText('Connected')).toBeInTheDocument();
    expect(card2).toBeEnabled();

    await user.click(card2);
    const textbox = screen.getByRole('textbox', { name: 'Message' });
    expect(textbox).toHaveValue(secondTemplate.prompt);
    expect(textbox).toHaveFocus();

    const card3 = within(chatTemplates).getByRole('button', {
      name: new RegExp(thirdTemplate.title),
    });
    await user.click(card3);
    expect(textbox).toHaveValue(thirdTemplate.prompt);
    expect(textbox).toHaveFocus();

    // Once a user message arrives, starter templates disappear automatically.
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 'turn-1',
      message: makeMessage('u1', 'user', thirdTemplate.prompt),
    });
    await waitFor(() =>
      expect(
        screen.queryByRole('region', { name: 'Starter site templates' }),
      ).not.toBeInTheDocument(),
    );
  });

  test('Should have zero horizontal overflow on desktop (1280x900, 1440x900) and mobile (390x844) for Welcome and empty Chat templates', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      id: SESSION_ID,
      title: 'Responsive empty session',
    });
    worker.use(
      http.get(sessionsUrl, () =>
        HttpResponse.json({ sessions: [session], limit: 10 }),
      ),
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({ messages: [] }),
      ),
    );

    renderRoutes(createRoutes, { route: '/' });
    await screen.findByRole('region', { name: 'Starter site templates' });

    for (const [width, height] of [
      [1280, 900],
      [1440, 900],
      [390, 844],
    ] as const) {
      await page.viewport(width, height);
      await waitFor(() => expectNoHorizontalOverflow());
      const section = screen.getByRole('region', {
        name: 'Starter site templates',
      });
      expect(section.scrollWidth).toBeLessThanOrEqual(section.clientWidth + 1);
    }

    // Open empty session and verify desktop + mobile empty ChatView templates.
    await page.viewport(1280, 900);
    await user.click(
      await screen.findByRole('button', { name: /^Responsive empty session/ }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await connectSocket(latestSocket(), session);
    await screen.findByText('Connected');

    for (const [width, height] of [
      [1280, 900],
      [1440, 900],
      [390, 844],
    ] as const) {
      await page.viewport(width, height);
      await waitFor(() => expectNoHorizontalOverflow());
      const section = screen.getByRole('region', {
        name: 'Starter site templates',
      });
      expect(section.scrollWidth).toBeLessThanOrEqual(section.clientWidth + 1);
    }
  });
});
