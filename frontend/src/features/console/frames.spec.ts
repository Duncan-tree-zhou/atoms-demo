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
});
