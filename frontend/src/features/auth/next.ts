import type { AuthRole } from './auth-api';

export const DEFAULT_NEXT_PATH = '/';
export const DEFAULT_ADMIN_NEXT_PATH = '/admin';

const FAKE_ORIGIN = 'https://atoms.local';
const MAX_DECODE_ROUNDS = 5;

function hasControlChars(value: string): boolean {
  for (const char of value) {
    const code = char.codePointAt(0);
    if (code === undefined) continue;
    if (code <= 0x1f || (code >= 0x7f && code <= 0x9f)) return true;
  }
  return false;
}

function hasDotSegment(path: string): boolean {
  const pathOnly = path.split(/[?#]/, 1)[0] ?? '';
  return pathOnly.split('/').some((segment) => {
    return segment === '.' || segment === '..';
  });
}

function isSafeRawNext(value: string): boolean {
  if (value === '') return false;
  if (value !== value.trim()) return false;
  if (!value.startsWith('/')) return false;
  if (value.startsWith('//')) return false;
  if (value.includes('\\')) return false;
  if (hasControlChars(value)) return false;
  if (value.includes('://')) return false;
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(value)) return false;
  return true;
}

function decodeFully(value: string): string | null {
  let current = value;
  for (let round = 0; round < MAX_DECODE_ROUNDS; round += 1) {
    let decoded: string;
    try {
      decoded = decodeURIComponent(current);
    } catch {
      return null;
    }
    if (decoded === current) return current;
    current = decoded;
  }
  // Still changing after repeated decoding: treat as an encoded/ambiguous
  // variant rather than risk a browser/proxy decoding mismatch.
  try {
    return decodeURIComponent(current) === current ? current : null;
  } catch {
    return null;
  }
}

function isSafeDecodedPath(value: string): boolean {
  if (!value.startsWith('/')) return false;
  if (value.startsWith('//')) return false;
  if (value.includes('\\')) return false;
  if (hasControlChars(value)) return false;
  if (value.includes('://')) return false;
  if (hasDotSegment(value)) return false;
  return true;
}

function normalizePathname(pathname: string): string {
  return pathname.replace(/\/+$/, '').toLowerCase();
}

function isAuthEntryPath(pathname: string): boolean {
  const normalized = normalizePathname(pathname);
  return (
    normalized === '/login' ||
    normalized === '/admin/login' ||
    normalized === '/register' ||
    normalized === '/request-invite'
  );
}

export function isAdminPath(pathname: string): boolean {
  const normalized = normalizePathname(pathnamePart(pathname));
  return normalized === '/admin' || normalized.startsWith('/admin/');
}

function pathnamePart(value: string): string {
  return value.split(/[?#]/, 1)[0] ?? '';
}

function parseSafeNextWithDecoded(
  raw: string | null | undefined,
): { raw: string; decoded: string } | null {
  if (typeof raw !== 'string') return null;
  if (!isSafeRawNext(raw)) return null;
  const decoded = decodeFully(raw);
  if (decoded === null) return null;
  if (!isSafeDecodedPath(decoded)) return null;
  if (hasDotSegment(raw)) return null;

  let parsed: URL;
  try {
    parsed = new URL(raw, FAKE_ORIGIN);
  } catch {
    return null;
  }
  if (parsed.origin !== FAKE_ORIGIN) return null;
  if (parsed.protocol !== 'https:') return null;
  if (parsed.host !== 'atoms.local') return null;
  if (parsed.username !== '' || parsed.password !== '') {
    return null;
  }
  if (!parsed.pathname.startsWith('/') || parsed.pathname.startsWith('//')) {
    return null;
  }
  if (hasDotSegment(parsed.pathname)) return null;
  if (
    isAuthEntryPath(parsed.pathname) ||
    isAuthEntryPath(pathnamePart(decoded))
  ) {
    return null;
  }
  if (parsed.pathname + parsed.search + parsed.hash !== raw) {
    return null;
  }
  return { raw, decoded };
}

/**
 * Open-redirect-safe `next` sanitization. Only a same-origin relative path
 * starting with a single `/` is honored; everything else falls back to `/`.
 */
export function sanitizeNext(raw: string | null | undefined): string {
  return parseSafeNextWithDecoded(raw)?.raw ?? DEFAULT_NEXT_PATH;
}

/**
 * Role-aware `next` sanitization per Phase 1 RBAC contract:
 * - `admin`: honors any safe non-login `next`, else defaults to `/admin`.
 * - `user`: honors any safe non-login, non-`/admin*` `next`, else downgrades
 *   safely to `/`.
 */
export function sanitizeNextForRole(
  raw: string | null | undefined,
  role: AuthRole,
): string {
  const safe = parseSafeNextWithDecoded(raw);
  if (safe === null) {
    return role === 'admin' ? DEFAULT_ADMIN_NEXT_PATH : DEFAULT_NEXT_PATH;
  }
  if (
    role !== 'admin' &&
    (isAdminPath(safe.raw) || isAdminPath(safe.decoded))
  ) {
    return DEFAULT_NEXT_PATH;
  }
  return safe.raw;
}

/**
 * Build the login URL for an unauthenticated visit to a protected route,
 * preserving the current path and search in the encoded `next` parameter.
 */
export function loginPathFor(pathname: string, search = ''): string {
  const current = `${pathname}${search}`;
  const next = current === '' ? '/' : current;
  return `/login?next=${encodeURIComponent(next)}`;
}

export function nextParamFromSearch(search: string): string {
  const params = new URLSearchParams(search);
  return sanitizeNext(params.get('next'));
}

export function nextParamForRoleFromSearch(
  search: string,
  role: AuthRole,
): string {
  const params = new URLSearchParams(search);
  return sanitizeNextForRole(params.get('next'), role);
}
