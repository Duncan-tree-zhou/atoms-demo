export interface PageLocation {
  protocol: string;
  host: string;
}

export const DEFAULT_API_BASE = '/api';

export function normalizeApiBase(raw: string | undefined): string {
  const trimmed = (raw ?? '').trim();
  if (trimmed === '') return DEFAULT_API_BASE;
  if (trimmed === '/') return '';
  return trimmed.replace(/\/+$/, '');
}

export function buildApiUrl(apiBase: string, path: string): string {
  const base = normalizeApiBase(apiBase);
  const normalizedPath = path.startsWith('/') ? path : `/${path}`;
  return `${base}${normalizedPath}`;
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
