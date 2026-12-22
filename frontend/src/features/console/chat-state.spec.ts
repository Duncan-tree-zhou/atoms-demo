import {
  makeActivitySnapshotFrame,
  makePersistedThinking,
  makePersistedToolCall,
  makePersistedToolResult,
  makePlan,
  makePlanFrame,
  makeTurnRecord,
  PLAN_ID,
} from '@/test/fixtures';
import {
  activeStreamingText,
  activityForTurn,
  applyServerFrame,
  type ChatState,
  chatReducer,
  createInitialChatState,
  isActivityItemExpanded,
  isActivityPanelExpanded,
  mergeMessages,
  pendingPlan,
  planForTurn,
  progressCardsForState,
  upsertMessage,
} from './chat-state';
import {
  DEFAULT_DELETE_FAILURE_MESSAGE,
  deleteFailureMessage,
  deriveDeleteView,
} from './deletion';
import { SESSION_TOKEN_LIMIT_REACHED_MESSAGE } from './errors';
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

describe('Plan-first and persisted turn history state', () => {
  const sessionId = 's1';
  const userMessage = (
    id: string,
    turnId: string,
    content = `content ${id}`,
  ) => ({
    ...makeMessage(id, 'user', content, '2026-12-19T04:00:00Z'),
    turn_id: turnId,
  });
  const assistantMessage = (
    id: string,
    turnId: string,
    content = `answer ${id}`,
  ) => ({
    ...makeMessage(id, 'assistant', content, '2026-12-19T04:00:08Z'),
    turn_id: turnId,
  });

  const planFrame = (overrides: Parameters<typeof makePlanFrame>[0] = {}) =>
    makePlanFrame({ session_id: sessionId, ...overrides });
  const snapshotFrame = (
    overrides: Parameters<typeof makeActivitySnapshotFrame>[0] = {},
  ) => makeActivitySnapshotFrame({ session_id: sessionId, ...overrides });

  const loadState = (
    session: Session,
    messages: Message[],
    turns: ReturnType<typeof makeTurnRecord>[],
  ) => {
    let state = chatReducer(createInitialChatState(), { type: 'load_started' });
    state = chatReducer(state, {
      type: 'load_succeeded',
      session,
      messages,
      turns,
    });
    return state;
  };

  test('Should hydrate plans, progress, activity and message associations keyed by turn_id', () => {
    const session = makeSession({ status: 'awaiting_plan' });
    const plan = makePlan({
      plan_id: PLAN_ID,
      turn_id: 't1',
      status: 'pending',
    });
    const planningTurn = makeTurnRecord({
      turn_id: 't1',
      kind: 'planning',
      status: 'completed',
      plan,
      progress: makeProgressSnapshot({
        stage: 'planning',
        title: 'Planned the site',
        status: 'done',
        source: 'model',
        updated_at: '2026-12-19T04:00:08Z',
      }),
      activity: [
        makePersistedThinking(1, 'Planning thought'),
        makePersistedToolCall({
          step: 2,
          call_id: 'call-1',
          name: 'read',
          arguments: '{"path":"README.md"}',
        }),
        makePersistedToolResult({
          step: 2,
          call_id: 'call-1',
          name: 'read',
          summary: 'Read README',
        }),
        makePersistedToolCall({
          step: 2,
          call_id: 'rp-1',
          name: 'report_progress',
          arguments: '{}',
        }),
        makePersistedToolResult({
          step: 2,
          call_id: 'rp-1',
          name: 'report_progress',
          summary: '{"ok":true}',
        }),
        makePersistedToolCall({
          step: 3,
          call_id: 'plan-1',
          name: 'propose_plan',
          arguments: '{}',
        }),
        makePersistedToolResult({
          step: 3,
          call_id: 'plan-1',
          name: 'propose_plan',
          summary: '{"ok":true}',
        }),
      ],
      truncated: true,
      created_at: '2026-12-19T04:00:00Z',
      updated_at: '2026-12-19T04:00:08Z',
    });
    const executionTurn = makeTurnRecord({
      turn_id: 't2',
      kind: 'execution',
      status: 'completed',
      plan: null,
      progress: makeProgressSnapshot({
        stage: 'building',
        title: 'Built the site',
        status: 'done',
        source: 'model',
        updated_at: '2026-12-19T04:02:00Z',
      }),
      activity: [
        makePersistedThinking(1, 'Build thought'),
        makePersistedToolCall({
          step: 2,
          call_id: 'call-unmatched',
          name: 'write',
          arguments: '{"path":"src/App.tsx"}',
        }),
      ],
      truncated: false,
      created_at: '2026-12-19T04:01:00Z',
      updated_at: '2026-12-19T04:02:00Z',
    });
    const messages = [
      userMessage('u1', 't1', 'Build a coffee shop site'),
      assistantMessage('a1', 't1', 'Here is my plan.'),
      userMessage('u2', 't2', 'Approve plan: Cozy tea shop landing page'),
      assistantMessage('a2', 't2', 'Built the site.'),
    ];
    const state = loadState(session, messages, [planningTurn, executionTurn]);

    expect(planForTurn(state, 't1')).toEqual(plan);
    expect(planForTurn(state, 't2')).toBeNull();
    expect(pendingPlan(state)?.plan_id).toBe(PLAN_ID);
    expect(state.turnMeta.t1).toMatchObject({
      kind: 'planning',
      status: 'completed',
    });
    expect(state.turnMeta.t2).toMatchObject({
      kind: 'execution',
      status: 'completed',
      plan: null,
    });
    expect(state.turnOrder).toEqual(['t1', 't2']);
    expect(state.progressByTurn.t1).toMatchObject({
      userMessageId: 'u1',
      closed: true,
      finishReason: 'completed',
      startedAt: Date.parse('2026-12-19T04:00:00Z'),
    });
    expect(state.progressByTurn.t1?.progress?.status).toBe('done');
    expect(state.progressByTurn.t2).toMatchObject({
      userMessageId: 'u2',
      closed: true,
      finishReason: 'completed',
      startedAt: Date.parse('2026-12-19T04:00:00Z'),
    });
    expect(state.progressByTurn.t2?.progress?.title).toBe('Built the site');

    const planningActivity = activityForTurn(state, 't1');
    expect(planningActivity).toMatchObject({
      finished: true,
      finishReason: 'completed',
      truncated: true,
      source: 'history',
      panelOverride: null,
    });
    const planningItems = planningActivity?.items ?? [];
    expect(planningItems.map((item) => item.kind)).toEqual([
      'thinking',
      'tool',
    ]);
    expect(planningItems[0]).toMatchObject({
      kind: 'thinking',
      step: 1,
      text: 'Planning thought',
      status: 'ended',
      manualExpanded: null,
    });
    expect(planningItems[1]).toMatchObject({
      kind: 'tool',
      callId: 'call-1',
      name: 'read',
      arguments: '{"path":"README.md"}',
      status: 'completed',
      summary: 'Read README',
      isError: false,
    });
    expect(
      planningItems.some(
        (item) => item.kind === 'tool' && item.name === 'report_progress',
      ),
    ).toBe(false);
    expect(
      planningItems.some(
        (item) => item.kind === 'tool' && item.name === 'propose_plan',
      ),
    ).toBe(false);

    const executionItems = activityForTurn(state, 't2')?.items ?? [];
    expect(executionItems).toHaveLength(2);
    expect(executionItems[1]).toMatchObject({
      kind: 'tool',
      callId: 'call-unmatched',
      name: 'write',
      arguments: '{"path":"src/App.tsx"}',
      status: 'truncated',
      isError: false,
    });

    const cards = progressCardsForState(state);
    expect(
      cards.map((card) => ({
        turnId: card.turnId,
        userMessageId: card.userMessageId,
        status: card.progress?.status,
      })),
    ).toEqual([
      { turnId: 't1', userMessageId: 'u1', status: 'done' },
      { turnId: 't2', userMessageId: 'u2', status: 'done' },
    ]);

    // ready for awaiting_plan keeps persisted history/plans and creates no
    // fabricated placeholder.
    const ready = apply(state, { type: 'ready', session });
    expect(ready.activeTurnId).toBeNull();
    expect(ready.progressReplayPending).toBe(false);
    expect(planForTurn(ready, 't1')).toEqual(plan);
    expect(activityForTurn(ready, 't1')?.items).toHaveLength(2);
    expect(progressCardsForState(ready)).toHaveLength(2);
  });

  test('Should not fabricate cards for legacy or empty turn history', () => {
    const session = makeSession();
    const legacyMessages = [
      makeMessage('u1', 'user', 'Legacy ask'),
      makeMessage('a1', 'assistant', 'Legacy answer'),
    ];
    const legacy = loadState(session, legacyMessages, []);
    expect(progressCardsForState(legacy)).toEqual([]);
    expect(pendingPlan(legacy)).toBeNull();
    expect(legacy.activitiesByTurn).toEqual({});
    expect(legacy.turnMeta).toEqual({});
    expect(legacy.turnOrder).toEqual([]);
    expect(legacy.messages).toEqual(legacyMessages);

    const emptyTurn = makeTurnRecord({
      turn_id: 't-empty',
      kind: 'planning',
      status: 'completed',
      plan: null,
      progress: null,
      activity: [],
      truncated: false,
    });
    const empty = loadState(session, [], [emptyTurn]);
    expect(progressCardsForState(empty)).toEqual([]);
    expect(planForTurn(empty, 't-empty')).toBeNull();
    expect(activityForTurn(empty, 't-empty')).toBeNull();
    expect(empty.turnMeta['t-empty']).toMatchObject({
      kind: 'planning',
      status: 'completed',
      plan: null,
    });
  });

  test('Should normalize terminal persisted progress so finished timers do not run', () => {
    const cases = [
      {
        status: 'completed' as const,
        progressStatus: 'done' as const,
      },
      {
        status: 'cancelled' as const,
        progressStatus: 'cancelled' as const,
      },
      { status: 'error' as const, progressStatus: 'error' as const },
    ];
    for (const outcome of cases) {
      const turn = makeTurnRecord({
        turn_id: 't1',
        kind: 'execution',
        status: outcome.status,
        progress: makeProgressSnapshot({
          title: 'Left running by best-effort persistence',
          status: 'running',
          updated_at: '2026-12-19T04:00:08Z',
        }),
      });
      const state = loadState(makeSession(), [], [turn]);
      expect(state.progressByTurn.t1).toMatchObject({
        closed: true,
        finishReason:
          outcome.progressStatus === 'done'
            ? 'completed'
            : outcome.progressStatus,
      });
      expect(state.progressByTurn.t1?.progress).toMatchObject({
        title: 'Left running by best-effort persistence',
        status: outcome.progressStatus,
      });
      const cards = progressCardsForState(state);
      expect(cards).toHaveLength(1);
      expect(cards[0]?.progress?.status).toBe(outcome.progressStatus);
    }

    const noProgress = loadState(
      makeSession(),
      [],
      [
        makeTurnRecord({
          turn_id: 't1',
          kind: 'planning',
          status: 'completed',
          progress: null,
        }),
      ],
    );
    expect(progressCardsForState(noProgress)).toEqual([]);
  });

  test('Should ignore stale GET history after newer live plan/progress/snapshot frames', () => {
    let state = readyState(makeSession({ status: 'generating' }));
    state = apply(state, {
      type: 'user_message',
      turn_id: 't1',
      turn_kind: 'planning',
      message: userMessage('u1', 't1'),
    });
    const startedEpoch = state.frameEpoch;

    const pendingPlan = makePlan({
      plan_id: PLAN_ID,
      turn_id: 't1',
      status: 'pending',
    });
    state = apply(
      state,
      planFrame({
        turn_id: 't1',
        plan: { plan_id: PLAN_ID, status: 'pending' },
      }),
    );
    state = apply(
      state,
      makeProgress({
        turn_id: 't1',
        seq: 2,
        progress: { title: 'Live progress', status: 'running' },
      }),
    );
    state = apply(
      state,
      snapshotFrame({
        turn_id: 't1',
        activity: [makePersistedThinking(1, 'Snapshot thought')],
        truncated: false,
      }),
    );
    state = apply(
      state,
      planFrame({
        turn_id: 't1',
        plan: {
          plan_id: PLAN_ID,
          status: 'approved',
          decided_at: '2026-12-19T04:01:00Z',
        },
      }),
    );

    const staleTurn = makeTurnRecord({
      turn_id: 't1',
      kind: 'planning',
      status: 'running',
      plan: pendingPlan,
      progress: makeProgressSnapshot({
        title: 'Stale progress',
        status: 'running',
        updated_at: '2026-12-19T04:00:01Z',
      }),
      activity: [makePersistedThinking(1, 'Stale thought')],
    });
    const afterStale = chatReducer(state, {
      type: 'turns_refreshed',
      turns: [staleTurn],
      startedEpoch,
    });
    expect(planForTurn(afterStale, 't1')?.status).toBe('approved');
    expect(afterStale.progressByTurn.t1?.progress?.title).toBe('Live progress');
    expect(activityForTurn(afterStale, 't1')?.items[0]).toMatchObject({
      kind: 'thinking',
      text: 'Snapshot thought',
    });

    // A fresh refresh (started after the live frames) is authoritative for
    // finished history and applies the latest persisted state.
    const fresh = chatReducer(state, {
      type: 'turns_refreshed',
      turns: [
        makeTurnRecord({
          turn_id: 't1',
          kind: 'planning',
          status: 'completed',
          plan: makePlan({
            plan_id: PLAN_ID,
            turn_id: 't1',
            status: 'approved',
            decided_at: '2026-12-19T04:01:00Z',
          }),
          progress: makeProgressSnapshot({
            title: 'Persisted latest',
            status: 'done',
          }),
          activity: [makePersistedThinking(1, 'Fresh persisted thought')],
        }),
      ],
      startedEpoch: state.frameEpoch,
    });
    expect(planForTurn(fresh, 't1')?.status).toBe('approved');
    expect(fresh.progressByTurn.t1?.progress?.title).toBe('Persisted latest');
    expect(activityForTurn(fresh, 't1')?.items[0]).toMatchObject({
      kind: 'thinking',
      text: 'Fresh persisted thought',
    });
    expect(activityForTurn(fresh, 't1')?.finished).toBe(true);
  });

  test('Should let an active activity_snapshot replace live activity and merge subsequent frames without duplicates', () => {
    let state = activeTurnState(makeSession({ status: 'generating' }));
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Live thought',
    });
    state = apply(state, {
      type: 'tool_call',
      turn_id: 't1',
      step: 2,
      call_id: 'c1',
      name: 'read',
      arguments: '{"old":true}',
    });
    expect(activityForTurn(state, 't1')?.items).toHaveLength(2);

    state = chatReducer(state, {
      type: 'connection_changed',
      connection: 'reconnecting',
    });
    expect(activityForTurn(state, 't1')).toBeNull();
    expect(state.activity).toBeNull();

    state = apply(state, {
      type: 'ready',
      session: makeSession({ status: 'generating' }),
    });
    expect(state.progressReplayPending).toBe(true);

    state = apply(
      state,
      snapshotFrame({
        turn_id: 't1',
        activity: [
          makePersistedToolCall({
            step: 2,
            call_id: 'c1',
            name: 'read',
            arguments: '{"persisted":true}',
          }),
          makePersistedThinking(1, 'Persisted '),
          makePersistedToolResult({
            step: 2,
            call_id: 'c1',
            name: 'read',
            summary: 'Read ok',
          }),
          makePersistedToolCall({
            step: 3,
            call_id: 'c2',
            name: 'write',
            arguments: '{"path":"src/App.tsx"}',
          }),
        ],
        truncated: true,
      }),
    );
    const snapshotActivity = activityForTurn(state, 't1');
    expect(snapshotActivity).toMatchObject({
      source: 'snapshot',
      truncated: true,
      finished: false,
      panelOverride: null,
    });
    expect(
      snapshotActivity?.items.map((item) =>
        item.kind === 'tool' ? item.callId : `thinking:${item.step}`,
      ),
    ).toEqual(['c1', 'thinking:1', 'c2']);
    expect(snapshotActivity?.items[1]).toMatchObject({
      kind: 'thinking',
      text: 'Persisted ',
      status: 'ended',
      manualExpanded: null,
    });
    expect(snapshotActivity?.items[0]).toMatchObject({
      kind: 'tool',
      callId: 'c1',
      status: 'completed',
      summary: 'Read ok',
    });
    expect(snapshotActivity?.items[2]).toMatchObject({
      kind: 'tool',
      callId: 'c2',
      status: 'truncated',
    });

    // Subsequent thinking chunks append in place without duplicating rows.
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'more',
    });
    let items = activityForTurn(state, 't1')?.items ?? [];
    expect(
      items.map((item) =>
        item.kind === 'tool' ? item.callId : `thinking:${item.step}`,
      ),
    ).toEqual(['c1', 'thinking:1', 'c2']);
    expect(items[1]).toMatchObject({
      kind: 'thinking',
      text: 'Persisted more',
      status: 'streaming',
    });
    state = apply(state, { type: 'thinking_end', turn_id: 't1', step: 1 });
    items = activityForTurn(state, 't1')?.items ?? [];
    expect(items[1]).toMatchObject({ status: 'ended' });

    // A live tool_call upserts by call_id; a tool_result updates it in place.
    state = apply(state, {
      type: 'tool_call',
      turn_id: 't1',
      step: 2,
      call_id: 'c1',
      name: 'read',
      arguments: '{"updated":true}',
    });
    state = apply(state, {
      type: 'tool_result',
      turn_id: 't1',
      step: 2,
      call_id: 'c1',
      name: 'read',
      is_error: true,
      summary: 'Boom',
    });
    items = activityForTurn(state, 't1')?.items ?? [];
    expect(
      items.map((item) =>
        item.kind === 'tool' ? item.callId : `thinking:${item.step}`,
      ),
    ).toEqual(['c1', 'thinking:1', 'c2']);
    expect(items[0]).toMatchObject({
      kind: 'tool',
      callId: 'c1',
      arguments: '{"updated":true}',
      status: 'error',
      isError: true,
      summary: 'Boom',
    });

    // Orphan live results render standalone; later frames still display even
    // after a truncated snapshot.
    state = apply(state, {
      type: 'tool_result',
      turn_id: 't1',
      step: 4,
      call_id: 'orphan',
      name: 'unknown',
      is_error: false,
      summary: 'standalone',
    });
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 5,
      text: 'Third thought',
    });
    items = activityForTurn(state, 't1')?.items ?? [];
    expect(
      items.map((item) =>
        item.kind === 'tool' ? item.callId : `thinking:${item.step}`,
      ),
    ).toEqual(['c1', 'thinking:1', 'c2', 'orphan', 'thinking:5']);
    expect(items[3]).toMatchObject({
      kind: 'tool',
      callId: 'orphan',
      arguments: '',
      status: 'completed',
      summary: 'standalone',
    });
    expect(activityForTurn(state, 't1')?.truncated).toBe(true);
    expect(state.messages).toHaveLength(1);
  });

  test('Should freeze thinking at 8000 code points and ignore later deltas', () => {
    let state = activeTurnState(makeSession({ status: 'generating' }));
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'a'.repeat(7990),
    });
    expect(state.activity?.items[0]).toMatchObject({ frozen: false });
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: '😀'.repeat(20),
    });
    const item = activityForTurn(state, 't1')?.items[0];
    expect(item).toMatchObject({
      kind: 'thinking',
      step: 1,
      status: 'streaming',
      frozen: true,
    });
    if (item?.kind === 'thinking') {
      expect(Array.from(item.text)).toHaveLength(8000);
      expect(item.text.endsWith('…[truncated]')).toBe(true);
    }
    expect(activityForTurn(state, 't1')?.truncated).toBe(true);

    const beforeFrozen = state;
    state = apply(state, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'ignored',
    });
    expect(state).toBe(beforeFrozen);

    state = apply(state, { type: 'thinking_end', turn_id: 't1', step: 1 });
    expect(activityForTurn(state, 't1')?.items[0]).toMatchObject({
      status: 'ended',
      frozen: true,
    });

    // A persisted snapshot thinking row at/over the cap is frozen too and
    // ignores later deltas.
    let snapState = activeTurnState(makeSession({ status: 'generating' }));
    snapState = apply(
      snapState,
      snapshotFrame({
        turn_id: 't1',
        activity: [makePersistedThinking(1, 'x'.repeat(8000))],
        truncated: true,
      }),
    );
    const snapshotBefore = snapState;
    snapState = apply(snapState, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'more',
    });
    expect(snapState).toBe(snapshotBefore);
    expect(activityForTurn(snapState, 't1')?.items[0]).toMatchObject({
      kind: 'thinking',
      status: 'ended',
      frozen: true,
    });
  });

  test('Should apply plan frames: pending, replacement, approved, superseded, snapshot and revision', () => {
    let state = apply(readyState(makeSession({ status: 'awaiting_plan' })), {
      type: 'ready',
      session: makeSession({ status: 'awaiting_plan' }),
    });
    expect(pendingPlan(state)).toBeNull();

    const planA = makePlan({
      plan_id: PLAN_ID,
      turn_id: 't1',
      title: 'Plan A',
      status: 'pending',
    });
    state = apply(state, planFrame({ turn_id: 't1', plan: planA }));
    expect(planForTurn(state, 't1')).toEqual(planA);
    expect(pendingPlan(state)?.plan_id).toBe(PLAN_ID);
    expect(state.turnMeta.t1?.kind).toBe('planning');
    expect(state.turnOrder).toContain('t1');

    // A newer same-turn proposal replaces the card with no superseded record.
    const planB = makePlan({
      plan_id: '6c2d9a2e-6f14-4c3b-9d1a-2b7e8f0a1c24',
      turn_id: 't1',
      title: 'Plan B',
      status: 'pending',
    });
    state = apply(state, planFrame({ turn_id: 't1', plan: planB }));
    expect(planForTurn(state, 't1')?.plan_id).toBe(planB.plan_id);
    expect(pendingPlan(state)?.plan_id).toBe(planB.plan_id);
    expect(
      Object.values(state.turnMeta).filter(
        (meta) => meta.plan?.status === 'pending',
      ),
    ).toHaveLength(1);

    state = apply(
      state,
      planFrame({
        turn_id: 't1',
        plan: {
          plan_id: planB.plan_id,
          status: 'approved',
          decided_at: '2026-12-19T04:05:00Z',
        },
      }),
    );
    expect(planForTurn(state, 't1')?.status).toBe('approved');
    expect(pendingPlan(state)).toBeNull();

    // Stale pending replays of an already decided plan are ignored.
    const approvedState = state;
    state = apply(
      state,
      planFrame({
        turn_id: 't1',
        plan: { plan_id: planB.plan_id, status: 'pending', decided_at: null },
      }),
    );
    expect(state).toBe(approvedState);
    expect(planForTurn(state, 't1')?.status).toBe('approved');

    // Revision: superseded frame on the old planning turn, then a new turn.
    let revising = readyState(makeSession({ status: 'awaiting_plan' }));
    revising = apply(revising, {
      type: 'plan',
      session_id: sessionId,
      turn_id: 't1',
      plan: planA,
    });
    revising = apply(
      revising,
      planFrame({
        turn_id: 't1',
        plan: {
          plan_id: planA.plan_id,
          status: 'superseded',
          decided_at: '2026-12-19T04:06:00Z',
        },
      }),
    );
    expect(planForTurn(revising, 't1')?.status).toBe('superseded');
    expect(pendingPlan(revising)).toBeNull();
    revising = apply(revising, {
      type: 'user_message',
      turn_id: 't2',
      turn_kind: 'planning',
      message: userMessage('u2', 't2', 'Make it simpler'),
    });
    expect(revising.turnOrder).toEqual(['t1', 't2']);
    expect(revising.turnMeta.t2?.kind).toBe('planning');
    expect(revising.messages.map((message) => message.id)).toEqual(['u2']);
    const planC = makePlan({
      plan_id: '7c2d9a2e-6f14-4c3b-9d1a-2b7e8f0a1c25',
      turn_id: 't2',
      title: 'Simpler plan',
      status: 'pending',
    });
    revising = apply(revising, planFrame({ turn_id: 't2', plan: planC }));
    expect(planForTurn(revising, 't1')?.status).toBe('superseded');
    expect(planForTurn(revising, 't2')).toEqual(planC);
    expect(pendingPlan(revising)?.plan_id).toBe(planC.plan_id);

    // Wrong-session plan frames are ignored without changing state.
    expect(
      apply(
        revising,
        planFrame({
          session_id: 'other',
          turn_id: 't3',
          plan: makePlan({ turn_id: 't3', status: 'pending' }),
        }),
      ),
    ).toBe(revising);
  });

  test('Should mark awaiting_plan as non-active and track approval request state', () => {
    let state = activeTurnState(makeSession({ status: 'generating' }));
    state = apply(
      state,
      makeProgress({
        turn_id: 't1',
        seq: 1,
        progress: { title: 'Working', status: 'done' },
      }),
    );
    const awaiting = apply(state, {
      type: 'session',
      session: makeSession({
        status: 'awaiting_plan',
        updated_at: '2026-12-19T04:10:00Z',
      }),
    });
    expect(awaiting.session?.status).toBe('awaiting_plan');
    expect(awaiting.activeTurnId).toBeNull();
    expect(awaiting.streamingByTurn).toEqual({});
    expect(progressCardsForState(awaiting)).toHaveLength(1);

    // Pending placeholders disappear for a refreshed awaiting_plan session.
    let noCard = readyState(makeSession({ status: 'awaiting_plan' }));
    noCard = apply(noCard, {
      type: 'user_message',
      turn_id: 't1',
      message: userMessage('u1', 't1'),
    });
    expect(progressCardsForState(noCard)).toHaveLength(1);
    noCard = apply(noCard, {
      type: 'session',
      session: makeSession({
        status: 'awaiting_plan',
        updated_at: '2026-12-19T04:11:00Z',
      }),
    });
    expect(noCard.activeTurnId).toBeNull();
    expect(progressCardsForState(noCard)).toEqual([]);

    // Approval request lifecycle.
    let approving = chatReducer(awaiting, {
      type: 'action_error',
      message: 'old',
    });
    approving = chatReducer(approving, {
      type: 'approve_started',
      planId: PLAN_ID,
    });
    expect(approving.planApprovePending).toBe(PLAN_ID);
    expect(approving.actionError).toBeNull();

    const generating = makeSession({
      status: 'generating',
      updated_at: '2026-12-19T04:12:00Z',
    });
    const succeeded = chatReducer(approving, {
      type: 'approve_succeeded',
      session: generating,
    });
    expect(succeeded.planApprovePending).toBeNull();
    expect(succeeded.session?.status).toBe('generating');
    expect(succeeded.actionError).toBeNull();

    const failedWhileRefreshing = chatReducer(approving, {
      type: 'approve_failed',
      message: 'Plan is no longer pending.',
      keepPending: true,
    });
    expect(failedWhileRefreshing.planApprovePending).toBe(PLAN_ID);
    expect(failedWhileRefreshing.actionError).toBe(
      'Plan is no longer pending.',
    );

    const failed = chatReducer(failedWhileRefreshing, {
      type: 'approve_failed',
      message: 'Plan is no longer pending.',
    });
    expect(failed.planApprovePending).toBeNull();
    expect(failed.actionError).toBe('Plan is no longer pending.');

    const settled = chatReducer(approving, { type: 'approve_settled' });
    expect(settled.planApprovePending).toBeNull();

    // A stale approve 202 snapshot never regresses a newer WS session state.
    const older = makeSession({
      status: 'awaiting_plan',
      updated_at: '2026-12-19T04:00:00Z',
    });
    const afterNewer = chatReducer(
      apply(succeeded, {
        type: 'session',
        session: {
          ...generating,
          status: 'idle',
          updated_at: '2026-12-19T04:20:00Z',
        },
      }),
      { type: 'approve_succeeded', session: older },
    );
    expect(afterNewer.session?.status).toBe('idle');
    expect(afterNewer.planApprovePending).toBeNull();

    // Switching/loading resets a transient in-flight approval marker but
    // keeps persisted turn cards.
    expect(
      chatReducer(approving, { type: 'load_started' }).planApprovePending,
    ).toBeNull();
  });

  test('Should preserve history across switch/reconnect boundaries and clear it on deletion/fatal', () => {
    const plan = makePlan({
      plan_id: PLAN_ID,
      turn_id: 't1',
      status: 'pending',
    });
    const history = loadState(
      makeSession({ status: 'idle' }),
      [userMessage('u1', 't1')],
      [
        makeTurnRecord({
          turn_id: 't1',
          kind: 'planning',
          status: 'completed',
          plan,
          progress: makeProgressSnapshot({
            status: 'done',
            title: 'Plan done',
          }),
          activity: [makePersistedThinking(1, 'History thought')],
        }),
      ],
    );
    const reloaded = chatReducer(history, { type: 'load_started' });
    expect(planForTurn(reloaded, 't1')).toEqual(plan);
    expect(activityForTurn(reloaded, 't1')?.items[0]).toMatchObject({
      kind: 'thinking',
      text: 'History thought',
    });
    expect(reloaded.progressByTurn.t1?.progress?.title).toBe('Plan done');
    expect(reloaded.messages).toHaveLength(1);

    // Live transient activity is dropped while finished/history rows remain.
    let live = activeTurnState(makeSession({ status: 'generating' }));
    live = apply(live, {
      type: 'thinking_delta',
      turn_id: 't1',
      step: 1,
      text: 'Live only',
    });
    const historyActivity = history.activitiesByTurn.t1;
    if (!historyActivity) throw new Error('Expected hydrated history activity');
    live = {
      ...live,
      activitiesByTurn: {
        ...live.activitiesByTurn,
        t0: { ...historyActivity, turnId: 't0' },
      },
    };
    const reconnecting = chatReducer(live, {
      type: 'connection_changed',
      connection: 'reconnecting',
    });
    expect(activityForTurn(reconnecting, 't1')).toBeNull();
    expect(activityForTurn(reconnecting, 't0')?.items).toHaveLength(1);
    const ready = apply(reconnecting, {
      type: 'ready',
      session: makeSession({ status: 'generating' }),
    });
    expect(activityForTurn(ready, 't0')?.items).toHaveLength(1);
    expect(activityForTurn(ready, 't1')).toBeNull();

    // Hydration preserves manual panel/item overrides while updating content.
    let expanded = chatReducer(history, {
      type: 'toggle_activity_panel',
      turnId: 't1',
    });
    expanded = chatReducer(expanded, {
      type: 'toggle_activity_item',
      turnId: 't1',
      itemId: 'thinking:1',
    });
    const expandedActivity = activityForTurn(expanded, 't1');
    expect(expandedActivity && isActivityPanelExpanded(expandedActivity)).toBe(
      true,
    );
    const expandedItem = activityForTurn(expanded, 't1')?.items[0];
    expect(expandedItem ? isActivityItemExpanded(expandedItem) : null).toBe(
      true,
    );
    const hydratedAgain = chatReducer(expanded, {
      type: 'turns_refreshed',
      turns: [
        makeTurnRecord({
          turn_id: 't1',
          kind: 'planning',
          status: 'completed',
          plan,
          progress: makeProgressSnapshot({
            status: 'done',
            title: 'Updated plan done',
          }),
          activity: [makePersistedThinking(1, 'Updated thought')],
          truncated: true,
        }),
      ],
    });
    const updatedActivity = activityForTurn(hydratedAgain, 't1');
    expect(updatedActivity?.items[0]).toMatchObject({
      kind: 'thinking',
      text: 'Updated thought',
      manualExpanded: true,
    });
    expect(updatedActivity?.truncated).toBe(true);
    expect(
      updatedActivity ? isActivityPanelExpanded(updatedActivity) : false,
    ).toBe(true);
    expect(hydratedAgain.progressByTurn.t1?.progress?.title).toBe(
      'Updated plan done',
    );

    // Session deletion and fatal errors clear per-turn caches.
    const deleted = apply(history, {
      type: 'session_deleted',
      session_id: sessionId,
    });
    expect(deleted.turnMeta).toEqual({});
    expect(deleted.activitiesByTurn).toEqual({});
    expect(deleted.turnOrder).toEqual([]);
    expect(deleted.progressByTurn).toEqual({});
    expect(deleted.messageTurnByMessageId).toEqual({});
    expect(deleted.planApprovePending).toBeNull();

    const fatal = chatReducer(history, {
      type: 'fatal_error',
      message: 'gone',
    });
    expect(fatal.turnMeta).toEqual({});
    expect(fatal.activitiesByTurn).toEqual({});
    expect(fatal.turnOrder).toEqual([]);
    expect(fatal.messageTurnByMessageId).toEqual({});
    expect(fatal.planApprovePending).toBeNull();
  });
});

