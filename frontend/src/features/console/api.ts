import {
  currentAuthEpoch,
  notifyForbidden,
  notifyUnauthorized,
  waitForAuthRotation,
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
  type AdminInviteCreateBody,
  type AdminInviteCreateResponse,
  type AdminInviteRequestActionResponse,
  type AdminInviteRequestApproveBody,
  type AdminInviteRequestRejectBody,
  type AdminInviteRequestResendBody,
  type AdminInviteRequestStatusFilter,
  type AdminInviteRequestSummary,
  type AdminInviteRequestsResponse,
  type AdminInviteSummary,
  type AdminInvitesResponse,
  type AdminOverviewResponse,
  type AdminResetPasswordBody,
  type AdminSessionSummary,
  type AdminSessionsResponse,
  type AdminSessionsSort,
  type AdminUserCreateBody,
  type AdminUserPatchBody,
  type AdminUserPatchResponse,
  type AdminUserSummary,
  type AdminUsersResponse,
  parseAdminInviteCreateResponse,
  parseAdminInviteRequestActionResponse,
  parseAdminInviteRequestRejectResponse,
  parseAdminInviteRequestsResponse,
  parseAdminInviteRevokeResponse,
  parseAdminInvitesResponse,
  parseAdminOverviewResponse,
  parseAdminSessionSummary,
  parseAdminSessionsResponse,
  parseAdminUserPatchResponse,
  parseAdminUserResponse,
  parseAdminUsersResponse,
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
  exportCsvShortSessionId,
  parseContentDispositionFilename,
  resolveExportCsvFilename,
} from './data-export';
import {
  ConsoleApiError,
  errorFromEnvelope,
  isAbortError,
  isUnauthorizedError,
  messageForErrorCode,
  networkError,
} from './errors';
import { isMessage, isSession, isTurnRecord } from './frames';
import {
  buildMediaAssetContentUrl,
  MEDIA_MAX_PART_BYTES,
  parseMediaAsset,
  parseMediaAssetListResponse,
  parseMediaDeleteResult,
  parseMediaUploadInit,
  parseMediaUploadPartResult,
  validateMediaFileForUpload,
} from './media-assets';
import { parseSessionNotifications } from './notifications';
import {
  isMediaAssetActiveStatus,
  isMediaAssetKind,
  type MediaAsset,
  type MediaAssetActiveStatus,
  type MediaAssetKind,
  type MediaAssetListResponse,
  type MediaAssetVariantName,
  type MediaDeleteResult,
  type MediaUploadInit,
  type MediaUploadPartResult,
  type Message,
  type NotificationsPutBody,
  SESSION_LIMIT_DEFAULT,
  type Session,
  type SessionListResponse,
  type SessionNotifications,
  type SessionStatus,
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

export interface ExportedSessionTranscript {
  blob: Blob;
  filename: string;
}

export interface ListSessionAssetsOptions {
  kind?: MediaAssetKind;
  status?: MediaAssetActiveStatus;
  signal?: AbortSignal;
}

export interface MediaUploadInitBody {
  filename: string;
  size_bytes: number;
  declared_mime: string;
  display_name?: string | null;
  alt_text?: string | null;
  sha256?: string | null;
}

export interface UploadSessionAssetPartOptions {
  sha256?: string;
  signal?: AbortSignal;
}

export interface MediaUploadCompletePart {
  part_no: number;
  sha256?: string;
}

export interface MediaUploadCompleteBody {
  parts?: MediaUploadCompletePart[] | null;
  sha256?: string | null;
}

export interface MediaAssetUpdateBody {
  display_name?: string;
  alt_text?: string | null;
  tags?: string[];
}

export interface MediaUploadProgress {
  uploadedBytes: number;
  totalBytes: number;
  percent: number;
  partNo: number;
  totalParts: number;
  phase: 'init' | 'uploading' | 'completing';
}

export interface UploadSessionAssetOptions {
  displayName?: string | null;
  altText?: string | null;
  signal?: AbortSignal;
  onInit?: (init: MediaUploadInit) => void;
  onProgress?: (progress: MediaUploadProgress) => void;
}

export interface GetUsageSessionsOptions {
  ownerId?: string;
  signal?: AbortSignal;
}

export interface ListAdminSessionsOptions {
  ownerId?: string;
  status?: SessionStatus;
  q?: string;
  sort?: AdminSessionsSort;
  signal?: AbortSignal;
}

export interface ListAdminInviteRequestsOptions {
  status?: AdminInviteRequestStatusFilter;
  signal?: AbortSignal;
}

export interface ConsoleApi {
  listSessions: (signal?: AbortSignal) => Promise<SessionListResponse>;
  createSession: (signal?: AbortSignal) => Promise<Session>;
  getSession: (id: string, signal?: AbortSignal) => Promise<Session>;
  renameSession: (
    id: string,
    title: string,
    signal?: AbortSignal,
  ) => Promise<Session>;
  getMessages: (id: string, signal?: AbortSignal) => Promise<Message[]>;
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
  exportSessionTranscript: (
    id: string,
    signal?: AbortSignal,
  ) => Promise<ExportedSessionTranscript>;
  getSessionNotifications: (
    id: string,
    signal?: AbortSignal,
  ) => Promise<SessionNotifications>;
  updateSessionNotifications: (
    id: string,
    body: NotificationsPutBody,
    signal?: AbortSignal,
  ) => Promise<SessionNotifications>;
  getUsageSessions: (
    options?: AbortSignal | GetUsageSessionsOptions,
  ) => Promise<UsageSessionsResponse>;
  getAdminOverview: (signal?: AbortSignal) => Promise<AdminOverviewResponse>;
  listAdminSessions: (
    options?: ListAdminSessionsOptions,
  ) => Promise<AdminSessionsResponse>;
  getAdminSession: (
    id: string,
    signal?: AbortSignal,
  ) => Promise<AdminSessionSummary>;
  getAdminSessionMessages: (
    id: string,
    signal?: AbortSignal,
  ) => Promise<Message[]>;
  exportAdminSessionTranscript: (
    id: string,
    signal?: AbortSignal,
  ) => Promise<ExportedSessionTranscript>;
  getAdminSessionData: (
    id: string,
    options?: GetSessionDataOptions,
  ) => Promise<SiteDataResponse>;
  getAdminSessionDataStats: (
    id: string,
    signal?: AbortSignal,
  ) => Promise<SiteDataStatsResponse>;
  exportAdminSessionDataCsv: (
    id: string,
    options?: ExportSessionDataCsvOptions,
  ) => Promise<ExportedSessionDataCsv>;
  startAdminSessionDeletion: (
    id: string,
    signal?: AbortSignal,
  ) => Promise<Session>;
  deleteAdminSession: (id: string, signal?: AbortSignal) => Promise<void>;
  listAdminUsers: (signal?: AbortSignal) => Promise<AdminUsersResponse>;
  createAdminUser: (
    body: AdminUserCreateBody,
    signal?: AbortSignal,
  ) => Promise<AdminUserSummary>;
  updateAdminUser: (
    userId: string,
    body: AdminUserPatchBody,
    signal?: AbortSignal,
  ) => Promise<AdminUserPatchResponse>;
  resetAdminUserPassword: (
    userId: string,
    body: AdminResetPasswordBody,
    signal?: AbortSignal,
  ) => Promise<AdminUserSummary>;
  revokeAdminUserSessions: (
    userId: string,
    signal?: AbortSignal,
  ) => Promise<AdminUserSummary>;
  deleteAdminUser: (userId: string, signal?: AbortSignal) => Promise<void>;
  listAdminInvites: (signal?: AbortSignal) => Promise<AdminInvitesResponse>;
  createAdminInvite: (
    body?: AdminInviteCreateBody,
    signal?: AbortSignal,
  ) => Promise<AdminInviteCreateResponse>;
  revokeAdminInvite: (
    inviteId: string,
    signal?: AbortSignal,
  ) => Promise<AdminInviteSummary>;
  listAdminInviteRequests: (
    options?: ListAdminInviteRequestsOptions,
  ) => Promise<AdminInviteRequestsResponse>;
  approveAdminInviteRequest: (
    requestId: string,
    body?: AdminInviteRequestApproveBody,
    signal?: AbortSignal,
  ) => Promise<AdminInviteRequestActionResponse>;
  resendAdminInviteRequest: (
    requestId: string,
    body?: AdminInviteRequestResendBody,
    signal?: AbortSignal,
  ) => Promise<AdminInviteRequestActionResponse>;
  rejectAdminInviteRequest: (
    requestId: string,
    body?: AdminInviteRequestRejectBody,
    signal?: AbortSignal,
  ) => Promise<AdminInviteRequestSummary>;
  deleteAdminInviteRequest: (
    requestId: string,
    signal?: AbortSignal,
  ) => Promise<void>;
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
  listSessionAssets: (
    id: string,
    options?: ListSessionAssetsOptions,
  ) => Promise<MediaAssetListResponse>;
  initSessionAssetUpload: (
    id: string,
    body: MediaUploadInitBody,
    signal?: AbortSignal,
  ) => Promise<MediaUploadInit>;
  uploadSessionAssetPart: (
    id: string,
    uploadId: string,
    partNo: number,
    chunk: Blob | Uint8Array | ArrayBuffer,
    options?: UploadSessionAssetPartOptions,
  ) => Promise<MediaUploadPartResult>;
  completeSessionAssetUpload: (
    id: string,
    uploadId: string,
    body?: MediaUploadCompleteBody,
    signal?: AbortSignal,
  ) => Promise<MediaAsset>;
  abortSessionAssetUpload: (
    id: string,
    uploadId: string,
    signal?: AbortSignal,
  ) => Promise<void>;
  getSessionAsset: (
    id: string,
    assetId: string,
    signal?: AbortSignal,
  ) => Promise<MediaAsset>;
  updateSessionAsset: (
    id: string,
    assetId: string,
    body: MediaAssetUpdateBody,
    signal?: AbortSignal,
  ) => Promise<MediaAsset>;
  deleteSessionAsset: (
    id: string,
    assetId: string,
    signal?: AbortSignal,
  ) => Promise<MediaDeleteResult>;
  getSessionAssetContentUrl: (
    id: string,
    assetId: string,
    variant?: MediaAssetVariantName,
  ) => string;
  uploadSessionAsset: (
    id: string,
    file: File,
    options?: UploadSessionAssetOptions,
  ) => Promise<MediaAsset>;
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

const TRANSCRIPT_MAX_FILENAME_LENGTH = 120;
const TRANSCRIPT_PATH_SEPARATOR_PATTERN = /[\\/]+/g;
const TRANSCRIPT_UNSAFE_FILENAME_CHAR_PATTERN = /[^A-Za-z0-9._-]+/g;
const TRANSCRIPT_MULTIPLE_HYPHEN_PATTERN = /-{2,}/g;
const TRANSCRIPT_SAFE_STEM_CHAR_PATTERN = /[A-Za-z0-9]/;
const TRANSCRIPT_RESERVED_WINDOWS_NAME_PATTERN =
  /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i;
const SAFE_TRANSCRIPT_FILENAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]*\.md$/;

function isStrippedFilenameControlCode(code: number): boolean {
  return (
    code <= 0x1f ||
    (code >= 0x7f && code <= 0x9f) ||
    code === 0x06_1c ||
    (code >= 0x20_0b && code <= 0x20_0f) ||
    (code >= 0x20_2a && code <= 0x20_2e) ||
    (code >= 0x20_60 && code <= 0x20_6f) ||
    code === 0xfe_ff
  );
}

function stripFilenameControlCharacters(value: string): string {
  let result = '';
  for (const character of value) {
    const code = character.charCodeAt(0);
    if (isStrippedFilenameControlCode(code)) continue;
    result += character;
  }
  return result;
}

/** Contract fallback filename `aether-<first-8-hex-chars>-transcript.md`. */
export function transcriptFallbackFilename(sessionId: string): string {
  return `aether-${exportCsvShortSessionId(sessionId)}-transcript.md`;
}

function safeFallbackTranscriptFilename(fallback: string): string {
  const stripped = stripFilenameControlCharacters(fallback)
    .replace(TRANSCRIPT_PATH_SEPARATOR_PATTERN, '-')
    .trim()
    .replace(TRANSCRIPT_UNSAFE_FILENAME_CHAR_PATTERN, '-')
    .replace(/\.{2,}/g, '.')
    .replace(TRANSCRIPT_MULTIPLE_HYPHEN_PATTERN, '-')
    .replace(/^[.-]+/, '')
    .replace(/[.-]+$/, '');
  const stem = /\.md$/i.test(stripped) ? stripped.slice(0, -3) : stripped;
  if (!TRANSCRIPT_SAFE_STEM_CHAR_PATTERN.test(stem)) return 'download.md';
  let value = `${stem
    .slice(0, TRANSCRIPT_MAX_FILENAME_LENGTH - 3)
    .replace(/[.-]+$/, '')}.md`;
  if (!TRANSCRIPT_SAFE_STEM_CHAR_PATTERN.test(value.slice(0, -3))) {
    return 'download.md';
  }
  if (!SAFE_TRANSCRIPT_FILENAME_PATTERN.test(value)) value = 'download.md';
  return value;
}

/**
 * Sanitizes a candidate transcript download filename into a single safe `.md`
 * basename following the same rules as the CSV export sanitizer: removes
 * control/bidi/format characters and path separators, replaces unsafe
 * characters, rejects dot-only/traversal/reserved device-name results,
 * requires a meaningful ASCII stem (otherwise falls back), forces `.md`, and
 * caps the length.
 */
export function sanitizeTranscriptFilename(
  raw: string | null | undefined,
  fallback: string,
): string {
  const safeFallback = safeFallbackTranscriptFilename(fallback);
  if (typeof raw !== 'string') return safeFallback;
  const cleaned = stripFilenameControlCharacters(raw)
    .replace(TRANSCRIPT_PATH_SEPARATOR_PATTERN, '-')
    .trim();
  if (cleaned === '') return safeFallback;
  const withoutExtension = /\.md$/i.test(cleaned)
    ? cleaned.slice(0, -3)
    : cleaned;
  let stem = withoutExtension
    .replace(TRANSCRIPT_UNSAFE_FILENAME_CHAR_PATTERN, '-')
    .replace(/\.{2,}/g, '.')
    .replace(TRANSCRIPT_MULTIPLE_HYPHEN_PATTERN, '-')
    .replace(/^[.-]+/, '')
    .replace(/[.-]+$/, '');
  if (!TRANSCRIPT_SAFE_STEM_CHAR_PATTERN.test(stem)) return safeFallback;
  const reservedCandidate = stem.split('.')[0] ?? '';
  if (TRANSCRIPT_RESERVED_WINDOWS_NAME_PATTERN.test(reservedCandidate.trim())) {
    return safeFallback;
  }
  if (stem.length > TRANSCRIPT_MAX_FILENAME_LENGTH - 3) {
    stem = stem
      .slice(0, TRANSCRIPT_MAX_FILENAME_LENGTH - 3)
      .replace(/[.-]+$/, '');
  }
  if (!TRANSCRIPT_SAFE_STEM_CHAR_PATTERN.test(stem)) return safeFallback;
  const value = `${stem}.md`;
  if (!SAFE_TRANSCRIPT_FILENAME_PATTERN.test(value)) return safeFallback;
  return value;
}

/**
 * Resolves the transcript download filename from the response header,
 * sanitizing it and falling back to the contract filename when
 * missing/unsafe.
 */
export function resolveTranscriptFilename(
  header: string | null | undefined,
  sessionId: string,
): string {
  const fallback = transcriptFallbackFilename(sessionId);
  const parsed = parseContentDispositionFilename(header);
  return sanitizeTranscriptFilename(parsed, fallback);
}

function isAdminApiPath(path: string): boolean {
  return (
    path === '/admin' ||
    path.startsWith('/admin/') ||
    path.startsWith('/admin?') ||
    path.startsWith('/usage/')
  );
}

export function createConsoleApi(
  apiBase: string = env.API_URL,
  fetchImpl: typeof fetch = defaultFetch,
): ConsoleApi {
  const url = (path: string) => buildApiUrl(apiBase, path);

  async function notifyIfUnauthorized(
    error: ConsoleApiError,
    requestEpoch: number,
  ): Promise<void> {
    if (!isUnauthorizedError(error)) return;
    await waitForAuthRotation();
    notifyUnauthorized(requestEpoch);
  }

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
        await notifyIfUnauthorized(error, requestEpoch);
      } else if (response.status === 403 && isAdminApiPath(path)) {
        notifyForbidden(requestEpoch);
      }
      throw error;
    }
    if (text !== '' && payload === null) {
      throw malformedResponseError();
    }
    return payload;
  }

  async function fetchBinaryDownload(
    path: string,
    accept: string,
    expectedContentType: string,
    signal?: AbortSignal,
  ): Promise<{ blob: Blob; contentDisposition: string | null }> {
    const requestEpoch = currentAuthEpoch();
    let response: Response;
    try {
      response = await fetchImpl(url(path), {
        method: 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { Accept: accept },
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
        await notifyIfUnauthorized(error, requestEpoch);
      } else if (response.status === 403 && isAdminApiPath(path)) {
        notifyForbidden(requestEpoch);
      }
      throw error;
    }

    const contentType = (
      response.headers.get('Content-Type') ?? ''
    ).toLowerCase();
    if (contentType !== '' && !contentType.includes(expectedContentType)) {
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
    return {
      blob,
      contentDisposition: response.headers.get('Content-Disposition'),
    };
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

    async renameSession(id, title, signal) {
      const payload = await request(`/sessions/${encodeURIComponent(id)}`, {
        method: 'PATCH',
        body: JSON.stringify({ title }),
        signal,
        cache: 'no-store',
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
          await notifyIfUnauthorized(error, requestEpoch);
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

    async exportSessionTranscript(id, signal) {
      const requestEpoch = currentAuthEpoch();
      const exportUrl = url(
        `/sessions/${encodeURIComponent(id)}/transcript.md`,
      );
      let response: Response;
      try {
        response = await fetchImpl(exportUrl, {
          method: 'GET',
          credentials: 'same-origin',
          cache: 'no-store',
          headers: { Accept: 'text/markdown' },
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
          await notifyIfUnauthorized(error, requestEpoch);
        }
        throw error;
      }

      const contentType = (
        response.headers.get('Content-Type') ?? ''
      ).toLowerCase();
      if (contentType !== '' && !contentType.includes('text/markdown')) {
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
      const filename = resolveTranscriptFilename(
        response.headers.get('Content-Disposition'),
        id,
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

    async getUsageSessions(options) {
      const isSignal =
        options !== undefined &&
        typeof options === 'object' &&
        'aborted' in options;
      const signal = isSignal ? options : options?.signal;
      const ownerId = isSignal ? undefined : options?.ownerId;
      const query = new URLSearchParams();
      if (ownerId !== undefined && ownerId.trim() !== '') {
        query.set('owner_id', ownerId.trim());
      }
      const queryString = query.toString();
      const path = `/usage/sessions${queryString === '' ? '' : `?${queryString}`}`;
      const payload = await request(path, {
        signal,
        cache: 'no-store',
      });
      const parsed = parseUsageSessionsResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async getAdminOverview(signal) {
      const payload = await request('/admin/overview', {
        signal,
        cache: 'no-store',
      });
      const parsed = parseAdminOverviewResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async listAdminSessions(options = {}) {
      const query = new URLSearchParams();
      if (options.ownerId !== undefined && options.ownerId.trim() !== '') {
        query.set('owner_id', options.ownerId.trim());
      }
      if (options.status !== undefined) {
        query.set('status', options.status);
      }
      if (options.q !== undefined && options.q.trim() !== '') {
        query.set('q', options.q.trim());
      }
      if (options.sort !== undefined) {
        query.set('sort', options.sort);
      }
      const queryString = query.toString();
      const path = `/admin/sessions${queryString === '' ? '' : `?${queryString}`}`;
      const payload = await request(path, {
        signal: options.signal,
        cache: 'no-store',
      });
      const parsed = parseAdminSessionsResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async getAdminSession(id, signal) {
      const payload = await request(
        `/admin/sessions/${encodeURIComponent(id)}`,
        { signal, cache: 'no-store' },
      );
      const parsed = parseAdminSessionSummary(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async getAdminSessionMessages(id, signal) {
      const payload = await request(
        `/admin/sessions/${encodeURIComponent(id)}/messages`,
        { signal, cache: 'no-store' },
      );
      if (!isRecord(payload) || !Array.isArray(payload.messages)) {
        throw malformedResponseError();
      }
      const messages = payload.messages;
      if (!messages.every(isMessage)) throw malformedResponseError();
      return messages;
    },

    async exportAdminSessionTranscript(id, signal) {
      const { blob, contentDisposition } = await fetchBinaryDownload(
        `/admin/sessions/${encodeURIComponent(id)}/transcript.md`,
        'text/markdown',
        'text/markdown',
        signal,
      );
      const filename = resolveTranscriptFilename(contentDisposition, id);
      return { blob, filename };
    },

    async getAdminSessionData(id, options = {}) {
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
      const path = `/admin/sessions/${encodeURIComponent(id)}/data${
        queryString === '' ? '' : `?${queryString}`
      }`;
      const payload = await request(path, { signal, cache: 'no-store' });
      const parsed = parseSiteDataResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async getAdminSessionDataStats(id, signal) {
      const payload = await request(
        `/admin/sessions/${encodeURIComponent(id)}/data/stats`,
        { signal, cache: 'no-store' },
      );
      const parsed = parseSiteDataStats(payload, { sessionId: id });
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async exportAdminSessionDataCsv(id, options = {}) {
      const { collection, signal } = options;
      if (collection !== undefined && !isDataCollectionSlug(collection)) {
        throw new ConsoleApiError(
          'invalid_request',
          messageForErrorCode('invalid_request'),
          0,
        );
      }
      const query = new URLSearchParams();
      if (collection !== undefined) query.set('collection', collection);
      const queryString = query.toString();
      const path = `/admin/sessions/${encodeURIComponent(id)}/data/export.csv${
        queryString === '' ? '' : `?${queryString}`
      }`;
      const { blob, contentDisposition } = await fetchBinaryDownload(
        path,
        'text/csv',
        'text/csv',
        signal,
      );
      const filename = resolveExportCsvFilename(
        contentDisposition,
        id,
        collection,
      );
      return { blob, filename };
    },

    async startAdminSessionDeletion(id, signal) {
      const payload = await request(
        `/admin/sessions/${encodeURIComponent(id)}/delete`,
        { method: 'POST', signal, cache: 'no-store' },
      );
      if (!isSession(payload)) throw malformedResponseError();
      return payload;
    },

    async deleteAdminSession(id, signal) {
      await request(`/admin/sessions/${encodeURIComponent(id)}`, {
        method: 'DELETE',
        signal,
        cache: 'no-store',
      });
    },

    async listAdminUsers(signal) {
      const payload = await request('/admin/users', {
        signal,
        cache: 'no-store',
      });
      const parsed = parseAdminUsersResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async createAdminUser(body, signal) {
      const payload = await request('/admin/users', {
        method: 'POST',
        body: JSON.stringify(body),
        signal,
        cache: 'no-store',
      });
      const parsed = parseAdminUserResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed.user;
    },

    async updateAdminUser(userId, body, signal) {
      const payload = await request(
        `/admin/users/${encodeURIComponent(userId)}`,
        {
          method: 'PATCH',
          body: JSON.stringify(body),
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseAdminUserPatchResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async resetAdminUserPassword(userId, body, signal) {
      const payload = await request(
        `/admin/users/${encodeURIComponent(userId)}/reset-password`,
        {
          method: 'POST',
          body: JSON.stringify(body),
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseAdminUserResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed.user;
    },

    async revokeAdminUserSessions(userId, signal) {
      const payload = await request(
        `/admin/users/${encodeURIComponent(userId)}/revoke-sessions`,
        {
          method: 'POST',
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseAdminUserResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed.user;
    },

    async deleteAdminUser(userId, signal) {
      await request(`/admin/users/${encodeURIComponent(userId)}`, {
        method: 'DELETE',
        signal,
        cache: 'no-store',
      });
    },

    async listAdminInvites(signal) {
      const payload = await request('/admin/invites', {
        signal,
        cache: 'no-store',
      });
      const parsed = parseAdminInvitesResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async createAdminInvite(body, signal) {
      const payload = await request('/admin/invites', {
        method: 'POST',
        body: JSON.stringify(body ?? {}),
        signal,
        cache: 'no-store',
      });
      const parsed = parseAdminInviteCreateResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async revokeAdminInvite(inviteId, signal) {
      const payload = await request(
        `/admin/invites/${encodeURIComponent(inviteId)}/revoke`,
        {
          method: 'POST',
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseAdminInviteRevokeResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed.invite;
    },

    async listAdminInviteRequests(options = {}) {
      const query = new URLSearchParams();
      if (options.status !== undefined && options.status !== 'all') {
        query.set('status', options.status);
      }
      const queryString = query.toString();
      const path = `/admin/invite-requests${queryString === '' ? '' : `?${queryString}`}`;
      const payload = await request(path, {
        signal: options.signal,
        cache: 'no-store',
      });
      const parsed = parseAdminInviteRequestsResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async approveAdminInviteRequest(requestId, body, signal) {
      const payload = await request(
        `/admin/invite-requests/${encodeURIComponent(requestId)}/approve`,
        {
          method: 'POST',
          body: JSON.stringify(body ?? {}),
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseAdminInviteRequestActionResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async resendAdminInviteRequest(requestId, body, signal) {
      const payload = await request(
        `/admin/invite-requests/${encodeURIComponent(requestId)}/resend`,
        {
          method: 'POST',
          body: JSON.stringify(body ?? {}),
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseAdminInviteRequestActionResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async rejectAdminInviteRequest(requestId, body, signal) {
      const payload = await request(
        `/admin/invite-requests/${encodeURIComponent(requestId)}/reject`,
        {
          method: 'POST',
          body: JSON.stringify(body ?? {}),
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseAdminInviteRequestRejectResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed.request;
    },

    async deleteAdminInviteRequest(requestId, signal) {
      await request(`/admin/invite-requests/${encodeURIComponent(requestId)}`, {
        method: 'DELETE',
        signal,
        cache: 'no-store',
      });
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
          await notifyIfUnauthorized(error, requestEpoch);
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

    async listSessionAssets(id, options = {}) {
      const { kind, status, signal } = options;
      if (kind !== undefined && !isMediaAssetKind(kind)) {
        throw new ConsoleApiError(
          'invalid_request',
          messageForErrorCode('invalid_request'),
          0,
        );
      }
      if (status !== undefined && !isMediaAssetActiveStatus(status)) {
        throw new ConsoleApiError(
          'invalid_request',
          messageForErrorCode('invalid_request'),
          0,
        );
      }
      const query = new URLSearchParams();
      if (kind !== undefined) query.set('kind', kind);
      if (status !== undefined) query.set('status', status);
      const queryString = query.toString();
      const path = `/sessions/${encodeURIComponent(id)}/assets${
        queryString === '' ? '' : `?${queryString}`
      }`;
      const payload = await request(path, { signal, cache: 'no-store' });
      const parsed = parseMediaAssetListResponse(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async initSessionAssetUpload(id, body, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/assets/uploads`,
        {
          method: 'POST',
          body: JSON.stringify(body),
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseMediaUploadInit(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async uploadSessionAssetPart(id, uploadId, partNo, chunk, options = {}) {
      if (!Number.isInteger(partNo) || partNo < 1) {
        throw new ConsoleApiError(
          'invalid_request',
          messageForErrorCode('invalid_request'),
          0,
        );
      }
      const requestEpoch = currentAuthEpoch();
      const partUrl = url(
        `/sessions/${encodeURIComponent(id)}/assets/uploads/${encodeURIComponent(uploadId)}/parts/${partNo}`,
      );
      const body: BodyInit =
        chunk instanceof Uint8Array
          ? new Blob([
              chunk.buffer.slice(
                chunk.byteOffset,
                chunk.byteOffset + chunk.byteLength,
              ) as ArrayBuffer,
            ])
          : chunk;
      let response: Response;
      try {
        response = await fetchImpl(partUrl, {
          method: 'PUT',
          credentials: 'same-origin',
          cache: 'no-store',
          headers: {
            Accept: 'application/json',
            'Content-Type': 'application/octet-stream',
            ...(options.sha256 ? { 'X-Part-Sha256': options.sha256 } : {}),
          },
          body,
          signal: options.signal,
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
          await notifyIfUnauthorized(error, requestEpoch);
        }
        throw error;
      }
      const parsed = parseMediaUploadPartResult(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async completeSessionAssetUpload(id, uploadId, body, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/assets/uploads/${encodeURIComponent(uploadId)}/complete`,
        {
          method: 'POST',
          ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseMediaAsset(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async abortSessionAssetUpload(id, uploadId, signal) {
      await request(
        `/sessions/${encodeURIComponent(id)}/assets/uploads/${encodeURIComponent(uploadId)}`,
        {
          method: 'DELETE',
          signal,
          cache: 'no-store',
        },
      );
    },

    async getSessionAsset(id, assetId, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/assets/${encodeURIComponent(assetId)}`,
        { signal, cache: 'no-store' },
      );
      const parsed = parseMediaAsset(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async updateSessionAsset(id, assetId, body, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/assets/${encodeURIComponent(assetId)}`,
        {
          method: 'PATCH',
          body: JSON.stringify(body),
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseMediaAsset(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    async deleteSessionAsset(id, assetId, signal) {
      const payload = await request(
        `/sessions/${encodeURIComponent(id)}/assets/${encodeURIComponent(assetId)}`,
        {
          method: 'DELETE',
          signal,
          cache: 'no-store',
        },
      );
      const parsed = parseMediaDeleteResult(payload);
      if (!parsed) throw malformedResponseError();
      return parsed;
    },

    getSessionAssetContentUrl(id, assetId, variant) {
      return buildMediaAssetContentUrl(id, assetId, variant, apiBase);
    },

    async uploadSessionAsset(id, file, options = {}) {
      return uploadSessionAssetWithApi(this, id, file, options);
    },
  };
}

function createUploadAbortError(): DOMException {
  return new DOMException('Upload cancelled.', 'AbortError');
}

function shouldAbortServerUploadOnError(error: unknown): boolean {
  if (!(error instanceof ConsoleApiError)) return true;
  if (
    error.status === 401 ||
    error.code === 'not_authenticated' ||
    error.code === 'session_deleting' ||
    error.code === 'upload_not_found'
  ) {
    return false;
  }
  // Synchronous complete validation failures (415/422) already abort and clean
  // up the uncommitted upload on the server per contract.
  if (
    (error.status === 415 && error.code === 'unsupported_media_type') ||
    (error.status === 422 && error.code === 'media_validation_failed')
  ) {
    return false;
  }
  return true;
}

export async function uploadSessionAssetWithApi(
  api: Pick<
    ConsoleApi,
    | 'initSessionAssetUpload'
    | 'uploadSessionAssetPart'
    | 'completeSessionAssetUpload'
    | 'abortSessionAssetUpload'
  >,
  sessionId: string,
  file: File,
  options: UploadSessionAssetOptions = {},
): Promise<MediaAsset> {
  const { displayName, altText, signal, onInit, onProgress } = options;
  const validated = validateMediaFileForUpload(file);
  if (!validated.ok) {
    throw new ConsoleApiError(
      validated.code,
      validated.message,
      0,
      validated.message,
    );
  }
  if (signal?.aborted) {
    throw createUploadAbortError();
  }

  onProgress?.({
    uploadedBytes: 0,
    totalBytes: file.size,
    percent: 0,
    partNo: 0,
    totalParts: 1,
    phase: 'init',
  });

  const init = await api.initSessionAssetUpload(
    sessionId,
    {
      filename: file.name,
      size_bytes: file.size,
      declared_mime: validated.mimeType,
      ...(displayName !== undefined ? { display_name: displayName } : {}),
      ...(altText !== undefined ? { alt_text: altText } : {}),
    },
    signal,
  );
  onInit?.(init);

  const abortOnServer = async () => {
    try {
      await api.abortSessionAssetUpload(sessionId, init.upload_id);
    } catch {
      // Best-effort cleanup when an upload is cancelled.
    }
  };

  if (signal?.aborted) {
    await abortOnServer();
    throw createUploadAbortError();
  }

  const partSize = Math.min(
    Math.max(1, init.part_size_bytes),
    MEDIA_MAX_PART_BYTES,
  );
  const totalParts = Math.max(1, Math.ceil(file.size / partSize));
  if (totalParts > init.max_parts) {
    await abortOnServer();
    throw new ConsoleApiError(
      'payload_too_large',
      'File requires more upload parts than the server allows.',
      0,
    );
  }

  onProgress?.({
    uploadedBytes: 0,
    totalBytes: file.size,
    percent: 0,
    partNo: 0,
    totalParts,
    phase: 'uploading',
  });

  const completedParts: MediaUploadCompletePart[] = [];
  let uploadedBytes = 0;

  for (let partNo = 1; partNo <= totalParts; partNo += 1) {
    if (signal?.aborted) {
      await abortOnServer();
      throw createUploadAbortError();
    }
    const start = (partNo - 1) * partSize;
    const end = Math.min(file.size, start + partSize);
    const chunk = file.slice(start, end);

    let partResult: MediaUploadPartResult;
    try {
      partResult = await api.uploadSessionAssetPart(
        sessionId,
        init.upload_id,
        partNo,
        chunk,
        { signal },
      );
    } catch (error) {
      if (signal?.aborted || isAbortError(error)) {
        await abortOnServer();
        throw isAbortError(error) ? error : createUploadAbortError();
      }
      if (shouldAbortServerUploadOnError(error)) {
        await abortOnServer();
      }
      throw error;
    }

    completedParts.push({
      part_no: partResult.part_no,
      sha256: partResult.sha256,
    });
    uploadedBytes = Math.min(file.size, uploadedBytes + partResult.size_bytes);
    const percent = Math.min(
      99,
      Math.round((uploadedBytes / Math.max(1, file.size)) * 100),
    );
    onProgress?.({
      uploadedBytes,
      totalBytes: file.size,
      percent,
      partNo,
      totalParts,
      phase: 'uploading',
    });
  }

  if (signal?.aborted) {
    await abortOnServer();
    throw createUploadAbortError();
  }

  onProgress?.({
    uploadedBytes: file.size,
    totalBytes: file.size,
    percent: 100,
    partNo: totalParts,
    totalParts,
    phase: 'completing',
  });

  try {
    return await api.completeSessionAssetUpload(
      sessionId,
      init.upload_id,
      { parts: completedParts },
      signal,
    );
  } catch (error) {
    if (signal?.aborted || isAbortError(error)) {
      await abortOnServer();
      throw isAbortError(error) ? error : createUploadAbortError();
    }
    if (shouldAbortServerUploadOnError(error)) {
      await abortOnServer();
    }
    throw error;
  }
}

export const consoleApi = createConsoleApi();

export function uploadSessionAsset(
  sessionId: string,
  file: File,
  options: UploadSessionAssetOptions = {},
): Promise<MediaAsset> {
  return uploadSessionAssetWithApi(consoleApi, sessionId, file, options);
}
