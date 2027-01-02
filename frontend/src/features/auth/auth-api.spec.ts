import {
  AUTH_CHECK_ERROR_MESSAGE,
  AUTH_CHECK_UNAVAILABLE_MESSAGE,
  AuthApiError,
  authErrorMessageFor,
  CHANGE_PASSWORD_ERROR_MESSAGE,
  CHANGE_PASSWORD_INVALID_REQUEST_MESSAGE,
  CHANGE_PASSWORD_UNAVAILABLE_MESSAGE,
  changePasswordRateLimitMessageFor,
  createAuthApi,
  INVALID_CREDENTIALS_MESSAGE,
  INVALID_CURRENT_PASSWORD_MESSAGE,
  INVALID_INVITE_CODE_MESSAGE,
  INVITE_REQUEST_INVALID_REQUEST_MESSAGE,
  INVITE_REQUEST_QUEUE_FULL_MESSAGE,
  INVITE_REQUEST_UNAVAILABLE_MESSAGE,
  inviteRequestRateLimitMessageFor,
  isUnauthenticatedAuthError,
  LOGIN_INVALID_REQUEST_MESSAGE,
  LOGIN_NETWORK_MESSAGE,
  LOGIN_UNAVAILABLE_MESSAGE,
  LOGOUT_ERROR_MESSAGE,
  LOGOUT_UNAVAILABLE_MESSAGE,
  NETWORK_MESSAGE,
  PASSWORD_UNCHANGED_MESSAGE,
  parseAuthUser,
  parseInviteRequestResponse,
  parseRegistrationConfig,
  REGISTRATION_CAPACITY_REACHED_MESSAGE,
  REGISTRATION_DISABLED_MESSAGE,
  rateLimitMessageFor,
  registerRateLimitMessageFor,
  retryAfterSeconds,
  USERNAME_ALREADY_EXISTS_MESSAGE,
} from './auth-api';
import {
  currentAuthEpoch,
  hasInFlightAuthRotation,
  setUnauthorizedHandler,
  waitForAuthRotation,
} from './auth-session';

const jsonResponse = (
  body: unknown,
  status = 200,
  headers: Record<string, string> = {},
) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  });

const errorBody = (code: string, message = 'detail') => ({
  error: { code, message },
});

function setupFetch(
  handler: (url: string, init?: RequestInit) => Response | Promise<Response>,
) {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fetchImpl: typeof fetch = async (input, init) => {
    const url =
      typeof input === 'string'
        ? input
        : input instanceof URL
          ? input.toString()
          : input.url;
    calls.push({ url, init });
    return handler(url, init);
  };
  return { api: createAuthApi('/api', fetchImpl), calls };
}

const FIXTURE_USER = {
  id: '2c5f9b8a-7e4d-4c1b-9a0f-3e6d8c1b2a4f',
  username: 'fixture-user',
  role: 'user' as const,
};

