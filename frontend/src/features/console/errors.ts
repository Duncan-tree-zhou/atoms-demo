import { SESSION_LIMIT_DEFAULT } from './types';

const UNKNOWN_ERROR_MESSAGE = 'Something went wrong. Please try again.';

export const SESSION_TOKEN_LIMIT_REACHED_CODE = 'session_token_limit_reached';
export const SESSION_TOKEN_LIMIT_REACHED_MESSAGE =
  'This session has reached its 100M token limit. Start a new session to continue.';
export const USER_TOKEN_LIMIT_REACHED_CODE = 'user_token_limit_reached';
export const USER_TOKEN_LIMIT_REACHED_MESSAGE =
  'Your account has reached its token limit. Please contact an administrator to increase your quota.';

export function sessionLimitReachedMessage(limit: number): string {
  return `Session limit reached (${limit}). Delete a session before creating a new one.`;
}

const errorMessages: Record<string, string> = {
  forbidden: 'Admin access required.',
  user_not_found: 'This user account could not be found.',
  invite_not_found: 'Invite code not found.',
  invite_request_not_found: 'Invite request not found.',
  request_already_reviewed: 'This invite request has already been reviewed.',
  request_not_approved: 'Only approved invite requests can be resent.',
  email_send_in_progress:
    'An email delivery is already in progress for this request.',
  invite_already_used:
    'The issued invite code has already been used to register an account.',
  invite_request_queue_full:
    'Invite request queue is temporarily full. Please try again later.',
  user_token_limit_reached: USER_TOKEN_LIMIT_REACHED_MESSAGE,
  invalid_current_password: 'Current password is incorrect.',
  password_unchanged:
    'New password must be different from your current password.',
  username_already_exists: 'A user with this username already exists.',
  cannot_disable_self: 'You cannot disable your own account.',
  cannot_disable_last_admin: 'Cannot disable the last active admin account.',
  cannot_demote_self: 'You cannot demote your own admin account.',
  cannot_demote_last_admin: 'Cannot demote the last active admin account.',
  cannot_reset_own_password:
    'Use Change Password in account settings to update your own password.',
  cannot_revoke_self: 'Use Sign out to end your own session.',
  cannot_delete_self: 'You cannot delete your own account.',
  cannot_delete_last_admin: 'Cannot delete the last active admin account.',
  user_has_sessions:
    'Cannot delete a user who still owns sessions or media assets. Delete their sessions first.',
  user_turn_limit_reached:
    'You already have 2 active turns in progress. Wait for one to finish before starting another.',
  turn_in_progress:
    'A turn is already in progress for this session. Wait for it to finish or cancel it.',
  publish_in_progress:
    'This session is already publishing. Wait for the current publish to finish.',
  publish_busy:
    'Another session is publishing right now. Retry after that publish finishes.',
  session_deleting:
    'This session is in deletion. Chat and publishing are disabled until cleanup finishes or is finalized.',
  delete_in_progress:
    'Staged deletion cleanup is already running for this session. Wait for it to finish or retry shortly.',
  cleanup_required:
    'Cleanup has not completed yet. Start or retry the staged cleanup before deleting the session.',
  cleanup_already_complete:
    'Cleanup is already complete. Use the Final cleanup / Delete session button to remove the session.',
  plan_pending:
    'Approve the plan first before publishing, or revise the plan while awaiting approval.',
  plan_not_pending:
    'This plan is no longer awaiting approval. Refresh the session to see the latest plan.',
  plan_not_found:
    'This plan could not be found. Refresh the session to see the latest plan.',
  asset_not_found: 'This media asset could not be found.',
  upload_not_found:
    'This upload expired or was cancelled. Please upload the file again.',
  asset_quota_exceeded:
    'Session media quota reached (300 MiB or 100 assets). Delete unused assets to free space.',
  asset_not_ready:
    'This media asset is not ready yet. Wait for processing to finish and try again.',
  upload_incomplete:
    'The upload was incomplete or could not be verified. Please try uploading the file again.',
  unsupported_media_type:
    'Unsupported media type. Upload JPEG, PNG, WebP, GIF images or H.264/AAC MP4 videos (SVG is not supported).',
  media_validation_failed:
    'This media file could not be validated. Images must be valid and up to 40 MP; MP4 videos must be valid and up to 5 minutes.',
  insufficient_storage:
    'Server media storage is temporarily full. Please try again later.',
  rate_limited: 'Too many requests. Please wait a moment and try again.',
  range_not_satisfiable: 'The requested media range could not be loaded.',
  share_unavailable: 'The published site or selected route is not available.',
  session_not_found:
    'This session no longer exists. Start a new session to continue.',
  session_limit_reached: sessionLimitReachedMessage(SESSION_LIMIT_DEFAULT),
  invalid_request: 'The request was not valid. Check your input and try again.',
  internal_error:
    'The Aether server hit an unexpected error. Please try again.',
  not_found: 'The requested resource was not found.',
  method_not_allowed: 'That action is not allowed.',
  payload_too_large: 'The request was too large. Shorten it and try again.',
  service_unavailable:
    'The Aether service is temporarily unavailable. Please try again.',
  network_error:
    'Could not reach the Aether server. Check your connection and try again.',
  unknown_error: UNKNOWN_ERROR_MESSAGE,
};

