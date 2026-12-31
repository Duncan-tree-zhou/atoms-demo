import { HttpResponse, http } from 'msw';
import type {
  AdminOverviewResponse,
  AdminSessionSummary,
  AdminSessionsSort,
  AdminUserPatchResponse,
  AdminUserSummary,
  UsageSessionsResponse,
} from '@/features/console/admin-types';
import { isSessionStatus } from '@/features/console/types';
import { env } from '@/shared/config/env';
import {
  getMockAccountById,
  getMockAccounts,
  getMockAuthUser,
  requireMockAdmin,
  updateMockAccountRecord,
} from './auth';
import {
  buildMockSessionCsvResponse,
  buildMockSessionDataResponse,
  buildMockSessionMessagesResponse,
  buildMockSessionStatsResponse,
  buildMockSessionTranscriptResponse,
  finalizeMockSessionDeletionByRecord,
  findAnyMockSessionRecord,
  getAllMockSessionRecords,
  getMockAdminRuntimeConfig,
  MOCK_SESSION_TOKEN_LIMIT,
  type MockSessionRecord,
  startMockSessionDeletionByRecord,
  takeUserSessionsOfflineInStore,
} from './sessions';

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const adminHeaders = {
  'Cache-Control': 'no-store',
  'X-Content-Type-Options': 'nosniff',
};

const VALID_SORTS = new Set<AdminSessionsSort>([
  'updated_at_desc',
  'created_at_desc',
  'tokens_desc',
  'media_bytes_desc',
]);

export interface MockAdminRuntimeState {
  overviewOverrides?: {
    hostDiskFreePct?: number | null;
    hostDiskFreeBytes?: number | null;
    hostDiskTotalBytes?: number | null;
    hostDiskMinFreePct?: number;
    mediaBackend?: 'local_fs' | 'aliyun_oss';
    publishBusy?: boolean;
    publishingSessionId?: string | null;
  };
  /** Optional set of session IDs that fail offline teardown on user disable. */
  failedOfflineSessionIds?: string[];
  /** Auto-transition admin staged delete to `delete_ready` on next GET poll. */
  autoReadyAdminDelete?: boolean;
}

let runtimeState: MockAdminRuntimeState = {
  autoReadyAdminDelete: false,
};

export function configureMockAdminRuntime(config: MockAdminRuntimeState = {}) {
  runtimeState = { ...runtimeState, ...config };
}

export function resetMockAdminRuntime() {
  runtimeState = { autoReadyAdminDelete: false };
}

function adminError(status: number, code: string, message: string) {
  return HttpResponse.json(
    { error: { code, message } },
    { status, headers: adminHeaders },
  );
}

function isDeletionStatus(status: MockSessionRecord['session']['status']) {
  return (
    status === 'deleting' ||
    status === 'delete_ready' ||
    status === 'delete_failed'
  );
}

function mediaBytesForRecord(record: MockSessionRecord): number {
  return record.media.assets.reduce(
    (sum, asset) => sum + (asset.status === 'failed' ? 0 : asset.size_bytes),
    0,
  );
}

function toAdminSessionSummary(record: MockSessionRecord): AdminSessionSummary {
  const owner = getMockAccountById(record.owner_id);
  return {
    ...record.session,
    owner_id: record.owner_id,
    owner_username: owner?.username ?? 'unknown',
    owner_is_active: owner?.is_active ?? false,
    route_names: [...record.routeNames],
    total_tokens: record.usage.total_tokens,
    media_count: record.media.assets.length,
    media_bytes: mediaBytesForRecord(record),
    submission_count: record.data.records.length,
  };
}

function toAdminUserSummary(
  account: ReturnType<typeof getMockAccounts>[number],
  records: readonly MockSessionRecord[],
): AdminUserSummary {
  const owned = records.filter((record) => record.owner_id === account.id);
  const totalTokens = owned.reduce(
    (sum, record) => sum + record.usage.total_tokens,
    0,
  );
  return {
    id: account.id,
    username: account.username,
    role: account.role,
    is_active: account.is_active,
    max_retained_sessions: account.max_retained_sessions,
    session_count: owned.length,
    total_tokens: totalTokens,
    last_login_at: account.last_login_at,
    created_at: account.created_at,
    updated_at: account.updated_at,
  };
}

function hasControlChars(value: string): boolean {
  for (const char of value) {
    const code = char.codePointAt(0);
    if (code !== undefined && (code < 0x20 || code === 0x7f)) return true;
  }
  return false;
}

