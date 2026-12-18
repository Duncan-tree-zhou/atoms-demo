import {
  isSessionStatus,
  isTurnFinishReason,
  type Message,
  type ServerFrame,
  type Session,
  type TurnError,
} from './types';

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}

export function isSession(value: unknown): value is Session {
  if (!isRecord(value)) return false;
  return (
    typeof value.id === 'string' &&
    typeof value.title === 'string' &&
    isSessionStatus(value.status) &&
    isNullableString(value.published_url) &&
    isNullableString(value.published_at) &&
    isNullableString(value.last_error) &&
    typeof value.created_at === 'string' &&
    typeof value.updated_at === 'string'
  );
}

export function isMessage(value: unknown): value is Message {
  if (!isRecord(value)) return false;
  return (
    typeof value.id === 'string' &&
    (value.role === 'user' || value.role === 'assistant') &&
    typeof value.content === 'string' &&
    typeof value.created_at === 'string'
  );
}

function readTurnError(value: unknown): TurnError | undefined {
  if (!isRecord(value)) return undefined;
  if (typeof value.code !== 'string' || typeof value.message !== 'string') {
    return undefined;
  }
  return { code: value.code, message: value.message };
}

export function parseServerFrameObject(value: unknown): ServerFrame | null {
  if (!isRecord(value) || typeof value.type !== 'string') return null;

  switch (value.type) {
    case 'ready':
      return isSession(value.session)
        ? { type: 'ready', session: value.session }
        : null;
    case 'session':
      return isSession(value.session)
        ? { type: 'session', session: value.session }
        : null;
    case 'user_message': {
      if (typeof value.turn_id !== 'string' || !isMessage(value.message)) {
        return null;
      }
      const frame: ServerFrame = {
        type: 'user_message',
        turn_id: value.turn_id,
        message: value.message,
      };
      return typeof value.client_message_id === 'string'
        ? { ...frame, client_message_id: value.client_message_id }
        : frame;
    }
    case 'status':
      if (
        typeof value.session_id !== 'string' ||
        !isSessionStatus(value.status)
      ) {
        return null;
      }
      return {
        type: 'status',
        session_id: value.session_id,
        status: value.status,
      };
    case 'assistant_delta':
      return typeof value.turn_id === 'string' && typeof value.text === 'string'
        ? { type: 'assistant_delta', turn_id: value.turn_id, text: value.text }
        : null;
    case 'assistant_message':
      return typeof value.turn_id === 'string' && isMessage(value.message)
        ? {
            type: 'assistant_message',
            turn_id: value.turn_id,
            message: value.message,
          }
        : null;
    case 'turn_finished': {
      if (
        typeof value.turn_id !== 'string' ||
        !isTurnFinishReason(value.finish_reason)
      ) {
        return null;
      }
      const turnError = readTurnError(value.error);
      return {
        type: 'turn_finished',
        turn_id: value.turn_id,
        finish_reason: value.finish_reason,
        ...(turnError ? { error: turnError } : {}),
      };
    }
    case 'published':
      if (
        typeof value.session_id !== 'string' ||
        typeof value.published_url !== 'string' ||
        typeof value.published_at !== 'string'
      ) {
        return null;
      }
      return {
        type: 'published',
        session_id: value.session_id,
        published_url: value.published_url,
        published_at: value.published_at,
      };
    case 'error':
      return typeof value.code === 'string'
        ? {
            type: 'error',
            code: value.code,
            message: typeof value.message === 'string' ? value.message : '',
          }
        : null;
    default:
      return null;
  }
}

export function parseServerFrame(raw: string): ServerFrame | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  return parseServerFrameObject(parsed);
}
