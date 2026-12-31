import { isConsistentDeleteProgress } from './deletion';
import { parseMediaAsset } from './media-assets';
import {
  type ActivityItem,
  type DeleteProgress,
  type DeleteStep,
  DeleteStepIds,
  isDeleteProgressStatus,
  isDeleteStepId,
  isDeleteStepStatus,
  isPlanStatus,
  isProgressPlanStatus,
  isProgressSource,
  isProgressStage,
  isProgressStatus,
  isSessionStatus,
  isTurnFinishReason,
  isTurnKind,
  isTurnRecordStatus,
  type Message,
  type Plan,
  type PlanStep,
  type ProgressPlanItem,
  type ProgressSnapshot,
  type ServerFrame,
  type Session,
  ThinkingMaxCodePoints,
  TurnActivityMaxItems,
  type TurnError,
  type TurnRecord,
} from './types';

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return isRecord(value) && !Array.isArray(value);
}

const PROGRESS_PLAN_ID_PATTERN = /^[a-z0-9][a-z0-9_-]{0,23}$/;
const ISO_UTC_PATTERN =
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$/;

function normalizePlainText(value: string): string {
  return value.trim().replace(/\s+/g, ' ');
}

function codePointLength(value: string): number {
  return Array.from(value).length;
}

function readBoundedText(
  value: unknown,
  min: number,
  max: number,
): string | null {
  if (typeof value !== 'string') return null;
  const normalized = normalizePlainText(value);
  const length = codePointLength(normalized);
  if (length < min || length > max) return null;
  return normalized;
}

function isIsoUtcTimestamp(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    ISO_UTC_PATTERN.test(value) &&
    !Number.isNaN(Date.parse(value))
  );
}

function readProgressPlan(value: unknown): ProgressPlanItem[] | null {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.length > 6) return null;
  const plan: ProgressPlanItem[] = [];
  const seenIds = new Set<string>();
  let inProgressCount = 0;
  for (const rawItem of value) {
    if (!isPlainObject(rawItem)) return null;
    if (
      typeof rawItem.id !== 'string' ||
      !PROGRESS_PLAN_ID_PATTERN.test(rawItem.id) ||
      seenIds.has(rawItem.id)
    ) {
      return null;
    }
    const label = readBoundedText(rawItem.label, 1, 60);
    if (label === null || !isProgressPlanStatus(rawItem.status)) return null;
    if (rawItem.status === 'in_progress') {
      inProgressCount += 1;
      if (inProgressCount > 1) return null;
    }
    seenIds.add(rawItem.id);
    plan.push({ id: rawItem.id, label, status: rawItem.status });
  }
  return plan;
}

function readProgressSnapshot(value: unknown): ProgressSnapshot | null {
  if (!isPlainObject(value)) return null;
  if (!isProgressStage(value.stage)) return null;
  const title = readBoundedText(value.title, 1, 80);
  if (title === null) return null;
  let detail: string | null;
  if (value.detail === undefined || value.detail === null) {
    detail = null;
  } else if (typeof value.detail === 'string') {
    const normalized = normalizePlainText(value.detail);
    if (codePointLength(normalized) > 240) return null;
    detail = normalized;
  } else {
    return null;
  }
  const plan = readProgressPlan(value.plan);
  if (plan === null) return null;
  if (
    !isProgressStatus(value.status) ||
    !isProgressSource(value.source) ||
    !isIsoUtcTimestamp(value.updated_at)
  ) {
    return null;
  }
  return {
    stage: value.stage,
    title,
    detail,
    plan,
    status: value.status,
    source: value.source,
    updated_at: value.updated_at,
  };
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}

function isInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value);
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim() !== '';
}

const PLAN_STEP_ID_PATTERN = /^[a-z0-9][a-z0-9_-]{0,23}$/;
const MAX_PLAN_TITLE = 120;
const MAX_PLAN_SUMMARY = 400;
const MAX_PLAN_STEPS = 8;
const MAX_STEP_TITLE = 80;
const MAX_STEP_DETAIL = 240;
const MAX_TOOL_CALL_ID = 256;
const MAX_TOOL_NAME = 200;
const MAX_TOOL_ARGUMENTS = 4000;
const MAX_TOOL_SUMMARY = 1000;

