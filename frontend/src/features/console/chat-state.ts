import {
  deleteFailureMessage,
  deleteProgressFromFrame,
  isConsistentDeleteProgress,
} from './deletion';
import {
  messageForErrorCode,
  messageForWsError,
  SESSION_TOKEN_LIMIT_REACHED_CODE,
  SESSION_TOKEN_LIMIT_REACHED_MESSAGE,
  USER_TOKEN_LIMIT_REACHED_CODE,
  USER_TOKEN_LIMIT_REACHED_MESSAGE,
} from './errors';
import { isOlderSessionSnapshot } from './sessions-state';
import {
  type DeleteProgress,
  isTurnStatus,
  type Message,
  messageTurnId,
  type ActivityItem as PersistedActivityItem,
  type Plan,
  type ProgressSnapshot,
  type ProgressStatus,
  type ServerFrame,
  type Session,
  type SessionStatus,
  ThinkingMaxCodePoints,
  type TurnFinishReason,
  type TurnKind,
  type TurnRecord,
  type TurnStatus,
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
  frozen: boolean;
}

export type ToolActivityStatus =
  'running' | 'completed' | 'error' | 'truncated';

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

export type TurnActivitySource = 'live' | 'history' | 'snapshot';

export interface TurnActivity {
  turnId: string;
  items: ActivityItem[];
  panelOverride: ActivityPanelOverride;
  finished: boolean;
  finishReason: TurnFinishReason | null;
  truncated: boolean;
  source: TurnActivitySource;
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

export interface TurnMeta {
  kind: TurnKind | null;
  status: TurnStatus | null;
  plan: Plan | null;
  planEpoch: number;
  progressEpoch: number;
  activityEpoch: number;
  snapshotEpoch: number;
  metaEpoch: number;
}

function createTurnMeta(): TurnMeta {
  return {
    kind: null,
    status: null,
    plan: null,
    planEpoch: 0,
    progressEpoch: 0,
    activityEpoch: 0,
    snapshotEpoch: 0,
    metaEpoch: 0,
  };
}

export interface ChatState {
  session: Session | null;
  messages: Message[];
  activeTurnId: string | null;
  streamingByTurn: Record<string, string>;
  activity: TurnActivity | null;
  activitiesByTurn: Record<string, TurnActivity>;
  turnMeta: Record<string, TurnMeta>;
  turnOrder: string[];
  messageTurnByMessageId: Record<string, string>;
  frameEpoch: number;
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
  publishSeq: number;
  completedTurnAfterPublish: boolean;
  planApprovePending: string | null;
  pendingSend: boolean;
  cancelRequested: boolean;
}

export type ChatAction =
  | { type: 'load_started' }
  | {
      type: 'load_succeeded';
      session: Session;
      messages: Message[];
      turns?: TurnRecord[];
    }
  | { type: 'load_failed'; message: string; fatal?: boolean }
  | { type: 'session_refreshed'; session: Session }
  | { type: 'messages_refreshed'; messages: Message[] }
  | { type: 'turns_refreshed'; turns: TurnRecord[]; startedEpoch?: number }
  | { type: 'server_frame'; frame: ServerFrame }
  | { type: 'connection_changed'; connection: ConnectionState }
  | { type: 'message_sent' }
  | { type: 'send_failed'; message: string }
  | { type: 'cancel_requested' }
  | { type: 'action_error'; message: string }
  | { type: 'clear_action_error' }
  | { type: 'approve_started'; planId: string }
  | { type: 'approve_succeeded'; session: Session }
  | { type: 'approve_settled' }
  | { type: 'approve_failed'; message: string; keepPending?: boolean }
  | { type: 'publish_started' }
  | { type: 'publish_succeeded'; session: Session }
  | { type: 'publish_settled' }
  | { type: 'publish_failed'; message: string }
  | { type: 'fatal_error'; message: string }
  | { type: 'clear_deletion' }
  | { type: 'toggle_activity_panel'; turnId?: string }
  | { type: 'toggle_activity_item'; itemId: string; turnId?: string };

const MAX_FINISHED_TURNS = 20;
const TRUNCATION_MARKER = '…[truncated]';

function codePointLength(value: string): number {
  return Array.from(value).length;
}

function truncateThinkingText(value: string): string {
  const characters = Array.from(value);
  if (characters.length <= ThinkingMaxCodePoints) return value;
  const marker = Array.from(TRUNCATION_MARKER);
  return (
    characters
      .slice(0, Math.max(0, ThinkingMaxCodePoints - marker.length))
      .join('') + TRUNCATION_MARKER
  );
}

function isThinkingFrozenText(text: string): boolean {
  return codePointLength(text) >= ThinkingMaxCodePoints;
}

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
): Record<string, TurnProgressState> {
  const unpinnedTurnIds = progressTurnOrder.filter((turnId) => {
    const entry = progressByTurn[turnId];
    return entry !== undefined && entry.userMessageId === null;
  });
  if (unpinnedTurnIds.length === 0) return progressByTurn;
  const usedIds = assignedUserMessageIds(progressByTurn);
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

function effectiveMessageTurnId(
  state: Pick<ChatState, 'messageTurnByMessageId'>,
  message: Message,
): string | null {
  return (
    messageTurnId(message) ?? state.messageTurnByMessageId[message.id] ?? null
  );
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
    const latestTurnId = latestUser
      ? effectiveMessageTurnId(state, latestUser)
      : null;
    cards.push({
      key: 'placeholder:active',
      turnId: state.activeTurnId ?? latestTurnId,
      progress: null,
      placeholder: placeholderStatus,
      startedAt: latestUser ? parseTimestampMs(latestUser.created_at) : null,
      userMessageId: latestUser?.id ?? null,
    });
  }
  return cards;
}

