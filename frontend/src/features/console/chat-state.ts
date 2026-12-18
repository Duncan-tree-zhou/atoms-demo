import {
  deleteFailureMessage,
  deleteProgressFromFrame,
  isConsistentDeleteProgress,
} from './deletion';
import { messageForErrorCode, messageForWsError } from './errors';
import { isOlderSessionSnapshot } from './sessions-state';
import type {
  DeleteProgress,
  Message,
  ServerFrame,
  Session,
  SessionStatus,
  TurnFinishReason,
} from './types';

export type ConnectionState =
  'idle' | 'connecting' | 'connected' | 'reconnecting' | 'disconnected';

export type ThinkingActivityStatus = 'streaming' | 'ended';

export interface ThinkingActivityItem {
  kind: 'thinking';
  id: string;
  step: number;
  text: string;
  status: ThinkingActivityStatus;
  manualExpanded: boolean | null;
}

export type ToolActivityStatus = 'running' | 'completed' | 'error';

export interface ToolActivityItem {
  kind: 'tool';
  id: string;
  callId: string;
  step: number;
  name: string;
  arguments: string;
  status: ToolActivityStatus;
  isError: boolean;
  summary: string;
  manualExpanded: boolean | null;
}

export type ActivityItem = ThinkingActivityItem | ToolActivityItem;

export type ActivityPanelOverride = 'expanded' | 'collapsed' | null;

export interface TurnActivity {
  turnId: string;
  items: ActivityItem[];
  panelOverride: ActivityPanelOverride;
  finished: boolean;
  finishReason: TurnFinishReason | null;
}

export function isActivityPanelExpanded(activity: TurnActivity): boolean {
  if (activity.panelOverride === 'expanded') return true;
  if (activity.panelOverride === 'collapsed') return false;
  return !activity.finished;
}

export function isActivityItemExpanded(item: ActivityItem): boolean {
  if (item.manualExpanded !== null) return item.manualExpanded;
  return item.kind === 'thinking'
    ? item.status === 'streaming'
    : item.status === 'running';
}

export interface ChatState {
  session: Session | null;
  messages: Message[];
  activeTurnId: string | null;
  streamingByTurn: Record<string, string>;
  activity: TurnActivity | null;
  finishedTurnIds: string[];
  /** Transient latest delete_progress snapshot for the current cleanup. */
  deletion: DeleteProgress | null;
  sessionDeleted: boolean;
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
  | { type: 'fatal_error'; message: string }
  | { type: 'clear_deletion' }
  | { type: 'toggle_activity_panel' }
  | { type: 'toggle_activity_item'; itemId: string };

const MAX_FINISHED_TURNS = 20;

export function createInitialChatState(): ChatState {
  return {
    session: null,
    messages: [],
    activeTurnId: null,
    streamingByTurn: {},
    activity: null,
    finishedTurnIds: [],
    deletion: null,
    sessionDeleted: false,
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

function isPublishSettled(status: SessionStatus): boolean {
  return (
    status === 'publishing' ||
    status === 'failed' ||
    status === 'deleting' ||
    status === 'delete_ready' ||
    status === 'delete_failed'
  );
}

function isTerminalForTurn(status: SessionStatus): boolean {
  return (
    status === 'idle' ||
    status === 'failed' ||
    status === 'publishing' ||
    status === 'deleting' ||
    status === 'delete_ready' ||
    status === 'delete_failed'
  );
}

function nextDeletionForSessionSnapshot(
  state: ChatState,
  status: SessionStatus,
): DeleteProgress | null {
  if (
    status === 'deleting' &&
    state.deletion !== null &&
    state.deletion.status !== 'deleting'
  ) {
    return null;
  }
  return state.deletion;
}

function applySessionSnapshot(state: ChatState, session: Session): ChatState {
  if (state.sessionDeleted) return state;
  if (state.session && state.session.id !== session.id) return state;
  if (state.session && isOlderSessionSnapshot(state.session, session)) {
    return state;
  }

  const status = session.status;
  const publishSettled = isPublishSettled(status);
  const base: ChatState = {
    ...state,
    session,
    deletion: nextDeletionForSessionSnapshot(state, status),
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
  if (state.sessionDeleted) return state;
  if (!state.session || state.session.id !== sessionId) return state;
  const publishSettled = isPublishSettled(status);
  const base = applySessionSnapshot(state, { ...state.session, status });
  return {
    ...base,
    publishPending: publishSettled ? false : base.publishPending,
    publishError: publishSettled ? null : base.publishError,
  };
}

function applyDeleteProgressFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'delete_progress' }>,
): ChatState {
  if (state.sessionDeleted) return state;
  if (!state.session || state.session.id !== frame.session_id) return state;
  const snapshot = deleteProgressFromFrame(frame);
  if (!isConsistentDeleteProgress(snapshot)) return state;
  const status = frame.status;
  const lastError =
    status === 'delete_failed'
      ? (deleteFailureMessage(state.session, snapshot) ??
        state.session.last_error)
      : null;
  const publishSettled = isPublishSettled(status);
  const base: ChatState = {
    ...state,
    session: { ...state.session, status, last_error: lastError },
    deletion: snapshot,
    publishPending: publishSettled ? false : state.publishPending,
    publishError: publishSettled ? null : state.publishError,
  };
  if (!isTerminalForTurn(status)) return base;
  return clearActiveTurn(base);
}

function applySessionDeletedFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'session_deleted' }>,
): ChatState {
  if (state.sessionDeleted) return state;
  if (!state.session || state.session.id !== frame.session_id) return state;
  return {
    ...state,
    session: null,
    messages: [],
    activeTurnId: null,
    streamingByTurn: {},
    activity: null,
    finishedTurnIds: [],
    deletion: null,
    sessionDeleted: true,
    connection: 'disconnected',
    loading: false,
    loadError: null,
    fatalError: null,
    actionError: null,
    publishError: null,
    publishPending: false,
    pendingSend: false,
    cancelRequested: false,
  };
}