function readStepDetail(value: unknown): string | null | undefined {
  if (value === undefined || value === null) return null;
  if (typeof value !== 'string') return undefined;
  const normalized = normalizePlainText(value);
  if (normalized === '') return null;
  if (codePointLength(normalized) > MAX_STEP_DETAIL) return undefined;
  return normalized;
}

function readPlanStep(value: unknown): PlanStep | null {
  if (!isPlainObject(value)) return null;
  if (typeof value.id !== 'string' || !PLAN_STEP_ID_PATTERN.test(value.id)) {
    return null;
  }
  const title = readBoundedText(value.title, 1, MAX_STEP_TITLE);
  if (title === null) return null;
  const detail = readStepDetail(value.detail);
  if (detail === undefined) return null;
  return { id: value.id, title, detail };
}

export function readPlan(value: unknown): Plan | null {
  if (!isPlainObject(value)) return null;
  if (!isNonEmptyString(value.plan_id) || !isNonEmptyString(value.turn_id)) {
    return null;
  }
  const title = readBoundedText(value.title, 1, MAX_PLAN_TITLE);
  const summary = readBoundedText(value.summary, 1, MAX_PLAN_SUMMARY);
  if (title === null || summary === null) return null;
  if (
    !Array.isArray(value.steps) ||
    value.steps.length === 0 ||
    value.steps.length > MAX_PLAN_STEPS
  ) {
    return null;
  }
  const steps: PlanStep[] = [];
  const seenIds = new Set<string>();
  for (const rawStep of value.steps) {
    const step = readPlanStep(rawStep);
    if (!step || seenIds.has(step.id)) return null;
    seenIds.add(step.id);
    steps.push(step);
  }
  if (!isPlanStatus(value.status)) return null;
  if (!isIsoUtcTimestamp(value.created_at)) return null;
  let decidedAt: string | null;
  if (value.status === 'pending') {
    if (value.decided_at !== null && value.decided_at !== undefined) {
      return null;
    }
    decidedAt = null;
  } else {
    if (!isIsoUtcTimestamp(value.decided_at)) return null;
    decidedAt = value.decided_at;
  }
  return {
    plan_id: value.plan_id,
    turn_id: value.turn_id,
    title,
    summary,
    steps,
    status: value.status,
    created_at: value.created_at,
    decided_at: decidedAt,
  };
}

export function isPlan(value: unknown): value is Plan {
  return readPlan(value) !== null;
}

function readActivityItem(value: unknown): ActivityItem | null {
  if (!isPlainObject(value)) return null;
  if (!isInteger(value.step)) return null;
  switch (value.kind) {
    case 'thinking': {
      if (typeof value.text !== 'string') return null;
      if (codePointLength(value.text) > ThinkingMaxCodePoints) return null;
      return { kind: 'thinking', step: value.step, text: value.text };
    }
    case 'tool_call': {
      if (typeof value.name !== 'string') return null;
      // Empty/whitespace persisted tool names normalize to "unknown",
      // matching live frame/orphan handling and the backend fallback.
      const name = value.name.trim() === '' ? 'unknown' : value.name;
      if (
        !isNonEmptyString(value.call_id) ||
        codePointLength(value.call_id) > MAX_TOOL_CALL_ID ||
        codePointLength(name) > MAX_TOOL_NAME ||
        typeof value.arguments !== 'string' ||
        codePointLength(value.arguments) > MAX_TOOL_ARGUMENTS
      ) {
        return null;
      }
      return {
        kind: 'tool_call',
        step: value.step,
        call_id: value.call_id,
        name,
        arguments: value.arguments,
      };
    }
    case 'tool_result': {
      if (typeof value.name !== 'string') return null;
      // Persisted tool_result names use the same "unknown" fallback as live
      // frame and orphan rows so both paths validate/display consistently.
      const name = value.name.trim() === '' ? 'unknown' : value.name;
      if (
        !isNonEmptyString(value.call_id) ||
        codePointLength(value.call_id) > MAX_TOOL_CALL_ID ||
        codePointLength(name) > MAX_TOOL_NAME ||
        typeof value.is_error !== 'boolean' ||
        typeof value.summary !== 'string' ||
        codePointLength(value.summary) > MAX_TOOL_SUMMARY
      ) {
        return null;
      }
      return {
        kind: 'tool_result',
        step: value.step,
        call_id: value.call_id,
        name,
        is_error: value.is_error,
        summary: value.summary,
      };
    }
    default:
      return null;
  }
}