describe('Session token limit frames', () => {
  test('Should surface WS session_token_limit_reached errors, clear pending send and fall back to the exact contract copy', () => {
    const base = {
      ...readyState(makeSession()),
      pendingSend: true,
    };
    const custom = apply(base, {
      type: 'error',
      code: 'session_token_limit_reached',
      message: 'Backend cap message.',
    });
    expect(custom.actionError).toBe('Backend cap message.');
    expect(custom.pendingSend).toBe(false);

    const fallback = apply(base, {
      type: 'error',
      code: 'session_token_limit_reached',
      message: '   ',
    });
    expect(fallback.actionError).toBe(SESSION_TOKEN_LIMIT_REACHED_MESSAGE);
    expect(fallback.pendingSend).toBe(false);

    const missing = apply(base, {
      type: 'error',
      code: 'session_token_limit_reached',
      message: '',
    });
    expect(missing.actionError).toBe(SESSION_TOKEN_LIMIT_REACHED_MESSAGE);
    expect(missing.pendingSend).toBe(false);

    const other = apply(base, {
      type: 'error',
      code: 'invalid_request',
      message: 'Bad frame',
    });
    expect(other.actionError).toBe('Bad frame');
    expect(other.pendingSend).toBe(false);
  });

  test('Should handle turn_finished session_token_limit_reached error and last_error through the failure state', () => {
    const base = activeTurnState(makeSession({ status: 'generating' }));
    const failed = apply(base, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'error',
      error: {
        code: 'session_token_limit_reached',
        message: 'Backend turn cap message.',
      },
    });
    expect(failed.activeTurnId).toBeNull();
    expect(failed.actionError).toBe('Backend turn cap message.');
    expect(failed.session?.status).toBe('failed');
    expect(failed.session?.last_error).toBe('Backend turn cap message.');
    expect(failed.pendingSend).toBe(false);
    expect(failed.messages).toHaveLength(1);

    const fallback = apply(base, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'error',
      error: { code: 'session_token_limit_reached', message: '   ' },
    });
    expect(fallback.actionError).toBe(SESSION_TOKEN_LIMIT_REACHED_MESSAGE);
    expect(fallback.session?.status).toBe('failed');
    expect(fallback.session?.last_error).toBe(
      SESSION_TOKEN_LIMIT_REACHED_MESSAGE,
    );

    const generic = apply(base, {
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'error',
      error: { code: 'agent_error', message: ' ' },
    });
    expect(generic.actionError).toBe('The turn failed. Please try again.');
  });
});
