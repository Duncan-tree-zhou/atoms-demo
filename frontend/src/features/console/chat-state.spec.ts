import {
  activeStreamingText,
  applyServerFrame,
  type ChatState,
  chatReducer,
  createInitialChatState,
  isActivityItemExpanded,
  isActivityPanelExpanded,
  mergeMessages,
  progressCardsForState,
  upsertMessage,
} from './chat-state';
import {
  DEFAULT_DELETE_FAILURE_MESSAGE,
  deleteFailureMessage,
  deriveDeleteView,
} from './deletion';
import type {
  DeleteProgress,
  Message,
  MessageRole,
  ProgressSnapshot,
  ServerFrame,
  Session,
} from './types';

const makeSession = (overrides: Partial<Session> = {}): Session => ({
  id: 's1',
  title: 'New session',
  status: 'idle',
  published_url: null,
  published_at: null,
  last_error: null,
  created_at: '2026-12-18T12:00:00Z',
  updated_at: '2026-12-18T12:00:00Z',
  ...overrides,
});

const makeMessage = (
  id: string,
  role: MessageRole = 'user',
  content = `content ${id}`,
  created_at = '2026-12-18T12:01:00Z',
): Message => ({ id, role, content, created_at });

const apply = (state: ChatState, frame: ServerFrame) =>
  applyServerFrame(state, frame);

const makeProgressSnapshot = (
  overrides: Partial<ProgressSnapshot> = {},
): ProgressSnapshot => ({
  stage: 'analyzing',
  title: 'Working on your request',
  detail: null,
  plan: [],
  status: 'running',
  source: 'derived',
  updated_at: '2026-12-18T12:01:05Z',
  ...overrides,
});

const makeProgress = (
  overrides: {
    session_id?: string;
    turn_id?: string;
    seq?: number;
    progress?: Partial<ProgressSnapshot>;
  } = {},
): Extract<ServerFrame, { type: 'progress' }> => ({
  type: 'progress',
  session_id: overrides.session_id ?? 's1',
  turn_id: overrides.turn_id ?? 't1',
  seq: overrides.seq ?? 1,
  progress: makeProgressSnapshot(overrides.progress),
});

function readyState(
  session: Session = makeSession(),
  overrides: Partial<ChatState> = {},
): ChatState {
  const loading = chatReducer(createInitialChatState(), {
    type: 'load_started',
  });
  const loaded = chatReducer(loading, {
    type: 'load_succeeded',
    session,
    messages: [],
  });
  return {
    ...apply(loaded, { type: 'ready', session }),
    ...overrides,
  };
}

function activeTurnState(
  session: Session = makeSession({ status: 'generating' }),
): ChatState {
  const state = readyState(session);
  const echoed = apply(state, {
    type: 'user_message',
    turn_id: 't1',
    message: makeMessage('u1', 'user', 'Build a site'),
  });
  return apply(echoed, {
    type: 'status',
    session_id: session.id,
    status: session.status,
  });
}

function doneDeleteStepsFixture() {
  return [
    {
      id: 'take_site_offline' as const,
      label: 'Take website offline',
      status: 'done' as const,
    },
    {
      id: 'clean_files' as const,
      label: 'Clean session files',
      status: 'done' as const,
    },
    {
      id: 'remove_config' as const,
      label: 'Remove publication config',
      status: 'done' as const,
    },
  ];
}

