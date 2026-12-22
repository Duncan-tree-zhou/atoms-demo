import { SESSION_LIMIT_DEFAULT } from './types';

const UNKNOWN_ERROR_MESSAGE = 'Something went wrong. Please try again.';

export const SESSION_TOKEN_LIMIT_REACHED_CODE = 'session_token_limit_reached';
export const SESSION_TOKEN_LIMIT_REACHED_MESSAGE =
  'This session has reached its 100M token limit. Start a new session to continue.';

export function sessionLimitReachedMessage(limit: number): string {
  return `Session limit reached (${limit}). Delete a session before creating a new one.`;
}

const errorMessages: Record<string, string> = {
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
  // The backend's token-limit message is authoritative for this code; keep
  // it verbatim instead of replacing it with local copy.
  if (code === SESSION_TOKEN_LIMIT_REACHED_CODE) {
    return serverMessage ? serverMessage : SESSION_TOKEN_LIMIT_REACHED_MESSAGE;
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
    (error.status === 401 || error.code === 'not_authenticated')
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

export function messageForWsError(frame: {
  code: string;
  message: string;
}): string {
  const serverMessage = frame.message?.trim();
  if (serverMessage) return serverMessage;
  return messageForErrorCode(frame.code);
}
