import type { SessionRouteConfig } from './admin-types';
import type { TurnMeta } from './chat-state';
import {
  normalizeRouteName,
  ROUTE_NAME_PATTERN,
  ROUTE_UUID_PATTERN,
} from './route-config';
import {
  isDeletionStatus,
  type Message,
  messageTurnId,
  type Session,
} from './types';

export interface ParsedPublishedSiteUrl {
  origin: string | null;
  path: string;
  slug: string;
  canonicalUrl: string;
}

export interface CanonicalPublishedUrlInput {
  publishedUrl: string | null | undefined;
  sessionId?: string | null;
  routeConfig?: SessionRouteConfig | null;
  customRouteName?: string | null;
  publishedCustomUrl?: string | null;
  pageOrigin?: string | null;
}

export interface ResolvedPublishedUrl {
  /** Canonical display, link, and copy URL (prioritizes /p/<route-name>/ when configured). */
  canonicalUrl: string;
  /** Safe normalized same-origin path `/p/<slug>/` for iframe embedding. */
  previewPath: string;
  /** Whether a custom short slug was preferred over the default UUID route. */
  isCustomRoute: boolean;
  /** The resolved route slug (custom alias or session UUID). */
  routeName: string;
}

export interface UnpublishedChangesInput {
  session: Session | null;
  messages: readonly Message[];
  turnMeta?: Readonly<Record<string, TurnMeta>>;
  completedTurnAfterPublish?: boolean;
}

const PREVIEW_QUERY_PARAM = '_preview';
const SAFE_HTTP_ORIGIN_PATTERN = /^https?:\/\/[^/\s]+$/i;

function isValidPublishedSlug(rawSlug: string): boolean {
  const normalized = normalizeRouteName(rawSlug);
  if (normalized === '') return false;
  return (
    ROUTE_NAME_PATTERN.test(normalized) || ROUTE_UUID_PATTERN.test(normalized)
  );
}

function isValidCustomSlug(rawSlug: string): boolean {
  const normalized = normalizeRouteName(rawSlug);
  if (normalized === '') return false;
  return (
    ROUTE_NAME_PATTERN.test(normalized) && !ROUTE_UUID_PATTERN.test(normalized)
  );
}

function normalizePageOrigin(origin: string | null | undefined): string | null {
  if (typeof origin !== 'string') return null;
  const trimmed = origin.trim().replace(/\/+$/, '');
  if (!SAFE_HTTP_ORIGIN_PATTERN.test(trimmed)) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return null;
    }
    return parsed.origin;
  } catch {
    return null;
  }
}

