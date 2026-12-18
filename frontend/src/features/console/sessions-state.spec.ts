import {
  isOlderSessionSnapshot,
  mergeSessionLists,
  patchSessionPublished,
  patchSessionStatus,
  sessionEquals,
  sortSessionsByUpdatedAt,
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
  test('Should insert and update sessions in updated_at descending order', () => {
    const older = session('a', { updated_at: '2026-12-18T12:00:00Z' });
    const newer = session('b', { updated_at: '2026-12-18T12:05:00Z' });
    const sorted = upsertSession([older], newer);
    expect(sorted.map((item) => item.id)).toEqual(['b', 'a']);

    const updated = {
      ...older,
      title: 'Updated',
      updated_at: '2026-12-18T12:10:00Z',
    };
    const merged = upsertSession(sorted, updated);
    expect(merged.map((item) => item.id)).toEqual(['a', 'b']);
    expect(merged[0]?.title).toBe('Updated');

    expect(upsertSession(merged, updated)).toBe(merged);
    expect(sessionEquals(updated, merged[0] as Session)).toBe(true);
  });

  test('Should ignore an older snapshot in upsertSession', () => {
    const current = session('a', {
      title: 'Newer',
      status: 'idle',
      updated_at: '2026-12-18T12:10:00Z',
    });
    const stale = session('a', {
      title: 'Older',
      status: 'generating',
      updated_at: '2026-12-18T12:00:00Z',
    });
    expect(upsertSession([current], stale)).toEqual([current]);
    expect(isOlderSessionSnapshot(current, stale)).toBe(true);
    expect(isOlderSessionSnapshot(stale, current)).toBe(false);
    expect(isOlderSessionSnapshot(current, { ...stale, id: 'other' })).toBe(
      false,
    );
  });

  test('Should sort sessions by updated_at descending with stable ties', () => {
    const a = session('a', { updated_at: '2026-12-18T12:00:00Z' });
    const b = session('b', { updated_at: '2026-12-18T12:05:00Z' });
    const c = session('c', { updated_at: '2026-12-18T12:02:00Z' });
    const d = session('d', { updated_at: '2026-12-18T12:02:00Z' });
    expect(
      sortSessionsByUpdatedAt([a, c, b, d]).map((item) => item.id),
    ).toEqual(['b', 'c', 'd', 'a']);

    const invalidA = session('x', { updated_at: 'not-a-date' });
    const invalidB = session('y', { updated_at: 'not-a-date' });
    expect(sortSessionsByUpdatedAt([invalidA, invalidB])).toHaveLength(2);
  });

  test('Should merge server lists without regressing newer local WS patches', () => {
    const localA = session('a', {
      title: 'Updated A',
      status: 'idle',
      updated_at: '2026-12-18T12:10:00Z',
    });
    const localB = session('b', {
      title: 'Local B',
      status: 'publishing',
      updated_at: '2026-12-18T12:05:00Z',
    });
    const localMissing = session('local-only', {
      updated_at: '2026-12-18T12:08:00Z',
    });
    const serverAStale = session('a', {
      title: 'Old A',
      status: 'generating',
      updated_at: '2026-12-18T12:00:00Z',
    });
    const serverBNewer = session('b', {
      title: 'Server B newer',
      status: 'idle',
      updated_at: '2026-12-18T12:07:00Z',
    });
    const serverNew = session('server-only', {
      updated_at: '2026-12-18T12:06:00Z',
    });

    const merged = mergeSessionLists(
      [localA, localMissing, localB],
      [serverAStale, serverBNewer, serverNew],
    );
    expect(merged.map((item) => item.id)).toEqual([
      'a',
      'local-only',
      'b',
      'server-only',
    ]);
    expect(merged[0]?.title).toBe('Updated A');
    expect(merged[2]?.title).toBe('Server B newer');

    const equalServer = session('a', {
      title: 'Same timestamp server',
      status: 'failed',
      updated_at: '2026-12-18T12:10:00Z',
    });
    const mergedEqual = mergeSessionLists([localA], [equalServer]);
    expect(mergedEqual[0]?.title).toBe('Updated A');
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
