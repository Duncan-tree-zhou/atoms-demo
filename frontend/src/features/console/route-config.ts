import type {
  SessionRoute,
  SessionRouteConfig,
} from '@/features/console/admin-types';

export const MAX_CUSTOM_ROUTE_NAMES = 1;
export const ROUTE_NAME_PATTERN = /^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$/;
export const ROUTE_UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export const ROUTE_NAME_REQUIRED_MESSAGE =
  'Enter a route name or remove this row.';
export const ROUTE_NAME_PATTERN_MESSAGE =
  'Use 1-64 lowercase letters, digits, or hyphens, starting and ending with a letter or digit.';
export const ROUTE_NAME_UUID_MESSAGE =
  'Route names cannot use UUID format; UUID paths are reserved for default routes.';
export const ROUTE_NAME_DUPLICATE_MESSAGE =
  'Duplicate route name. Each route name must be unique.';
export function maxRouteNamesMessage(max = MAX_CUSTOM_ROUTE_NAMES): string {
  return `Maximum of ${max} custom route name${max === 1 ? '' : 's'} reached.`;
}
export const MAX_CUSTOM_ROUTE_NAMES_MESSAGE = maxRouteNamesMessage();
export const LEGACY_ROUTE_NAMES_NOTICE = `Only ${MAX_CUSTOM_ROUTE_NAMES} custom route name${MAX_CUSTOM_ROUTE_NAMES === 1 ? '' : 's'} ${MAX_CUSTOM_ROUTE_NAMES === 1 ? 'is' : 'are'} supported. Showing the first saved route name; save to keep only this name, or remove it to clear custom routes.`;
export const ROUTE_CONFLICT_MESSAGE = 'Route name is already in use.';
export const ROUTE_SAVED_MESSAGE = 'Route names saved.';
export const ROUTE_DELETING_MESSAGE =
  'This session is in deletion. Route names cannot be changed until cleanup finishes or is finalized.';
export const ROUTE_SESSION_UNAVAILABLE_MESSAGE =
  'This session is no longer available.';
export const ROUTE_SAVE_GENERIC_MESSAGE =
  'Something went wrong while saving. Please try again.';
export const ROUTE_INVALID_REQUEST_FALLBACK_MESSAGE =
  'The route name was rejected as invalid. Check the route name and try again.';
export const ROUTE_SAVE_NETWORK_MESSAGE =
  'Could not reach the Aether server. Check your connection and try again. Your edits are still here.';
export const ROUTE_NOT_FOUND_TITLE = 'Session not found';
export const ROUTE_NOT_FOUND_DESCRIPTION =
  'This session does not exist or may have been permanently deleted.';

export interface RouteNameRow {
  id: string;
  value: string;
}

export interface RouteRowValidation {
  id: string;
  normalized: string;
  errors: string[];
}

export interface RouteValidationResult {
  rows: RouteRowValidation[];
  rowErrors: Record<string, string>;
  normalizedNames: string[];
  hasErrors: boolean;
  duplicate: boolean;
  uuid: boolean;
  pattern: boolean;
  required: boolean;
  tooMany: boolean;
  summary: string | null;
}

/**
 * Contract normalization: trim leading/trailing whitespace and ASCII-lowercase.
 */
export function asciiLowercase(value: string): string {
  return value.replace(/[A-Z]/g, (character) =>
    String.fromCharCode(character.charCodeAt(0) + 32),
  );
}

export function normalizeRouteName(raw: string): string {
  return asciiLowercase(raw.trim());
}

