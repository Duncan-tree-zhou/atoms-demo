import { HttpResponse, http } from 'msw';
import type {
  ProviderUsage,
  SessionRoute,
  SessionRouteConfig,
  SessionUsage,
  UsageSessionsResponse,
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
} from '@/features/console/errors';
import {
  buildNotificationsPutBody,
  type NotificationForm,
  validateNotificationForm,
} from '@/features/console/notifications';
import { MAX_CUSTOM_ROUTE_NAMES } from '@/features/console/route-config';
import {
  type JsonValue,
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
import { requireMockAuth } from './auth';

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

export interface MockSessionSeed {
  session: Session;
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
}

interface MockSessionRecord {
  session: Session;
  messages: Message[];
  turns: TurnRecord[];
  data: MockSessionData;
  routeNames: string[];
  usage: SessionUsage;
  share?: MockShareSeed;
  notifications: MockSessionNotifications;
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
let sessionLimit = SESSION_LIMIT_DEFAULT;
let sessionResponseLimit: number | undefined;
let includeSessionLimit = true;
let forceSessionLimitReached = false;

export function configureMockSessions(config: MockSessionsConfig = {}) {
  if (config.limit !== undefined) {
    sessionLimit = config.limit;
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
  sessionLimit = SESSION_LIMIT_DEFAULT;
  sessionResponseLimit = undefined;
  includeSessionLimit = true;
  forceSessionLimitReached = false;
  mockProviders = [...DEFAULT_PROVIDERS];
  mockPublicOrigin = DEFAULT_PUBLIC_ORIGIN;
  mockSessionTokenLimit = MOCK_SESSION_TOKEN_LIMIT;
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

/** Seeds a session record so the default MSW handlers can serve its history. */
export function seedMockSession(seed: MockSessionSeed) {
  store.set(seed.session.id, {
    session: { ...seed.session },
    messages: (seed.messages ?? []).map((message) => ({ ...message })),
    turns: (seed.turns ?? []).map(cloneTurn),
    data: normalizeMockData(seed.data),
    routeNames: [...(seed.routeNames ?? [])],
    usage: normalizeMockUsage(seed.session.id, seed.usage),
    ...(seed.share !== undefined ? { share: { ...seed.share } } : {}),
    notifications: normalizeMockNotifications(seed.notifications),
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
  return store.get(id);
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

export const sessionsUrl = `${env.API_URL}/sessions`;

export const sessionsHandlers = [
  http.get(sessionsUrl, () => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const sessions = [...store.values()]
      .map((record) => ({ ...record.session }))
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
    if (!includeSessionLimit) {
      return HttpResponse.json({ sessions }, { headers: noStoreHeaders });
    }
    return HttpResponse.json(
      {
        sessions,
        limit: sessionResponseLimit ?? sessionLimit,
      },
      { headers: noStoreHeaders },
    );
  }),

  http.get(`${env.API_URL}/usage/sessions`, () => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const sessions = [...store.values()]
      .slice()
      .sort((a, b) => b.session.updated_at.localeCompare(a.session.updated_at))
      .map((record) => ({
        ...record.usage,
        by_provider: record.usage.by_provider.map(cloneProviderUsage),
      }));
    const response: UsageSessionsResponse = {
      providers: [...mockProviders],
      sessions,
      ...(mockSessionTokenLimit !== null
        ? { session_token_limit: mockSessionTokenLimit }
        : {}),
    };
    return HttpResponse.json(response, { headers: noStoreHeaders });
  }),

  http.post(sessionsUrl, async ({ request }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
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

    if (forceSessionLimitReached || store.size >= sessionLimit) {
      return errorResponse(
        409,
        'session_limit_reached',
        sessionLimitReachedMessage(sessionLimit),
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
      session,
      messages: [],
      turns: [],
      data: { collections: [], records: [] },
      routeNames: [],
      usage: normalizeMockUsage(session.id),
      notifications: normalizeMockNotifications(),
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
];
