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
