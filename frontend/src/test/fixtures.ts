import type { Message, ServerFrame, Session } from '@/features/console/types';

export const SESSION_ID = '11111111-1111-4111-8111-111111111111';
export const OTHER_SESSION_ID = '22222222-2222-4222-8222-222222222222';

export function makeSession(overrides: Partial<Session> = {}): Session {
  return {
    id: SESSION_ID,
    title: 'New session',
    status: 'idle',
    published_url: null,
    published_at: null,
    last_error: null,
    created_at: '2026-12-18T12:00:00Z',
    updated_at: '2026-12-18T12:00:00Z',
    ...overrides,
  };
}

export function makeMessage(
  id: string,
  role: 'user' | 'assistant',
  content: string,
  created_at = '2026-12-18T12:01:00Z',
): Message {
  return { id, role, content, created_at };
}

export const publishedUrl = (id = SESSION_ID) =>
  `https://atoms.treezh.com/p/${id}/`;

export const makeThinkingDelta = (
  overrides: Partial<Extract<ServerFrame, { type: 'thinking_delta' }>> = {},
): Extract<ServerFrame, { type: 'thinking_delta' }> => ({
  type: 'thinking_delta',
  turn_id: 't1',
  step: 1,
  text: '',
  ...overrides,
});

export const makeThinkingEnd = (
  overrides: Partial<Extract<ServerFrame, { type: 'thinking_end' }>> = {},
): Extract<ServerFrame, { type: 'thinking_end' }> => ({
  type: 'thinking_end',
  turn_id: 't1',
  step: 1,
  ...overrides,
});

export const makeToolCall = (
  overrides: Partial<Extract<ServerFrame, { type: 'tool_call' }>> = {},
): Extract<ServerFrame, { type: 'tool_call' }> => ({
  type: 'tool_call',
  turn_id: 't1',
  step: 1,
  call_id: 'call-1',
  name: 'read_file',
  arguments: '{"path":"src/App.tsx"}',
  ...overrides,
});

export const makeToolResult = (
  overrides: Partial<Extract<ServerFrame, { type: 'tool_result' }>> = {},
): Extract<ServerFrame, { type: 'tool_result' }> => ({
  type: 'tool_result',
  turn_id: 't1',
  step: 1,
  call_id: 'call-1',
  name: 'read_file',
  is_error: false,
  summary: 'Read src/App.tsx',
  ...overrides,
});
