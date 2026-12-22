export interface ProviderUsage {
  provider: string;
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  total_tokens: number;
  request_count: number;
  last_used_at: string | null;
}

export interface SessionUsage {
  session_id: string;
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  total_tokens: number;
  request_count: number;
  last_used_at: string | null;
  by_provider: ProviderUsage[];
}

export interface UsageSessionsResponse {
  providers: string[];
  sessions: SessionUsage[];
  /** Fixed read-only per-session token cap from GET /api/usage/sessions. */
  session_token_limit?: number;
}

export interface SessionRoute {
  name: string;
  url: string;
  is_default: boolean;
}

export interface SessionRouteConfig {
  session_id: string;
  route_names: string[];
  default_route_name: string;
  default_url: string;
  routes: SessionRoute[];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim() !== '';
}

function isNonNegativeInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0;
}

function isPositiveInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1;
}

function isNullableTimestamp(value: unknown): value is string | null {
  return value === null || (typeof value === 'string' && value.trim() !== '');
}

function parseProviderUsage(value: unknown): ProviderUsage | null {
  if (!isRecord(value)) return null;
  if (!isNonEmptyString(value.provider)) return null;
  if (
    !isNonNegativeInteger(value.input_tokens) ||
    !isNonNegativeInteger(value.output_tokens) ||
    !isNonNegativeInteger(value.cached_input_tokens) ||
    !isNonNegativeInteger(value.total_tokens) ||
    !isNonNegativeInteger(value.request_count)
  ) {
    return null;
  }
  if (!isNullableTimestamp(value.last_used_at)) return null;
  return {
    provider: value.provider,
    input_tokens: value.input_tokens,
    output_tokens: value.output_tokens,
    cached_input_tokens: value.cached_input_tokens,
    total_tokens: value.total_tokens,
    request_count: value.request_count,
    last_used_at: value.last_used_at,
  };
}

function parseSessionUsage(value: unknown): SessionUsage | null {
  if (!isRecord(value)) return null;
  if (!isNonEmptyString(value.session_id)) return null;
  if (
    !isNonNegativeInteger(value.input_tokens) ||
    !isNonNegativeInteger(value.output_tokens) ||
    !isNonNegativeInteger(value.cached_input_tokens) ||
    !isNonNegativeInteger(value.total_tokens) ||
    !isNonNegativeInteger(value.request_count)
  ) {
    return null;
  }
  if (!isNullableTimestamp(value.last_used_at)) return null;
  if (!Array.isArray(value.by_provider)) return null;
  const byProvider: ProviderUsage[] = [];
  for (const item of value.by_provider) {
    const parsed = parseProviderUsage(item);
    if (!parsed) return null;
    byProvider.push(parsed);
  }
  return {
    session_id: value.session_id,
    input_tokens: value.input_tokens,
    output_tokens: value.output_tokens,
    cached_input_tokens: value.cached_input_tokens,
    total_tokens: value.total_tokens,
    request_count: value.request_count,
    last_used_at: value.last_used_at,
    by_provider: byProvider,
  };
}

export function parseUsageSessionsResponse(
  payload: unknown,
): UsageSessionsResponse | null {
  if (!isRecord(payload)) return null;
  if (!Array.isArray(payload.providers)) return null;
  const providers: string[] = [];
  for (const provider of payload.providers) {
    if (!isNonEmptyString(provider)) return null;
    providers.push(provider);
  }
  if (!Array.isArray(payload.sessions)) return null;
  const sessions: SessionUsage[] = [];
  for (const item of payload.sessions) {
    const parsed = parseSessionUsage(item);
    if (!parsed) return null;
    sessions.push(parsed);
  }
  let sessionTokenLimit: number | undefined;
  if (payload.session_token_limit !== undefined) {
    if (!isPositiveInteger(payload.session_token_limit)) return null;
    sessionTokenLimit = payload.session_token_limit;
  }
  return {
    providers,
    sessions,
    ...(sessionTokenLimit !== undefined
      ? { session_token_limit: sessionTokenLimit }
      : {}),
  };
}

function parseSessionRoute(value: unknown): SessionRoute | null {
  if (!isRecord(value)) return null;
  if (
    !isNonEmptyString(value.name) ||
    !isNonEmptyString(value.url) ||
    typeof value.is_default !== 'boolean'
  ) {
    return null;
  }
  return {
    name: value.name,
    url: value.url,
    is_default: value.is_default,
  };
}

export function parseSessionRouteConfig(
  payload: unknown,
): SessionRouteConfig | null {
  if (!isRecord(payload)) return null;
  if (
    !isNonEmptyString(payload.session_id) ||
    !isNonEmptyString(payload.default_route_name) ||
    !isNonEmptyString(payload.default_url)
  ) {
    return null;
  }
  if (!Array.isArray(payload.route_names)) return null;
  const routeNames: string[] = [];
  for (const name of payload.route_names) {
    if (typeof name !== 'string') return null;
    routeNames.push(name);
  }
  if (!Array.isArray(payload.routes)) return null;
  const routes: SessionRoute[] = [];
  for (const item of payload.routes) {
    const parsed = parseSessionRoute(item);
    if (!parsed) return null;
    routes.push(parsed);
  }
  return {
    session_id: payload.session_id,
    route_names: routeNames,
    default_route_name: payload.default_route_name,
    default_url: payload.default_url,
    routes,
  };
}
