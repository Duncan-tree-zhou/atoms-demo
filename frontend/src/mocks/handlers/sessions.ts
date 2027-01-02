import { HttpResponse, http } from 'msw';
import type {
  ProviderUsage,
  SessionRoute,
  SessionRouteConfig,
  SessionUsage,
} from '@/features/console/admin-types';
import {
  DATA_LIMIT_DEFAULT,
  isDataCollectionSlug,
  isValidDataLimit,
} from '@/features/console/data';
import {
  exportCsvFallbackFilename,
  exportCsvShortSessionId,
} from '@/features/console/data-export';
import {
  SESSION_TOKEN_LIMIT_REACHED_CODE,
  SESSION_TOKEN_LIMIT_REACHED_MESSAGE,
  sessionLimitReachedMessage,
  USER_TOKEN_LIMIT_REACHED_CODE,
  USER_TOKEN_LIMIT_REACHED_MESSAGE,
} from '@/features/console/errors';
import { isAnimatedGifBytes } from '@/features/console/image-processing';
import {
  codePointLength,
  hasAsciiControlChars,
  MEDIA_ALLOWED_MIMES,
  MEDIA_ALT_TEXT_MAX,
  MEDIA_DEFAULT_PART_BYTES,
  MEDIA_DISPLAY_NAME_MAX,
  MEDIA_MAX_IMAGE_BYTES,
  MEDIA_MAX_PART_BYTES,
  MEDIA_MAX_TAGS,
  MEDIA_MAX_VIDEO_BYTES,
  MEDIA_SESSION_MAX_ASSETS,
  MEDIA_SESSION_QUOTA_BYTES,
  MEDIA_TAG_MAX_LENGTH,
  sortMediaAssets,
} from '@/features/console/media-assets';
import {
  buildNotificationsPutBody,
  type NotificationForm,
  validateNotificationForm,
} from '@/features/console/notifications';
import { MAX_CUSTOM_ROUTE_NAMES } from '@/features/console/route-config';
import {
  isMediaAssetActiveStatus,
  isMediaAssetKind,
  isMediaAssetVariantName,
  type JsonValue,
  type MediaAsset,
  type MediaAssetKind,
  type MediaAssetVariant,
  type MediaQuota,
  type Message,
  type NotificationAvailability,
  type NotificationEmailSettings,
  type NotificationsPutBody,
  type NotificationWebhook,
  type Plan,
  SESSION_LIMIT_DEFAULT,
  type Session,
  type SessionNotifications,
  type SiteDataCollection,
  type SiteDataRecord,
  type SiteDataStatsCollection,
  type SiteDataStatsResponse,
  type TurnRecord,
} from '@/features/console/types';
import type { SiteShareKit } from '@/features/share/share';
import { env } from '@/shared/config/env';
import {
  getMockAccountById,
  getMockAuthUser,
  MOCK_USER_ID,
  requireMockAuth,
} from './auth';

export interface MockSessionStatsSeed {
  total_records?: number;
  total_last_24h?: number;
  total_last_7d?: number;
  last_submitted_at?: string | null;
  collections?: SiteDataStatsCollection[];
  /** Force GET /data/stats to fail instead of returning derived stats. */
  failure?: 'internal_error' | 'session_not_found';
  /** Raw response body override (e.g. malformed payload tests). */
  raw?: unknown;
}

export interface MockSessionDataSeed {
  collections?: SiteDataCollection[];
  records?: SiteDataRecord[];
  stats?: MockSessionStatsSeed;
  /** Force GET /data/export.csv to return 500 internal_error. */
  exportFailure?: 'internal_error';
}

interface MockSessionData {
  collections: SiteDataCollection[];
  records: SiteDataRecord[];
  stats?: MockSessionStatsSeed;
  exportFailure?: 'internal_error';
}

export interface MockSessionNotificationsSeed {
  webhooks?: NotificationWebhook[];
  email?: Partial<NotificationEmailSettings>;
  available?: Partial<NotificationAvailability>;
  getFailure?: 'internal_error' | 'session_not_found';
  putFailure?: 'internal_error';
  rawGet?: unknown;
}

interface MockSessionNotifications {
  webhooks: NotificationWebhook[];
  email: NotificationEmailSettings;
  available: NotificationAvailability;
  getFailure?: 'internal_error' | 'session_not_found';
  putFailure?: 'internal_error';
  hasRawGet: boolean;
  rawGet?: unknown;
}

export interface MockSessionUsageSeed {
  input_tokens?: number;
  output_tokens?: number;
  cached_input_tokens?: number;
  total_tokens?: number;
  request_count?: number;
  last_used_at?: string | null;
  by_provider?: ProviderUsage[];
}

export interface MockShareSeed {
  title?: string;
  description?: string | null;
  image_url?: string | null;
  favicon_url?: string | null;
  published_at?: string | null;
  /** Override the derived published flag (deletion statuses always win). */
  published?: boolean;
}

export interface MockSessionAssetsSeed {
  assets?: MediaAsset[];
  /** Asset IDs that should return `still_used_by_published: true` on DELETE. */
  publishedAssetIds?: string[];
  /** Override nominal part size returned by upload init (for multi-part tests). */
  partSizeBytes?: number;
  /** Override quota limit bytes for testing 409 asset_quota_exceeded. */
  limitBytes?: number;
  /** Override quota max assets for testing 409 asset_quota_exceeded. */
  maxAssets?: number;
  /** Return 202 processing instead of 201 ready on complete. */
  completeMode?: 'ready' | 'processing';
  /** Force a specific upload init failure. */
  initFailure?: 'insufficient_storage' | 'rate_limited';
  /** Force a specific upload complete failure. */
  completeFailure?: 'media_validation_failed' | 'unsupported_media_type';
}

interface MockMediaUpload {
  upload_id: string;
  session_id: string;
  asset_id: string;
  declared_size_bytes: number;
  declared_mime: string;
  expected_sha256: string | null;
  part_size_bytes: number;
  max_parts: number;
  expires_at: string;
  status: 'open' | 'completed' | 'aborted';
  parts: Map<number, { size_bytes: number; sha256: string; bytes: Uint8Array }>;
}

interface MockSessionAssetsState {
  assets: MediaAsset[];
  publishedAssetIds: Set<string>;
  uploads: Map<string, MockMediaUpload>;
  blobs: Map<string, Uint8Array>;
  partSizeBytes: number;
  limitBytes: number;
  maxAssets: number;
  completeMode: 'ready' | 'processing';
  initFailure?: 'insufficient_storage' | 'rate_limited';
  completeFailure?: 'media_validation_failed' | 'unsupported_media_type';
}

export interface MockSessionSeed {
  session: Session;
  /** Owning user UUID; defaults to the currently active mock user (or fixture-user). */
  ownerId?: string;
  messages?: Message[];
  turns?: TurnRecord[];
  data?: MockSessionDataSeed;
  /**
   * Saved custom route aliases. Seeding more than one simulates legacy
   * pre-limit GET data; PUT still enforces MAX_CUSTOM_ROUTE_NAMES.
   */
  routeNames?: string[];
  usage?: MockSessionUsageSeed;
  share?: MockShareSeed;
  notifications?: MockSessionNotificationsSeed;
  assets?: MockSessionAssetsSeed;
}

export interface MockSessionRecord {
  owner_id: string;
  session: Session;
  messages: Message[];
  turns: TurnRecord[];
  data: MockSessionData;
  routeNames: string[];
  usage: SessionUsage;
  share?: MockShareSeed;
  notifications: MockSessionNotifications;
  media: MockSessionAssetsState;
}

export interface MockAdminConfig {
  /** Configured provider ids returned by GET /api/usage/sessions. */
  providers?: string[];
  /** Public origin used to build route config default/custom URLs. */
  publicOrigin?: string;
  /** Fixed per-session token limit; pass null to omit the field (old fixture). */
  sessionTokenLimit?: number | null;
}

export const MOCK_SESSION_TOKEN_LIMIT = 100_000_000;

const DEFAULT_PROVIDERS = ['deepseek'];
const DEFAULT_PUBLIC_ORIGIN = 'https://atoms.treezh.com';
const ROUTE_NAME_PATTERN = /^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$/;
const ROUTE_UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const ROUTE_CONFLICT_MESSAGE = 'Route name is already in use.';
const noStoreHeaders = { 'Cache-Control': 'no-store' };
const mediaJsonHeaders = {
  'Cache-Control': 'no-store',
  'X-Content-Type-Options': 'nosniff',
};

let mockProviders = [...DEFAULT_PROVIDERS];
let mockPublicOrigin = DEFAULT_PUBLIC_ORIGIN;
let mockSessionTokenLimit: number | null = MOCK_SESSION_TOKEN_LIMIT;

export interface MockSessionsConfig {
  /** Enforced retained-session limit for GET and POST. */
  limit?: number;
  /** Override only the `limit` field returned by GET (e.g. a stale value). */
  responseLimit?: number | null;
  /** Return `{sessions}` without `limit` to simulate an older cached response. */
  includeLimit?: boolean;
  /** Force POST /api/sessions to return 409 session_limit_reached. */
  forceLimitReached?: boolean;
}

const store = new Map<string, MockSessionRecord>();
let idCounter = 0;
let sessionLimitOverride: number | undefined;
let sessionResponseLimit: number | undefined;
let includeSessionLimit = true;
let forceSessionLimitReached = false;

export function configureMockSessions(config: MockSessionsConfig = {}) {
  if (config.limit !== undefined) {
    sessionLimitOverride = config.limit;
  }
  if (config.responseLimit !== undefined) {
    sessionResponseLimit = config.responseLimit ?? undefined;
  }
  if (config.includeLimit !== undefined) {
    includeSessionLimit = config.includeLimit;
  }
  if (config.forceLimitReached !== undefined) {
    forceSessionLimitReached = config.forceLimitReached;
  }
}

export function resetMockStore() {
  store.clear();
  idCounter = 0;
  sessionLimitOverride = undefined;
  sessionResponseLimit = undefined;
  includeSessionLimit = true;
  forceSessionLimitReached = false;
  mockProviders = [...DEFAULT_PROVIDERS];
  mockPublicOrigin = DEFAULT_PUBLIC_ORIGIN;
  mockSessionTokenLimit = MOCK_SESSION_TOKEN_LIMIT;
}

export function getMockAdminRuntimeConfig() {
  return {
    providers: [...mockProviders],
    publicOrigin: mockPublicOrigin,
    sessionTokenLimit: mockSessionTokenLimit,
  };
}

export function getAllMockSessionRecords(): MockSessionRecord[] {
  return [...store.values()];
}

export function findAnyMockSessionRecord(
  id: string,
): MockSessionRecord | undefined {
  return store.get(id);
}

export function deleteMockSessionRecord(id: string): void {
  store.delete(id);
}

export function takeUserSessionsOfflineInStore(
  userId: string,
  failedSessionIds: ReadonlySet<string> = new Set(),
): { sitesTakenOffline: number; failedSessionIds: string[] } {
  let sitesTakenOffline = 0;
  const failed: string[] = [];
  for (const record of store.values()) {
    if (record.owner_id !== userId) continue;
    const isPublished =
      record.session.published_url !== null ||
      record.session.status === 'publishing';
    if (!isPublished) continue;
    if (failedSessionIds.has(record.session.id)) {
      failed.push(record.session.id);
      continue;
    }
    record.session.published_url = null;
    record.session.published_at = null;
    if (record.session.status === 'publishing') {
      record.session.status = 'failed';
      record.session.last_error = 'Owner account was disabled.';
    }
    record.session.updated_at = nextTimestamp(record.session.updated_at);
    record.media.publishedAssetIds.clear();
    sitesTakenOffline += 1;
  }
  return { sitesTakenOffline, failedSessionIds: failed };
}

export function configureMockAdmin(config: MockAdminConfig = {}) {
  if (config.providers !== undefined) {
    mockProviders = [...config.providers];
  }
  if (config.publicOrigin !== undefined) {
    mockPublicOrigin = config.publicOrigin;
  }
  if (config.sessionTokenLimit !== undefined) {
    mockSessionTokenLimit = config.sessionTokenLimit;
  }
}