export function readActivityItems(value: unknown): ActivityItem[] | null {
  if (!Array.isArray(value) || value.length > TurnActivityMaxItems) {
    return null;
  }
  const items: ActivityItem[] = [];
  for (const rawItem of value) {
    const item = readActivityItem(rawItem);
    if (!item) return null;
    items.push(item);
  }
  return items;
}

export function readTurnRecord(value: unknown): TurnRecord | null {
  if (!isPlainObject(value)) return null;
  if (
    !isNonEmptyString(value.turn_id) ||
    !isTurnKind(value.kind) ||
    !isTurnRecordStatus(value.status) ||
    !isIsoUtcTimestamp(value.created_at) ||
    !isIsoUtcTimestamp(value.updated_at) ||
    typeof value.truncated !== 'boolean'
  ) {
    return null;
  }
  let plan: Plan | null = null;
  if (value.plan !== null && value.plan !== undefined) {
    const parsedPlan = readPlan(value.plan);
    if (
      !parsedPlan ||
      parsedPlan.turn_id !== value.turn_id ||
      value.kind !== 'planning'
    ) {
      return null;
    }
    plan = parsedPlan;
  }
  let progress: ProgressSnapshot | null = null;
  if (value.progress !== null && value.progress !== undefined) {
    const parsedProgress = readProgressSnapshot(value.progress);
    if (!parsedProgress) return null;
    progress = parsedProgress;
  }
  const activity = readActivityItems(value.activity);
  if (activity === null) return null;
  return {
    turn_id: value.turn_id,
    kind: value.kind,
    status: value.status,
    plan,
    progress,
    activity,
    truncated: value.truncated,
    created_at: value.created_at,
    updated_at: value.updated_at,
  };
}

