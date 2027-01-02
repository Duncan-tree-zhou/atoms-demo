import {
  buildApiUrl,
  DEFAULT_API_BASE,
  normalizeApiBase,
} from '@/shared/helpers/api-url';

export {
  buildSafePreviewIframeSrc,
  type CanonicalPublishedUrlInput,
  hasUnpublishedSiteChanges,
  type ParsedPublishedSiteUrl,
  parsePublishedSiteUrl,
  type ResolvedPublishedUrl,
  resolveCanonicalPublishedUrl,
  type UnpublishedChangesInput,
} from './published-url';
export { buildApiUrl, DEFAULT_API_BASE, normalizeApiBase };

export interface PageLocation {
  protocol: string;
  host: string;
}

export function buildWsUrl(
  apiBase: string,
  sessionId: string,
  pageLocation: PageLocation,
): string {
  const base = normalizeApiBase(apiBase);
  const suffix = `/sessions/${encodeURIComponent(sessionId)}/ws`;

  if (/^https?:\/\//i.test(base)) {
    const url = new URL(`${base}${suffix}`);
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
    return url.toString();
  }

  if (/^wss?:\/\//i.test(base)) {
    return `${base}${suffix}`;
  }

  const prefix = base === '' ? '' : base.startsWith('/') ? base : `/${base}`;
  const wsProtocol = pageLocation.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${wsProtocol}//${pageLocation.host}${prefix}${suffix}`;
}