function cloneSiteDataCollection(
  collection: SiteDataCollection,
): SiteDataCollection {
  return { ...collection };
}

function cloneSiteDataRecord(record: SiteDataRecord): SiteDataRecord {
  return { ...record };
}

function normalizeMockData(seed?: MockSessionDataSeed): MockSessionData {
  const records = (seed?.records ?? []).map(cloneSiteDataRecord);
  let collections: SiteDataCollection[];
  if (seed?.collections) {
    collections = seed.collections.map(cloneSiteDataCollection);
  } else {
    const byCollection = new Map<
      string,
      { count: number; size: number; updatedAt: string | null }
    >();
    for (const record of records) {
      const current = byCollection.get(record.collection) ?? {
        count: 0,
        size: 0,
        updatedAt: null,
      };
      current.count += 1;
      current.size += new TextEncoder().encode(JSON.stringify(record)).length;
      if (
        current.updatedAt === null ||
        record.submitted_at.localeCompare(current.updatedAt) > 0
      ) {
        current.updatedAt = record.submitted_at;
      }
      byCollection.set(record.collection, current);
    }
    collections = [...byCollection.entries()].map(([name, summary]) => ({
      name,
      file: `${name}.jsonl`,
      record_count: summary.count,
      size_bytes: summary.size,
      updated_at: summary.updatedAt,
    }));
  }
  collections.sort((a, b) => a.name.localeCompare(b.name));
  return {
    collections,
    records,
    ...(seed?.stats !== undefined ? { stats: seed.stats } : {}),
    ...(seed?.exportFailure !== undefined
      ? { exportFailure: seed.exportFailure }
      : {}),
  };
}

function normalizeMockNotifications(
  seed?: MockSessionNotificationsSeed,
): MockSessionNotifications {
  const available: NotificationAvailability = {
    webhook: true,
    email: seed?.available?.email === true,
  };
  const hasRawGet = seed !== undefined && Object.hasOwn(seed, 'rawGet');
  return {
    webhooks: (seed?.webhooks ?? []).map((webhook) => ({
      url: webhook.url,
      enabled: webhook.enabled,
    })),
    email: {
      enabled: seed?.email?.enabled === true,
      recipients: [...(seed?.email?.recipients ?? [])],
    },
    available,
    ...(seed?.getFailure !== undefined ? { getFailure: seed.getFailure } : {}),
    ...(seed?.putFailure !== undefined ? { putFailure: seed.putFailure } : {}),
    ...(hasRawGet
      ? { hasRawGet: true, rawGet: seed?.rawGet }
      : { hasRawGet: false }),
  };
}

function cloneProviderUsage(usage: ProviderUsage): ProviderUsage {
  return { ...usage };
}

function normalizeMockUsage(
  sessionId: string,
  seed?: MockSessionUsageSeed,
): SessionUsage {
  const byProvider = (seed?.by_provider ?? []).map(cloneProviderUsage);
  const sum = (pick: (item: ProviderUsage) => number): number =>
    byProvider.reduce((total, item) => total + pick(item), 0);
  const latestProviderUse = byProvider
    .map((item) => item.last_used_at)
    .filter((value): value is string => typeof value === 'string')
    .sort((a, b) => b.localeCompare(a))[0];
  const lastUsedAt =
    seed?.last_used_at !== undefined
      ? seed.last_used_at
      : (latestProviderUse ?? null);
  return {
    session_id: sessionId,
    input_tokens: seed?.input_tokens ?? sum((item) => item.input_tokens),
    output_tokens: seed?.output_tokens ?? sum((item) => item.output_tokens),
    cached_input_tokens:
      seed?.cached_input_tokens ?? sum((item) => item.cached_input_tokens),
    total_tokens: seed?.total_tokens ?? sum((item) => item.total_tokens),
    request_count: seed?.request_count ?? sum((item) => item.request_count),
    last_used_at: lastUsedAt,
    by_provider: byProvider,
  };
}

function cloneMediaAsset(asset: MediaAsset): MediaAsset {
  return {
    ...asset,
    tags: [...asset.tags],
    variants: asset.variants.map((variant) => ({ ...variant })),
  };
}

function normalizeMockMedia(
  seed?: MockSessionAssetsSeed,
): MockSessionAssetsState {
  return {
    assets: (seed?.assets ?? []).map(cloneMediaAsset),
    publishedAssetIds: new Set(seed?.publishedAssetIds ?? []),
    uploads: new Map(),
    blobs: new Map(),
    partSizeBytes: seed?.partSizeBytes ?? MEDIA_DEFAULT_PART_BYTES,
    limitBytes: seed?.limitBytes ?? MEDIA_SESSION_QUOTA_BYTES,
    maxAssets: seed?.maxAssets ?? MEDIA_SESSION_MAX_ASSETS,
    completeMode: seed?.completeMode ?? 'ready',
    ...(seed?.initFailure !== undefined
      ? { initFailure: seed.initFailure }
      : {}),
    ...(seed?.completeFailure !== undefined
      ? { completeFailure: seed.completeFailure }
      : {}),
  };
}

/** Seeds a session record so the default MSW handlers can serve its history. */
export function seedMockSession(seed: MockSessionSeed) {
  const ownerId = seed.ownerId ?? getMockAuthUser()?.id ?? MOCK_USER_ID;
  store.set(seed.session.id, {
    owner_id: ownerId,
    session: { ...seed.session },
    messages: (seed.messages ?? []).map((message) => ({ ...message })),
    turns: (seed.turns ?? []).map(cloneTurn),
    data: normalizeMockData(seed.data),
    routeNames: [...(seed.routeNames ?? [])],
    usage: normalizeMockUsage(seed.session.id, seed.usage),
    ...(seed.share !== undefined ? { share: { ...seed.share } } : {}),
    notifications: normalizeMockNotifications(seed.notifications),
    media: normalizeMockMedia(seed.assets),
  });
}

function buildRouteConfig(record: MockSessionRecord): SessionRouteConfig {
  const sessionId = record.session.id;
  const defaultUrl = `${mockPublicOrigin}/p/${sessionId}/`;
  const customRoutes: SessionRoute[] = record.routeNames.map((name) => ({
    name,
    url: `${mockPublicOrigin}/p/${name}/`,
    is_default: false,
  }));
  return {
    session_id: sessionId,
    route_names: [...record.routeNames],
    default_route_name: sessionId,
    default_url: defaultUrl,
    routes: [
      ...customRoutes,
      { name: sessionId, url: defaultUrl, is_default: true },
    ],
  };
}

function normalizeRouteName(raw: string): string {
  return raw.trim().toLowerCase();
}

function parseRouteNamesBody(
  body: unknown,
): { ok: true; names: string[] } | { ok: false; message: string } {
  if (typeof body !== 'object' || body === null || Array.isArray(body)) {
    return { ok: false, message: 'Body must be a JSON object.' };
  }
  const rawNames = (body as { route_names?: unknown }).route_names;
  if (!Array.isArray(rawNames)) {
    return { ok: false, message: 'route_names must be an array of strings.' };
  }
  if (rawNames.length > MAX_CUSTOM_ROUTE_NAMES) {
    const plural = MAX_CUSTOM_ROUTE_NAMES === 1 ? '' : 's';
    return {
      ok: false,
      message: `At most ${MAX_CUSTOM_ROUTE_NAMES} custom route name${plural} ${MAX_CUSTOM_ROUTE_NAMES === 1 ? 'is' : 'are'} allowed.`,
    };
  }
  const names: string[] = [];
  for (const item of rawNames) {
    if (typeof item !== 'string') {
      return { ok: false, message: 'route_names must contain strings only.' };
    }
    const normalized = normalizeRouteName(item);
    if (!ROUTE_NAME_PATTERN.test(normalized)) {
      return {
        ok: false,
        message:
          'Route names must be 1-64 lowercase letters, digits, or hyphens, starting and ending with a letter or digit.',
      };
    }
    if (ROUTE_UUID_PATTERN.test(normalized)) {
      return {
        ok: false,
        message:
          'Route names cannot use UUID format; UUID paths are reserved for default session routes.',
      };
    }
    names.push(normalized);
  }
  return { ok: true, names };
}

function nextUuid(prefix: string): string {
  idCounter += 1;
  return `${prefix}-0000-4000-8000-${String(idCounter).padStart(12, '0')}`;
}

function nextTimestamp(previous?: string): string {
  const previousMs = previous ? Date.parse(previous) : Number.NaN;
  const now = Date.now();
  const next = Number.isFinite(previousMs)
    ? Math.max(now, previousMs + 1000)
    : now;
  return new Date(next).toISOString();
}

function clonePlan(plan: Plan): Plan {
  return {
    ...plan,
    steps: plan.steps.map((step) => ({ ...step })),
  };
}

function cloneTurn(turn: TurnRecord): TurnRecord {
  return {
    ...turn,
    plan: turn.plan ? clonePlan(turn.plan) : null,
    progress: turn.progress
      ? {
          ...turn.progress,
          plan: turn.progress.plan.map((item) => ({ ...item })),
        }
      : null,
    activity: turn.activity.map((item) => ({ ...item })),
  };
}

function cloneMessage(message: Message): Message {
  return { ...message };
}

function errorResponse(status: number, code: string, message: string) {
  return HttpResponse.json(
    { error: { code, message } },
    { status, headers: { 'Cache-Control': 'no-store' } },
  );
}

function sessionTokenLimitReached(record: MockSessionRecord): boolean {
  const limit = mockSessionTokenLimit ?? MOCK_SESSION_TOKEN_LIMIT;
  return record.usage.total_tokens >= limit;
}

function findRecord(id: string): MockSessionRecord | undefined {
  const record = store.get(id);
  if (!record) return undefined;
  const currentUser = getMockAuthUser();
  if (!currentUser || record.owner_id !== currentUser.id) return undefined;
  return record;
}

export function buildMockSessionMessagesResponse(record: MockSessionRecord) {
  return HttpResponse.json(
    { messages: record.messages.map(cloneMessage) },
    { headers: mediaJsonHeaders },
  );
}

export function buildMockSessionTranscriptResponse(record: MockSessionRecord) {
  const bytes = new TextEncoder().encode(
    buildMockTranscript(record, new Date().toISOString()),
  );
  const filename = `aether-${exportCsvShortSessionId(
    record.session.id,
  )}-transcript.md`;
  return new HttpResponse(bytes, {
    status: 200,
    headers: {
      'Content-Type': 'text/markdown; charset=utf-8',
      'Content-Disposition': `attachment; filename="${filename}"`,
      'Cache-Control': 'no-store',
      'X-Content-Type-Options': 'nosniff',
    },
  });
}

export function buildMockSessionStatsResponse(record: MockSessionRecord) {
  const seed = record.data.stats;
  if (seed?.failure === 'session_not_found') return sessionNotFound();
  if (seed?.failure === 'internal_error') {
    return errorResponse(500, 'internal_error', 'Internal server error.');
  }
  if (seed !== undefined && Object.hasOwn(seed, 'raw')) {
    return HttpResponse.json(seed.raw as never, { headers: mediaJsonHeaders });
  }
  return HttpResponse.json(buildDerivedStats(record), {
    headers: mediaJsonHeaders,
  });
}

export function buildMockSessionCsvResponse(
  record: MockSessionRecord,
  request: Request,
) {
  if (record.data.exportFailure === 'internal_error') {
    return errorResponse(500, 'internal_error', 'Internal server error.');
  }
  const url = new URL(request.url);
  const collectionParam = url.searchParams.get('collection');
  if (collectionParam !== null && !isDataCollectionSlug(collectionParam)) {
    return errorResponse(400, 'invalid_request', 'Invalid collection filter.');
  }
  const matching = record.data.records.filter(
    (item) => collectionParam === null || item.collection === collectionParam,
  );
  const bytes = new TextEncoder().encode(buildMockCsv(matching));
  const filename = exportCsvFallbackFilename(
    record.session.id,
    collectionParam,
  );
  return new HttpResponse(bytes, {
    status: 200,
    headers: {
      'Content-Type': 'text/csv; charset=utf-8',
      'Content-Disposition': `attachment; filename="${filename}"`,
      'Cache-Control': 'no-store',
      'X-Content-Type-Options': 'nosniff',
    },
  });
}

