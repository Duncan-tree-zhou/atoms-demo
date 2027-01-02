export const SessionStatuses = [
  'idle',
  'queued',
  'generating',
  'awaiting_plan',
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

/**
 * Contract fallback if `GET /api/sessions` omits an invalid `limit`, e.g. a
 * cached response from an older server.
 */
export const SESSION_LIMIT_DEFAULT = 10;

export interface SessionListResponse {
  sessions: Session[];
  limit: number;
}

export type ConsoleTab = 'chat' | 'assets' | 'data' | 'site-config' | 'preview';

export const MediaAssetKinds = ['image', 'video'] as const;

export type MediaAssetKind = (typeof MediaAssetKinds)[number];

export const MediaAssetActiveStatuses = [
  'uploading',
  'processing',
  'ready',
  'failed',
] as const;

export type MediaAssetActiveStatus = (typeof MediaAssetActiveStatuses)[number];

export const MediaAssetStatuses = [
  'uploading',
  'processing',
  'ready',
  'failed',
  'deleting',
  'deleted',
] as const;

export type MediaAssetStatus = (typeof MediaAssetStatuses)[number];

export const MediaAssetVariantNames = [
  'source',
  'web',
  'thumb',
  'poster',
  'agent_preview',
] as const;

export type MediaAssetVariantName = (typeof MediaAssetVariantNames)[number];

export interface MediaAssetVariant {
  name: MediaAssetVariantName;
  mime_type: string;
  size_bytes: number;
  width: number | null;
  height: number | null;
  duration_ms: number | null;
  content_url: string;
}

export interface MediaAsset {
  id: string;
  session_id: string;
  kind: MediaAssetKind;
  status: MediaAssetStatus;
  display_name: string;
  original_filename: string;
  mime_type: string;
  size_bytes: number;
  sha256: string | null;
  width: number | null;
  height: number | null;
  duration_ms: number | null;
  alt_text: string | null;
  tags: string[];
  error_code: string | null;
  error_message: string | null;
  variants: MediaAssetVariant[];
  created_at: string;
  updated_at: string;
}

export interface MediaUploadInit {
  upload_id: string;
  asset_id: string;
  part_size_bytes: number;
  max_parts: number;
  expires_at: string;
}

export interface MediaUploadPartResult {
  part_no: number;
  size_bytes: number;
  sha256: string;
}

export interface MediaQuota {
  used_bytes: number;
  limit_bytes: number;
  asset_count: number;
  max_assets: number;
}

export interface MediaAssetListResponse {
  assets: MediaAsset[];
  quota: MediaQuota;
}

export interface MediaDeleteResult {
  deleted: true;
  asset_id: string;
  still_used_by_published: boolean;
}

export type JsonValue =
  string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };

export interface SiteDataCollection {
  name: string;
  file: string;
  record_count: number;
  size_bytes: number;
  updated_at: string | null;
}

export interface SiteDataRecord {
  collection: string;
  file: string;
  line: number;
  id: string;
  submitted_at: string;
  data: JsonValue;
}

export interface SiteDataResponse {
  collections: SiteDataCollection[];
  records: SiteDataRecord[];
  total_records: number;
  truncated: boolean;
}

export interface SiteDataStatsCollection {
  name: string;
  record_count: number;
  size_bytes: number;
  last_submitted_at: string | null;
  last_24h: number;
  last_7d: number;
}

export interface SiteDataStatsResponse {
  session_id: string;
  total_records: number;
  total_last_24h: number;
  total_last_7d: number;
  last_submitted_at: string | null;
  collections: SiteDataStatsCollection[];
}

export interface NotificationWebhook {
  url: string;
  enabled: boolean;
}

export interface NotificationEmailSettings {
  enabled: boolean;
  recipients: string[];
}

export interface NotificationAvailability {
  webhook: boolean;
  email: boolean;
}

export interface SessionNotifications {
  session_id: string;
  webhooks: NotificationWebhook[];
  email: NotificationEmailSettings;
  available: NotificationAvailability;
}

export interface NotificationsPutBody {
  webhooks: NotificationWebhook[];
  email: NotificationEmailSettings;
}

export type MessageRole = 'user' | 'assistant';

export interface Message {
  id: string;
  role: MessageRole;
  content: string;
  /** Owning turn id, or null/missing for legacy rows created before turn history. */
  turn_id?: string | null;
  created_at: string;
}

export const TurnKinds = ['planning', 'execution'] as const;

export type TurnKind = (typeof TurnKinds)[number];

export const TurnStatuses = [
  'running',
  'completed',
  'cancelled',
  'error',
] as const;

export type TurnStatus = (typeof TurnStatuses)[number];

export const PlanStatuses = ['pending', 'approved', 'superseded'] as const;

export type PlanStatus = (typeof PlanStatuses)[number];

export interface PlanStep {
  id: string;
  title: string;
  detail: string | null;
}

export interface Plan {
  plan_id: string;
  turn_id: string;
  title: string;
  summary: string;
  steps: PlanStep[];
  status: PlanStatus;
  created_at: string;
  decided_at: string | null;
}

