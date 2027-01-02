import { env } from '@/shared/config/env';
import { buildApiUrl } from '@/shared/helpers/api-url';
import {
  currentAuthEpoch,
  notifyUnauthorized,
  runAuthRotation,
} from './auth-session';

export type AuthRole = 'user' | 'admin';

export interface AuthUser {
  id: string;
  username: string;
  role: AuthRole;
  lifetime_tokens_used?: number;
  max_total_tokens?: number | null;
}

export type RegistrationMode = 'invite_only' | 'disabled';

export interface RegistrationConfig {
  mode: RegistrationMode;
  invite_required: boolean;
  invite_requests_enabled?: boolean;
}

export interface RegisterPayload {
  username: string;
  password: string;
  invite_code: string;
}

export interface InviteRequestPayload {
  applicant_name: string;
  email: string;
  reason: string;
  website?: string;
}

export interface InviteRequestResponse {
  status: 'submitted';
}

export type AuthOperation =
  | 'me'
  | 'login'
  | 'logout'
  | 'change_password'
  | 'registration_config'
  | 'register'
  | 'invite_request';

export const INVALID_CREDENTIALS_MESSAGE = 'Invalid username or password.';
export const LOGIN_UNAVAILABLE_MESSAGE =
  'Sign in is temporarily unavailable. Please try again.';
export const LOGIN_NETWORK_MESSAGE =
  'Could not reach the server. Check your connection and try again.';
export const LOGIN_INVALID_REQUEST_MESSAGE =
  'The sign-in request was not valid. Check your username and password and try again.';
export const RATE_LIMIT_MESSAGE =
  'Too many sign-in attempts. Please wait a moment and try again.';
export const INVALID_INVITE_CODE_MESSAGE = 'Invalid or expired invite code.';
export const USERNAME_ALREADY_EXISTS_MESSAGE =
  'A user with this username already exists.';
export const REGISTRATION_DISABLED_MESSAGE =
  'Registration is currently disabled.';
export const REGISTRATION_CAPACITY_REACHED_MESSAGE =
  'Registration is currently at capacity. Please contact an administrator.';
export const REGISTER_INVALID_REQUEST_MESSAGE =
  'Check your username, password, and invite code and try again.';
export const REGISTER_RATE_LIMIT_MESSAGE =
  'Too many registration attempts. Please try again later.';
export const REGISTER_UNAVAILABLE_MESSAGE =
  'Registration is temporarily unavailable. Please try again.';
export const REGISTER_CONFIG_ERROR_MESSAGE =
  'Could not load registration settings.';
export const INVITE_REQUEST_INVALID_REQUEST_MESSAGE =
  'Check your name, email address, and reason and try again.';
export const INVITE_REQUEST_RATE_LIMIT_MESSAGE =
  'Too many invite requests. Please try again later.';
export const INVITE_REQUEST_QUEUE_FULL_MESSAGE =
  'Invite request queue is temporarily full. Please try again later.';
export const INVITE_REQUEST_UNAVAILABLE_MESSAGE =
  'Invite requests are temporarily unavailable. Please try again.';
export const AUTH_CHECK_UNAVAILABLE_MESSAGE =
  'The Aether service is temporarily unavailable. Please try again.';
export const AUTH_CHECK_ERROR_MESSAGE =
  'Could not check your session. Please try again.';
export const NETWORK_MESSAGE =
  'Could not reach the server. Check your connection and try again.';
export const LOGOUT_UNAVAILABLE_MESSAGE =
  'Sign out is temporarily unavailable. Please try again.';
export const LOGOUT_ERROR_MESSAGE = 'Could not sign out. Please try again.';
export const INVALID_CURRENT_PASSWORD_MESSAGE =
  'Current password is incorrect.';
export const PASSWORD_UNCHANGED_MESSAGE =
  'New password must be different from your current password.';
export const CHANGE_PASSWORD_INVALID_REQUEST_MESSAGE =
  'Check your current and new password and try again.';
export const CHANGE_PASSWORD_RATE_LIMIT_MESSAGE =
  'Too many password change attempts. Please wait a moment and try again.';
export const CHANGE_PASSWORD_UNAVAILABLE_MESSAGE =
  'Password change is temporarily unavailable. Please try again.';
export const CHANGE_PASSWORD_ERROR_MESSAGE =
  'Could not update your password. Please try again.';