export function validateRouteRows(
  rows: RouteNameRow[],
  max = MAX_CUSTOM_ROUTE_NAMES,
): RouteValidationResult {
  const normalizedNames = rows.map((row) => normalizeRouteName(row.value));
  const counts = new Map<string, number>();
  for (const name of normalizedNames) {
    if (name === '') continue;
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  let duplicate = false;
  let uuid = false;
  let pattern = false;
  let required = false;
  const validatedRows: RouteRowValidation[] = [];
  const rowErrors: Record<string, string> = {};
  for (const [index, row] of rows.entries()) {
    const normalized = normalizedNames[index] ?? '';
    const errors: string[] = [];
    if (normalized === '') {
      errors.push(ROUTE_NAME_REQUIRED_MESSAGE);
      required = true;
    } else if (ROUTE_UUID_PATTERN.test(normalized)) {
      errors.push(ROUTE_NAME_UUID_MESSAGE);
      uuid = true;
    } else if (!ROUTE_NAME_PATTERN.test(normalized)) {
      errors.push(ROUTE_NAME_PATTERN_MESSAGE);
      pattern = true;
    }
    if (normalized !== '' && (counts.get(normalized) ?? 0) > 1) {
      errors.push(ROUTE_NAME_DUPLICATE_MESSAGE);
      duplicate = true;
    }
    if (errors.length > 0) {
      rowErrors[row.id] = errors.join(' ');
    }
    validatedRows.push({ id: row.id, normalized, errors });
  }
  const tooMany = rows.length > max;
  let summary: string | null = null;
  if (tooMany) {
    summary = maxRouteNamesMessage(max);
  } else if (duplicate) {
    summary = ROUTE_NAME_DUPLICATE_MESSAGE;
  } else if (uuid) {
    summary = ROUTE_NAME_UUID_MESSAGE;
  } else if (pattern) {
    summary = ROUTE_NAME_PATTERN_MESSAGE;
  } else if (required) {
    summary = ROUTE_NAME_REQUIRED_MESSAGE;
  }
  return {
    rows: validatedRows,
    rowErrors,
    normalizedNames,
    hasErrors: tooMany || duplicate || uuid || pattern || required,
    duplicate,
    uuid,
    pattern,
    required,
    tooMany,
    summary,
  };
}

export interface LimitedRouteNames {
  names: string[];
  truncated: boolean;
  droppedCount: number;
}

/**
 * Trim a saved route_names list to the current limit (first entries win) while
 * normalizing names with the same trim/ASCII-lowercase contract rules.
 */
export function limitRouteNames(
  names: readonly string[],
  max = MAX_CUSTOM_ROUTE_NAMES,
): LimitedRouteNames {
  const normalized = names.map((name) => normalizeRouteName(name));
  return {
    names: normalized.slice(0, max),
    truncated: normalized.length > max,
    droppedCount: Math.max(0, normalized.length - max),
  };
}

export interface LimitedRouteConfig {
  config: SessionRouteConfig;
  legacyTruncated: boolean;
  droppedRouteNames: number;
}

/**
 * Deterministic client-side handling for legacy configs saved before the
 * one-custom-route-name limit: keep only the first alias (and its saved route
 * entry) so the editor can never render or PUT more than the maximum.
 */
export function limitRouteConfig(
  config: SessionRouteConfig,
  max = MAX_CUSTOM_ROUTE_NAMES,
): LimitedRouteConfig {
  const limited = limitRouteNames(config.route_names, max);
  const allowedNames = new Set(limited.names);
  const customRoutes: SessionRoute[] = [];
  let savedCustomRouteCount = 0;
  const defaultRoutes: SessionRoute[] = [];
  for (const route of config.routes) {
    if (route.is_default) {
      defaultRoutes.push(route);
      continue;
    }
    savedCustomRouteCount += 1;
    if (
      customRoutes.length < max &&
      allowedNames.has(normalizeRouteName(route.name))
    ) {
      customRoutes.push(route);
    }
  }
  const legacyTruncated =
    limited.truncated || savedCustomRouteCount > customRoutes.length;
  return {
    config: {
      ...config,
      route_names: limited.names,
      routes: [...customRoutes, ...defaultRoutes],
    },
    legacyTruncated,
    droppedRouteNames: limited.droppedCount,
  };
}

export function routeListsEqual(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false;
  return a.every((value, index) => value === b[index]);
}

export function isRouteConfigDirty(
  rows: RouteNameRow[],
  baseline: string[],
): boolean {
  return !routeListsEqual(
    rows.map((row) => normalizeRouteName(row.value)),
    baseline.map((name) => normalizeRouteName(name)),
  );
}

export function cleanBaselineNames(names: string[]): string[] {
  return names.map((name) => normalizeRouteName(name));
}

export function routePathFor(name: string): string {
  const normalized = normalizeRouteName(name);
  return normalized === '' ? '/p/' : `/p/${normalized}/`;
}

export interface RoutePreview {
  path: string;
  absoluteUrl: string | null;
}

export function buildRoutePreview(
  name: string,
  defaultUrl: string,
  savedRoutes: SessionRoute[],
): RoutePreview {
  const normalized = normalizeRouteName(name);
  const path = normalized === '' ? '/p/' : `/p/${normalized}/`;
  if (normalized === '') return { path, absoluteUrl: null };
  const saved = savedRoutes.find(
    (route) => !route.is_default && route.name === normalized,
  );
  if (saved) {
    return { path, absoluteUrl: saved.url };
  }
  try {
    const origin = new URL(defaultUrl);
    if (origin.protocol === 'http:' || origin.protocol === 'https:') {
      return { path, absoluteUrl: `${origin.origin}${path}` };
    }
  } catch {
    // Fall through to the relative path preview.
  }
  return { path, absoluteUrl: null };
}

export function orderedRouteNames(rows: RouteNameRow[]): string[] {
  return rows.map((row) => normalizeRouteName(row.value));
}
