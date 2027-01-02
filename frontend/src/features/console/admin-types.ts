import type { AuthRole } from '@/features/auth/auth-api';
import { isSession } from './frames';
import type { Session } from './types';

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
  session_title?: string;
  owner_id?: string;
  owner_username?: string;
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

export type AdminMediaBackend = 'local_fs' | 'aliyun_oss';

export interface AdminOverviewUsers {
  total: number;
  active: number;
  admins: number;
  active_admins: number;
}

export interface AdminOverviewSessions {
  total: number;
  published: number;
  deleting: number;
  global_limit: number;
}

export interface AdminOverviewRuntime {
  generating_turns: number;
  queued_turns: number;
  max_concurrent_turns: number;
  publish_busy: boolean;
  publishing_session_id: string | null;
}

export interface AdminOverviewUsage {
  total_tokens: number;
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  request_count: number;
  session_token_limit: number;
}

export interface AdminOverviewStorage {
  host_disk_free_pct: number | null;
  host_disk_free_bytes: number | null;
  host_disk_total_bytes: number | null;
  host_disk_min_free_pct: number;
  media_backend: AdminMediaBackend;
  media_blob_count: number;
  media_physical_bytes: number;
  media_logical_bytes: number;
  media_asset_count: number;
}

export interface AdminOverviewResponse {
  users: AdminOverviewUsers;
  sessions: AdminOverviewSessions;
  runtime: AdminOverviewRuntime;
  usage: AdminOverviewUsage;
  storage: AdminOverviewStorage;
}

export interface AdminSessionSummary extends Session {
  owner_id: string;
  owner_username: string;
  owner_is_active: boolean;
  route_names: string[];
  total_tokens: number;
  media_count: number;
  media_bytes: number;
  submission_count: number;
}

export interface AdminSessionsResponse {
  sessions: AdminSessionSummary[];
  total: number;
}

export type AdminSessionsSort =
  'updated_at_desc' | 'created_at_desc' | 'tokens_desc' | 'media_bytes_desc';