function parsePublishedPath(
  pathname: string,
): { path: string; slug: string } | null {
  // Strictly accept only `/p/<single-segment>` or `/p/<single-segment>/`.
  // Rejects traversal (`..`), nested paths, encoded slashes, and non-`/p/` paths.
  const match = /^\/p\/([^/?#]+)\/?$/.exec(pathname);
  if (!match) return null;
  const rawSegment = match[1];
  if (!rawSegment) return null;
  const normalized = normalizeRouteName(rawSegment);
  if (!isValidPublishedSlug(normalized)) return null;
  return {
    path: `/p/${normalized}/`,
    slug: normalized,
  };
}

/**
 * Parses and validates a published site URL (either relative `/p/<slug>/` or
 * absolute `http(s)://<origin>/p/<slug>/`). Rejects `javascript:`, `data:`,
 * protocol-relative `//`, traversal, and non-`/p/` paths.
 */
export function parsePublishedSiteUrl(
  rawUrl: string | null | undefined,
  pageOrigin?: string | null,
): ParsedPublishedSiteUrl | null {
  if (typeof rawUrl !== 'string') return null;
  const trimmed = rawUrl.trim();
  if (trimmed === '' || trimmed.startsWith('//')) return null;

  const safeOrigin = normalizePageOrigin(pageOrigin);

  if (trimmed.startsWith('/')) {
    if (
      trimmed.includes('?') ||
      trimmed.includes('#') ||
      trimmed.includes('\\')
    ) {
      return null;
    }
    const parsedPath = parsePublishedPath(trimmed);
    if (!parsedPath) return null;
    return {
      origin: null,
      path: parsedPath.path,
      slug: parsedPath.slug,
      canonicalUrl: safeOrigin
        ? `${safeOrigin}${parsedPath.path}`
        : parsedPath.path,
    };
  }

  let url: URL;
  try {
    url = new URL(trimmed);
  } catch {
    return null;
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
  if (url.username !== '' || url.password !== '') return null;
  const parsedPath = parsePublishedPath(url.pathname);
  if (!parsedPath) return null;
  return {
    origin: url.origin,
    path: parsedPath.path,
    slug: parsedPath.slug,
    canonicalUrl: `${url.origin}${parsedPath.path}`,
  };
}

function buildCanonicalFromSlug(
  slug: string,
  origin: string | null,
  pageOrigin: string | null,
): ResolvedPublishedUrl {
  const path = `/p/${slug}/`;
  const effectiveOrigin = origin ?? pageOrigin;
  return {
    canonicalUrl: effectiveOrigin ? `${effectiveOrigin}${path}` : path,
    previewPath: path,
    isCustomRoute: true,
    routeName: slug,
  };
}

/**
 * Resolves the canonical published URL for a session, prioritizing a configured
 * custom short slug (`/p/<route-name>/`) over the default UUID route
 * (`/p/<session_id>/`). Returns `null` when the session is not published or its
 * published URL is unsafe/invalid.
 */
export function resolveCanonicalPublishedUrl(
  input: CanonicalPublishedUrlInput,
): ResolvedPublishedUrl | null {
  const safePageOrigin = normalizePageOrigin(input.pageOrigin);
  const base = parsePublishedSiteUrl(input.publishedUrl, safePageOrigin);
  if (!base) return null;

  const baseOrigin = base.origin;

  if (typeof input.publishedCustomUrl === 'string') {
    const parsedCustom = parsePublishedSiteUrl(
      input.publishedCustomUrl,
      baseOrigin ?? safePageOrigin,
    );
    if (parsedCustom && isValidCustomSlug(parsedCustom.slug)) {
      return {
        canonicalUrl: parsedCustom.canonicalUrl,
        previewPath: parsedCustom.path,
        isCustomRoute: true,
        routeName: parsedCustom.slug,
      };
    }
  }

  if (typeof input.customRouteName === 'string') {
    const normalized = normalizeRouteName(input.customRouteName);
    if (isValidCustomSlug(normalized)) {
      return buildCanonicalFromSlug(normalized, baseOrigin, safePageOrigin);
    }
  }

  if (input.routeConfig) {
    const customRoute = input.routeConfig.routes.find(
      (route) => !route.is_default && isValidCustomSlug(route.name),
    );
    if (customRoute) {
      const parsedRouteUrl = parsePublishedSiteUrl(
        customRoute.url,
        baseOrigin ?? safePageOrigin,
      );
      if (parsedRouteUrl && isValidCustomSlug(parsedRouteUrl.slug)) {
        return {
          canonicalUrl: parsedRouteUrl.canonicalUrl,
          previewPath: parsedRouteUrl.path,
          isCustomRoute: true,
          routeName: parsedRouteUrl.slug,
        };
      }
      return buildCanonicalFromSlug(
        normalizeRouteName(customRoute.name),
        baseOrigin,
        safePageOrigin,
      );
    }

    const firstRouteName = input.routeConfig.route_names.find((name) =>
      isValidCustomSlug(name),
    );
    if (firstRouteName) {
      return buildCanonicalFromSlug(
        normalizeRouteName(firstRouteName),
        baseOrigin,
        safePageOrigin,
      );
    }
  }

  return {
    canonicalUrl: base.canonicalUrl,
    previewPath: base.path,
    isCustomRoute: isValidCustomSlug(base.slug),
    routeName: base.slug,
  };
}

/**
 * Builds a strictly same-origin iframe `src` for live site preview with a
 * cache-busting `?_preview=<nonce>` query parameter.
 *
 * Accepts either a safe relative `/p/<slug>/` path or an absolute `http(s)` URL
 * whose origin matches `pageOrigin` and whose pathname is `/p/<slug>/`.
 * Rejects `javascript:`, `data:`, cross-origin URLs, traversal, and non-`/p/`
 * paths by returning `null`.
 */
export function buildSafePreviewIframeSrc(
  target: string | null | undefined,
  reloadNonce: number,
  pageOrigin?: string | null,
): string | null {
  if (typeof target !== 'string') return null;
  const trimmed = target.trim();
  if (trimmed === '' || trimmed.startsWith('//')) return null;

  const effectiveOrigin = normalizePageOrigin(
    pageOrigin ??
      (typeof globalThis.location !== 'undefined'
        ? globalThis.location.origin
        : null),
  );
  const safeNonce =
    Number.isFinite(reloadNonce) && reloadNonce >= 1
      ? Math.floor(reloadNonce)
      : 1;

  if (trimmed.startsWith('/')) {
    const parsed = parsePublishedSiteUrl(trimmed);
    if (!parsed) return null;
    return `${parsed.path}?${PREVIEW_QUERY_PARAM}=${safeNonce}`;
  }

  const parsed = parsePublishedSiteUrl(trimmed);
  if (!parsed?.origin || !effectiveOrigin) return null;
  if (parsed.origin !== effectiveOrigin) return null;
  return `${parsed.path}?${PREVIEW_QUERY_PARAM}=${safeNonce}`;
}

function parseTimestampMs(value: string | null | undefined): number | null {
  if (typeof value !== 'string' || value.trim() === '') return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * Determines whether a published session has newer completed assistant edits
 * since `session.published_at`.
 */
export function hasUnpublishedSiteChanges({
  session,
  messages,
  turnMeta,
  completedTurnAfterPublish = false,
}: UnpublishedChangesInput): boolean {
  if (!session) return false;
  if (isDeletionStatus(session.status)) return false;
  if (parsePublishedSiteUrl(session.published_url) === null) return false;
  const publishedAtMs = parseTimestampMs(session.published_at);
  if (publishedAtMs === null) return false;

  if (completedTurnAfterPublish) return true;

  for (const message of messages) {
    if (message.role !== 'assistant') continue;
    const turnId = messageTurnId(message);
    if (turnId && turnMeta) {
      const meta = turnMeta[turnId];
      if (meta?.kind === 'planning') continue;
      if (meta?.status === 'cancelled' || meta?.status === 'error') continue;
    }
    const createdAtMs = parseTimestampMs(message.created_at);
    if (createdAtMs !== null && createdAtMs > publishedAtMs) {
      return true;
    }
  }

  return false;
}
