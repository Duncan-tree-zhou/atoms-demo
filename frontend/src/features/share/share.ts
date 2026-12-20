import { safeHttpUrl } from '@/features/admin/admin-utils';
import { MAX_CUSTOM_ROUTE_NAMES } from '@/features/console/route-config';
import { buildApiUrl } from '@/features/console/urls';

export const SHARE_QR_SIZE = 512;
export const SHARE_QR_FORMATS = ['png', 'svg'] as const;
/** Keep download blob URLs alive long enough for the browser to start saving. */
export const SHARE_DOWNLOAD_URL_REVOKE_DELAY_MS = 1000;
export const SHARE_ROUTE_SHORT_NAME_LENGTH = 8;

export type ShareQrFormat = (typeof SHARE_QR_FORMATS)[number];

export interface SiteShareUrl {
  name: string;
  url: string;
  is_default: boolean;
}

export interface SiteShareKit {
  session_id: string;
  published: boolean;
  title: string;
  description: string | null;
  image_url: string | null;
  favicon_url: string | null;
  published_at: string | null;
  urls: SiteShareUrl[];
}

export interface ParseShareKitOptions {
  sessionId?: string;
  fallbackTitle?: string | null;
}

export interface ShareQrUrlOptions {
  route?: string | null;
  format?: ShareQrFormat;
  size?: number;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function trimmedNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed === '' ? null : trimmed;
}

function safeAbsoluteHttpUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  return safeHttpUrl(value.trim());
}

function parseIsoTimestamp(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (trimmed === '') return null;
  return Number.isFinite(Date.parse(trimmed)) ? trimmed : null;
}

function parseShareUrl(value: unknown): SiteShareUrl | null {
  if (!isRecord(value)) return null;
  const name = trimmedNonEmptyString(value.name);
  const url = safeAbsoluteHttpUrl(value.url);
  if (name === null || url === null) return null;
  return { name, url, is_default: value.is_default === true };
}

/**
 * Parse and normalize a Site share kit object. The parser is intentionally
 * lenient about malformed optional fields (falling back to safe values instead
 * of crashing) while rejecting non-object payloads and missing session ids so
 * the API client can surface a typed malformed-response error.
 */
export function parseSiteShareKit(
  payload: unknown,
  options: ParseShareKitOptions = {},
): SiteShareKit | null {
  if (!isRecord(payload)) return null;
  const sessionId =
    trimmedNonEmptyString(payload.session_id) ??
    trimmedNonEmptyString(options.sessionId);
  if (sessionId === null) return null;

  const title =
    trimmedNonEmptyString(payload.title) ??
    trimmedNonEmptyString(options.fallbackTitle) ??
    sessionId;
  const published = payload.published === true;

  if (!published) {
    return {
      session_id: sessionId,
      published: false,
      title,
      description: null,
      image_url: null,
      favicon_url: null,
      published_at: null,
      urls: [],
    };
  }

  const customUrls: SiteShareUrl[] = [];
  const defaultUrls: SiteShareUrl[] = [];
  const seenNames = new Set<string>();
  if (Array.isArray(payload.urls)) {
    for (const item of payload.urls) {
      const parsed = parseShareUrl(item);
      if (!parsed || seenNames.has(parsed.name)) continue;
      seenNames.add(parsed.name);
      if (parsed.is_default) {
        defaultUrls.push(parsed);
      } else if (customUrls.length < MAX_CUSTOM_ROUTE_NAMES) {
        // Keep legacy share kits safe after the one-custom-alias limit: reuse
        // the first saved custom alias and ignore any extra legacy entries.
        customUrls.push(parsed);
      }
    }
  }

  return {
    session_id: sessionId,
    published: true,
    title,
    description: trimmedNonEmptyString(payload.description),
    image_url: safeAbsoluteHttpUrl(payload.image_url),
    favicon_url: safeAbsoluteHttpUrl(payload.favicon_url),
    published_at: parseIsoTimestamp(payload.published_at),
    // Contract order: custom aliases in saved order followed by the default
    // route last. Re-partition defensively even if the server order is wrong.
    urls: [...customUrls, ...defaultUrls],
  };
}

export function defaultShareUrl(
  urls: readonly SiteShareUrl[],
): SiteShareUrl | null {
  if (urls.length === 0) return null;
  for (let index = urls.length - 1; index >= 0; index -= 1) {
    const route = urls[index];
    if (route?.is_default) return route;
  }
  return urls[urls.length - 1] ?? null;
}

export function findShareUrlByName(
  urls: readonly SiteShareUrl[],
  name: string | null | undefined,
): SiteShareUrl | null {
  if (typeof name !== 'string') return null;
  const trimmed = name.trim();
  if (trimmed === '') return null;
  return urls.find((route) => route.name === trimmed) ?? null;
}

export function resolveShareSelection(
  urls: readonly SiteShareUrl[],
  preferredName: string | null | undefined,
): SiteShareUrl | null {
  return findShareUrlByName(urls, preferredName) ?? defaultShareUrl(urls);
}

export function buildShareQrUrl(
  apiBase: string,
  sessionId: string,
  options: ShareQrUrlOptions = {},
): string {
  const base = buildApiUrl(
    apiBase,
    `/sessions/${encodeURIComponent(sessionId)}/share/qr`,
  );
  const params = new URLSearchParams();
  const route = typeof options.route === 'string' ? options.route.trim() : '';
  if (route !== '') params.set('route', route);
  params.set('format', options.format ?? 'png');
  params.set('size', String(options.size ?? SHARE_QR_SIZE));
  return `${base}?${params.toString()}`;
}

export function sanitizeShareQrName(name: string, fallback: string): string {
  const source =
    typeof name === 'string' && name.trim() !== ''
      ? name.trim()
      : typeof fallback === 'string'
        ? fallback.trim()
        : '';
  const sanitized = source
    .replace(/[^A-Za-z0-9._-]+/g, '-')
    .replace(/\.{2,}/g, '-')
    .replace(/^[.-]+|[.-]+$/g, '')
    .slice(0, 80);
  return sanitized === '' ? 'site' : sanitized;
}

export function shareQrFilename(
  routeName: string,
  sessionId: string,
  format: ShareQrFormat,
): string {
  return `qr-${sanitizeShareQrName(routeName, sessionId)}.${format}`;
}

export function buildShareText(title: string, url: string): string {
  return `${title}\n${url}`;
}

export function shareQrAltText(route: SiteShareUrl): string {
  const label = route.is_default
    ? `default route ${route.name}`
    : `route ${route.name}`;
  return `QR code for ${label} (${route.url})`;
}

export function shortShareRouteName(
  name: string,
  maxLength: number = SHARE_ROUTE_SHORT_NAME_LENGTH,
): string {
  const trimmed = typeof name === 'string' ? name.trim() : '';
  if (trimmed === '') return '';
  const limit = Math.max(1, maxLength);
  if (trimmed.length <= limit) return trimmed;
  return `${trimmed.slice(0, limit)}…`;
}

/**
 * Concise select label while the option value keeps the real route name
 * (session UUID for the default route, alias name for custom routes).
 */
export function shareRouteOptionLabel(
  route: Pick<SiteShareUrl, 'name' | 'is_default'>,
): string {
  if (route.is_default) {
    const shortName = shortShareRouteName(route.name);
    return shortName === '' ? 'Default route' : `Default route (${shortName})`;
  }
  const name = route.name.trim();
  return name === '' ? 'Custom alias' : `${name} (custom alias)`;
}