export interface AdminUserSummary {
  id: string;
  username: string;
  role: AuthRole;
  is_active: boolean;
  max_retained_sessions: number;
  session_count: number;
  total_tokens: number;
  lifetime_tokens_used: number;
  max_total_tokens: number | null;
  invited_by_code_prefix: string | null;
  last_login_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface AdminUsersResponse {
  users: AdminUserSummary[];
  total: number;
}

export interface AdminUserCreateBody {
  username: string;
  password: string;
  role?: AuthRole;
  max_retained_sessions?: number;
  max_total_tokens?: number | null;
  is_active?: boolean;
}

export interface AdminUserPatchBody {
  is_active?: boolean;
  role?: AuthRole;
  max_retained_sessions?: number;
  max_total_tokens?: number | null;
}

export interface AdminResetPasswordBody {
  new_password: string;
}

export interface AdminUserResponse {
  user: AdminUserSummary;
}

export interface AdminUserOfflineEnforcement {
  sites_taken_offline: number;
  failed_session_ids: string[];
}

export interface AdminUserPatchResponse {
  user: AdminUserSummary;
  offline_enforcement: AdminUserOfflineEnforcement;
}

export type AdminInviteStatus = 'active' | 'exhausted' | 'expired' | 'revoked';

export interface AdminInviteSummary {
  id: string;
  code_prefix: string;
  note: string;
  status: AdminInviteStatus;
  max_uses: number;
  used_count: number;
  default_max_retained_sessions: number;
  default_max_total_tokens: number | null;
  expires_at: string | null;
  revoked_at: string | null;
  created_by_username: string | null;
  created_at: string;
}

export interface AdminInvitesResponse {
  invites: AdminInviteSummary[];
  total: number;
}

export interface AdminInviteCreateBody {
  note?: string;
  max_uses?: number;
  expires_in_hours?: number | null;
  default_max_retained_sessions?: number;
  default_max_total_tokens?: number | null;
}

export interface AdminInviteCreateResponse {
  invite: AdminInviteSummary;
  code: string;
  invite_path: string;
}

export interface AdminInviteRevokeResponse {
  invite: AdminInviteSummary;
}

export type AdminInviteRequestStatus = 'pending' | 'approved' | 'rejected';

export type AdminInviteRequestStatusFilter = 'all' | AdminInviteRequestStatus;

export type AdminInviteEmailDeliveryStatus =
  'not_sent' | 'sending' | 'sent' | 'failed';

export interface AdminInviteRequestIssuedInvite {
  id: string;
  code_prefix: string;
  status: AdminInviteStatus;
  used_count: number;
  max_uses: number;
  default_max_retained_sessions: number;
  default_max_total_tokens: number | null;
  expires_at: string | null;
  revoked_at: string | null;
}

export interface AdminInviteRequestSummary {
  id: string;
  applicant_name: string;
  email: string;
  reason: string;
  status: AdminInviteRequestStatus;
  admin_note: string | null;
  issued_invite_id: string | null;
  issued_invite: AdminInviteRequestIssuedInvite | null;
  email_delivery_status: AdminInviteEmailDeliveryStatus;
  email_sent_at: string | null;
  email_error: string | null;
  reviewed_by_username: string | null;
  reviewed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface AdminInviteRequestsResponse {
  requests: AdminInviteRequestSummary[];
  total: number;
  pending_count: number;
  smtp_configured: boolean;
}

export interface AdminInviteRequestApproveBody {
  max_retained_sessions?: number;
  max_total_tokens?: number | null;
  expires_in_days?: number | null;
  admin_note?: string | null;
  send_email?: boolean;
}

export interface AdminInviteRequestResendBody {
  expires_in_days?: number | null;
}

export interface AdminInviteRequestRejectBody {
  admin_note?: string | null;
}

export interface AdminInviteRequestActionResponse {
  request: AdminInviteRequestSummary;
  invite: AdminInviteSummary;
  code: string;
  invite_url: string;
  email_sent: boolean;
  email_error: string | null;
}

export interface AdminInviteRequestRejectResponse {
  request: AdminInviteRequestSummary;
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
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 1;
}

function isNonNegativeSafeInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function isNullablePositiveSafeInteger(value: unknown): value is number | null {
  return value === null || isPositiveInteger(value);
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}

function isInviteStatus(value: unknown): value is AdminInviteStatus {
  return (
    value === 'active' ||
    value === 'exhausted' ||
    value === 'expired' ||
    value === 'revoked'
  );
}

function isInviteRequestStatus(
  value: unknown,
): value is AdminInviteRequestStatus {
  return value === 'pending' || value === 'approved' || value === 'rejected';
}

function isInviteEmailDeliveryStatus(
  value: unknown,
): value is AdminInviteEmailDeliveryStatus {
  return (
    value === 'not_sent' ||
    value === 'sending' ||
    value === 'sent' ||
    value === 'failed'
  );
}

function isFiniteNonNegativeNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0;
}

function isNullableTimestamp(value: unknown): value is string | null {
  return value === null || (typeof value === 'string' && value.trim() !== '');
}

function isAuthRole(value: unknown): value is AuthRole {
  return value === 'user' || value === 'admin';
}

function isMediaBackend(value: unknown): value is AdminMediaBackend {
  return value === 'local_fs' || value === 'aliyun_oss';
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
    value.session_title !== undefined &&
    typeof value.session_title !== 'string'
  ) {
    return null;
  }
  if (value.owner_id !== undefined && !isNonEmptyString(value.owner_id)) {
    return null;
  }
  if (
    value.owner_username !== undefined &&
    !isNonEmptyString(value.owner_username)
  ) {
    return null;
  }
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
    ...(value.session_title !== undefined
      ? { session_title: value.session_title }
      : {}),
    ...(value.owner_id !== undefined ? { owner_id: value.owner_id } : {}),
    ...(value.owner_username !== undefined
      ? { owner_username: value.owner_username }
      : {}),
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

export function parseAdminOverviewResponse(
  payload: unknown,
): AdminOverviewResponse | null {
  if (!isRecord(payload)) return null;
  const { users, sessions, runtime, usage, storage } = payload;
  if (
    !isRecord(users) ||
    !isRecord(sessions) ||
    !isRecord(runtime) ||
    !isRecord(usage) ||
    !isRecord(storage)
  ) {
    return null;
  }
  if (
    !isNonNegativeInteger(users.total) ||
    !isNonNegativeInteger(users.active) ||
    !isNonNegativeInteger(users.admins) ||
    !isNonNegativeInteger(users.active_admins)
  ) {
    return null;
  }
  if (
    !isNonNegativeInteger(sessions.total) ||
    !isNonNegativeInteger(sessions.published) ||
    !isNonNegativeInteger(sessions.deleting) ||
    !isPositiveInteger(sessions.global_limit)
  ) {
    return null;
  }
  if (
    !isNonNegativeInteger(runtime.generating_turns) ||
    !isNonNegativeInteger(runtime.queued_turns) ||
    !isPositiveInteger(runtime.max_concurrent_turns) ||
    typeof runtime.publish_busy !== 'boolean' ||
    (runtime.publishing_session_id !== null &&
      !isNonEmptyString(runtime.publishing_session_id))
  ) {
    return null;
  }
  if (
    !isNonNegativeInteger(usage.total_tokens) ||
    !isNonNegativeInteger(usage.input_tokens) ||
    !isNonNegativeInteger(usage.output_tokens) ||
    !isNonNegativeInteger(usage.cached_input_tokens) ||
    !isNonNegativeInteger(usage.request_count) ||
    !isPositiveInteger(usage.session_token_limit)
  ) {
    return null;
  }
  if (
    (storage.host_disk_free_pct !== null &&
      !isFiniteNonNegativeNumber(storage.host_disk_free_pct)) ||
    (storage.host_disk_free_bytes !== null &&
      !isNonNegativeInteger(storage.host_disk_free_bytes)) ||
    (storage.host_disk_total_bytes !== null &&
      !isNonNegativeInteger(storage.host_disk_total_bytes)) ||
    !isFiniteNonNegativeNumber(storage.host_disk_min_free_pct) ||
    !isMediaBackend(storage.media_backend) ||
    !isNonNegativeInteger(storage.media_blob_count) ||
    !isNonNegativeInteger(storage.media_physical_bytes) ||
    !isNonNegativeInteger(storage.media_logical_bytes) ||
    !isNonNegativeInteger(storage.media_asset_count)
  ) {
    return null;
  }
  return {
    users: {
      total: users.total,
      active: users.active,
      admins: users.admins,
      active_admins: users.active_admins,
    },
    sessions: {
      total: sessions.total,
      published: sessions.published,
      deleting: sessions.deleting,
      global_limit: sessions.global_limit,
    },
    runtime: {
      generating_turns: runtime.generating_turns,
      queued_turns: runtime.queued_turns,
      max_concurrent_turns: runtime.max_concurrent_turns,
      publish_busy: runtime.publish_busy,
      publishing_session_id: runtime.publishing_session_id,
    },
    usage: {
      total_tokens: usage.total_tokens,
      input_tokens: usage.input_tokens,
      output_tokens: usage.output_tokens,
      cached_input_tokens: usage.cached_input_tokens,
      request_count: usage.request_count,
      session_token_limit: usage.session_token_limit,
    },
    storage: {
      host_disk_free_pct: storage.host_disk_free_pct,
      host_disk_free_bytes: storage.host_disk_free_bytes,
      host_disk_total_bytes: storage.host_disk_total_bytes,
      host_disk_min_free_pct: storage.host_disk_min_free_pct,
      media_backend: storage.media_backend,
      media_blob_count: storage.media_blob_count,
      media_physical_bytes: storage.media_physical_bytes,
      media_logical_bytes: storage.media_logical_bytes,
      media_asset_count: storage.media_asset_count,
    },
  };
}

export function parseAdminSessionSummary(
  payload: unknown,
): AdminSessionSummary | null {
  if (!isSession(payload) || !isRecord(payload)) return null;
  if (
    !isNonEmptyString(payload.owner_id) ||
    !isNonEmptyString(payload.owner_username) ||
    typeof payload.owner_is_active !== 'boolean' ||
    !Array.isArray(payload.route_names) ||
    !payload.route_names.every((item) => typeof item === 'string') ||
    !isNonNegativeInteger(payload.total_tokens) ||
    !isNonNegativeInteger(payload.media_count) ||
    !isNonNegativeInteger(payload.media_bytes) ||
    !isNonNegativeInteger(payload.submission_count)
  ) {
    return null;
  }
  return {
    ...payload,
    owner_id: payload.owner_id,
    owner_username: payload.owner_username,
    owner_is_active: payload.owner_is_active,
    route_names: [...payload.route_names],
    total_tokens: payload.total_tokens,
    media_count: payload.media_count,
    media_bytes: payload.media_bytes,
    submission_count: payload.submission_count,
  };
}

export function parseAdminSessionsResponse(
  payload: unknown,
): AdminSessionsResponse | null {
  if (!isRecord(payload)) return null;
  if (
    !Array.isArray(payload.sessions) ||
    !isNonNegativeInteger(payload.total)
  ) {
    return null;
  }
  const sessions: AdminSessionSummary[] = [];
  for (const item of payload.sessions) {
    const parsed = parseAdminSessionSummary(item);
    if (!parsed) return null;
    sessions.push(parsed);
  }
  return { sessions, total: payload.total };
}

export function parseAdminUserSummary(
  payload: unknown,
): AdminUserSummary | null {
  if (!isRecord(payload)) return null;
  if (
    !isNonEmptyString(payload.id) ||
    !isNonEmptyString(payload.username) ||
    !isAuthRole(payload.role) ||
    typeof payload.is_active !== 'boolean' ||
    !isPositiveInteger(payload.max_retained_sessions) ||
    !isNonNegativeInteger(payload.session_count) ||
    !isNonNegativeInteger(payload.total_tokens) ||
    !isNullableTimestamp(payload.last_login_at) ||
    !isNonEmptyString(payload.created_at) ||
    !isNonEmptyString(payload.updated_at)
  ) {
    return null;
  }
  const lifetimeTokensUsed =
    payload.lifetime_tokens_used === undefined
      ? payload.total_tokens
      : payload.lifetime_tokens_used;
  if (!isNonNegativeSafeInteger(lifetimeTokensUsed)) return null;

  const maxTotalTokens =
    payload.max_total_tokens === undefined ? null : payload.max_total_tokens;
  if (!isNullablePositiveSafeInteger(maxTotalTokens)) return null;

  const invitedByCodePrefix =
    payload.invited_by_code_prefix === undefined
      ? null
      : payload.invited_by_code_prefix;
  if (!isNullableString(invitedByCodePrefix)) return null;

  return {
    id: payload.id,
    username: payload.username,
    role: payload.role,
    is_active: payload.is_active,
    max_retained_sessions: payload.max_retained_sessions,
    session_count: payload.session_count,
    total_tokens: payload.total_tokens,
    lifetime_tokens_used: lifetimeTokensUsed,
    max_total_tokens: maxTotalTokens,
    invited_by_code_prefix: invitedByCodePrefix,
    last_login_at: payload.last_login_at,
    created_at: payload.created_at,
    updated_at: payload.updated_at,
  };
}

export function parseAdminUsersResponse(
  payload: unknown,
): AdminUsersResponse | null {
  if (!isRecord(payload)) return null;
  if (!Array.isArray(payload.users) || !isNonNegativeInteger(payload.total)) {
    return null;
  }
  const users: AdminUserSummary[] = [];
  for (const item of payload.users) {
    const parsed = parseAdminUserSummary(item);
    if (!parsed) return null;
    users.push(parsed);
  }
  return { users, total: payload.total };
}

export function parseAdminUserResponse(
  payload: unknown,
): AdminUserResponse | null {
  if (!isRecord(payload)) return null;
  const user = parseAdminUserSummary(payload.user);
  if (!user) return null;
  return { user };
}

export function parseAdminUserPatchResponse(
  payload: unknown,
): AdminUserPatchResponse | null {
  if (!isRecord(payload)) return null;
  const user = parseAdminUserSummary(payload.user);
  if (!user) return null;
  const enforcement = payload.offline_enforcement;
  if (
    !isRecord(enforcement) ||
    !isNonNegativeInteger(enforcement.sites_taken_offline) ||
    !Array.isArray(enforcement.failed_session_ids) ||
    !enforcement.failed_session_ids.every(isNonEmptyString)
  ) {
    return null;
  }
  return {
    user,
    offline_enforcement: {
      sites_taken_offline: enforcement.sites_taken_offline,
      failed_session_ids: [...enforcement.failed_session_ids],
    },
  };
}

export function parseAdminInviteSummary(
  payload: unknown,
): AdminInviteSummary | null {
  if (!isRecord(payload)) return null;
  if (
    !isNonEmptyString(payload.id) ||
    !isNonEmptyString(payload.code_prefix) ||
    typeof payload.note !== 'string' ||
    !isInviteStatus(payload.status) ||
    !isPositiveInteger(payload.max_uses) ||
    !isNonNegativeSafeInteger(payload.used_count) ||
    !isPositiveInteger(payload.default_max_retained_sessions) ||
    !isNullablePositiveSafeInteger(payload.default_max_total_tokens) ||
    !isNullableTimestamp(payload.expires_at) ||
    !isNullableTimestamp(payload.revoked_at) ||
    (payload.created_by_username !== null &&
      !isNonEmptyString(payload.created_by_username)) ||
    !isNonEmptyString(payload.created_at)
  ) {
    return null;
  }
  return {
    id: payload.id,
    code_prefix: payload.code_prefix,
    note: payload.note,
    status: payload.status,
    max_uses: payload.max_uses,
    used_count: payload.used_count,
    default_max_retained_sessions: payload.default_max_retained_sessions,
    default_max_total_tokens: payload.default_max_total_tokens,
    expires_at: payload.expires_at,
    revoked_at: payload.revoked_at,
    created_by_username: payload.created_by_username,
    created_at: payload.created_at,
  };
}

export function parseAdminInvitesResponse(
  payload: unknown,
): AdminInvitesResponse | null {
  if (!isRecord(payload)) return null;
  if (!Array.isArray(payload.invites) || !isNonNegativeInteger(payload.total)) {
    return null;
  }
  const invites: AdminInviteSummary[] = [];
  for (const item of payload.invites) {
    const parsed = parseAdminInviteSummary(item);
    if (!parsed) return null;
    invites.push(parsed);
  }
  return { invites, total: payload.total };
}

export function parseAdminInviteCreateResponse(
  payload: unknown,
): AdminInviteCreateResponse | null {
  if (!isRecord(payload)) return null;
  const invite = parseAdminInviteSummary(payload.invite);
  if (
    !invite ||
    !isNonEmptyString(payload.code) ||
    !isNonEmptyString(payload.invite_path)
  ) {
    return null;
  }
  return {
    invite,
    code: payload.code,
    invite_path: payload.invite_path,
  };
}

export function parseAdminInviteRevokeResponse(
  payload: unknown,
): AdminInviteRevokeResponse | null {
  if (!isRecord(payload)) return null;
  const invite = parseAdminInviteSummary(payload.invite);
  if (!invite) return null;
  return { invite };
}

export function parseAdminInviteRequestIssuedInvite(
  payload: unknown,
): AdminInviteRequestIssuedInvite | null {
  if (!isRecord(payload)) return null;
  if (
    !isNonEmptyString(payload.id) ||
    !isNonEmptyString(payload.code_prefix) ||
    !isInviteStatus(payload.status) ||
    !isNonNegativeSafeInteger(payload.used_count) ||
    !isPositiveInteger(payload.max_uses) ||
    !isPositiveInteger(payload.default_max_retained_sessions) ||
    !isNullablePositiveSafeInteger(payload.default_max_total_tokens) ||
    !isNullableTimestamp(payload.expires_at) ||
    !isNullableTimestamp(payload.revoked_at)
  ) {
    return null;
  }
  return {
    id: payload.id,
    code_prefix: payload.code_prefix,
    status: payload.status,
    used_count: payload.used_count,
    max_uses: payload.max_uses,
    default_max_retained_sessions: payload.default_max_retained_sessions,
    default_max_total_tokens: payload.default_max_total_tokens,
    expires_at: payload.expires_at,
    revoked_at: payload.revoked_at,
  };
}

export function parseAdminInviteRequestSummary(
  payload: unknown,
): AdminInviteRequestSummary | null {
  if (!isRecord(payload)) return null;
  if (
    !isNonEmptyString(payload.id) ||
    !isNonEmptyString(payload.applicant_name) ||
    !isNonEmptyString(payload.email) ||
    !isNonEmptyString(payload.reason) ||
    !isInviteRequestStatus(payload.status) ||
    !isNullableString(payload.admin_note) ||
    (payload.issued_invite_id !== null &&
      !isNonEmptyString(payload.issued_invite_id)) ||
    !isInviteEmailDeliveryStatus(payload.email_delivery_status) ||
    !isNullableTimestamp(payload.email_sent_at) ||
    !isNullableString(payload.email_error) ||
    (payload.reviewed_by_username !== null &&
      !isNonEmptyString(payload.reviewed_by_username)) ||
    !isNullableTimestamp(payload.reviewed_at) ||
    !isNonEmptyString(payload.created_at) ||
    !isNonEmptyString(payload.updated_at)
  ) {
    return null;
  }

  let issuedInvite: AdminInviteRequestIssuedInvite | null = null;
  if (payload.issued_invite !== null) {
    const parsedIssued = parseAdminInviteRequestIssuedInvite(
      payload.issued_invite,
    );
    if (!parsedIssued) return null;
    issuedInvite = parsedIssued;
  }

  return {
    id: payload.id,
    applicant_name: payload.applicant_name,
    email: payload.email,
    reason: payload.reason,
    status: payload.status,
    admin_note: payload.admin_note,
    issued_invite_id: payload.issued_invite_id,
    issued_invite: issuedInvite,
    email_delivery_status: payload.email_delivery_status,
    email_sent_at: payload.email_sent_at,
    email_error: payload.email_error,
    reviewed_by_username: payload.reviewed_by_username,
    reviewed_at: payload.reviewed_at,
    created_at: payload.created_at,
    updated_at: payload.updated_at,
  };
}

export function parseAdminInviteRequestsResponse(
  payload: unknown,
): AdminInviteRequestsResponse | null {
  if (!isRecord(payload)) return null;
  if (
    !Array.isArray(payload.requests) ||
    !isNonNegativeInteger(payload.total) ||
    !isNonNegativeInteger(payload.pending_count) ||
    typeof payload.smtp_configured !== 'boolean'
  ) {
    return null;
  }
  const requests: AdminInviteRequestSummary[] = [];
  for (const item of payload.requests) {
    const parsed = parseAdminInviteRequestSummary(item);
    if (!parsed) return null;
    requests.push(parsed);
  }
  return {
    requests,
    total: payload.total,
    pending_count: payload.pending_count,
    smtp_configured: payload.smtp_configured,
  };
}

export function parseAdminInviteRequestActionResponse(
  payload: unknown,
): AdminInviteRequestActionResponse | null {
  if (!isRecord(payload)) return null;
  const request = parseAdminInviteRequestSummary(payload.request);
  const invite = parseAdminInviteSummary(payload.invite);
  if (
    !request ||
    !invite ||
    !isNonEmptyString(payload.code) ||
    !isNonEmptyString(payload.invite_url) ||
    typeof payload.email_sent !== 'boolean' ||
    !isNullableString(payload.email_error)
  ) {
    return null;
  }
  return {
    request,
    invite,
    code: payload.code,
    invite_url: payload.invite_url,
    email_sent: payload.email_sent,
    email_error: payload.email_error,
  };
}

export function parseAdminInviteRequestRejectResponse(
  payload: unknown,
): AdminInviteRequestRejectResponse | null {
  if (!isRecord(payload)) return null;
  const request = parseAdminInviteRequestSummary(payload.request);
  if (!request) return null;
  return { request };
}
