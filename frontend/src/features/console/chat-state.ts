import { messageForErrorCode, messageForWsError } from './errors';
import { isOlderSessionSnapshot } from './sessions-state';
import type { Message, ServerFrame, Session, SessionStatus } from './types';

export type ConnectionState =
  'idle' | 'connecting' | 'connected' | 'reconnecting' | 'disconnected';

export interface ChatState {
  session: Session | null;
  messages: Message[];
  activeTurnId: string | null;
  streamingByTurn: Record<string, string>;
  finishedTurnIds: string[];
  connection: ConnectionState;
  loading: boolean;
  loadError: string | null;
  fatalError: string | null;
  actionError: string | null;
  publishError: string | null;
  publishPending: boolean;
  pendingSend: boolean;
  cancelRequested: boolean;
}

export type ChatAction =
  | { type: 'load_started' }
  | { type: 'load_succeeded'; session: Session; messages: Message[] }
  | { type: 'load_failed'; message: string; fatal?: boolean }
  | { type: 'session_refreshed'; session: Session }
  | { type: 'messages_refreshed'; messages: Message[] }
  | { type: 'server_frame'; frame: ServerFrame }
  | { type: 'connection_changed'; connection: ConnectionState }
  | { type: 'message_sent' }
  | { type: 'send_failed'; message: string }
  | { type: 'cancel_requested' }
  | { type: 'action_error'; message: string }
  | { type: 'clear_action_error' }
  | { type: 'publish_started' }
  | { type: 'publish_succeeded'; session: Session }
  | { type: 'publish_settled' }
  | { type: 'publish_failed'; message: string }
  | { type: 'fatal_error'; message: string };

const MAX_FINISHED_TURNS = 20;

export function createInitialChatState(): ChatState {
  return {
    session: null,
    messages: [],
    activeTurnId: null,
    streamingByTurn: {},
    finishedTurnIds: [],
    connection: 'idle',
    loading: true,
    loadError: null,
    fatalError: null,
    actionError: null,
    publishError: null,
    publishPending: false,
    pendingSend: false,
    cancelRequested: false,
  };
}

export function upsertMessage(
  messages: Message[],
  message: Message,
): Message[] {
  const index = messages.findIndex((item) => item.id === message.id);
  if (index === -1) return [...messages, message];
  const current = messages[index];
  if (
    current &&
    current.role === message.role &&
    current.content === message.content &&
    current.created_at === message.created_at
  ) {
    return messages;
  }
  const next = messages.slice();
  next[index] = message;
  return next;
}

export function mergeMessages(
  existing: Message[],
  fetched: Message[],
): Message[] {
  const merged = fetched.slice();
  const seen = new Set(merged.map((message) => message.id));
  for (const message of existing) {
    if (!seen.has(message.id)) {
      merged.push(message);
      seen.add(message.id);
    }
  }
  return merged;
}

function removeStreaming(
  streamingByTurn: Record<string, string>,
  turnId: string,
): Record<string, string> {
  if (!(turnId in streamingByTurn)) return streamingByTurn;
  const next: Record<string, string> = {};
  for (const [key, value] of Object.entries(streamingByTurn)) {
    if (key !== turnId) next[key] = value;
  }
  return next;
}

function clearActiveTurn(
  state: ChatState,
  overrides: Partial<ChatState> = {},
): ChatState {
  return {
    ...state,
    activeTurnId: null,
    streamingByTurn: {},
    pendingSend: false,
    cancelRequested: false,
    ...overrides,
  };
}

function isTerminalForTurn(status: SessionStatus): boolean {
  return status === 'idle' || status === 'failed' || status === 'publishing';
}

function applySessionSnapshot(state: ChatState, session: Session): ChatState {
  if (state.session && state.session.id !== session.id) return state;
  if (state.session && isOlderSessionSnapshot(state.session, session)) {
    return state;
  }

  const status = session.status;
  const publishSettled = status === 'publishing' || status === 'failed';
  const base: ChatState = {
    ...state,
    session,
    pendingSend:
      status === 'queued' || status === 'generating'
        ? false
        : state.pendingSend,
    publishPending: publishSettled ? false : state.publishPending,
    publishError: publishSettled ? null : state.publishError,
  };

  if (!isTerminalForTurn(status)) return base;
  return clearActiveTurn(base);
}

function applyStatusFrame(
  state: ChatState,
  sessionId: string,
  status: SessionStatus,
): ChatState {
  if (!state.session || state.session.id !== sessionId) return state;
  const publishSettled = status === 'publishing' || status === 'failed';
  const base = applySessionSnapshot(state, { ...state.session, status });
  return {
    ...base,
    publishPending: publishSettled ? false : base.publishPending,
    publishError: publishSettled ? null : base.publishError,
  };
}

function applyUserMessageFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'user_message' }>,
): ChatState {
  return {
    ...state,
    messages: upsertMessage(state.messages, frame.message),
    activeTurnId: frame.turn_id,
    streamingByTurn: {},
    pendingSend: false,
    cancelRequested: false,
    actionError: null,
  };
}

function applyDeltaFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'assistant_delta' }>,
): ChatState {
  const { turn_id: turnId, text } = frame;
  if (state.finishedTurnIds.includes(turnId)) return state;

  if (state.activeTurnId !== null && state.activeTurnId !== turnId) {
    return state;
  }

  let activeTurnId = state.activeTurnId;
  if (activeTurnId === null) {
    const status = state.session?.status;
    if (status !== 'generating' && status !== 'queued') return state;
    activeTurnId = turnId;
  }

  const previous = state.streamingByTurn[turnId] ?? '';
  return {
    ...state,
    activeTurnId,
    streamingByTurn: {
      ...state.streamingByTurn,
      [turnId]: previous + text,
    },
  };
}

function applyAssistantMessageFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'assistant_message' }>,
): ChatState {
  return {
    ...state,
    messages: upsertMessage(state.messages, frame.message),
    streamingByTurn: removeStreaming(state.streamingByTurn, frame.turn_id),
  };
}

function applyTurnFinishedFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'turn_finished' }>,
): ChatState {
  if (state.activeTurnId !== null && state.activeTurnId !== frame.turn_id) {
    return state;
  }

  const finishedTurnIds = [
    ...state.finishedTurnIds.filter((id) => id !== frame.turn_id),
    frame.turn_id,
  ].slice(-MAX_FINISHED_TURNS);

  const base: ChatState = {
    ...state,
    finishedTurnIds,
    activeTurnId: null,
    streamingByTurn: removeStreaming(state.streamingByTurn, frame.turn_id),
    pendingSend: false,
    cancelRequested: false,
  };

  if (frame.finish_reason !== 'error') return base;

  const message =
    frame.error?.message.trim() ||
    messageForErrorCode(
      frame.error?.code,
      'The turn failed. Please try again.',
    );

  return {
    ...base,
    actionError: message,
    session: base.session
      ? { ...base.session, status: 'failed', last_error: message }
      : base.session,
  };
}

function applyPublishedFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'published' }>,
): ChatState {
  if (!state.session || state.session.id !== frame.session_id) return state;
  return {
    ...state,
    session: {
      ...state.session,
      published_url: frame.published_url,
      published_at: frame.published_at,
    },
    publishPending: false,
    publishError: null,
  };
}

function applyErrorFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'error' }>,
): ChatState {
  return {
    ...state,
    actionError: messageForWsError(frame),
    pendingSend: false,
  };
}

function applyReadyFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'ready' }>,
): ChatState {
  if (state.session && state.session.id !== frame.session.id) return state;
  return {
    ...state,
    session: frame.session,
    connection: 'connected',
    loading: false,
    loadError: null,
    actionError: null,
    activeTurnId: null,
    streamingByTurn: {},
    pendingSend: false,
    cancelRequested: false,
  };
}

export function applyServerFrame(
  state: ChatState,
  frame: ServerFrame,
): ChatState {
  switch (frame.type) {
    case 'ready':
      return applyReadyFrame(state, frame);
    case 'user_message':
      return applyUserMessageFrame(state, frame);
    case 'session':
      return applySessionSnapshot(state, frame.session);
    case 'status':
      return applyStatusFrame(state, frame.session_id, frame.status);
    case 'assistant_delta':
      return applyDeltaFrame(state, frame);
    case 'assistant_message':
      return applyAssistantMessageFrame(state, frame);
    case 'turn_finished':
      return applyTurnFinishedFrame(state, frame);
    case 'published':
      return applyPublishedFrame(state, frame);
    case 'error':
      return applyErrorFrame(state, frame);
  }
}

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case 'load_started':
      return {
        ...state,
        loading: true,
        connection: 'connecting',
        loadError: null,
        fatalError: null,
        actionError: null,
        publishError: null,
        publishPending: false,
      };
    case 'load_succeeded':
      return {
        ...state,
        session: action.session,
        messages: action.messages,
        loading: false,
        loadError: null,
        fatalError: null,
      };
    case 'load_failed':
      return {
        ...state,
        loading: false,
        connection: 'disconnected',
        loadError: action.fatal ? null : action.message,
        fatalError: action.fatal ? action.message : state.fatalError,
      };
    case 'session_refreshed':
      return applySessionSnapshot(state, action.session);
    case 'messages_refreshed':
      return {
        ...state,
        messages: mergeMessages(state.messages, action.messages),
      };
    case 'server_frame':
      return applyServerFrame(state, action.frame);
    case 'connection_changed':
      return { ...state, connection: action.connection };
    case 'message_sent':
      return {
        ...state,
        pendingSend: true,
        actionError: null,
      };
    case 'send_failed':
      return {
        ...state,
        pendingSend: false,
        actionError: action.message,
      };
    case 'cancel_requested':
      return { ...state, cancelRequested: true };
    case 'action_error':
      return { ...state, actionError: action.message };
    case 'clear_action_error':
      return { ...state, actionError: null };
    case 'publish_started':
      return {
        ...state,
        publishPending: true,
        publishError: null,
        actionError: null,
      };
    case 'publish_succeeded': {
      const current = state.session;
      const appliesSnapshot =
        !current ||
        current.id !== action.session.id ||
        !isOlderSessionSnapshot(current, action.session);
      const base = appliesSnapshot
        ? applySessionSnapshot(state, action.session)
        : state;
      return {
        ...base,
        publishPending: false,
        publishError: null,
        actionError: appliesSnapshot ? null : state.actionError,
      };
    }
    case 'publish_settled':
      return {
        ...state,
        publishPending: false,
        publishError: null,
      };
    case 'publish_failed':
      return {
        ...state,
        publishPending: false,
        publishError: action.message,
      };
    case 'fatal_error':
      return {
        ...state,
        fatalError: action.message,
        connection: 'disconnected',
        activeTurnId: null,
        streamingByTurn: {},
        pendingSend: false,
        cancelRequested: false,
      };
  }
}

export function activeStreamingText(state: ChatState): string {
  if (!state.activeTurnId) return '';
  return state.streamingByTurn[state.activeTurnId] ?? '';
}