export function buildMockSessionDataResponse(
  record: MockSessionRecord,
  request: Request,
) {
  const url = new URL(request.url);
  const collectionParam = url.searchParams.get('collection');
  if (collectionParam !== null && !isDataCollectionSlug(collectionParam)) {
    return errorResponse(400, 'invalid_request', 'Invalid collection filter.');
  }
  const limitParam = url.searchParams.get('limit');
  let limit = DATA_LIMIT_DEFAULT;
  if (limitParam !== null) {
    const parsedLimit = /^\d+$/.test(limitParam)
      ? Number(limitParam)
      : Number.NaN;
    if (!isValidDataLimit(parsedLimit)) {
      return errorResponse(400, 'invalid_request', 'Invalid limit.');
    }
    limit = parsedLimit;
  }
  const matching = record.data.records.filter(
    (item) => collectionParam === null || item.collection === collectionParam,
  );
  const sorted = matching.slice().sort((a, b) => {
    const timeA = Date.parse(a.submitted_at);
    const timeB = Date.parse(b.submitted_at);
    if (Number.isFinite(timeA) && Number.isFinite(timeB) && timeA !== timeB) {
      return timeB - timeA;
    }
    if (a.submitted_at !== b.submitted_at) {
      return b.submitted_at.localeCompare(a.submitted_at);
    }
    const collectionOrder = b.collection.localeCompare(a.collection);
    if (collectionOrder !== 0) return collectionOrder;
    return b.line - a.line;
  });
  const records = sorted.slice(0, limit).map(cloneSiteDataRecord);
  return HttpResponse.json(
    {
      collections: record.data.collections.map(cloneSiteDataCollection),
      records,
      total_records: matching.length,
      truncated: matching.length > records.length,
    },
    { headers: mediaJsonHeaders },
  );
}

export function startMockSessionDeletionByRecord(record: MockSessionRecord) {
  const { session } = record;
  if (session.status === 'queued' || session.status === 'generating') {
    return errorResponse(
      409,
      'turn_in_progress',
      'A turn is already in progress for this session.',
    );
  }
  if (session.status === 'publishing') {
    return errorResponse(
      409,
      'publish_in_progress',
      'This session is already publishing.',
    );
  }
  if (session.status === 'deleting') {
    return errorResponse(
      409,
      'delete_in_progress',
      'Staged deletion cleanup is already running for this session.',
    );
  }
  if (session.status === 'delete_ready') {
    return errorResponse(
      409,
      'cleanup_already_complete',
      'Staged cleanup already completed; use DELETE to finalize.',
    );
  }
  const now = nextTimestamp(session.updated_at);
  for (const turn of record.turns) {
    if (turn.plan?.status === 'pending') {
      turn.plan = { ...turn.plan, status: 'superseded', decided_at: now };
      turn.updated_at = now;
    }
  }
  session.status = 'deleting';
  session.last_error = null;
  session.updated_at = now;
  return HttpResponse.json(
    { ...session },
    { status: 202, headers: mediaJsonHeaders },
  );
}

export function finalizeMockSessionDeletionByRecord(record: MockSessionRecord) {
  const { session } = record;
  if (session.status === 'deleting') {
    return errorResponse(
      409,
      'delete_in_progress',
      'Staged deletion cleanup is still running for this session.',
    );
  }
  if (session.status !== 'delete_ready') {
    return errorResponse(
      409,
      'cleanup_required',
      'Staged cleanup has not completed for this session.',
    );
  }
  store.delete(session.id);
  return new HttpResponse(null, { status: 204, headers: mediaJsonHeaders });
}

function sessionNotFound() {
  return errorResponse(404, 'session_not_found', 'Session not found.');
}

function isDeletionStatus(status: Session['status']): boolean {
  return (
    status === 'deleting' ||
    status === 'delete_ready' ||
    status === 'delete_failed'
  );
}

const MOCK_QR_PNG_BASE64 =
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';

function mockQrPngBytes(): Uint8Array<ArrayBuffer> {
  const binary = atob(MOCK_QR_PNG_BASE64);
  const bytes = new Uint8Array(new ArrayBuffer(binary.length));
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes;
}

function escapeXml(value: string): string {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&apos;');
}

function safeMockFilename(name: string): string {
  const sanitized = name.replace(/[^A-Za-z0-9._-]+/g, '-');
  return sanitized === '' ? 'site' : sanitized;
}

function buildMockQrSvg(url: string, size: number): string {
  const inset = Math.round(size * 0.125);
  const width = size - inset * 2;
  return `<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" role="img" aria-label="QR code">
  <title>${escapeXml(url)}</title>
  <rect width="${size}" height="${size}" fill="#ffffff"/>
  <rect x="${inset}" y="${inset}" width="${width}" height="${width}" fill="#000000"/>
</svg>`;
}

function buildShareKit(record: MockSessionRecord): SiteShareKit {
  const { session, share } = record;
  const deletion = isDeletionStatus(session.status);
  const derivedPublished = session.published_url !== null && !deletion;
  const published = (share?.published ?? derivedPublished) && !deletion;
  const title = (share?.title ?? session.title).trim() || session.id;
  if (!published) {
    return {
      session_id: session.id,
      published: false,
      title,
      description: null,
      image_url: null,
      favicon_url: null,
      published_at: null,
      urls: [],
    };
  }
  const defaultUrl = `${mockPublicOrigin}/p/${session.id}/`;
  const urls: SiteShareKit['urls'] = [
    ...record.routeNames.map((name) => ({
      name,
      url: `${mockPublicOrigin}/p/${name}/`,
      is_default: false,
    })),
    { name: session.id, url: defaultUrl, is_default: true },
  ];
  const description =
    share?.description !== undefined
      ? share.description
      : `${title} — website built with Aether.`;
  const imageUrl =
    share?.image_url !== undefined
      ? share.image_url
      : `${defaultUrl}share-card.png`;
  const faviconUrl =
    share?.favicon_url !== undefined
      ? share.favicon_url
      : `${defaultUrl}favicon.svg`;
  const publishedAt =
    share?.published_at !== undefined
      ? share.published_at
      : (session.published_at ?? '2026-12-20T12:00:00Z');
  return {
    session_id: session.id,
    published: true,
    title,
    description: description ?? null,
    image_url: imageUrl ?? null,
    favicon_url: faviconUrl ?? null,
    published_at: publishedAt ?? null,
    urls,
  };
}

function cloneStatsCollection(
  collection: SiteDataStatsCollection,
): SiteDataStatsCollection {
  return { ...collection };
}

function newestTimestamp(values: (string | null | undefined)[]): string | null {
  let newest: string | null = null;
  let newestMs = Number.NEGATIVE_INFINITY;
  for (const value of values) {
    if (typeof value !== 'string' || value.trim() === '') continue;
    const ms = Date.parse(value);
    if (Number.isFinite(ms)) {
      if (ms > newestMs) {
        newestMs = ms;
        newest = value;
      }
    } else if (newest === null) {
      newest = value;
    }
  }
  return newest;
}

function buildDerivedStats(record: MockSessionRecord): SiteDataStatsResponse {
  const now = Date.now();
  const last24hThreshold = now - 24 * 60 * 60 * 1000;
  const last7dThreshold = now - 7 * 24 * 60 * 60 * 1000;
  const collections: SiteDataStatsCollection[] = record.data.collections.map(
    (collection) => {
      const matching = record.data.records.filter(
        (item) => item.collection === collection.name,
      );
      let last24h = 0;
      let last7d = 0;
      for (const item of matching) {
        const ms = Date.parse(item.submitted_at);
        if (!Number.isFinite(ms)) continue;
        if (ms >= last24hThreshold) last24h += 1;
        if (ms >= last7dThreshold) last7d += 1;
      }
      return {
        name: collection.name,
        record_count: matching.length,
        size_bytes: collection.size_bytes,
        last_submitted_at: newestTimestamp(
          matching.map((item) => item.submitted_at),
        ),
        last_24h: last24h,
        last_7d: last7d,
      };
    },
  );
  const sum = (
    list: SiteDataStatsCollection[],
    pick: (item: SiteDataStatsCollection) => number,
  ): number => list.reduce((total, item) => total + pick(item), 0);
  const stats: SiteDataStatsResponse = {
    session_id: record.session.id,
    total_records: sum(collections, (item) => item.record_count),
    total_last_24h: sum(collections, (item) => item.last_24h),
    total_last_7d: sum(collections, (item) => item.last_7d),
    last_submitted_at: newestTimestamp(
      record.data.records.map((item) => item.submitted_at),
    ),
    collections,
  };
  const seed = record.data.stats;
  if (!seed) return stats;
  return {
    session_id: stats.session_id,
    total_records:
      seed.total_records !== undefined
        ? seed.total_records
        : stats.total_records,
    total_last_24h:
      seed.total_last_24h !== undefined
        ? seed.total_last_24h
        : stats.total_last_24h,
    total_last_7d:
      seed.total_last_7d !== undefined
        ? seed.total_last_7d
        : stats.total_last_7d,
    last_submitted_at:
      seed.last_submitted_at !== undefined
        ? seed.last_submitted_at
        : stats.last_submitted_at,
    collections:
      seed.collections !== undefined
        ? seed.collections.map(cloneStatsCollection)
        : stats.collections,
  };
}

function compareExportRecords(a: SiteDataRecord, b: SiteDataRecord): number {
  const timeA = Date.parse(a.submitted_at);
  const timeB = Date.parse(b.submitted_at);
  const finiteA = Number.isFinite(timeA);
  const finiteB = Number.isFinite(timeB);
  if (finiteA && finiteB && timeA !== timeB) return timeA - timeB;
  if (finiteA !== finiteB) return finiteA ? -1 : 1;
  if (a.submitted_at !== b.submitted_at) {
    return a.submitted_at < b.submitted_at ? -1 : 1;
  }
  const collectionOrder = a.collection.localeCompare(b.collection);
  if (collectionOrder !== 0) return collectionOrder;
  return a.line - b.line;
}

function csvCell(value: string): string {
  const neutralized = /^[=+\-@\t\r]/.test(value) ? `'${value}` : value;
  if (/[",\r\n]/.test(neutralized)) {
    return `"${neutralized.replaceAll('"', '""')}"`;
  }
  return neutralized;
}

function csvDataValue(value: JsonValue | undefined): string {
  if (value === undefined || value === null) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') {
    return JSON.stringify(value);
  }
  return JSON.stringify(value) ?? '';
}

function dataObjectForCsv(data: JsonValue): Record<string, JsonValue> | null {
  if (typeof data !== 'object' || data === null || Array.isArray(data)) {
    return null;
  }
  return data as Record<string, JsonValue>;
}

function buildMockCsv(records: SiteDataRecord[]): string {
  const sorted = records.slice().sort(compareExportRecords);
  const baseColumns = ['collection', 'id', 'submitted_at'];
  const usedColumns = new Set(baseColumns);
  const dataColumns: { key: string; column: string }[] = [];
  const seenKeys = new Set<string>();
  for (const record of sorted) {
    const object = dataObjectForCsv(record.data);
    if (!object) continue;
    for (const key of Object.keys(object)) {
      if (seenKeys.has(key)) continue;
      seenKeys.add(key);
      const baseName = baseColumns.includes(key) ? `data_${key}` : key;
      let column = baseName;
      let suffix = 2;
      while (usedColumns.has(column)) {
        column = `${baseName}_${suffix}`;
        suffix += 1;
      }
      usedColumns.add(column);
      dataColumns.push({ key, column });
    }
  }
  const header = [...baseColumns, ...dataColumns.map((item) => item.column)]
    .map(csvCell)
    .join(',');
  const lines = [header];
  for (const record of sorted) {
    const object = dataObjectForCsv(record.data);
    const cells = [
      record.collection,
      record.id,
      record.submitted_at,
      ...dataColumns.map((item) => csvDataValue(object?.[item.key])),
    ];
    lines.push(cells.map(csvCell).join(','));
  }
  return `\uFEFF${lines.join('\r\n')}\r\n`;
}

