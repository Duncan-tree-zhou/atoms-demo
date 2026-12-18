import {
  activeStreamingText,
  applyServerFrame,
  type ChatState,
  chatReducer,
  createInitialChatState,
  mergeMessages,
  upsertMessage,
} from './chat-state';
import type { Message, MessageRole, ServerFrame, Session } from './types';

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
});
