import {
  deleteFailureMessage,
  deleteProgressFromFrame,
  isConsistentDeleteProgress,
} from './deletion';
import { messageForErrorCode, messageForWsError } from './errors';
import { isOlderSessionSnapshot } from './sessions-state';
import {
  type DeleteProgress,
  isTurnStatus,
  type Message,
  type ProgressSnapshot,
  type ProgressStatus,
  type ServerFrame,
  type Session,
  type SessionStatus,
  type TurnFinishReason,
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
  return activity.panelOverride === 'expanded';
}

export function isActivityItemExpanded(item: ActivityItem): boolean {
  if (item.manualExpanded !== null) return item.manualExpanded;
  return item.kind === 'thinking'
    ? item.status === 'streaming'
    : item.status === 'running';
}

export interface TurnProgressState {
  turnId: string;
  userMessageId: string | null;
  progress: ProgressSnapshot | null;
  lastSeq: number;
  closed: boolean;
  finishReason: TurnFinishReason | null;
  startedAt: number | null;
}

export type ProgressPlaceholderStatus = 'queued' | 'generating';

export interface ProgressCardModel {
  key: string;
  turnId: string | null;
  progress: ProgressSnapshot | null;
  placeholder: ProgressPlaceholderStatus | null;
  startedAt: number | null;
  userMessageId: string | null;
}

export interface ChatState {
  session: Session | null;
  messages: Message[];
  activeTurnId: string | null;
  streamingByTurn: Record<string, string>;
  activity: TurnActivity | null;
  progressByTurn: Record<string, TurnProgressState>;
  progressTurnOrder: string[];
  progressReplayPending: boolean;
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

function parseTimestampMs(value: string | null | undefined): number | null {
  if (!value) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function messageStartedAt(message: Message): number {
  return parseTimestampMs(message.created_at) ?? Date.now();
}

function latestUserMessage(messages: Message[]): Message | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message?.role === 'user') return message;
  }
  return null;
}

function trailingUserMessage(messages: Message[]): Message | null {
  const last = messages.at(-1);
  return last?.role === 'user' ? last : null;
}

function assignedUserMessageIds(
  progressByTurn: Record<string, TurnProgressState>,
  excludeTurnId?: string,
): Set<string> {
  const ids = new Set<string>();
  for (const [turnId, entry] of Object.entries(progressByTurn)) {
    if (turnId === excludeTurnId) continue;
    if (entry.userMessageId !== null) ids.add(entry.userMessageId);
  }
  return ids;
}

function pinUnassignedProgressEntries(
  progressByTurn: Record<string, TurnProgressState>,
  progressTurnOrder: string[],
  messages: Message[],
  excludeTurnId?: string,
): Record<string, TurnProgressState> {
  const unpinnedTurnIds = progressTurnOrder.filter((turnId) => {
    if (turnId === excludeTurnId) return false;
    const entry = progressByTurn[turnId];
    return entry !== undefined && entry.userMessageId === null;
  });
  if (unpinnedTurnIds.length === 0) return progressByTurn;
  const usedIds = assignedUserMessageIds(progressByTurn, excludeTurnId);
  const unassignedUserMessageIds: string[] = [];
  for (const message of messages) {
    if (message.role !== 'user' || usedIds.has(message.id)) continue;
    unassignedUserMessageIds.push(message.id);
    usedIds.add(message.id);
  }
  if (unassignedUserMessageIds.length === 0) return progressByTurn;
  const pairCount = Math.min(
    unpinnedTurnIds.length,
    unassignedUserMessageIds.length,
  );
  const turnsToPin = unpinnedTurnIds.slice(-pairCount);
  const userIdsToPin = unassignedUserMessageIds.slice(-pairCount);
  const next: Record<string, TurnProgressState> = {};
  let changed = false;
  for (const [turnId, entry] of Object.entries(progressByTurn)) {
    const index = turnsToPin.indexOf(turnId);
    const userId = index === -1 ? undefined : userIdsToPin[index];
    if (userId !== undefined) {
      next[turnId] = { ...entry, userMessageId: userId };
      changed = true;
    } else {
      next[turnId] = entry;
    }
  }
  return changed ? next : progressByTurn;
}

function placeholderStatusForSession(
  status: SessionStatus | undefined,
): ProgressPlaceholderStatus | null {
  if (status === 'queued') return 'queued';
  if (status === 'generating') return 'generating';
  return null;
}

function isFinishedProgressEntry(entry: TurnProgressState): boolean {
  return (
    entry.progress !== null &&
    (entry.closed || entry.progress.status !== 'running')
  );
}

