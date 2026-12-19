import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import type { Message, Session } from '@/features/console/types';
import { createRoutes } from '@/routes';
import {
  closeSocketFromServer,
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

function mockSessionRoutes(session: Session, messages: Message[] = []) {
  worker.use(
    http.get(sessionsUrl, () => HttpResponse.json({ sessions: [session] })),
    http.get(sessionUrl(session.id), () => HttpResponse.json(session)),
    http.get(messagesUrl(session.id), () => HttpResponse.json({ messages })),
  );
}

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: Session,
  messages: Message[] = [],
  options: { technicalDetails?: boolean } = {},
) {
  mockSessionRoutes(session, messages);
  renderRoutes(createRoutes, { route: '/' });
  await user.click(
    await screen.findByRole('button', {
      name: new RegExp(`^${session.title}`, 'i'),
    }),
  );
  await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
  const socket = latestSocket();
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  if (options.technicalDetails ?? true) {
    const technicalDetailsSwitch = screen.getByRole('switch', {
      name: /Technical details/i,
    });
    if (technicalDetailsSwitch.getAttribute('aria-checked') !== 'true') {
      await user.click(technicalDetailsSwitch);
    }
    expect(technicalDetailsSwitch).toHaveAttribute('aria-checked', 'true');
  }
  return socket;
}

async function expandTechnicalDetails(
  user: ReturnType<typeof userEvent.setup>,
) {
  const activity = screen.getByRole('region', { name: 'Technical details' });
  const panelButton = within(activity).getByRole('button', {
    name: /Technical details/i,
  });
  if (panelButton.getAttribute('aria-expanded') === 'false') {
    await user.click(panelButton);
  }
  return { activity, panelButton };
}