describe('Auth REST client', () => {
  test('Should fetch /me with same-origin credentials and no auth headers', async () => {
    const { api, calls } = setupFetch(() =>
      jsonResponse({ user: FIXTURE_USER }),
    );
    await expect(api.me()).resolves.toEqual(FIXTURE_USER);
    expect(calls).toHaveLength(1);
    expect(calls[0]?.url).toBe('/api/auth/me');
    expect(calls[0]?.init?.method).toBeUndefined();
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
    });
    expect(calls[0]?.init?.headers).not.toHaveProperty('Authorization');
  });

  test('Should pass an abort signal for /me and propagate aborts', async () => {
    const controller = new AbortController();
    const { api, calls } = setupFetch(() => {
      throw new DOMException('aborted', 'AbortError');
    });
    await expect(api.me(controller.signal)).rejects.toMatchObject({
      name: 'AbortError',
    });
    expect(calls[0]?.init?.signal).toBe(controller.signal);
  });

  test('Should map /me 401 as unauthenticated and map 5xx/network/malformed errors', async () => {
    const unauthorized = setupFetch(() =>
      jsonResponse(
        errorBody('not_authenticated', 'Authentication required.'),
        401,
      ),
    ).api;
    const authError = await unauthorized.me().catch((error: unknown) => error);
    expect(authError).toBeInstanceOf(AuthApiError);
    expect(isUnauthenticatedAuthError(authError)).toBe(true);
    expect(authError).toMatchObject({ status: 401, code: 'not_authenticated' });

    for (const [status, code, message] of [
      [503, 'service_unavailable', AUTH_CHECK_UNAVAILABLE_MESSAGE],
      [500, 'internal_error', AUTH_CHECK_UNAVAILABLE_MESSAGE],
      [400, 'invalid_request', AUTH_CHECK_ERROR_MESSAGE],
    ] as const) {
      const { api } = setupFetch(() => jsonResponse(errorBody(code), status));
      await expect(api.me()).rejects.toMatchObject({
        status,
        code,
        message,
      });
    }

    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    }).api;
    await expect(network.me()).rejects.toMatchObject({
      status: 0,
      code: 'network_error',
      message: NETWORK_MESSAGE,
    });

    const malformed = setupFetch(() =>
      jsonResponse({ user: { username: '' } }),
    ).api;
    await expect(malformed.me()).rejects.toMatchObject({
      status: 200,
      message: AUTH_CHECK_ERROR_MESSAGE,
    });
  });

  test('Should log in with JSON body and same-origin credentials, never in the URL', async () => {
    const { api, calls } = setupFetch(() =>
      jsonResponse({ user: FIXTURE_USER }),
    );
    await expect(
      api.login({ username: 'fixture-user', password: 'secret-pass' }),
    ).resolves.toEqual(FIXTURE_USER);
    expect(calls).toHaveLength(1);
    expect(calls[0]?.url).toBe('/api/auth/login');
    expect(calls[0]?.url).not.toContain('secret-pass');
    expect(calls[0]?.url).not.toContain('fixture-user');
    expect(calls[0]?.init?.method).toBe('POST');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.body).toBe(
      JSON.stringify({ username: 'fixture-user', password: 'secret-pass' }),
    );
    expect(calls[0]?.init?.headers).toMatchObject({
      Accept: 'application/json',
      'Content-Type': 'application/json',
    });
  });

  test('Should map login errors to exact generic and retryable messages', async () => {
    const invalid = setupFetch(() =>
      jsonResponse(
        errorBody('invalid_credentials', 'Invalid username or password.'),
        401,
      ),
    ).api;
    await expect(
      invalid.login({ username: 'fixture-user', password: 'wrong' }),
    ).rejects.toMatchObject({
      status: 401,
      code: 'invalid_credentials',
      message: INVALID_CREDENTIALS_MESSAGE,
    });

    const rateLimited = setupFetch(() =>
      jsonResponse(errorBody('rate_limited'), 429, { 'Retry-After': '45' }),
    ).api;
    await expect(
      rateLimited.login({ username: 'fixture-user', password: 'wrong' }),
    ).rejects.toMatchObject({
      status: 429,
      code: 'rate_limited',
      message: rateLimitMessageFor(45),
    });
    expect(rateLimitMessageFor(45)).toContain('45 seconds');

    const rateLimitedNoHeader = setupFetch(() =>
      jsonResponse(errorBody('rate_limited'), 429),
    ).api;
    await expect(
      rateLimitedNoHeader.login({
        username: 'fixture-user',
        password: 'wrong',
      }),
    ).rejects.toMatchObject({
      message: rateLimitMessageFor(null),
    });

    for (const [status, message] of [
      [503, LOGIN_UNAVAILABLE_MESSAGE],
      [500, LOGIN_UNAVAILABLE_MESSAGE],
      [418, LOGIN_UNAVAILABLE_MESSAGE],
    ] as const) {
      const { api } = setupFetch(() =>
        jsonResponse(errorBody('service_unavailable'), status),
      );
      await expect(
        api.login({ username: 'fixture-user', password: 'wrong' }),
      ).rejects.toMatchObject({ status, message });
    }

    const invalidRequest = setupFetch(() =>
      jsonResponse(errorBody('invalid_request'), 400),
    ).api;
    await expect(
      invalidRequest.login({ username: '', password: '' }),
    ).rejects.toMatchObject({
      status: 400,
      code: 'invalid_request',
      message: LOGIN_INVALID_REQUEST_MESSAGE,
    });

    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    }).api;
    await expect(
      network.login({ username: 'fixture-user', password: 'secret' }),
    ).rejects.toMatchObject({
      status: 0,
      message: LOGIN_NETWORK_MESSAGE,
    });

    const malformed = setupFetch(() =>
      jsonResponse({ user: { username: 1 } }),
    ).api;
    await expect(
      malformed.login({
        username: 'fixture-user',
        password: 'fixture-pass-123',
      }),
    ).rejects.toMatchObject({ message: LOGIN_UNAVAILABLE_MESSAGE });
  });

  test('Should log out with POST and treat 401 as success', async () => {
    const success = setupFetch(() => new Response(null, { status: 204 }));
    await expect(success.api.logout()).resolves.toBeUndefined();
    expect(success.calls[0]?.url).toBe('/api/auth/logout');
    expect(success.calls[0]?.init?.method).toBe('POST');
    expect(success.calls[0]?.init?.body).toBeUndefined();
    expect(success.calls[0]?.init?.credentials).toBe('same-origin');

    const unauthorized = setupFetch(() =>
      jsonResponse(errorBody('not_authenticated'), 401),
    );
    await expect(unauthorized.api.logout()).resolves.toBeUndefined();

    for (const [status, code, message] of [
      [503, 'service_unavailable', LOGOUT_UNAVAILABLE_MESSAGE],
      [500, 'internal_error', LOGOUT_UNAVAILABLE_MESSAGE],
      [400, 'invalid_request', LOGOUT_ERROR_MESSAGE],
    ] as const) {
      const { api } = setupFetch(() => jsonResponse(errorBody(code), status));
      await expect(api.logout()).rejects.toMatchObject({
        status,
        code,
        message,
      });
    }

    const network = setupFetch(() => {
      throw new TypeError('Failed to fetch');
    }).api;
    await expect(network.logout()).rejects.toMatchObject({
      status: 0,
      code: 'network_error',
      message: NETWORK_MESSAGE,
    });
  });

  test('Should parse users, Retry-After and error messages defensively', () => {
    expect(
      parseAuthUser({
        user: {
          id: ` ${FIXTURE_USER.id} `,
          username: ' fixture-user ',
          role: 'user',
        },
      }),
    ).toEqual(FIXTURE_USER);
    expect(
      parseAuthUser({
        user: {
          id: FIXTURE_USER.id,
          username: 'mock-admin',
          role: 'admin',
        },
      }),
    ).toEqual({
      id: FIXTURE_USER.id,
      username: 'mock-admin',
      role: 'admin',
    });
    expect(parseAuthUser({ user: { username: 'fixture-user' } })).toBeNull();
    expect(
      parseAuthUser({
        user: { id: FIXTURE_USER.id, username: 'fixture-user', role: 'owner' },
      }),
    ).toBeNull();
    expect(
      parseAuthUser({
        user: { id: '   ', username: 'fixture-user', role: 'user' },
      }),
    ).toBeNull();
    expect(
      parseAuthUser({
        user: { id: FIXTURE_USER.id, username: '   ', role: 'user' },
      }),
    ).toBeNull();
    expect(
      parseAuthUser({
        user: {
          id: FIXTURE_USER.id,
          username: 'a'.repeat(129),
          role: 'user',
        },
      }),
    ).toBeNull();
    expect(parseAuthUser({ user: 'fixture-user' })).toBeNull();
    expect(parseAuthUser({})).toBeNull();
    expect(parseAuthUser(null)).toBeNull();

    expect(retryAfterSeconds('12')).toBe(12);
    expect(retryAfterSeconds(' 12 ')).toBe(12);
    expect(retryAfterSeconds(null)).toBeNull();
    expect(retryAfterSeconds('abc')).toBeNull();
    expect(retryAfterSeconds('0')).toBeNull();
    expect(retryAfterSeconds('-5')).toBeNull();
    expect(rateLimitMessageFor(1)).toContain('1 second and');
    expect(rateLimitMessageFor(null)).toContain('wait a moment');

    expect(
      authErrorMessageFor(
        'login',
        401,
        { code: 'invalid_credentials', message: 'whatever' },
        null,
      ),
    ).toEqual({
      code: 'invalid_credentials',
      message: INVALID_CREDENTIALS_MESSAGE,
    });
    expect(
      authErrorMessageFor('login', 401, { code: null, message: null }, null),
    ).toEqual({
      code: 'invalid_credentials',
      message: INVALID_CREDENTIALS_MESSAGE,
    });
    expect(
      authErrorMessageFor('login', 500, { code: null, message: null }, null),
    ).toEqual({
      code: 'service_unavailable',
      message: LOGIN_UNAVAILABLE_MESSAGE,
    });
    expect(
      authErrorMessageFor('logout', 500, { code: null, message: null }, null),
    ).toEqual({
      code: 'service_unavailable',
      message: LOGOUT_UNAVAILABLE_MESSAGE,
    });
    expect(
      authErrorMessageFor('logout', 400, { code: null, message: null }, null),
    ).toEqual({ code: 'logout_failed', message: LOGOUT_ERROR_MESSAGE });
    expect(
      authErrorMessageFor('me', 401, { code: null, message: null }, null),
    ).toEqual({
      code: 'not_authenticated',
      message: 'Authentication required.',
    });
    expect(
      authErrorMessageFor('me', 500, { code: null, message: null }, null),
    ).toEqual({
      code: 'service_unavailable',
      message: AUTH_CHECK_UNAVAILABLE_MESSAGE,
    });
    expect(
      authErrorMessageFor('me', 400, { code: null, message: null }, null),
    ).toEqual({ code: 'auth_check_failed', message: AUTH_CHECK_ERROR_MESSAGE });
  });

  test('Should exclude invalid_current_password from isUnauthenticatedAuthError and coordinate auth rotation on changePassword', async () => {
    expect(
      isUnauthenticatedAuthError(
        new AuthApiError(
          'invalid_current_password',
          INVALID_CURRENT_PASSWORD_MESSAGE,
          401,
        ),
      ),
    ).toBe(false);
    expect(
      isUnauthenticatedAuthError(
        new AuthApiError('not_authenticated', 'Authentication required.', 401),
      ),
    ).toBe(true);

    // Verify changePassword registers rotation and bumps authEpoch BEFORE resolving waiters.
    let releaseResponse: (() => void) | undefined;
    const { api, calls } = setupFetch(async () => {
      await new Promise<void>((resolve) => {
        releaseResponse = resolve;
      });
      return jsonResponse({ user: FIXTURE_USER });
    });

    const preEpoch = currentAuthEpoch();
    const pending = api.changePassword({
      current_password: 'old-password',
      new_password: 'NewStrongPassword2027!',
    });
    expect(hasInFlightAuthRotation()).toBe(true);
    let epochAfterWait = -1;
    const waiter = waitForAuthRotation().then(() => {
      epochAfterWait = currentAuthEpoch();
    });

    releaseResponse?.();
    await expect(pending).resolves.toEqual(FIXTURE_USER);
    await waiter;
    expect(epochAfterWait).toBe(preEpoch + 1);
    expect(calls[0]?.url).toBe('/api/auth/change-password');
    expect(calls[0]?.init?.method).toBe('POST');
    expect(calls[0]?.init?.credentials).toBe('same-origin');
    expect(calls[0]?.init?.cache).toBe('no-store');
    expect(calls[0]?.init?.body).toBe(
      JSON.stringify({
        current_password: 'old-password',
        new_password: 'NewStrongPassword2027!',
      }),
    );

    // 401 invalid_current_password MUST NOT trigger unauthorized listeners.
    const unauthorizedEvents: string[] = [];
    const unregister = setUnauthorizedHandler(() =>
      unauthorizedEvents.push('unauthorized'),
    );
    const wrongCurrent = setupFetch(() =>
      jsonResponse(
        errorBody('invalid_current_password', INVALID_CURRENT_PASSWORD_MESSAGE),
        401,
      ),
    ).api;
    await expect(
      wrongCurrent.changePassword({
        current_password: 'wrong',
        new_password: 'NewStrongPassword2027!',
      }),
    ).rejects.toMatchObject({
      status: 401,
      code: 'invalid_current_password',
      message: INVALID_CURRENT_PASSWORD_MESSAGE,
    });
    expect(unauthorizedEvents).toEqual([]);

    // 401 not_authenticated DOES trigger unauthorized listeners.
    const revoked = setupFetch(() =>
      jsonResponse(
        errorBody('not_authenticated', 'Authentication required.'),
        401,
      ),
    ).api;
    await expect(
      revoked.changePassword({
        current_password: 'old-password',
        new_password: 'NewStrongPassword2027!',
      }),
    ).rejects.toMatchObject({
      status: 401,
      code: 'not_authenticated',
    });
    expect(unauthorizedEvents).toEqual(['unauthorized']);
    unregister();

    // Verify 400 password_unchanged, 400 invalid_request, 429 rate_limited, 503, network, malformed.
    const unchanged = setupFetch(() =>
      jsonResponse(
        errorBody('password_unchanged', PASSWORD_UNCHANGED_MESSAGE),
        400,
      ),
    ).api;
    await expect(
      unchanged.changePassword({
        current_password: 'SamePassword123!',
        new_password: 'SamePassword123!',
      }),
    ).rejects.toMatchObject({
      status: 400,
      code: 'password_unchanged',
      message: PASSWORD_UNCHANGED_MESSAGE,
    });

    const invalidReq = setupFetch(() =>
      jsonResponse(errorBody('invalid_request', ''), 400),
    ).api;
    await expect(
      invalidReq.changePassword({
        current_password: 'x',
        new_password: 'short',
      }),
    ).rejects.toMatchObject({
      status: 400,
      code: 'invalid_request',
      message: CHANGE_PASSWORD_INVALID_REQUEST_MESSAGE,
    });

    const rateLimited = setupFetch(() =>
      jsonResponse(errorBody('rate_limited'), 429, { 'Retry-After': '30' }),
    ).api;
    await expect(
      rateLimited.changePassword({
        current_password: 'old-password',
        new_password: 'NewStrongPassword2027!',
      }),
    ).rejects.toMatchObject({
      status: 429,
      code: 'rate_limited',
      retryAfterSeconds: 30,
      message: changePasswordRateLimitMessageFor(30),
    });

    const unavailable = setupFetch(() =>
      jsonResponse(errorBody('service_unavailable'), 503),
    ).api;
    await expect(
      unavailable.changePassword({
        current_password: 'old-password',
        new_password: 'NewStrongPassword2027!',
      }),
    ).rejects.toMatchObject({
      status: 503,
      code: 'service_unavailable',
      message: CHANGE_PASSWORD_UNAVAILABLE_MESSAGE,
    });

    const malformed = setupFetch(() => jsonResponse({ user: null })).api;
    await expect(
      malformed.changePassword({
        current_password: 'old-password',
        new_password: 'NewStrongPassword2027!',
      }),
    ).rejects.toMatchObject({
      status: 200,
      code: 'change_password_failed',
      message: CHANGE_PASSWORD_ERROR_MESSAGE,
    });
  });

  test('Should parse additive lifetime token fields on AuthUser and handle registration-config and register endpoints', async () => {
    expect(
      parseAuthUser({
        user: {
          ...FIXTURE_USER,
          lifetime_tokens_used: 125_000,
          max_total_tokens: 5_000_000,
        },
      }),
    ).toEqual({
      ...FIXTURE_USER,
      lifetime_tokens_used: 125_000,
      max_total_tokens: 5_000_000,
    });
    expect(
      parseAuthUser({
        user: {
          ...FIXTURE_USER,
          lifetime_tokens_used: 0,
          max_total_tokens: null,
        },
      }),
    ).toEqual({
      ...FIXTURE_USER,
      lifetime_tokens_used: 0,
      max_total_tokens: null,
    });
    expect(
      parseAuthUser({
        user: { ...FIXTURE_USER, lifetime_tokens_used: -1 },
      }),
    ).toBeNull();
    expect(
      parseAuthUser({
        user: { ...FIXTURE_USER, max_total_tokens: 0 },
      }),
    ).toBeNull();

    expect(
      parseRegistrationConfig({ mode: 'invite_only', invite_required: true }),
    ).toEqual({ mode: 'invite_only', invite_required: true });
    expect(
      parseRegistrationConfig({ mode: 'disabled', invite_required: false }),
    ).toEqual({ mode: 'disabled', invite_required: false });
    expect(
      parseRegistrationConfig({ mode: 'open', invite_required: false }),
    ).toBeNull();

    const configClient = setupFetch(() =>
      jsonResponse({ mode: 'invite_only', invite_required: true }),
    );
    await expect(configClient.api.getRegistrationConfig()).resolves.toEqual({
      mode: 'invite_only',
      invite_required: true,
    });
    expect(configClient.calls[0]?.url).toBe('/api/auth/registration-config');

    const registeredUser = {
      ...FIXTURE_USER,
      username: 'alice',
      lifetime_tokens_used: 0,
      max_total_tokens: 5_000_000,
    };
    const registerClient = setupFetch(() =>
      jsonResponse({ user: registeredUser }, 201),
    );
    await expect(
      registerClient.api.register({
        username: 'alice',
        password: 'Example-NewUser-2027!',
        invite_code: 'AETH-9K2MP-4P7QR-8R3XT-6V5NW',
      }),
    ).resolves.toEqual(registeredUser);
    expect(registerClient.calls[0]?.url).toBe('/api/auth/register');
    expect(registerClient.calls[0]?.init?.method).toBe('POST');

    const invalidInvite = setupFetch(() =>
      jsonResponse(
        errorBody('invalid_invite_code', INVALID_INVITE_CODE_MESSAGE),
        400,
      ),
    ).api;
    await expect(
      invalidInvite.register({
        username: 'alice',
        password: 'Example-NewUser-2027!',
        invite_code: 'BAD-CODE',
      }),
    ).rejects.toMatchObject({
      status: 400,
      code: 'invalid_invite_code',
      message: INVALID_INVITE_CODE_MESSAGE,
    });

    const dupUser = setupFetch(() =>
      jsonResponse(
        errorBody('username_already_exists', USERNAME_ALREADY_EXISTS_MESSAGE),
        409,
      ),
    ).api;
    await expect(
      dupUser.register({
        username: 'alice',
        password: 'Example-NewUser-2027!',
        invite_code: 'AETH-12345',
      }),
    ).rejects.toMatchObject({
      status: 409,
      code: 'username_already_exists',
      message: USERNAME_ALREADY_EXISTS_MESSAGE,
    });

    const disabledReg = setupFetch(() =>
      jsonResponse(
        errorBody('registration_disabled', REGISTRATION_DISABLED_MESSAGE),
        403,
      ),
    ).api;
    await expect(
      disabledReg.register({
        username: 'alice',
        password: 'Example-NewUser-2027!',
        invite_code: 'AETH-12345',
      }),
    ).rejects.toMatchObject({
      status: 403,
      code: 'registration_disabled',
      message: REGISTRATION_DISABLED_MESSAGE,
    });

    const capReached = setupFetch(() =>
      jsonResponse(
        errorBody(
          'registration_capacity_reached',
          REGISTRATION_CAPACITY_REACHED_MESSAGE,
        ),
        409,
      ),
    ).api;
    await expect(
      capReached.register({
        username: 'alice',
        password: 'Example-NewUser-2027!',
        invite_code: 'AETH-12345',
      }),
    ).rejects.toMatchObject({
      status: 409,
      code: 'registration_capacity_reached',
      message: REGISTRATION_CAPACITY_REACHED_MESSAGE,
    });

    const rateLimited = setupFetch(() =>
      jsonResponse(errorBody('rate_limited'), 429, { 'Retry-After': '45' }),
    ).api;
    await expect(
      rateLimited.register({
        username: 'alice',
        password: 'Example-NewUser-2027!',
        invite_code: 'AETH-12345',
      }),
    ).rejects.toMatchObject({
      status: 429,
      code: 'rate_limited',
      retryAfterSeconds: 45,
      message: registerRateLimitMessageFor(45),
    });
  });

  test('Should parse invite_requests_enabled and submit public invite requests with contract error mapping', async () => {
    expect(
      parseRegistrationConfig({
        mode: 'invite_only',
        invite_required: true,
        invite_requests_enabled: true,
      }),
    ).toEqual({
      mode: 'invite_only',
      invite_required: true,
      invite_requests_enabled: true,
    });
    expect(
      parseRegistrationConfig({
        mode: 'invite_only',
        invite_required: true,
        invite_requests_enabled: 'yes',
      }),
    ).toBeNull();
    expect(parseInviteRequestResponse({ status: 'submitted' })).toEqual({
      status: 'submitted',
    });
    expect(parseInviteRequestResponse({ status: 'ok' })).toBeNull();

    const okClient = setupFetch(() =>
      jsonResponse({ status: 'submitted' }, 201),
    );
    await expect(
      okClient.api.submitInviteRequest({
        applicant_name: 'Ada Lovelace',
        email: 'ada@example.com',
        reason: 'Building a portfolio site.',
        website: '',
      }),
    ).resolves.toEqual({ status: 'submitted' });
    expect(okClient.calls[0]?.url).toBe('/api/auth/invite-requests');
    expect(okClient.calls[0]?.init?.method).toBe('POST');
    expect(okClient.calls[0]?.init?.body).toBe(
      JSON.stringify({
        applicant_name: 'Ada Lovelace',
        email: 'ada@example.com',
        reason: 'Building a portfolio site.',
        website: '',
      }),
    );

    const badClient = setupFetch(() =>
      jsonResponse(errorBody('invalid_request', ''), 400),
    ).api;
    await expect(
      badClient.submitInviteRequest({
        applicant_name: '',
        email: 'bad',
        reason: '',
      }),
    ).rejects.toMatchObject({
      status: 400,
      code: 'invalid_request',
      message: INVITE_REQUEST_INVALID_REQUEST_MESSAGE,
    });

    const disabledClient = setupFetch(() =>
      jsonResponse(
        errorBody('registration_disabled', REGISTRATION_DISABLED_MESSAGE),
        403,
      ),
    ).api;
    await expect(
      disabledClient.submitInviteRequest({
        applicant_name: 'Ada',
        email: 'ada@example.com',
        reason: 'Portfolio',
      }),
    ).rejects.toMatchObject({
      status: 403,
      code: 'registration_disabled',
      message: REGISTRATION_DISABLED_MESSAGE,
    });

    const rateLimitedClient = setupFetch(() =>
      jsonResponse(errorBody('rate_limited'), 429, { 'Retry-After': '120' }),
    ).api;
    await expect(
      rateLimitedClient.submitInviteRequest({
        applicant_name: 'Ada',
        email: 'ada@example.com',
        reason: 'Portfolio',
      }),
    ).rejects.toMatchObject({
      status: 429,
      code: 'rate_limited',
      retryAfterSeconds: 120,
      message: inviteRequestRateLimitMessageFor(120),
    });

    const queueFullClient = setupFetch(() =>
      jsonResponse(
        errorBody(
          'invite_request_queue_full',
          INVITE_REQUEST_QUEUE_FULL_MESSAGE,
        ),
        503,
      ),
    ).api;
    await expect(
      queueFullClient.submitInviteRequest({
        applicant_name: 'Ada',
        email: 'ada@example.com',
        reason: 'Portfolio',
      }),
    ).rejects.toMatchObject({
      status: 503,
      code: 'invite_request_queue_full',
      message: INVITE_REQUEST_QUEUE_FULL_MESSAGE,
    });

    const unavailableClient = setupFetch(() =>
      jsonResponse(errorBody('service_unavailable'), 503),
    ).api;
    await expect(
      unavailableClient.submitInviteRequest({
        applicant_name: 'Ada',
        email: 'ada@example.com',
        reason: 'Portfolio',
      }),
    ).rejects.toMatchObject({
      status: 503,
      code: 'service_unavailable',
      message: INVITE_REQUEST_UNAVAILABLE_MESSAGE,
    });
  });
});
