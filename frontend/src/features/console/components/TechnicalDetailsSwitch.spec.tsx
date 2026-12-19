import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import type { Message, Session } from '@/features/console/types';
import { createRoutes } from '@/routes';
import {
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeMessage,
  makeSession,
  makeThinkingDelta,
  makeThinkingEnd,
  makeToolCall,
  makeToolResult,
  messagesUrl,
  OTHER_SESSION_ID,
  SESSION_ID,
  sessionsUrl,
  sessionUrl,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';
import { TECHNICAL_DETAILS_STORAGE_KEY } from '../technical-details-preference';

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

function mockSessionRoutes(
  sessions: Session[],
  messages: Record<string, Message[]> = {},
) {
  worker.use(
    http.get(sessionsUrl, () => HttpResponse.json({ sessions })),
    ...sessions.flatMap((session) => [
      http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
      http.get(messagesUrl(session.id), () =>
        HttpResponse.json({ messages: messages[session.id] ?? [] }),
      ),
    ]),
  );
}

async function connectSessionFromSidebar(
  user: ReturnType<typeof userEvent.setup>,
  session: Session,
) {
  const before = MockWebSocket.instances.length;
  await user.click(
    await screen.findByRole('button', {
      name: new RegExp(`^${session.title}`, 'i'),
    }),
  );
  await waitFor(
    () => expect(MockWebSocket.instances).toHaveLength(before + 1),
    { timeout: 1500 },
  );
  const socket = latestSocket();
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return socket;
}

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: Session,
) {
  mockSessionRoutes([session]);
  renderRoutes(createRoutes, { route: '/' });
  return connectSessionFromSidebar(user, session);
}

function getSwitch() {
  return screen.getByRole('switch', { name: /Technical details/i });
}