describe('Console technical details (secondary activity)', () => {
  test('Should update activity silently while collapsed, preserve row behavior when expanded, and keep manual expansion through turn_finished', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Activity flow',
      status: 'generating',
    });
    const socket = await openSession(user, session);

    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Build a landing page'),
    });
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();

    // Activity updates silently in the background; default is collapsed.
    await emitFrame(socket, makeThinkingDelta({ text: 'Plan the layout' }));
    const activity = screen.getByRole('region', { name: 'Technical details' });
    const panelButton = within(activity).getByRole('button', {
      name: /Technical details.*1 thinking step/i,
    });
    expect(panelButton).toHaveAttribute('aria-expanded', 'false');
    const panelId = panelButton.getAttribute('aria-controls');
    const panelContent = panelId ? document.getElementById(panelId) : null;
    expect(panelContent).not.toBeNull();
    expect(panelContent).toHaveAttribute('hidden');
    expect(
      within(activity).queryByRole('list', {
        name: 'Thinking and tool activity',
      }),
    ).not.toBeInTheDocument();

    // Manual expand shows the retained live rows.
    await user.click(panelButton);
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
    expect(panelContent).not.toHaveAttribute('hidden');
    expect(activity).toMatchTextContent(/Plan the layout/);
    expect(within(activity).getByText('Streaming')).toBeInTheDocument();

    const thinkingButton = within(activity).getByRole('button', {
      name: /Thinking.*step 1/i,
    });
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'true');
    const thinkingContentId = thinkingButton.getAttribute('aria-controls');
    expect(
      thinkingContentId ? document.getElementById(thinkingContentId) : null,
    ).not.toHaveAttribute('hidden');

    // Live deltas keep updating the same streaming segment.
    await emitFrame(socket, makeThinkingDelta({ text: ' and components' }));
    expect(activity).toMatchTextContent(/Plan the layout and components/);

    // thinking_end collapses the segment by default; manual expand sticks.
    await emitFrame(socket, makeThinkingEnd());
    expect(within(activity).queryByText('Streaming')).not.toBeInTheDocument();
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'false');
    expect(thinkingButton).toMatchTextContent(/Expand/);
    expect(
      thinkingContentId ? document.getElementById(thinkingContentId) : null,
    ).toHaveAttribute('hidden');

    await user.click(thinkingButton);
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'true');
    expect(thinkingButton).toMatchTextContent(/Collapse/);
    expect(
      thinkingContentId ? document.getElementById(thinkingContentId) : null,
    ).not.toHaveAttribute('hidden');

    // Running tool call is expanded with an opaque arguments preview.
    await emitFrame(
      socket,
      makeToolCall({
        step: 2,
        call_id: 'call-1',
        name: 'read_file',
        arguments: '{"path":"src/App.tsx","content":"…[truncated]',
      }),
    );
    const toolButton = within(activity).getByRole('button', {
      name: /read_file/,
    });
    expect(toolButton).toHaveAttribute('aria-expanded', 'true');
    expect(within(activity).getByText('Running')).toBeInTheDocument();
    expect(activity).toMatchTextContent(/\{"path":"src\/App\.tsx"/);
    // Manual thinking expand survived the next live phase.
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'true');

    const list = within(activity).getByRole('list', {
      name: 'Thinking and tool activity',
    });
    const runningRows = within(list).getAllByRole('listitem');
    expect(runningRows).toHaveLength(2);
    expect(runningRows[0]).toMatchTextContent(/Thinking/);
    expect(runningRows[1]).toMatchTextContent(/read_file/);

    // tool_result collapses the row to name + status + snippet.
    await emitFrame(
      socket,
      makeToolResult({
        step: 2,
        call_id: 'call-1',
        name: 'read_file',
        summary: 'Read src/App.tsx (42 lines)',
      }),
    );
    expect(within(activity).queryByText('Running')).not.toBeInTheDocument();
    expect(toolButton).toHaveAttribute('aria-expanded', 'false');
    expect(toolButton).toMatchTextContent(/read_file/);
    expect(toolButton).toMatchTextContent(/Completed/);
    expect(toolButton).toMatchTextContent(/Read src\/App\.tsx \(42 lines\)/);
    const toolContentId = toolButton.getAttribute('aria-controls');
    expect(
      toolContentId ? document.getElementById(toolContentId) : null,
    ).toHaveAttribute('hidden');

    // Error results are visibly marked and expandable.
    await emitFrame(
      socket,
      makeToolCall({
        step: 3,
        call_id: 'call-2',
        name: 'run_build',
        arguments: '{"cmd":"pnpm build"}',
      }),
    );
    await emitFrame(
      socket,
      makeToolResult({
        step: 3,
        call_id: 'call-2',
        name: 'run_build',
        is_error: true,
        summary: 'Build failed: syntax error',
      }),
    );
    const errorButton = within(activity).getByRole('button', {
      name: /run_build/,
    });
    expect(errorButton).toHaveAttribute('aria-expanded', 'false');
    expect(errorButton).toMatchTextContent(/run_build/);
    expect(errorButton).toMatchTextContent(/Error/);
    expect(errorButton).toMatchTextContent(/Build failed: syntax error/);
    expect(within(errorButton).getByText('Error').className).toContain(
      'text-destructive',
    );
    await user.click(errorButton);
    expect(errorButton).toHaveAttribute('aria-expanded', 'true');
    expect(
      within(activity).getAllByText('Result').length,
    ).toBeGreaterThanOrEqual(1);
    expect(
      within(activity).getAllByText('Build failed: syntax error').length,
    ).toBeGreaterThanOrEqual(1);

    // Assistant output renders below the technical details panel.
    await emitFrame(socket, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'Final answer',
    });
    expect(
      await screen.findByRole('article', { name: 'Aether is responding' }),
    ).toMatchTextContent(/Final answer/);
    await emitFrame(socket, {
      type: 'assistant_message',
      turn_id: 't1',
      message: makeMessage('a1', 'assistant', 'Here is your site.'),
    });
    const chat = screen.getByRole('region', { name: 'Session chat' });
    const finalAnswer = within(chat).getByRole('article', {
      name: 'Aether message',
    });
    const activityElement = within(chat).getByRole('region', {
      name: 'Technical details',
    });
    expect(
      activityElement.compareDocumentPosition(finalAnswer) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    const panelButtonAfterAnswer = within(activityElement).getByRole('button', {
      name: /Technical details.*thinking step/i,
    });
    expect(panelButtonAfterAnswer).toHaveAttribute('aria-expanded', 'true');

    // Manual expansion is respected through turn_finished.
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    expect(panelButtonAfterAnswer).toHaveAttribute('aria-expanded', 'true');
    expect(finalAnswer).toBeInTheDocument();
    const expandedRows = within(
      within(activityElement).getByRole('list', {
        name: 'Thinking and tool activity',
      }),
    ).getAllByRole('listitem');
    expect(expandedRows).toHaveLength(3);
    expect(expandedRows[0]).toMatchTextContent(/Thinking/);
    expect(expandedRows[1]).toMatchTextContent(/read_file/);
    expect(expandedRows[2]).toMatchTextContent(/run_build/);

    // Manual collapse hides the rows and keeps the compact counts.
    await user.click(panelButtonAfterAnswer);
    expect(panelButtonAfterAnswer).toHaveAttribute('aria-expanded', 'false');
    expect(panelButtonAfterAnswer).toMatchTextContent(/Technical details/);
    expect(panelButtonAfterAnswer).toMatchTextContent(/1 thinking step/);
    expect(panelButtonAfterAnswer).toMatchTextContent(/2 tool calls/);
    expect(panelButtonAfterAnswer).toMatchTextContent(/Expand/);
    const panelIdAfterFinish =
      panelButtonAfterAnswer.getAttribute('aria-controls');
    expect(
      panelIdAfterFinish ? document.getElementById(panelIdAfterFinish) : null,
    ).toHaveAttribute('hidden');
    expect(
      within(activityElement).queryByRole('list', {
        name: 'Thinking and tool activity',
      }),
    ).not.toBeInTheDocument();
  });

  test('Should process thinking delta/end bursts deterministically and show no panel before activity', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Burst app', status: 'generating' });
    const socket = await openSession(user, session);
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Think first'),
    });
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();

    await emitFrame(socket, makeThinkingDelta({ text: 'Burst ' }));
    await emitFrame(socket, makeThinkingDelta({ text: 'thinking' }));
    await emitFrame(socket, makeThinkingEnd());

    const activity = screen.getByRole('region', { name: 'Technical details' });
    const panelButton = within(activity).getByRole('button', {
      name: /Technical details.*1 thinking step/i,
    });
    expect(panelButton).toHaveAttribute('aria-expanded', 'false');
    await user.click(panelButton);
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
    const thinkingButton = within(activity).getByRole('button', {
      name: /Thinking.*step 1/i,
    });
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'false');
    expect(within(activity).queryByText('Streaming')).not.toBeInTheDocument();
    const contentId = thinkingButton.getAttribute('aria-controls');
    expect(
      contentId ? document.getElementById(contentId) : null,
    ).toHaveAttribute('hidden');

    await user.click(thinkingButton);
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'true');
    expect(activity).toMatchTextContent(/Burst thinking/);

    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'true');
    expect(panelButton).toMatchTextContent(/Technical details/);
    expect(panelButton).toMatchTextContent(/1 thinking step/);
  });

  test('Should render orphan tool results and opaque text safely without crashing', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Orphan app', status: 'generating' });
    const socket = await openSession(user, session);
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Run tools'),
    });

    const dangerous =
      '<img src=x onerror="alert(1)"> <script>alert(1)</script>';
    await emitFrame(
      socket,
      makeToolResult({
        step: 1,
        call_id: 'orphan-call',
        name: 'unknown',
        is_error: true,
        summary: dangerous,
      }),
    );
    const { activity } = await expandTechnicalDetails(user);
    const orphanButton = within(activity).getByRole('button', {
      name: /unknown/,
    });
    expect(orphanButton).toHaveAttribute('aria-expanded', 'false');
    expect(orphanButton).toMatchTextContent(/unknown/);
    expect(orphanButton).toMatchTextContent(/Error/);
    expect(activity).toMatchTextContent(/<script>alert\(1\)<\/script>/);
    expect(activity.querySelector('script')).toBeNull();
    expect(activity.querySelector('img')).toBeNull();

    await user.click(orphanButton);
    expect(orphanButton).toHaveAttribute('aria-expanded', 'true');
    expect(activity).toMatchTextContent(/Call ID: orphan-call/);

    // Opaque, non-JSON arguments are previewed as text, never parsed.
    await emitFrame(
      socket,
      makeToolCall({
        step: 2,
        call_id: 'call-args',
        name: 'write_file',
        arguments: '{"path":"src/App.tsx","content":"unterminated …[truncated]',
      }),
    );
    const argsButton = within(activity).getByRole('button', {
      name: /write_file/,
    });
    expect(argsButton).toHaveAttribute('aria-expanded', 'true');
    expect(activity).toMatchTextContent(
      /\{"path":"src\/App\.tsx","content":"unterminated/,
    );

    await emitFrame(
      socket,
      makeToolResult({
        step: 2,
        call_id: 'call-args',
        name: 'write_file',
        summary: 'Wrote file',
      }),
    );
    expect(argsButton).toHaveAttribute('aria-expanded', 'false');
    expect(within(activity).getAllByRole('listitem')).toHaveLength(2);
  });

  test('Should keep manual technical details overrides through live events and turn_finished and reset collapsed on the next turn', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Manual app', status: 'generating' });
    const socket = await openSession(user, session);
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'First'),
    });
    await emitFrame(socket, makeThinkingDelta({ text: 'First thought' }));

    const activity = screen.getByRole('region', { name: 'Technical details' });
    const panelButton = within(activity).getByRole('button', {
      name: /thinking step/i,
    });
    expect(panelButton).toHaveAttribute('aria-expanded', 'false');

    // Manual expand while generating persists through live events.
    await user.click(panelButton);
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
    await emitFrame(socket, makeThinkingDelta({ text: ' more' }));
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
    await emitFrame(socket, makeToolCall({ call_id: 'c1', name: 'ls' }));
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
    await emitFrame(
      socket,
      makeToolResult({ call_id: 'c1', name: 'ls', summary: 'ok' }),
    );
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');

    // Manual collapse sticks through later live events and finish.
    await user.click(panelButton);
    expect(panelButton).toHaveAttribute('aria-expanded', 'false');
    await emitFrame(
      socket,
      makeThinkingDelta({ turn_id: 't1', step: 2, text: 'Next' }),
    );
    expect(panelButton).toHaveAttribute('aria-expanded', 'false');
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    expect(panelButton).toHaveAttribute('aria-expanded', 'false');

    // Manual expand after finish is also respected.
    await user.click(panelButton);
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');

    // A new turn keeps the finished turn's per-turn panel (with its manual
    // override) and gives the new turn's panel its own collapsed default.
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't2',
      message: makeMessage('u2', 'user', 'Second'),
    });
    expect(
      screen.getAllByRole('region', { name: 'Technical details' }),
    ).toHaveLength(1);
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');

    await emitFrame(
      socket,
      makeThinkingDelta({ turn_id: 't2', text: 'Second thought' }),
    );
    const regions = screen.getAllByRole('region', {
      name: 'Technical details',
    });
    expect(regions).toHaveLength(2);
    const freshActivity =
      regions.find((region) =>
        region.textContent?.includes('Second thought'),
      ) ?? regions[1];
    if (!freshActivity) throw new Error('Missing fresh activity panel');
    const freshPanelButton = within(freshActivity).getByRole('button', {
      name: /Technical details.*thinking step/i,
    });
    expect(freshPanelButton).toHaveAttribute('aria-expanded', 'false');
    await user.click(freshPanelButton);
    expect(freshPanelButton).toHaveAttribute('aria-expanded', 'true');
    expect(
      within(freshActivity).getByRole('button', {
        name: /Thinking.*step 1/i,
      }),
    ).toHaveAttribute('aria-expanded', 'true');
    expect(freshActivity).toMatchTextContent(/Second thought/);
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
  });

  test('Should clear transient live activity on reconnect and return to collapsed default', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Reconnect activity',
      status: 'generating',
    });
    const socket = await openSession(user, session);
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Long turn'),
    });
    await emitFrame(socket, makeThinkingDelta({ text: 'Live reasoning' }));
    const activity = screen.getByRole('region', { name: 'Technical details' });
    expect(
      within(activity).getByRole('button', { name: /thinking step/i }),
    ).toHaveAttribute('aria-expanded', 'false');

    await closeSocketFromServer(socket);
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();

    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2), {
      timeout: 1500,
    });
    const second = latestSocket();
    await connectSocket(second, session);
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();

    // Activity after reconnect starts fresh with the collapsed default.
    await emitFrame(
      second,
      makeThinkingDelta({ turn_id: 't1', step: 2, text: 'Resumed' }),
    );
    const resumed = screen.getByRole('region', { name: 'Technical details' });
    expect(resumed).toMatchTextContent(/Resumed/);
    expect(
      within(resumed).getByRole('button', { name: /thinking step/i }),
    ).toHaveAttribute('aria-expanded', 'false');
  });

  test('Should not render a technical details panel for a turn with no activity frames', async () => {
    const user = userEvent.setup();
    const session = makeSession({ title: 'Quiet app' });
    const socket = await openSession(user, session);
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Hello'),
    });
    await emitFrame(socket, {
      type: 'session',
      session: makeSession({ title: 'Quiet app', status: 'generating' }),
    });
    await emitFrame(socket, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'Hi',
    });
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();

    await emitFrame(socket, {
      type: 'assistant_message',
      turn_id: 't1',
      message: makeMessage('a1', 'assistant', 'Hi there'),
    });
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Hi there')).toBeInTheDocument();
  });

  test('Should expose accessible technical details toggle buttons operable by keyboard', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Keyboard app',
      status: 'generating',
    });
    const socket = await openSession(user, session);
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Keys'),
    });
    await emitFrame(socket, makeThinkingDelta({ text: 'Keyboard thinking' }));
    await emitFrame(socket, makeThinkingEnd());

    const activity = screen.getByRole('region', { name: 'Technical details' });
    const panelButton = within(activity).getByRole('button', {
      name: /thinking step/i,
    });
    expect(panelButton).toHaveAttribute('type', 'button');
    expect(panelButton).toHaveAttribute('aria-expanded', 'false');
    const panelId = panelButton.getAttribute('aria-controls');
    expect(panelId ? document.getElementById(panelId) : null).not.toBeNull();
    expect(activity.querySelector('[aria-live="polite"]')).not.toBeNull();

    panelButton.focus();
    expect(document.activeElement).toBe(panelButton);
    await user.keyboard('{Enter}');
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');
    await user.keyboard(' ');
    expect(panelButton).toHaveAttribute('aria-expanded', 'false');
    await user.keyboard('{Enter}');
    expect(panelButton).toHaveAttribute('aria-expanded', 'true');

    const thinkingButton = within(activity).getByRole('button', {
      name: /Thinking.*step 1/i,
    });
    expect(thinkingButton).toHaveAttribute('type', 'button');
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'false');
    const contentId = thinkingButton.getAttribute('aria-controls');
    expect(
      contentId ? document.getElementById(contentId) : null,
    ).not.toBeNull();
    thinkingButton.focus();
    expect(document.activeElement).toBe(thinkingButton);
    await user.keyboard('{Enter}');
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'true');
    await user.keyboard(' ');
    expect(thinkingButton).toHaveAttribute('aria-expanded', 'false');
  });

  test('Should never render report_progress or propose_plan as technical details rows', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Filtered app',
      status: 'generating',
    });
    const socket = await openSession(user, session);
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Track me'),
    });

    await emitFrame(
      socket,
      makeToolCall({
        turn_id: 't1',
        call_id: 'progress-call',
        name: 'report_progress',
        arguments: '{"stage":"planning"}',
      }),
    );
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    await emitFrame(
      socket,
      makeToolResult({
        turn_id: 't1',
        call_id: 'progress-call',
        name: 'report_progress',
        summary: '{"ok":true}',
      }),
    );
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();

    await emitFrame(
      socket,
      makeToolCall({
        turn_id: 't1',
        call_id: 'plan-call',
        name: 'propose_plan',
        arguments: '{"title":"Plan"}',
      }),
    );
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    await emitFrame(
      socket,
      makeToolResult({
        turn_id: 't1',
        call_id: 'plan-call',
        name: 'propose_plan',
        summary: '{"ok":true}',
      }),
    );
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();

    await emitFrame(
      socket,
      makeToolCall({
        turn_id: 't1',
        call_id: 'real-call',
        name: 'read_file',
        arguments: '{"path":"src/App.tsx"}',
      }),
    );
    const { activity } = await expandTechnicalDetails(user);
    const rows = within(activity).getAllByRole('listitem');
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchTextContent(/read_file/);
    expect(activity).not.toMatchTextContent(/report_progress/);
    expect(activity).not.toMatchTextContent(/propose_plan/);

    // Control tool frames arriving after a real row still add no rows.
    await emitFrame(
      socket,
      makeToolCall({
        turn_id: 't1',
        call_id: 'late-progress',
        name: 'report_progress',
        arguments: '{"stage":"building"}',
      }),
    );
    await emitFrame(
      socket,
      makeToolCall({
        turn_id: 't1',
        call_id: 'late-plan',
        name: 'propose_plan',
        arguments: '{"title":"Updated plan"}',
      }),
    );
    expect(within(activity).getAllByRole('listitem')).toHaveLength(1);
    expect(activity).not.toMatchTextContent(/report_progress/);
    expect(activity).not.toMatchTextContent(/propose_plan/);
  });

  test('Should auto-scroll to newest activity while streaming', async () => {
    const user = userEvent.setup();
    const history = Array.from({ length: 24 }, (_, index) =>
      makeMessage(
        `m${index}`,
        index % 2 === 0 ? 'user' : 'assistant',
        `History message ${index} with enough content to make the conversation taller than the viewport.`,
      ),
    );
    const session = makeSession({ title: 'Scroll app', status: 'generating' });
    const socket = await openSession(user, session, history);
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u-new', 'user', 'Newest question'),
    });

    const chat = screen.getByRole('region', { name: 'Session chat' });
    const scroller = chat.querySelector<HTMLElement>('div.overflow-y-auto');
    expect(scroller).not.toBeNull();
    if (!scroller) return;
    scroller.style.flex = 'none';
    scroller.style.height = '200px';
    scroller.style.overflowY = 'auto';
    expect(scroller.scrollHeight).toBeGreaterThan(scroller.clientHeight);

    await emitFrame(
      socket,
      makeThinkingDelta({
        turn_id: 't1',
        text: 'A long line of thinking that grows the activity panel.',
      }),
    );
    const maxScrollAfterDelta = scroller.scrollHeight - scroller.clientHeight;
    expect(scroller.scrollTop).toBeGreaterThanOrEqual(
      Math.max(0, maxScrollAfterDelta - 2),
    );

    await emitFrame(socket, makeThinkingEnd({ turn_id: 't1' }));
    const maxScrollAfterEnd = scroller.scrollHeight - scroller.clientHeight;
    expect(scroller.scrollTop).toBeGreaterThanOrEqual(
      Math.max(0, maxScrollAfterEnd - 2),
    );
  });
});
