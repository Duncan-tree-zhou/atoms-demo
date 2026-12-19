import { HttpResponse, http } from 'msw';
import { env } from '@/shared/config/env';
import { buildApiUrl } from '@/shared/helpers/api-url';

export interface MockAuthUser {
  username: string;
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

export const MOCK_FIXTURE_PASSWORD = 'fixture-pass-123';

export interface MockAuthConfig {
  /** Current signed-in user fixture; `null` makes the mock unauthenticated. */
  user?: MockAuthUser | null;
  /** Non-secret fixture password override for the mock account. */
  password?: string;
  meFailure?: MockAuthMeFailure;
  loginFailure?: MockAuthLoginFailure;
  logoutFailure?: MockAuthLogoutFailure;
  retryAfterSeconds?: number;
}

const noStoreHeaders = { 'Cache-Control': 'no-store' };

let account = { username: 'fixture-user', password: MOCK_FIXTURE_PASSWORD };
let sessionUser: MockAuthUser | null = { username: 'fixture-user' };
let meFailure: MockAuthMeFailure = 'none';
let loginFailure: MockAuthLoginFailure = 'none';
let logoutFailure: MockAuthLogoutFailure = 'none';
let retryAfterSeconds = 60;

export const authMeUrl = buildApiUrl(env.API_URL, '/auth/me');
export const authLoginUrl = buildApiUrl(env.API_URL, '/auth/login');
export const authLogoutUrl = buildApiUrl(env.API_URL, '/auth/logout');

export function configureMockAuth(config: MockAuthConfig = {}) {
  if (config.user !== undefined) {
    if (config.user === null) {
      sessionUser = null;
    } else {
      account = { ...account, username: config.user.username };
      sessionUser = { username: config.user.username };
    }
  }
  if (config.password !== undefined) {
    account = { ...account, password: config.password };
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
  if (config.retryAfterSeconds !== undefined) {
    retryAfterSeconds = config.retryAfterSeconds;
  }
}

export function setMockAuthUser(user: MockAuthUser | null) {
  configureMockAuth({ user });
}

export function getMockAuthUser(): MockAuthUser | null {
  return sessionUser === null ? null : { username: sessionUser.username };
}

export function resetMockAuth() {
  account = { username: 'fixture-user', password: MOCK_FIXTURE_PASSWORD };
  sessionUser = { username: 'fixture-user' };
  meFailure = 'none';
  loginFailure = 'none';
  logoutFailure = 'none';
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

/** Guard for protected session mock handlers. */
export function requireMockAuth() {
  if (sessionUser !== null) return null;
  return notAuthenticatedResponse();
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
    if (sessionUser === null) return notAuthenticatedResponse();
    return HttpResponse.json(
      { user: { username: sessionUser.username } },
      { headers: noStoreHeaders },
    );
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
    if (username !== account.username || password !== account.password) {
      return errorEnvelope(
        401,
        'invalid_credentials',
        'Invalid username or password.',
      );
    }
    sessionUser = { username: account.username };
    return HttpResponse.json(
      { user: { username: account.username } },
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
];
