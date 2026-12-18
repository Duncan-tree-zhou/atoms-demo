import {
  isMessage,
  isSession,
  parseServerFrame,
  parseServerFrameObject,
} from './frames';
import type { Message, Session } from './types';

const session: Session = {
  id: 's1',
  title: 'New session',
  status: 'idle',
  published_url: null,
  published_at: null,
  last_error: null,
  created_at: '2026-12-18T12:00:00Z',
  updated_at: '2026-12-18T12:00:00Z',
};

const message: Message = {
  id: 'm1',
  role: 'user',
  content: 'Hello',
  created_at: '2026-12-18T12:01:00Z',
};

describe('Contract frame parsing', () => {
  test('Should validate Session and Message shapes', () => {
    expect(isSession(session)).toBe(true);
    expect(isSession({ ...session, status: 'unknown' })).toBe(false);
    expect(isSession({ ...session, published_url: 1 })).toBe(false);
    expect(isSession(null)).toBe(false);
    expect(isMessage(message)).toBe(true);
    expect(isMessage({ ...message, role: 'system' })).toBe(false);
    expect(isMessage({ ...message, content: 1 })).toBe(false);
  });

  test('Should parse every server frame type', () => {
    const frames = [
      { type: 'ready', session },
      { type: 'user_message', turn_id: 't1', message, client_message_id: 'c1' },
      { type: 'session', session },
      { type: 'status', session_id: 's1', status: 'generating' },
      { type: 'assistant_delta', turn_id: 't1', text: 'Hel' },
      {
        type: 'assistant_message',
        turn_id: 't1',
        message: { ...message, role: 'assistant', content: 'Hello!' },
      },
      {
        type: 'turn_finished',
        turn_id: 't1',
        finish_reason: 'error',
        error: { code: 'model_error', message: 'Model failed' },
      },
      {
        type: 'published',
        session_id: 's1',
        published_url: 'https://atoms.treezh.com/p/s1/',
        published_at: '2026-12-18T12:05:00Z',
      },
      { type: 'error', code: 'internal_error', message: 'Boom' },
    ];
    for (const frame of frames) {
      expect(parseServerFrame(JSON.stringify(frame))).toEqual(frame);
    }
  });

  test('Should handle optional fields and malformed frames', () => {
    expect(
      parseServerFrameObject({
        type: 'user_message',
        turn_id: 't1',
        message,
      }),
    ).toEqual({ type: 'user_message', turn_id: 't1', message });
    expect(
      parseServerFrameObject({
        type: 'turn_finished',
        turn_id: 't1',
        finish_reason: 'completed',
        error: 'ignored',
      }),
    ).toEqual({
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    expect(
      parseServerFrameObject({ type: 'error', code: 'internal_error' }),
    ).toEqual({ type: 'error', code: 'internal_error', message: '' });

    expect(parseServerFrame('{bad json')).toBeNull();
    expect(parseServerFrame('[]')).toBeNull();
    expect(parseServerFrameObject({ type: 'mystery' })).toBeNull();
    expect(
      parseServerFrameObject({ type: 'status', session_id: 's1', status: 'x' }),
    ).toBeNull();
    expect(
      parseServerFrameObject({ type: 'assistant_delta', turn_id: 't1' }),
    ).toBeNull();
    expect(
      parseServerFrameObject({ type: 'published', session_id: 's1' }),
    ).toBeNull();
    expect(parseServerFrameObject({ type: 'ready', session: {} })).toBeNull();
  });

  test('Should parse live thinking and tool activity frames', () => {
    const frames = [
      { type: 'thinking_delta', turn_id: 't1', step: 1, text: 'Plan ' },
      { type: 'thinking_end', turn_id: 't1', step: 1 },
      {
        type: 'tool_call',
        turn_id: 't1',
        step: 2,
        call_id: 'call-1',
        name: 'read_file',
        // Deliberately truncated raw JSON: arguments is opaque text.
        arguments: '{"path":"src/App.tsx","content":"…[truncated]',
      },
      {
        type: 'tool_result',
        turn_id: 't1',
        step: 2,
        call_id: 'call-1',
        name: 'read_file',
        is_error: false,
        summary: 'Read 42 lines from src/App.tsx',
      },
      {
        type: 'tool_result',
        turn_id: 't1',
        step: 3,
        call_id: 'call-2',
        name: 'build',
        is_error: true,
        summary: 'Command failed with exit code 1',
      },
    ];
    for (const frame of frames) {
      expect(parseServerFrame(JSON.stringify(frame))).toEqual(frame);
    }
  });

  test('Should ignore malformed activity frames', () => {
    // thinking_delta
    expect(
      parseServerFrameObject({
        type: 'thinking_delta',
        turn_id: 't1',
        step: 1,
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_delta',
        turn_id: 't1',
        step: 1,
        text: 42,
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_delta',
        turn_id: 1,
        step: 1,
        text: 'x',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_delta',
        turn_id: 't1',
        step: 1.5,
        text: 'x',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_delta',
        turn_id: 't1',
        step: '1',
        text: 'x',
      }),
    ).toBeNull();

    // thinking_end
    expect(
      parseServerFrameObject({ type: 'thinking_end', turn_id: 't1' }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_end',
        turn_id: 't1',
        step: '1',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_end',
        turn_id: 't1',
        step: Number.NaN,
      }),
    ).toBeNull();

    // tool_call
    expect(
      parseServerFrameObject({
        type: 'tool_call',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_call',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
        arguments: { path: 'src/App.tsx' },
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_call',
        turn_id: 't1',
        step: 1,
        call_id: 7,
        name: 'read_file',
        arguments: '{}',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_call',
        turn_id: 't1',
        step: '1',
        call_id: 'c1',
        name: 'read_file',
        arguments: '{}',
      }),
    ).toBeNull();

    // tool_result
    expect(
      parseServerFrameObject({
        type: 'tool_result',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
        is_error: 'false',
        summary: 'ok',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_result',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
        is_error: 0,
        summary: 'ok',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_result',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
        is_error: false,
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_result',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
        summary: 'ok',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_result',
        turn_id: 't1',
        step: 1.2,
        call_id: 'c1',
        name: 'read_file',
        is_error: false,
        summary: 'ok',
      }),
    ).toBeNull();

    // unknown activity-like types stay ignored
    expect(
      parseServerFrameObject({
        type: 'thinking',
        turn_id: 't1',
        step: 1,
        text: 'x',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_progress',
        turn_id: 't1',
        step: 1,
      }),
    ).toBeNull();
  });
});