function handleUsageSessionsRequest(request: Request) {
  const denied = requireMockAdmin();
  if (denied) return denied;
  const url = new URL(request.url);
  const ownerIdParam = url.searchParams.get('owner_id');
  if (ownerIdParam !== null && !UUID_PATTERN.test(ownerIdParam)) {
    return adminError(400, 'invalid_request', 'Invalid owner_id UUID.');
  }
  const config = getMockAdminRuntimeConfig();
  const records = getAllMockSessionRecords()
    .filter(
      (record) => ownerIdParam === null || record.owner_id === ownerIdParam,
    )
    .sort((a, b) => {
      const updatedCmp = b.session.updated_at.localeCompare(
        a.session.updated_at,
      );
      if (updatedCmp !== 0) return updatedCmp;
      return b.session.id.localeCompare(a.session.id);
    });
  const sessions = records.map((record) => {
    const owner = getMockAccountById(record.owner_id);
    return {
      ...record.usage,
      session_title: record.session.title,
      owner_id: record.owner_id,
      owner_username: owner?.username ?? 'unknown',
      by_provider: record.usage.by_provider.map((item) => ({ ...item })),
    };
  });
  const response: UsageSessionsResponse = {
    providers: config.providers,
    sessions,
    ...(config.sessionTokenLimit !== null
      ? { session_token_limit: config.sessionTokenLimit }
      : {}),
  };
  return HttpResponse.json(response, { headers: adminHeaders });
}

export const adminOverviewUrl = `${env.API_URL}/admin/overview`;
export const adminUsageSessionsUrl = `${env.API_URL}/admin/usage/sessions`;
export const adminSessionsUrl = `${env.API_URL}/admin/sessions`;
export const adminUsersUrl = `${env.API_URL}/admin/users`;

