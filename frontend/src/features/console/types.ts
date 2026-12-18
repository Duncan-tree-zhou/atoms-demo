export const SessionStatuses = [
  'idle',
  'queued',
  'generating',
  'publishing',
  'failed',
  'deleting',
  'delete_ready',
  'delete_failed',
] as const;

export type SessionStatus = (typeof SessionStatuses)[number];

export const TurnFinishReasons = ['completed', 'cancelled', 'error'] as const;

export type TurnFinishReason = (typeof TurnFinishReasons)[number];

export const DeleteStepIds = [
  'take_site_offline',
  'clean_files',
  'remove_config',
] as const;

export type DeleteStepId = (typeof DeleteStepIds)[number];

export const DeleteStepStatuses = [
  'pending',
  'active',
  'done',
  'error',
] as const;

export type DeleteStepStatus = (typeof DeleteStepStatuses)[number];

export const DeleteProgressStatuses = [
  'deleting',
  'delete_ready',
  'delete_failed',
] as const;

export type DeleteProgressStatus = (typeof DeleteProgressStatuses)[number];

export interface DeleteStep {
  id: DeleteStepId;
  label: string;
  status: DeleteStepStatus;
  error?: string;
}

export interface DeleteProgressError {
  step: DeleteStepId;
  message: string;
}

export interface DeleteProgress {
  status: DeleteProgressStatus;
  steps: DeleteStep[];
  current_step: DeleteStepId | null;
  error?: DeleteProgressError;
}

export interface Session {
  id: string;
  title: string;
  status: SessionStatus;
  published_url: string | null;
  published_at: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export type MessageRole = 'user' | 'assistant';

export interface Message {
  id: string;
  role: MessageRole;
  content: string;
  created_at: string;
}

export interface TurnError {
  code: string;
  message: string;
}

export type ServerFrame =
  | { type: 'ready'; session: Session }
  | {
      type: 'user_message';
      turn_id: string;
      message: Message;
      client_message_id?: string;
    }
  | { type: 'session'; session: Session }
  | { type: 'status'; session_id: string; status: SessionStatus }
  | { type: 'assistant_delta'; turn_id: string; text: string }
  | { type: 'thinking_delta'; turn_id: string; step: number; text: string }
  | { type: 'thinking_end'; turn_id: string; step: number }
  | {
      type: 'tool_call';
      turn_id: string;
      step: number;
      call_id: string;
      name: string;
      arguments: string;
    }
  | {
      type: 'tool_result';
      turn_id: string;
      step: number;
      call_id: string;
      name: string;
      is_error: boolean;
      summary: string;
    }
  | { type: 'assistant_message'; turn_id: string; message: Message }
  | {
      type: 'turn_finished';
      turn_id: string;
      finish_reason: TurnFinishReason;
      error?: TurnError;
    }
  | {
      type: 'published';
      session_id: string;
      published_url: string;
      published_at: string;
    }
  | ({ type: 'delete_progress'; session_id: string } & DeleteProgress)
  | { type: 'session_deleted'; session_id: string }
  | { type: 'error'; code: string; message: string };

export type ClientFrame =
  { type: 'user_message'; text: string } | { type: 'cancel' };

export function isSessionStatus(value: unknown): value is SessionStatus {
  return (
    typeof value === 'string' &&
    (SessionStatuses as readonly string[]).includes(value)
  );
}

export function isTurnFinishReason(value: unknown): value is TurnFinishReason {
  return (
    typeof value === 'string' &&
    (TurnFinishReasons as readonly string[]).includes(value)
  );
}

export function isDeleteStepId(value: unknown): value is DeleteStepId {
  return (
    typeof value === 'string' &&
    (DeleteStepIds as readonly string[]).includes(value)
  );
}

export function isDeleteStepStatus(value: unknown): value is DeleteStepStatus {
  return (
    typeof value === 'string' &&
    (DeleteStepStatuses as readonly string[]).includes(value)
  );
}

export function isDeleteProgressStatus(
  value: unknown,
): value is DeleteProgressStatus {
  return (
    typeof value === 'string' &&
    (DeleteProgressStatuses as readonly string[]).includes(value)
  );
}

export function isDeletionStatus(status: SessionStatus | undefined): boolean {
  return (
    status === 'deleting' ||
    status === 'delete_ready' ||
    status === 'delete_failed'
  );
}

export function isActiveStatus(status: SessionStatus | undefined): boolean {
  return (
    status === 'queued' ||
    status === 'generating' ||
    status === 'publishing' ||
    status === 'deleting'
  );
}

export function isTurnStatus(status: SessionStatus | undefined): boolean {
  return status === 'queued' || status === 'generating';
}
