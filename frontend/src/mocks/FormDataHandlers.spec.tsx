import { consoleApi } from '@/features/console/api';
import { ConsoleApiError } from '@/features/console/errors';
import type { NotificationsPutBody } from '@/features/console/types';
import { env } from '@/shared/config/env';
import {
  configureMockAuth,
  makeSession,
  makeSiteDataCollection,
  makeSiteDataRecord,
  makeSiteDataStatsCollection,
  OTHER_SESSION_ID,
  SESSION_ID,
  setMockAuthUser,
} from '@/test/console-test-utils';
import { seedMockSession } from './handlers';

const apiBase = env.API_URL;

function seedDataSession() {
  const session = makeSession({ id: SESSION_ID, title: 'Handler data app' });
  const now = Date.now();
  const recent = new Date(now - 1000).toISOString();
  const threeDaysAgo = new Date(now - 3 * 24 * 60 * 60 * 1000).toISOString();
  seedMockSession({
    session,
    data: {
      collections: [
        makeSiteDataCollection({
          name: 'contact',
          record_count: 0,
          size_bytes: 0,
          updated_at: null,
        }),
        makeSiteDataCollection({
          name: 'submissions',
          record_count: 2,
          size_bytes: 256,
        }),
      ],
      records: [
        makeSiteDataRecord({
          collection: 'submissions',
          line: 1,
          id: 'older',
          submitted_at: threeDaysAgo,
          data: {
            name: 'Liu, "Mei"',
            note: '=SUM(A1)',
            contact: 'collection',
            id: 'dup',
          },
        }),
        makeSiteDataRecord({
          collection: 'submissions',
          line: 2,
          id: 'recent',
          submitted_at: recent,
          data: { name: 'Ada', email: 'ada@example.com' },
        }),
        makeSiteDataRecord({
          collection: 'contact',
          line: 1,
          id: 'contact-1',
          submitted_at: recent,
          data: { name: 'Grace' },
        }),
      ],
    },
  });
  return session;
}

const putBody = (
  overrides: Partial<NotificationsPutBody> = {},
): NotificationsPutBody => ({
  webhooks: [
    { url: 'https://hooks.example.com/aether-submissions', enabled: true },
  ],
  email: { enabled: false, recipients: ['owner@example.com'] },
  ...overrides,
});

