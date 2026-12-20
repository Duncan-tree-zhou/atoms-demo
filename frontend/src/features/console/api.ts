import {
  currentAuthEpoch,
  notifyUnauthorized,
} from '@/features/auth/auth-session';
import { env } from '@/shared/config/env';
import {
  parseSessionRouteConfig,
  parseUsageSessionsResponse,
  type SessionRouteConfig,
  type UsageSessionsResponse,
} from './admin-types';
import {
  isDataCollectionSlug,
  isValidDataLimit,
  parseSiteDataResponse,
} from './data';
import {
  ConsoleApiError,
  errorFromEnvelope,
  isAbortError,
  messageForErrorCode,
  networkError,
} from './errors';
import { isMessage, isSession, isTurnRecord } from './frames';
import {
  type Message,
  SESSION_LIMIT_DEFAULT,
  type Session,
  type SessionListResponse,
  type SiteDataResponse,
  type TurnRecord,
} from './types';
import { buildApiUrl } from './urls';

export interface GetSessionDataOptions {
  collection?: string;
  limit?: number;
  signal?: AbortSignal;
}

export interface ConsoleApi {
  listSessions: (signal?: AbortSignal) => Promise<SessionListResponse>;
  createSession: (signal?: AbortSignal) => Promise<Session>;
  getSession: (id: string, signal?: AbortSignal) => Promise<Session>;
  getMessages: (id: string, signal?: AbortSignal) => Promise<Message[]>;
  getTurns: (id: string, signal?: AbortSignal) => Promise<TurnRecord[]>;
  getSessionData: (
    id: string,
    options?: GetSessionDataOptions,
  ) => Promise<SiteDataResponse>;
  getUsageSessions: (signal?: AbortSignal) => Promise<UsageSessionsResponse>;
  getSessionConfig: (
    id: string,
    signal?: AbortSignal,
  ) => Promise<SessionRouteConfig>;
  updateSessionConfig: (
    id: string,
    routeNames: string[],
    signal?: AbortSignal,
  ) => Promise<SessionRouteConfig>;
  approvePlan: (
    sessionId: string,
    planId: string,
    signal?: AbortSignal,
  ) => Promise<Session>;
  publishSession: (id: string, signal?: AbortSignal) => Promise<Session>;
  startSessionDeletion: (id: string, signal?: AbortSignal) => Promise<Session>;
  deleteSession: (id: string, signal?: AbortSignal) => Promise<void>;
}

const defaultFetch: typeof fetch = (input, init) =>
  globalThis.fetch(input, init);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function malformedResponseError(): ConsoleApiError {
  return new ConsoleApiError(
    'internal_error',
    messageForErrorCode('internal_error'),
    200,
  );
}

export function parseSessionLimit(value: unknown): number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1
    ? value
    : SESSION_LIMIT_DEFAULT;
}

export function createConsoleApi(
  apiBase: string = env.API_URL,
  fetchImpl: typeof fetch = defaultFetch,
): ConsoleApi {
  const url = (path: string) => buildApiUrl(apiBase, path);

  async function request(
    path: string,
    init: RequestInit = {},
  ): Promise<unknown> {
    const requestEpoch = currentAuthEpoch();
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
      throw networkError();
    }

    const text = await response.text();
    let payload: unknown = null;
    if (text !== '') {
      try {
        payload = JSON.parse(text);
      } catch {
        payload = null;
      }
    }

    if (!response.ok) {
      const error = errorFromEnvelope(payload, response.status);
      if (response.status === 401) {
        notifyUnauthorized(requestEpoch);
      }
      throw error;
    }
    if (text !== '' && payload === null) {
      throw malformedResponseError();
    }
    return payload;
  }

  return {
    async listSessions(signal) {
      const payload = await request('/sessions', {
        signal,
        cache: 'no-store',
      });
      if (!isRecord(payload) || !Array.isArray(payload.sessions)) {
        throw malformedResponseError();
      }
      const sessions = payload.sessions;
      if (!sessions.every(isSession)) throw malformedResponseError();
      return { sessions, limit: parseSessionLimit(payload.limit) };
    },

    async createSession(signal) {
      const payload = await request('/sessions', {
        method: 'POST',
        body: '{}',
        signal,
      });
      if (!isSession(payload)) throw malformedResponseError();
      return payload;
    },

    async getSession(id, signal) {
      const payload = await request(`/sessions/${encodeURIComponent(id)}`, {
        signal,
      });
      if (!isSession(payload)) throw malformedResponseError();
      return payload;
    },

    async getMessages(id, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/messages`,
        { signal },
      );
      if (!isRecord(payload) || !Array.isArray(payload.messages)) {
        throw malformedResponseError();
      }
      const messages = payload.messages;
      if (!messages.every(isMessage)) throw malformedResponseError();
      return messages;
    },

    async getTurns(id, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/turns`,
        { signal },
      );
      if (!isRecord(payload) || !Array.isArray(payload.turns)) {
        throw malformedResponseError();
      }
      const turns = payload.turns;
      if (!turns.every(isTurnRecord)) throw malformedResponseError();
      return turns;
    },

    async getSessionData(id, options = {}) {
      const { collection, limit, signal } = options;
      if (collection !== undefined && !isDataCollectionSlug(collection)) {
        throw new ConsoleApiError(
          'invalid_request',
          messageForErrorCode('invalid_request'),
          0,
        );
      }
      if (limit !== undefined && !isValidDataLimit(limit)) {
        throw new ConsoleApiError(
          'invalid_request',
          messageForErrorCode('invalid_request'),
          0,
        );
      }
      const query = new URLSearchParams();
      if (collection !== undefined) query.set('collection', collection);
      if (limit !== undefined) query.set('limit', String(limit));
      const queryString = query.toString();
      const path = `/sessions/${encodeURIComponent(id)}/data${
        queryString === '' ? '' : `?${queryString}`
      }`;
      const payload = await request(path, { signal });
      const parsed = parseSiteDataResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async getUsageSessions(signal) {
      const payload = await request('/usage/sessions', {
        signal,
        cache: 'no-store',
      });
      const parsed = parseUsageSessionsResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async getSessionConfig(id, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/config`,
        {
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseSessionRouteConfig(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async updateSessionConfig(id, routeNames, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/config`,
        {
          method: 'PUT',
          body: JSON.stringify({ route_names: routeNames }),
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseSessionRouteConfig(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async approvePlan(sessionId, planId, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(sessionId)}/plans/${encodeURIComponent(planId)}/approve`,
        { method: 'POST', signal },
      );
      if (!isSession(payload)) throw malformedResponseError();
      return payload;
    },

    async publishSession(id, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/publish`,
        { method: 'POST', signal },
      );
      if (!isSession(payload)) throw malformedResponseError();
      return payload;
    },

    async startSessionDeletion(id, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/delete`,
        { method: 'POST', signal },
      );
      if (!isSession(payload)) throw malformedResponseError();
      return payload;
    },

    async deleteSession(id, signal) {
      await request(`/sessions/${encodeURIComponent(id)}`, {
        method: 'DELETE',
        signal,
      });
    },
  };
}

export const consoleApi = createConsoleApi();
