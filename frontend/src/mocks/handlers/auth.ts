import { HttpResponse, http } from 'msw';
import type {
  AuthRole,
  AuthUser,
  RegistrationMode,
} from '@/features/auth/auth-api';
import {
  isValidInviteRequestEmail,
  isValidInviteRequestName,
  isValidInviteRequestReason,
  normalizeInviteRequestEmail,
  normalizeInviteRequestReason,
} from '@/features/auth/invite-request-utils';
import { ADMIN_USERNAME_PATTERN } from '@/features/auth/password-utils';
import type {
  AdminInviteEmailDeliveryStatus,
  AdminInviteRequestStatus,
  AdminInviteRequestSummary,
  AdminInviteStatus,
  AdminInviteSummary,
} from '@/features/console/admin-types';
import { env } from '@/shared/config/env';
import { buildApiUrl } from '@/shared/helpers/api-url';

export interface MockAuthUser {
  id?: string;
  username: string;
  role?: AuthRole;
  lifetime_tokens_used?: number;
  max_total_tokens?: number | null;
}

export interface MockAccountRecord {
  id: string;
  username: string;
  password: string;
  role: AuthRole;
  is_active: boolean;
  max_retained_sessions: number;
  lifetime_tokens_used: number;
  max_total_tokens: number | null;
  invited_by_code_prefix: string | null;
  last_login_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface MockInviteRecord {
  id: string;
  code: string;
  code_prefix: string;
  note: string;
  max_uses: number;
  used_count: number;
  default_max_retained_sessions: number;
  default_max_total_tokens: number | null;
  expires_at: string | null;
  revoked_at: string | null;
  created_by_username: string | null;
  created_at: string;
}

export interface MockInviteRequestRecord {
  id: string;
  applicant_name: string;
  email: string;
  reason: string;
  status: AdminInviteRequestStatus;
  admin_note: string | null;
  issued_invite_id: string | null;
  email_delivery_status: AdminInviteEmailDeliveryStatus;
  email_sent_at: string | null;
  email_error: string | null;
  reviewed_by_username: string | null;
  reviewed_at: string | null;
  created_at: string;
  updated_at: string;
}

export type MockAuthMeFailure =
  'none' | 'unauthorized' | 'unavailable' | 'internal' | 'network';

export type MockAuthLoginFailure =
  | 'none'
  | 'invalid_request'
  | 'rate_limited'
  | 'unavailable'
  | 'internal'
  | 'network';

export type MockAuthLogoutFailure =
  'none' | 'unauthorized' | 'unavailable' | 'internal' | 'network';

export type MockAuthChangePasswordFailure =
  | 'none'
  | 'unauthorized'
  | 'rate_limited'
  | 'unavailable'
  | 'internal'
  | 'network';

export type MockAuthRegisterFailure =
  | 'none'
  | 'rate_limited'
  | 'capacity_reached'
  | 'unavailable'
  | 'internal'
  | 'network';

export type MockAuthInviteRequestFailure =
  | 'none'
  | 'rate_limited'
  | 'queue_full'
  | 'unavailable'
  | 'internal'
  | 'network';

export const MOCK_FIXTURE_PASSWORD = 'fixture-pass-123';
export const MOCK_USER_ID = '2c5f9b8a-7e4d-4c1b-9a0f-3e6d8c1b2a4f';
export const MOCK_ADMIN_ID = '1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d';

export const MOCK_FIXTURE_USER: AuthUser = {
  id: MOCK_USER_ID,
  username: 'fixture-user',
  role: 'user',
};

export const MOCK_ADMIN_USER: AuthUser = {
  id: MOCK_ADMIN_ID,
  username: 'mock-admin',
  role: 'admin',
};

export interface MockAuthConfig {
  /** Current signed-in user fixture; `null` makes the mock unauthenticated. */
  user?: MockAuthUser | null;
  /** Non-secret fixture password override for the active/default mock account. */
  password?: string;
  meFailure?: MockAuthMeFailure;
  loginFailure?: MockAuthLoginFailure;
  logoutFailure?: MockAuthLogoutFailure;
  changePasswordFailure?: MockAuthChangePasswordFailure;
  registerFailure?: MockAuthRegisterFailure;
  inviteRequestFailure?: MockAuthInviteRequestFailure;
  registrationMode?: RegistrationMode;
  maxTotalUsers?: number;
  maxPendingInviteRequests?: number;
  retryAfterSeconds?: number;
}

const noStoreHeaders = {
  'Cache-Control': 'no-store',
  'X-Content-Type-Options': 'nosniff',
};

function defaultAccounts(): Map<string, MockAccountRecord> {
  const accounts = new Map<string, MockAccountRecord>();
  accounts.set(MOCK_ADMIN_ID, {
    id: MOCK_ADMIN_ID,
    username: 'mock-admin',
    password: MOCK_FIXTURE_PASSWORD,
    role: 'admin',
    is_active: true,
    max_retained_sessions: 20,
    lifetime_tokens_used: 0,
    max_total_tokens: null,
    invited_by_code_prefix: null,
    last_login_at: '2026-12-31T10:30:00Z',
    created_at: '2026-12-31T08:00:00Z',
    updated_at: '2026-12-31T10:30:00Z',
  });
  accounts.set(MOCK_USER_ID, {
    id: MOCK_USER_ID,
    username: 'fixture-user',
    password: MOCK_FIXTURE_PASSWORD,
    role: 'user',
    is_active: true,
    max_retained_sessions: 10,
    lifetime_tokens_used: 0,
    max_total_tokens: null,
    invited_by_code_prefix: null,
    last_login_at: '2026-12-31T10:15:00Z',
    created_at: '2026-12-31T08:00:00Z',
    updated_at: '2026-12-31T10:15:00Z',
  });
  return accounts;
}

let accounts = defaultAccounts();
let invites = new Map<string, MockInviteRecord>();
let inviteRequests = new Map<string, MockInviteRequestRecord>();
let sessionUser: AuthUser | null = { ...MOCK_FIXTURE_USER };
let meFailure: MockAuthMeFailure = 'none';
let loginFailure: MockAuthLoginFailure = 'none';
let logoutFailure: MockAuthLogoutFailure = 'none';
let changePasswordFailure: MockAuthChangePasswordFailure = 'none';
let registerFailure: MockAuthRegisterFailure = 'none';
let inviteRequestFailure: MockAuthInviteRequestFailure = 'none';
let registrationMode: RegistrationMode = 'invite_only';
let maxTotalUsers = 200;
let maxPendingInviteRequests = 200;
let retryAfterSeconds = 60;

export const authMeUrl = buildApiUrl(env.API_URL, '/auth/me');
export const authLoginUrl = buildApiUrl(env.API_URL, '/auth/login');
export const authLogoutUrl = buildApiUrl(env.API_URL, '/auth/logout');
export const authChangePasswordUrl = buildApiUrl(
  env.API_URL,
  '/auth/change-password',
);
export const authRegistrationConfigUrl = buildApiUrl(
  env.API_URL,
  '/auth/registration-config',
);
export const authRegisterUrl = buildApiUrl(env.API_URL, '/auth/register');
export const authInviteRequestsUrl = buildApiUrl(
  env.API_URL,
  '/auth/invite-requests',
);

const INVITE_CODE_ALPHABET = '23456789ABCDEFGHJKMNPQRSTVWXYZ';
let mockInviteCounter = 0;

export function generateMockInviteCode(): string {
  mockInviteCounter += 1;
  const groups: string[] = [];
  let seed = mockInviteCounter * 7919 + 104_729;
  for (let g = 0; g < 4; g += 1) {
    let chunk = '';
    for (let i = 0; i < 5; i += 1) {
      seed = (seed * 1_103_515_245 + 12_345) % 0x7f_ff_ff_ff;
      chunk += INVITE_CODE_ALPHABET[seed % INVITE_CODE_ALPHABET.length] ?? 'A';
    }
    groups.push(chunk);
  }
  return `AETH-${groups.join('-')}`;
}

export function computeMockInviteStatus(
  invite: MockInviteRecord,
  nowMs = Date.now(),
): AdminInviteStatus {
  if (invite.revoked_at !== null) return 'revoked';
  if (invite.used_count >= invite.max_uses) return 'exhausted';
  if (invite.expires_at !== null) {
    const expiresMs = Date.parse(invite.expires_at);
    if (!Number.isNaN(expiresMs) && expiresMs <= nowMs) return 'expired';
  }
  return 'active';
}

export function toAdminInviteSummary(
  invite: MockInviteRecord,
): AdminInviteSummary {
  return {
    id: invite.id,
    code_prefix: invite.code_prefix,
    note: invite.note,
    status: computeMockInviteStatus(invite),
    max_uses: invite.max_uses,
    used_count: invite.used_count,
    default_max_retained_sessions: invite.default_max_retained_sessions,
    default_max_total_tokens: invite.default_max_total_tokens,
    expires_at: invite.expires_at,
    revoked_at: invite.revoked_at,
    created_by_username: invite.created_by_username,
    created_at: invite.created_at,
  };
}

export function seedMockInvite(
  seed: Partial<MockInviteRecord> & { id?: string; code?: string } = {},
): MockInviteRecord {
  const code = (seed.code ?? generateMockInviteCode()).trim().toUpperCase();
  const id = seed.id ?? crypto.randomUUID();
  const existing = invites.get(id);
  const record: MockInviteRecord = {
    id,
    code,
    code_prefix: seed.code_prefix ?? code.slice(0, 10),
    note: seed.note ?? existing?.note ?? '',
    max_uses: seed.max_uses ?? existing?.max_uses ?? 1,
    used_count: seed.used_count ?? existing?.used_count ?? 0,
    default_max_retained_sessions:
      seed.default_max_retained_sessions ??
      existing?.default_max_retained_sessions ??
      3,
    default_max_total_tokens:
      seed.default_max_total_tokens !== undefined
        ? seed.default_max_total_tokens
        : (existing?.default_max_total_tokens ?? 5_000_000),
    expires_at:
      seed.expires_at !== undefined
        ? seed.expires_at
        : (existing?.expires_at ?? '2027-01-09T12:00:00Z'),
    revoked_at:
      seed.revoked_at !== undefined
        ? seed.revoked_at
        : (existing?.revoked_at ?? null),
    created_by_username:
      seed.created_by_username !== undefined
        ? seed.created_by_username
        : (existing?.created_by_username ?? 'mock-admin'),
    created_at:
      seed.created_at ?? existing?.created_at ?? '2027-01-02T12:00:00Z',
  };
  invites.set(record.id, record);
  return { ...record };
}

export function getMockInvites(): MockInviteRecord[] {
  return [...invites.values()]
    .sort((a, b) => {
      const createdCmp = b.created_at.localeCompare(a.created_at);
      return createdCmp !== 0 ? createdCmp : b.id.localeCompare(a.id);
    })
    .map((item) => ({ ...item }));
}

export function getMockInviteById(id: string): MockInviteRecord | undefined {
  const found = invites.get(id);
  return found ? { ...found } : undefined;
}

export function updateMockInviteRecord(
  id: string,
  updater: (current: MockInviteRecord) => MockInviteRecord,
): MockInviteRecord | undefined {
  const current = invites.get(id);
  if (!current) return undefined;
  const next = updater({ ...current });
  invites.set(id, next);
  return { ...next };
}

export function toAdminInviteRequestSummary(
  req: MockInviteRequestRecord,
): AdminInviteRequestSummary {
  const linked =
    req.issued_invite_id !== null
      ? invites.get(req.issued_invite_id)
      : undefined;
  return {
    id: req.id,
    applicant_name: req.applicant_name,
    email: req.email,
    reason: req.reason,
    status: req.status,
    admin_note: req.admin_note,
    issued_invite_id: req.issued_invite_id,
    issued_invite: linked
      ? {
          id: linked.id,
          code_prefix: linked.code_prefix,
          status: computeMockInviteStatus(linked),
          used_count: linked.used_count,
          max_uses: linked.max_uses,
          default_max_retained_sessions: linked.default_max_retained_sessions,
          default_max_total_tokens: linked.default_max_total_tokens,
          expires_at: linked.expires_at,
          revoked_at: linked.revoked_at,
        }
      : null,
    email_delivery_status: req.email_delivery_status,
    email_sent_at: req.email_sent_at,
    email_error: req.email_error,
    reviewed_by_username: req.reviewed_by_username,
    reviewed_at: req.reviewed_at,
    created_at: req.created_at,
    updated_at: req.updated_at,
  };
}

export function seedMockInviteRequest(
  seed: Partial<MockInviteRequestRecord> & { id?: string } = {},
): MockInviteRequestRecord {
  const id = seed.id ?? crypto.randomUUID();
  const existing = inviteRequests.get(id);
  const now = '2027-01-02T11:30:00Z';
  const record: MockInviteRequestRecord = {
    id,
    applicant_name:
      seed.applicant_name ?? existing?.applicant_name ?? 'Ada Lovelace',
    email: normalizeInviteRequestEmail(
      seed.email ?? existing?.email ?? 'ada@example.com',
    ),
    reason:
      seed.reason ??
      existing?.reason ??
      'Evaluating Aether for building our studio portfolio site.',
    status: seed.status ?? existing?.status ?? 'pending',
    admin_note:
      seed.admin_note !== undefined
        ? seed.admin_note
        : (existing?.admin_note ?? null),
    issued_invite_id:
      seed.issued_invite_id !== undefined
        ? seed.issued_invite_id
        : (existing?.issued_invite_id ?? null),
    email_delivery_status:
      seed.email_delivery_status ??
      existing?.email_delivery_status ??
      'not_sent',
    email_sent_at:
      seed.email_sent_at !== undefined
        ? seed.email_sent_at
        : (existing?.email_sent_at ?? null),
    email_error:
      seed.email_error !== undefined
        ? seed.email_error
        : (existing?.email_error ?? null),
    reviewed_by_username:
      seed.reviewed_by_username !== undefined
        ? seed.reviewed_by_username
        : (existing?.reviewed_by_username ?? null),
    reviewed_at:
      seed.reviewed_at !== undefined
        ? seed.reviewed_at
        : (existing?.reviewed_at ?? null),
    created_at: seed.created_at ?? existing?.created_at ?? now,
    updated_at: seed.updated_at ?? existing?.updated_at ?? now,
  };
  inviteRequests.set(record.id, record);
  return { ...record };
}

export function getMockInviteRequests(): MockInviteRequestRecord[] {
  return [...inviteRequests.values()].map((item) => ({ ...item }));
}

export function getMockInviteRequestById(
  id: string,
): MockInviteRequestRecord | undefined {
  const found = inviteRequests.get(id);
  return found ? { ...found } : undefined;
}

export function updateMockInviteRequestRecord(
  id: string,
  updater: (current: MockInviteRequestRecord) => MockInviteRequestRecord,
): MockInviteRequestRecord | undefined {
  const current = inviteRequests.get(id);
  if (!current) return undefined;
  const next = updater({ ...current });
  inviteRequests.set(id, next);
  return { ...next };
}

export function deleteMockInviteRequestRecord(id: string): boolean {
  return inviteRequests.delete(id);
}

function findActiveInviteByCode(code: string): MockInviteRecord | undefined {
  const canonical = code.trim().toUpperCase();
  for (const invite of invites.values()) {
    if (
      invite.code.toUpperCase() === canonical &&
      computeMockInviteStatus(invite) === 'active'
    ) {
      return invite;
    }
  }
  return undefined;
}

function toAuthUser(account: MockAccountRecord): AuthUser {
  return {
    id: account.id,
    username: account.username,
    role: account.role,
    ...(account.lifetime_tokens_used > 0 || account.max_total_tokens !== null
      ? {
          lifetime_tokens_used: account.lifetime_tokens_used,
          max_total_tokens: account.max_total_tokens,
        }
      : {}),
  };
}

export function seedMockAccount(
  seed: Partial<MockAccountRecord> & { id: string; username: string },
): MockAccountRecord {
  const existing = accounts.get(seed.id);
  const record: MockAccountRecord = {
    id: seed.id,
    username: seed.username,
    password: seed.password ?? existing?.password ?? MOCK_FIXTURE_PASSWORD,
    role: seed.role ?? existing?.role ?? 'user',
    is_active: seed.is_active ?? existing?.is_active ?? true,
    max_retained_sessions:
      seed.max_retained_sessions ?? existing?.max_retained_sessions ?? 10,
    lifetime_tokens_used:
      seed.lifetime_tokens_used ?? existing?.lifetime_tokens_used ?? 0,
    max_total_tokens:
      seed.max_total_tokens !== undefined
        ? seed.max_total_tokens
        : (existing?.max_total_tokens ?? null),
    invited_by_code_prefix:
      seed.invited_by_code_prefix !== undefined
        ? seed.invited_by_code_prefix
        : (existing?.invited_by_code_prefix ?? null),
    last_login_at:
      seed.last_login_at !== undefined
        ? seed.last_login_at
        : (existing?.last_login_at ?? '2026-12-31T10:00:00Z'),
    created_at:
      seed.created_at ?? existing?.created_at ?? '2026-12-31T08:00:00Z',
    updated_at:
      seed.updated_at ?? existing?.updated_at ?? '2026-12-31T10:00:00Z',
  };
  accounts.set(record.id, record);
  return { ...record };
}

export function getMockAccounts(): MockAccountRecord[] {
  return [...accounts.values()].map((item) => ({ ...item }));
}

export function getMockAccountById(id: string): MockAccountRecord | undefined {
  const found = accounts.get(id);
  return found ? { ...found } : undefined;
}

export function updateMockAccountRecord(
  id: string,
  updater: (current: MockAccountRecord) => MockAccountRecord,
): MockAccountRecord | undefined {
  const current = accounts.get(id);
  if (!current) return undefined;
  const next = updater({ ...current });
  accounts.set(id, next);
  if (sessionUser?.id === id) {
    if (!next.is_active) {
      sessionUser = null;
    } else {
      sessionUser = toAuthUser(next);
    }
  }
  return { ...next };
}

export function deleteMockAccountRecord(id: string): boolean {
  const deleted = accounts.delete(id);
  if (deleted && sessionUser?.id === id) {
    sessionUser = null;
  }
  return deleted;
}

function findAccountByUsername(
  username: string,
): MockAccountRecord | undefined {
  for (const account of accounts.values()) {
    if (account.username === username) return account;
  }
  return undefined;
}

export function configureMockAuth(config: MockAuthConfig = {}) {
  if (config.user !== undefined) {
    if (config.user === null) {
      sessionUser = null;
    } else {
      const existingByUsername = findAccountByUsername(config.user.username);
      const role: AuthRole =
        config.user.role ?? existingByUsername?.role ?? 'user';
      const id =
        config.user.id ??
        existingByUsername?.id ??
        (role === 'admin' ? MOCK_ADMIN_ID : MOCK_USER_ID);
      const updated = seedMockAccount({
        id,
        username: config.user.username,
        role,
        ...(config.user.lifetime_tokens_used !== undefined
          ? { lifetime_tokens_used: config.user.lifetime_tokens_used }
          : {}),
        ...(config.user.max_total_tokens !== undefined
          ? { max_total_tokens: config.user.max_total_tokens }
          : {}),
        ...(config.password !== undefined ? { password: config.password } : {}),
      });
      sessionUser = toAuthUser(updated);
    }
  } else if (config.password !== undefined) {
    const targetId = sessionUser?.id ?? MOCK_USER_ID;
    updateMockAccountRecord(targetId, (current) => ({
      ...current,
      password: config.password ?? current.password,
    }));
  }
  if (config.meFailure !== undefined) {
    meFailure = config.meFailure;
  }
  if (config.loginFailure !== undefined) {
    loginFailure = config.loginFailure;
  }
  if (config.logoutFailure !== undefined) {
    logoutFailure = config.logoutFailure;
  }
  if (config.changePasswordFailure !== undefined) {
    changePasswordFailure = config.changePasswordFailure;
  }
  if (config.registerFailure !== undefined) {
    registerFailure = config.registerFailure;
  }
  if (config.inviteRequestFailure !== undefined) {
    inviteRequestFailure = config.inviteRequestFailure;
  }
  if (config.registrationMode !== undefined) {
    registrationMode = config.registrationMode;
  }
  if (config.maxTotalUsers !== undefined) {
    maxTotalUsers = config.maxTotalUsers;
  }
  if (config.maxPendingInviteRequests !== undefined) {
    maxPendingInviteRequests = config.maxPendingInviteRequests;
  }
  if (config.retryAfterSeconds !== undefined) {
    retryAfterSeconds = config.retryAfterSeconds;
  }
}

export function setMockAuthUser(user: MockAuthUser | null) {
  configureMockAuth({ user });
}

export function getMockAuthUser(): AuthUser | null {
  if (sessionUser === null) return null;
  const account = accounts.get(sessionUser.id);
  if (!account?.is_active) return null;
  return toAuthUser(account);
}

export function resetMockAuth() {
  accounts = defaultAccounts();
  invites = new Map();
  inviteRequests = new Map();
  mockInviteCounter = 0;
  sessionUser = { ...MOCK_FIXTURE_USER };
  meFailure = 'none';
  loginFailure = 'none';
  logoutFailure = 'none';
  changePasswordFailure = 'none';
  registerFailure = 'none';
  inviteRequestFailure = 'none';
  registrationMode = 'invite_only';
  maxTotalUsers = 200;
  maxPendingInviteRequests = 200;
  retryAfterSeconds = 60;
}

function errorEnvelope(
  status: number,
  code: string,
  message: string,
  extraHeaders: Record<string, string> = {},
) {
  return HttpResponse.json(
    { error: { code, message } },
    { status, headers: { ...noStoreHeaders, ...extraHeaders } },
  );
}

export function notAuthenticatedResponse() {
  return errorEnvelope(401, 'not_authenticated', 'Authentication required.');
}

export function forbiddenResponse() {
  return errorEnvelope(403, 'forbidden', 'Admin access required.');
}

/** Guard for protected session mock handlers. */
export function requireMockAuth() {
  if (getMockAuthUser() !== null) return null;
  return notAuthenticatedResponse();
}

/** Guard for admin-only mock handlers (`/api/admin/*` and `/api/usage/*`). */
export function requireMockAdmin() {
  const user = getMockAuthUser();
  if (user === null) return notAuthenticatedResponse();
  if (user.role !== 'admin') return forbiddenResponse();
  return null;
}

export const authHandlers = [
  http.get(authMeUrl, () => {
    if (meFailure === 'network') return HttpResponse.error();
    if (meFailure === 'unauthorized') return notAuthenticatedResponse();
    if (meFailure === 'unavailable') {
      return errorEnvelope(
        503,
        'service_unavailable',
        'Authentication service is temporarily unavailable.',
      );
    }
    if (meFailure === 'internal') {
      return errorEnvelope(500, 'internal_error', 'Internal server error.');
    }
    const user = getMockAuthUser();
    if (user === null) return notAuthenticatedResponse();
    return HttpResponse.json({ user }, { headers: noStoreHeaders });
  }),

  http.post(authLoginUrl, async ({ request }) => {
    if (loginFailure === 'network') return HttpResponse.error();
    if (loginFailure === 'invalid_request') {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    if (loginFailure === 'rate_limited') {
      return errorEnvelope(
        429,
        'rate_limited',
        'Too many login attempts. Try again later.',
        { 'Retry-After': String(retryAfterSeconds) },
      );
    }
    if (loginFailure === 'unavailable') {
      return errorEnvelope(503, 'service_unavailable', 'Service unavailable.');
    }
    if (loginFailure === 'internal') {
      return errorEnvelope(500, 'internal_error', 'Internal server error.');
    }

    let body: unknown;
    const text = await request.text();
    try {
      body = JSON.parse(text);
    } catch {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    if (typeof body !== 'object' || body === null || Array.isArray(body)) {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    const { username, password } = body as {
      username?: unknown;
      password?: unknown;
    };
    if (
      typeof username !== 'string' ||
      typeof password !== 'string' ||
      username.trim() === '' ||
      password === '' ||
      username.length > 128 ||
      password.length > 256
    ) {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    const account = findAccountByUsername(username);
    if (!account?.is_active || password !== account.password) {
      return errorEnvelope(
        401,
        'invalid_credentials',
        'Invalid username or password.',
      );
    }
    const now = new Date().toISOString();
    account.last_login_at = now;
    account.updated_at = now;
    sessionUser = toAuthUser(account);
    return HttpResponse.json(
      { user: { ...sessionUser } },
      { headers: noStoreHeaders },
    );
  }),

  http.get(authRegistrationConfigUrl, () => {
    const enabled = registrationMode === 'invite_only';
    return HttpResponse.json(
      {
        mode: registrationMode,
        invite_required: enabled,
        invite_requests_enabled: enabled,
      },
      { headers: noStoreHeaders },
    );
  }),

  http.post(authInviteRequestsUrl, async ({ request }) => {
    if (registrationMode !== 'invite_only') {
      return errorEnvelope(
        403,
        'registration_disabled',
        'Registration is currently disabled.',
      );
    }
    if (inviteRequestFailure === 'network') return HttpResponse.error();
    if (inviteRequestFailure === 'rate_limited') {
      return errorEnvelope(
        429,
        'rate_limited',
        'Too many invite requests. Please try again later.',
        { 'Retry-After': String(retryAfterSeconds) },
      );
    }
    if (inviteRequestFailure === 'unavailable') {
      return errorEnvelope(503, 'service_unavailable', 'Service unavailable.');
    }
    if (inviteRequestFailure === 'internal') {
      return errorEnvelope(500, 'internal_error', 'Internal server error.');
    }

    let body: unknown;
    try {
      body = JSON.parse(await request.text());
    } catch {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    if (typeof body !== 'object' || body === null || Array.isArray(body)) {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    const { applicant_name, email, reason, website } = body as {
      applicant_name?: unknown;
      email?: unknown;
      reason?: unknown;
      website?: unknown;
    };
    if (
      typeof applicant_name !== 'string' ||
      typeof email !== 'string' ||
      typeof reason !== 'string'
    ) {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    if (
      website !== undefined &&
      website !== null &&
      typeof website !== 'string'
    ) {
      return errorEnvelope(400, 'invalid_request', 'Invalid website field.');
    }
    if (
      !isValidInviteRequestName(applicant_name) ||
      !isValidInviteRequestEmail(email) ||
      !isValidInviteRequestReason(reason)
    ) {
      return errorEnvelope(400, 'invalid_request', 'Invalid request fields.');
    }

    // Honeypot drop: synthetic 201 with zero DB writes.
    if (typeof website === 'string' && website.trim() !== '') {
      return HttpResponse.json(
        { status: 'submitted' },
        { status: 201, headers: noStoreHeaders },
      );
    }

    const pendingCount = [...inviteRequests.values()].filter(
      (item) => item.status === 'pending',
    ).length;
    if (
      inviteRequestFailure === 'queue_full' ||
      pendingCount >= maxPendingInviteRequests
    ) {
      return errorEnvelope(
        503,
        'invite_request_queue_full',
        'Invite request queue is temporarily full. Please try again later.',
      );
    }

    const normalizedEmail = normalizeInviteRequestEmail(email);
    const alreadyPending = [...inviteRequests.values()].some(
      (item) =>
        item.status === 'pending' &&
        item.email.toLowerCase() === normalizedEmail,
    );
    if (alreadyPending) {
      return HttpResponse.json(
        { status: 'submitted' },
        { status: 201, headers: noStoreHeaders },
      );
    }

    const now = new Date().toISOString();
    seedMockInviteRequest({
      id: crypto.randomUUID(),
      applicant_name: applicant_name.trim(),
      email: normalizedEmail,
      reason: normalizeInviteRequestReason(reason),
      status: 'pending',
      admin_note: null,
      issued_invite_id: null,
      email_delivery_status: 'not_sent',
      email_sent_at: null,
      email_error: null,
      reviewed_by_username: null,
      reviewed_at: null,
      created_at: now,
      updated_at: now,
    });
    return HttpResponse.json(
      { status: 'submitted' },
      { status: 201, headers: noStoreHeaders },
    );
  }),

  http.post(authRegisterUrl, async ({ request }) => {
    if (registrationMode === 'disabled') {
      return errorEnvelope(
        403,
        'registration_disabled',
        'Registration is currently disabled.',
      );
    }
    if (registerFailure === 'network') return HttpResponse.error();
    if (registerFailure === 'rate_limited') {
      return errorEnvelope(
        429,
        'rate_limited',
        'Too many registration attempts. Please try again later.',
        { 'Retry-After': String(retryAfterSeconds) },
      );
    }
    if (registerFailure === 'unavailable') {
      return errorEnvelope(503, 'service_unavailable', 'Service unavailable.');
    }
    if (registerFailure === 'internal') {
      return errorEnvelope(500, 'internal_error', 'Internal server error.');
    }

    let body: unknown;
    try {
      body = JSON.parse(await request.text());
    } catch {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    if (typeof body !== 'object' || body === null || Array.isArray(body)) {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    const { username, password, invite_code } = body as {
      username?: unknown;
      password?: unknown;
      invite_code?: unknown;
    };
    if (
      typeof username !== 'string' ||
      typeof password !== 'string' ||
      typeof invite_code !== 'string'
    ) {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    const normalizedUsername = username.trim().toLowerCase();
    if (!ADMIN_USERNAME_PATTERN.test(normalizedUsername)) {
      return errorEnvelope(400, 'invalid_request', 'Invalid username.');
    }
    const passwordLen = [...password].length;
    if (passwordLen < 8 || passwordLen > 128 || password.trim() === '') {
      return errorEnvelope(400, 'invalid_request', 'Invalid password.');
    }
    const canonicalCode = invite_code.trim().toUpperCase();
    const hasControl = [...canonicalCode].some((ch) => {
      const cp = ch.codePointAt(0);
      return cp !== undefined && (cp < 0x20 || cp === 0x7f);
    });
    if (canonicalCode.length === 0 || canonicalCode.length > 64 || hasControl) {
      return errorEnvelope(400, 'invalid_request', 'Invalid invite code.');
    }

    const invite = findActiveInviteByCode(canonicalCode);
    if (!invite) {
      return errorEnvelope(
        400,
        'invalid_invite_code',
        'Invalid or expired invite code.',
      );
    }

    if (
      registerFailure === 'capacity_reached' ||
      accounts.size >= maxTotalUsers
    ) {
      return errorEnvelope(
        409,
        'registration_capacity_reached',
        'Registration is currently at capacity. Please contact an administrator.',
      );
    }

    const duplicate = [...accounts.values()].some(
      (item) => item.username.toLowerCase() === normalizedUsername,
    );
    if (duplicate) {
      return errorEnvelope(
        409,
        'username_already_exists',
        'A user with this username already exists.',
      );
    }

    invite.used_count += 1;
    const now = new Date().toISOString();
    const created = seedMockAccount({
      id: crypto.randomUUID(),
      username: normalizedUsername,
      password,
      role: 'user',
      is_active: true,
      max_retained_sessions: invite.default_max_retained_sessions,
      lifetime_tokens_used: 0,
      max_total_tokens: invite.default_max_total_tokens,
      invited_by_code_prefix: invite.code_prefix,
      last_login_at: now,
      created_at: now,
      updated_at: now,
    });
    sessionUser = {
      id: created.id,
      username: created.username,
      role: created.role,
      lifetime_tokens_used: created.lifetime_tokens_used,
      max_total_tokens: created.max_total_tokens,
    };
    return HttpResponse.json(
      { user: { ...sessionUser } },
      { status: 201, headers: noStoreHeaders },
    );
  }),

  http.post(authLogoutUrl, () => {
    if (logoutFailure === 'network') return HttpResponse.error();
    if (logoutFailure === 'unauthorized') return notAuthenticatedResponse();
    if (logoutFailure === 'unavailable') {
      return errorEnvelope(503, 'service_unavailable', 'Service unavailable.');
    }
    if (logoutFailure === 'internal') {
      return errorEnvelope(500, 'internal_error', 'Internal server error.');
    }
    sessionUser = null;
    return new HttpResponse(null, {
      status: 204,
      headers: noStoreHeaders,
    });
  }),

  http.post(authChangePasswordUrl, async ({ request }) => {
    if (changePasswordFailure === 'network') return HttpResponse.error();
    if (changePasswordFailure === 'unauthorized') {
      return notAuthenticatedResponse();
    }
    const authUser = getMockAuthUser();
    if (authUser === null) return notAuthenticatedResponse();

    let body: unknown;
    try {
      body = JSON.parse(await request.text());
    } catch {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    if (typeof body !== 'object' || body === null || Array.isArray(body)) {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    const { current_password, new_password } = body as {
      current_password?: unknown;
      new_password?: unknown;
    };
    const currentLen =
      typeof current_password === 'string' ? [...current_password].length : 0;
    const newLen =
      typeof new_password === 'string' ? [...new_password].length : 0;
    if (
      typeof current_password !== 'string' ||
      typeof new_password !== 'string' ||
      currentLen < 1 ||
      currentLen > 256 ||
      newLen < 8 ||
      newLen > 128 ||
      new_password.trim() === ''
    ) {
      return errorEnvelope(400, 'invalid_request', 'Invalid request body.');
    }
    if (changePasswordFailure === 'rate_limited') {
      return errorEnvelope(
        429,
        'rate_limited',
        'Too many password change attempts. Try again later.',
        { 'Retry-After': String(retryAfterSeconds) },
      );
    }
    if (changePasswordFailure === 'unavailable') {
      return errorEnvelope(503, 'service_unavailable', 'Service unavailable.');
    }
    if (changePasswordFailure === 'internal') {
      return errorEnvelope(500, 'internal_error', 'Internal server error.');
    }
    if (new_password === current_password) {
      return errorEnvelope(
        400,
        'password_unchanged',
        'New password must be different from your current password.',
      );
    }
    const account = accounts.get(authUser.id);
    if (!account?.is_active) return notAuthenticatedResponse();
    if (current_password !== account.password) {
      return errorEnvelope(
        401,
        'invalid_current_password',
        'Current password is incorrect.',
      );
    }
    const now = new Date().toISOString();
    account.password = new_password;
    account.updated_at = now;
    return HttpResponse.json(
      { user: { ...authUser } },
      { headers: noStoreHeaders },
    );
  }),
];