export function isTurnRecord(value: unknown): value is TurnRecord {
  return readTurnRecord(value) !== null;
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
  if (
    value.turn_id !== undefined &&
    value.turn_id !== null &&
    !isNonEmptyString(value.turn_id)
  )
    return false;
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

function readDeleteStep(value: unknown): DeleteStep | null {
  if (!isRecord(value)) return null;
  if (
    !isDeleteStepId(value.id) ||
    typeof value.label !== 'string' ||
    !isDeleteStepStatus(value.status)
  ) {
    return null;
  }
  if (value.error !== undefined && typeof value.error !== 'string') {
    return null;
  }
  return {
    id: value.id,
    label: value.label,
    status: value.status,
    ...(typeof value.error === 'string' ? { error: value.error } : {}),
  };
}

function readDeleteProgress(
  value: Record<string, unknown>,
): DeleteProgress | null {
  if (
    typeof value.session_id !== 'string' ||
    !isDeleteProgressStatus(value.status) ||
    !Array.isArray(value.steps)
  ) {
    return null;
  }
  if (value.steps.length !== DeleteStepIds.length) return null;
  const steps: DeleteStep[] = [];
  for (const [index, rawStep] of value.steps.entries()) {
    const step = readDeleteStep(rawStep);
    if (!step || step.id !== DeleteStepIds[index]) return null;
    steps.push(step);
  }
  const currentStep = value.current_step;
  if (currentStep !== null && !isDeleteStepId(currentStep)) return null;
  let progress: DeleteProgress;
  if (value.error !== undefined) {
    if (!isRecord(value.error)) return null;
    if (
      !isDeleteStepId(value.error.step) ||
      typeof value.error.message !== 'string'
    ) {
      return null;
    }
    progress = {
      status: value.status,
      steps,
      current_step: currentStep,
      error: { step: value.error.step, message: value.error.message },
    };
  } else {
    progress = {
      status: value.status,
      steps,
      current_step: currentStep,
    };
  }
  return isConsistentDeleteProgress(progress) ? progress : null;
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
      if (value.turn_kind !== undefined && !isTurnKind(value.turn_kind)) {
        return null;
      }
      const frame: ServerFrame = {
        type: 'user_message',
        turn_id: value.turn_id,
        message: value.message,
        ...(value.turn_kind !== undefined
          ? { turn_kind: value.turn_kind }
          : {}),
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
    case 'thinking_delta':
      if (
        typeof value.turn_id !== 'string' ||
        !isInteger(value.step) ||
        typeof value.text !== 'string'
      ) {
        return null;
      }
      return {
        type: 'thinking_delta',
        turn_id: value.turn_id,
        step: value.step,
        text: value.text,
      };
    case 'thinking_end':
      if (typeof value.turn_id !== 'string' || !isInteger(value.step)) {
        return null;
      }
      return {
        type: 'thinking_end',
        turn_id: value.turn_id,
        step: value.step,
      };
    case 'tool_call':
      if (
        typeof value.turn_id !== 'string' ||
        !isInteger(value.step) ||
        typeof value.call_id !== 'string' ||
        typeof value.name !== 'string' ||
        typeof value.arguments !== 'string'
      ) {
        return null;
      }
      return {
        type: 'tool_call',
        turn_id: value.turn_id,
        step: value.step,
        call_id: value.call_id,
        name: value.name,
        arguments: value.arguments,
      };
    case 'tool_result':
      if (
        typeof value.turn_id !== 'string' ||
        !isInteger(value.step) ||
        typeof value.call_id !== 'string' ||
        typeof value.name !== 'string' ||
        typeof value.is_error !== 'boolean' ||
        typeof value.summary !== 'string'
      ) {
        return null;
      }
      return {
        type: 'tool_result',
        turn_id: value.turn_id,
        step: value.step,
        call_id: value.call_id,
        name: value.name,
        is_error: value.is_error,
        summary: value.summary,
      };
    case 'progress': {
      if (
        typeof value.session_id !== 'string' ||
        value.session_id.trim() === '' ||
        typeof value.turn_id !== 'string' ||
        value.turn_id.trim() === '' ||
        !isInteger(value.seq) ||
        value.seq < 1
      ) {
        return null;
      }
      const progress = readProgressSnapshot(value.progress);
      if (!progress) return null;
      return {
        type: 'progress',
        session_id: value.session_id,
        turn_id: value.turn_id,
        seq: value.seq,
        progress,
      };
    }
    case 'turn_finished': {
      if (
        typeof value.turn_id !== 'string' ||
        !isTurnFinishReason(value.finish_reason)
      ) {
        return null;
      }
      if (value.turn_kind !== undefined && !isTurnKind(value.turn_kind)) {
        return null;
      }
      const turnError = readTurnError(value.error);
      return {
        type: 'turn_finished',
        turn_id: value.turn_id,
        finish_reason: value.finish_reason,
        ...(value.turn_kind !== undefined
          ? { turn_kind: value.turn_kind }
          : {}),
        ...(turnError ? { error: turnError } : {}),
      };
    }
    case 'plan': {
      if (
        !isNonEmptyString(value.session_id) ||
        !isNonEmptyString(value.turn_id)
      ) {
        return null;
      }
      const plan = readPlan(value.plan);
      if (!plan || plan.turn_id !== value.turn_id) return null;
      return {
        type: 'plan',
        session_id: value.session_id,
        turn_id: value.turn_id,
        plan,
      };
    }
    case 'activity_snapshot': {
      if (
        !isNonEmptyString(value.session_id) ||
        !isNonEmptyString(value.turn_id) ||
        typeof value.truncated !== 'boolean'
      ) {
        return null;
      }
      const activity = readActivityItems(value.activity);
      if (activity === null) return null;
      return {
        type: 'activity_snapshot',
        session_id: value.session_id,
        turn_id: value.turn_id,
        activity,
        truncated: value.truncated,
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
    case 'delete_progress': {
      const progress = readDeleteProgress(value);
      if (!progress) return null;
      return {
        type: 'delete_progress',
        session_id: value.session_id as string,
        ...progress,
      };
    }
    case 'session_deleted':
      return typeof value.session_id === 'string'
        ? { type: 'session_deleted', session_id: value.session_id }
        : null;
    case 'asset_updated': {
      if (!isNonEmptyString(value.session_id)) return null;
      const asset = parseMediaAsset(value.asset);
      if (!asset || asset.session_id !== value.session_id) return null;
      return {
        type: 'asset_updated',
        session_id: value.session_id,
        asset,
      };
    }
    case 'asset_deleted':
      if (
        !isNonEmptyString(value.session_id) ||
        !isNonEmptyString(value.asset_id)
      ) {
        return null;
      }
      return {
        type: 'asset_deleted',
        session_id: value.session_id,
        asset_id: value.asset_id,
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