function pruneProgressState(
  state: ChatState,
): Pick<ChatState, 'progressByTurn' | 'progressTurnOrder'> {
  const progressByTurn: Record<string, TurnProgressState> = {};
  const progressTurnOrder: string[] = [];
  for (const turnId of state.progressTurnOrder) {
    const entry = state.progressByTurn[turnId];
    if (!entry || !isFinishedProgressEntry(entry)) continue;
    progressByTurn[turnId] = entry;
    progressTurnOrder.push(turnId);
  }
  return { progressByTurn, progressTurnOrder };
}

export function progressCardsForState(state: ChatState): ProgressCardModel[] {
  const placeholderStatus =
    placeholderStatusForSession(state.session?.status) ??
    (state.activeTurnId !== null ? 'generating' : null);
  const cards: ProgressCardModel[] = [];
  let hasOpenEntry = false;
  for (const turnId of state.progressTurnOrder) {
    const entry = state.progressByTurn[turnId];
    if (!entry) continue;
    if (!entry.closed) hasOpenEntry = true;
    if (entry.progress !== null) {
      cards.push({
        key: `turn:${turnId}`,
        turnId,
        progress: entry.progress,
        placeholder: null,
        startedAt: entry.startedAt,
        userMessageId: entry.userMessageId,
      });
    } else if (!entry.closed && placeholderStatus !== null) {
      cards.push({
        key: `turn:${turnId}`,
        turnId,
        progress: null,
        placeholder: placeholderStatus,
        startedAt: entry.startedAt,
        userMessageId: entry.userMessageId,
      });
    }
  }
  if (
    placeholderStatus !== null &&
    state.progressReplayPending &&
    !hasOpenEntry
  ) {
    const latestUser = latestUserMessage(state.messages);
    cards.push({
      key: 'placeholder:active',
      turnId: state.activeTurnId,
      progress: null,
      placeholder: placeholderStatus,
      startedAt: latestUser ? parseTimestampMs(latestUser.created_at) : null,
      userMessageId: latestUser?.id ?? null,
    });
  }
  return cards;
}

