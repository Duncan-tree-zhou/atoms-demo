export const DEFAULT_NEXT_PATH = '/';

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

function isLoginPath(pathname: string): boolean {
  return pathname.replace(/\/+$/, '').toLowerCase() === '/login';
}

function pathnamePart(value: string): string {
  return value.split(/[?#]/, 1)[0] ?? '';
}

/**
 * Open-redirect-safe `next` sanitization. Only a same-origin relative path
 * starting with a single `/` is honored; everything else falls back to `/`.
 */
export function sanitizeNext(raw: string | null | undefined): string {
  if (typeof raw !== 'string') return DEFAULT_NEXT_PATH;
  if (!isSafeRawNext(raw)) return DEFAULT_NEXT_PATH;
  const decoded = decodeFully(raw);
  if (decoded === null) return DEFAULT_NEXT_PATH;
  if (!isSafeDecodedPath(decoded)) return DEFAULT_NEXT_PATH;
  if (hasDotSegment(raw)) return DEFAULT_NEXT_PATH;

  let parsed: URL;
  try {
    parsed = new URL(raw, FAKE_ORIGIN);
  } catch {
    return DEFAULT_NEXT_PATH;
  }
  if (parsed.origin !== FAKE_ORIGIN) return DEFAULT_NEXT_PATH;
  if (parsed.protocol !== 'https:') return DEFAULT_NEXT_PATH;
  if (parsed.host !== 'atoms.local') return DEFAULT_NEXT_PATH;
  if (parsed.username !== '' || parsed.password !== '') {
    return DEFAULT_NEXT_PATH;
  }
  if (!parsed.pathname.startsWith('/') || parsed.pathname.startsWith('//')) {
    return DEFAULT_NEXT_PATH;
  }
  if (hasDotSegment(parsed.pathname)) return DEFAULT_NEXT_PATH;
  if (isLoginPath(parsed.pathname) || isLoginPath(pathnamePart(decoded))) {
    return DEFAULT_NEXT_PATH;
  }
  if (parsed.pathname + parsed.search + parsed.hash !== raw) {
    return DEFAULT_NEXT_PATH;
  }
  return raw;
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
