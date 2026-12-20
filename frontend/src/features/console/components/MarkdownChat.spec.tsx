import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  closeSocketFromServer,
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeHistory,
  makeMessage,
  makePersistedThinking,
  makePlan,
  makeProgress,
  makeSession,
  makeSiteDataCollection,
  makeSiteDataRecord,
  makeTurnRecord,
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

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: ReturnType<typeof makeSession>,
  expectedSockets = 1,
) {
  renderRoutes(createRoutes, { route: '/' });
  await user.click(
    await screen.findByRole('button', {
      name: new RegExp(`^${session.title}`, 'i'),
    }),
  );
  await waitFor(() =>
    expect(MockWebSocket.instances).toHaveLength(expectedSockets),
  );
  const socket = latestSocket();
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return socket;
}

const HISTORY_MARKDOWN = [
  '# Build summary',
  '',
  'A **bold** and *italic* answer with `inline code`.',
  '',
  '- First item',
  '- Second item',
  '',
  '1. Step one',
  '2. Step two',
  '',
  '```ts',
  'const greeting = "<b>hello</b>";',
  '```',
  '',
  'Read the [docs](https://example.com/docs) or open the [guide](/guide).',
  'Ignore [this link](javascript:alert(1)), [upper link](&#X6A;avascript:alert(1)) and [upper proto](&#X2F;&#X2F;evil.example).',
  '',
  '<script>window.__markdown_chat_xss = 1</script>',
  '<img src=x onerror="window.__markdown_chat_xss = 2">',
].join('\n');