function transcriptTitle(title: string): string {
  let singleLine = '';
  for (const character of title) {
    const code = character.charCodeAt(0);
    const isLineBreakOrControl = code <= 0x1f || (code >= 0x7f && code <= 0x9f);
    singleLine += isLineBreakOrControl ? ' ' : character;
  }
  const normalized = singleLine.replace(/\s+/g, ' ').trim();
  return normalized === '' ? 'Untitled session' : normalized;
}

function compareTranscriptMessages(a: Message, b: Message): number {
  const timeA = Date.parse(a.created_at);
  const timeB = Date.parse(b.created_at);
  if (Number.isFinite(timeA) && Number.isFinite(timeB) && timeA !== timeB) {
    return timeA - timeB;
  }
  if (a.created_at !== b.created_at) {
    return a.created_at < b.created_at ? -1 : 1;
  }
  if (a.id === b.id) return 0;
  return a.id < b.id ? -1 : 1;
}

function buildMockTranscript(
  record: MockSessionRecord,
  exportedAt: string,
): string {
  const title = transcriptTitle(record.session.title);
  if (record.messages.length === 0) {
    return `# ${title}\n\n_No messages yet._\n`;
  }
  const messages = [...record.messages].sort(compareTranscriptMessages);
  const blocks = [
    `# ${title}`,
    `> Session ${record.session.id} · Exported ${exportedAt}`,
    ...messages.map(
      (message) =>
        `${message.role === 'user' ? '## You' : '## Aether'}\n\n_${
          message.created_at
        }_\n\n${message.content}`,
    ),
  ];
  return `${blocks.join('\n\n')}\n`;
}

const EMAIL_UNAVAILABLE_ERROR =
  'Email notifications are not configured on this deployment.';

