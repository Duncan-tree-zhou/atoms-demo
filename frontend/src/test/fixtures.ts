import type { Message, Session } from '@/features/console/types';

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