export class AuthApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly retryAfterSeconds: number | null;

  constructor(
    code: string,
    message: string,
    status = 0,
    retryAfterSeconds: number | null = null,
  ) {
    super(message);
    this.name = 'AuthApiError';
    this.code = code;
    this.status = status;
    this.retryAfterSeconds = retryAfterSeconds;
  }
}

export function isUnauthenticatedAuthError(error: unknown): boolean {
  return (
    error instanceof AuthApiError &&
    error.code !== 'invalid_current_password' &&
    (error.status === 401 || error.code === 'not_authenticated')
  );
}

export function isAuthApiError(error: unknown): error is AuthApiError {
  return error instanceof AuthApiError;
}

function isAbortError(error: unknown): boolean {
  if (error instanceof DOMException && error.name === 'AbortError') return true;
  return (
    typeof error === 'object' &&
    error !== null &&
    'name' in error &&
    (error as { name?: unknown }).name === 'AbortError'
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function extractErrorEnvelope(payload: unknown): {
  code: string | null;
  message: string | null;
} {
  if (!isRecord(payload) || !isRecord(payload.error)) {
    return { code: null, message: null };
  }
  const { code, message } = payload.error;
  return {
    code: typeof code === 'string' ? code : null,
    message: typeof message === 'string' ? message : null,
  };
}

export function parseAuthUser(payload: unknown): AuthUser | null {
  if (!isRecord(payload) || !isRecord(payload.user)) return null;
  const { id, username, role, lifetime_tokens_used, max_total_tokens } =
    payload.user;
  if (typeof id !== 'string' || typeof username !== 'string') return null;
  const trimmedId = id.trim();
  const trimmedUsername = username.trim();
  if (
    trimmedId === '' ||
    trimmedId.length > 128 ||
    trimmedUsername === '' ||
    trimmedUsername.length > 128
  ) {
    return null;
  }
  if (role !== 'user' && role !== 'admin') return null;

  let parsedLifetimeUsed: number | undefined;
  if (lifetime_tokens_used !== undefined) {
    if (
      typeof lifetime_tokens_used !== 'number' ||
      !Number.isSafeInteger(lifetime_tokens_used) ||
      lifetime_tokens_used < 0
    ) {
      return null;
    }
    parsedLifetimeUsed = lifetime_tokens_used;
  }

  let parsedMaxTotalTokens: number | null | undefined;
  if (max_total_tokens !== undefined) {
    if (max_total_tokens === null) {
      parsedMaxTotalTokens = null;
    } else if (
      typeof max_total_tokens === 'number' &&
      Number.isSafeInteger(max_total_tokens) &&
      max_total_tokens >= 1
    ) {
      parsedMaxTotalTokens = max_total_tokens;
    } else {
      return null;
    }
  }

  return {
    id: trimmedId,
    username: trimmedUsername,
    role,
    ...(parsedLifetimeUsed !== undefined
      ? { lifetime_tokens_used: parsedLifetimeUsed }
      : {}),
    ...(parsedMaxTotalTokens !== undefined
      ? { max_total_tokens: parsedMaxTotalTokens }
      : {}),
  };
}

export function parseRegistrationConfig(
  payload: unknown,
): RegistrationConfig | null {
  if (!isRecord(payload)) return null;
  const { mode, invite_required, invite_requests_enabled } = payload;
  if (mode !== 'invite_only' && mode !== 'disabled') return null;
  if (typeof invite_required !== 'boolean') return null;
  if (
    invite_requests_enabled !== undefined &&
    typeof invite_requests_enabled !== 'boolean'
  ) {
    return null;
  }
  return {
    mode,
    invite_required,
    ...(invite_requests_enabled !== undefined
      ? { invite_requests_enabled }
      : {}),
  };
}

export function parseInviteRequestResponse(
  payload: unknown,
): InviteRequestResponse | null {
  if (!isRecord(payload)) return null;
  if (payload.status !== 'submitted') return null;
  return { status: 'submitted' };
}

export function retryAfterSeconds(
  retryAfterHeader: string | null,
): number | null {
  if (retryAfterHeader === null) return null;
  const trimmed = retryAfterHeader.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const seconds = Number.parseInt(trimmed, 10);
  if (!Number.isFinite(seconds) || seconds <= 0) return null;
  return seconds;
}

export function rateLimitMessageFor(seconds: number | null): string {
  if (seconds === null) return RATE_LIMIT_MESSAGE;
  const unit = seconds === 1 ? 'second' : 'seconds';
  return `Too many sign-in attempts. Please wait ${seconds} ${unit} and try again.`;
}

export function changePasswordRateLimitMessageFor(
  seconds: number | null,
): string {
  if (seconds === null) return CHANGE_PASSWORD_RATE_LIMIT_MESSAGE;
  const unit = seconds === 1 ? 'second' : 'seconds';
  return `Too many password change attempts. Please wait ${seconds} ${unit} and try again.`;
}

export function registerRateLimitMessageFor(seconds: number | null): string {
  if (seconds === null) return REGISTER_RATE_LIMIT_MESSAGE;
  const unit = seconds === 1 ? 'second' : 'seconds';
  return `Too many registration attempts. Please wait ${seconds} ${unit} and try again.`;
}

export function inviteRequestRateLimitMessageFor(
  seconds: number | null,
): string {
  if (seconds === null) return INVITE_REQUEST_RATE_LIMIT_MESSAGE;
  const unit = seconds === 1 ? 'second' : 'seconds';
  return `Too many invite requests. Please wait ${seconds} ${unit} and try again.`;
}

export function authErrorMessageFor(
  operation: AuthOperation,
  status: number,
  envelope: { code: string | null; message: string | null },
  retryAfter: string | null,
): { code: string; message: string } {
  if (status === 0) {
    return { code: 'network_error', message: NETWORK_MESSAGE };
  }
  if (operation === 'login') {
    if (status === 400) {
      return {
        code: envelope.code ?? 'invalid_request',
        message: LOGIN_INVALID_REQUEST_MESSAGE,
      };
    }
    if (status === 401) {
      return {
        code: envelope.code ?? 'invalid_credentials',
        message: INVALID_CREDENTIALS_MESSAGE,
      };
    }
    if (status === 429) {
      return {
        code: envelope.code ?? 'rate_limited',
        message: rateLimitMessageFor(retryAfterSeconds(retryAfter)),
      };
    }
    if (status >= 500) {
      return {
        code: envelope.code ?? 'service_unavailable',
        message: LOGIN_UNAVAILABLE_MESSAGE,
      };
    }
    return {
      code: envelope.code ?? 'login_failed',
      message: LOGIN_UNAVAILABLE_MESSAGE,
    };
  }
  if (operation === 'change_password') {
    if (status === 400) {
      if (envelope.code === 'password_unchanged') {
        return {
          code: 'password_unchanged',
          message: envelope.message?.trim() || PASSWORD_UNCHANGED_MESSAGE,
        };
      }
      return {
        code: envelope.code ?? 'invalid_request',
        message:
          envelope.message?.trim() || CHANGE_PASSWORD_INVALID_REQUEST_MESSAGE,
      };
    }
    if (status === 401) {
      if (envelope.code === 'invalid_current_password') {
        return {
          code: 'invalid_current_password',
          message: envelope.message?.trim() || INVALID_CURRENT_PASSWORD_MESSAGE,
        };
      }
      return {
        code: envelope.code ?? 'not_authenticated',
        message: 'Authentication required.',
      };
    }
    if (status === 429) {
      return {
        code: envelope.code ?? 'rate_limited',
        message: changePasswordRateLimitMessageFor(
          retryAfterSeconds(retryAfter),
        ),
      };
    }
    if (status >= 500) {
      return {
        code: envelope.code ?? 'service_unavailable',
        message: CHANGE_PASSWORD_UNAVAILABLE_MESSAGE,
      };
    }
    return {
      code: envelope.code ?? 'change_password_failed',
      message: CHANGE_PASSWORD_ERROR_MESSAGE,
    };
  }
  if (operation === 'register') {
    if (status === 400) {
      if (envelope.code === 'invalid_invite_code') {
        return {
          code: 'invalid_invite_code',
          message: envelope.message?.trim() || INVALID_INVITE_CODE_MESSAGE,
        };
      }
      return {
        code: envelope.code ?? 'invalid_request',
        message: envelope.message?.trim() || REGISTER_INVALID_REQUEST_MESSAGE,
      };
    }
    if (status === 401) {
      return {
        code: envelope.code ?? 'not_authenticated',
        message:
          envelope.message?.trim() ||
          'Account was created, but sign-in could not complete. Please sign in.',
      };
    }
    if (status === 403) {
      return {
        code: envelope.code ?? 'registration_disabled',
        message: envelope.message?.trim() || REGISTRATION_DISABLED_MESSAGE,
      };
    }
    if (status === 409) {
      if (envelope.code === 'username_already_exists') {
        return {
          code: 'username_already_exists',
          message: envelope.message?.trim() || USERNAME_ALREADY_EXISTS_MESSAGE,
        };
      }
      if (envelope.code === 'registration_capacity_reached') {
        return {
          code: 'registration_capacity_reached',
          message:
            envelope.message?.trim() || REGISTRATION_CAPACITY_REACHED_MESSAGE,
        };
      }
      return {
        code: envelope.code ?? 'register_failed',
        message: envelope.message?.trim() || REGISTER_UNAVAILABLE_MESSAGE,
      };
    }
    if (status === 429) {
      return {
        code: envelope.code ?? 'rate_limited',
        message: registerRateLimitMessageFor(retryAfterSeconds(retryAfter)),
      };
    }
    if (status >= 500) {
      return {
        code: envelope.code ?? 'service_unavailable',
        message: REGISTER_UNAVAILABLE_MESSAGE,
      };
    }
    return {
      code: envelope.code ?? 'register_failed',
      message: REGISTER_UNAVAILABLE_MESSAGE,
    };
  }
  if (operation === 'invite_request') {
    if (status === 400) {
      return {
        code: envelope.code ?? 'invalid_request',
        message:
          envelope.message?.trim() || INVITE_REQUEST_INVALID_REQUEST_MESSAGE,
      };
    }
    if (status === 403) {
      return {
        code: envelope.code ?? 'registration_disabled',
        message: envelope.message?.trim() || REGISTRATION_DISABLED_MESSAGE,
      };
    }
    if (status === 429) {
      return {
        code: envelope.code ?? 'rate_limited',
        message: inviteRequestRateLimitMessageFor(
          retryAfterSeconds(retryAfter),
        ),
      };
    }
    if (status === 503 && envelope.code === 'invite_request_queue_full') {
      return {
        code: 'invite_request_queue_full',
        message: envelope.message?.trim() || INVITE_REQUEST_QUEUE_FULL_MESSAGE,
      };
    }
    if (status >= 500) {
      return {
        code: envelope.code ?? 'service_unavailable',
        message: INVITE_REQUEST_UNAVAILABLE_MESSAGE,
      };
    }
    return {
      code: envelope.code ?? 'invite_request_failed',
      message: INVITE_REQUEST_UNAVAILABLE_MESSAGE,
    };
  }
  if (operation === 'registration_config') {
    return {
      code: envelope.code ?? 'registration_config_failed',
      message: REGISTER_CONFIG_ERROR_MESSAGE,
    };
  }
  if (operation === 'logout') {
    if (status >= 500) {
      return {
        code: envelope.code ?? 'service_unavailable',
        message: LOGOUT_UNAVAILABLE_MESSAGE,
      };
    }
    return {
      code: envelope.code ?? 'logout_failed',
      message: LOGOUT_ERROR_MESSAGE,
    };
  }
  if (status === 401) {
    return {
      code: envelope.code ?? 'not_authenticated',
      message: 'Authentication required.',
    };
  }
  if (status >= 500) {
    return {
      code: envelope.code ?? 'service_unavailable',
      message: AUTH_CHECK_UNAVAILABLE_MESSAGE,
    };
  }
  return {
    code: envelope.code ?? 'auth_check_failed',
    message: AUTH_CHECK_ERROR_MESSAGE,
  };
}

export interface ChangePasswordPayload {
  current_password: string;
  new_password: string;
}

export interface AuthApi {
  me: (signal?: AbortSignal) => Promise<AuthUser>;
  login: (credentials: {
    username: string;
    password: string;
  }) => Promise<AuthUser>;
  logout: () => Promise<void>;
  getRegistrationConfig: (signal?: AbortSignal) => Promise<RegistrationConfig>;
  register: (body: RegisterPayload, signal?: AbortSignal) => Promise<AuthUser>;
  submitInviteRequest: (
    body: InviteRequestPayload,
    signal?: AbortSignal,
  ) => Promise<InviteRequestResponse>;
  changePassword: (
    body: ChangePasswordPayload,
    signal?: AbortSignal,
  ) => Promise<AuthUser>;
}

const defaultFetch: typeof fetch = (input, init) =>
  globalThis.fetch(input, init);

export function createAuthApi(
  apiBase: string = env.API_URL,
  fetchImpl: typeof fetch = defaultFetch,
): AuthApi {
  const url = (path: string) => buildApiUrl(apiBase, path);

  async function send(
    operation: AuthOperation,
    path: string,
    init: RequestInit = {},
  ): Promise<{ status: number; payload: unknown }> {
    let response: Response;
    try {
      response = await fetchImpl(url(path), {
        ...init,
        credentials: 'same-origin',
        headers: {
          Accept: 'application/json',
          ...(init.body === undefined
            ? {}
            : { 'Content-Type': 'application/json' }),
          ...(init.headers ?? {}),
        },
      });
    } catch (error) {
      if (isAbortError(error)) throw error;
      const mapped = authErrorMessageFor(
        operation,
        0,
        { code: null, message: null },
        null,
      );
      throw new AuthApiError(mapped.code, mapped.message, 0);
    }

    let payload: unknown = null;
    if (response.status !== 204) {
      const text = await response.text();
      if (text !== '') {
        try {
          payload = JSON.parse(text);
        } catch {
          payload = null;
        }
      }
    }

    if (!response.ok) {
      const envelope = extractErrorEnvelope(payload);
      const retryAfter = response.headers.get('retry-after');
      const mapped = authErrorMessageFor(
        operation,
        response.status,
        envelope,
        retryAfter,
      );
      throw new AuthApiError(
        mapped.code,
        mapped.message,
        response.status,
        (operation === 'login' ||
          operation === 'change_password' ||
          operation === 'register' ||
          operation === 'invite_request') &&
          response.status === 429
          ? retryAfterSeconds(retryAfter)
          : null,
      );
    }
    return { status: response.status, payload };
  }

  return {
    async me(signal) {
      const { payload } = await send('me', '/auth/me', { signal });
      const user = parseAuthUser(payload);
      if (!user) {
        throw new AuthApiError(
          'auth_check_failed',
          AUTH_CHECK_ERROR_MESSAGE,
          200,
        );
      }
      return user;
    },

    async login({ username, password }) {
      const { payload } = await send('login', '/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      });
      const user = parseAuthUser(payload);
      if (!user) {
        throw new AuthApiError('login_failed', LOGIN_UNAVAILABLE_MESSAGE, 200);
      }
      return user;
    },

    async logout() {
      try {
        await send('logout', '/auth/logout', { method: 'POST' });
      } catch (error) {
        if (isAuthApiError(error) && error.status === 401) return;
        throw error;
      }
    },

    async getRegistrationConfig(signal) {
      const { payload } = await send(
        'registration_config',
        '/auth/registration-config',
        { signal, cache: 'no-store' },
      );
      const config = parseRegistrationConfig(payload);
      if (!config) {
        throw new AuthApiError(
          'registration_config_failed',
          REGISTER_CONFIG_ERROR_MESSAGE,
          200,
        );
      }
      return config;
    },

    async register({ username, password, invite_code }, signal) {
      const { payload } = await send('register', '/auth/register', {
        method: 'POST',
        body: JSON.stringify({ username, password, invite_code }),
        signal,
        cache: 'no-store',
      });
      const user = parseAuthUser(payload);
      if (!user) {
        throw new AuthApiError(
          'register_failed',
          REGISTER_UNAVAILABLE_MESSAGE,
          201,
        );
      }
      return user;
    },

    async submitInviteRequest(
      { applicant_name, email, reason, website },
      signal,
    ) {
      const { payload } = await send(
        'invite_request',
        '/auth/invite-requests',
        {
          method: 'POST',
          body: JSON.stringify({
            applicant_name,
            email,
            reason,
            website: website ?? '',
          }),
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseInviteRequestResponse(payload);
      if (!parsed) {
        throw new AuthApiError(
          'invite_request_failed',
          INVITE_REQUEST_UNAVAILABLE_MESSAGE,
          201,
        );
      }
      return parsed;
    },

    async changePassword({ current_password, new_password }, signal) {
      const requestEpoch = currentAuthEpoch();
      try {
        return await runAuthRotation(async () => {
          const { payload } = await send(
            'change_password',
            '/auth/change-password',
            {
              method: 'POST',
              body: JSON.stringify({ current_password, new_password }),
              signal,
              cache: 'no-store',
            },
          );
          const user = parseAuthUser(payload);
          if (!user) {
            throw new AuthApiError(
              'change_password_failed',
              CHANGE_PASSWORD_ERROR_MESSAGE,
              200,
            );
          }
          return user;
        });
      } catch (error) {
        if (isUnauthenticatedAuthError(error)) {
          notifyUnauthorized(requestEpoch);
        }
        throw error;
      }
    },
  };
}

export const authApi = createAuthApi();