export function planForTurn(state: ChatState, turnId: string): Plan | null {
  return state.turnMeta[turnId]?.plan ?? null;
}

export function activityForTurn(
  state: ChatState,
  turnId: string,
): TurnActivity | null {
  return state.activitiesByTurn[turnId] ?? null;
}

export function pendingPlan(state: ChatState): Plan | null {
  for (let index = state.turnOrder.length - 1; index >= 0; index -= 1) {
    const turnId = state.turnOrder[index];
    if (!turnId) continue;
    const plan = state.turnMeta[turnId]?.plan;
    if (plan?.status === 'pending') return plan;
  }
  for (const meta of Object.values(state.turnMeta)) {
    if (meta.plan?.status === 'pending') return meta.plan;
  }
  return null;
}

export function createInitialChatState(): ChatState {
  return {
    session: null,
    messages: [],
    activeTurnId: null,
    streamingByTurn: {},
    activity: null,
    activitiesByTurn: {},
    turnMeta: {},
    turnOrder: [],
    messageTurnByMessageId: {},
    frameEpoch: 0,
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
    publishSeq: 0,
    completedTurnAfterPublish: false,
    planApprovePending: null,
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
    current.created_at === message.created_at &&
    current.turn_id === message.turn_id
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
    status === 'awaiting_plan' ||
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
  const prevPublishedAt = state.session?.published_at ?? null;
  const nextPublishedAt = session.published_at;
  const publishUpdated =
    state.session !== null &&
    nextPublishedAt !== null &&
    nextPublishedAt !== prevPublishedAt;
  const completedTurnAfterPublish =
    publishUpdated || nextPublishedAt === null || session.published_url === null
      ? false
      : state.completedTurnAfterPublish;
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
    publishSeq: publishUpdated ? state.publishSeq + 1 : state.publishSeq,
    completedTurnAfterPublish,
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
    activitiesByTurn: {},
    turnMeta: {},
    turnOrder: [],
    messageTurnByMessageId: {},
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
    publishSeq: 0,
    completedTurnAfterPublish: false,
    planApprovePending: null,
    pendingSend: false,
    cancelRequested: false,
  };
}

function createActivity(
  turnId: string,
  source: TurnActivitySource,
): TurnActivity {
  return {
    turnId,
    items: [],
    panelOverride: null,
    finished: false,
    finishReason: null,
    truncated: false,
    source,
  };
}

function thinkingItemId(step: number): string {
  return `thinking:${step}`;
}

function toolItemId(callId: string): string {
  return `tool:${callId}`;
}

// Control meta-tools are never rendered as Technical details rows, even if a
// stray tool_call/tool_result frame or persisted history item reaches the
// client.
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

function addTurnOrder(turnOrder: string[], turnId: string): string[] {
  return turnOrder.includes(turnId) ? turnOrder : [...turnOrder, turnId];
}

function commitTurnActivity(
  state: ChatState,
  turnId: string,
  activity: TurnActivity,
  epoch: number,
): ChatState {
  const meta = state.turnMeta[turnId] ?? createTurnMeta();
  return {
    ...state,
    activitiesByTurn: { ...state.activitiesByTurn, [turnId]: activity },
    activity,
    turnMeta: {
      ...state.turnMeta,
      [turnId]: {
        ...meta,
        status: meta.status ?? 'running',
        metaEpoch: epoch,
        activityEpoch: epoch,
      },
    },
    turnOrder: addTurnOrder(state.turnOrder, turnId),
  };
}

function ensureActivityTurn(
  state: ChatState,
  turnId: string,
): { state: ChatState; activity: TurnActivity } | null {
  if (state.finishedTurnIds.includes(turnId)) return null;
  const meta = state.turnMeta[turnId];
  if (
    meta?.status !== null &&
    meta?.status !== undefined &&
    meta.status !== 'running'
  ) {
    return null;
  }
  const existingTurn = state.activitiesByTurn[turnId];
  if (existingTurn?.finished) return null;

  let activeTurnId = state.activeTurnId;
  if (activeTurnId !== null) {
    if (activeTurnId !== turnId) return null;
  } else {
    const status = state.session?.status;
    if (status !== 'generating' && status !== 'queued') return null;
    activeTurnId = turnId;
  }

  const activity = existingTurn ?? createActivity(turnId, 'live');
  return {
    state:
      state.activeTurnId === activeTurnId ? state : { ...state, activeTurnId },
    activity,
  };
}

interface PersistedActivityConversion {
  items: ActivityItem[];
}

