import { isConsistentDeleteProgress } from './deletion';
import {
  type DeleteProgress,
  type DeleteStep,
  DeleteStepIds,
  isDeleteProgressStatus,
  isDeleteStepId,
  isDeleteStepStatus,
  isProgressPlanStatus,
  isProgressSource,
  isProgressStage,
  isProgressStatus,
  isSessionStatus,
  isTurnFinishReason,
  type Message,
  type ProgressPlanItem,
  type ProgressSnapshot,
  type ServerFrame,
  type Session,
  type TurnError,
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
