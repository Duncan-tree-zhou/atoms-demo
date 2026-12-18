import {
  patchSessionPublished,
  patchSessionStatus,
  sessionEquals,
  upsertSession,
} from './sessions-state';
import type { Session } from './types';

const session = (id: string, overrides: Partial<Session> = {}): Session => ({
  id,
  title: `Session ${id}`,
  status: 'idle',
  published_url: null,
  published_at: null,
  last_error: null,
  created_at: '2026-12-18T12:00:00Z',
  updated_at: '2026-12-18T12:00:00Z',
  ...overrides,
});

describe('Session list helpers', () => {
  test('Should prepend new sessions and update existing ones in place', () => {
    const first = session('a');
    const second = session('b');
    const added = upsertSession([first], second);
    expect(added.map((item) => item.id)).toEqual(['b', 'a']);

    const updated = { ...second, title: 'Updated' };
    const merged = upsertSession(added, updated);
    expect(merged.map((item) => item.id)).toEqual(['b', 'a']);
    expect(merged[0]?.title).toBe('Updated');

    expect(upsertSession(merged, updated)).toBe(merged);
    expect(sessionEquals(updated, merged[0] as Session)).toBe(true);
  });

  test('Should patch status only when the session exists and changes', () => {
    const sessions = [session('a'), session('b')];
    const patched = patchSessionStatus(sessions, 'b', 'generating');
    expect(patched[1]?.status).toBe('generating');
    expect(patched[0]).toBe(sessions[0]);
    expect(patchSessionStatus(sessions, 'b', 'idle')).toBe(sessions);
    expect(patchSessionStatus(sessions, 'missing', 'failed')).toBe(sessions);
  });

  test('Should patch published fields only when they change', () => {
    const sessions = [session('a')];
    const patched = patchSessionPublished(
      sessions,
      'a',
      'https://atoms.treezh.com/p/a/',
      '2026-12-18T12:05:00Z',
    );
    expect(patched[0]).toMatchObject({
      published_url: 'https://atoms.treezh.com/p/a/',
      published_at: '2026-12-18T12:05:00Z',
    });
    expect(
      patchSessionPublished(
        patched,
        'a',
        'https://atoms.treezh.com/p/a/',
        '2026-12-18T12:05:00Z',
      ),
    ).toBe(patched);
    expect(
      patchSessionPublished(
        sessions,
        'missing',
        'https://atoms.treezh.com/p/x/',
        '2026-12-18T12:05:00Z',
      ),
    ).toBe(sessions);
  });
});
