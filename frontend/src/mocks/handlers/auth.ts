import { HttpResponse, http } from 'msw';
import type { AuthRole, AuthUser } from '@/features/auth/auth-api';
import { env } from '@/shared/config/env';
import { buildApiUrl } from '@/shared/helpers/api-url';

export interface MockAuthUser {
  id?: string;
  username: string;
  role?: AuthRole;
}

export interface MockAccountRecord {
  id: string;
  username: string;
  password: string;
  role: AuthRole;
  is_active: boolean;
  max_retained_sessions: number;
  last_login_at: string | null;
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
    last_login_at: '2026-12-31T10:15:00Z',
    created_at: '2026-12-31T08:00:00Z',
    updated_at: '2026-12-31T10:15:00Z',
  });
  return accounts;
}

let accounts = defaultAccounts();
let sessionUser: AuthUser | null = { ...MOCK_FIXTURE_USER };
let meFailure: MockAuthMeFailure = 'none';
let loginFailure: MockAuthLoginFailure = 'none';
let logoutFailure: MockAuthLogoutFailure = 'none';
let changePasswordFailure: MockAuthChangePasswordFailure = 'none';
let retryAfterSeconds = 60;

export const authMeUrl = buildApiUrl(env.API_URL, '/auth/me');
export const authLoginUrl = buildApiUrl(env.API_URL, '/auth/login');
export const authLogoutUrl = buildApiUrl(env.API_URL, '/auth/logout');
export const authChangePasswordUrl = buildApiUrl(
  env.API_URL,
  '/auth/change-password',
);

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
      sessionUser = {
        id: next.id,
        username: next.username,
        role: next.role,
      };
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
        ...(config.password !== undefined ? { password: config.password } : {}),
      });
      sessionUser = {
        id: updated.id,
        username: updated.username,
        role: updated.role,
      };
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
  return {
    id: account.id,
    username: account.username,
    role: account.role,
  };
}

export function resetMockAuth() {
  accounts = defaultAccounts();
  sessionUser = { ...MOCK_FIXTURE_USER };
  meFailure = 'none';
  loginFailure = 'none';
  logoutFailure = 'none';
  changePasswordFailure = 'none';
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
    sessionUser = {
      id: account.id,
      username: account.username,
      role: account.role,
    };
    return HttpResponse.json(
      { user: { ...sessionUser } },
      { headers: noStoreHeaders },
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