function createActivity(turnId: string): TurnActivity {
  return {
    turnId,
    items: [],
    panelOverride: null,
    finished: false,
    finishReason: null,
  };
}

function thinkingItemId(step: number): string {
  return `thinking:${step}`;
}

function toolItemId(callId: string): string {
  return `tool:${callId}`;
}

function endStreamingThinking(activity: TurnActivity): TurnActivity {
  const hasStreaming = activity.items.some(
    (item) => item.kind === 'thinking' && item.status === 'streaming',
  );
  if (!hasStreaming) return activity;
  return {
    ...activity,
    items: activity.items.map((item) =>
      item.kind === 'thinking' && item.status === 'streaming'
        ? { ...item, status: 'ended' }
        : item,
    ),
  };
}

function ensureActivityTurn(
  state: ChatState,
  turnId: string,
): { state: ChatState; activity: TurnActivity } | null {
  if (state.finishedTurnIds.includes(turnId)) return null;
  if (state.activity?.turnId === turnId && state.activity.finished) return null;

  let activeTurnId = state.activeTurnId;
  if (activeTurnId !== null) {
    if (activeTurnId !== turnId) return null;
  } else {
    const status = state.session?.status;
    if (status !== 'generating' && status !== 'queued') return null;
    activeTurnId = turnId;
  }

  const existing = state.activity;
  const activity =
    existing !== null && existing.turnId === turnId
      ? existing
      : createActivity(turnId);
  return {
    state: {
      ...state,
      activeTurnId,
      activity,
    },
    activity,
  };
}

function applyThinkingDeltaFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'thinking_delta' }>,
): ChatState {
  const ensured = ensureActivityTurn(state, frame.turn_id);
  if (!ensured) return state;
  const activity = ensured.activity;
  const index = activity.items.findIndex(
    (item) => item.kind === 'thinking' && item.step === frame.step,
  );
  let items: ActivityItem[];
  if (index === -1) {
    items = [
      ...activity.items.map((item) =>
        item.kind === 'thinking' && item.status === 'streaming'
          ? { ...item, status: 'ended' as const }
          : item,
      ),
      {
        kind: 'thinking',
        id: thinkingItemId(frame.step),
        step: frame.step,
        text: frame.text,
        status: 'streaming',
        manualExpanded: null,
      },
    ];
  } else {
    items = activity.items.map((item, itemIndex) => {
      if (itemIndex === index && item.kind === 'thinking') {
        return {
          ...item,
          text: item.text + frame.text,
          status: 'streaming' as const,
        };
      }
      if (item.kind === 'thinking' && item.status === 'streaming') {
        return { ...item, status: 'ended' as const };
      }
      return item;
    });
  }
  return {
    ...ensured.state,
    activity: { ...activity, items },
  };
}

function applyThinkingEndFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'thinking_end' }>,
): ChatState {
  const ensured = ensureActivityTurn(state, frame.turn_id);
  if (!ensured) return state;
  const activity = ensured.activity;
  const index = activity.items.findIndex(
    (item) => item.kind === 'thinking' && item.step === frame.step,
  );
  const current = index === -1 ? undefined : activity.items[index];
  if (current?.kind !== 'thinking' || current.status === 'ended') {
    return ensured.state;
  }
  const items = activity.items.map((item, itemIndex) =>
    itemIndex === index ? { ...current, status: 'ended' as const } : item,
  );
  return {
    ...ensured.state,
    activity: { ...activity, items },
  };
}

function applyToolCallFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'tool_call' }>,
): ChatState {
  const ensured = ensureActivityTurn(state, frame.turn_id);
  if (!ensured) return state;
  const activity = endStreamingThinking(ensured.activity);
  const index = activity.items.findIndex(
    (item) => item.kind === 'tool' && item.callId === frame.call_id,
  );
  let items: ActivityItem[];
  if (index === -1) {
    items = [
      ...activity.items,
      {
        kind: 'tool',
        id: toolItemId(frame.call_id),
        callId: frame.call_id,
        step: frame.step,
        name: frame.name,
        arguments: frame.arguments,
        status: 'running',
        isError: false,
        summary: '',
        manualExpanded: null,
      },
    ];
  } else {
    items = activity.items.map((item, itemIndex) =>
      itemIndex === index && item.kind === 'tool'
        ? {
            ...item,
            step: frame.step,
            name: frame.name,
            arguments: frame.arguments,
          }
        : item,
    );
  }
  return {
    ...ensured.state,
    activity: { ...activity, items },
  };
}

function applyToolResultFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'tool_result' }>,
): ChatState {
  const ensured = ensureActivityTurn(state, frame.turn_id);
  if (!ensured) return state;
  const activity = endStreamingThinking(ensured.activity);
  const index = activity.items.findIndex(
    (item) => item.kind === 'tool' && item.callId === frame.call_id,
  );
  const status: ToolActivityStatus = frame.is_error ? 'error' : 'completed';
  let items: ActivityItem[];
  if (index === -1) {
    items = [
      ...activity.items,
      {
        kind: 'tool',
        id: toolItemId(frame.call_id),
        callId: frame.call_id,
        step: frame.step,
        name: frame.name.trim() === '' ? 'unknown' : frame.name,
        arguments: '',
        status,
        isError: frame.is_error,
        summary: frame.summary,
        manualExpanded: null,
      },
    ];
  } else {
    items = activity.items.map((item, itemIndex) =>
      itemIndex === index && item.kind === 'tool'
        ? {
            ...item,
            step: frame.step,
            name: frame.name.trim() === '' ? item.name : frame.name,
            status,
            isError: frame.is_error,
            summary: frame.summary,
          }
        : item,
    );
  }
  return {
    ...ensured.state,
    activity: { ...activity, items },
  };
}

function applyUserMessageFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'user_message' }>,
): ChatState {
  const existingActivity = state.activity;
  const activity =
    existingActivity !== null && existingActivity.turnId === frame.turn_id
      ? existingActivity
      : null;
  return {
    ...state,
    messages: upsertMessage(state.messages, frame.message),
    activeTurnId: frame.turn_id,
    streamingByTurn: {},
    activity,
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
  const currentActivity = state.activity;
  const activity =
    currentActivity !== null && currentActivity.turnId === turnId
      ? endStreamingThinking(currentActivity)
      : null;
  return {
    ...state,
    activeTurnId,
    streamingByTurn: {
      ...state.streamingByTurn,
      [turnId]: previous + text,
    },
    activity,
  };
}

function applyAssistantMessageFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'assistant_message' }>,
): ChatState {
  const currentActivity = state.activity;
  return {
    ...state,
    messages: upsertMessage(state.messages, frame.message),
    streamingByTurn: removeStreaming(state.streamingByTurn, frame.turn_id),
    activity:
      currentActivity !== null && currentActivity.turnId === frame.turn_id
        ? endStreamingThinking(currentActivity)
        : currentActivity,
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

  const currentActivity = state.activity;
  const activity =
    currentActivity !== null &&
    currentActivity.turnId === frame.turn_id &&
    !currentActivity.finished
      ? {
          ...endStreamingThinking(currentActivity),
          finished: true,
          finishReason: frame.finish_reason,
        }
      : currentActivity;

  const base: ChatState = {
    ...state,
    finishedTurnIds,
    activeTurnId: null,
    streamingByTurn: removeStreaming(state.streamingByTurn, frame.turn_id),
    activity,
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
  if (state.sessionDeleted) return state;
  if (state.session && state.session.id !== frame.session.id) return state;
  return {
    ...state,
    session: frame.session,
    deletion: null,
    connection: 'connected',
    loading: false,
    loadError: null,
    actionError: null,
    activeTurnId: null,
    streamingByTurn: {},
    activity: null,
    pendingSend: false,
    cancelRequested: false,
  };
}

export function applyServerFrame(
  state: ChatState,
  frame: ServerFrame,
): ChatState {
  if (state.sessionDeleted) return state;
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
    case 'thinking_delta':
      return applyThinkingDeltaFrame(state, frame);
    case 'thinking_end':
      return applyThinkingEndFrame(state, frame);
    case 'tool_call':
      return applyToolCallFrame(state, frame);
    case 'tool_result':
      return applyToolResultFrame(state, frame);
    case 'assistant_message':
      return applyAssistantMessageFrame(state, frame);
    case 'turn_finished':
      return applyTurnFinishedFrame(state, frame);
    case 'published':
      return applyPublishedFrame(state, frame);
    case 'delete_progress':
      return applyDeleteProgressFrame(state, frame);
    case 'session_deleted':
      return applySessionDeletedFrame(state, frame);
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
        sessionDeleted: false,
        deletion: null,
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
        deletion: null,
        sessionDeleted: false,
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
      if (state.sessionDeleted) return state;
      return {
        ...state,
        messages: mergeMessages(state.messages, action.messages),
      };
    case 'clear_deletion':
      return state.deletion === null ? state : { ...state, deletion: null };
    case 'server_frame':
      return applyServerFrame(state, action.frame);
    case 'connection_changed':
      return action.connection === 'reconnecting' ||
        action.connection === 'disconnected'
        ? {
            ...state,
            connection: action.connection,
            activity: null,
            deletion: null,
          }
        : { ...state, connection: action.connection };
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
        activity: null,
        deletion: null,
        pendingSend: false,
        cancelRequested: false,
      };
    case 'toggle_activity_panel': {
      const activity = state.activity;
      if (!activity) return state;
      const expanded = isActivityPanelExpanded(activity);
      return {
        ...state,
        activity: {
          ...activity,
          panelOverride: expanded ? 'collapsed' : 'expanded',
        },
      };
    }
    case 'toggle_activity_item': {
      const activity = state.activity;
      if (!activity) return state;
      const index = activity.items.findIndex(
        (item) => item.id === action.itemId,
      );
      const current = index === -1 ? undefined : activity.items[index];
      if (!current) return state;
      const expanded = isActivityItemExpanded(current);
      const updated = { ...current, manualExpanded: !expanded };
      return {
        ...state,
        activity: {
          ...activity,
          items: activity.items.map((item, itemIndex) =>
            itemIndex === index ? updated : item,
          ),
        },
      };
    }
  }
}

export function activeStreamingText(state: ChatState): string {
  if (!state.activeTurnId) return '';
  return state.streamingByTurn[state.activeTurnId] ?? '';
}