export type ActivityItem =
  | { kind: 'thinking'; step: number; text: string }
  | {
      kind: 'tool_call';
      step: number;
      call_id: string;
      name: string;
      arguments: string;
    }
  | {
      kind: 'tool_result';
      step: number;
      call_id: string;
      name: string;
      is_error: boolean;
      summary: string;
    };

export const TurnActivityMaxItems = 200;
export const ThinkingMaxCodePoints = 8000;

export interface TurnRecord {
  turn_id: string;
  kind: TurnKind;
  status: TurnStatus;
  plan: Plan | null;
  progress: ProgressSnapshot | null;
  activity: ActivityItem[];
  truncated: boolean;
  created_at: string;
  updated_at: string;
}

export interface TurnError {
  code: string;
  message: string;
}

export const ProgressStages = [
  'analyzing',
  'planning',
  'building',
  'checking',
  'wrapping_up',
] as const;

export type ProgressStage = (typeof ProgressStages)[number];

export const ProgressStatuses = [
  'running',
  'done',
  'error',
  'cancelled',
] as const;

export type ProgressStatus = (typeof ProgressStatuses)[number];

export const ProgressSources = ['model', 'derived'] as const;

export type ProgressSource = (typeof ProgressSources)[number];

export const ProgressPlanStatuses = ['pending', 'in_progress', 'done'] as const;

export type ProgressPlanStatus = (typeof ProgressPlanStatuses)[number];

export interface ProgressPlanItem {
  id: string;
  label: string;
  status: ProgressPlanStatus;
}

export interface ProgressSnapshot {
  stage: ProgressStage;
  title: string;
  detail: string | null;
  plan: ProgressPlanItem[];
  status: ProgressStatus;
  source: ProgressSource;
  updated_at: string;
}

export interface ProgressFrame {
  type: 'progress';
  session_id: string;
  turn_id: string;
  seq: number;
  progress: ProgressSnapshot;
}

export type ServerFrame =
  | { type: 'ready'; session: Session }
  | {
      type: 'user_message';
      turn_id: string;
      message: Message;
      turn_kind?: TurnKind;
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
  | ProgressFrame
  | { type: 'plan'; session_id: string; turn_id: string; plan: Plan }
  | {
      type: 'activity_snapshot';
      session_id: string;
      turn_id: string;
      activity: ActivityItem[];
      truncated: boolean;
    }
  | { type: 'assistant_message'; turn_id: string; message: Message }
  | {
      type: 'turn_finished';
      turn_id: string;
      finish_reason: TurnFinishReason;
      turn_kind?: TurnKind;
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
  | { type: 'asset_updated'; session_id: string; asset: MediaAsset }
  | { type: 'asset_deleted'; session_id: string; asset_id: string }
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

export function isTurnKind(value: unknown): value is TurnKind {
  return (
    typeof value === 'string' &&
    (TurnKinds as readonly string[]).includes(value)
  );
}

export function isTurnRecordStatus(value: unknown): value is TurnStatus {
  return (
    typeof value === 'string' &&
    (TurnStatuses as readonly string[]).includes(value)
  );
}

export function isPlanStatus(value: unknown): value is PlanStatus {
  return (
    typeof value === 'string' &&
    (PlanStatuses as readonly string[]).includes(value)
  );
}

export function isAwaitingPlanStatus(
  status: SessionStatus | undefined,
): boolean {
  return status === 'awaiting_plan';
}

export function messageTurnId(message: Message): string | null {
  const turnId = message.turn_id;
  return typeof turnId === 'string' && turnId.trim() !== '' ? turnId : null;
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

export function isProgressStage(value: unknown): value is ProgressStage {
  return (
    typeof value === 'string' &&
    (ProgressStages as readonly string[]).includes(value)
  );
}

export function isProgressStatus(value: unknown): value is ProgressStatus {
  return (
    typeof value === 'string' &&
    (ProgressStatuses as readonly string[]).includes(value)
  );
}

export function isProgressSource(value: unknown): value is ProgressSource {
  return (
    typeof value === 'string' &&
    (ProgressSources as readonly string[]).includes(value)
  );
}

export function isProgressPlanStatus(
  value: unknown,
): value is ProgressPlanStatus {
  return (
    typeof value === 'string' &&
    (ProgressPlanStatuses as readonly string[]).includes(value)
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

export function isMediaAssetKind(value: unknown): value is MediaAssetKind {
  return (
    typeof value === 'string' &&
    (MediaAssetKinds as readonly string[]).includes(value)
  );
}

export function isMediaAssetActiveStatus(
  value: unknown,
): value is MediaAssetActiveStatus {
  return (
    typeof value === 'string' &&
    (MediaAssetActiveStatuses as readonly string[]).includes(value)
  );
}

export function isMediaAssetStatus(value: unknown): value is MediaAssetStatus {
  return (
    typeof value === 'string' &&
    (MediaAssetStatuses as readonly string[]).includes(value)
  );
}

export function isMediaAssetVariantName(
  value: unknown,
): value is MediaAssetVariantName {
  return (
    typeof value === 'string' &&
    (MediaAssetVariantNames as readonly string[]).includes(value)
  );
}