export function createInitialChatState(): ChatState {
  return {
    session: null,
    messages: [],
    activeTurnId: null,
    streamingByTurn: {},
    activity: null,
    progressByTurn: {},
    progressTurnOrder: [],
    progressReplayPending: false,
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
    progressByTurn: {},
    progressTurnOrder: [],
    progressReplayPending: false,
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

// Control meta-tools are never rendered as Technical details rows, even if a
// stray tool_call/tool_result frame reaches the client.
function isHiddenControlTool(name: string): boolean {
  const normalized = name.trim();
  return normalized === 'report_progress' || normalized === 'propose_plan';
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
  if (isHiddenControlTool(frame.name)) return state;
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
  if (isHiddenControlTool(frame.name)) return state;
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

function applyProgressFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'progress' }>,
): ChatState {
  if (!state.session || state.session.id !== frame.session_id) return state;
  if (state.finishedTurnIds.includes(frame.turn_id)) return state;
  const existing = state.progressByTurn[frame.turn_id];
  if (existing?.closed) return state;
  const authoritative = state.progressReplayPending;
  if (!authoritative) {
    if (state.activeTurnId !== frame.turn_id) return state;
    if (existing && frame.seq <= existing.lastSeq) return state;
  }

  const latestUser = latestUserMessage(state.messages);
  const trailingUser = trailingUserMessage(state.messages);
  const usedUserIds = assignedUserMessageIds(
    state.progressByTurn,
    frame.turn_id,
  );
  const inferredUserMessageId =
    trailingUser !== null && !usedUserIds.has(trailingUser.id)
      ? trailingUser.id
      : null;
  const startedAt =
    existing?.startedAt ??
    (latestUser ? parseTimestampMs(latestUser.created_at) : null) ??
    Date.now();
  const entry: TurnProgressState = {
    turnId: frame.turn_id,
    userMessageId: existing?.userMessageId ?? inferredUserMessageId,
    progress: frame.progress,
    lastSeq: frame.seq,
    closed: false,
    finishReason: null,
    startedAt,
  };

  if (authoritative) {
    const progressByTurn: Record<string, TurnProgressState> = {};
    const progressTurnOrder: string[] = [];
    for (const turnId of state.progressTurnOrder) {
      if (turnId === frame.turn_id) continue;
      const other = state.progressByTurn[turnId];
      if (!other) continue;
      const staleActive =
        !other.closed &&
        (other.progress === null || other.progress.status === 'running');
      if (staleActive) continue;
      progressByTurn[turnId] = other;
      progressTurnOrder.push(turnId);
    }
    progressByTurn[frame.turn_id] = entry;
    progressTurnOrder.push(frame.turn_id);
    return {
      ...state,
      activeTurnId: frame.turn_id,
      progressByTurn,
      progressTurnOrder,
      progressReplayPending: false,
    };
  }

  const progressTurnOrder = existing
    ? state.progressTurnOrder
    : [...state.progressTurnOrder, frame.turn_id];
  return {
    ...state,
    progressByTurn: { ...state.progressByTurn, [frame.turn_id]: entry },
    progressTurnOrder,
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

  const pinnedProgressByTurn = pinUnassignedProgressEntries(
    state.progressByTurn,
    state.progressTurnOrder,
    state.messages,
    frame.turn_id,
  );
  const existingProgress = pinnedProgressByTurn[frame.turn_id];
  const progressEntry: TurnProgressState = existingProgress
    ? {
        ...existingProgress,
        userMessageId: existingProgress.userMessageId ?? frame.message.id,
      }
    : {
        turnId: frame.turn_id,
        userMessageId: frame.message.id,
        progress: null,
        lastSeq: 0,
        closed: false,
        finishReason: null,
        startedAt: messageStartedAt(frame.message),
      };
  const progressByTurn = {
    ...pinnedProgressByTurn,
    [frame.turn_id]: progressEntry,
  };
  const progressTurnOrder = state.progressTurnOrder.includes(frame.turn_id)
    ? state.progressTurnOrder
    : [...state.progressTurnOrder, frame.turn_id];

  return {
    ...state,
    messages: upsertMessage(state.messages, frame.message),
    activeTurnId: frame.turn_id,
    streamingByTurn: {},
    activity,
    progressByTurn,
    progressTurnOrder,
    progressReplayPending: false,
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

function progressStatusForFinishReason(
  finishReason: TurnFinishReason,
): Exclude<ProgressStatus, 'running'> {
  return finishReason === 'completed' ? 'done' : finishReason;
}

function fallbackProgressTitle(
  status: Exclude<ProgressStatus, 'running'>,
): string {
  switch (status) {
    case 'done':
      return 'Completed';
    case 'error':
      return 'Stopped with an error';
    case 'cancelled':
      return 'Cancelled';
  }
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

  const progressEntry = state.progressByTurn[frame.turn_id];
  let progressByTurn = state.progressByTurn;
  if (progressEntry && !progressEntry.closed) {
    const fallbackStatus = progressStatusForFinishReason(frame.finish_reason);
    let progress: ProgressSnapshot | null = progressEntry.progress;
    if (progressEntry.progress === null) {
      progress = {
        stage: 'wrapping_up',
        title: fallbackProgressTitle(fallbackStatus),
        detail: null,
        plan: [],
        status: fallbackStatus,
        source: 'derived',
        updated_at: new Date().toISOString(),
      };
    } else if (progressEntry.progress.status === 'running') {
      progress = { ...progressEntry.progress, status: fallbackStatus };
    }
    progressByTurn = {
      ...state.progressByTurn,
      [frame.turn_id]: {
        ...progressEntry,
        progress,
        closed: true,
        finishReason: frame.finish_reason,
      },
    };
  }

  const base: ChatState = {
    ...state,
    finishedTurnIds,
    activeTurnId: null,
    streamingByTurn: removeStreaming(state.streamingByTurn, frame.turn_id),
    activity,
    progressByTurn,
    progressReplayPending: false,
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
  const active = isTurnStatus(frame.session.status);
  const pruned = active ? null : pruneProgressState(state);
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
    progressByTurn: pruned ? pruned.progressByTurn : state.progressByTurn,
    progressTurnOrder: pruned
      ? pruned.progressTurnOrder
      : state.progressTurnOrder,
    progressReplayPending: active,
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
    case 'progress':
      return applyProgressFrame(state, frame);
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
    case 'messages_refreshed': {
      if (state.sessionDeleted) return state;
      const messages = mergeMessages(state.messages, action.messages);
      const progressByTurn = pinUnassignedProgressEntries(
        state.progressByTurn,
        state.progressTurnOrder,
        messages,
      );
      return {
        ...state,
        messages,
        progressByTurn,
      };
    }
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
        progressByTurn: {},
        progressTurnOrder: [],
        progressReplayPending: false,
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