describe('Chat assistant Markdown integration', () => {
  test('Should render hydrated assistant Markdown safely while user and approval messages stay plain text', async () => {
    const user = userEvent.setup();
    const errorSpy = vi.spyOn(console, 'error');
    const session = makeSession({ title: 'Markdown history', status: 'idle' });
    const userContent =
      'Build **this** with [link](https://example.com) and # heading';
    const approvalContent =
      'Approve plan: **Cozy** [shop](https://example.com) <script>alert(1)</script>';
    seedMockSession({
      session,
      messages: [
        makeMessage('u1', 'user', userContent, '2026-12-18T12:01:00Z'),
        makeMessage(
          'a1',
          'assistant',
          HISTORY_MARKDOWN,
          '2026-12-18T12:02:00Z',
        ),
        makeMessage('u2', 'user', approvalContent, '2026-12-18T12:03:00Z'),
      ],
    });

    const socket = await openSession(user, session);
    const assistant = await screen.findByRole('article', {
      name: 'Aether message',
    });
    expect(
      within(assistant).getByRole('heading', {
        level: 2,
        name: 'Build summary',
      }),
    ).toBeInTheDocument();

    // User and approval messages are literal plain text (no Markdown parsing).
    const userArticles = screen.getAllByRole('article', {
      name: 'Your message',
    });
    expect(userArticles).toHaveLength(2);
    expect(userArticles[0]?.textContent).toContain(userContent);
    expect(userArticles[0]?.querySelector('strong, a, ul, ol, h2')).toBeNull();
    expect(userArticles[1]?.textContent).toContain(approvalContent);
    expect(userArticles[1]?.querySelector('strong, a, script')).toBeNull();
    expect(
      within(userArticles[1] as HTMLElement).queryByRole('link'),
    ).toBeNull();

    // Assistant Markdown semantics.
    expect(assistant.querySelector('p strong')?.textContent).toBe('bold');
    expect(assistant.querySelector('p em')?.textContent).toBe('italic');
    expect(assistant.querySelector('p code')?.textContent).toBe('inline code');
    expect(within(assistant).getAllByRole('list')).toHaveLength(2);
    expect(within(assistant).getAllByRole('listitem')).toHaveLength(4);
    expect(within(assistant).getByText('First item')).toBeInTheDocument();
    const pre = assistant.querySelector('pre');
    const blockCode = pre?.querySelector('code');
    expect(blockCode?.textContent).toBe('const greeting = "<b>hello</b>";');
    expect(pre?.className).toContain('overflow-x-auto');
    expect(pre?.className).toContain('max-w-full');
    const codeWrapper = assistant.querySelector(
      '[data-markdown-code-block="true"]',
    );
    expect(codeWrapper?.className).toContain('min-w-0');
    expect(codeWrapper?.className).toContain('max-w-full');
    expect(codeWrapper?.textContent).toContain('ts');
    expect(assistant.querySelector('pre b')).toBeNull();
    expect(assistant.querySelector('pre strong')).toBeNull();

    // Links: external gets target + rel and accessible wording; relative stays
    // same-origin; unsafe javascript link is inert plain text.
    const links = within(assistant).getAllByRole('link');
    expect(links).toHaveLength(2);
    const external = within(assistant).getByRole('link', {
      name: /docs \(opens in a new tab\)/,
    });
    expect(external).toHaveAttribute('href', 'https://example.com/docs');
    expect(external).toHaveAttribute('target', '_blank');
    expect(external).toHaveAttribute('rel', 'noopener noreferrer');
    expect(external.className).toContain('wrap-break-word');
    const relative = within(assistant).getByRole('link', { name: 'guide' });
    expect(relative).toHaveAttribute('href', '/guide');
    expect(relative).not.toHaveAttribute('target');
    expect(relative).toHaveAttribute('rel', 'noopener noreferrer');
    expect(assistant.textContent).toContain(
      'Ignore this link, upper link and upper proto.',
    );
    expect(assistant.innerHTML).not.toContain('javascript:');
    expect(assistant.querySelector('a[href*="javascript"]')).toBeNull();
    expect(assistant.querySelectorAll('a[href*="&#X"]')).toHaveLength(0);
    expect(
      within(assistant).queryByRole('link', { name: /upper link/ }),
    ).toBeNull();
    expect(
      within(assistant).queryByRole('link', { name: /upper proto/ }),
    ).toBeNull();

    // Raw HTML stays literal text; no elements/scripts are created.
    expect(assistant.querySelector('script')).toBeNull();
    expect(assistant.querySelector('img')).toBeNull();
    expect(assistant.textContent).toContain(
      '<script>window.__markdown_chat_xss = 1</script>',
    );
    expect(assistant.textContent).toContain(
      '<img src=x onerror="window.__markdown_chat_xss = 2">',
    );
    expect(
      (globalThis as { __markdown_chat_xss?: number }).__markdown_chat_xss,
    ).toBeUndefined();

    // Rendered content stays selectable/copyable plain DOM text.
    expect(assistant.querySelector('[aria-hidden="true"]')).toBeNull();
    const range = document.createRange();
    range.selectNodeContents(assistant);
    const selection = window.getSelection();
    selection?.removeAllRanges();
    selection?.addRange(range);
    expect(selection?.toString()).toContain('Build summary');
    selection?.removeAllRanges();

    expect(errorSpy).not.toHaveBeenCalled();
    errorSpy.mockRestore();
    socket.close();
  });

  test('Should render live streaming partial Markdown safely and replace it once with the final formatted message', async () => {
    const user = userEvent.setup();
    const errorSpy = vi.spyOn(console, 'error');
    const session = makeSession({ title: 'Streaming markdown' });
    seedMockSession({ session, messages: [] });
    const socket = await openSession(user, session);

    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage(
        'u1',
        'user',
        'Build **this**',
        '2026-12-18T12:01:00Z',
      ),
    });
    await emitFrame(socket, {
      type: 'session',
      session: makeSession({
        title: 'Streaming markdown',
        status: 'generating',
        updated_at: '2026-12-18T12:01:01Z',
      }),
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'generating',
    });

    await emitFrame(socket, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: '## Streaming **title',
    });
    let streaming = await screen.findByRole('article', {
      name: 'Aether is responding',
    });
    expect(streaming.querySelector('h3')?.textContent).toBe(
      'Streaming **title',
    );
    expect(streaming.querySelector('strong')).toBeNull();
    expect(streaming.querySelector('[aria-hidden="true"]')).not.toBeNull();

    await emitFrame(socket, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: '**\n\n- **Item one**\n- Item two\n\n```ts\nconst x = 1;\n',
    });
    streaming = screen.getByRole('article', { name: 'Aether is responding' });
    expect(streaming.querySelector('h3')?.textContent).toBe('Streaming title');
    expect(streaming.querySelector('h3 strong')?.textContent).toBe('title');
    expect(streaming.querySelectorAll('li')).toHaveLength(2);
    expect(streaming.querySelector('li strong')?.textContent).toBe('Item one');
    expect(streaming.querySelector('pre code')?.textContent).toContain(
      'const x = 1;',
    );
    expect(streaming.textContent?.match(/Item two/g)).toHaveLength(1);
    expect(streaming.textContent).not.toContain('**');

    const finalContent = [
      '## Streaming **title**',
      '',
      '- **Item one**',
      '- Item two',
      '',
      '```ts',
      'const x = 1;',
      '```',
      '',
      'Read the [docs](https://example.com/docs).',
    ].join('\n');
    await emitFrame(socket, {
      type: 'assistant_message',
      turn_id: 't1',
      message: makeMessage(
        'a1',
        'assistant',
        finalContent,
        '2026-12-18T12:04:00Z',
      ),
    });

    await waitFor(() =>
      expect(
        screen.queryByRole('article', { name: 'Aether is responding' }),
      ).not.toBeInTheDocument(),
    );
    const finalArticle = await screen.findByRole('article', {
      name: 'Aether message',
    });
    expect(finalArticle.querySelector('h3')?.textContent).toBe(
      'Streaming title',
    );
    expect(finalArticle.querySelector('h3 strong')?.textContent).toBe('title');
    expect(finalArticle.querySelectorAll('li')).toHaveLength(2);
    expect(
      finalArticle.querySelectorAll('strong').length,
    ).toBeGreaterThanOrEqual(2);
    expect(finalArticle.querySelector('pre code')?.textContent?.trim()).toBe(
      'const x = 1;',
    );
    expect(
      within(finalArticle).getByRole('link', {
        name: /docs \(opens in a new tab\)/,
      }),
    ).toHaveAttribute('href', 'https://example.com/docs');
    expect(finalArticle.textContent?.match(/Item two/g)).toHaveLength(1);
    const articles = screen.getAllByRole('article');
    expect(articles).toHaveLength(2);
    expect(
      articles.map((article) => article.getAttribute('aria-label')),
    ).toEqual(['Your message', 'Aether message']);
    // The user message still renders literally.
    expect(articles[0]?.textContent).toContain('Build **this**');
    expect(articles[0]?.querySelector('strong')).toBeNull();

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
    expect(errorSpy).not.toHaveBeenCalled();
    errorSpy.mockRestore();
    socket.close();
  });

  test('Should keep Plan, Progress, Technical details, notifications and Data tab as plain text while Markdown applies only to assistant messages', async () => {
    const user = userEvent.setup();
    const progressTitle =
      '**Progress** [x](https://example.com) <script>alert(1)</script>';
    const plan = makePlan({
      title: 'Plan **title**',
      summary:
        'Summary **bold** [link](https://example.com) <script>alert(1)</script>',
      steps: [
        {
          id: 'step-1',
          title: 'Step **one** [x](https://example.com)',
          detail: 'Detail *italic*',
        },
      ],
      status: 'pending',
    });
    const turn = makeTurnRecord({
      turn_id: 't1',
      kind: 'planning',
      status: 'completed',
      plan,
      progress: makeProgress({
        stage: 'wrapping_up',
        title: progressTitle,
        detail: 'Detail **not bold**',
        status: 'done',
        source: 'model',
        updated_at: '2026-12-19T08:00:05Z',
      }),
      activity: [
        makePersistedThinking(
          1,
          'Thought **not bold** [x](https://example.com) <script>alert(1)</script>',
        ),
      ],
      truncated: false,
    });
    const session = makeSession({
      title: 'Plain surfaces app',
      status: 'awaiting_plan',
    });
    const dataValue = '**Data** [x](https://e.co)';
    seedMockSession({
      session,
      messages: [
        makeMessage('u1', 'user', 'Build a plain site', undefined, 't1'),
        makeMessage(
          'a1',
          'assistant',
          '## Answer\n\n**Markdown** in answer with [link](https://example.com).',
          undefined,
          't1',
        ),
      ],
      turns: [turn],
      data: {
        collections: [
          makeSiteDataCollection({
            name: 'submissions',
            record_count: 1,
            size_bytes: 120,
          }),
        ],
        records: [
          makeSiteDataRecord({
            collection: 'submissions',
            line: 1,
            id: 'plain-data-record',
            submitted_at: '2026-12-19T08:00:00Z',
            data: { note: dataValue },
          }),
        ],
      },
    });

    const socket = await openSession(user, session);

    // Plan card remains plain text (no markdown parsing/anchors/elements).
    const planCard = await screen.findByRole('region', {
      name: 'Plan: Plan **title**',
    });
    expect(planCard.textContent).toContain('Plan **title**');
    expect(planCard.textContent).toContain(
      'Summary **bold** [link](https://example.com)',
    );
    expect(planCard.textContent).toContain(
      'Step **one** [x](https://example.com)',
    );
    expect(planCard.textContent).toContain('Detail *italic*');
    expect(planCard.querySelector('strong, em, a, script, img')).toBeNull();

    // Progress card remains plain text.
    const progressCard = await screen.findByRole('region', {
      name: `Progress: ${progressTitle}`,
    });
    expect(progressCard.textContent).toContain(progressTitle);
    expect(progressCard.textContent).toContain('Detail **not bold**');
    expect(progressCard.querySelector('strong, em, a, script, img')).toBeNull();

    // Technical details remain plain text after enabling/expanding.
    const technicalSwitch = screen.getByRole('switch', {
      name: /Technical details/i,
    });
    await user.click(technicalSwitch);
    const activity = await screen.findByRole('region', {
      name: 'Technical details',
    });
    await user.click(
      within(activity).getByRole('button', { name: /Technical details/ }),
    );
    await user.click(
      within(activity).getByRole('button', { name: /Thinking/ }),
    );
    expect(activity.textContent).toContain(
      'Thought **not bold** [x](https://example.com) <script>alert(1)</script>',
    );
    expect(activity.querySelector('strong, em, a, script, img')).toBeNull();

    // Notifications/errors remain plain text.
    await emitFrame(socket, {
      type: 'error',
      code: 'invalid_request',
      message: '**Error** [x](https://example.com) <script>alert(1)</script>',
    });
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(
      '**Error** [x](https://example.com) <script>alert(1)</script>',
    );
    expect(alert.querySelector('strong, em, a, script, img')).toBeNull();

    // Assistant message is still rendered as Markdown.
    const assistant = screen.getByRole('article', { name: 'Aether message' });
    expect(
      within(assistant).getByRole('heading', { level: 3, name: 'Answer' }),
    ).toBeInTheDocument();
    expect(assistant.querySelector('p strong')?.textContent).toBe('Markdown');
    expect(
      within(assistant).getByRole('link', {
        name: /link \(opens in a new tab\)/,
      }),
    ).toHaveAttribute('href', 'https://example.com');

    // Data tab values remain plain text.
    await user.click(screen.getByRole('tab', { name: 'Data' }));
    const value = await screen.findByText(dataValue);
    expect(value.closest('a')).toBeNull();
    expect(value.closest('strong')).toBeNull();
    const dataPanel = screen.getByRole('tabpanel', { name: 'Data' });
    expect(dataPanel.querySelector('strong, em, a, script, img')).toBeNull();
    expect(dataPanel.textContent).toContain(dataValue);

    // Switching back to Chat preserves the Markdown answer and cards.
    await user.click(screen.getByRole('tab', { name: 'Chat' }));
    expect(
      screen.getByRole('article', { name: 'Aether message' }),
    ).toBeInTheDocument();
    expect(
      within(screen.getByRole('article', { name: 'Aether message' })).getByRole(
        'heading',
        { level: 3, name: 'Answer' },
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('region', { name: `Progress: ${progressTitle}` }),
    ).toBeInTheDocument();
    socket.close();
  });

  test('Should render Markdown from history again after reconnect without duplicating messages', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Reconnect markdown' });
    let messages = makeHistory();
    worker.use(
      http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
      http.get(sessionUrl(SESSION_ID), () => HttpResponse.json(session)),
      http.get(messagesUrl(SESSION_ID), () => HttpResponse.json({ messages })),
    );

    renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', { name: /^Reconnect markdown/i }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const first = latestSocket();
    await connectSocket(first, session);
    expect(await screen.findByText('Connected')).toBeInTheDocument();
    expect(
      await screen.findByText('I built a coffee shop page.'),
    ).toBeInTheDocument();

    messages = [
      ...messages,
      makeMessage(
        'a2',
        'assistant',
        '## Recovered\n\n**markdown** with [guide](/guide)',
        '2026-12-18T12:09:00Z',
      ),
    ];

    await closeSocketFromServer(first);
    expect(await screen.findByText('Reconnecting…')).toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2), {
      timeout: 1500,
    });
    const second = latestSocket();
    await connectSocket(second, session);
    expect(
      await screen.findByRole('heading', { level: 3, name: 'Recovered' }),
    ).toBeInTheDocument();
    const chat = screen.getByRole('region', { name: 'Session chat' });
    await waitFor(() =>
      expect(within(chat).getAllByRole('article')).toHaveLength(3),
    );
    const assistantArticles = within(chat).getAllByRole('article', {
      name: 'Aether message',
    });
    expect(assistantArticles).toHaveLength(2);
    expect(assistantArticles[1]?.querySelector('strong')?.textContent).toBe(
      'markdown',
    );
    expect(
      within(assistantArticles[1] as HTMLElement).getByRole('link', {
        name: 'guide',
      }),
    ).toHaveAttribute('href', '/guide');
    expect(
      within(chat).getAllByText('I built a coffee shop page.'),
    ).toHaveLength(1);
    second.close();
  });

  test('Should render Markdown for each session on history hydration and preserve it across session switches', async () => {
    const user = userEvent.setup();
    const sessionA = makeSession({ title: 'Alpha markdown' });
    const sessionB = makeSession({
      id: '22222222-2222-4222-8222-222222222222',
      title: 'Beta markdown',
    });
    seedMockSession({
      session: sessionA,
      messages: [
        makeMessage('u-a', 'user', 'Build **Alpha**'),
        makeMessage(
          'a-a',
          'assistant',
          '# Alpha answer\n\n**Alpha** with [site](/alpha)',
        ),
      ],
    });
    seedMockSession({
      session: sessionB,
      messages: [
        makeMessage('u-b', 'user', 'Build **Beta**'),
        makeMessage(
          'a-b',
          'assistant',
          '## Beta answer\n\n*Beta* with [site](https://example.com/beta)',
        ),
      ],
    });

    renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', { name: /^Alpha markdown/i }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await connectSocket(latestSocket(), sessionA);
    expect(await screen.findByText('Connected')).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { level: 2, name: 'Alpha answer' }),
    ).toBeInTheDocument();
    expect(
      screen
        .getByRole('article', { name: 'Aether message' })
        .querySelector('p strong')?.textContent,
    ).toBe('Alpha');

    await user.click(screen.getByRole('button', { name: /^Beta markdown/i }));
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    await connectSocket(latestSocket(), sessionB);
    expect(
      await screen.findByRole('heading', { level: 3, name: 'Beta answer' }),
    ).toBeInTheDocument();
    const betaAssistant = screen.getByRole('article', {
      name: 'Aether message',
    });
    expect(betaAssistant.querySelector('p em')?.textContent).toBe('Beta');
    expect(
      within(betaAssistant).getByRole('link', {
        name: /site \(opens in a new tab\)/,
      }),
    ).toHaveAttribute('href', 'https://example.com/beta');
    expect(screen.queryByText('Alpha answer')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /^Alpha markdown/i }));
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(3));
    await connectSocket(latestSocket(), sessionA);
    const alphaAssistant = await screen.findByRole('article', {
      name: 'Aether message',
    });
    expect(alphaAssistant.querySelector('h2')?.textContent).toBe(
      'Alpha answer',
    );
    expect(
      screen.queryByRole('heading', { level: 3, name: 'Beta answer' }),
    ).not.toBeInTheDocument();
    expect(
      screen.getAllByRole('article', { name: 'Aether message' }),
    ).toHaveLength(1);
  });
});