function convertPersistedActivityItems(
  rawItems: PersistedActivityItem[],
): PersistedActivityConversion {
  const items: ActivityItem[] = [];
  for (const item of rawItems) {
    if (item.kind === 'thinking') {
      const index = items.findIndex(
        (existing) =>
          existing.kind === 'thinking' && existing.step === item.step,
      );
      if (index === -1) {
        const text = truncateThinkingText(item.text);
        items.push({
          kind: 'thinking',
          id: thinkingItemId(item.step),
          step: item.step,
          text,
          status: 'ended',
          manualExpanded: null,
          frozen: isThinkingFrozenText(text),
        });
      } else {
        const current = items[index];
        if (current?.kind === 'thinking') {
          const combined = truncateThinkingText(current.text + item.text);
          items[index] = {
            ...current,
            text: combined,
            frozen: current.frozen || isThinkingFrozenText(combined),
          };
        }
      }
      continue;
    }
    if (isHiddenControlTool(item.name)) continue;
    const index = items.findIndex(
      (existing) =>
        existing.kind === 'tool' && existing.callId === item.call_id,
    );
    if (item.kind === 'tool_call') {
      const displayName = item.name.trim() === '' ? 'unknown' : item.name;
      if (index === -1) {
        items.push({
          kind: 'tool',
          id: toolItemId(item.call_id),
          callId: item.call_id,
          step: item.step,
          name: displayName,
          arguments: item.arguments,
          status: 'truncated',
          isError: false,
          summary: '',
          manualExpanded: null,
        });
      } else {
        const current = items[index];
        if (current?.kind === 'tool') {
          items[index] = {
            ...current,
            step: item.step,
            name: item.name.trim() === '' ? current.name : item.name,
            arguments: item.arguments,
          };
        }
      }
      continue;
    }
    // tool_result
    const status: ToolActivityStatus = item.is_error ? 'error' : 'completed';
    const displayName = item.name.trim() === '' ? 'unknown' : item.name;
    if (index === -1) {
      items.push({
        kind: 'tool',
        id: toolItemId(item.call_id),
        callId: item.call_id,
        step: item.step,
        name: displayName,
        arguments: '',
        status,
        isError: item.is_error,
        summary: item.summary,
        manualExpanded: null,
      });
    } else {
      const current = items[index];
      if (current?.kind === 'tool') {
        items[index] = {
          ...current,
          step: item.step,
          name: current.name === 'unknown' ? displayName : current.name,
          status,
          isError: item.is_error,
          summary: item.summary,
        };
      }
    }
  }
  return { items };
}

function activityFromPersisted(
  turnId: string,
  rawItems: PersistedActivityItem[],
  options: {
    truncated: boolean;
    finished: boolean;
    finishReason: TurnFinishReason | null;
    source: TurnActivitySource;
    existing?: TurnActivity | null;
    preserveOverrides: boolean;
  },
): TurnActivity {
  const { items } = convertPersistedActivityItems(rawItems);
  const existing = options.existing ?? null;
  const existingItems = existing?.items ?? [];
  const withOverrides = options.preserveOverrides
    ? items.map((item) => {
        const previous = existingItems.find(
          (candidate) =>
            candidate.id === item.id && candidate.kind === item.kind,
        );
        return previous
          ? { ...item, manualExpanded: previous.manualExpanded }
          : item;
      })
    : items;
  return {
    turnId,
    items: withOverrides,
    panelOverride: options.preserveOverrides
      ? (existing?.panelOverride ?? null)
      : null,
    finished: options.finished,
    finishReason: options.finishReason,
    truncated: options.truncated,
    source: options.source,
  };
}

function applyThinkingDeltaFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'thinking_delta' }>,
): ChatState {
  const ensured = ensureActivityTurn(state, frame.turn_id);
  if (!ensured) return state;
  const epoch = state.frameEpoch + 1;
  const activity = ensured.activity;
  const index = activity.items.findIndex(
    (item) => item.kind === 'thinking' && item.step === frame.step,
  );
  const current = index === -1 ? undefined : activity.items[index];
  if (current?.kind === 'thinking' && current.frozen) {
    return ensured.state;
  }
  let items: ActivityItem[];
  let truncated = activity.truncated;
  if (index === -1) {
    let text = frame.text;
    let frozen = false;
    if (codePointLength(text) > ThinkingMaxCodePoints) {
      text = truncateThinkingText(text);
      frozen = true;
      truncated = true;
    }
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
        text,
        status: 'streaming',
        manualExpanded: null,
        frozen,
      },
    ];
  } else {
    items = activity.items.map((item, itemIndex) => {
      if (itemIndex === index && item?.kind === 'thinking') {
        const combined = item.text + frame.text;
        let text = combined;
        let frozen = item.frozen;
        if (codePointLength(combined) > ThinkingMaxCodePoints) {
          text = truncateThinkingText(combined);
          frozen = true;
          truncated = true;
        }
        return {
          ...item,
          text,
          status: 'streaming' as const,
          frozen,
        };
      }
      if (item.kind === 'thinking' && item.status === 'streaming') {
        return { ...item, status: 'ended' as const };
      }
      return item;
    });
  }
  return commitTurnActivity(
    ensured.state,
    frame.turn_id,
    { ...activity, items, truncated },
    epoch,
  );
}

function applyThinkingEndFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'thinking_end' }>,
): ChatState {
  const ensured = ensureActivityTurn(state, frame.turn_id);
  if (!ensured) return state;
  const epoch = state.frameEpoch + 1;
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
  return commitTurnActivity(
    ensured.state,
    frame.turn_id,
    { ...activity, items },
    epoch,
  );
}

function applyToolCallFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'tool_call' }>,
): ChatState {
  if (isHiddenControlTool(frame.name)) return state;
  const ensured = ensureActivityTurn(state, frame.turn_id);
  if (!ensured) return state;
  const epoch = state.frameEpoch + 1;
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
  return commitTurnActivity(
    ensured.state,
    frame.turn_id,
    { ...activity, items },
    epoch,
  );
}

function applyToolResultFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'tool_result' }>,
): ChatState {
  if (isHiddenControlTool(frame.name)) return state;
  const ensured = ensureActivityTurn(state, frame.turn_id);
  if (!ensured) return state;
  const epoch = state.frameEpoch + 1;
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
  return commitTurnActivity(
    ensured.state,
    frame.turn_id,
    { ...activity, items },
    epoch,
  );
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
  const epoch = state.frameEpoch + 1;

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
  const existingMeta = state.turnMeta[frame.turn_id] ?? createTurnMeta();
  const meta: TurnMeta = {
    ...existingMeta,
    status: existingMeta.status ?? 'running',
    metaEpoch: epoch,
    progressEpoch: epoch,
  };
  const turnMeta = { ...state.turnMeta, [frame.turn_id]: meta };
  const turnOrder = addTurnOrder(state.turnOrder, frame.turn_id);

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
      turnMeta,
      turnOrder,
    };
  }

  const progressTurnOrder = existing
    ? state.progressTurnOrder
    : [...state.progressTurnOrder, frame.turn_id];
  return {
    ...state,
    progressByTurn: { ...state.progressByTurn, [frame.turn_id]: entry },
    progressTurnOrder,
    turnMeta,
    turnOrder,
  };
}

function applyPlanFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'plan' }>,
): ChatState {
  if (state.sessionDeleted) return state;
  if (!state.session || state.session.id !== frame.session_id) return state;
  const turnId = frame.turn_id;
  const epoch = state.frameEpoch + 1;
  const meta = state.turnMeta[turnId] ?? null;
  if (meta?.plan && meta.plan.plan_id === frame.plan.plan_id) {
    // A plan is immutable after approval/supersession; ignore stale pending
    // replays of an already-decided plan.
    if (meta.plan.status !== 'pending' && frame.plan.status === 'pending') {
      return state;
    }
    if (
      meta.plan.status !== 'pending' &&
      frame.plan.status !== meta.plan.status
    ) {
      return state;
    }
  }
  const currentMeta = meta ?? createTurnMeta();
  const nextMeta: TurnMeta = {
    ...currentMeta,
    kind: currentMeta.kind ?? 'planning',
    plan: frame.plan,
    planEpoch: epoch,
    metaEpoch: epoch,
  };
  return {
    ...state,
    turnMeta: { ...state.turnMeta, [turnId]: nextMeta },
    turnOrder: addTurnOrder(state.turnOrder, turnId),
  };
}

function applyActivitySnapshotFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'activity_snapshot' }>,
): ChatState {
  if (state.sessionDeleted) return state;
  if (!state.session || state.session.id !== frame.session_id) return state;
  if (state.finishedTurnIds.includes(frame.turn_id)) return state;
  const meta = state.turnMeta[frame.turn_id];
  if (meta?.status && meta.status !== 'running') return state;
  if (state.activeTurnId !== null && state.activeTurnId !== frame.turn_id) {
    return state;
  }
  const sessionActive = isTurnStatus(state.session.status);
  if (
    !sessionActive &&
    !state.progressReplayPending &&
    state.activeTurnId !== frame.turn_id
  ) {
    return state;
  }
  const epoch = state.frameEpoch + 1;
  const activity = activityFromPersisted(frame.turn_id, frame.activity, {
    truncated: frame.truncated,
    finished: false,
    finishReason: null,
    source: 'snapshot',
    preserveOverrides: false,
  });
  const currentMeta = meta ?? createTurnMeta();
  const nextMeta: TurnMeta = {
    ...currentMeta,
    status: currentMeta.status ?? 'running',
    activityEpoch: epoch,
    snapshotEpoch: epoch,
  };
  return {
    ...state,
    activeTurnId: frame.turn_id,
    activitiesByTurn: { ...state.activitiesByTurn, [frame.turn_id]: activity },
    activity,
    turnMeta: { ...state.turnMeta, [frame.turn_id]: nextMeta },
    turnOrder: addTurnOrder(state.turnOrder, frame.turn_id),
  };
}

function applyUserMessageFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'user_message' }>,
): ChatState {
  if (state.sessionDeleted) return state;
  const epoch = state.frameEpoch + 1;
  // Only one turn can be active per session. Drop transient live rows from a
  // previous unfinished turn (history/persisted rows stay).
  const activitiesByTurn: Record<string, TurnActivity> = {};
  for (const [turnId, activity] of Object.entries(state.activitiesByTurn)) {
    if (turnId === frame.turn_id) {
      activitiesByTurn[turnId] = activity;
      continue;
    }
    if (activity.source === 'live' && !activity.finished) continue;
    activitiesByTurn[turnId] = activity;
  }
  const existingActivity = activitiesByTurn[frame.turn_id] ?? null;

  const pinnedProgressByTurn = pinUnassignedProgressEntries(
    state.progressByTurn,
    state.progressTurnOrder,
    state.messages,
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
  const existingMeta = state.turnMeta[frame.turn_id] ?? createTurnMeta();
  const inferredKind: TurnKind = frame.message.content.startsWith(
    'Approve plan: ',
  )
    ? 'execution'
    : 'planning';
  const kind: TurnKind = frame.turn_kind ?? existingMeta.kind ?? inferredKind;
  const meta: TurnMeta = {
    ...existingMeta,
    kind,
    status: 'running',
    metaEpoch: epoch,
  };

  return {
    ...state,
    messages: upsertMessage(state.messages, frame.message),
    messageTurnByMessageId: {
      ...state.messageTurnByMessageId,
      [frame.message.id]: frame.turn_id,
    },
    activeTurnId: frame.turn_id,
    streamingByTurn: {},
    activity: existingActivity,
    activitiesByTurn,
    turnMeta: { ...state.turnMeta, [frame.turn_id]: meta },
    turnOrder: addTurnOrder(state.turnOrder, frame.turn_id),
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
  const currentTurnActivity = state.activitiesByTurn[turnId] ?? null;
  let activitiesByTurn = state.activitiesByTurn;
  let activity = state.activity;
  if (currentTurnActivity !== null) {
    const ended = endStreamingThinking(currentTurnActivity);
    if (ended !== currentTurnActivity) {
      activitiesByTurn = { ...activitiesByTurn, [turnId]: ended };
      activity = ended;
    }
  } else if (state.activity !== null && state.activity.turnId === turnId) {
    const ended = endStreamingThinking(state.activity);
    if (ended !== state.activity) {
      activitiesByTurn = { ...activitiesByTurn, [turnId]: ended };
      activity = ended;
    }
  }
  return {
    ...state,
    activeTurnId,
    streamingByTurn: {
      ...state.streamingByTurn,
      [turnId]: previous + text,
    },
    activitiesByTurn,
    activity,
  };
}

function applyAssistantMessageFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'assistant_message' }>,
): ChatState {
  const currentTurnActivity = state.activitiesByTurn[frame.turn_id] ?? null;
  let activitiesByTurn = state.activitiesByTurn;
  let activity = state.activity;
  if (currentTurnActivity !== null) {
    const ended = endStreamingThinking(currentTurnActivity);
    if (ended !== currentTurnActivity) {
      activitiesByTurn = { ...activitiesByTurn, [frame.turn_id]: ended };
      if (state.activity?.turnId === frame.turn_id) activity = ended;
    }
  } else if (state.activity?.turnId === frame.turn_id) {
    const ended = endStreamingThinking(state.activity);
    if (ended !== state.activity) {
      activitiesByTurn = { ...activitiesByTurn, [frame.turn_id]: ended };
      activity = ended;
    }
  }
  return {
    ...state,
    messages: upsertMessage(state.messages, frame.message),
    messageTurnByMessageId: {
      ...state.messageTurnByMessageId,
      [frame.message.id]: frame.turn_id,
    },
    streamingByTurn: removeStreaming(state.streamingByTurn, frame.turn_id),
    activitiesByTurn,
    activity,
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

function turnStatusForFinishReason(finishReason: TurnFinishReason): TurnStatus {
  switch (finishReason) {
    case 'completed':
      return 'completed';
    case 'cancelled':
      return 'cancelled';
    case 'error':
      return 'error';
  }
}

function finishReasonForTurnStatus(
  status: TurnStatus,
): TurnFinishReason | null {
  if (status === 'completed') return 'completed';
  if (status === 'cancelled') return 'cancelled';
  if (status === 'error') return 'error';
  return null;
}

function finishReasonForProgressStatus(
  status: Exclude<ProgressStatus, 'running'>,
): TurnFinishReason {
  return status === 'done' ? 'completed' : status;
}

function applyTurnFinishedFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'turn_finished' }>,
): ChatState {
  if (state.activeTurnId !== null && state.activeTurnId !== frame.turn_id) {
    return state;
  }
  const epoch = state.frameEpoch + 1;
  const turnStatus = turnStatusForFinishReason(frame.finish_reason);

  const finishedTurnIds = [
    ...state.finishedTurnIds.filter((id) => id !== frame.turn_id),
    frame.turn_id,
  ].slice(-MAX_FINISHED_TURNS);

  let activitiesByTurn = state.activitiesByTurn;
  let activity = state.activity;
  const currentTurnActivity = state.activitiesByTurn[frame.turn_id] ?? null;
  if (currentTurnActivity !== null && !currentTurnActivity.finished) {
    const finished: TurnActivity = {
      ...endStreamingThinking(currentTurnActivity),
      finished: true,
      finishReason: frame.finish_reason,
      source:
        currentTurnActivity.source === 'live'
          ? 'live'
          : currentTurnActivity.source,
    };
    activitiesByTurn = { ...activitiesByTurn, [frame.turn_id]: finished };
    if (state.activity?.turnId === frame.turn_id || state.activity === null) {
      activity = finished;
    }
  } else if (
    state.activity !== null &&
    state.activity.turnId === frame.turn_id &&
    !state.activity.finished
  ) {
    const finished: TurnActivity = {
      ...endStreamingThinking(state.activity),
      finished: true,
      finishReason: frame.finish_reason,
    };
    activitiesByTurn = { ...activitiesByTurn, [frame.turn_id]: finished };
    activity = finished;
  }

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

  const existingMeta = state.turnMeta[frame.turn_id] ?? createTurnMeta();
  const meta: TurnMeta = {
    ...existingMeta,
    kind: frame.turn_kind ?? existingMeta.kind,
    status: turnStatus,
    metaEpoch: epoch,
    progressEpoch: epoch,
    activityEpoch: epoch,
  };

  const effectiveKind = frame.turn_kind ?? existingMeta.kind;
  const isPublishedSession =
    state.session !== null &&
    state.session.published_url !== null &&
    state.session.published_at !== null;
  const markUnpublishedChanges =
    frame.finish_reason === 'completed' &&
    effectiveKind !== 'planning' &&
    isPublishedSession;

  const base: ChatState = {
    ...state,
    finishedTurnIds,
    activeTurnId: null,
    streamingByTurn: removeStreaming(state.streamingByTurn, frame.turn_id),
    activitiesByTurn,
    activity,
    turnMeta: { ...state.turnMeta, [frame.turn_id]: meta },
    turnOrder: addTurnOrder(state.turnOrder, frame.turn_id),
    progressByTurn,
    progressReplayPending: false,
    completedTurnAfterPublish:
      markUnpublishedChanges || state.completedTurnAfterPublish,
    pendingSend: false,
    cancelRequested: false,
  };

  if (frame.finish_reason !== 'error') return base;

  const message =
    frame.error?.message.trim() ||
    (frame.error?.code === SESSION_TOKEN_LIMIT_REACHED_CODE
      ? SESSION_TOKEN_LIMIT_REACHED_MESSAGE
      : frame.error?.code === USER_TOKEN_LIMIT_REACHED_CODE
        ? USER_TOKEN_LIMIT_REACHED_MESSAGE
        : messageForErrorCode(
            frame.error?.code,
            'The turn failed. Please try again.',
          ));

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
    publishSeq: state.publishSeq + 1,
    completedTurnAfterPublish: false,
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

function removeTransientLiveActivities(
  activitiesByTurn: Record<string, TurnActivity>,
): Record<string, TurnActivity> {
  let changed = false;
  const next: Record<string, TurnActivity> = {};
  for (const [turnId, activity] of Object.entries(activitiesByTurn)) {
    if (activity.source === 'live' && !activity.finished) {
      changed = true;
      continue;
    }
    next[turnId] = activity;
  }
  return changed ? next : activitiesByTurn;
}

function applyReadyFrame(
  state: ChatState,
  frame: Extract<ServerFrame, { type: 'ready' }>,
): ChatState {
  if (state.sessionDeleted) return state;
  if (state.session && state.session.id !== frame.session.id) return state;
  const active = isTurnStatus(frame.session.status);
  const pruned = active ? null : pruneProgressState(state);
  const activitiesByTurn = removeTransientLiveActivities(
    state.activitiesByTurn,
  );
  const activity =
    state.activity !== null &&
    state.activity.source === 'live' &&
    !state.activity.finished
      ? null
      : state.activity;
  const prevPublishedAt = state.session?.published_at ?? null;
  const nextPublishedAt = frame.session.published_at;
  const publishUpdated =
    state.session !== null &&
    nextPublishedAt !== null &&
    nextPublishedAt !== prevPublishedAt;
  const completedTurnAfterPublish =
    publishUpdated ||
    nextPublishedAt === null ||
    frame.session.published_url === null
      ? false
      : state.completedTurnAfterPublish;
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
    activity,
    activitiesByTurn,
    progressByTurn: pruned ? pruned.progressByTurn : state.progressByTurn,
    progressTurnOrder: pruned
      ? pruned.progressTurnOrder
      : state.progressTurnOrder,
    progressReplayPending: active,
    publishSeq: publishUpdated ? state.publishSeq + 1 : state.publishSeq,
    completedTurnAfterPublish,
    pendingSend: false,
    cancelRequested: false,
  };
}