describe('Chat state reducer', () => {
  test('Should track loading, ready and failed load states', () => {
    const initial = createInitialChatState();
    expect(initial.loading).toBe(true);
    expect(initial.session).toBeNull();

    const loading = chatReducer(initial, { type: 'load_started' });
    expect(loading.loading).toBe(true);
    expect(loading.connection).toBe('connecting');

    const session = makeSession();
    const history = [makeMessage('m1')];
    const loaded = chatReducer(loading, {
      type: 'load_succeeded',
      session,
      messages: history,
    });
    expect(loaded.loading).toBe(false);
    expect(loaded.session).toEqual(session);
    expect(loaded.messages).toEqual(history);

    const failed = chatReducer(loaded, {
      type: 'load_failed',
      message: 'Server unavailable',
    });
    expect(failed.loading).toBe(false);
    expect(failed.loadError).toBe('Server unavailable');
    expect(failed.fatalError).toBeNull();
    expect(failed.connection).toBe('disconnected');

    const fatal = chatReducer(loaded, {
      type: 'load_failed',
      message: 'This session no longer exists.',
      fatal: true,
    });
    expect(fatal.loadError).toBeNull();
    expect(fatal.fatalError).toBe('This session no longer exists.');
  });

  test('Should connect on ready and ignore a ready frame for another session', () => {
    const session = makeSession({ status: 'generating', title: 'Coffee shop' });
    const state = apply(createInitialChatState(), { type: 'ready', session });
    expect(state.connection).toBe('connected');
    expect(state.session).toEqual(session);
    expect(state.loading).toBe(false);

    const other = apply(state, {
      type: 'ready',
      session: makeSession({ id: 's2' }),
    });
    expect(other).toBe(state);
  });

  test('Should append a user_message echo once and track the active turn', () => {
    const state = chatReducer(readyState(), { type: 'message_sent' });
    expect(state.pendingSend).toBe(true);

    const message = makeMessage('u1', 'user', 'Build a landing page');
    const echoed = apply(state, {
      type: 'user_message',
      turn_id: 't1',
      message,
      client_message_id: 'c1',
    });
    expect(echoed.messages).toEqual([message]);
    expect(echoed.activeTurnId).toBe('t1');
    expect(echoed.pendingSend).toBe(false);
    expect(echoed.actionError).toBeNull();

    const duplicate = apply(echoed, {
      type: 'user_message',
      turn_id: 't1',
      message,
    });
    expect(duplicate.messages).toEqual([message]);
    expect(duplicate.messages).toHaveLength(1);
  });

  test('Should update every session field from a session snapshot', () => {
    const state = readyState();
    const snapshot = makeSession({
      title: 'Coffee shop landing page',
      status: 'publishing',
      published_url: 'https://atoms.treezh.com/p/s1/',
      published_at: '2026-12-18T12:05:00Z',
      last_error: null,
      updated_at: '2026-12-18T12:06:00Z',
    });
    const next = apply(state, { type: 'session', session: snapshot });
    expect(next.session).toEqual(snapshot);
    expect(next.messages).toEqual(state.messages);

    const mismatch = apply(next, {
      type: 'session',
      session: makeSession({ id: 's2' }),
    });
    expect(mismatch).toBe(next);
  });

  test('Should apply all five status transitions and clear active turns on terminal statuses', () => {
    const base = activeTurnState();

    const queued = apply(base, {
      type: 'status',
      session_id: 's1',
      status: 'queued',
    });
    expect(queued.session?.status).toBe('queued');
    expect(queued.activeTurnId).toBe('t1');

    const generating = apply(queued, {
      type: 'status',
      session_id: 's1',
      status: 'generating',
    });
    expect(generating.session?.status).toBe('generating');
    expect(generating.activeTurnId).toBe('t1');

    const publishingBase: ChatState = {
      ...generating,
      streamingByTurn: { t1: 'partial' },
      publishPending: true,
      publishError: 'old error',
      cancelRequested: true,
    };
    const publishing = apply(publishingBase, {
      type: 'status',
      session_id: 's1',
      status: 'publishing',
    });
    expect(publishing.session?.status).toBe('publishing');
    expect(publishing.activeTurnId).toBeNull();
    expect(publishing.streamingByTurn).toEqual({});
    expect(publishing.cancelRequested).toBe(false);
    expect(publishing.publishPending).toBe(false);
    expect(publishing.publishError).toBeNull();

    const failed = apply(generating, {
      type: 'status',
      session_id: 's1',
      status: 'failed',
    });
    expect(failed.session?.status).toBe('failed');
    expect(failed.activeTurnId).toBeNull();

    const idle = apply(
      { ...generating, cancelRequested: true },
      { type: 'status', session_id: 's1', status: 'idle' },
    );
    expect(idle.session?.status).toBe('idle');
    expect(idle.activeTurnId).toBeNull();
    expect(idle.streamingByTurn).toEqual({});
    expect(idle.cancelRequested).toBe(false);

    const mismatch = apply(generating, {
      type: 'status',
      session_id: 'other',
      status: 'idle',
    });
    expect(mismatch).toBe(generating);
  });

  test('Should stream assistant deltas and replace them with the final assistant message', () => {
    const base = activeTurnState();
    const delta1 = apply(base, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'Hel',
    });
    const delta2 = apply(delta1, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'lo',
    });
    const delta3 = apply(delta2, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: '',
    });
    expect(delta3.streamingByTurn.t1).toBe('Hello');
    expect(activeStreamingText(delta3)).toBe('Hello');

    const mismatched = apply(delta3, {
      type: 'assistant_delta',
      turn_id: 't2',
      text: 'stale',
    });
    expect(mismatched).toBe(delta3);

    const finalMessage = makeMessage(
      'a1',
      'assistant',
      'Hello world!',
      '2026-12-18T12:02:00Z',
    );
    const final = apply(delta3, {
      type: 'assistant_message',
      turn_id: 't1',
      message: finalMessage,
    });
    expect(final.messages.map((message) => message.id)).toEqual(['u1', 'a1']);
    expect(final.streamingByTurn).toEqual({});
    expect(activeStreamingText(final)).toBe('');
    expect(final.activeTurnId).toBe('t1');

    const duplicate = apply(final, {
      type: 'assistant_message',
      turn_id: 't1',
      message: finalMessage,
    });
    expect(duplicate.messages).toHaveLength(2);

    const finished = apply(duplicate, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    expect(finished.activeTurnId).toBeNull();
    expect(finished.messages).toHaveLength(2);
    expect(finished.finishedTurnIds).toContain('t1');

    const lateDelta = apply(finished, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'late',
    });
    expect(lateDelta).toBe(finished);
  });

  test('Should tolerate zero deltas and adopt the delta turn after reconnecting mid-generation', () => {
    const reconnected = readyState(makeSession({ status: 'generating' }));
    expect(reconnected.activeTurnId).toBeNull();

    const adopted = apply(reconnected, {
      type: 'assistant_delta',
      turn_id: 't9',
      text: 'Recovered',
    });
    expect(adopted.activeTurnId).toBe('t9');
    expect(adopted.streamingByTurn.t9).toBe('Recovered');

    const idle = readyState(makeSession({ status: 'idle' }));
    const ignored = apply(idle, {
      type: 'assistant_delta',
      turn_id: 't9',
      text: 'ignored',
    });
    expect(ignored).toBe(idle);
  });

  test('Should dedupe assistant messages already present in refreshed history', () => {
    const user = makeMessage('u1', 'user', 'Hi');
    const assistant = makeMessage('a1', 'assistant', 'Welcome');
    const state: ChatState = {
      ...readyState(makeSession({ status: 'generating' })),
      messages: [user, assistant],
      activeTurnId: 't1',
      streamingByTurn: { t1: 'Welcome' },
    };

    const same = apply(state, {
      type: 'assistant_message',
      turn_id: 't1',
      message: assistant,
    });
    expect(same.messages).toEqual([user, assistant]);
    expect(same.messages).toHaveLength(2);
    expect(same.streamingByTurn).toEqual({});

    const updated = apply(state, {
      type: 'assistant_message',
      turn_id: 't1',
      message: { ...assistant, content: 'Welcome back' },
    });
    expect(updated.messages).toHaveLength(2);
    expect(updated.messages[1]?.content).toBe('Welcome back');
  });

  test('Should handle completed, cancelled and error turn_finished frames without fake rows', () => {
    const base = activeTurnState();
    const streaming: ChatState = {
      ...base,
      streamingByTurn: { t1: 'partial' },
      pendingSend: true,
      cancelRequested: true,
    };

    const completed = apply(base, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    expect(completed.activeTurnId).toBeNull();
    expect(completed.messages).toHaveLength(1);
    expect(completed.actionError).toBeNull();

    const cancelled = apply(streaming, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'cancelled',
    });
    expect(cancelled.activeTurnId).toBeNull();
    expect(cancelled.streamingByTurn).toEqual({});
    expect(cancelled.cancelRequested).toBe(false);
    expect(cancelled.messages).toHaveLength(1);
    expect(cancelled.actionError).toBeNull();

    const errored = apply(streaming, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'error',
      error: { code: 'model_error', message: 'Model timed out' },
    });
    expect(errored.activeTurnId).toBeNull();
    expect(errored.actionError).toBe('Model timed out');
    expect(errored.session?.status).toBe('failed');
    expect(errored.session?.last_error).toBe('Model timed out');
    expect(errored.messages).toHaveLength(1);

    const fallbackError = apply(base, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'error',
      error: { code: 'agent_error', message: '   ' },
    });
    expect(fallbackError.actionError).toBe(
      'The turn failed. Please try again.',
    );

    const stale = apply(base, {
      type: 'turn_finished',
      turn_id: 'old-turn',
      finish_reason: 'cancelled',
    });
    expect(stale).toBe(base);
  });

  test('Should keep messages ordered across multiple turns', () => {
    let state = readyState(makeSession({ status: 'generating' }));
    const user1 = makeMessage('u1', 'user', 'First', '2026-12-18T12:01:00Z');
    const assistant1 = makeMessage(
      'a1',
      'assistant',
      'First answer',
      '2026-12-18T12:01:30Z',
    );
    const user2 = makeMessage('u2', 'user', 'Second', '2026-12-18T12:02:00Z');
    const assistant2 = makeMessage(
      'a2',
      'assistant',
      'Second answer',
      '2026-12-18T12:02:30Z',
    );

    state = apply(state, {
      type: 'user_message',
      turn_id: 't1',
      message: user1,
    });
    state = apply(state, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'First',
    });
    state = apply(state, {
      type: 'assistant_message',
      turn_id: 't1',
      message: assistant1,
    });
    state = apply(state, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    state = apply(state, {
      type: 'user_message',
      turn_id: 't2',
      message: user2,
    });
    state = apply(state, {
      type: 'assistant_delta',
      turn_id: 't2',
      text: 'Second',
    });
    state = apply(state, {
      type: 'assistant_message',
      turn_id: 't2',
      message: assistant2,
    });
    state = apply(state, {
      type: 'turn_finished',
      turn_id: 't2',
      finish_reason: 'completed',
    });

    expect(state.messages.map((message) => message.id)).toEqual([
      'u1',
      'a1',
      'u2',
      'a2',
    ]);
    expect(state.activeTurnId).toBeNull();
    expect(state.streamingByTurn).toEqual({});
  });

  test('Should update published fields and clear publish errors', () => {
    const state = readyState(makeSession({ status: 'publishing' }), {
      publishPending: true,
      publishError: 'old failure',
    });
    const published = apply(state, {
      type: 'published',
      session_id: 's1',
      published_url: 'https://atoms.treezh.com/p/s1/',
      published_at: '2026-12-18T12:05:00Z',
    });
    expect(published.session?.published_url).toBe(
      'https://atoms.treezh.com/p/s1/',
    );
    expect(published.session?.published_at).toBe('2026-12-18T12:05:00Z');
    expect(published.publishPending).toBe(false);
    expect(published.publishError).toBeNull();

    const mismatch = apply(published, {
      type: 'published',
      session_id: 'other',
      published_url: 'https://atoms.treezh.com/p/other/',
      published_at: '2026-12-18T12:06:00Z',
    });
    expect(mismatch).toBe(published);
  });

  test('Should surface error frames and keep the connection open', () => {
    const base = readyState();
    for (const code of [
      'invalid_request',
      'turn_in_progress',
      'publish_in_progress',
      'internal_error',
    ]) {
      const state = apply(
        { ...base, pendingSend: true },
        {
          type: 'error',
          code,
          message: `Detail for ${code}`,
        },
      );
      expect(state.actionError).toBe(`Detail for ${code}`);
      expect(state.pendingSend).toBe(false);
      expect(state.connection).toBe('connected');
    }

    const fallback = apply(base, {
      type: 'error',
      code: 'turn_in_progress',
      message: '',
    });
    expect(fallback.actionError).toMatch(/turn is already in progress/i);

    const cleared = chatReducer(fallback, { type: 'clear_action_error' });
    expect(cleared.actionError).toBeNull();
  });

  test('Should handle send, cancel, publish and fatal actions', () => {
    const base = readyState();
    expect(chatReducer(base, { type: 'message_sent' }).pendingSend).toBe(true);

    const sendFailed = chatReducer(base, {
      type: 'send_failed',
      message: 'Socket closed',
    });
    expect(sendFailed.pendingSend).toBe(false);
    expect(sendFailed.actionError).toBe('Socket closed');

    expect(
      chatReducer(base, { type: 'cancel_requested' }).cancelRequested,
    ).toBe(true);

    const actionError = chatReducer(base, {
      type: 'action_error',
      message: 'Refresh failed',
    });
    expect(actionError.actionError).toBe('Refresh failed');

    const started = chatReducer(
      { ...base, publishError: 'old' },
      { type: 'publish_started' },
    );
    expect(started.publishPending).toBe(true);
    expect(started.publishError).toBeNull();

    const succeeded = chatReducer(started, {
      type: 'publish_succeeded',
      session: makeSession({ status: 'publishing' }),
    });
    expect(succeeded.session?.status).toBe('publishing');
    expect(succeeded.publishPending).toBe(false);
    expect(succeeded.publishError).toBeNull();

    const failed = chatReducer(started, {
      type: 'publish_failed',
      message: 'Another session is publishing.',
    });
    expect(failed.publishPending).toBe(false);
    expect(failed.publishError).toBe('Another session is publishing.');

    const fatal = chatReducer(activeTurnState(), {
      type: 'fatal_error',
      message: 'Session gone',
    });
    expect(fatal.fatalError).toBe('Session gone');
    expect(fatal.connection).toBe('disconnected');
    expect(fatal.activeTurnId).toBeNull();
  });

  test('Should ignore stale REST/publish snapshots older than current session state', () => {
    const current = makeSession({
      title: 'Published app',
      status: 'idle',
      published_url: 'https://atoms.treezh.com/p/s1/',
      published_at: '2026-12-18T12:10:00Z',
      updated_at: '2026-12-18T12:10:00Z',
    });
    const state: ChatState = {
      ...readyState(current),
      publishPending: true,
      publishError: 'old publish error',
    };
    const stale = makeSession({
      title: 'Old app',
      status: 'generating',
      updated_at: '2026-12-18T12:00:00Z',
    });

    const refreshed = chatReducer(state, {
      type: 'session_refreshed',
      session: stale,
    });
    expect(refreshed.session).toEqual(current);

    const staleSessionFrame = apply(state, {
      type: 'session',
      session: stale,
    });
    expect(staleSessionFrame.session).toEqual(current);

    const settled = chatReducer(state, {
      type: 'publish_succeeded',
      session: { ...stale, status: 'publishing' },
    });
    expect(settled.session).toEqual(current);
    expect(settled.publishPending).toBe(false);
    expect(settled.publishError).toBeNull();

    const newer = makeSession({
      status: 'publishing',
      updated_at: '2026-12-18T12:20:00Z',
    });
    const applied = chatReducer(state, {
      type: 'publish_succeeded',
      session: newer,
    });
    expect(applied.session?.status).toBe('publishing');
    expect(applied.session?.updated_at).toBe('2026-12-18T12:20:00Z');
    expect(applied.publishPending).toBe(false);
    expect(applied.publishError).toBeNull();

    const justSettled = chatReducer(state, { type: 'publish_settled' });
    expect(justSettled.publishPending).toBe(false);
    expect(justSettled.publishError).toBeNull();
    expect(justSettled.session).toEqual(current);
  });

  test('Should merge refreshed history without duplicates or losing live messages', () => {
    const u1 = makeMessage('u1', 'user', 'One');
    const a1 = makeMessage('a1', 'assistant', 'Answer');
    const u2 = makeMessage('u2', 'user', 'Two');
    const merged = mergeMessages([u1, a1], [u1, a1]);
    expect(merged).toEqual([u1, a1]);
    expect(mergeMessages([u1, u2], [u1, a1])).toEqual([u1, a1, u2]);

    const state = readyState(makeSession(), { messages: [u1, u2] });
    const refreshed = chatReducer(state, {
      type: 'messages_refreshed',
      messages: [u1, a1],
    });
    expect(refreshed.messages.map((message) => message.id)).toEqual([
      'u1',
      'a1',
      'u2',
    ]);
  });

  test('Should update session snapshots and track active streaming text', () => {
    const state = readyState();
    expect(activeStreamingText(state)).toBe('');
    const refreshed = chatReducer(state, {
      type: 'session_refreshed',
      session: makeSession({ title: 'Renamed', status: 'generating' }),
    });
    expect(refreshed.session?.title).toBe('Renamed');
    expect(refreshed.session?.status).toBe('generating');

    const streaming = apply(refreshed, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'Working',
    });
    expect(activeStreamingText(streaming)).toBe('Working');

    const other = upsertMessage([makeMessage('m1')], makeMessage('m1'));
    expect(other).toHaveLength(1);
  });

  test('Should accumulate thinking deltas per step in arrival order', () => {
    const base = activeTurnState();
    expect(base.activity).toBeNull();

    let state = apply(base, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'First ',
    });
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'thought',
    });

    expect(state.activity?.turnId).toBe('t1');
    expect(state.activity?.finished).toBe(false);
    expect(state.activity?.items).toHaveLength(1);
    const first = state.activity?.items[0];
    expect(first).toMatchObject({
      kind: 'thinking',
      step: 1,
      text: 'First thought',
      status: 'streaming',
    });
    expect(first ? isActivityItemExpanded(first) : null).toBe(true);
    expect(
      state.activity ? isActivityPanelExpanded(state.activity) : null,
    ).toBe(false);

    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 2,
      text: 'Second ',
    });
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 2,
      text: 'thought',
    });

    const items = state.activity?.items ?? [];
    expect(
      items.map((item) => (item.kind === 'thinking' ? item.step : 0)),
    ).toEqual([1, 2]);
    expect(items[0]).toMatchObject({
      kind: 'thinking',
      step: 1,
      text: 'First thought',
      status: 'ended',
    });
    expect(items[0] ? isActivityItemExpanded(items[0]) : null).toBe(false);
    expect(items[1]).toMatchObject({
      kind: 'thinking',
      step: 2,
      text: 'Second thought',
      status: 'streaming',
    });
    expect(items[1] ? isActivityItemExpanded(items[1]) : null).toBe(true);
    expect(state.messages).toHaveLength(1);
  });

  test('Should collapse finished thinking segments deterministically for bursts and missing ends', () => {
    const base = activeTurnState();

    // Burst: deltas followed by thinking_end in one ordered batch.
    let state = apply(base, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'A',
    });
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'B',
    });
    state = apply(state, { type: 'thinking_end', turn_id: 't1', step: 1 });
    const ended = state.activity?.items[0];
    expect(ended).toMatchObject({
      kind: 'thinking',
      text: 'AB',
      status: 'ended',
    });
    expect(ended ? isActivityItemExpanded(ended) : null).toBe(false);

    // Missing thinking_end: the next non-thinking phase ends the segment.
    let superseded = apply(base, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Before tool',
    });
    superseded = apply(superseded, {
      type: 'tool_call',
      turn_id: 't1',
      step: 1,
      call_id: 'c1',
      name: 'ls',
      arguments: '{}',
    });
    const supersededThinking = superseded.activity?.items[0];
    expect(supersededThinking).toMatchObject({
      kind: 'thinking',
      status: 'ended',
    });
    expect(
      supersededThinking ? isActivityItemExpanded(supersededThinking) : null,
    ).toBe(false);

    // assistant_delta also ends a streaming thinking segment.
    const beforeAnswer = apply(base, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Then answer',
    });
    const answered = apply(beforeAnswer, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'Hello',
    });
    expect(answered.activity?.items[0]).toMatchObject({ status: 'ended' });
    expect(answered.streamingByTurn.t1).toBe('Hello');

    // thinking_end without any delta does not create an empty row.
    const endOnly = apply(base, {
      type: 'thinking_end',
      turn_id: 't1',
      step: 4,
    });
    expect(endOnly.activity?.items ?? []).toHaveLength(0);
    expect(endOnly.messages).toHaveLength(1);
  });

  test('Should pair tool calls with results and append orphan results standalone', () => {
    const base = activeTurnState();
    let state = apply(base, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Plan',
    });
    state = apply(state, {
      type: 'tool_call',
      turn_id: 't1',
      step: 1,
      call_id: 'c1',
      name: 'read_file',
      arguments: '{"path":"a.ts"',
    });

    let items = state.activity?.items ?? [];
    expect(items.map((item) => item.kind)).toEqual(['thinking', 'tool']);
    expect(items[1]).toMatchObject({
      kind: 'tool',
      callId: 'c1',
      name: 'read_file',
      arguments: '{"path":"a.ts"',
      status: 'running',
      isError: false,
      summary: '',
    });
    expect(items[1] ? isActivityItemExpanded(items[1]) : null).toBe(true);

    // Duplicate tool_call updates the same row in place.
    state = apply(state, {
      type: 'tool_call',
      turn_id: 't1',
      step: 1,
      call_id: 'c1',
      name: 'read_file',
      arguments: '{"path":"b.ts"',
    });
    items = state.activity?.items ?? [];
    expect(items).toHaveLength(2);
    expect(items[1]).toMatchObject({
      kind: 'tool',
      arguments: '{"path":"b.ts"',
      status: 'running',
      name: 'read_file',
    });

    // Matching success result collapses the paired row.
    state = apply(state, {
      type: 'tool_result',
      turn_id: 't1',
      step: 1,
      call_id: 'c1',
      name: 'read_file',
      is_error: false,
      summary: 'Read b.ts',
    });
    items = state.activity?.items ?? [];
    expect(items).toHaveLength(2);
    expect(items[1]).toMatchObject({
      kind: 'tool',
      callId: 'c1',
      status: 'completed',
      isError: false,
      summary: 'Read b.ts',
      arguments: '{"path":"b.ts"',
    });
    expect(items[1] ? isActivityItemExpanded(items[1]) : null).toBe(false);

    // Error result is marked and keeps its arrival position.
    state = apply(state, {
      type: 'tool_call',
      turn_id: 't1',
      step: 1,
      call_id: 'c2',
      name: 'run_build',
      arguments: '{}',
    });
    state = apply(state, {
      type: 'tool_result',
      turn_id: 't1',
      step: 1,
      call_id: 'c2',
      name: 'run_build',
      is_error: true,
      summary: 'build failed',
    });
    items = state.activity?.items ?? [];
    expect(
      items.map((item) => (item.kind === 'tool' ? item.callId : item.kind)),
    ).toEqual(['thinking', 'c1', 'c2']);
    expect(items[2]).toMatchObject({
      kind: 'tool',
      status: 'error',
      isError: true,
      summary: 'build failed',
    });
    expect(items[2] ? isActivityItemExpanded(items[2]) : null).toBe(false);

    // Orphan result creates a standalone row.
    state = apply(state, {
      type: 'tool_result',
      turn_id: 't1',
      step: 2,
      call_id: 'orphan-1',
      name: 'unknown',
      is_error: true,
      summary: 'Lost call output',
    });
    items = state.activity?.items ?? [];
    expect(items).toHaveLength(4);
    expect(items[3]).toMatchObject({
      kind: 'tool',
      callId: 'orphan-1',
      name: 'unknown',
      arguments: '',
      status: 'error',
      isError: true,
      summary: 'Lost call output',
    });
    expect(items[3] ? isActivityItemExpanded(items[3]) : null).toBe(false);

    // Empty orphan name falls back to "unknown".
    state = apply(state, {
      type: 'tool_result',
      turn_id: 't1',
      step: 2,
      call_id: 'orphan-2',
      name: '   ',
      is_error: false,
      summary: 'ok',
    });
    expect(state.activity?.items[4]).toMatchObject({
      kind: 'tool',
      callId: 'orphan-2',
      name: 'unknown',
      status: 'completed',
      isError: false,
    });

    // Activity frames never enter the persisted messages list.
    expect(state.messages).toHaveLength(1);
    expect(state.messages[0]).toMatchObject({
      role: 'user',
      content: 'Build a site',
    });
  });

  test('Should defensively filter report_progress and propose_plan control tool frames', () => {
    const base = activeTurnState();
    let state = apply(base, {
      type: 'tool_call',
      turn_id: 't1',
      step: 1,
      call_id: 'progress-call',
      name: 'report_progress',
      arguments: '{"stage":"planning"}',
    });
    state = apply(state, {
      type: 'tool_result',
      turn_id: 't1',
      step: 1,
      call_id: 'progress-call',
      name: 'report_progress',
      is_error: false,
      summary: '{"ok":true}',
    });
    expect(state.activity?.items ?? []).toHaveLength(0);

    // Frames for either control tool (including padded names) are ignored for
    // both calls and orphan results, so they can never become rows.
    for (const name of ['propose_plan', ' propose_plan ']) {
      state = apply(state, {
        type: 'tool_call',
        turn_id: 't1',
        step: 2,
        call_id: `plan-call-${name.length}`,
        name,
        arguments: '{"title":"Plan"}',
      });
      state = apply(state, {
        type: 'tool_result',
        turn_id: 't1',
        step: 2,
        call_id: `plan-result-${name.length}`,
        name,
        is_error: false,
        summary: '{"ok":true}',
      });
      expect(state.activity?.items ?? []).toHaveLength(0);
    }
    expect(state.activity).toBeNull();

    // Real tools still produce rows after the ignored control frames.
    state = apply(state, {
      type: 'tool_call',
      turn_id: 't1',
      step: 3,
      call_id: 'read-1',
      name: 'read_file',
      arguments: '{"path":"src/App.tsx"}',
    });
    const items = state.activity?.items ?? [];
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({
      kind: 'tool',
      callId: 'read-1',
      name: 'read_file',
      status: 'running',
    });
  });

  test('Should ignore stale, other-turn, post-finish and idle activity frames', () => {
    const base = activeTurnState();
    const thinking = apply(base, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Live',
    });

    const otherTurn = apply(thinking, {
      type: 'thinking_delta',
      turn_id: 't9',
      step: 1,
      text: 'stale',
    });
    expect(otherTurn).toBe(thinking);
    const otherTool = apply(thinking, {
      type: 'tool_call',
      turn_id: 't9',
      step: 1,
      call_id: 'x',
      name: 'n',
      arguments: '',
    });
    expect(otherTool).toBe(thinking);
    const otherEnd = apply(thinking, {
      type: 'thinking_end',
      turn_id: 't9',
      step: 1,
    });
    expect(otherEnd).toBe(thinking);

    const finished = apply(thinking, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    expect(
      apply(finished, {
        type: 'thinking_delta',
        turn_id: 't1',
        step: 2,
        text: 'late',
      }),
    ).toBe(finished);
    expect(
      apply(finished, { type: 'thinking_end', turn_id: 't1', step: 1 }),
    ).toBe(finished);
    expect(
      apply(finished, {
        type: 'tool_call',
        turn_id: 't1',
        step: 2,
        call_id: 'c',
        name: 'x',
        arguments: '',
      }),
    ).toBe(finished);
    expect(
      apply(finished, {
        type: 'tool_result',
        turn_id: 't1',
        step: 2,
        call_id: 'c',
        name: 'x',
        is_error: false,
        summary: '',
      }),
    ).toBe(finished);

    const idle = readyState();
    expect(
      apply(idle, {
        type: 'thinking_delta',
        turn_id: 't1',
        step: 1,
        text: 'x',
      }),
    ).toBe(idle);
  });

  test('Should adopt activity frames after reconnecting mid-generation', () => {
    const reconnected = readyState(makeSession({ status: 'generating' }));
    expect(reconnected.activeTurnId).toBeNull();

    const adopted = apply(reconnected, {
      type: 'thinking_delta',
      turn_id: 't9',
      step: 1,
      text: 'Recovered',
    });
    expect(adopted.activeTurnId).toBe('t9');
    expect(adopted.activity?.turnId).toBe('t9');
    expect(adopted.activity?.items[0]).toMatchObject({
      kind: 'thinking',
      text: 'Recovered',
      status: 'streaming',
    });
    expect(adopted.activity?.items[0]?.manualExpanded).toBeNull();
  });

  test('Should retain finished activity collapsed on every outcome until next turn or ready', () => {
    const outcomes = ['completed', 'cancelled', 'error'] as const;
    for (const finishReason of outcomes) {
      let state = activeTurnState();
      state = apply(state, {
        type: 'thinking_delta',
        turn_id: 't1',
        step: 1,
        text: 'Think',
      });
      state = apply(state, {
        type: 'tool_call',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'ls',
        arguments: '{}',
      });
      state = apply(state, {
        type: 'tool_result',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'ls',
        is_error: false,
        summary: 'ok',
      });
      expect(
        state.activity ? isActivityPanelExpanded(state.activity) : null,
      ).toBe(false);

      const finishedFrame: ServerFrame =
        finishReason === 'error'
          ? {
              type: 'turn_finished',
              turn_id: 't1',
              finish_reason: finishReason,
              error: { code: 'model_error', message: 'Boom' },
            }
          : {
              type: 'turn_finished',
              turn_id: 't1',
              finish_reason: finishReason,
            };
      state = apply(state, finishedFrame);

      expect(state.activeTurnId).toBeNull();
      expect(state.activity?.finished).toBe(true);
      expect(state.activity?.finishReason).toBe(finishReason);
      expect(
        state.activity ? isActivityPanelExpanded(state.activity) : null,
      ).toBe(false);
      expect(state.activity?.items).toHaveLength(2);
      expect(state.activity?.items[0]).toMatchObject({
        kind: 'thinking',
        status: 'ended',
      });
      expect(state.activity?.items[1]).toMatchObject({
        kind: 'tool',
        status: 'completed',
      });

      const idleStatus = apply(state, {
        type: 'status',
        session_id: 's1',
        status: 'idle',
      });
      expect(idleStatus.activity?.items).toHaveLength(2);
      expect(idleStatus.activity?.finished).toBe(true);

      const nextTurn = apply(state, {
        type: 'user_message',
        turn_id: 't2',
        message: makeMessage('u2', 'user', 'Next turn'),
      });
      expect(nextTurn.activity).toBeNull();
      expect(nextTurn.activeTurnId).toBe('t2');
      expect(nextTurn.finishedTurnIds).toContain('t1');
    }
  });

  test('Should clear transient activity on reconnect/ready/fatal boundaries', () => {
    const base = activeTurnState();
    const withActivity = apply(base, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Live',
    });

    const reconnecting = chatReducer(withActivity, {
      type: 'connection_changed',
      connection: 'reconnecting',
    });
    expect(reconnecting.activity).toBeNull();
    expect(reconnecting.messages).toEqual(withActivity.messages);

    const ready = apply(withActivity, {
      type: 'ready',
      session: makeSession({ status: 'generating' }),
    });
    expect(ready.activity).toBeNull();
    expect(ready.activeTurnId).toBeNull();
    expect(ready.messages).toEqual(withActivity.messages);

    const fatal = chatReducer(withActivity, {
      type: 'fatal_error',
      message: 'gone',
    });
    expect(fatal.activity).toBeNull();
  });

  test('Should respect manual panel and item overrides through auto events until next turn', () => {
    const base = activeTurnState();
    let state = apply(base, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Planning',
    });

    // Manual collapse while streaming sticks through later deltas.
    state = chatReducer(state, {
      type: 'toggle_activity_item',
      itemId: 'thinking:1',
    });
    expect(
      state.activity?.items[0]
        ? isActivityItemExpanded(state.activity.items[0])
        : null,
    ).toBe(false);
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: ' more',
    });
    expect(state.activity?.items[0]).toMatchObject({
      text: 'Planning more',
      status: 'streaming',
    });
    expect(
      state.activity?.items[0]
        ? isActivityItemExpanded(state.activity.items[0])
        : null,
    ).toBe(false);

    // Manual expand sticks through thinking_end auto-collapse.
    state = chatReducer(state, {
      type: 'toggle_activity_item',
      itemId: 'thinking:1',
    });
    expect(
      state.activity?.items[0]
        ? isActivityItemExpanded(state.activity.items[0])
        : null,
    ).toBe(true);
    state = apply(state, {
      type: 'thinking_end',
      turn_id: 't1',
      step: 1,
    });
    expect(state.activity?.items[0]).toMatchObject({ status: 'ended' });
    expect(
      state.activity?.items[0]
        ? isActivityItemExpanded(state.activity.items[0])
        : null,
    ).toBe(true);

    // Manual collapse of a running tool sticks through the result.
    state = apply(state, {
      type: 'tool_call',
      turn_id: 't1',
      step: 1,
      call_id: 'c1',
      name: 'edit',
      arguments: '{}',
    });
    expect(
      state.activity?.items[1]
        ? isActivityItemExpanded(state.activity.items[1])
        : null,
    ).toBe(true);
    state = chatReducer(state, {
      type: 'toggle_activity_item',
      itemId: 'tool:c1',
    });
    expect(
      state.activity?.items[1]
        ? isActivityItemExpanded(state.activity.items[1])
        : null,
    ).toBe(false);
    state = apply(state, {
      type: 'tool_result',
      turn_id: 't1',
      step: 1,
      call_id: 'c1',
      name: 'edit',
      is_error: false,
      summary: 'done',
    });
    expect(state.activity?.items[1]).toMatchObject({ status: 'completed' });
    expect(
      state.activity?.items[1]
        ? isActivityItemExpanded(state.activity.items[1])
        : null,
    ).toBe(false);
    state = chatReducer(state, {
      type: 'toggle_activity_item',
      itemId: 'tool:c1',
    });
    expect(
      state.activity?.items[1]
        ? isActivityItemExpanded(state.activity.items[1])
        : null,
    ).toBe(true);

    // Manual panel expand during streaming stays expanded through live
    // events and turn_finished.
    state = chatReducer(state, { type: 'toggle_activity_panel' });
    expect(
      state.activity ? isActivityPanelExpanded(state.activity) : null,
    ).toBe(true);
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 2,
      text: 'More',
    });
    expect(
      state.activity ? isActivityPanelExpanded(state.activity) : null,
    ).toBe(true);
    state = apply(state, {
      type: 'tool_call',
      turn_id: 't1',
      step: 2,
      call_id: 'c2',
      name: 'ls',
      arguments: '{}',
    });
    expect(
      state.activity ? isActivityPanelExpanded(state.activity) : null,
    ).toBe(true);
    state = apply(state, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    expect(state.activity?.finished).toBe(true);
    expect(
      state.activity ? isActivityPanelExpanded(state.activity) : null,
    ).toBe(true);

    // Manual panel collapse after finish stays collapsed.
    state = chatReducer(state, { type: 'toggle_activity_panel' });
    expect(
      state.activity ? isActivityPanelExpanded(state.activity) : null,
    ).toBe(false);

    // New turn resets overrides and activity.
    const nextTurn = apply(state, {
      type: 'user_message',
      turn_id: 't2',
      message: makeMessage('u2', 'user', 'Next'),
    });
    expect(nextTurn.activity).toBeNull();
    const fresh = apply(nextTurn, {
      type: 'thinking_delta',
      turn_id: 't2',
      step: 1,
      text: 'Fresh',
    });
    expect(
      fresh.activity ? isActivityPanelExpanded(fresh.activity) : null,
    ).toBe(false);
    const freshItem = fresh.activity?.items[0];
    expect(freshItem?.manualExpanded).toBeNull();
    expect(freshItem ? isActivityItemExpanded(freshItem) : null).toBe(true);
  });

  test('Should ignore activity toggles when no matching activity or item exists', () => {
    const base = activeTurnState();
    expect(chatReducer(base, { type: 'toggle_activity_panel' })).toBe(base);
    expect(
      chatReducer(base, { type: 'toggle_activity_item', itemId: 'thinking:1' }),
    ).toBe(base);

    const withActivity = apply(base, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'x',
    });
    expect(
      chatReducer(withActivity, {
        type: 'toggle_activity_item',
        itemId: 'missing',
      }),
    ).toBe(withActivity);
  });

  test('Should preserve same-turn activity on a duplicate user_message echo', () => {
    const base = activeTurnState();
    const withActivity = apply(base, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Keep',
    });
    const duplicate = apply(withActivity, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage('u1', 'user', 'Build a site'),
    });
    expect(duplicate.activity).toBe(withActivity.activity);
    expect(duplicate.messages).toHaveLength(1);
  });

  test('Should track delete_progress snapshots and update session status', () => {
    const base = activeTurnState();
    const started = apply(base, {
      type: 'delete_progress',
      session_id: 's1',
      status: 'deleting',
      steps: [
        {
          id: 'take_site_offline',
          label: 'Take website offline',
          status: 'active',
        },
        { id: 'clean_files', label: 'Clean session files', status: 'pending' },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'pending',
        },
      ],
      current_step: 'take_site_offline',
    });
    expect(started.session?.status).toBe('deleting');
    expect(started.session?.last_error).toBeNull();
    expect(started.activeTurnId).toBeNull();
    expect(started.streamingByTurn).toEqual({});
    expect(started.deletion).toEqual({
      status: 'deleting',
      steps: [
        {
          id: 'take_site_offline',
          label: 'Take website offline',
          status: 'active',
        },
        { id: 'clean_files', label: 'Clean session files', status: 'pending' },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'pending',
        },
      ],
      current_step: 'take_site_offline',
    });

    const otherSession = apply(started, {
      type: 'delete_progress',
      session_id: 'other',
      status: 'delete_ready',
      steps: doneDeleteStepsFixture(),
      current_step: null,
    });
    expect(otherSession).toBe(started);

    const ready = apply(started, {
      type: 'delete_progress',
      session_id: 's1',
      status: 'delete_ready',
      steps: doneDeleteStepsFixture(),
      current_step: null,
    });
    expect(ready.session?.status).toBe('delete_ready');
    expect(ready.deletion?.status).toBe('delete_ready');
    expect(ready.deletion?.current_step).toBeNull();

    const failed = apply(started, {
      type: 'delete_progress',
      session_id: 's1',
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
          error: 'Permission denied',
        },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'pending',
        },
      ],
      current_step: 'clean_files',
      error: { step: 'clean_files', message: 'Workspace cleanup failed' },
    });
    expect(failed.session?.status).toBe('delete_failed');
    expect(failed.session?.last_error).toBe('Workspace cleanup failed');
    expect(failed.deletion?.error).toEqual({
      step: 'clean_files',
      message: 'Workspace cleanup failed',
    });
  });

  test('Should derive failure messages from snapshot errors or session last_error', () => {
    const failedSession = makeSession({
      status: 'delete_failed',
      last_error: 'Session last error',
    });
    expect(deleteFailureMessage(failedSession, null)).toBe(
      'Session last error',
    );
    expect(deleteFailureMessage(makeSession(), null)).toBeNull();

    const stepOnly: DeleteProgress = {
      status: 'delete_failed',
      steps: [
        {
          id: 'take_site_offline',
          label: 'Take website offline',
          status: 'error',
          error: 'Step error detail',
        },
        { id: 'clean_files', label: 'Clean session files', status: 'pending' },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'pending',
        },
      ],
      current_step: 'take_site_offline',
    };
    expect(deleteFailureMessage(failedSession, stepOnly)).toBe(
      'Step error detail',
    );

    const topLevel: DeleteProgress = {
      ...stepOnly,
      error: { step: 'take_site_offline', message: 'Top level detail' },
    };
    expect(deleteFailureMessage(failedSession, topLevel)).toBe(
      'Top level detail',
    );
    expect(
      deleteFailureMessage(failedSession, { ...topLevel, error: undefined }),
    ).toBe('Step error detail');
  });

  test('Should fall back deterministically from session status without a snapshot', () => {
    const deleting = deriveDeleteView(
      makeSession({ status: 'deleting' }),
      null,
    );
    expect(deleting.status).toBe('deleting');
    expect(deleting.fromSnapshot).toBe(false);
    expect(deleting.currentStep).toBeNull();
    expect(deleting.steps.map((step) => step.status)).toEqual([
      'pending',
      'pending',
      'pending',
    ]);
    expect(deleting.steps.map((step) => step.label)).toEqual([
      'Take website offline',
      'Clean session files',
      'Remove publication config',
    ]);

    const ready = deriveDeleteView(
      makeSession({ status: 'delete_ready' }),
      null,
    );
    expect(ready.status).toBe('delete_ready');
    expect(ready.fromSnapshot).toBe(false);
    expect(ready.currentStep).toBeNull();
    expect(ready.steps.every((step) => step.status === 'done')).toBe(true);

    const failedSession = makeSession({
      status: 'delete_failed',
      last_error: 'Disk full',
    });
    const failed = deriveDeleteView(failedSession, null);
    expect(failed.status).toBe('delete_failed');
    expect(failed.fromSnapshot).toBe(false);
    expect(failed.failureMessage).toBe('Disk full');
    expect(failed.steps.every((step) => step.status === 'pending')).toBe(true);
    expect(failed.currentStep).toBeNull();

    const failedWithoutError = deriveDeleteView(
      makeSession({ status: 'delete_failed', last_error: null }),
      null,
    );
    expect(failedWithoutError.failureMessage).toBeNull();

    const snapshot: DeleteProgress = {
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
          error: 'Busy',
        },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'pending',
        },
      ],
      current_step: 'clean_files',
      error: { step: 'clean_files', message: 'Busy' },
    };
    const withSnapshot = deriveDeleteView(failedSession, snapshot);
    expect(withSnapshot.fromSnapshot).toBe(true);
    expect(withSnapshot.steps[1]?.status).toBe('error');
    expect(withSnapshot.steps[1]?.error).toBe('Busy');
    expect(withSnapshot.failureMessage).toBe('Busy');
    expect(withSnapshot.currentStep).toBe('clean_files');

    const deletingSnapshot: DeleteProgress = {
      status: 'deleting',
      steps: [
        {
          id: 'take_site_offline',
          label: 'Take website offline',
          status: 'done',
        },
        { id: 'clean_files', label: 'Clean session files', status: 'active' },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'pending',
        },
      ],
      current_step: 'clean_files',
    };
    const live = deriveDeleteView(
      makeSession({ status: 'deleting' }),
      deletingSnapshot,
    );
    expect(live.fromSnapshot).toBe(true);
    expect(live.currentStep).toBe('clean_files');
    expect(live.steps[1]?.status).toBe('active');

    // A stale snapshot from another status is ignored in favor of fallback.
    const readyWithStaleSnapshot = deriveDeleteView(
      makeSession({ status: 'delete_ready' }),
      deletingSnapshot,
    );
    expect(readyWithStaleSnapshot.fromSnapshot).toBe(false);
    expect(
      readyWithStaleSnapshot.steps.every((step) => step.status === 'done'),
    ).toBe(true);

    const idleView = deriveDeleteView(makeSession(), null);
    expect(idleView.status).toBeNull();
    expect(idleView.steps.every((step) => step.status === 'pending')).toBe(
      true,
    );
    expect(DEFAULT_DELETE_FAILURE_MESSAGE).toMatch(/retry/i);
  });

  test('Should clear a prior deletion attempt snapshot on retry and stale session statuses', () => {
    const failedSnapshot: DeleteProgress = {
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
          error: 'Busy',
        },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'pending',
        },
      ],
      current_step: 'clean_files',
      error: { step: 'clean_files', message: 'Busy' },
    };
    const failedState = apply(
      readyState(makeSession({ status: 'delete_failed', last_error: 'Busy' })),
      {
        type: 'delete_progress',
        session_id: 's1',
        ...failedSnapshot,
      },
    );
    expect(failedState.deletion).toEqual(failedSnapshot);

    const clearedExplicitly = chatReducer(failedState, {
      type: 'clear_deletion',
    });
    expect(clearedExplicitly.deletion).toBeNull();
    expect(clearedExplicitly.session?.status).toBe('delete_failed');
    expect(chatReducer(clearedExplicitly, { type: 'clear_deletion' })).toBe(
      clearedExplicitly,
    );

    const retrySnapshot: DeleteProgress = {
      status: 'deleting',
      steps: [
        {
          id: 'take_site_offline',
          label: 'Take website offline',
          status: 'active',
        },
        { id: 'clean_files', label: 'Clean session files', status: 'pending' },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'pending',
        },
      ],
      current_step: 'take_site_offline',
    };
    const retried = apply(failedState, {
      type: 'status',
      session_id: 's1',
      status: 'deleting',
    });
    expect(retried.deletion).toBeNull();
    expect(retried.session?.status).toBe('deleting');
    const retriedSessionFrame = apply(failedState, {
      type: 'session',
      session: makeSession({
        status: 'deleting',
        updated_at: '2026-12-18T12:05:00Z',
      }),
    });
    expect(retriedSessionFrame.deletion).toBeNull();

    const progressFirst = apply(failedState, {
      type: 'delete_progress',
      session_id: 's1',
      ...retrySnapshot,
    });
    expect(progressFirst.deletion).toEqual(retrySnapshot);
    const sessionAfterProgress = apply(progressFirst, {
      type: 'session',
      session: makeSession({
        status: 'deleting',
        updated_at: '2026-12-18T12:05:00Z',
      }),
    });
    expect(sessionAfterProgress.deletion).toEqual(retrySnapshot);
  });

  test('Should clear transient deletion snapshots on ready and reconnecting boundaries', () => {
    const snapshot: DeleteProgress = {
      status: 'deleting',
      steps: [
        {
          id: 'take_site_offline',
          label: 'Take website offline',
          status: 'done',
        },
        { id: 'clean_files', label: 'Clean session files', status: 'active' },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'pending',
        },
      ],
      current_step: 'clean_files',
    };
    const live = apply(readyState(makeSession({ status: 'deleting' })), {
      type: 'delete_progress',
      session_id: 's1',
      ...snapshot,
    });
    expect(live.deletion).toEqual(snapshot);

    const reconnecting = chatReducer(live, {
      type: 'connection_changed',
      connection: 'reconnecting',
    });
    expect(reconnecting.deletion).toBeNull();

    const reconnected = apply(live, {
      type: 'ready',
      session: makeSession({ status: 'deleting' }),
    });
    expect(reconnected.deletion).toBeNull();
    expect(reconnected.session?.status).toBe('deleting');

    const readyWithSnapshot = apply(
      apply(readyState(makeSession({ status: 'delete_ready' })), {
        type: 'delete_progress',
        session_id: 's1',
        ...snapshot,
      }),
      {
        type: 'ready',
        session: makeSession({ status: 'delete_ready' }),
      },
    );
    expect(readyWithSnapshot.deletion).toBeNull();
    const view = deriveDeleteView(
      readyWithSnapshot.session,
      readyWithSnapshot.deletion,
    );
    expect(view.status).toBe('delete_ready');
    expect(view.steps.every((step) => step.status === 'done')).toBe(true);
  });

  test('Should remove session, messages, activity and deletion state on session_deleted', () => {
    const base = readyState(makeSession({ status: 'deleting' }));
    const withMessages = chatReducer(base, {
      type: 'messages_refreshed',
      messages: [makeMessage('u1'), makeMessage('a1', 'assistant')],
    });
    const withActivityAndDeletion = apply(
      apply(withMessages, {
        type: 'delete_progress',
        session_id: 's1',
        status: 'deleting',
        steps: [
          {
            id: 'take_site_offline',
            label: 'Take website offline',
            status: 'active',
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
      }),
      {
        type: 'assistant_delta',
        turn_id: 't1',
        text: 'partial',
      },
    );
    expect(withActivityAndDeletion.messages).toHaveLength(2);
    expect(withActivityAndDeletion.deletion).not.toBeNull();

    const mismatch = apply(withActivityAndDeletion, {
      type: 'session_deleted',
      session_id: 'other',
    });
    expect(mismatch).toBe(withActivityAndDeletion);

    const deleted = apply(withActivityAndDeletion, {
      type: 'session_deleted',
      session_id: 's1',
    });
    expect(deleted.session).toBeNull();
    expect(deleted.messages).toEqual([]);
    expect(deleted.activity).toBeNull();
    expect(deleted.finishedTurnIds).toEqual([]);
    expect(deleted.streamingByTurn).toEqual({});
    expect(deleted.activeTurnId).toBeNull();
    expect(deleted.deletion).toBeNull();
    expect(deleted.sessionDeleted).toBe(true);
    expect(deleted.connection).toBe('disconnected');
    expect(deleted.pendingSend).toBe(false);
    expect(deleted.cancelRequested).toBe(false);

    expect(
      apply(deleted, {
        type: 'ready',
        session: makeSession({ status: 'delete_ready' }),
      }),
    ).toBe(deleted);
    expect(
      apply(deleted, {
        type: 'status',
        session_id: 's1',
        status: 'idle',
      }),
    ).toBe(deleted);
    expect(
      chatReducer(deleted, {
        type: 'messages_refreshed',
        messages: [makeMessage('later')],
      }),
    ).toBe(deleted);
  });

  test('Should ignore inconsistent delete_progress frames and fall back to status-derived steps', () => {
    const base = readyState(makeSession({ status: 'delete_ready' }));
    const inconsistentFrame: ServerFrame = {
      type: 'delete_progress',
      session_id: 's1',
      status: 'delete_ready',
      steps: [
        {
          id: 'take_site_offline',
          label: 'Take website offline',
          status: 'pending',
        },
        { id: 'clean_files', label: 'Clean session files', status: 'pending' },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'pending',
        },
      ],
      current_step: 'take_site_offline',
    };
    expect(apply(base, inconsistentFrame)).toBe(base);

    const inconsistentSnapshot: DeleteProgress = {
      status: 'delete_ready',
      steps: inconsistentFrame.steps,
      current_step: 'take_site_offline',
    };
    const view = deriveDeleteView(
      makeSession({ status: 'delete_ready' }),
      inconsistentSnapshot,
    );
    expect(view.fromSnapshot).toBe(false);
    expect(view.status).toBe('delete_ready');
    expect(view.steps.every((step) => step.status === 'done')).toBe(true);

    const deletingView = deriveDeleteView(makeSession({ status: 'deleting' }), {
      status: 'delete_ready',
      steps: doneDeleteStepsFixture(),
      current_step: null,
    });
    expect(deletingView.fromSnapshot).toBe(false);
    expect(deletingView.steps.every((step) => step.status === 'pending')).toBe(
      true,
    );

    const failedView = deriveDeleteView(
      makeSession({ status: 'delete_failed', last_error: 'Session failure' }),
      inconsistentSnapshot,
    );
    expect(failedView.fromSnapshot).toBe(false);
    expect(failedView.steps.every((step) => step.status === 'pending')).toBe(
      true,
    );
    expect(failedView.failureMessage).toBe('Session failure');
  });

  test('Should track per-turn progress keyed by turn_id, keep finished cards and avoid progress in messages', () => {
    const session = makeSession({ status: 'generating' });
    let state = activeTurnState(session);
    const startedAt = Date.parse('2026-12-18T12:01:00Z');
    expect(state.messages).toHaveLength(1);
    expect(state.messages[0]).toMatchObject({ role: 'user' });

    let cards = progressCardsForState(state);
    expect(cards).toHaveLength(1);
    expect(cards[0]).toMatchObject({
      key: 'turn:t1',
      turnId: 't1',
      progress: null,
      placeholder: 'generating',
      startedAt,
      userMessageId: 'u1',
    });

    state = apply(
      state,
      makeProgress({
        seq: 1,
        progress: {
          stage: 'analyzing',
          title: 'Analyzing your request',
          plan: [{ id: 'plan', label: 'Plan the work', status: 'in_progress' }],
        },
      }),
    );
    cards = progressCardsForState(state);
    expect(cards).toHaveLength(1);
    expect(cards[0]?.key).toBe('turn:t1');
    expect(cards[0]?.placeholder).toBeNull();
    expect(cards[0]?.progress?.title).toBe('Analyzing your request');
    expect(state.messages).toHaveLength(1);

    state = apply(
      state,
      makeProgress({
        seq: 2,
        progress: {
          stage: 'building',
          title: 'Building your site',
          detail: 'Writing pages',
          plan: [
            { id: 'plan', label: 'Plan the work', status: 'done' },
            { id: 'build', label: 'Build the site', status: 'in_progress' },
            { id: 'check', label: 'Check the site', status: 'pending' },
          ],
          source: 'model',
        },
      }),
    );
    expect(state.progressByTurn.t1?.progress).toMatchObject({
      stage: 'building',
      title: 'Building your site',
      detail: 'Writing pages',
      source: 'model',
      status: 'running',
    });
    expect(state.progressByTurn.t1?.lastSeq).toBe(2);

    state = apply(
      state,
      makeProgress({
        seq: 3,
        progress: {
          stage: 'building',
          title: 'Building your site',
          detail: 'Writing pages',
          plan: [
            { id: 'plan', label: 'Plan the work', status: 'done' },
            { id: 'build', label: 'Build the site', status: 'in_progress' },
            { id: 'check', label: 'Check the site', status: 'pending' },
          ],
          source: 'model',
          status: 'done',
          updated_at: '2026-12-18T12:02:00Z',
        },
      }),
    );
    expect(state.progressByTurn.t1?.progress?.status).toBe('done');
    state = apply(state, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    state = apply(state, {
      type: 'assistant_message',
      turn_id: 't1',
      message: makeMessage('a1', 'assistant', 'Here is the site.'),
    });
    state = apply(state, {
      type: 'status',
      session_id: 's1',
      status: 'idle',
    });
    cards = progressCardsForState(state);
    expect(cards).toHaveLength(1);
    expect(cards[0]?.progress?.status).toBe('done');
    expect(cards[0]?.userMessageId).toBe('u1');

    // A new turn adds a second card and keeps the finished card attached.
    state = apply(state, {
      type: 'user_message',
      turn_id: 't2',
      message: makeMessage(
        'u2',
        'user',
        'Next request',
        '2026-12-18T12:03:00Z',
      ),
    });
    state = apply(state, {
      type: 'status',
      session_id: 's1',
      status: 'generating',
    });
    cards = progressCardsForState(state);
    expect(cards).toHaveLength(2);
    expect(cards[0]).toMatchObject({
      turnId: 't1',
      userMessageId: 'u1',
    });
    expect(cards[0]?.progress?.status).toBe('done');
    expect(cards[1]).toMatchObject({
      key: 'turn:t2',
      turnId: 't2',
      placeholder: 'generating',
      startedAt: Date.parse('2026-12-18T12:03:00Z'),
      userMessageId: 'u2',
    });

    // A queued session shows the queued placeholder until progress arrives.
    let queuedState = activeTurnState(makeSession({ status: 'queued' }));
    expect(progressCardsForState(queuedState)).toEqual([
      expect.objectContaining({
        turnId: 't1',
        progress: null,
        placeholder: 'queued',
      }),
    ]);
    queuedState = apply(
      queuedState,
      makeProgress({
        seq: 1,
        progress: {
          stage: 'analyzing',
          title: 'Started after queue',
          status: 'done',
        },
      }),
    );
    expect(progressCardsForState(queuedState)[0]?.progress?.title).toBe(
      'Started after queue',
    );

    // Progress frames never enter the persisted messages list.
    expect(state.messages.map((message) => message.id)).toEqual([
      'u1',
      'a1',
      'u2',
    ]);
  });

  test('Should apply initial derived, model and final progress frames before turn_finished while preserving the latest plan', () => {
    const outcomes = [
      { finishReason: 'completed' as const, progressStatus: 'done' as const },
      {
        finishReason: 'cancelled' as const,
        progressStatus: 'cancelled' as const,
      },
      { finishReason: 'error' as const, progressStatus: 'error' as const },
    ];
    for (const outcome of outcomes) {
      let state = activeTurnState();
      state = apply(
        state,
        makeProgress({
          seq: 1,
          progress: {
            stage: 'analyzing',
            title: 'Working on it',
            plan: [{ id: 'a', label: 'Understand', status: 'in_progress' }],
          },
        }),
      );
      state = apply(
        state,
        makeProgress({
          seq: 2,
          progress: {
            source: 'model',
            stage: 'planning',
            title: 'Planning',
            detail: 'Making a plan',
            plan: [
              { id: 'a', label: 'Understand', status: 'done' },
              { id: 'b', label: 'Build', status: 'in_progress' },
            ],
          },
        }),
      );
      expect(state.progressByTurn.t1?.progress?.source).toBe('model');
      expect(state.progressByTurn.t1?.progress?.stage).toBe('planning');

      state = apply(
        state,
        makeProgress({
          seq: 3,
          progress: {
            source: 'model',
            stage: 'planning',
            title: 'Planning',
            detail: 'Making a plan',
            status: outcome.progressStatus,
            plan: [
              { id: 'a', label: 'Understand', status: 'done' },
              { id: 'b', label: 'Build', status: 'in_progress' },
            ],
          },
        }),
      );
      const beforeFinish = state;
      state = apply(
        state,
        outcome.finishReason === 'error'
          ? {
              type: 'turn_finished',
              turn_id: 't1',
              finish_reason: 'error',
              error: { code: 'model_error', message: 'Boom' },
            }
          : {
              type: 'turn_finished',
              turn_id: 't1',
              finish_reason: outcome.finishReason,
            },
      );
      expect(state.progressByTurn.t1).toMatchObject({
        closed: true,
        finishReason: outcome.finishReason,
        lastSeq: 3,
      });
      expect(state.progressByTurn.t1?.progress).toEqual(
        beforeFinish.progressByTurn.t1?.progress,
      );
      expect(state.progressByTurn.t1?.progress?.plan).toEqual([
        { id: 'a', label: 'Understand', status: 'done' },
        { id: 'b', label: 'Build', status: 'in_progress' },
      ]);

      // Post-finish progress is ignored.
      const late = apply(
        state,
        makeProgress({
          seq: 4,
          progress: { title: 'Late update', status: 'running' },
        }),
      );
      expect(late).toBe(state);
    }
  });

  test('Should fall back to a terminal card state from finish_reason when no final progress frame arrived without rewriting plan statuses', () => {
    const outcomes = [
      { finishReason: 'completed' as const, expected: 'done' as const },
      { finishReason: 'cancelled' as const, expected: 'cancelled' as const },
      { finishReason: 'error' as const, expected: 'error' as const },
    ];
    for (const outcome of outcomes) {
      let state = activeTurnState();
      state = apply(
        state,
        makeProgress({
          seq: 1,
          progress: {
            stage: 'building',
            title: 'Building the pages',
            detail: 'Halfway there',
            source: 'model',
            plan: [
              { id: 'a', label: 'Read', status: 'done' },
              { id: 'b', label: 'Build', status: 'in_progress' },
              { id: 'c', label: 'Check', status: 'pending' },
            ],
          },
        }),
      );
      state = apply(
        state,
        outcome.finishReason === 'error'
          ? {
              type: 'turn_finished',
              turn_id: 't1',
              finish_reason: 'error',
              error: { code: 'model_error', message: 'Boom' },
            }
          : {
              type: 'turn_finished',
              turn_id: 't1',
              finish_reason: outcome.finishReason,
            },
      );
      expect(state.progressByTurn.t1?.closed).toBe(true);
      expect(state.progressByTurn.t1?.progress).toMatchObject({
        stage: 'building',
        title: 'Building the pages',
        detail: 'Halfway there',
        source: 'model',
        status: outcome.expected,
      });
      expect(state.progressByTurn.t1?.progress?.plan).toEqual([
        { id: 'a', label: 'Read', status: 'done' },
        { id: 'b', label: 'Build', status: 'in_progress' },
        { id: 'c', label: 'Check', status: 'pending' },
      ]);
      expect(progressCardsForState(state)[0]?.progress?.status).toBe(
        outcome.expected,
      );
    }
  });

  test('Should ignore stale, duplicate, unknown-turn, closed-turn and wrong-session progress frames', () => {
    let state = activeTurnState();
    state = apply(state, makeProgress({ seq: 2, progress: { title: 'Two' } }));
    expect(state.progressByTurn.t1?.lastSeq).toBe(2);

    expect(
      apply(state, makeProgress({ seq: 2, progress: { title: 'Dup' } })),
    ).toBe(state);
    expect(
      apply(state, makeProgress({ seq: 1, progress: { title: 'Old' } })),
    ).toBe(state);
    expect(
      apply(
        state,
        makeProgress({
          turn_id: 'unknown',
          seq: 9,
          progress: { title: 'Nope' },
        }),
      ),
    ).toBe(state);
    expect(
      apply(
        state,
        makeProgress({
          session_id: 'other',
          seq: 9,
          progress: { title: 'Nope' },
        }),
      ),
    ).toBe(state);

    const accepted = apply(
      state,
      makeProgress({ seq: 3, progress: { title: 'Three' } }),
    );
    expect(accepted.progressByTurn.t1?.progress?.title).toBe('Three');

    const finished = apply(accepted, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    expect(
      apply(finished, makeProgress({ seq: 4, progress: { title: 'After' } })),
    ).toBe(finished);
  });

  test('Should replay the reconnect snapshot authoritatively, enforce monotonic seq afterwards and keep the timer start', () => {
    let state = activeTurnState(makeSession({ status: 'generating' }));
    const startedAt = Date.parse('2026-12-18T12:01:00Z');
    state = apply(
      state,
      makeProgress({
        seq: 5,
        progress: {
          stage: 'building',
          title: 'Local before reconnect',
          source: 'model',
          plan: [{ id: 'a', label: 'Build', status: 'in_progress' }],
        },
      }),
    );
    expect(state.progressByTurn.t1?.startedAt).toBe(startedAt);

    state = chatReducer(state, {
      type: 'connection_changed',
      connection: 'reconnecting',
    });
    expect(progressCardsForState(state)[0]?.progress?.title).toBe(
      'Local before reconnect',
    );
    state = apply(state, {
      type: 'ready',
      session: makeSession({ status: 'generating' }),
    });
    expect(state.activity).toBeNull();
    expect(state.activeTurnId).toBeNull();
    expect(state.progressReplayPending).toBe(true);
    expect(progressCardsForState(state)[0]?.startedAt).toBe(startedAt);

    // The snapshot has a lower seq than the stale local state; replay still
    // replaces it authoritatively and does not reset the elapsed timer.
    state = apply(
      state,
      makeProgress({
        seq: 4,
        progress: {
          stage: 'checking',
          title: 'Server snapshot',
          detail: 'Checking the result',
          source: 'derived',
          plan: [{ id: 'b', label: 'Check', status: 'in_progress' }],
          updated_at: '2026-12-18T12:09:00Z',
        },
      }),
    );
    expect(state.progressReplayPending).toBe(false);
    expect(state.activeTurnId).toBe('t1');
    expect(state.progressByTurn.t1).toMatchObject({
      lastSeq: 4,
      startedAt,
    });
    expect(state.progressByTurn.t1?.progress).toMatchObject({
      stage: 'checking',
      title: 'Server snapshot',
      detail: 'Checking the result',
      source: 'derived',
    });
    expect(progressCardsForState(state)[0]?.startedAt).toBe(startedAt);

    // Duplicate/stale live frames after replay are ignored; higher seq applies.
    expect(
      apply(state, makeProgress({ seq: 4, progress: { title: 'Dup' } })),
    ).toBe(state);
    expect(
      apply(state, makeProgress({ seq: 3, progress: { title: 'Old' } })),
    ).toBe(state);
    const next = apply(
      state,
      makeProgress({
        seq: 5,
        progress: { stage: 'wrapping_up', title: 'Almost done' },
      }),
    );
    expect(next.progressByTurn.t1?.progress?.title).toBe('Almost done');
  });

  test('Should start a replayed timer from the persisted user message created_at, not progress updated_at', () => {
    const userMessage = makeMessage(
      'u1',
      'user',
      'Build a dashboard',
      '2026-12-18T12:01:00Z',
    );
    let state = readyState(makeSession({ status: 'generating' }), {
      messages: [userMessage],
    });
    // readyState applied ready as generating, so snapshot replay is pending.
    expect(state.progressReplayPending).toBe(true);
    let cards = progressCardsForState(state);
    expect(cards).toHaveLength(1);
    expect(cards[0]).toMatchObject({
      key: 'placeholder:active',
      progress: null,
      placeholder: 'generating',
      startedAt: Date.parse('2026-12-18T12:01:00Z'),
      userMessageId: 'u1',
    });

    state = apply(
      state,
      makeProgress({
        turn_id: 't7',
        seq: 2,
        progress: {
          title: 'Server snapshot',
          updated_at: '2026-12-18T12:05:00Z',
        },
      }),
    );
    expect(state.progressByTurn.t7?.startedAt).toBe(
      Date.parse('2026-12-18T12:01:00Z'),
    );
    expect(state.progressByTurn.t7?.startedAt).not.toBe(
      Date.parse('2026-12-18T12:05:00Z'),
    );
    expect(state.progressByTurn.t7?.userMessageId).toBe('u1');
    cards = progressCardsForState(state);
    expect(cards).toHaveLength(1);
    expect(cards[0]?.progress?.title).toBe('Server snapshot');
    expect(cards[0]?.startedAt).toBe(Date.parse('2026-12-18T12:01:00Z'));
  });

  test('Should clear stale active progress/placeholders on ready idle/failed while keeping finished cards and resetting activity', () => {
    // Turn 1 finishes with a live card.
    let state = activeTurnState(makeSession({ status: 'generating' }));
    state = apply(
      state,
      makeProgress({
        seq: 1,
        progress: { title: 'First turn', status: 'done' },
      }),
    );
    state = apply(state, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Live activity',
    });
    // Turn 2 is still running with a stale progress card.
    state = apply(state, {
      type: 'user_message',
      turn_id: 't2',
      message: makeMessage('u2', 'user', 'Second', '2026-12-18T12:03:00Z'),
    });
    state = apply(state, {
      type: 'status',
      session_id: 's1',
      status: 'generating',
    });
    state = apply(
      state,
      makeProgress({
        turn_id: 't2',
        seq: 1,
        progress: { title: 'Second turn running' },
      }),
    );
    expect(progressCardsForState(state)).toHaveLength(2);

    const readyIdle = apply(state, {
      type: 'ready',
      session: makeSession({ status: 'idle' }),
    });
    expect(readyIdle.activity).toBeNull();
    expect(readyIdle.progressReplayPending).toBe(false);
    expect(readyIdle.progressByTurn.t2).toBeUndefined();
    expect(readyIdle.progressByTurn.t1?.progress?.title).toBe('First turn');
    const idleCards = progressCardsForState(readyIdle);
    expect(idleCards).toHaveLength(1);
    expect(idleCards[0]?.turnId).toBe('t1');
    expect(idleCards[0]?.progress?.status).toBe('done');

    // A stale placeholder for an active turn is cleared on ready failed too.
    let placeholderState = activeTurnState(
      makeSession({ status: 'generating' }),
    );
    expect(progressCardsForState(placeholderState)).toHaveLength(1);
    placeholderState = apply(placeholderState, {
      type: 'ready',
      session: makeSession({ status: 'failed', last_error: 'Boom' }),
    });
    expect(placeholderState.progressByTurn.t1).toBeUndefined();
    expect(progressCardsForState(placeholderState)).toHaveLength(0);

    // Ready active keeps finished cards and synthesizes a placeholder until
    // the active-turn snapshot arrives.
    let finishedOnly = activeTurnState(makeSession({ status: 'generating' }));
    finishedOnly = apply(
      finishedOnly,
      makeProgress({
        seq: 1,
        progress: { title: 'Finished card', status: 'done' },
      }),
    );
    finishedOnly = apply(finishedOnly, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    finishedOnly = apply(finishedOnly, {
      type: 'ready',
      session: makeSession({ status: 'generating' }),
    });
    expect(finishedOnly.progressReplayPending).toBe(true);
    let cards = progressCardsForState(finishedOnly);
    expect(cards).toHaveLength(2);
    expect(cards[0]?.turnId).toBe('t1');
    expect(cards[1]).toMatchObject({
      key: 'placeholder:active',
      progress: null,
      placeholder: 'generating',
    });

    finishedOnly = apply(
      finishedOnly,
      makeProgress({
        turn_id: 't2',
        seq: 1,
        progress: { title: 'Resumed turn' },
      }),
    );
    cards = progressCardsForState(finishedOnly);
    expect(cards).toHaveLength(2);
    expect(cards[0]?.turnId).toBe('t1');
    expect(cards[1]?.turnId).toBe('t2');
    expect(cards[1]?.progress?.title).toBe('Resumed turn');
  });

  test('Should keep progress separate from activity, filter report_progress rows and reset activity on ready', () => {
    let state = activeTurnState();
    state = apply(
      state,
      makeProgress({
        seq: 1,
        progress: { stage: 'planning', title: 'Planning', source: 'model' },
      }),
    );
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Thinking text',
    });
    expect(state.activity?.items).toHaveLength(1);
    expect(state.progressByTurn.t1?.progress?.title).toBe('Planning');

    const beforeFiltered = state;
    expect(
      apply(state, {
        type: 'tool_call',
        turn_id: 't1',
        step: 2,
        call_id: 'rp-1',
        name: 'report_progress',
        arguments: '{"stage":"building"}',
      }),
    ).toBe(beforeFiltered);
    expect(
      apply(state, {
        type: 'tool_result',
        turn_id: 't1',
        step: 2,
        call_id: 'rp-1',
        name: 'report_progress',
        is_error: false,
        summary: '{"ok":true}',
      }),
    ).toBe(beforeFiltered);

    state = apply(state, {
      type: 'tool_call',
      turn_id: 't1',
      step: 2,
      call_id: 'c1',
      name: 'read_file',
      arguments: '{"path":"src/App.tsx"}',
    });
    expect(
      state.activity?.items.filter((item) => item.kind === 'tool'),
    ).toHaveLength(1);
    expect(state.progressByTurn.t1?.progress?.title).toBe('Planning');

    state = apply(state, {
      type: 'ready',
      session: makeSession({ status: 'generating' }),
    });
    expect(state.activity).toBeNull();
    expect(state.progressByTurn.t1?.progress?.title).toBe('Planning');
    expect(state.progressReplayPending).toBe(true);
  });

  test('Should clear progress state on session_deleted and fatal_error', () => {
    let state = activeTurnState();
    state = apply(state, makeProgress({ seq: 1, progress: { title: 'Live' } }));
    const fatal = chatReducer(state, {
      type: 'fatal_error',
      message: 'gone',
    });
    expect(fatal.progressByTurn).toEqual({});
    expect(fatal.progressTurnOrder).toEqual([]);
    expect(fatal.progressReplayPending).toBe(false);

    const deleted = apply(state, {
      type: 'session_deleted',
      session_id: 's1',
    });
    expect(deleted.progressByTurn).toEqual({});
    expect(deleted.progressTurnOrder).toEqual([]);
    expect(deleted.progressReplayPending).toBe(false);
  });

  test('Should keep snapshot-sourced finished cards attached to the right turns across reconnect and messages refresh', () => {
    const sessionGenerating = makeSession({ status: 'generating' });
    const u1 = makeMessage(
      'u1',
      'user',
      'First reload turn',
      '2026-12-18T12:01:00Z',
    );
    const a1 = makeMessage(
      'a1',
      'assistant',
      'First answer',
      '2026-12-18T12:02:00Z',
    );
    const u2 = makeMessage(
      'u2',
      'user',
      'Second turn from another client',
      '2026-12-18T12:05:00Z',
    );
    const finishFirstTurn = (state: ChatState) => {
      let next = apply(
        state,
        makeProgress({
          turn_id: 't1',
          seq: 2,
          progress: {
            title: 'Reloaded t1',
            status: 'done',
            source: 'model',
          },
        }),
      );
      next = apply(next, {
        type: 'assistant_message',
        turn_id: 't1',
        message: a1,
      });
      next = apply(next, {
        type: 'turn_finished',
        turn_id: 't1',
        finish_reason: 'completed',
      });
      next = apply(next, {
        type: 'status',
        session_id: 's1',
        status: 'idle',
      });
      return apply(next, {
        type: 'session',
        session: makeSession({
          status: 'idle',
          updated_at: '2026-12-18T12:02:00Z',
        }),
      });
    };
    const reloadMidTurn = () => {
      let state = chatReducer(createInitialChatState(), {
        type: 'load_started',
      });
      state = chatReducer(state, {
        type: 'load_succeeded',
        session: sessionGenerating,
        messages: [u1],
      });
      state = apply(state, {
        type: 'ready',
        session: sessionGenerating,
      });
      state = apply(
        state,
        makeProgress({
          turn_id: 't1',
          seq: 1,
          progress: { title: 'Reloaded t1', source: 'model' },
        }),
      );
      expect(state.progressByTurn.t1?.userMessageId).toBe('u1');
      return finishFirstTurn(state);
    };

    // Ordering A: reconnect snapshot for the other client's active turn
    // arrives before the refreshed messages.
    let state = reloadMidTurn();
    expect(state.progressByTurn.t1?.userMessageId).toBe('u1');
    state = chatReducer(state, {
      type: 'connection_changed',
      connection: 'reconnecting',
    });
    state = apply(state, {
      type: 'ready',
      session: makeSession({
        status: 'generating',
        updated_at: '2026-12-18T12:05:00Z',
      }),
    });
    state = apply(
      state,
      makeProgress({
        turn_id: 't2',
        seq: 1,
        progress: { title: 'Other client t2', source: 'model' },
      }),
    );
    state = chatReducer(state, {
      type: 'messages_refreshed',
      messages: [u1, a1, u2],
    });
    expect(state.progressByTurn.t1?.userMessageId).toBe('u1');
    expect(state.progressByTurn.t2?.userMessageId).toBe('u2');
    expect(
      progressCardsForState(state).map((card) => ({
        turnId: card.turnId,
        userMessageId: card.userMessageId,
      })),
    ).toEqual([
      { turnId: 't1', userMessageId: 'u1' },
      { turnId: 't2', userMessageId: 'u2' },
    ]);

    // Ordering B: refreshed messages arrive before the reconnect snapshot.
    let refreshedFirst = reloadMidTurn();
    refreshedFirst = chatReducer(refreshedFirst, {
      type: 'connection_changed',
      connection: 'reconnecting',
    });
    refreshedFirst = apply(refreshedFirst, {
      type: 'ready',
      session: makeSession({
        status: 'generating',
        updated_at: '2026-12-18T12:05:00Z',
      }),
    });
    refreshedFirst = chatReducer(refreshedFirst, {
      type: 'messages_refreshed',
      messages: [u1, a1, u2],
    });
    expect(refreshedFirst.progressByTurn.t1?.userMessageId).toBe('u1');
    refreshedFirst = apply(
      refreshedFirst,
      makeProgress({
        turn_id: 't2',
        seq: 1,
        progress: { title: 'Other client t2', source: 'model' },
      }),
    );
    expect(refreshedFirst.progressByTurn.t1?.userMessageId).toBe('u1');
    expect(refreshedFirst.progressByTurn.t2?.userMessageId).toBe('u2');
  });

  test('Should pin an unpinned snapshot entry to the prior user message when a new user_message arrives', () => {
    let state = readyState(makeSession({ status: 'generating' }));
    state = apply(
      state,
      makeProgress({
        turn_id: 't1',
        seq: 1,
        progress: { title: 'Snapshot without messages' },
      }),
    );
    expect(state.progressByTurn.t1?.userMessageId).toBeNull();

    state = chatReducer(state, {
      type: 'load_succeeded',
      session: makeSession({ status: 'generating' }),
      messages: [makeMessage('u0', 'user', 'Earlier accepted message')],
    });
    state = apply(state, {
      type: 'user_message',
      turn_id: 't2',
      message: makeMessage('u2', 'user', 'Next turn'),
    });
    expect(state.progressByTurn.t1?.userMessageId).toBe('u0');
    expect(state.progressByTurn.t2?.userMessageId).toBe('u2');
  });

  test('Should expose a placeholder from the accepted user_message before session/status frames arrive', () => {
    let state = readyState();
    state = apply(state, {
      type: 'user_message',
      turn_id: 't1',
      message: makeMessage(
        'u1',
        'user',
        'Build a site',
        '2026-12-18T12:01:00Z',
      ),
    });
    expect(state.session?.status).toBe('idle');
    let cards = progressCardsForState(state);
    expect(cards).toHaveLength(1);
    expect(cards[0]).toMatchObject({
      key: 'turn:t1',
      turnId: 't1',
      progress: null,
      placeholder: 'generating',
      startedAt: Date.parse('2026-12-18T12:01:00Z'),
      userMessageId: 'u1',
    });

    state = apply(state, {
      type: 'status',
      session_id: 's1',
      status: 'queued',
    });
    cards = progressCardsForState(state);
    expect(cards).toHaveLength(1);
    expect(cards[0]).toMatchObject({
      key: 'turn:t1',
      turnId: 't1',
      progress: null,
      placeholder: 'queued',
    });
  });

  test('Should synthesize a terminal fallback card when a placeholder-only turn ends without any progress frame', () => {
    const outcomes = [
      {
        finishReason: 'completed' as const,
        progressStatus: 'done' as const,
        title: 'Completed',
      },
      {
        finishReason: 'cancelled' as const,
        progressStatus: 'cancelled' as const,
        title: 'Cancelled',
      },
      {
        finishReason: 'error' as const,
        progressStatus: 'error' as const,
        title: 'Stopped with an error',
      },
    ];
    for (const outcome of outcomes) {
      let state = activeTurnState();
      expect(state.progressByTurn.t1?.progress).toBeNull();
      state = apply(
        state,
        outcome.finishReason === 'error'
          ? {
              type: 'turn_finished',
              turn_id: 't1',
              finish_reason: 'error',
              error: { code: 'model_error', message: 'Boom' },
            }
          : {
              type: 'turn_finished',
              turn_id: 't1',
              finish_reason: outcome.finishReason,
            },
      );
      expect(state.progressByTurn.t1).toMatchObject({
        closed: true,
        finishReason: outcome.finishReason,
        startedAt: Date.parse('2026-12-18T12:01:00Z'),
      });
      expect(state.progressByTurn.t1?.progress).toMatchObject({
        stage: 'wrapping_up',
        title: outcome.title,
        detail: null,
        plan: [],
        status: outcome.progressStatus,
        source: 'derived',
      });
      expect(state.progressByTurn.t1?.progress?.updated_at).toMatch(
        /^\d{4}-\d{2}-\d{2}T/,
      );
      const cards = progressCardsForState(state);
      expect(cards).toHaveLength(1);
      expect(cards[0]?.progress?.status).toBe(outcome.progressStatus);
      expect(cards[0]?.progress?.plan).toEqual([]);
    }
  });
});