export const adminHandlers = [
  http.get(`${env.API_URL}/usage/sessions`, ({ request }) =>
    handleUsageSessionsRequest(request),
  ),

  http.get(adminUsageSessionsUrl, ({ request }) =>
    handleUsageSessionsRequest(request),
  ),

  http.get(adminOverviewUrl, () => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const accounts = getMockAccounts();
    const records = getAllMockSessionRecords();
    const overrides = runtimeState.overviewOverrides;
    const config = getMockAdminRuntimeConfig();

    const generatingTurns = records.filter(
      (r) => r.session.status === 'generating',
    ).length;
    const queuedTurns = records.filter(
      (r) => r.session.status === 'queued',
    ).length;
    const publishingSession = records.find(
      (r) => r.session.status === 'publishing',
    );
    const totalTokens = records.reduce((s, r) => s + r.usage.total_tokens, 0);
    const inputTokens = records.reduce((s, r) => s + r.usage.input_tokens, 0);
    const outputTokens = records.reduce((s, r) => s + r.usage.output_tokens, 0);
    const cachedTokens = records.reduce(
      (s, r) => s + r.usage.cached_input_tokens,
      0,
    );
    const requestCount = records.reduce((s, r) => s + r.usage.request_count, 0);
    const mediaAssetCount = records.reduce(
      (s, r) => s + r.media.assets.length,
      0,
    );
    const mediaBytes = records.reduce((s, r) => s + mediaBytesForRecord(r), 0);

    const overview: AdminOverviewResponse = {
      users: {
        total: accounts.length,
        active: accounts.filter((a) => a.is_active).length,
        admins: accounts.filter((a) => a.role === 'admin').length,
        active_admins: accounts.filter((a) => a.role === 'admin' && a.is_active)
          .length,
      },
      sessions: {
        total: records.length,
        published: records.filter(
          (r) =>
            r.session.published_url !== null &&
            !isDeletionStatus(r.session.status),
        ).length,
        deleting: records.filter((r) => isDeletionStatus(r.session.status))
          .length,
        global_limit: 100,
      },
      runtime: {
        generating_turns: generatingTurns,
        queued_turns: queuedTurns,
        max_concurrent_turns: 3,
        publish_busy: overrides?.publishBusy ?? publishingSession !== undefined,
        publishing_session_id:
          overrides?.publishingSessionId !== undefined
            ? overrides.publishingSessionId
            : (publishingSession?.session.id ?? null),
      },
      usage: {
        total_tokens: totalTokens,
        input_tokens: inputTokens,
        output_tokens: outputTokens,
        cached_input_tokens: cachedTokens,
        request_count: requestCount,
        session_token_limit:
          config.sessionTokenLimit ?? MOCK_SESSION_TOKEN_LIMIT,
      },
      storage: {
        host_disk_free_pct:
          overrides?.hostDiskFreePct !== undefined
            ? overrides.hostDiskFreePct
            : 68.4,
        host_disk_free_bytes:
          overrides?.hostDiskFreeBytes !== undefined
            ? overrides.hostDiskFreeBytes
            : 29_360_128_000,
        host_disk_total_bytes:
          overrides?.hostDiskTotalBytes !== undefined
            ? overrides.hostDiskTotalBytes
            : 42_949_672_960,
        host_disk_min_free_pct: overrides?.hostDiskMinFreePct ?? 20.0,
        media_backend: overrides?.mediaBackend ?? 'aliyun_oss',
        media_blob_count: mediaAssetCount,
        media_physical_bytes: mediaBytes,
        media_logical_bytes: mediaBytes,
        media_asset_count: mediaAssetCount,
      },
    };
    return HttpResponse.json(overview, { headers: adminHeaders });
  }),

  http.get(adminSessionsUrl, ({ request }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const url = new URL(request.url);
    const ownerIdParam = url.searchParams.get('owner_id');
    const statusParam = url.searchParams.get('status');
    const qParam = url.searchParams.get('q');
    const sortParam = url.searchParams.get('sort') ?? 'updated_at_desc';

    if (ownerIdParam !== null && !UUID_PATTERN.test(ownerIdParam)) {
      return adminError(400, 'invalid_request', 'Invalid owner_id UUID.');
    }
    if (statusParam !== null && !isSessionStatus(statusParam)) {
      return adminError(400, 'invalid_request', 'Invalid session status.');
    }
    if (
      qParam !== null &&
      (qParam.trim().length > 128 || hasControlChars(qParam))
    ) {
      return adminError(400, 'invalid_request', 'Invalid search query.');
    }
    if (!VALID_SORTS.has(sortParam as AdminSessionsSort)) {
      return adminError(400, 'invalid_request', 'Invalid sort parameter.');
    }

    const q = qParam?.trim().toLowerCase() ?? '';
    let summaries = getAllMockSessionRecords().map(toAdminSessionSummary);
    if (ownerIdParam !== null) {
      summaries = summaries.filter((s) => s.owner_id === ownerIdParam);
    }
    if (statusParam !== null) {
      summaries = summaries.filter((s) => s.status === statusParam);
    }
    if (q !== '') {
      summaries = summaries.filter(
        (s) =>
          s.title.toLowerCase().includes(q) ||
          s.owner_username.toLowerCase().includes(q) ||
          s.id.toLowerCase().includes(q) ||
          s.route_names.some((r) => r.toLowerCase().includes(q)),
      );
    }

    const sortKey = sortParam as AdminSessionsSort;
    summaries.sort((a, b) => {
      let cmp = 0;
      if (sortKey === 'updated_at_desc') {
        cmp = b.updated_at.localeCompare(a.updated_at);
      } else if (sortKey === 'created_at_desc') {
        cmp = b.created_at.localeCompare(a.created_at);
      } else if (sortKey === 'tokens_desc') {
        cmp = b.total_tokens - a.total_tokens;
      } else if (sortKey === 'media_bytes_desc') {
        cmp = b.media_bytes - a.media_bytes;
      }
      return cmp !== 0 ? cmp : b.id.localeCompare(a.id);
    });

    return HttpResponse.json(
      { sessions: summaries, total: summaries.length },
      { headers: adminHeaders },
    );
  }),

  http.get(`${adminSessionsUrl}/:id`, ({ params }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const record = findAnyMockSessionRecord(String(params.id));
    if (!record) {
      return adminError(404, 'session_not_found', 'Session not found.');
    }
    if (
      runtimeState.autoReadyAdminDelete &&
      record.session.status === 'deleting'
    ) {
      record.session.status = 'delete_ready';
      record.session.published_url = null;
      record.session.published_at = null;
    }
    return HttpResponse.json(toAdminSessionSummary(record), {
      headers: adminHeaders,
    });
  }),

  http.get(`${adminSessionsUrl}/:id/messages`, ({ params }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const record = findAnyMockSessionRecord(String(params.id));
    if (!record) {
      return adminError(404, 'session_not_found', 'Session not found.');
    }
    return buildMockSessionMessagesResponse(record);
  }),

  http.get(`${adminSessionsUrl}/:id/transcript.md`, ({ params }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const record = findAnyMockSessionRecord(String(params.id));
    if (!record) {
      return adminError(404, 'session_not_found', 'Session not found.');
    }
    return buildMockSessionTranscriptResponse(record);
  }),

  http.get(`${adminSessionsUrl}/:id/data/stats`, ({ params }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const record = findAnyMockSessionRecord(String(params.id));
    if (!record) {
      return adminError(404, 'session_not_found', 'Session not found.');
    }
    return buildMockSessionStatsResponse(record);
  }),

  http.get(`${adminSessionsUrl}/:id/data/export.csv`, ({ params, request }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const record = findAnyMockSessionRecord(String(params.id));
    if (!record) {
      return adminError(404, 'session_not_found', 'Session not found.');
    }
    return buildMockSessionCsvResponse(record, request);
  }),

  http.get(`${adminSessionsUrl}/:id/data`, ({ params, request }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const record = findAnyMockSessionRecord(String(params.id));
    if (!record) {
      return adminError(404, 'session_not_found', 'Session not found.');
    }
    return buildMockSessionDataResponse(record, request);
  }),

  http.post(`${adminSessionsUrl}/:id/delete`, ({ params }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const record = findAnyMockSessionRecord(String(params.id));
    if (!record) {
      return adminError(404, 'session_not_found', 'Session not found.');
    }
    return startMockSessionDeletionByRecord(record);
  }),

  http.delete(`${adminSessionsUrl}/:id`, ({ params }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const record = findAnyMockSessionRecord(String(params.id));
    if (!record) {
      return adminError(404, 'session_not_found', 'Session not found.');
    }
    return finalizeMockSessionDeletionByRecord(record);
  }),

  http.get(adminUsersUrl, () => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const records = getAllMockSessionRecords();
    const users = getMockAccounts()
      .sort((a, b) => {
        if (a.role !== b.role) return a.role === 'admin' ? -1 : 1;
        const nameCmp = a.username.localeCompare(b.username);
        return nameCmp !== 0 ? nameCmp : a.id.localeCompare(b.id);
      })
      .map((account) => toAdminUserSummary(account, records));
    return HttpResponse.json(
      { users, total: users.length },
      { headers: adminHeaders },
    );
  }),

  http.patch(`${adminUsersUrl}/:userId`, async ({ params, request }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const userId = String(params.userId);
    if (!UUID_PATTERN.test(userId)) {
      return adminError(404, 'user_not_found', 'User not found.');
    }
    const target = getMockAccountById(userId);
    if (!target) {
      return adminError(404, 'user_not_found', 'User not found.');
    }
    let body: unknown;
    try {
      body = JSON.parse(await request.text());
    } catch {
      return adminError(400, 'invalid_request', 'Malformed JSON body.');
    }
    if (typeof body !== 'object' || body === null || Array.isArray(body)) {
      return adminError(400, 'invalid_request', 'Body must be a JSON object.');
    }
    const record = body as Record<string, unknown>;
    const hasIsActive = Object.hasOwn(record, 'is_active');
    const hasQuota = Object.hasOwn(record, 'max_retained_sessions');
    if (!hasIsActive && !hasQuota) {
      return adminError(
        400,
        'invalid_request',
        'At least one mutable field must be supplied.',
      );
    }
    let nextIsActive = target.is_active;
    if (hasIsActive) {
      if (typeof record.is_active !== 'boolean') {
        return adminError(
          400,
          'invalid_request',
          'is_active must be a boolean.',
        );
      }
      nextIsActive = record.is_active;
    }
    let nextQuota = target.max_retained_sessions;
    if (hasQuota) {
      const q = record.max_retained_sessions;
      if (typeof q !== 'number' || !Number.isInteger(q) || q < 1 || q > 100) {
        return adminError(
          400,
          'invalid_request',
          'max_retained_sessions must be an integer between 1 and 100.',
        );
      }
      nextQuota = q;
    }

    const currentUser = getMockAuthUser();
    if (hasIsActive && nextIsActive === false) {
      if (currentUser && target.id === currentUser.id) {
        return adminError(
          409,
          'cannot_disable_self',
          'You cannot disable your own account.',
        );
      }
      const activeAdmins = getMockAccounts().filter(
        (account) => account.role === 'admin' && account.is_active,
      );
      if (
        target.role === 'admin' &&
        target.is_active &&
        activeAdmins.length <= 1
      ) {
        return adminError(
          409,
          'cannot_disable_last_admin',
          'Cannot disable the last active admin account.',
        );
      }
    }

    const now = new Date().toISOString();
    const updated = updateMockAccountRecord(userId, (current) => ({
      ...current,
      is_active: nextIsActive,
      max_retained_sessions: nextQuota,
      updated_at: now,
    }));
    if (!updated) {
      return adminError(404, 'user_not_found', 'User not found.');
    }

    let sitesTakenOffline = 0;
    let failedSessionIds: string[] = [];
    if (hasIsActive && nextIsActive === false) {
      const enforcement = takeUserSessionsOfflineInStore(
        userId,
        new Set(runtimeState.failedOfflineSessionIds ?? []),
      );
      sitesTakenOffline = enforcement.sitesTakenOffline;
      failedSessionIds = enforcement.failedSessionIds;
    }

    const response: AdminUserPatchResponse = {
      user: toAdminUserSummary(updated, getAllMockSessionRecords()),
      offline_enforcement: {
        sites_taken_offline: sitesTakenOffline,
        failed_session_ids: failedSessionIds,
      },
    };
    return HttpResponse.json(response, { headers: adminHeaders });
  }),
];