describe('Console global Technical details switch', () => {
  test('Should default off, hide all panels while activity is collected live and finished, then show collapsed expandable rows when toggled on', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Switch app', status: 'generating' });
    const socket = await openSession(user, session);
    const chat = screen.getByRole('region', { name: 'Session chat' });
    const toggle = getSwitch();
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(toggle).toHaveAttribute('type', 'button');
    expect(within(toggle).getByText('Technical details')).toBeVisible();
    expect(screen.getByText('Connected')).toBeInTheDocument();
    expect(
      within(chat).getByRole('button', { name: 'Delete session Switch app' }),
    ).toBeInTheDocument();

    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Build a site'),
    });
    await emitFrame(socket, makeThinkingDelta({ text: 'Initial thinking' }));
    await emitFrame(socket, makeThinkingEnd());
    await emitFrame(
      socket,
      makeToolCall({
        step: 2,
        call_id: 'c1',
        name: 'read_file',
        arguments: '{"path":"src/App.tsx"}',
      }),
    );
    await emitFrame(
      socket,
      makeToolResult({
        step: 2,
        call_id: 'c1',
        name: 'read_file',
        summary: 'Read src/App.tsx',
      }),
    );
    await emitFrame(
      socket,
      makeToolResult({
        step: 3,
        call_id: 'orphan-call',
        name: 'unknown',
        is_error: true,
        summary: 'Lost result',
      }),
    );
    await emitFrame(
      socket,
      makeToolCall({
        step: 4,
        call_id: 'progress-call',
        name: 'report_progress',
        arguments: '{"stage":"building"}',
      }),
    );
    await emitFrame(
      socket,
      makeToolCall({
        step: 4,
        call_id: 'plan-call',
        name: 'propose_plan',
        arguments: '{"title":"Plan"}',
      }),
    );
    await emitFrame(
      socket,
      makeToolResult({
        step: 4,
        call_id: 'plan-call',
        name: 'propose_plan',
        summary: '{"ok":true}',
      }),
    );

    // Activity is collected in the background, but nothing Technical details
    // related is rendered while the switch is off.
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('list', { name: 'Thinking and tool activity' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: /Technical details.*step/i }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/Initial thinking/)).not.toBeInTheDocument();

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
      session: makeSession({ title: 'Switch app', status: 'idle' }),
    });

    // Finished activity is hidden too, and chat controls/publish are unaffected.
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: /Technical details.*step/i }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/Initial thinking/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Publish' })).toBeInTheDocument();
    expect(
      within(chat).getByRole('button', { name: 'Delete session Switch app' }),
    ).toBeInTheDocument();

    // Toggling on reveals the activity collected while off, collapsed by default.
    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('true');
    const activity = screen.getByRole('region', { name: 'Technical details' });
    const panelButton = within(activity).getByRole('button', {
      name: /Technical details.*1 thinking step.*2 tool calls/i,
    });
    expect(panelButton).toHaveAttribute('aria-expanded', 'false');
    const panelId = panelButton.getAttribute('aria-controls');
    expect(panelId ? document.getElementById(panelId) : null).toHaveAttribute(
      'hidden',
    );
    expect(
      within(activity).queryByRole('list', {
        name: 'Thinking and tool activity',
      }),
    ).not.toBeInTheDocument();

    // Only the global preference is stored in localStorage.
    expect(localStorage.length).toBe(1);
    expect(localStorage.key(0)).toBe(TECHNICAL_DETAILS_STORAGE_KEY);

    // Manual expand shows thinking, tool and orphan error rows; control tools
    // are filtered out by the reducer and never rendered.
    await user.click(panelButton);
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
    const list = within(activity).getByRole('list', {
      name: 'Thinking and tool activity',
    });
    const rows = within(list).getAllByRole('listitem');
    expect(rows).toHaveLength(3);
    expect(rows[0]).toMatchTextContent(/Thinking/);
    expect(rows[1]).toMatchTextContent(/read_file/);
    expect(rows[2]).toMatchTextContent(/unknown/);
    expect(rows[2]).toMatchTextContent(/Error/);
    expect(activity).not.toMatchTextContent(/report_progress/);
    expect(activity).not.toMatchTextContent(/propose_plan/);

    const thinkingButton = within(activity).getByRole('button', {
      name: /Thinking.*step 1/i,
    });
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'false');
    await user.click(thinkingButton);
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'true');
    expect(activity).toMatchTextContent(/Initial thinking/);

    // Toggle off removes the whole section again (no bar/placeholder/space).
    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('false');
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/Initial thinking/)).not.toBeInTheDocument();

    // Toggle back on in the same page session preserves manual panel/row state.
    await user.click(toggle);
    const restored = screen.getByRole('region', { name: 'Technical details' });
    const restoredPanelButton = within(restored).getByRole('button', {
      name: /Technical details.*1 thinking step.*2 tool calls/i,
    });
    expect(restoredPanelButton).toHaveAttribute('aria-expanded', 'true');
    expect(restored).toMatchTextContent(/Initial thinking/);
    expect(
      within(restored).getByRole('button', { name: /Thinking.*step 1/i }),
    ).toHaveAttribute('aria-expanded', 'true');
    expect(localStorage.length).toBe(1);
    expect(localStorage.key(0)).toBe(TECHNICAL_DETAILS_STORAGE_KEY);
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('true');
  });

  test('Should persist the global preference across reload and session switching without persisting panel state', async () => {
    const user = userEvent.setup();
    const first = makeSession({
      id: SESSION_ID,
      title: 'Session Alpha',
      status: 'generating',
    });
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Session Beta',
      status: 'idle',
    });
    mockSessionRoutes([first, second]);
    let view = renderRoutes(createRoutes, { route: '/' });
    const socket = await connectSessionFromSidebar(user, first);
    let toggle = getSwitch();
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('true');

    // Expand a live panel so we can confirm this ephemeral state is not stored.
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'First request'),
    });
    await emitFrame(socket, makeThinkingDelta({ text: 'Alpha thinking' }));
    await emitFrame(socket, makeThinkingEnd());
    const activity = screen.getByRole('region', { name: 'Technical details' });
    const panelButton = within(activity).getByRole('button', {
      name: /thinking step/i,
    });
    expect(panelButton).toHaveAttribute('aria-expanded', 'false');
    await user.click(panelButton);
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
    expect(localStorage.length).toBe(1);
    expect(localStorage.key(0)).toBe(TECHNICAL_DETAILS_STORAGE_KEY);
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('true');

    // Simulate a full reload: unmount, reset the socket harness and render again.
    view.unmount();
    installMockWebSocket();
    view = renderRoutes(createRoutes, { route: '/' });
    await connectSessionFromSidebar(user, first);
    toggle = getSwitch();
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('true');
    // Live activity and manual expansion do not survive a full reload.
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/Alpha thinking/)).not.toBeInTheDocument();

    // Switching sessions keeps the global preference.
    const secondSocket = await connectSessionFromSidebar(user, second);
    toggle = getSwitch();
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    await emitFrame(secondSocket, {
      type: 'user_message',
      turn_id: 't2',
      message: makeMessage('u2', 'user', 'Second request'),
    });
    await emitFrame(secondSocket, {
      type: 'status',
      session_id: OTHER_SESSION_ID,
      status: 'generating',
    });
    await emitFrame(
      secondSocket,
      makeThinkingDelta({ turn_id: 't2', text: 'Beta thinking' }),
    );
    expect(
      screen.getByRole('region', { name: 'Technical details' }),
    ).toMatchTextContent(/Technical details/);

    // Turning it off in the second session persists across switching back.
    await user.click(toggle);
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('false');
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    await connectSessionFromSidebar(user, first);
    toggle = getSwitch();
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('false');

    // Turn back on and ensure the first session is unaffected by the second's
    // old live activity and that both sessions share the same preference.
    await user.click(toggle);
    expect(getSwitch()).toHaveAttribute('aria-checked', 'true');
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    view.unmount();
  });

  test('Should fall back off for invalid or corrupt stored preference values', async () => {
    const user = userEvent.setup();
    localStorage.setItem(TECHNICAL_DETAILS_STORAGE_KEY, 'not-a-boolean');
    const session = makeSession({
      title: 'Corrupt pref',
      status: 'generating',
    });
    const socket = await openSession(user, session);
    const toggle = getSwitch();
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Build it'),
    });
    await emitFrame(socket, makeThinkingDelta({ text: 'Hidden thinking' }));
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/Hidden thinking/)).not.toBeInTheDocument();

    // A valid toggle overwrites the corrupt value.
    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('true');
    expect(
      screen.getByRole('region', { name: 'Technical details' }),
    ).toBeInTheDocument();
  });

  test('Should expose an accessible keyboard-operable switch with visible label and focus styling alongside header controls', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Accessible switch' });
    const socket = await openSession(user, session);
    const chat = screen.getByRole('region', { name: 'Session chat' });
    const toggle = getSwitch();
    expect(toggle).toHaveAttribute('type', 'button');
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(within(toggle).getByText('Technical details')).toBeVisible();
    expect(toggle.className).toContain('focus-visible:ring-3');
    expect(screen.getByText('Connected')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Publish' })).toBeInTheDocument();
    expect(
      within(chat).getByRole('button', {
        name: 'Delete session Accessible switch',
      }),
    ).toBeInTheDocument();

    toggle.focus();
    expect(document.activeElement).toBe(toggle);
    await user.keyboard(' ');
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('true');
    await user.keyboard('{Enter}');
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('false');
    await user.keyboard('{Enter}');
    expect(toggle).toHaveAttribute('aria-checked', 'true');

    // The enabled switch controls live panels immediately, still collapsed.
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Keyboard request'),
    });
    await emitFrame(socket, makeThinkingDelta({ text: 'Keyboard thinking' }));
    const activity = screen.getByRole('region', { name: 'Technical details' });
    expect(
      within(activity).getByRole('button', { name: /thinking step/i }),
    ).toHaveAttribute('aria-expanded', 'false');
  });
});