function normalizePersistedProgress(
  progress: ProgressSnapshot,
  turnStatus: TurnStatus,
): ProgressSnapshot {
  if (turnStatus === 'running') return progress;
  if (progress.status !== 'running') return progress;
  const terminal = progressStatusForFinishReason(
    finishReasonForTurnStatus(turnStatus) ?? 'completed',
  );
  return { ...progress, status: terminal };
}

function findTurnUserMessage(
  messages: Message[],
  turnId: string,
  messageTurnByMessageId: Record<string, string>,
): Message | null {
  for (const message of messages) {
    if (message.role !== 'user') continue;
    if (
      effectiveMessageTurnId({ messageTurnByMessageId }, message) === turnId
    ) {
      return message;
    }
  }
  return null;
}

function syncMessageTurnMappings(state: ChatState): ChatState {
  let messageTurnByMessageId = state.messageTurnByMessageId;
  let mappingChanged = false;
  for (const message of state.messages) {
    const turnId = messageTurnId(message);
    if (turnId && messageTurnByMessageId[message.id] !== turnId) {
      if (!mappingChanged) {
        messageTurnByMessageId = { ...messageTurnByMessageId };
        mappingChanged = true;
      }
      messageTurnByMessageId[message.id] = turnId;
    }
  }
  let progressByTurn = state.progressByTurn;
  for (const [turnId, entry] of Object.entries(progressByTurn)) {
    if (entry.userMessageId !== null) continue;
    const userMessage = findTurnUserMessage(
      state.messages,
      turnId,
      messageTurnByMessageId,
    );
    if (!userMessage) continue;
    if (progressByTurn === state.progressByTurn) {
      progressByTurn = { ...progressByTurn };
    }
    progressByTurn[turnId] = { ...entry, userMessageId: userMessage.id };
  }
  const pinned = pinUnassignedProgressEntries(
    progressByTurn,
    state.progressTurnOrder,
    state.messages,
  );
  if (
    !mappingChanged &&
    progressByTurn === state.progressByTurn &&
    pinned === progressByTurn
  ) {
    return state;
  }
  return {
    ...state,
    messageTurnByMessageId,
    progressByTurn: pinned,
  };
}