describe('MSW form data return handlers', () => {
  test('Should serve derived stats including multiple collections, null latest, 24h/7d windows and failures', async () => {
    seedDataSession();
    const stats = await consoleApi.getSessionDataStats(SESSION_ID);
    expect(stats.session_id).toBe(SESSION_ID);
    expect(stats.total_records).toBe(3);
    expect(stats.total_last_24h).toBe(2);
    expect(stats.total_last_7d).toBe(3);
    expect(stats.last_submitted_at).not.toBeNull();
    const contact = stats.collections.find((item) => item.name === 'contact');
    expect(contact).toMatchObject({
      record_count: 1,
      last_submitted_at: stats.last_submitted_at,
      last_24h: 1,
      last_7d: 1,
    });
    const submissions = stats.collections.find(
      (item) => item.name === 'submissions',
    );
    expect(submissions).toMatchObject({
      record_count: 2,
      size_bytes: 256,
      last_24h: 1,
      last_7d: 2,
    });

    const zeroSession = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Zero stats app',
    });
    seedMockSession({
      session: zeroSession,
      data: {
        stats: {
          total_records: 0,
          total_last_24h: 0,
          total_last_7d: 0,
          last_submitted_at: null,
          collections: [
            makeSiteDataStatsCollection({
              name: 'empty',
              record_count: 0,
              size_bytes: 0,
              last_submitted_at: null,
              last_24h: 0,
              last_7d: 0,
            }),
          ],
        },
      },
    });
    expect(await consoleApi.getSessionDataStats(OTHER_SESSION_ID)).toEqual({
      session_id: OTHER_SESSION_ID,
      total_records: 0,
      total_last_24h: 0,
      total_last_7d: 0,
      last_submitted_at: null,
      collections: [
        {
          name: 'empty',
          record_count: 0,
          size_bytes: 0,
          last_submitted_at: null,
          last_24h: 0,
          last_7d: 0,
        },
      ],
    });

    const failureSession = makeSession({
      id: '33333333-3333-4333-8333-333333333333',
      title: 'Stats failure app',
    });
    seedMockSession({
      session: failureSession,
      data: { stats: { failure: 'internal_error' } },
    });
    await expect(
      consoleApi.getSessionDataStats(failureSession.id),
    ).rejects.toMatchObject({ code: 'internal_error', status: 500 });

    await expect(
      consoleApi.getSessionDataStats('44444444-4444-4444-8444-444444444444'),
    ).rejects.toMatchObject({ code: 'session_not_found', status: 404 });
  });

  test('Should serve CSV exports with BOM, RFC4180 quoting, formula neutralization, filenames and error statuses', async () => {
    seedDataSession();
    const all = await consoleApi.exportSessionDataCsv(SESSION_ID);
    expect(all.filename).toBe('aether-11111111-all.csv');
    const bytes = new Uint8Array(await all.blob.arrayBuffer());
    expect(Array.from(bytes.slice(0, 3))).toEqual([0xef, 0xbb, 0xbf]);
    const text = await all.blob.text();
    expect(text).toContain(
      'collection,id,submitted_at,name,note,contact,data_id,email\r\n',
    );
    expect(text).toContain('"Liu, ""Mei"""');
    expect(text).toContain("'=SUM(A1)");
    expect(text).toContain(',collection,dup,');
    const olderIndex = text.indexOf('older');
    const recentIndex = text.indexOf('recent');
    expect(olderIndex).toBeGreaterThan(0);
    expect(olderIndex).toBeLessThan(recentIndex);
    expect(text.endsWith('\r\n')).toBe(true);

    const filtered = await consoleApi.exportSessionDataCsv(SESSION_ID, {
      collection: 'submissions',
    });
    expect(filtered.filename).toBe('aether-11111111-submissions.csv');
    const filteredText = await filtered.blob.text();
    expect(filteredText).not.toContain('Grace');
    expect(filteredText).toContain('Ada');

    const emptySession = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Empty export app',
    });
    seedMockSession({ session: emptySession });
    const empty = await consoleApi.exportSessionDataCsv(OTHER_SESSION_ID);
    expect(await empty.blob.text()).toBe('collection,id,submitted_at\r\n');

    const invalidResponse = await fetch(
      `${apiBase}/sessions/${SESSION_ID}/data/export.csv?collection=Bad`,
    );
    expect(invalidResponse.status).toBe(400);
    await expect(invalidResponse.json()).resolves.toMatchObject({
      error: { code: 'invalid_request' },
    });

    await expect(
      consoleApi.exportSessionDataCsv('55555555-5555-4555-8555-555555555555'),
    ).rejects.toMatchObject({ code: 'session_not_found', status: 404 });

    const exportFailureSession = makeSession({
      id: '66666666-6666-4666-8666-666666666666',
      title: 'Export failure app',
    });
    seedMockSession({
      session: exportFailureSession,
      data: { exportFailure: 'internal_error' },
    });
    await expect(
      consoleApi.exportSessionDataCsv(exportFailureSession.id),
    ).rejects.toMatchObject({ code: 'internal_error', status: 500 });

    configureMockAuth({ user: null });
    await expect(
      consoleApi.exportSessionDataCsv(SESSION_ID),
    ).rejects.toMatchObject({ code: 'not_authenticated', status: 401 });
    setMockAuthUser({ username: 'fixture-user' });
  });

  test('Should serve notification defaults, saved values including disabled channels, validation and availability errors', async () => {
    const fresh = makeSession({ id: SESSION_ID, title: 'Fresh notify app' });
    seedMockSession({ session: fresh });
    expect(await consoleApi.getSessionNotifications(SESSION_ID)).toEqual({
      session_id: SESSION_ID,
      webhooks: [],
      email: { enabled: false, recipients: [] },
      available: { webhook: true, email: false },
    });

    const saved = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Saved notify app',
    });
    seedMockSession({
      session: saved,
      notifications: {
        webhooks: [{ url: 'https://hooks.example.com/saved', enabled: false }],
        email: {
          enabled: false,
          recipients: ['disabled@example.com'],
        },
        available: { email: false },
      },
    });
    expect(await consoleApi.getSessionNotifications(OTHER_SESSION_ID)).toEqual({
      session_id: OTHER_SESSION_ID,
      webhooks: [{ url: 'https://hooks.example.com/saved', enabled: false }],
      email: { enabled: false, recipients: ['disabled@example.com'] },
      available: { webhook: true, email: false },
    });

    const updated = await consoleApi.updateSessionNotifications(
      OTHER_SESSION_ID,
      putBody({
        webhooks: [{ url: ' https://hooks.example.com/new ', enabled: true }],
      }),
    );
    expect(updated).toMatchObject({
      webhooks: [{ url: 'https://hooks.example.com/new', enabled: true }],
      email: { enabled: false, recipients: ['owner@example.com'] },
      available: { webhook: true, email: false },
    });
    expect(updated).not.toHaveProperty('telegram');
    expect(await consoleApi.getSessionNotifications(OTHER_SESSION_ID)).toEqual(
      updated,
    );

    const legacy = makeSession({
      id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
      title: 'Legacy payload app',
    });
    seedMockSession({
      session: legacy,
      notifications: {
        rawGet: {
          session_id: legacy.id,
          webhooks: [
            { url: 'https://hooks.example.com/legacy', enabled: true },
          ],
          email: { enabled: false, recipients: ['legacy@example.com'] },
          telegram: { enabled: true, chat_ids: ['-100123456789'] },
          available: { webhook: true, email: false, telegram: true },
        },
      },
    });
    const legacyParsed = await consoleApi.getSessionNotifications(legacy.id);
    expect(legacyParsed).toEqual({
      session_id: legacy.id,
      webhooks: [{ url: 'https://hooks.example.com/legacy', enabled: true }],
      email: { enabled: false, recipients: ['legacy@example.com'] },
      available: { webhook: true, email: false },
    });
    expect(legacyParsed).not.toHaveProperty('telegram');
    expect(legacyParsed.available).not.toHaveProperty('telegram');

    const legacyPut = await fetch(
      `${apiBase}/sessions/${legacy.id}/notifications`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...putBody(),
          telegram: { enabled: true, chat_ids: ['-100999'] },
        }),
      },
    );
    expect(legacyPut.status).toBe(200);
    const legacyPutBody = (await legacyPut.json()) as Record<string, unknown>;
    expect(legacyPutBody).not.toHaveProperty('telegram');
    expect(legacyPutBody).toMatchObject({
      session_id: legacy.id,
      webhooks: [
        { url: 'https://hooks.example.com/aether-submissions', enabled: true },
      ],
      email: { enabled: false, recipients: ['owner@example.com'] },
      available: { webhook: true, email: false },
    });

    await expect(
      consoleApi.updateSessionNotifications(
        OTHER_SESSION_ID,
        putBody({
          webhooks: [{ url: 'http://hooks.example.com/a', enabled: true }],
        }),
      ),
    ).rejects.toMatchObject({ code: 'invalid_request', status: 400 });

    await expect(
      consoleApi.updateSessionNotifications(OTHER_SESSION_ID, {
        webhooks: [],
      } as never),
    ).rejects.toMatchObject({ code: 'invalid_request', status: 400 });

    await expect(
      consoleApi.updateSessionNotifications(
        OTHER_SESSION_ID,
        putBody({
          email: { enabled: true, recipients: ['owner@example.com'] },
        }),
      ),
    ).rejects.toMatchObject({
      code: 'notification_channel_unavailable',
      status: 409,
      serverMessage:
        'Email notifications are not configured on this deployment.',
    });

    const deleting = makeSession({
      id: '77777777-7777-4777-8777-777777777777',
      title: 'Deleting notify app',
      status: 'delete_ready',
    });
    seedMockSession({ session: deleting });
    await expect(
      consoleApi.updateSessionNotifications(deleting.id, putBody()),
    ).rejects.toMatchObject({ code: 'session_deleting', status: 409 });

    const failing = makeSession({
      id: '88888888-8888-4888-8888-888888888888',
      title: 'Failing notify app',
    });
    seedMockSession({
      session: failing,
      notifications: { putFailure: 'internal_error' },
    });
    await expect(
      consoleApi.updateSessionNotifications(failing.id, putBody()),
    ).rejects.toMatchObject({ code: 'internal_error', status: 500 });

    const malformed = makeSession({
      id: '99999999-9999-4999-8999-999999999999',
      title: 'Malformed notify app',
    });
    seedMockSession({
      session: malformed,
      notifications: { rawGet: { session_id: 'wrong' } },
    });
    await expect(
      consoleApi.getSessionNotifications(malformed.id),
    ).rejects.toBeInstanceOf(ConsoleApiError);

    await expect(
      consoleApi.getSessionNotifications(
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
      ),
    ).rejects.toMatchObject({ code: 'session_not_found', status: 404 });

    setMockAuthUser(null);
    await expect(
      consoleApi.getSessionNotifications(SESSION_ID),
    ).rejects.toMatchObject({ code: 'not_authenticated', status: 401 });
    setMockAuthUser({ username: 'fixture-user' });
  });
});
