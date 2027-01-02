import { HttpResponse, http } from 'msw';
import { ADMIN_USERNAME_PATTERN } from '@/features/auth/password-utils';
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
  deleteMockAccountRecord,
  deleteMockInviteRequestRecord,
  generateMockInviteCode,
  getMockAccountById,
  getMockAccounts,
  getMockAuthUser,
  getMockInviteById,
  getMockInviteRequestById,
  getMockInviteRequests,
  getMockInvites,
  requireMockAdmin,
  seedMockAccount,
  seedMockInvite,
  toAdminInviteRequestSummary,
  toAdminInviteSummary,
  updateMockAccountRecord,
  updateMockInviteRecord,
  updateMockInviteRequestRecord,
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
  /** Optional set of user IDs that return 409 user_has_sessions on DELETE (e.g. media assets). */
  usersWithProtectedAssets?: string[];
  /** Auto-transition admin staged delete to `delete_ready` on next GET poll. */
  autoReadyAdminDelete?: boolean;
  /** Whether mock official SMTP email is configured (default `true`). */
  smtpConfigured?: boolean;
  /** Optional redacted SMTP failure message when approving/resending with send_email. */
  inviteEmailFailure?: string | null;
}

let runtimeState: MockAdminRuntimeState = {
  autoReadyAdminDelete: false,
  smtpConfigured: true,
  inviteEmailFailure: null,
};

export function configureMockAdminRuntime(config: MockAdminRuntimeState = {}) {
  runtimeState = { ...runtimeState, ...config };
}

