import {
  currentAuthEpoch,
  notifyUnauthorized,
} from '@/features/auth/auth-session';
import {
  buildShareQrUrl,
  parseSiteShareKit,
  SHARE_QR_SIZE,
  type ShareQrFormat,
  type SiteShareKit,
} from '@/features/share/share';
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
  parseSiteDataStats,
} from './data';
import {
  buildDataExportCsvPath,
  type ExportedSessionDataCsv,
  resolveExportCsvFilename,
} from './data-export';
import {
  ConsoleApiError,
  errorFromEnvelope,
  isAbortError,
  messageForErrorCode,
  networkError,
} from './errors';
import { isMessage, isSession, isTurnRecord } from './frames';
import { parseSessionNotifications } from './notifications';
import {
  type Message,
  type NotificationsPutBody,
  SESSION_LIMIT_DEFAULT,
  type Session,
  type SessionListResponse,
  type SessionNotifications,
  type SiteDataResponse,
  type SiteDataStatsResponse,
  type TurnRecord,
} from './types';
import { buildApiUrl } from './urls';

export interface GetSessionDataOptions {
  collection?: string;
  limit?: number;
  signal?: AbortSignal;
}

export interface GetSessionShareOptions {
  signal?: AbortSignal;
  fallbackTitle?: string;
}

export interface GetSessionShareQrOptions {
  route?: string | null;
  format?: ShareQrFormat;
  size?: number;
  signal?: AbortSignal;
}

export interface ExportSessionDataCsvOptions {
  collection?: string;
  signal?: AbortSignal;
}

export interface ConsoleApi {
  listSessions: (signal?: AbortSignal) => Promise<SessionListResponse>;
  createSession: (signal?: AbortSignal) => Promise<Session>;
  getSession: (id: string, signal?: AbortSignal) => Promise<Session>;
  getMessages: (id: string, signal?: AbortSignal) => Promise<Message[]>;
  sendMessage: (
    id: string,
    text: string,
    signal?: AbortSignal,
  ) => Promise<void>;
  getTurns: (id: string, signal?: AbortSignal) => Promise<TurnRecord[]>;
  getSessionData: (
    id: string,
    options?: GetSessionDataOptions,
  ) => Promise<SiteDataResponse>;
  getSessionDataStats: (
    id: string,
    signal?: AbortSignal,
  ) => Promise<SiteDataStatsResponse>;
  exportSessionDataCsv: (
    id: string,
    options?: ExportSessionDataCsvOptions,
  ) => Promise<ExportedSessionDataCsv>;
  getSessionNotifications: (
    id: string,
    signal?: AbortSignal,
  ) => Promise<SessionNotifications>;
  updateSessionNotifications: (
    id: string,
    body: NotificationsPutBody,
    signal?: AbortSignal,
  ) => Promise<SessionNotifications>;
  getUsageSessions: (signal?: AbortSignal) => Promise<UsageSessionsResponse>;
  getSessionConfig: (
    id: string,
    signal?: AbortSignal,
  ) => Promise<SessionRouteConfig>;
  getSessionShare: (
    id: string,
    options?: GetSessionShareOptions,
  ) => Promise<SiteShareKit>;
  getSessionShareQr: (
    id: string,
    options?: GetSessionShareQrOptions,
  ) => Promise<Blob>;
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