function serializeNotifications(
  record: MockSessionRecord,
): SessionNotifications {
  const saved = record.notifications;
  return {
    session_id: record.session.id,
    webhooks: saved.webhooks.map((webhook) => ({ ...webhook })),
    email: {
      enabled: saved.email.enabled,
      recipients: [...saved.email.recipients],
    },
    available: { ...saved.available },
  };
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function parseNotificationsPutBody(
  body: unknown,
):
  | { ok: true; normalized: NotificationsPutBody }
  | { ok: false; message: string } {
  if (!isPlainRecord(body)) {
    return { ok: false, message: 'Body must be a JSON object.' };
  }
  if (!('webhooks' in body) || !('email' in body)) {
    return {
      ok: false,
      message: 'webhooks and email are required.',
    };
  }
  if (!Array.isArray(body.webhooks)) {
    return { ok: false, message: 'webhooks must be an array.' };
  }
  const webhookRows: NotificationForm['webhooks'] = [];
  for (const [index, item] of body.webhooks.entries()) {
    if (
      !isPlainRecord(item) ||
      typeof item.url !== 'string' ||
      typeof item.enabled !== 'boolean'
    ) {
      return {
        ok: false,
        message: `webhooks[${index}] must contain a string url and boolean enabled.`,
      };
    }
    webhookRows.push({
      id: `webhook-${index}`,
      url: item.url,
      enabled: item.enabled,
    });
  }
  if (!isPlainRecord(body.email)) {
    return { ok: false, message: 'email must be an object.' };
  }
  if (typeof body.email.enabled !== 'boolean') {
    return { ok: false, message: 'email.enabled must be a boolean.' };
  }
  if (!Array.isArray(body.email.recipients)) {
    return { ok: false, message: 'email.recipients must be an array.' };
  }
  const recipientRows: NotificationForm['email']['recipients'] = [];
  for (const [index, item] of body.email.recipients.entries()) {
    if (typeof item !== 'string') {
      return {
        ok: false,
        message: `email.recipients[${index}] must be a string.`,
      };
    }
    recipientRows.push({ id: `recipient-${index}`, value: item });
  }
  const form: NotificationForm = {
    webhooks: webhookRows,
    email: { enabled: body.email.enabled, recipients: recipientRows },
  };
  const validation = validateNotificationForm(form);
  if (validation.hasErrors) {
    return {
      ok: false,
      message: validation.summary ?? 'Invalid notification settings.',
    };
  }
  return { ok: true, normalized: buildNotificationsPutBody(form) };
}

function mediaErrorResponse(
  status: number,
  code: string,
  message: string,
  extraHeaders: Record<string, string> = {},
) {
  return HttpResponse.json(
    { error: { code, message } },
    { status, headers: { ...mediaJsonHeaders, ...extraHeaders } },
  );
}

const SHA256_HEX_REGEX = /^[0-9a-f]{64}$/;
const MIME_FORMAT_REGEX = /^[a-z0-9.+-]+\/[a-z0-9.+-]+$/;

async function computeSha256Hex(bytes: Uint8Array): Promise<string> {
  if (typeof crypto !== 'undefined' && crypto.subtle) {
    const copy = new Uint8Array(bytes.byteLength);
    copy.set(bytes);
    const digest = await crypto.subtle.digest('SHA-256', copy.buffer);
    return Array.from(new Uint8Array(digest))
      .map((byte) => byte.toString(16).padStart(2, '0'))
      .join('');
  }
  return '0'.repeat(64);
}

function computeMockMediaQuota(media: MockSessionAssetsState): MediaQuota {
  let usedBytes = 0;
  let assetCount = 0;
  for (const asset of media.assets) {
    if (asset.status === 'deleted' || asset.status === 'deleting') continue;
    assetCount += 1;
    if (asset.status !== 'failed') {
      usedBytes += asset.size_bytes;
    }
  }
  return {
    used_bytes: usedBytes,
    limit_bytes: media.limitBytes,
    asset_count: assetCount,
    max_assets: media.maxAssets,
  };
}

function sanitizeUploadFilename(raw: string): string | null {
  const withoutNulls = raw.replace(/\0/g, '');
  const parts = withoutNulls.split(/[\\/]+/);
  const base = parts[parts.length - 1] ?? '';
  let cleaned = '';
  for (let index = 0; index < base.length; index += 1) {
    const code = base.charCodeAt(index);
    if (code < 0x20 || code === 0x7f) continue;
    cleaned += base[index];
  }
  const trimmed = cleaned.trim();
  if (
    trimmed === '' ||
    trimmed === '.' ||
    trimmed === '..' ||
    codePointLength(trimmed) > 255
  ) {
    return null;
  }
  return trimmed;
}

function deriveDisplayNameFromFilename(filename: string): string {
  const lastDot = filename.lastIndexOf('.');
  const stem = lastDot > 0 ? filename.slice(0, lastDot) : filename;
  const trimmed = stem.trim() || filename;
  return Array.from(trimmed).slice(0, MEDIA_DISPLAY_NAME_MAX).join('');
}

function buildMockVariants(
  sessionId: string,
  assetId: string,
  kind: MediaAssetKind,
  mimeType: string,
  sizeBytes: number,
): MediaAssetVariant[] {
  const base = `/api/sessions/${sessionId}/assets/${assetId}/content`;
  if (kind === 'video') {
    return [
      {
        name: 'thumb',
        mime_type: 'image/webp',
        size_bytes: Math.min(sizeBytes, 18_400),
        width: 480,
        height: 270,
        duration_ms: null,
        content_url: `${base}?variant=thumb`,
      },
      {
        name: 'poster',
        mime_type: 'image/webp',
        size_bytes: Math.min(sizeBytes, 42_000),
        width: 1280,
        height: 720,
        duration_ms: null,
        content_url: `${base}?variant=poster`,
      },
      {
        name: 'source',
        mime_type: 'video/mp4',
        size_bytes: sizeBytes,
        width: 1280,
        height: 720,
        duration_ms: 45_000,
        content_url: `${base}?variant=source`,
      },
      {
        name: 'agent_preview',
        mime_type: 'image/jpeg',
        size_bytes: Math.min(sizeBytes, 32_000),
        width: 1024,
        height: 576,
        duration_ms: null,
        content_url: `${base}?variant=agent_preview`,
      },
    ];
  }
  const isAnimatedGif = mimeType === 'image/gif';
  const canonicalSourceMime = isAnimatedGif ? 'image/gif' : 'image/webp';
  const canonicalEdgeWidth = isAnimatedGif ? 1200 : 1200;
  const canonicalEdgeHeight = isAnimatedGif ? 800 : 800;
  const canonicalSize = isAnimatedGif ? sizeBytes : sizeBytes;
  return [
    {
      name: 'thumb',
      mime_type: 'image/webp',
      size_bytes: Math.min(sizeBytes, 16_000),
      width: 480,
      height: 320,
      duration_ms: null,
      content_url: `${base}?variant=thumb`,
    },
    {
      name: 'web',
      mime_type: 'image/webp',
      size_bytes: canonicalSize,
      width: canonicalEdgeWidth,
      height: canonicalEdgeHeight,
      duration_ms: null,
      content_url: `${base}?variant=web`,
    },
    {
      name: 'source',
      mime_type: canonicalSourceMime,
      size_bytes: canonicalSize,
      width: canonicalEdgeWidth,
      height: canonicalEdgeHeight,
      duration_ms: null,
      content_url: `${base}?variant=source`,
    },
    {
      name: 'agent_preview',
      mime_type: 'image/jpeg',
      size_bytes: Math.min(sizeBytes, 48_000),
      width: 1024,
      height: 683,
      duration_ms: null,
      content_url: `${base}?variant=agent_preview`,
    },
  ];
}

function parseSingleByteRange(
  rangeHeader: string,
  totalSize: number,
): { start: number; end: number } | null {
  const trimmed = rangeHeader.trim();
  if (!trimmed.startsWith('bytes=')) return null;
  const spec = trimmed.slice('bytes='.length).trim();
  if (spec === '' || spec.includes(',')) return null;
  const dashIndex = spec.indexOf('-');
  if (dashIndex === -1) return null;
  const startRaw = spec.slice(0, dashIndex).trim();
  const endRaw = spec.slice(dashIndex + 1).trim();
  if (startRaw === '' && endRaw === '') return null;
  if (startRaw === '') {
    if (!/^\d+$/.test(endRaw)) return null;
    const suffix = Number(endRaw);
    if (!Number.isInteger(suffix) || suffix <= 0) return null;
    const start = Math.max(0, totalSize - suffix);
    return { start, end: totalSize - 1 };
  }
  if (!/^\d+$/.test(startRaw)) return null;
  const start = Number(startRaw);
  if (!Number.isInteger(start) || start < 0 || start >= totalSize) return null;
  if (endRaw === '') {
    return { start, end: totalSize - 1 };
  }
  if (!/^\d+$/.test(endRaw)) return null;
  const end = Math.min(totalSize - 1, Number(endRaw));
  if (!Number.isInteger(end) || end < start) return null;
  return { start, end };
}

function looksLikeSvgPayload(bytes: Uint8Array): boolean {
  const sample = new TextDecoder('utf-8', { fatal: false })
    .decode(bytes.subarray(0, 256))
    .trimStart()
    .toLowerCase();
  return (
    sample.startsWith('<svg') ||
    (sample.startsWith('<?xml') && sample.includes('<svg'))
  );
}

const MOCK_MP4_BYTES = new Uint8Array([
  0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70, 0x6d, 0x70, 0x34, 0x32, 0x00,
  0x00, 0x00, 0x00, 0x6d, 0x70, 0x34, 0x32, 0x69, 0x73, 0x6f, 0x6d,
]);

export const sessionsUrl = `${env.API_URL}/sessions`;

export const sessionsHandlers = [
  http.get(sessionsUrl, () => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const currentUser = getMockAuthUser();
    const account = currentUser
      ? getMockAccountById(currentUser.id)
      : undefined;
    const effectiveLimit =
      sessionLimitOverride ??
      account?.max_retained_sessions ??
      SESSION_LIMIT_DEFAULT;
    const sessions = [...store.values()]
      .filter((record) => record.owner_id === currentUser?.id)
      .map((record) => ({ ...record.session }))
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
    if (!includeSessionLimit) {
      return HttpResponse.json({ sessions }, { headers: noStoreHeaders });
    }
    return HttpResponse.json(
      {
        sessions,
        limit: sessionResponseLimit ?? effectiveLimit,
      },
      { headers: noStoreHeaders },
    );
  }),

  http.post(sessionsUrl, async ({ request }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const currentUser = getMockAuthUser();
    const account = currentUser
      ? getMockAccountById(currentUser.id)
      : undefined;
    const effectiveLimit =
      sessionLimitOverride ??
      account?.max_retained_sessions ??
      SESSION_LIMIT_DEFAULT;
    let body: unknown = {};
    const text = await request.text();
    if (text !== '') {
      try {
        body = JSON.parse(text);
      } catch {
        return errorResponse(400, 'invalid_request', 'Malformed JSON body.');
      }
    }
    if (typeof body !== 'object' || body === null || Array.isArray(body)) {
      return errorResponse(400, 'invalid_request', 'Body must be an object.');
    }
    const rawTitle = (body as { title?: unknown }).title;
    let title = 'New session';
    if (rawTitle !== undefined) {
      if (typeof rawTitle !== 'string') {
        return errorResponse(400, 'invalid_request', 'Title must be a string.');
      }
      const trimmed = rawTitle.trim();
      if (trimmed.length > 200) {
        return errorResponse(
          400,
          'invalid_request',
          'Title must be at most 200 characters.',
        );
      }
      if (trimmed !== '') title = trimmed;
    }

    const ownedCount = [...store.values()].filter(
      (record) => record.owner_id === currentUser?.id,
    ).length;
    if (forceSessionLimitReached || ownedCount >= effectiveLimit) {
      return errorResponse(
        409,
        'session_limit_reached',
        sessionLimitReachedMessage(effectiveLimit),
      );
    }
    if (store.size >= 100) {
      return errorResponse(
        409,
        'session_limit_reached',
        'Platform session capacity reached. Please contact an administrator or delete unused sessions.',
      );
    }

    const timestamp = new Date().toISOString();
    const session: Session = {
      id: nextUuid('session'),
      title,
      status: 'idle',
      published_url: null,
      published_at: null,
      last_error: null,
      created_at: timestamp,
      updated_at: timestamp,
    };
    store.set(session.id, {
      owner_id: currentUser?.id ?? MOCK_USER_ID,
      session,
      messages: [],
      turns: [],
      data: { collections: [], records: [] },
      routeNames: [],
      usage: normalizeMockUsage(session.id),
      notifications: normalizeMockNotifications(),
      media: normalizeMockMedia(),
    });
    return HttpResponse.json(session, { status: 201 });
  }),

  http.get(`${sessionsUrl}/:id`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    return HttpResponse.json({ ...record.session });
  }),

  http.patch(`${sessionsUrl}/:id`, async ({ params, request }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const { session } = record;
    if (isDeletionStatus(session.status)) {
      return errorResponse(
        409,
        'session_deleting',
        'Session is in deletion; it cannot be renamed.',
      );
    }
    const contentType = (
      request.headers.get('content-type') ?? ''
    ).toLowerCase();
    const mediaType = contentType.split(';')[0]?.trim();
    if (mediaType !== 'application/json') {
      return errorResponse(
        400,
        'invalid_request',
        'Content-Type must be application/json.',
      );
    }
    let body: unknown;
    try {
      body = JSON.parse(await request.text());
    } catch {
      return errorResponse(400, 'invalid_request', 'Malformed JSON body.');
    }
    if (!isPlainRecord(body)) {
      return errorResponse(400, 'invalid_request', 'Body must be an object.');
    }
    const rawTitle = body.title;
    if (typeof rawTitle !== 'string') {
      return errorResponse(400, 'invalid_request', 'Title must be a string.');
    }
    const title = rawTitle.trim();
    if (title === '') {
      return errorResponse(400, 'invalid_request', 'Title cannot be empty.');
    }
    if (title.length > 200) {
      return errorResponse(
        400,
        'invalid_request',
        'Title must be at most 200 characters.',
      );
    }
    record.session = {
      ...session,
      title,
      updated_at: nextTimestamp(session.updated_at),
    };
    return HttpResponse.json(
      { ...record.session },
      { headers: noStoreHeaders },
    );
  }),

  http.get(`${sessionsUrl}/:id/config`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    return HttpResponse.json(buildRouteConfig(record), {
      headers: noStoreHeaders,
    });
  }),

  http.put(`${sessionsUrl}/:id/config`, async ({ params, request }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    if (isDeletionStatus(record.session.status)) {
      return errorResponse(
        409,
        'session_deleting',
        'Session is in deletion; route configuration cannot be changed.',
      );
    }
    let body: unknown;
    try {
      body = JSON.parse(await request.text());
    } catch {
      return errorResponse(400, 'invalid_request', 'Malformed JSON body.');
    }
    const parsed = parseRouteNamesBody(body);
    if (!parsed.ok) {
      return errorResponse(400, 'invalid_request', parsed.message);
    }
    const seen = new Set<string>();
    for (const name of parsed.names) {
      if (seen.has(name)) {
        return errorResponse(
          409,
          'route_name_conflict',
          ROUTE_CONFLICT_MESSAGE,
        );
      }
      seen.add(name);
    }
    for (const other of store.values()) {
      if (other.session.id === record.session.id) continue;
      if (other.routeNames.some((name) => seen.has(name))) {
        return errorResponse(
          409,
          'route_name_conflict',
          ROUTE_CONFLICT_MESSAGE,
        );
      }
    }
    record.routeNames = parsed.names;
    return HttpResponse.json(buildRouteConfig(record), {
      headers: noStoreHeaders,
    });
  }),

  http.get(`${sessionsUrl}/:id/share/qr`, ({ params, request }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const url = new URL(request.url);
    const formatParam = url.searchParams.get('format');
    const format = formatParam === null ? 'png' : formatParam;
    if (format !== 'png' && format !== 'svg') {
      return errorResponse(
        400,
        'invalid_request',
        'format must be png or svg.',
      );
    }
    const sizeParam = url.searchParams.get('size');
    let size = 512;
    if (sizeParam !== null) {
      if (!/^\d+$/.test(sizeParam)) {
        return errorResponse(
          400,
          'invalid_request',
          'size must be an integer between 128 and 1024.',
        );
      }
      size = Number(sizeParam);
      if (!Number.isInteger(size) || size < 128 || size > 1024) {
        return errorResponse(
          400,
          'invalid_request',
          'size must be an integer between 128 and 1024.',
        );
      }
    }
    const kit = buildShareKit(record);
    const shareUnavailable = () =>
      errorResponse(
        409,
        'share_unavailable',
        'The published site or selected route is not available.',
      );
    if (!kit.published) return shareUnavailable();
    const routeParam = url.searchParams.get('route');
    const selected =
      routeParam !== null && routeParam.trim() !== ''
        ? kit.urls.find((route) => route.name === routeParam.trim())
        : (kit.urls.find((route) => route.is_default) ??
          kit.urls[kit.urls.length - 1]);
    if (!selected) return shareUnavailable();
    const filename = `qr-${safeMockFilename(selected.name)}.${format}`;
    if (format === 'svg') {
      return new HttpResponse(buildMockQrSvg(selected.url, size), {
        status: 200,
        headers: {
          'Content-Type': 'image/svg+xml; charset=utf-8',
          'Cache-Control': 'no-store',
          'Content-Disposition': `inline; filename="${filename}"`,
        },
      });
    }
    return new HttpResponse(mockQrPngBytes(), {
      status: 200,
      headers: {
        'Content-Type': 'image/png',
        'Cache-Control': 'no-store',
        'Content-Disposition': `inline; filename="${filename}"`,
      },
    });
  }),

  http.get(`${sessionsUrl}/:id/share`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    return HttpResponse.json(buildShareKit(record), {
      headers: noStoreHeaders,
    });
  }),

  http.get(`${sessionsUrl}/:id/messages`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    return HttpResponse.json({
      messages: record.messages.map(cloneMessage),
    });
  }),

  http.get(`${sessionsUrl}/:id/transcript.md`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const bytes = new TextEncoder().encode(
      buildMockTranscript(record, new Date().toISOString()),
    );
    const filename = `aether-${exportCsvShortSessionId(
      record.session.id,
    )}-transcript.md`;
    return new HttpResponse(bytes, {
      status: 200,
      headers: {
        'Content-Type': 'text/markdown; charset=utf-8',
        'Content-Disposition': `attachment; filename="${filename}"`,
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
      },
    });
  }),

  http.get(`${sessionsUrl}/:id/data/stats`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const seed = record.data.stats;
    if (seed?.failure === 'session_not_found') return sessionNotFound();
    if (seed?.failure === 'internal_error') {
      return errorResponse(500, 'internal_error', 'Internal server error.');
    }
    if (seed !== undefined && Object.hasOwn(seed, 'raw')) {
      return HttpResponse.json(seed.raw as never, { headers: noStoreHeaders });
    }
    return HttpResponse.json(buildDerivedStats(record), {
      headers: noStoreHeaders,
    });
  }),

  http.get(`${sessionsUrl}/:id/data/export.csv`, ({ params, request }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    if (record.data.exportFailure === 'internal_error') {
      return errorResponse(500, 'internal_error', 'Internal server error.');
    }
    const url = new URL(request.url);
    const collectionParam = url.searchParams.get('collection');
    if (collectionParam !== null && !isDataCollectionSlug(collectionParam)) {
      return errorResponse(
        400,
        'invalid_request',
        'Invalid collection filter.',
      );
    }
    const matching = record.data.records.filter(
      (item) => collectionParam === null || item.collection === collectionParam,
    );
    const bytes = new TextEncoder().encode(buildMockCsv(matching));
    const filename = exportCsvFallbackFilename(
      record.session.id,
      collectionParam,
    );
    return new HttpResponse(bytes, {
      status: 200,
      headers: {
        'Content-Type': 'text/csv; charset=utf-8',
        'Content-Disposition': `attachment; filename="${filename}"`,
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
      },
    });
  }),

  http.get(`${sessionsUrl}/:id/data`, ({ params, request }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const url = new URL(request.url);
    const collectionParam = url.searchParams.get('collection');
    if (collectionParam !== null && !isDataCollectionSlug(collectionParam)) {
      return errorResponse(
        400,
        'invalid_request',
        'Invalid collection filter.',
      );
    }
    const limitParam = url.searchParams.get('limit');
    let limit = DATA_LIMIT_DEFAULT;
    if (limitParam !== null) {
      const parsedLimit = /^\d+$/.test(limitParam)
        ? Number(limitParam)
        : Number.NaN;
      if (!isValidDataLimit(parsedLimit)) {
        return errorResponse(400, 'invalid_request', 'Invalid limit.');
      }
      limit = parsedLimit;
    }
    const matching = record.data.records.filter(
      (item) => collectionParam === null || item.collection === collectionParam,
    );
    const sorted = matching.slice().sort((a, b) => {
      const timeA = Date.parse(a.submitted_at);
      const timeB = Date.parse(b.submitted_at);
      if (Number.isFinite(timeA) && Number.isFinite(timeB) && timeA !== timeB) {
        return timeB - timeA;
      }
      if (a.submitted_at !== b.submitted_at) {
        return b.submitted_at.localeCompare(a.submitted_at);
      }
      const collectionOrder = b.collection.localeCompare(a.collection);
      if (collectionOrder !== 0) return collectionOrder;
      return b.line - a.line;
    });
    const records = sorted.slice(0, limit).map(cloneSiteDataRecord);
    return HttpResponse.json(
      {
        collections: record.data.collections.map(cloneSiteDataCollection),
        records,
        total_records: matching.length,
        truncated: matching.length > records.length,
      },
      { headers: { 'Cache-Control': 'no-store' } },
    );
  }),

  http.get(`${sessionsUrl}/:id/notifications`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const saved = record.notifications;
    if (saved.getFailure === 'session_not_found') return sessionNotFound();
    if (saved.getFailure === 'internal_error') {
      return errorResponse(500, 'internal_error', 'Internal server error.');
    }
    if (saved.hasRawGet) {
      return HttpResponse.json((saved.rawGet ?? null) as never, {
        headers: noStoreHeaders,
      });
    }
    return HttpResponse.json(serializeNotifications(record), {
      headers: noStoreHeaders,
    });
  }),

  http.put(`${sessionsUrl}/:id/notifications`, async ({ params, request }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    if (record.notifications.putFailure === 'internal_error') {
      return errorResponse(500, 'internal_error', 'Internal server error.');
    }
    if (isDeletionStatus(record.session.status)) {
      return errorResponse(
        409,
        'session_deleting',
        'Session is in deletion; notification settings cannot be changed.',
      );
    }
    let body: unknown;
    try {
      body = JSON.parse(await request.text());
    } catch {
      return errorResponse(400, 'invalid_request', 'Malformed JSON body.');
    }
    const parsed = parseNotificationsPutBody(body);
    if (!parsed.ok) {
      return errorResponse(400, 'invalid_request', parsed.message);
    }
    const available = record.notifications.available;
    if (parsed.normalized.email.enabled && !available.email) {
      return errorResponse(
        409,
        'notification_channel_unavailable',
        EMAIL_UNAVAILABLE_ERROR,
      );
    }
    record.notifications = {
      ...record.notifications,
      webhooks: parsed.normalized.webhooks,
      email: parsed.normalized.email,
    };
    return HttpResponse.json(serializeNotifications(record), {
      headers: noStoreHeaders,
    });
  }),

  http.get(`${sessionsUrl}/:id/turns`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    // Tests often override session/message routes without seeding the store;
    // the default turns response is always a valid empty history.
    if (!record) return HttpResponse.json({ turns: [] });
    return HttpResponse.json({ turns: record.turns.map(cloneTurn) });
  }),

  http.post(`${sessionsUrl}/:id/plans/:planId/approve`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const { session } = record;
    if (isDeletionStatus(session.status)) {
      return errorResponse(
        409,
        'session_deleting',
        'Session is in deletion; approval is not allowed.',
      );
    }
    if (session.status === 'publishing') {
      return errorResponse(
        409,
        'publish_in_progress',
        'This session is already publishing.',
      );
    }
    if (session.status === 'queued' || session.status === 'generating') {
      return errorResponse(
        409,
        'turn_in_progress',
        'A turn is already in progress for this session.',
      );
    }
    const planId = String(params.planId);
    let planTurn: TurnRecord | undefined;
    for (const turn of record.turns) {
      if (turn.plan?.plan_id === planId) {
        planTurn = turn;
        break;
      }
    }
    const plan = planTurn?.plan;
    if (!planTurn || !plan) {
      return errorResponse(404, 'plan_not_found', 'Plan not found.');
    }
    const currentPending = record.turns.find(
      (turn) => turn.plan?.status === 'pending',
    )?.plan;
    if (
      session.status !== 'awaiting_plan' ||
      plan.status !== 'pending' ||
      currentPending?.plan_id !== plan.plan_id
    ) {
      return errorResponse(
        409,
        'plan_not_pending',
        'Plan is not the current pending plan.',
      );
    }
    if (sessionTokenLimitReached(record)) {
      return errorResponse(
        409,
        SESSION_TOKEN_LIMIT_REACHED_CODE,
        SESSION_TOKEN_LIMIT_REACHED_MESSAGE,
      );
    }
    const ownerAccount = getMockAccountById(record.owner_id);
    if (
      ownerAccount &&
      ownerAccount.max_total_tokens !== null &&
      ownerAccount.lifetime_tokens_used >= ownerAccount.max_total_tokens
    ) {
      return errorResponse(
        409,
        USER_TOKEN_LIMIT_REACHED_CODE,
        USER_TOKEN_LIMIT_REACHED_MESSAGE,
      );
    }
    const now = nextTimestamp(session.updated_at);
    const approvedPlan: Plan = { ...plan, status: 'approved', decided_at: now };
    planTurn.plan = approvedPlan;
    planTurn.updated_at = now;
    const executionTurnId = nextUuid('turn');
    const message: Message = {
      id: nextUuid('message'),
      role: 'user',
      content: `Approve plan: ${approvedPlan.title}`,
      turn_id: executionTurnId,
      created_at: now,
    };
    record.messages.push(message);
    record.turns.push({
      turn_id: executionTurnId,
      kind: 'execution',
      status: 'running',
      plan: null,
      progress: {
        stage: 'analyzing',
        title: 'Working on your request',
        detail: null,
        plan: [],
        status: 'running',
        source: 'derived',
        updated_at: now,
      },
      activity: [],
      truncated: false,
      created_at: now,
      updated_at: now,
    });
    record.session = {
      ...session,
      status: 'generating',
      last_error: null,
      updated_at: now,
    };
    return HttpResponse.json({ ...record.session }, { status: 202 });
  }),

  http.post(`${sessionsUrl}/:id/publish`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const { session } = record;
    if (isDeletionStatus(session.status)) {
      return errorResponse(
        409,
        'session_deleting',
        'Chat and publishing are disabled during deletion.',
      );
    }
    if (session.status === 'queued' || session.status === 'generating') {
      return errorResponse(
        409,
        'turn_in_progress',
        'A turn is already in progress for this session.',
      );
    }
    if (session.status === 'publishing') {
      return errorResponse(
        409,
        'publish_in_progress',
        'This session is already publishing.',
      );
    }
    if (session.status === 'awaiting_plan') {
      return errorResponse(
        409,
        'plan_pending',
        'Approve the plan first before publishing.',
      );
    }
    const anotherPublishing = [...store.values()].some(
      (item) =>
        item.session.id !== session.id && item.session.status === 'publishing',
    );
    if (anotherPublishing) {
      return errorResponse(
        409,
        'publish_busy',
        'Another publish build is currently running.',
      );
    }
    session.status = 'publishing';
    session.last_error = null;
    session.updated_at = nextTimestamp(session.updated_at);
    return HttpResponse.json({ ...session }, { status: 202 });
  }),

  http.post(`${sessionsUrl}/:id/delete`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const { session } = record;
    if (session.status === 'queued' || session.status === 'generating') {
      return errorResponse(
        409,
        'turn_in_progress',
        'A turn is already in progress for this session.',
      );
    }
    if (session.status === 'publishing') {
      return errorResponse(
        409,
        'publish_in_progress',
        'This session is already publishing.',
      );
    }
    if (session.status === 'deleting') {
      return errorResponse(
        409,
        'delete_in_progress',
        'Staged deletion cleanup is already running for this session.',
      );
    }
    if (session.status === 'delete_ready') {
      return errorResponse(
        409,
        'cleanup_already_complete',
        'Staged cleanup already completed; use DELETE /api/sessions/{id} to finalize.',
      );
    }
    const now = nextTimestamp(session.updated_at);
    for (const turn of record.turns) {
      if (turn.plan?.status === 'pending') {
        turn.plan = { ...turn.plan, status: 'superseded', decided_at: now };
        turn.updated_at = now;
      }
    }
    session.status = 'deleting';
    session.last_error = null;
    session.updated_at = now;
    return HttpResponse.json({ ...session }, { status: 202 });
  }),

  http.delete(`${sessionsUrl}/:id`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const id = String(params.id);
    const record = findRecord(id);
    if (!record) return sessionNotFound();
    const { session } = record;
    if (session.status === 'deleting') {
      return errorResponse(
        409,
        'delete_in_progress',
        'Staged deletion cleanup is still running for this session.',
      );
    }
    if (session.status !== 'delete_ready') {
      return errorResponse(
        409,
        'cleanup_required',
        'Staged cleanup has not completed for this session.',
      );
    }
    store.delete(id);
    return new HttpResponse(null, { status: 204 });
  }),

  http.get(`${sessionsUrl}/:id/assets`, ({ params, request }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record)
      return mediaErrorResponse(404, 'session_not_found', 'Session not found.');
    const url = new URL(request.url);
    const kindParam = url.searchParams.get('kind');
    if (kindParam !== null && !isMediaAssetKind(kindParam)) {
      return mediaErrorResponse(400, 'invalid_request', 'Invalid kind filter.');
    }
    const statusParam = url.searchParams.get('status');
    if (statusParam !== null && !isMediaAssetActiveStatus(statusParam)) {
      return mediaErrorResponse(
        400,
        'invalid_request',
        'Invalid status filter.',
      );
    }
    const active = record.media.assets.filter(
      (asset) => asset.status !== 'deleted' && asset.status !== 'deleting',
    );
    const filtered = active.filter(
      (asset) =>
        (kindParam === null || asset.kind === kindParam) &&
        (statusParam === null || asset.status === statusParam),
    );
    return HttpResponse.json(
      {
        assets: sortMediaAssets(filtered).map(cloneMediaAsset),
        quota: computeMockMediaQuota(record.media),
      },
      { headers: mediaJsonHeaders },
    );
  }),

  http.post(
    `${sessionsUrl}/:id/assets/uploads`,
    async ({ params, request }) => {
      const denied = requireMockAuth();
      if (denied) return denied;
      const record = findRecord(String(params.id));
      if (!record)
        return mediaErrorResponse(
          404,
          'session_not_found',
          'Session not found.',
        );
      if (record.media.initFailure === 'rate_limited') {
        return mediaErrorResponse(
          429,
          'rate_limited',
          'Upload rate limit exceeded. Please wait a moment and try again.',
          { 'Retry-After': '30' },
        );
      }
      if (isDeletionStatus(record.session.status)) {
        return mediaErrorResponse(
          409,
          'session_deleting',
          'Session is in deletion; media uploads are disabled.',
        );
      }
      const contentType = (
        request.headers.get('content-type') ?? ''
      ).toLowerCase();
      if (contentType.split(';')[0]?.trim() !== 'application/json') {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'Content-Type must be application/json.',
        );
      }
      let body: unknown;
      try {
        body = JSON.parse(await request.text());
      } catch {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'Malformed JSON body.',
        );
      }
      if (!isPlainRecord(body)) {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'Body must be a JSON object.',
        );
      }
      if (typeof body.filename !== 'string') {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'filename must be a string.',
        );
      }
      const sanitizedFilename = sanitizeUploadFilename(body.filename);
      if (!sanitizedFilename) {
        return mediaErrorResponse(400, 'invalid_request', 'Invalid filename.');
      }
      if (
        typeof body.size_bytes !== 'number' ||
        !Number.isInteger(body.size_bytes) ||
        body.size_bytes < 1
      ) {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'size_bytes must be a positive integer.',
        );
      }
      if (typeof body.declared_mime !== 'string') {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'declared_mime must be a string.',
        );
      }
      const declaredMime = body.declared_mime.trim().toLowerCase();
      if (!MIME_FORMAT_REGEX.test(declaredMime)) {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'Invalid declared_mime format.',
        );
      }
      let displayName = deriveDisplayNameFromFilename(sanitizedFilename);
      if (body.display_name !== undefined && body.display_name !== null) {
        if (typeof body.display_name !== 'string') {
          return mediaErrorResponse(
            400,
            'invalid_request',
            'display_name must be a string.',
          );
        }
        if (hasAsciiControlChars(body.display_name)) {
          return mediaErrorResponse(
            400,
            'invalid_request',
            'display_name cannot contain control characters.',
          );
        }
        const trimmed = body.display_name.trim();
        if (trimmed !== '') {
          if (codePointLength(trimmed) > MEDIA_DISPLAY_NAME_MAX) {
            return mediaErrorResponse(
              400,
              'invalid_request',
              `display_name must be at most ${MEDIA_DISPLAY_NAME_MAX} characters.`,
            );
          }
          displayName = trimmed;
        }
      }
      let altText: string | null = null;
      if (body.alt_text !== undefined && body.alt_text !== null) {
        if (typeof body.alt_text !== 'string') {
          return mediaErrorResponse(
            400,
            'invalid_request',
            'alt_text must be a string.',
          );
        }
        if (hasAsciiControlChars(body.alt_text)) {
          return mediaErrorResponse(
            400,
            'invalid_request',
            'alt_text cannot contain control characters.',
          );
        }
        const trimmed = body.alt_text.trim();
        if (codePointLength(trimmed) > MEDIA_ALT_TEXT_MAX) {
          return mediaErrorResponse(
            400,
            'invalid_request',
            `alt_text must be at most ${MEDIA_ALT_TEXT_MAX} characters.`,
          );
        }
        altText = trimmed === '' ? null : trimmed;
      }
      let expectedSha: string | null = null;
      if (body.sha256 !== undefined && body.sha256 !== null) {
        if (
          typeof body.sha256 !== 'string' ||
          !SHA256_HEX_REGEX.test(body.sha256)
        ) {
          return mediaErrorResponse(400, 'invalid_request', 'Invalid sha256.');
        }
        expectedSha = body.sha256;
      }

      if (!(MEDIA_ALLOWED_MIMES as readonly string[]).includes(declaredMime)) {
        return mediaErrorResponse(
          415,
          'unsupported_media_type',
          declaredMime === 'image/svg+xml'
            ? 'SVG files are not supported in MVP. Upload JPEG, PNG, WebP, GIF, or MP4.'
            : 'Unsupported media type. Allowed: JPEG, PNG, WebP, GIF, MP4.',
        );
      }

      const kind: MediaAssetKind =
        declaredMime === 'video/mp4' ? 'video' : 'image';
      const maxBytes =
        kind === 'video' ? MEDIA_MAX_VIDEO_BYTES : MEDIA_MAX_IMAGE_BYTES;
      if (body.size_bytes > maxBytes) {
        return mediaErrorResponse(
          413,
          'payload_too_large',
          kind === 'video'
            ? 'MP4 video exceeds the 100 MiB size limit.'
            : 'Image exceeds the 15 MiB size limit.',
        );
      }

      if (record.media.initFailure === 'insufficient_storage') {
        return mediaErrorResponse(
          507,
          'insufficient_storage',
          'Server media storage is temporarily full. Please try again later.',
        );
      }

      const currentQuota = computeMockMediaQuota(record.media);
      if (
        currentQuota.asset_count + 1 > currentQuota.max_assets ||
        currentQuota.used_bytes + body.size_bytes > currentQuota.limit_bytes
      ) {
        return mediaErrorResponse(
          409,
          'asset_quota_exceeded',
          'Session media quota exceeded (300 MiB or 100 assets). Delete unused assets first.',
        );
      }

      const uploadId = nextUuid('upload');
      const assetId = nextUuid('asset');
      const now = nextTimestamp();
      const partSizeBytes = Math.min(
        Math.max(1, record.media.partSizeBytes),
        MEDIA_MAX_PART_BYTES,
      );
      const maxParts = Math.min(
        64,
        Math.max(1, Math.ceil(body.size_bytes / partSizeBytes)),
      );
      const expiresAt = new Date(Date.now() + 3_600_000).toISOString();

      const asset: MediaAsset = {
        id: assetId,
        session_id: record.session.id,
        kind,
        status: 'uploading',
        display_name: displayName,
        original_filename: sanitizedFilename,
        mime_type: declaredMime,
        size_bytes: body.size_bytes,
        sha256: null,
        width: null,
        height: null,
        duration_ms: null,
        alt_text: altText,
        tags: [],
        error_code: null,
        error_message: null,
        variants: [],
        created_at: now,
        updated_at: now,
      };
      record.media.assets.unshift(asset);
      record.media.uploads.set(uploadId, {
        upload_id: uploadId,
        session_id: record.session.id,
        asset_id: assetId,
        declared_size_bytes: body.size_bytes,
        declared_mime: declaredMime,
        expected_sha256: expectedSha,
        part_size_bytes: partSizeBytes,
        max_parts: maxParts,
        expires_at: expiresAt,
        status: 'open',
        parts: new Map(),
      });

      return HttpResponse.json(
        {
          upload_id: uploadId,
          asset_id: assetId,
          part_size_bytes: partSizeBytes,
          max_parts: maxParts,
          expires_at: expiresAt,
        },
        { status: 201, headers: mediaJsonHeaders },
      );
    },
  ),

  http.put(
    `${sessionsUrl}/:id/assets/uploads/:uploadId/parts/:partNo`,
    async ({ params, request }) => {
      const denied = requireMockAuth();
      if (denied) return denied;
      const record = findRecord(String(params.id));
      if (!record)
        return mediaErrorResponse(
          404,
          'session_not_found',
          'Session not found.',
        );
      if (isDeletionStatus(record.session.status)) {
        return mediaErrorResponse(
          409,
          'session_deleting',
          'Session is in deletion; media uploads are disabled.',
        );
      }
      const upload = record.media.uploads.get(String(params.uploadId));
      if (upload?.status !== 'open') {
        return mediaErrorResponse(
          404,
          'upload_not_found',
          'Upload session not found.',
        );
      }
      const partNoRaw = String(params.partNo);
      const partNo = /^\d+$/.test(partNoRaw) ? Number(partNoRaw) : Number.NaN;
      if (
        !Number.isInteger(partNo) ||
        partNo < 1 ||
        partNo > upload.max_parts
      ) {
        return mediaErrorResponse(400, 'invalid_request', 'Invalid part_no.');
      }
      const contentType = (
        request.headers.get('content-type') ?? ''
      ).toLowerCase();
      if (contentType.split(';')[0]?.trim() !== 'application/octet-stream') {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'Content-Type must be application/octet-stream.',
        );
      }
      const expectedPartSha = request.headers.get('x-part-sha256');
      if (expectedPartSha !== null && !SHA256_HEX_REGEX.test(expectedPartSha)) {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'Invalid X-Part-Sha256 header.',
        );
      }

      const buffer = await request.arrayBuffer();
      const bytes = new Uint8Array(buffer);
      if (bytes.byteLength === 0) {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'Upload part cannot be empty.',
        );
      }
      let otherPartsTotal = 0;
      for (const [existingNo, part] of upload.parts.entries()) {
        if (existingNo !== partNo) otherPartsTotal += part.size_bytes;
      }
      if (
        bytes.byteLength > MEDIA_MAX_PART_BYTES ||
        otherPartsTotal + bytes.byteLength > upload.declared_size_bytes
      ) {
        return mediaErrorResponse(
          413,
          'payload_too_large',
          'Upload part exceeds size limit.',
        );
      }

      const sha256 = await computeSha256Hex(bytes);
      if (expectedPartSha !== null && expectedPartSha !== sha256) {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'Part SHA-256 mismatch.',
        );
      }
      upload.parts.set(partNo, {
        size_bytes: bytes.byteLength,
        sha256,
        bytes,
      });
      return HttpResponse.json(
        { part_no: partNo, size_bytes: bytes.byteLength, sha256 },
        { status: 200, headers: mediaJsonHeaders },
      );
    },
  ),

  http.post(
    `${sessionsUrl}/:id/assets/uploads/:uploadId/complete`,
    async ({ params, request }) => {
      const denied = requireMockAuth();
      if (denied) return denied;
      const record = findRecord(String(params.id));
      if (!record)
        return mediaErrorResponse(
          404,
          'session_not_found',
          'Session not found.',
        );
      if (isDeletionStatus(record.session.status)) {
        return mediaErrorResponse(
          409,
          'session_deleting',
          'Session is in deletion; media uploads are disabled.',
        );
      }
      const upload = record.media.uploads.get(String(params.uploadId));
      if (upload?.status !== 'open') {
        return mediaErrorResponse(
          404,
          'upload_not_found',
          'Upload session not found.',
        );
      }

      const rawBody = await request.text();
      let body: Record<string, unknown> = {};
      if (rawBody.trim() !== '') {
        const contentType = (
          request.headers.get('content-type') ?? ''
        ).toLowerCase();
        if (contentType.split(';')[0]?.trim() !== 'application/json') {
          return mediaErrorResponse(
            400,
            'invalid_request',
            'Content-Type must be application/json.',
          );
        }
        let parsed: unknown;
        try {
          parsed = JSON.parse(rawBody);
        } catch {
          return mediaErrorResponse(
            400,
            'invalid_request',
            'Malformed JSON body.',
          );
        }
        if (!isPlainRecord(parsed)) {
          return mediaErrorResponse(
            400,
            'invalid_request',
            'Body must be a JSON object.',
          );
        }
        body = parsed;
      }

      // Step 6: validate optional parts & sha256 body field types/formats before
      // part completeness checks (contract precedence).
      let validatedParts: { part_no: number; sha256?: string }[] | null = null;
      if (body.parts !== undefined && body.parts !== null) {
        if (!Array.isArray(body.parts)) {
          return mediaErrorResponse(
            400,
            'invalid_request',
            'parts must be an array or null.',
          );
        }
        validatedParts = [];
        for (const item of body.parts) {
          if (
            !isPlainRecord(item) ||
            typeof item.part_no !== 'number' ||
            !Number.isInteger(item.part_no) ||
            item.part_no < 1
          ) {
            return mediaErrorResponse(
              400,
              'invalid_request',
              'Each part entry must have a positive integer part_no.',
            );
          }
          if (
            item.sha256 !== undefined &&
            item.sha256 !== null &&
            (typeof item.sha256 !== 'string' ||
              !SHA256_HEX_REGEX.test(item.sha256))
          ) {
            return mediaErrorResponse(
              400,
              'invalid_request',
              'Invalid part sha256 format.',
            );
          }
          validatedParts.push({
            part_no: item.part_no,
            ...(typeof item.sha256 === 'string' ? { sha256: item.sha256 } : {}),
          });
        }
      }

      let bodySha: string | null = null;
      if (body.sha256 !== undefined && body.sha256 !== null) {
        if (
          typeof body.sha256 !== 'string' ||
          !SHA256_HEX_REGEX.test(body.sha256)
        ) {
          return mediaErrorResponse(
            400,
            'invalid_request',
            'Invalid sha256 format.',
          );
        }
        bodySha = body.sha256;
      }

      const partCount = upload.parts.size;
      if (partCount < 1) {
        return mediaErrorResponse(
          409,
          'upload_incomplete',
          'No upload parts received.',
        );
      }
      let totalSize = 0;
      const orderedParts: {
        part_no: number;
        size_bytes: number;
        sha256: string;
        bytes: Uint8Array;
      }[] = [];
      for (let index = 1; index <= partCount; index += 1) {
        const part = upload.parts.get(index);
        if (!part) {
          return mediaErrorResponse(
            409,
            'upload_incomplete',
            `Missing upload part ${index}.`,
          );
        }
        totalSize += part.size_bytes;
        orderedParts.push({ part_no: index, ...part });
      }
      if (totalSize !== upload.declared_size_bytes) {
        return mediaErrorResponse(
          409,
          'upload_incomplete',
          'Uploaded size does not match declared size.',
        );
      }
      if (validatedParts !== null) {
        if (validatedParts.length !== orderedParts.length) {
          return mediaErrorResponse(
            409,
            'upload_incomplete',
            'Part list length mismatch.',
          );
        }
        for (let index = 0; index < orderedParts.length; index += 1) {
          const supplied = validatedParts[index];
          const stored = orderedParts[index];
          if (
            supplied?.part_no !== stored?.part_no ||
            (supplied?.sha256 !== undefined &&
              supplied.sha256 !== stored?.sha256)
          ) {
            return mediaErrorResponse(
              409,
              'upload_incomplete',
              'Part verification failed.',
            );
          }
        }
      }

      const assembled = new Uint8Array(totalSize);
      let offset = 0;
      for (const part of orderedParts) {
        assembled.set(part.bytes, offset);
        offset += part.size_bytes;
      }
      const wholeSha = await computeSha256Hex(assembled);
      if (
        (upload.expected_sha256 !== null &&
          upload.expected_sha256 !== wholeSha) ||
        (bodySha !== null && bodySha !== wholeSha)
      ) {
        return mediaErrorResponse(
          409,
          'upload_incomplete',
          'File SHA-256 mismatch.',
        );
      }

      const abortSyncFailure = (
        status: number,
        code: string,
        message: string,
      ) => {
        upload.status = 'aborted';
        record.media.assets = record.media.assets.filter(
          (item) => item.id !== upload.asset_id,
        );
        return mediaErrorResponse(status, code, message);
      };

      if (
        record.media.completeFailure === 'unsupported_media_type' ||
        looksLikeSvgPayload(assembled)
      ) {
        return abortSyncFailure(
          415,
          'unsupported_media_type',
          'SVG or disallowed media content is not supported.',
        );
      }
      if (record.media.completeFailure === 'media_validation_failed') {
        return abortSyncFailure(
          422,
          'media_validation_failed',
          'Media file failed validation (corrupt file, >40 MP image, or >5 min MP4).',
        );
      }

      upload.status = 'completed';
      record.media.blobs.set(upload.asset_id, assembled);
      const assetIndex = record.media.assets.findIndex(
        (item) => item.id === upload.asset_id,
      );
      const existing =
        assetIndex >= 0 ? record.media.assets[assetIndex] : undefined;
      if (!existing) {
        return mediaErrorResponse(404, 'asset_not_found', 'Asset not found.');
      }
      const now = nextTimestamp(existing.updated_at);
      if (record.media.completeMode === 'processing') {
        const processingAsset: MediaAsset = {
          ...existing,
          status: 'processing',
          updated_at: now,
        };
        record.media.assets[assetIndex] = processingAsset;
        return HttpResponse.json(cloneMediaAsset(processingAsset), {
          status: 202,
          headers: mediaJsonHeaders,
        });
      }

      const isAnimatedGif =
        existing.kind === 'image' &&
        existing.mime_type === 'image/gif' &&
        isAnimatedGifBytes(assembled);
      const canonicalMime =
        existing.kind === 'video'
          ? 'video/mp4'
          : isAnimatedGif
            ? 'image/gif'
            : 'image/webp';
      const readyAsset: MediaAsset = {
        ...existing,
        status: 'ready',
        mime_type: canonicalMime,
        sha256: wholeSha,
        width: existing.kind === 'video' ? 1280 : 1200,
        height: existing.kind === 'video' ? 720 : 800,
        duration_ms: existing.kind === 'video' ? 45_000 : null,
        variants: buildMockVariants(
          record.session.id,
          existing.id,
          existing.kind,
          canonicalMime,
          existing.size_bytes,
        ),
        updated_at: now,
      };
      record.media.assets[assetIndex] = readyAsset;
      return HttpResponse.json(cloneMediaAsset(readyAsset), {
        status: 201,
        headers: mediaJsonHeaders,
      });
    },
  ),

  http.delete(`${sessionsUrl}/:id/assets/uploads/:uploadId`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record)
      return mediaErrorResponse(404, 'session_not_found', 'Session not found.');
    if (isDeletionStatus(record.session.status)) {
      return mediaErrorResponse(
        409,
        'session_deleting',
        'Session is in deletion; upload cannot be modified.',
      );
    }
    const upload = record.media.uploads.get(String(params.uploadId));
    if (upload?.status !== 'open') {
      return mediaErrorResponse(
        404,
        'upload_not_found',
        'Upload session not found.',
      );
    }
    upload.status = 'aborted';
    upload.parts.clear();
    record.media.assets = record.media.assets.filter(
      (item) => item.id !== upload.asset_id,
    );
    return new HttpResponse(null, { status: 204, headers: mediaJsonHeaders });
  }),

  http.get(
    `${sessionsUrl}/:id/assets/:assetId/content`,
    ({ params, request }) => {
      const denied = requireMockAuth();
      if (denied) return denied;
      const record = findRecord(String(params.id));
      if (!record)
        return mediaErrorResponse(
          404,
          'session_not_found',
          'Session not found.',
        );
      const url = new URL(request.url);
      const variantParam = url.searchParams.get('variant');
      if (variantParam !== null && !isMediaAssetVariantName(variantParam)) {
        return mediaErrorResponse(400, 'invalid_request', 'Invalid variant.');
      }
      const asset = record.media.assets.find(
        (item) =>
          item.id === String(params.assetId) && item.status !== 'deleted',
      );
      if (!asset) {
        return mediaErrorResponse(404, 'asset_not_found', 'Asset not found.');
      }
      const resolvedVariant =
        variantParam ?? (asset.kind === 'video' ? 'source' : 'web');
      const inapplicable =
        (asset.kind === 'image' && resolvedVariant === 'poster') ||
        (asset.kind === 'video' && resolvedVariant === 'web');
      if (inapplicable) {
        return mediaErrorResponse(
          404,
          'asset_not_found',
          'Variant not applicable to asset kind.',
        );
      }
      if (asset.status !== 'ready') {
        return mediaErrorResponse(
          409,
          'asset_not_ready',
          'Asset is not ready yet.',
        );
      }
      const variant = asset.variants.find(
        (item) => item.name === resolvedVariant,
      );
      const mimeType =
        variant?.mime_type ??
        (asset.kind === 'video' && resolvedVariant === 'source'
          ? 'video/mp4'
          : 'image/png');
      const fullBytes =
        asset.kind === 'video' && resolvedVariant === 'source'
          ? (record.media.blobs.get(asset.id) ?? MOCK_MP4_BYTES)
          : mockQrPngBytes();
      const baseHeaders = {
        'Accept-Ranges': 'bytes',
        'Cache-Control': 'private, no-store',
        'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "default-src 'none'; sandbox",
        'Content-Disposition': `inline; filename="${safeMockFilename(asset.original_filename)}"`,
        'Content-Type': mimeType,
      };

      const rangeHeader = request.headers.get('range');
      if (rangeHeader !== null) {
        const range = parseSingleByteRange(rangeHeader, fullBytes.byteLength);
        if (!range) {
          return mediaErrorResponse(
            416,
            'range_not_satisfiable',
            'Requested byte range cannot be satisfied.',
            { 'Content-Range': `bytes */${fullBytes.byteLength}` },
          );
        }
        const slice = fullBytes.slice(range.start, range.end + 1);
        return new HttpResponse(slice, {
          status: 206,
          headers: {
            ...baseHeaders,
            'Content-Length': String(slice.byteLength),
            'Content-Range': `bytes ${range.start}-${range.end}/${fullBytes.byteLength}`,
          },
        });
      }

      return new HttpResponse(fullBytes.slice(), {
        status: 200,
        headers: {
          ...baseHeaders,
          'Content-Length': String(fullBytes.byteLength),
        },
      });
    },
  ),

  http.get(`${sessionsUrl}/:id/assets/:assetId`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record)
      return mediaErrorResponse(404, 'session_not_found', 'Session not found.');
    const asset = record.media.assets.find(
      (item) => item.id === String(params.assetId) && item.status !== 'deleted',
    );
    if (!asset) {
      return mediaErrorResponse(404, 'asset_not_found', 'Asset not found.');
    }
    return HttpResponse.json(cloneMediaAsset(asset), {
      headers: mediaJsonHeaders,
    });
  }),

  http.patch(
    `${sessionsUrl}/:id/assets/:assetId`,
    async ({ params, request }) => {
      const denied = requireMockAuth();
      if (denied) return denied;
      const record = findRecord(String(params.id));
      if (!record)
        return mediaErrorResponse(
          404,
          'session_not_found',
          'Session not found.',
        );
      if (isDeletionStatus(record.session.status)) {
        return mediaErrorResponse(
          409,
          'session_deleting',
          'Session is in deletion; asset metadata cannot be edited.',
        );
      }
      const assetIndex = record.media.assets.findIndex(
        (item) =>
          item.id === String(params.assetId) && item.status !== 'deleted',
      );
      const existing =
        assetIndex >= 0 ? record.media.assets[assetIndex] : undefined;
      if (!existing) {
        return mediaErrorResponse(404, 'asset_not_found', 'Asset not found.');
      }
      const contentType = (
        request.headers.get('content-type') ?? ''
      ).toLowerCase();
      if (contentType.split(';')[0]?.trim() !== 'application/json') {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'Content-Type must be application/json.',
        );
      }
      let body: unknown;
      try {
        body = JSON.parse(await request.text());
      } catch {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'Malformed JSON body.',
        );
      }
      if (!isPlainRecord(body)) {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'Body must be a JSON object.',
        );
      }
      const hasDisplayName = Object.hasOwn(body, 'display_name');
      const hasAltText = Object.hasOwn(body, 'alt_text');
      const hasTags = Object.hasOwn(body, 'tags');
      if (!hasDisplayName && !hasAltText && !hasTags) {
        return mediaErrorResponse(
          400,
          'invalid_request',
          'At least one mutable field (display_name, alt_text, tags) is required.',
        );
      }

      let nextDisplayName = existing.display_name;
      if (hasDisplayName) {
        if (
          typeof body.display_name !== 'string' ||
          hasAsciiControlChars(body.display_name)
        ) {
          return mediaErrorResponse(
            400,
            'invalid_request',
            'Invalid display_name.',
          );
        }
        const trimmed = body.display_name.trim();
        if (
          trimmed === '' ||
          codePointLength(trimmed) > MEDIA_DISPLAY_NAME_MAX
        ) {
          return mediaErrorResponse(
            400,
            'invalid_request',
            `display_name must be 1-${MEDIA_DISPLAY_NAME_MAX} characters.`,
          );
        }
        nextDisplayName = trimmed;
      }

      let nextAltText = existing.alt_text;
      if (hasAltText) {
        if (body.alt_text === null) {
          nextAltText = null;
        } else if (typeof body.alt_text === 'string') {
          if (hasAsciiControlChars(body.alt_text)) {
            return mediaErrorResponse(
              400,
              'invalid_request',
              'Invalid alt_text.',
            );
          }
          const trimmed = body.alt_text.trim();
          if (codePointLength(trimmed) > MEDIA_ALT_TEXT_MAX) {
            return mediaErrorResponse(
              400,
              'invalid_request',
              `alt_text must be at most ${MEDIA_ALT_TEXT_MAX} characters.`,
            );
          }
          nextAltText = trimmed === '' ? null : trimmed;
        } else {
          return mediaErrorResponse(
            400,
            'invalid_request',
            'alt_text must be string or null.',
          );
        }
      }

      let nextTags = existing.tags;
      if (hasTags) {
        if (!Array.isArray(body.tags) || body.tags.length > MEDIA_MAX_TAGS) {
          return mediaErrorResponse(
            400,
            'invalid_request',
            `tags must be an array of at most ${MEDIA_MAX_TAGS} strings.`,
          );
        }
        const deduped: string[] = [];
        const seen = new Set<string>();
        for (const rawTag of body.tags) {
          if (typeof rawTag !== 'string' || hasAsciiControlChars(rawTag)) {
            return mediaErrorResponse(
              400,
              'invalid_request',
              'Invalid tag entry.',
            );
          }
          const normalized = rawTag.trim().replace(/\s+/g, ' ');
          if (
            normalized === '' ||
            codePointLength(normalized) > MEDIA_TAG_MAX_LENGTH
          ) {
            return mediaErrorResponse(
              400,
              'invalid_request',
              `Each tag must be 1-${MEDIA_TAG_MAX_LENGTH} characters.`,
            );
          }
          const lower = normalized.toLowerCase();
          if (!seen.has(lower)) {
            seen.add(lower);
            deduped.push(normalized);
          }
        }
        nextTags = deduped;
      }

      const updated: MediaAsset = {
        ...existing,
        display_name: nextDisplayName,
        alt_text: nextAltText,
        tags: nextTags,
        updated_at: nextTimestamp(existing.updated_at),
      };
      record.media.assets[assetIndex] = updated;
      return HttpResponse.json(cloneMediaAsset(updated), {
        headers: mediaJsonHeaders,
      });
    },
  ),

  http.delete(`${sessionsUrl}/:id/assets/:assetId`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record)
      return mediaErrorResponse(404, 'session_not_found', 'Session not found.');
    if (isDeletionStatus(record.session.status)) {
      return mediaErrorResponse(
        409,
        'session_deleting',
        'Session is in deletion; assets cannot be deleted.',
      );
    }
    const assetId = String(params.assetId);
    const exists = record.media.assets.some(
      (item) => item.id === assetId && item.status !== 'deleted',
    );
    if (!exists) {
      return mediaErrorResponse(404, 'asset_not_found', 'Asset not found.');
    }
    record.media.assets = record.media.assets.filter(
      (item) => item.id !== assetId,
    );
    for (const upload of record.media.uploads.values()) {
      if (upload.asset_id === assetId && upload.status === 'open') {
        upload.status = 'aborted';
        upload.parts.clear();
      }
    }
    const stillUsedByPublished = record.media.publishedAssetIds.has(assetId);
    return HttpResponse.json(
      {
        deleted: true,
        asset_id: assetId,
        still_used_by_published: stillUsedByPublished,
      },
      { status: 200, headers: mediaJsonHeaders },
    );
  }),
];