export function resetMockAdminRuntime() {
  runtimeState = {
    autoReadyAdminDelete: false,
    smtpConfigured: true,
    inviteEmailFailure: null,
  };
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
    lifetime_tokens_used: Math.max(account.lifetime_tokens_used, totalTokens),
    max_total_tokens: account.max_total_tokens,
    invited_by_code_prefix: account.invited_by_code_prefix,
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
export const adminInvitesUrl = `${env.API_URL}/admin/invites`;
export const adminInviteRequestsUrl = `${env.API_URL}/admin/invite-requests`;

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

  http.post(adminUsersUrl, async ({ request }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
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
    if (
      typeof record.username !== 'string' ||
      typeof record.password !== 'string'
    ) {
      return adminError(
        400,
        'invalid_request',
        'username and password are required.',
      );
    }
    const normalizedUsername = record.username.trim().toLowerCase();
    if (!ADMIN_USERNAME_PATTERN.test(normalizedUsername)) {
      return adminError(400, 'invalid_request', 'Invalid username.');
    }
    const passwordLen = [...record.password].length;
    if (passwordLen < 8 || passwordLen > 128 || record.password.trim() === '') {
      return adminError(400, 'invalid_request', 'Invalid password.');
    }
    let role: 'user' | 'admin' = 'user';
    if (Object.hasOwn(record, 'role')) {
      if (record.role !== 'user' && record.role !== 'admin') {
        return adminError(400, 'invalid_request', 'Invalid role.');
      }
      role = record.role;
    }
    let maxRetainedSessions = 10;
    if (Object.hasOwn(record, 'max_retained_sessions')) {
      const q = record.max_retained_sessions;
      if (typeof q !== 'number' || !Number.isInteger(q) || q < 1 || q > 100) {
        return adminError(
          400,
          'invalid_request',
          'max_retained_sessions must be an integer between 1 and 100.',
        );
      }
      maxRetainedSessions = q;
    }
    let maxTotalTokens: number | null = null;
    if (Object.hasOwn(record, 'max_total_tokens')) {
      const cap = record.max_total_tokens;
      if (
        cap !== null &&
        (typeof cap !== 'number' || !Number.isSafeInteger(cap) || cap < 1)
      ) {
        return adminError(
          400,
          'invalid_request',
          'max_total_tokens must be a positive integer or null.',
        );
      }
      maxTotalTokens = cap;
    }
    let isActive = true;
    if (Object.hasOwn(record, 'is_active')) {
      if (typeof record.is_active !== 'boolean') {
        return adminError(
          400,
          'invalid_request',
          'is_active must be a boolean.',
        );
      }
      isActive = record.is_active;
    }
    const duplicate = getMockAccounts().some(
      (account) => account.username.toLowerCase() === normalizedUsername,
    );
    if (duplicate) {
      return adminError(
        409,
        'username_already_exists',
        'A user with this username already exists.',
      );
    }
    const now = new Date().toISOString();
    const created = seedMockAccount({
      id: crypto.randomUUID(),
      username: normalizedUsername,
      password: record.password,
      role,
      is_active: isActive,
      max_retained_sessions: maxRetainedSessions,
      lifetime_tokens_used: 0,
      max_total_tokens: maxTotalTokens,
      invited_by_code_prefix: null,
      last_login_at: null,
      created_at: now,
      updated_at: now,
    });
    return HttpResponse.json(
      { user: toAdminUserSummary(created, getAllMockSessionRecords()) },
      { status: 201, headers: adminHeaders },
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
    const hasRole = Object.hasOwn(record, 'role');
    const hasQuota = Object.hasOwn(record, 'max_retained_sessions');
    const hasMaxTotalTokens = Object.hasOwn(record, 'max_total_tokens');
    if (!hasIsActive && !hasRole && !hasQuota && !hasMaxTotalTokens) {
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
    let nextRole = target.role;
    if (hasRole) {
      if (record.role !== 'user' && record.role !== 'admin') {
        return adminError(400, 'invalid_request', 'Invalid role.');
      }
      nextRole = record.role;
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
    let nextMaxTotalTokens = target.max_total_tokens;
    if (hasMaxTotalTokens) {
      const cap = record.max_total_tokens;
      if (
        cap !== null &&
        (typeof cap !== 'number' || !Number.isSafeInteger(cap) || cap < 1)
      ) {
        return adminError(
          400,
          'invalid_request',
          'max_total_tokens must be a positive integer or null.',
        );
      }
      nextMaxTotalTokens = cap;
    }

    const currentUser = getMockAuthUser();
    if (
      hasIsActive &&
      nextIsActive === false &&
      currentUser &&
      target.id === currentUser.id
    ) {
      return adminError(
        409,
        'cannot_disable_self',
        'You cannot disable your own account.',
      );
    }
    if (
      hasRole &&
      nextRole === 'user' &&
      target.role === 'admin' &&
      currentUser &&
      target.id === currentUser.id
    ) {
      return adminError(
        409,
        'cannot_demote_self',
        'You cannot demote your own admin account.',
      );
    }
    const activeAdmins = getMockAccounts().filter(
      (account) => account.role === 'admin' && account.is_active,
    );
    if (
      hasIsActive &&
      nextIsActive === false &&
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
    if (
      hasRole &&
      nextRole === 'user' &&
      target.role === 'admin' &&
      target.is_active &&
      activeAdmins.length <= 1
    ) {
      return adminError(
        409,
        'cannot_demote_last_admin',
        'Cannot demote the last active admin account.',
      );
    }

    const now = new Date().toISOString();
    const updated = updateMockAccountRecord(userId, (current) => ({
      ...current,
      is_active: nextIsActive,
      role: nextRole,
      max_retained_sessions: nextQuota,
      max_total_tokens: nextMaxTotalTokens,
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

  http.post(
    `${adminUsersUrl}/:userId/reset-password`,
    async ({ params, request }) => {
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
        return adminError(
          400,
          'invalid_request',
          'Body must be a JSON object.',
        );
      }
      const { new_password } = body as { new_password?: unknown };
      const len =
        typeof new_password === 'string' ? [...new_password].length : 0;
      if (
        typeof new_password !== 'string' ||
        len < 8 ||
        len > 128 ||
        new_password.trim() === ''
      ) {
        return adminError(400, 'invalid_request', 'Invalid new_password.');
      }
      const currentUser = getMockAuthUser();
      if (currentUser && target.id === currentUser.id) {
        return adminError(
          409,
          'cannot_reset_own_password',
          'Use Change Password in account settings to update your own password.',
        );
      }
      const now = new Date().toISOString();
      const updated = updateMockAccountRecord(userId, (current) => ({
        ...current,
        password: new_password,
        updated_at: now,
      }));
      if (!updated) {
        return adminError(404, 'user_not_found', 'User not found.');
      }
      return HttpResponse.json(
        { user: toAdminUserSummary(updated, getAllMockSessionRecords()) },
        { headers: adminHeaders },
      );
    },
  ),

  http.post(`${adminUsersUrl}/:userId/revoke-sessions`, ({ params }) => {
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
    const currentUser = getMockAuthUser();
    if (currentUser && target.id === currentUser.id) {
      return adminError(
        409,
        'cannot_revoke_self',
        'Use Sign out to end your own session.',
      );
    }
    const now = new Date().toISOString();
    const updated = updateMockAccountRecord(userId, (current) => ({
      ...current,
      updated_at: now,
    }));
    if (!updated) {
      return adminError(404, 'user_not_found', 'User not found.');
    }
    return HttpResponse.json(
      { user: toAdminUserSummary(updated, getAllMockSessionRecords()) },
      { headers: adminHeaders },
    );
  }),

  http.delete(`${adminUsersUrl}/:userId`, ({ params }) => {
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
    const currentUser = getMockAuthUser();
    if (currentUser && target.id === currentUser.id) {
      return adminError(
        409,
        'cannot_delete_self',
        'You cannot delete your own account.',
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
        'cannot_delete_last_admin',
        'Cannot delete the last active admin account.',
      );
    }
    const hasSessions = getAllMockSessionRecords().some(
      (record) => record.owner_id === userId,
    );
    const hasProtectedAssets = (
      runtimeState.usersWithProtectedAssets ?? []
    ).includes(userId);
    if (hasSessions || hasProtectedAssets) {
      return adminError(
        409,
        'user_has_sessions',
        'Cannot delete a user who still owns sessions or media assets. Delete their sessions first.',
      );
    }
    deleteMockAccountRecord(userId);
    return new HttpResponse(null, { status: 204, headers: adminHeaders });
  }),

  http.get(adminInvitesUrl, () => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const invites = getMockInvites().map(toAdminInviteSummary);
    return HttpResponse.json(
      { invites, total: invites.length },
      { headers: adminHeaders },
    );
  }),

  http.post(adminInvitesUrl, async ({ request }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const text = await request.text();
    let record: Record<string, unknown> = {};
    if (text.trim() !== '') {
      let body: unknown;
      try {
        body = JSON.parse(text);
      } catch {
        return adminError(400, 'invalid_request', 'Malformed JSON body.');
      }
      if (typeof body !== 'object' || body === null || Array.isArray(body)) {
        return adminError(
          400,
          'invalid_request',
          'Body must be a JSON object.',
        );
      }
      record = body as Record<string, unknown>;
    }

    let note = '';
    if (Object.hasOwn(record, 'note')) {
      if (typeof record.note !== 'string') {
        return adminError(400, 'invalid_request', 'note must be a string.');
      }
      const trimmed = record.note.trim();
      if ([...trimmed].length > 200 || hasControlChars(trimmed)) {
        return adminError(400, 'invalid_request', 'Invalid note.');
      }
      note = trimmed;
    }

    let maxUses = 1;
    if (Object.hasOwn(record, 'max_uses')) {
      const m = record.max_uses;
      if (typeof m !== 'number' || !Number.isInteger(m) || m < 1 || m > 1000) {
        return adminError(
          400,
          'invalid_request',
          'max_uses must be an integer between 1 and 1000.',
        );
      }
      maxUses = m;
    }

    let expiresInHours: number | null = 168;
    if (Object.hasOwn(record, 'expires_in_hours')) {
      const h = record.expires_in_hours;
      if (
        h !== null &&
        (typeof h !== 'number' || !Number.isInteger(h) || h < 1 || h > 8760)
      ) {
        return adminError(
          400,
          'invalid_request',
          'expires_in_hours must be an integer between 1 and 8760 or null.',
        );
      }
      expiresInHours = h;
    }

    let defaultMaxRetainedSessions = 3;
    if (Object.hasOwn(record, 'default_max_retained_sessions')) {
      const s = record.default_max_retained_sessions;
      if (typeof s !== 'number' || !Number.isInteger(s) || s < 1 || s > 100) {
        return adminError(
          400,
          'invalid_request',
          'default_max_retained_sessions must be an integer between 1 and 100.',
        );
      }
      defaultMaxRetainedSessions = s;
    }

    let defaultMaxTotalTokens: number | null = 5_000_000;
    if (Object.hasOwn(record, 'default_max_total_tokens')) {
      const t = record.default_max_total_tokens;
      if (
        t !== null &&
        (typeof t !== 'number' || !Number.isSafeInteger(t) || t < 1)
      ) {
        return adminError(
          400,
          'invalid_request',
          'default_max_total_tokens must be a positive integer or null.',
        );
      }
      defaultMaxTotalTokens = t;
    }

    const nowMs = Date.now();
    const nowIso = new Date(nowMs).toISOString();
    const expiresAt =
      expiresInHours === null
        ? null
        : new Date(nowMs + expiresInHours * 3600 * 1000).toISOString();
    const currentUser = getMockAuthUser();
    const code = generateMockInviteCode();
    const created = seedMockInvite({
      id: crypto.randomUUID(),
      code,
      code_prefix: code.slice(0, 10),
      note,
      max_uses: maxUses,
      used_count: 0,
      default_max_retained_sessions: defaultMaxRetainedSessions,
      default_max_total_tokens: defaultMaxTotalTokens,
      expires_at: expiresAt,
      revoked_at: null,
      created_by_username: currentUser?.username ?? null,
      created_at: nowIso,
    });
    return HttpResponse.json(
      {
        invite: toAdminInviteSummary(created),
        code: created.code,
        invite_path: `/register?invite=${created.code}`,
      },
      { status: 201, headers: adminHeaders },
    );
  }),

  http.post(`${adminInvitesUrl}/:inviteId/revoke`, ({ params }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const inviteId = String(params.inviteId);
    if (!UUID_PATTERN.test(inviteId)) {
      return adminError(404, 'invite_not_found', 'Invite code not found.');
    }
    const existing = getMockInviteById(inviteId);
    if (!existing) {
      return adminError(404, 'invite_not_found', 'Invite code not found.');
    }
    const updated = updateMockInviteRecord(inviteId, (current) => ({
      ...current,
      revoked_at: current.revoked_at ?? new Date().toISOString(),
    }));
    if (!updated) {
      return adminError(404, 'invite_not_found', 'Invite code not found.');
    }
    return HttpResponse.json(
      { invite: toAdminInviteSummary(updated) },
      { headers: adminHeaders },
    );
  }),

  http.get(adminInviteRequestsUrl, ({ request }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const url = new URL(request.url);
    const statusParam = url.searchParams.get('status') ?? 'all';
    if (
      statusParam !== 'all' &&
      statusParam !== 'pending' &&
      statusParam !== 'approved' &&
      statusParam !== 'rejected'
    ) {
      return adminError(400, 'invalid_request', 'Invalid status filter.');
    }
    const all = getMockInviteRequests();
    const pendingCount = all.filter((item) => item.status === 'pending').length;
    const statusRank = (status: 'pending' | 'approved' | 'rejected') =>
      status === 'pending' ? 0 : status === 'approved' ? 1 : 2;
    const filtered = (
      statusParam === 'all'
        ? all
        : all.filter((item) => item.status === statusParam)
    )
      .sort((a, b) => {
        if (statusParam === 'all') {
          const rankCmp = statusRank(a.status) - statusRank(b.status);
          if (rankCmp !== 0) return rankCmp;
        }
        const createdCmp = b.created_at.localeCompare(a.created_at);
        return createdCmp !== 0 ? createdCmp : b.id.localeCompare(a.id);
      })
      .map(toAdminInviteRequestSummary);

    return HttpResponse.json(
      {
        requests: filtered,
        total: filtered.length,
        pending_count: pendingCount,
        smtp_configured: runtimeState.smtpConfigured ?? true,
      },
      { headers: adminHeaders },
    );
  }),

  http.post(
    `${adminInviteRequestsUrl}/:requestId/approve`,
    async ({ params, request }) => {
      const denied = requireMockAdmin();
      if (denied) return denied;
      const requestId = String(params.requestId);
      if (!UUID_PATTERN.test(requestId)) {
        return adminError(
          404,
          'invite_request_not_found',
          'Invite request not found.',
        );
      }
      const text = await request.text();
      let record: Record<string, unknown> = {};
      if (text.trim() !== '') {
        let body: unknown;
        try {
          body = JSON.parse(text);
        } catch {
          return adminError(400, 'invalid_request', 'Malformed JSON body.');
        }
        if (typeof body !== 'object' || body === null || Array.isArray(body)) {
          return adminError(
            400,
            'invalid_request',
            'Body must be a JSON object.',
          );
        }
        record = body as Record<string, unknown>;
      }

      let maxRetainedSessions = 3;
      if (Object.hasOwn(record, 'max_retained_sessions')) {
        const s = record.max_retained_sessions;
        if (typeof s !== 'number' || !Number.isInteger(s) || s < 1 || s > 100) {
          return adminError(
            400,
            'invalid_request',
            'max_retained_sessions must be an integer between 1 and 100.',
          );
        }
        maxRetainedSessions = s;
      }

      let maxTotalTokens: number | null = 5_000_000;
      if (Object.hasOwn(record, 'max_total_tokens')) {
        const t = record.max_total_tokens;
        if (
          t !== null &&
          (typeof t !== 'number' || !Number.isSafeInteger(t) || t < 1)
        ) {
          return adminError(
            400,
            'invalid_request',
            'max_total_tokens must be a positive integer or null.',
          );
        }
        maxTotalTokens = t;
      }

      let expiresInDays: number | null = 7;
      if (Object.hasOwn(record, 'expires_in_days')) {
        const d = record.expires_in_days;
        if (
          d !== null &&
          (typeof d !== 'number' || !Number.isInteger(d) || d < 1 || d > 365)
        ) {
          return adminError(
            400,
            'invalid_request',
            'expires_in_days must be an integer between 1 and 365 or null.',
          );
        }
        expiresInDays = d;
      }

      let adminNote: string | null = null;
      if (Object.hasOwn(record, 'admin_note')) {
        const n = record.admin_note;
        if (n !== null) {
          if (typeof n !== 'string') {
            return adminError(
              400,
              'invalid_request',
              'admin_note must be a string or null.',
            );
          }
          const trimmed = n.trim();
          if ([...trimmed].length > 300 || hasControlChars(trimmed)) {
            return adminError(400, 'invalid_request', 'Invalid admin_note.');
          }
          adminNote = trimmed === '' ? null : trimmed;
        }
      }

      let sendEmail = true;
      if (Object.hasOwn(record, 'send_email')) {
        if (typeof record.send_email !== 'boolean') {
          return adminError(
            400,
            'invalid_request',
            'send_email must be a boolean.',
          );
        }
        sendEmail = record.send_email;
      }

      const existing = getMockInviteRequestById(requestId);
      if (!existing) {
        return adminError(
          404,
          'invite_request_not_found',
          'Invite request not found.',
        );
      }
      if (existing.status !== 'pending') {
        return adminError(
          409,
          'request_already_reviewed',
          'This invite request has already been reviewed.',
        );
      }

      const nowMs = Date.now();
      const nowIso = new Date(nowMs).toISOString();
      const expiresAt =
        expiresInDays === null
          ? null
          : new Date(nowMs + expiresInDays * 86_400_000).toISOString();
      const currentUser = getMockAuthUser();
      const code = generateMockInviteCode();
      const inviteNoteRaw =
        adminNote ?? `Invite request: ${existing.applicant_name}`;
      const inviteNote = [...inviteNoteRaw].slice(0, 200).join('');
      const createdInvite = seedMockInvite({
        id: crypto.randomUUID(),
        code,
        code_prefix: code.slice(0, 10),
        note: inviteNote,
        max_uses: 1,
        used_count: 0,
        default_max_retained_sessions: maxRetainedSessions,
        default_max_total_tokens: maxTotalTokens,
        expires_at: expiresAt,
        revoked_at: null,
        created_by_username: currentUser?.username ?? null,
        created_at: nowIso,
      });

      const smtpConfigured = runtimeState.smtpConfigured ?? true;
      let emailSent = false;
      let emailDeliveryStatus: 'not_sent' | 'sent' | 'failed' = 'not_sent';
      let emailSentAt: string | null = null;
      let emailError: string | null = null;

      if (sendEmail) {
        if (!smtpConfigured) {
          emailDeliveryStatus = 'failed';
          emailError =
            'Official email (SMTP) is not configured on this deployment.';
        } else if (runtimeState.inviteEmailFailure) {
          emailDeliveryStatus = 'failed';
          emailError = runtimeState.inviteEmailFailure;
        } else {
          emailSent = true;
          emailDeliveryStatus = 'sent';
          emailSentAt = nowIso;
          emailError = null;
        }
      }

      const updatedRequest = updateMockInviteRequestRecord(
        requestId,
        (current) => ({
          ...current,
          status: 'approved',
          admin_note: adminNote,
          issued_invite_id: createdInvite.id,
          email_delivery_status: emailDeliveryStatus,
          email_sent_at: emailSentAt,
          email_error: emailError,
          reviewed_by_username: currentUser?.username ?? null,
          reviewed_at: nowIso,
          updated_at: nowIso,
        }),
      );
      if (!updatedRequest) {
        return adminError(
          404,
          'invite_request_not_found',
          'Invite request not found.',
        );
      }

      const origin =
        typeof window !== 'undefined' && window.location?.origin
          ? window.location.origin
          : 'https://aether.treezh.com';
      return HttpResponse.json(
        {
          request: toAdminInviteRequestSummary(updatedRequest),
          invite: toAdminInviteSummary(createdInvite),
          code: createdInvite.code,
          invite_url: `${origin}/register?invite=${createdInvite.code}`,
          email_sent: emailSent,
          email_error: emailError,
        },
        { headers: adminHeaders },
      );
    },
  ),

  http.post(
    `${adminInviteRequestsUrl}/:requestId/resend`,
    async ({ params, request }) => {
      const denied = requireMockAdmin();
      if (denied) return denied;
      const requestId = String(params.requestId);
      if (!UUID_PATTERN.test(requestId)) {
        return adminError(
          404,
          'invite_request_not_found',
          'Invite request not found.',
        );
      }
      const text = await request.text();
      let record: Record<string, unknown> = {};
      if (text.trim() !== '') {
        let body: unknown;
        try {
          body = JSON.parse(text);
        } catch {
          return adminError(400, 'invalid_request', 'Malformed JSON body.');
        }
        if (typeof body !== 'object' || body === null || Array.isArray(body)) {
          return adminError(
            400,
            'invalid_request',
            'Body must be a JSON object.',
          );
        }
        record = body as Record<string, unknown>;
      }

      const hasExpiresInDays = Object.hasOwn(record, 'expires_in_days');
      let expiresInDays: number | null | undefined;
      if (hasExpiresInDays) {
        const d = record.expires_in_days;
        if (
          d !== null &&
          (typeof d !== 'number' || !Number.isInteger(d) || d < 1 || d > 365)
        ) {
          return adminError(
            400,
            'invalid_request',
            'expires_in_days must be an integer between 1 and 365 or null.',
          );
        }
        expiresInDays = d;
      }

      const existing = getMockInviteRequestById(requestId);
      if (!existing) {
        return adminError(
          404,
          'invite_request_not_found',
          'Invite request not found.',
        );
      }
      if (existing.status !== 'approved') {
        return adminError(
          409,
          'request_not_approved',
          'Only approved invite requests can be resent.',
        );
      }
      if (existing.email_delivery_status === 'sending') {
        return adminError(
          409,
          'email_send_in_progress',
          'An email delivery is already in progress for this request.',
        );
      }

      const oldInvite =
        existing.issued_invite_id !== null
          ? getMockInviteById(existing.issued_invite_id)
          : undefined;
      if (oldInvite && oldInvite.used_count > 0) {
        return adminError(
          409,
          'invite_already_used',
          'The issued invite code has already been used to register an account.',
        );
      }

      const nowMs = Date.now();
      const nowIso = new Date(nowMs).toISOString();
      if (oldInvite && oldInvite.revoked_at === null) {
        updateMockInviteRecord(oldInvite.id, (current) => ({
          ...current,
          revoked_at: nowIso,
        }));
      }

      const effectiveDays = hasExpiresInDays
        ? (expiresInDays ?? null)
        : oldInvite?.expires_at === null
          ? null
          : 7;
      const expiresAt =
        effectiveDays === null
          ? null
          : new Date(nowMs + effectiveDays * 86_400_000).toISOString();
      const currentUser = getMockAuthUser();
      const code = generateMockInviteCode();
      const fallbackNote = [
        ...(existing.admin_note ??
          `Invite request: ${existing.applicant_name}`),
      ]
        .slice(0, 200)
        .join('');
      const createdInvite = seedMockInvite({
        id: crypto.randomUUID(),
        code,
        code_prefix: code.slice(0, 10),
        note: oldInvite?.note ?? fallbackNote,
        max_uses: 1,
        used_count: 0,
        default_max_retained_sessions:
          oldInvite?.default_max_retained_sessions ?? 3,
        default_max_total_tokens:
          oldInvite !== undefined
            ? oldInvite.default_max_total_tokens
            : 5_000_000,
        expires_at: expiresAt,
        revoked_at: null,
        created_by_username: currentUser?.username ?? null,
        created_at: nowIso,
      });

      const smtpConfigured = runtimeState.smtpConfigured ?? true;
      let emailSent = false;
      let emailDeliveryStatus: 'sent' | 'failed' = 'sent';
      let emailSentAt: string | null = nowIso;
      let emailError: string | null = null;
      if (!smtpConfigured) {
        emailDeliveryStatus = 'failed';
        emailSentAt = null;
        emailError =
          'Official email (SMTP) is not configured on this deployment.';
      } else if (runtimeState.inviteEmailFailure) {
        emailDeliveryStatus = 'failed';
        emailSentAt = null;
        emailError = runtimeState.inviteEmailFailure;
      } else {
        emailSent = true;
      }

      const updatedRequest = updateMockInviteRequestRecord(
        requestId,
        (current) => ({
          ...current,
          issued_invite_id: createdInvite.id,
          email_delivery_status: emailDeliveryStatus,
          email_sent_at: emailSentAt,
          email_error: emailError,
          updated_at: nowIso,
        }),
      );
      if (!updatedRequest) {
        return adminError(
          404,
          'invite_request_not_found',
          'Invite request not found.',
        );
      }

      const origin =
        typeof window !== 'undefined' && window.location?.origin
          ? window.location.origin
          : 'https://aether.treezh.com';
      return HttpResponse.json(
        {
          request: toAdminInviteRequestSummary(updatedRequest),
          invite: toAdminInviteSummary(createdInvite),
          code: createdInvite.code,
          invite_url: `${origin}/register?invite=${createdInvite.code}`,
          email_sent: emailSent,
          email_error: emailError,
        },
        { headers: adminHeaders },
      );
    },
  ),

  http.post(
    `${adminInviteRequestsUrl}/:requestId/reject`,
    async ({ params, request }) => {
      const denied = requireMockAdmin();
      if (denied) return denied;
      const requestId = String(params.requestId);
      if (!UUID_PATTERN.test(requestId)) {
        return adminError(
          404,
          'invite_request_not_found',
          'Invite request not found.',
        );
      }
      const text = await request.text();
      let record: Record<string, unknown> = {};
      if (text.trim() !== '') {
        let body: unknown;
        try {
          body = JSON.parse(text);
        } catch {
          return adminError(400, 'invalid_request', 'Malformed JSON body.');
        }
        if (typeof body !== 'object' || body === null || Array.isArray(body)) {
          return adminError(
            400,
            'invalid_request',
            'Body must be a JSON object.',
          );
        }
        record = body as Record<string, unknown>;
      }

      let adminNote: string | null = null;
      if (Object.hasOwn(record, 'admin_note')) {
        const n = record.admin_note;
        if (n !== null) {
          if (typeof n !== 'string') {
            return adminError(
              400,
              'invalid_request',
              'admin_note must be a string or null.',
            );
          }
          const trimmed = n.trim();
          if ([...trimmed].length > 300 || hasControlChars(trimmed)) {
            return adminError(400, 'invalid_request', 'Invalid admin_note.');
          }
          adminNote = trimmed === '' ? null : trimmed;
        }
      }

      const existing = getMockInviteRequestById(requestId);
      if (!existing) {
        return adminError(
          404,
          'invite_request_not_found',
          'Invite request not found.',
        );
      }
      if (existing.status !== 'pending') {
        return adminError(
          409,
          'request_already_reviewed',
          'This invite request has already been reviewed.',
        );
      }

      const nowIso = new Date().toISOString();
      const currentUser = getMockAuthUser();
      const updated = updateMockInviteRequestRecord(requestId, (current) => ({
        ...current,
        status: 'rejected',
        admin_note: adminNote,
        reviewed_by_username: currentUser?.username ?? null,
        reviewed_at: nowIso,
        updated_at: nowIso,
      }));
      if (!updated) {
        return adminError(
          404,
          'invite_request_not_found',
          'Invite request not found.',
        );
      }
      return HttpResponse.json(
        { request: toAdminInviteRequestSummary(updated) },
        { headers: adminHeaders },
      );
    },
  ),

  http.delete(`${adminInviteRequestsUrl}/:requestId`, ({ params }) => {
    const denied = requireMockAdmin();
    if (denied) return denied;
    const requestId = String(params.requestId);
    if (!UUID_PATTERN.test(requestId)) {
      return adminError(
        404,
        'invite_request_not_found',
        'Invite request not found.',
      );
    }
    const existing = getMockInviteRequestById(requestId);
    if (!existing) {
      return adminError(
        404,
        'invite_request_not_found',
        'Invite request not found.',
      );
    }
    if (existing.email_delivery_status === 'sending') {
      return adminError(
        409,
        'email_send_in_progress',
        'An email delivery is already in progress for this request.',
      );
    }
    deleteMockInviteRequestRecord(requestId);
    return new HttpResponse(null, { status: 204, headers: adminHeaders });
  }),
];