    async sendMessage(id, text, signal) {
      const trimmed = text.trim();
      if (trimmed === '') {
        throw new ConsoleApiError(
          'invalid_request',
          messageForErrorCode('invalid_request'),
          0,
        );
      }
      await request(`/sessions/${encodeURIComponent(id)}/messages`, {
        method: 'POST',
        body: JSON.stringify({ text: trimmed }),
        signal,
      });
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

    async getSessionDataStats(id, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/data/stats`,
        { signal, cache: 'no-store' },
      );
      const parsed = parseSiteDataStats(payload, { sessionId: id });
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async exportSessionDataCsv(id, options = {}) {
      const { collection, signal } = options;
      if (collection !== undefined && !isDataCollectionSlug(collection)) {
        throw new ConsoleApiError(
          'invalid_request',
          messageForErrorCode('invalid_request'),
          0,
        );
      }
      const requestEpoch = currentAuthEpoch();
      const exportUrl = url(buildDataExportCsvPath(id, collection));
      let response: Response;
      try {
        response = await fetchImpl(exportUrl, {
          method: 'GET',
          credentials: 'same-origin',
          cache: 'no-store',
          headers: { Accept: 'text/csv' },
          signal,
        });
      } catch (error) {
        if (isAbortError(error)) throw error;
        throw networkError();
      }

      if (!response.ok) {
        let payload: unknown = null;
        try {
          const text = await response.text();
          if (text !== '') {
            try {
              payload = JSON.parse(text);
            } catch {
              payload = null;
            }
          }
        } catch {
          payload = null;
        }
        const error = errorFromEnvelope(payload, response.status);
        if (response.status === 401) {
          notifyUnauthorized(requestEpoch);
        }
        throw error;
      }

      const contentType = (
        response.headers.get('Content-Type') ?? ''
      ).toLowerCase();
      if (contentType !== '' && !contentType.includes('text/csv')) {
        throw malformedResponseError();
      }
      let blob: Blob;
      try {
        blob = await response.blob();
      } catch (error) {
        if (isAbortError(error)) throw error;
        throw malformedResponseError();
      }
      if (blob.size === 0) throw malformedResponseError();
      const filename = resolveExportCsvFilename(
        response.headers.get('Content-Disposition'),
        id,
        collection,
      );
      return { blob, filename };
    },

    async getSessionNotifications(id, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/notifications`,
        { signal, cache: 'no-store' },
      );
      const parsed = parseSessionNotifications(payload, { sessionId: id });
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async updateSessionNotifications(id, body, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/notifications`,
        {
          method: 'PUT',
          body: JSON.stringify(body),
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseSessionNotifications(payload, { sessionId: id });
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

    async getSessionShare(id, options = {}) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/share`,
        {
          signal: options.signal,
          cache: 'no-store',
        },
      );
      const parsed = parseSiteShareKit(payload, {
        sessionId: id,
        ...(options.fallbackTitle !== undefined
          ? { fallbackTitle: options.fallbackTitle }
          : {}),
      });
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async getSessionShareQr(id, options = {}) {
      const requestEpoch = currentAuthEpoch();
      const format = options.format ?? 'png';
      const url = buildShareQrUrl(apiBase, id, {
        route: options.route,
        format,
        size: options.size ?? SHARE_QR_SIZE,
      });
      let response: Response;
      try {
        response = await fetchImpl(url, {
          method: 'GET',
          credentials: 'same-origin',
          cache: 'no-store',
          headers: {
            Accept: format === 'svg' ? 'image/svg+xml' : 'image/png',
          },
          signal: options.signal,
        });
      } catch (error) {
        if (isAbortError(error)) throw error;
        throw networkError();
      }

      if (!response.ok) {
        let payload: unknown = null;
        try {
          const text = await response.text();
          if (text !== '') {
            try {
              payload = JSON.parse(text);
            } catch {
              payload = null;
            }
          }
        } catch {
          payload = null;
        }
        const error = errorFromEnvelope(payload, response.status);
        if (response.status === 401) {
          notifyUnauthorized(requestEpoch);
        }
        throw error;
      }

      const expectedContentType =
        format === 'svg' ? 'image/svg+xml' : 'image/png';
      const contentType = (
        response.headers.get('Content-Type') ?? ''
      ).toLowerCase();
      if (!contentType.includes(expectedContentType)) {
        throw malformedResponseError();
      }
      let blob: Blob;
      try {
        blob = await response.blob();
      } catch (error) {
        if (isAbortError(error)) throw error;
        throw malformedResponseError();
      }
      if (blob.size === 0) throw malformedResponseError();
      return blob;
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