function hydrateTurns(
  state: ChatState,
  turns: TurnRecord[],
  startedEpoch: number,
): ChatState {
  if (state.sessionDeleted || turns.length === 0) return state;
  let turnMeta = state.turnMeta;
  let activitiesByTurn = state.activitiesByTurn;
  let progressByTurn = state.progressByTurn;
  let progressTurnOrder = state.progressTurnOrder;
  let messageTurnByMessageId = state.messageTurnByMessageId;
  let changed = false;

  for (const turn of turns) {
    const turnId = turn.turn_id;
    const existingMeta = turnMeta[turnId] ?? createTurnMeta();
    const existingProgress = progressByTurn[turnId];
    const existingActivity = activitiesByTurn[turnId] ?? null;

    const metaEpochOk = existingMeta.metaEpoch <= startedEpoch;
    const planEpochOk = existingMeta.planEpoch <= startedEpoch;
    const progressEpochOk = existingMeta.progressEpoch <= startedEpoch;
    const activityEpochOk =
      existingMeta.activityEpoch <= startedEpoch &&
      existingMeta.snapshotEpoch <= startedEpoch;

    const kind = metaEpochOk ? turn.kind : existingMeta.kind;
    const status = metaEpochOk ? turn.status : existingMeta.status;
    const plan = planEpochOk ? turn.plan : existingMeta.plan;

    const nextMeta: TurnMeta = {
      ...existingMeta,
      kind: kind ?? existingMeta.kind,
      status: status ?? existingMeta.status,
      plan,
    };
    if (
      nextMeta.kind !== existingMeta.kind ||
      nextMeta.status !== existingMeta.status ||
      nextMeta.plan !== existingMeta.plan
    ) {
      if (turnMeta === state.turnMeta) turnMeta = { ...turnMeta };
      turnMeta[turnId] = nextMeta;
      changed = true;
    }

    if (progressEpochOk && turn.progress !== null) {
      const normalizedProgress = normalizePersistedProgress(
        turn.progress,
        turn.status,
      );
      const turnFinished = turn.status !== 'running';
      const progressStopped = normalizedProgress.status !== 'running';
      const closed = turnFinished || progressStopped;
      const finishReason = turnFinished
        ? finishReasonForTurnStatus(turn.status)
        : progressStopped
          ? finishReasonForProgressStatus(
              normalizedProgress.status as Exclude<ProgressStatus, 'running'>,
            )
          : null;
      const userMessage = findTurnUserMessage(
        state.messages,
        turnId,
        messageTurnByMessageId,
      );
      if (
        userMessage &&
        messageTurnByMessageId[userMessage.id] === undefined &&
        messageTurnId(userMessage) === turnId
      ) {
        // The message may carry the turn id directly; keep a mapping too.
        messageTurnByMessageId = {
          ...messageTurnByMessageId,
          [userMessage.id]: turnId,
        };
      }
      const startedAt =
        existingProgress?.startedAt ??
        (userMessage ? parseTimestampMs(userMessage.created_at) : null) ??
        parseTimestampMs(turn.created_at) ??
        parseTimestampMs(normalizedProgress.updated_at) ??
        Date.now();
      const entry: TurnProgressState = {
        turnId,
        userMessageId:
          existingProgress?.userMessageId ?? userMessage?.id ?? null,
        progress: normalizedProgress,
        lastSeq: existingProgress?.lastSeq ?? 0,
        closed,
        finishReason,
        startedAt,
      };
      if (progressByTurn === state.progressByTurn) {
        progressByTurn = { ...progressByTurn };
      }
      progressByTurn[turnId] = entry;
      if (!progressTurnOrder.includes(turnId)) {
        progressTurnOrder = [...progressTurnOrder, turnId];
      }
      changed = true;
    }

    if (activityEpochOk) {
      const turnFinished = turn.status !== 'running';
      const finishReason = turnFinished
        ? finishReasonForTurnStatus(turn.status)
        : null;
      const shouldRemoveEmpty =
        turnFinished && turn.activity.length === 0 && existingActivity !== null;
      if (shouldRemoveEmpty) {
        if (activitiesByTurn === state.activitiesByTurn) {
          activitiesByTurn = { ...activitiesByTurn };
        }
        delete activitiesByTurn[turnId];
        changed = true;
      } else if (turn.activity.length > 0 || existingActivity === null) {
        if (turn.activity.length === 0 && existingActivity === null) {
          // Legacy/empty history fabricates nothing.
        } else {
          const activity = activityFromPersisted(turnId, turn.activity, {
            truncated: turn.truncated,
            finished: turnFinished,
            finishReason,
            source: 'history',
            existing: existingActivity,
            preserveOverrides: true,
          });
          if (activitiesByTurn === state.activitiesByTurn) {
            activitiesByTurn = { ...activitiesByTurn };
          }
          activitiesByTurn[turnId] = activity;
          changed = true;
        }
      }
    }
  }

  if (!changed) return state;

  const incomingIds = turns.map((turn) => turn.turn_id);
  const incomingSet = new Set(incomingIds);
  const turnOrder = [
    ...incomingIds,
    ...state.turnOrder.filter((turnId) => !incomingSet.has(turnId)),
  ];

  let nextState: ChatState = {
    ...state,
    turnMeta,
    turnOrder,
    activitiesByTurn,
    progressByTurn,
    progressTurnOrder,
    messageTurnByMessageId,
  };
  nextState = syncMessageTurnMappings(nextState);
  return nextState;
}

export function applyServerFrame(
  state: ChatState,
  frame: ServerFrame,
): ChatState {
  if (state.sessionDeleted) return state;
  const next = applyServerFrameInner(state, frame);
  if (next === state) return state;
  return { ...next, frameEpoch: state.frameEpoch + 1 };
}