export function messageForErrorCode(
  code: string | null | undefined,
  fallback?: string | null,
): string {
  const serverMessage = fallback?.trim();
  // The backend's token-limit message is authoritative for these codes; keep
  // it verbatim instead of replacing it with local copy.
  if (code === SESSION_TOKEN_LIMIT_REACHED_CODE) {
    return serverMessage ? serverMessage : SESSION_TOKEN_LIMIT_REACHED_MESSAGE;
  }
  if (code === USER_TOKEN_LIMIT_REACHED_CODE) {
    return serverMessage ? serverMessage : USER_TOKEN_LIMIT_REACHED_MESSAGE;
  }
  const known = code ? errorMessages[code] : undefined;
  if (known !== undefined) return known;
  return serverMessage ? serverMessage : UNKNOWN_ERROR_MESSAGE;
}

export class ConsoleApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly serverMessage: string | null;

  constructor(
    code: string,
    message: string,
    status = 0,
    serverMessage: string | null = null,
  ) {
    super(message);
    this.name = 'ConsoleApiError';
    this.code = code;
    this.status = status;
    this.serverMessage = serverMessage;
  }
}

export interface ErrorEnvelope {
  code: string | null;
  message: string | null;
}

export function extractErrorEnvelope(payload: unknown): ErrorEnvelope {
  if (typeof payload !== 'object' || payload === null) {
    return { code: null, message: null };
  }
  const error = (payload as { error?: unknown }).error;
  if (typeof error !== 'object' || error === null) {
    return { code: null, message: null };
  }
  const record = error as { code?: unknown; message?: unknown };
  return {
    code: typeof record.code === 'string' ? record.code : null,
    message: typeof record.message === 'string' ? record.message : null,
  };
}

export function errorFromEnvelope(
  payload: unknown,
  status: number,
): ConsoleApiError {
  const { code, message } = extractErrorEnvelope(payload);
  const resolvedCode = code ?? 'internal_error';
  return new ConsoleApiError(
    resolvedCode,
    messageForErrorCode(code, message),
    status,
    message,
  );
}

export function networkError(): ConsoleApiError {
  return new ConsoleApiError(
    'network_error',
    messageForErrorCode('network_error'),
    0,
  );
}

export function isAbortError(error: unknown): boolean {
  if (error instanceof DOMException && error.name === 'AbortError') return true;
  return (
    typeof error === 'object' &&
    error !== null &&
    'name' in error &&
    (error as { name?: unknown }).name === 'AbortError'
  );
}

export function isSessionNotFoundError(error: unknown): boolean {
  return error instanceof ConsoleApiError && error.code === 'session_not_found';
}

export function isUnauthorizedError(error: unknown): boolean {
  return (
    error instanceof ConsoleApiError &&
    error.code !== 'invalid_current_password' &&
    (error.status === 401 || error.code === 'not_authenticated')
  );
}

export function isForbiddenError(error: unknown): boolean {
  return (
    error instanceof ConsoleApiError &&
    (error.status === 403 || error.code === 'forbidden')
  );
}

export function isSessionLimitReachedError(error: unknown): boolean {
  return (
    error instanceof ConsoleApiError && error.code === 'session_limit_reached'
  );
}

export function isSessionTokenLimitReachedError(error: unknown): boolean {
  return (
    error instanceof ConsoleApiError &&
    error.code === SESSION_TOKEN_LIMIT_REACHED_CODE
  );
}

export function isUserTokenLimitReachedError(error: unknown): boolean {
  return (
    error instanceof ConsoleApiError &&
    error.code === USER_TOKEN_LIMIT_REACHED_CODE
  );
}

/**
 * Resolve the guidance shown when creation is refused at the retained-session
 * limit: prefer a server message that clearly states the limit and deletion
 * requirement, otherwise construct the contract message from the current limit.
 */
export function sessionLimitReachedMessageForError(
  error: unknown,
  limit: number,
): string {
  if (isSessionLimitReachedError(error)) {
    const serverMessage =
      error instanceof ConsoleApiError ? error.serverMessage?.trim() : '';
    if (
      serverMessage &&
      /limit/i.test(serverMessage) &&
      /delet/i.test(serverMessage)
    ) {
      return serverMessage;
    }
  }
  return sessionLimitReachedMessage(limit);
}

export function describeConsoleError(error: unknown): string {
  if (error instanceof ConsoleApiError && error.message.trim() !== '') {
    return error.message;
  }
  return UNKNOWN_ERROR_MESSAGE;
}

const MEDIA_SERVER_DETAIL_CODES = new Set([
  'payload_too_large',
  'unsupported_media_type',
  'asset_quota_exceeded',
  'media_validation_failed',
  'insufficient_storage',
  'rate_limited',
  'upload_incomplete',
  'session_deleting',
]);

/**
 * Formats a clear user-facing error message for media upload/asset operations,
 * surfacing specific server detail when present for contract media errors.
 */
export function describeMediaError(error: unknown): string {
  if (error instanceof ConsoleApiError) {
    const serverMessage = error.serverMessage?.trim();
    if (serverMessage && MEDIA_SERVER_DETAIL_CODES.has(error.code)) {
      return serverMessage;
    }
    if (error.code === 'payload_too_large') {
      return 'File exceeds the upload size limit (images up to 15 MiB; MP4 videos up to 100 MiB).';
    }
    if (error.message.trim() !== '') {
      return error.message;
    }
  }
  return UNKNOWN_ERROR_MESSAGE;
}

export function messageForWsError(frame: {
  code: string;
  message: string;
}): string {
  const serverMessage = frame.message?.trim();
  if (serverMessage) return serverMessage;
  return messageForErrorCode(frame.code);
}