function applyServerFrameInner(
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
    case 'plan':
      return applyPlanFrame(state, frame);
    case 'activity_snapshot':
      return applyActivitySnapshotFrame(state, frame);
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
    case 'asset_updated':
    case 'asset_deleted':
      return state;
    case 'error':
      return applyErrorFrame(state, frame);
  }
}

function clearTurnStateOnReset(): Pick<
  ChatState,
  | 'activeTurnId'
  | 'streamingByTurn'
  | 'activity'
  | 'activitiesByTurn'
  | 'turnMeta'
  | 'turnOrder'
  | 'messageTurnByMessageId'
  | 'progressByTurn'
  | 'progressTurnOrder'
  | 'progressReplayPending'
  | 'planApprovePending'
> {
  return {
    activeTurnId: null,
    streamingByTurn: {},
    activity: null,
    activitiesByTurn: {},
    turnMeta: {},
    turnOrder: [],
    messageTurnByMessageId: {},
    progressByTurn: {},
    progressTurnOrder: [],
    progressReplayPending: false,
    planApprovePending: null,
  };
}

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case 'load_started': {
      const activitiesByTurn = removeTransientLiveActivities(
        state.activitiesByTurn,
      );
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
        activeTurnId: null,
        streamingByTurn: {},
        activity: null,
        activitiesByTurn,
        progressReplayPending: false,
        planApprovePending: null,
        pendingSend: false,
        cancelRequested: false,
      };
    }
    case 'load_succeeded': {
      const loaded: ChatState = {
        ...state,
        session: action.session,
        messages: action.messages,
        deletion: null,
        sessionDeleted: false,
        loading: false,
        loadError: null,
        fatalError: null,
        progressReplayPending: false,
        completedTurnAfterPublish: false,
      };
      const synced = syncMessageTurnMappings(loaded);
      return hydrateTurns(synced, action.turns ?? [], state.frameEpoch);
    }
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
      return syncMessageTurnMappings({ ...state, messages });
    }
    case 'turns_refreshed':
      return hydrateTurns(
        state,
        action.turns,
        action.startedEpoch ?? state.frameEpoch,
      );
    case 'clear_deletion':
      return state.deletion === null ? state : { ...state, deletion: null };
    case 'server_frame':
      return applyServerFrame(state, action.frame);
    case 'connection_changed':
      if (
        action.connection === 'reconnecting' ||
        action.connection === 'disconnected'
      ) {
        const activitiesByTurn = removeTransientLiveActivities(
          state.activitiesByTurn,
        );
        return {
          ...state,
          connection: action.connection,
          activity:
            state.activity !== null &&
            state.activity.source === 'live' &&
            !state.activity.finished
              ? null
              : state.activity,
          activitiesByTurn,
          deletion: null,
        };
      }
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
    case 'approve_started':
      return {
        ...state,
        planApprovePending: action.planId,
        actionError: null,
      };
    case 'approve_succeeded': {
      const base = applySessionSnapshot(state, action.session);
      return {
        ...base,
        planApprovePending: null,
        actionError: null,
      };
    }
    case 'approve_settled':
      return { ...state, planApprovePending: null };
    case 'approve_failed':
      return {
        ...state,
        planApprovePending: action.keepPending
          ? state.planApprovePending
          : null,
        actionError: action.message,
      };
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
        ...clearTurnStateOnReset(),
        fatalError: action.message,
        connection: 'disconnected',
        deletion: null,
        pendingSend: false,
        cancelRequested: false,
      };
    case 'toggle_activity_panel': {
      const targetTurnId =
        action.turnId ?? state.activity?.turnId ?? state.activeTurnId;
      if (!targetTurnId) return state;
      const activity =
        state.activitiesByTurn[targetTurnId] ??
        (state.activity?.turnId === targetTurnId ? state.activity : null);
      if (!activity) return state;
      const expanded = isActivityPanelExpanded(activity);
      const updated: TurnActivity = {
        ...activity,
        panelOverride: expanded ? 'collapsed' : 'expanded',
      };
      return {
        ...state,
        activitiesByTurn: {
          ...state.activitiesByTurn,
          [targetTurnId]: updated,
        },
        activity:
          state.activity?.turnId === targetTurnId ? updated : state.activity,
      };
    }
    case 'toggle_activity_item': {
      const targetTurnId =
        action.turnId ?? state.activity?.turnId ?? state.activeTurnId;
      if (!targetTurnId) return state;
      const activity =
        state.activitiesByTurn[targetTurnId] ??
        (state.activity?.turnId === targetTurnId ? state.activity : null);
      if (!activity) return state;
      const index = activity.items.findIndex(
        (item) => item.id === action.itemId,
      );
      const current = index === -1 ? undefined : activity.items[index];
      if (!current) return state;
      const expanded = isActivityItemExpanded(current);
      const updatedItem = { ...current, manualExpanded: !expanded };
      const updated: TurnActivity = {
        ...activity,
        items: activity.items.map((item, itemIndex) =>
          itemIndex === index ? updatedItem : item,
        ),
      };
      return {
        ...state,
        activitiesByTurn: {
          ...state.activitiesByTurn,
          [targetTurnId]: updated,
        },
        activity:
          state.activity?.turnId === targetTurnId ? updated : state.activity,
      };
    }
  }
}

export function activeStreamingText(state: ChatState): string {
  if (!state.activeTurnId) return '';
  return state.streamingByTurn[state.activeTurnId] ?? '';
}
