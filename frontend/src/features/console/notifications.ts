import { ConsoleApiError } from './errors';
import type {
  NotificationAvailability,
  NotificationEmailSettings,
  NotificationsPutBody,
  NotificationWebhook,
  SessionNotifications,
} from './types';

export const MAX_WEBHOOKS = 3;
export const MAX_EMAIL_RECIPIENTS = 3;
export const MAX_WEBHOOK_URL_LENGTH = 512;
export const MAX_EMAIL_LENGTH = 254;
export const EMAIL_RECIPIENT_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export const NOTIFICATION_SAVED_MESSAGE = 'Notification settings saved.';
export const NOTIFICATION_DELETING_MESSAGE =
  'This session is in deletion. Notification settings cannot be changed until cleanup finishes or is finalized.';
export const NOTIFICATION_SESSION_UNAVAILABLE_MESSAGE =
  'This session is no longer available.';
export const NOTIFICATION_SAVE_NETWORK_MESSAGE =
  'Could not reach the Aether server. Check your connection and try again. Your edits are still here.';
export const NOTIFICATION_SAVE_GENERIC_MESSAGE =
  'Something went wrong while saving notification settings. Please try again.';
export const NOTIFICATION_INVALID_REQUEST_FALLBACK_MESSAGE =
  'The notification settings were rejected as invalid. Check the highlighted fields and try again.';
export const NOTIFICATION_CHANNEL_UNAVAILABLE_FALLBACK_MESSAGE =
  'The selected notification channel is not configured on this deployment.';
export const EMAIL_UNAVAILABLE_HINT =
  'Email notifications are not configured on this deployment.';
export const EMAIL_SAVED_ENABLED_UNAVAILABLE_NOTE =
  'Email notifications are enabled in saved settings but are not configured on this deployment; they are shown as disabled.';

export const WEBHOOK_REQUIRED_MESSAGE =
  'Enter a webhook URL or remove this row.';
export const WEBHOOK_HTTPS_MESSAGE =
  'Enter an absolute https:// URL with a host.';
export const WEBHOOK_CREDENTIALS_MESSAGE =
  'Webhook URLs must not include a username or password.';
export const WEBHOOK_MAX_LENGTH_MESSAGE =
  'Webhook URLs must be at most 512 characters.';
export const WEBHOOK_DUPLICATE_MESSAGE =
  'Duplicate webhook URL. Each webhook URL must be unique.';
export const RECIPIENT_REQUIRED_MESSAGE =
  'Enter a recipient email or remove this row.';
export const RECIPIENT_FORMAT_MESSAGE =
  'Enter a valid email address (name@example.com).';
export const RECIPIENT_MAX_LENGTH_MESSAGE =
  'Recipient emails must be at most 254 characters.';
export const RECIPIENT_DUPLICATE_MESSAGE =
  'Duplicate recipient. Each recipient email must be unique.';
export const EMAIL_ENABLED_REQUIRED_MESSAGE =
  'Add at least one recipient when email notifications are enabled.';
export const MAX_WEBHOOKS_MESSAGE = `Maximum of ${MAX_WEBHOOKS} webhooks reached.`;
export const MAX_RECIPIENTS_MESSAGE = `Maximum of ${MAX_EMAIL_RECIPIENTS} recipients reached.`;

export interface NotificationWebhookRow {
  id: string;
  url: string;
  enabled: boolean;
}

export interface NotificationTargetRow {
  id: string;
  value: string;
}

export interface NotificationForm {
  webhooks: NotificationWebhookRow[];
  email: {
    enabled: boolean;
    recipients: NotificationTargetRow[];
  };
}

export interface NotificationValidation {
  webhookErrors: Record<string, string>;
  recipientErrors: Record<string, string>;
  emailEnabledError: string | null;
  webhookCountError: string | null;
  recipientCountError: string | null;
  hasErrors: boolean;
  summary: string | null;
  body: NotificationsPutBody;
}

export interface NotificationSaveError {
  code: string | null;
  message: string;
}

export interface NotificationSavedEnabledWhileUnavailable {
  email: boolean;
}

export interface ActiveNotificationsSummary {
  active: boolean;
  activeWebhookCount: number;
  emailActive: boolean;
  activeChannelCount: number;
}

/**
 * Summarizes whether saved notifications currently have at least one active
 * delivery channel (one or more enabled webhooks, or available + enabled email
 * with at least one recipient).
 */
export function summarizeActiveNotifications(
  notifications: SessionNotifications | null,
): ActiveNotificationsSummary {
  if (notifications === null) {
    return {
      active: false,
      activeWebhookCount: 0,
      emailActive: false,
      activeChannelCount: 0,
    };
  }
  const activeWebhookCount = notifications.webhooks.filter(
    (webhook) => webhook.enabled && webhook.url.trim() !== '',
  ).length;
  const emailActive =
    notifications.available.email &&
    notifications.email.enabled &&
    notifications.email.recipients.some((recipient) => recipient.trim() !== '');
  const activeChannelCount =
    (activeWebhookCount > 0 ? 1 : 0) + (emailActive ? 1 : 0);
  return {
    active: activeChannelCount > 0,
    activeWebhookCount,
    emailActive,
    activeChannelCount,
  };
}

export function describeActiveNotifications(
  summary: ActiveNotificationsSummary,
): string | undefined {
  if (!summary.active) return undefined;
  const parts: string[] = [];
  if (summary.activeWebhookCount > 0) {
    parts.push(
      summary.activeWebhookCount === 1
        ? '1 webhook'
        : `${summary.activeWebhookCount} webhooks`,
    );
  }
  if (summary.emailActive) {
    parts.push('email');
  }
  return `Active: ${parts.join(' and ')} enabled`;
}

export interface NotificationDraft {
  webhooks: { url: string; enabled: boolean }[];
  email: { enabled: boolean; recipients: string[] };
  savedEnabledWhileUnavailable: NotificationSavedEnabledWhileUnavailable;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function trimmedString(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed === '' ? null : trimmed;
}

function parseWebhook(value: unknown): NotificationWebhook | null {
  if (!isRecord(value)) return null;
  const url = trimmedString(value.url);
  if (url === null) return null;
  return { url, enabled: value.enabled === true };
}

function parseStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const values: string[] = [];
  for (const item of value) {
    const trimmed = trimmedString(item);
    if (trimmed !== null) values.push(trimmed);
  }
  return values;
}

export interface ParseSessionNotificationsOptions {
  sessionId?: string;
}

/**
 * Parses `GET/PUT /api/sessions/{id}/notifications`. Requires a non-empty
 * `session_id` matching the requested session; defaults/falls back safely for
 * missing or malformed channel fields so a partial payload never crashes the
 * panel. Legacy/unknown channel keys (including extra `available` entries) are
 * ignored and never echoed into the PUT body. `available.webhook` is always
 * true per the contract.
 */
export function parseSessionNotifications(
  payload: unknown,
  options: ParseSessionNotificationsOptions = {},
): SessionNotifications | null {
  if (!isRecord(payload)) return null;
  const sessionId = trimmedString(payload.session_id);
  if (sessionId === null) return null;
  const expectedSessionId =
    typeof options.sessionId === 'string'
      ? options.sessionId.trim()
      : undefined;
  if (expectedSessionId !== undefined && sessionId !== expectedSessionId) {
    return null;
  }

  const webhooks: NotificationWebhook[] = [];
  if (Array.isArray(payload.webhooks)) {
    for (const item of payload.webhooks) {
      const parsed = parseWebhook(item);
      if (parsed) webhooks.push(parsed);
    }
  }

  const emailRecord = isRecord(payload.email) ? payload.email : {};
  const email: NotificationEmailSettings = {
    enabled: emailRecord.enabled === true,
    recipients: parseStringList(emailRecord.recipients),
  };

  const availableRecord = isRecord(payload.available) ? payload.available : {};
  const available: NotificationAvailability = {
    webhook: true,
    email: availableRecord.email === true,
  };

  return {
    session_id: sessionId,
    webhooks,
    email,
    available,
  };
}

/** Converts a saved settings payload into editable form values + baseline. */
export function notificationsToDraft(
  notifications: SessionNotifications,
): NotificationDraft {
  const savedEnabledWhileUnavailable: NotificationSavedEnabledWhileUnavailable =
    {
      email: !notifications.available.email && notifications.email.enabled,
    };
  return {
    webhooks: notifications.webhooks.map((webhook) => ({
      url: webhook.url,
      enabled: webhook.enabled,
    })),
    email: {
      enabled: notifications.available.email
        ? notifications.email.enabled
        : false,
      recipients: [...notifications.email.recipients],
    },
    savedEnabledWhileUnavailable,
  };
}

export function draftToPutBody(draft: NotificationDraft): NotificationsPutBody {
  return {
    webhooks: draft.webhooks.map((webhook) => ({
      url: webhook.url.trim(),
      enabled: webhook.enabled,
    })),
    email: {
      enabled: draft.email.enabled,
      recipients: draft.email.recipients.map((recipient) => recipient.trim()),
    },
  };
}

export function buildNotificationsPutBody(
  form: NotificationForm,
): NotificationsPutBody {
  return {
    webhooks: form.webhooks.map((row) => ({
      url: row.url.trim(),
      enabled: row.enabled,
    })),
    email: {
      enabled: form.email.enabled,
      recipients: form.email.recipients.map((row) => row.value.trim()),
    },
  };
}

/**
 * Dirty tracking compares the raw visible form values with the trimmed saved
 * baseline so whitespace-only edits remain dirty/visible (and are not
 * overwritten) even though Save normalizes values by trimming.
 */
export function isNotificationsDirty(
  form: NotificationForm,
  baseline: NotificationsPutBody,
): boolean {
  if (form.webhooks.length !== baseline.webhooks.length) return true;
  for (const [index, webhook] of form.webhooks.entries()) {
    const saved = baseline.webhooks[index];
    if (!saved) return true;
    if (webhook.url !== saved.url || webhook.enabled !== saved.enabled) {
      return true;
    }
  }
  if (form.email.enabled !== baseline.email.enabled) return true;
  if (form.email.recipients.length !== baseline.email.recipients.length) {
    return true;
  }
  for (const [index, recipient] of form.email.recipients.entries()) {
    if (recipient.value !== baseline.email.recipients[index]) return true;
  }
  return false;
}

function validateWebhookUrl(trimmed: string): string | null {
  if (trimmed === '') return WEBHOOK_REQUIRED_MESSAGE;
  if (trimmed.length > MAX_WEBHOOK_URL_LENGTH) {
    return WEBHOOK_MAX_LENGTH_MESSAGE;
  }
  if (/\s/.test(trimmed)) return WEBHOOK_HTTPS_MESSAGE;
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return WEBHOOK_HTTPS_MESSAGE;
  }
  if (parsed.protocol !== 'https:') return WEBHOOK_HTTPS_MESSAGE;
  if (parsed.hostname === '') return WEBHOOK_HTTPS_MESSAGE;
  if (parsed.username !== '' || parsed.password !== '') {
    return WEBHOOK_CREDENTIALS_MESSAGE;
  }
  return null;
}

function validateEmailRecipient(trimmed: string): string | null {
  if (trimmed === '') return RECIPIENT_REQUIRED_MESSAGE;
  if (trimmed.length > MAX_EMAIL_LENGTH) {
    return RECIPIENT_MAX_LENGTH_MESSAGE;
  }
  if (!EMAIL_RECIPIENT_PATTERN.test(trimmed)) {
    return RECIPIENT_FORMAT_MESSAGE;
  }
  return null;
}

function joinErrors(errors: (string | null)[]): string | undefined {
  const messages = errors.filter(
    (message): message is string => message !== null && message !== '',
  );
  return messages.length === 0 ? undefined : messages.join(' ');
}

/**
 * Client-side validation mirroring the frozen notification contract. Values
 * are normalized by trimming, and entries are validated even when their
 * channel/webhook is disabled; blank added rows surface inline errors. The
 * enabled email channel requires at least one recipient.
 */
export function validateNotificationForm(
  form: NotificationForm,
): NotificationValidation {
  const webhookErrors: Record<string, string> = {};
  const webhookCounts = new Map<string, number>();
  const trimmedWebhookUrls = form.webhooks.map((row) => row.url.trim());
  for (const url of trimmedWebhookUrls) {
    if (url === '') continue;
    webhookCounts.set(url, (webhookCounts.get(url) ?? 0) + 1);
  }
  for (const [index, row] of form.webhooks.entries()) {
    const trimmed = trimmedWebhookUrls[index] ?? '';
    const duplicate =
      trimmed !== '' && (webhookCounts.get(trimmed) ?? 0) > 1
        ? WEBHOOK_DUPLICATE_MESSAGE
        : null;
    const error = joinErrors([validateWebhookUrl(trimmed), duplicate]);
    if (error !== undefined) webhookErrors[row.id] = error;
  }

  const recipientErrors: Record<string, string> = {};
  const recipientCounts = new Map<string, number>();
  const trimmedRecipients = form.email.recipients.map((row) =>
    row.value.trim(),
  );
  for (const recipient of trimmedRecipients) {
    if (recipient === '') continue;
    const key = recipient.toLowerCase();
    recipientCounts.set(key, (recipientCounts.get(key) ?? 0) + 1);
  }
  for (const [index, row] of form.email.recipients.entries()) {
    const trimmed = trimmedRecipients[index] ?? '';
    const duplicate =
      trimmed !== '' && (recipientCounts.get(trimmed.toLowerCase()) ?? 0) > 1
        ? RECIPIENT_DUPLICATE_MESSAGE
        : null;
    const error = joinErrors([validateEmailRecipient(trimmed), duplicate]);
    if (error !== undefined) recipientErrors[row.id] = error;
  }
  const emailEnabledError =
    form.email.enabled &&
    !trimmedRecipients.some((recipient) => recipient !== '')
      ? EMAIL_ENABLED_REQUIRED_MESSAGE
      : null;

  const webhookCountError =
    form.webhooks.length > MAX_WEBHOOKS ? MAX_WEBHOOKS_MESSAGE : null;
  const recipientCountError =
    form.email.recipients.length > MAX_EMAIL_RECIPIENTS
      ? MAX_RECIPIENTS_MESSAGE
      : null;

  const hasErrors =
    Object.keys(webhookErrors).length > 0 ||
    Object.keys(recipientErrors).length > 0 ||
    emailEnabledError !== null ||
    webhookCountError !== null ||
    recipientCountError !== null;

  const summary =
    webhookCountError ??
    recipientCountError ??
    Object.values(webhookErrors)[0] ??
    emailEnabledError ??
    Object.values(recipientErrors)[0] ??
    null;

  return {
    webhookErrors,
    recipientErrors,
    emailEnabledError,
    webhookCountError,
    recipientCountError,
    hasErrors,
    summary,
    body: buildNotificationsPutBody(form),
  };
}

export function mapNotificationSaveError(
  error: unknown,
): NotificationSaveError {
  if (!(error instanceof ConsoleApiError)) {
    return { code: null, message: NOTIFICATION_SAVE_GENERIC_MESSAGE };
  }
  const code = error.code;
  const serverMessage = error.serverMessage?.trim() ?? '';
  if (code === 'notification_channel_unavailable' || error.status === 409) {
    if (code === 'session_deleting') {
      return { code, message: NOTIFICATION_DELETING_MESSAGE };
    }
    if (code === 'notification_channel_unavailable') {
      return {
        code,
        message:
          serverMessage === ''
            ? NOTIFICATION_CHANNEL_UNAVAILABLE_FALLBACK_MESSAGE
            : serverMessage,
      };
    }
  }
  if (code === 'session_deleting') {
    return { code, message: NOTIFICATION_DELETING_MESSAGE };
  }
  if (code === 'invalid_request' || error.status === 400) {
    return {
      code: 'invalid_request',
      message:
        serverMessage === ''
          ? NOTIFICATION_INVALID_REQUEST_FALLBACK_MESSAGE
          : serverMessage,
    };
  }
  if (code === 'session_not_found' || error.status === 404) {
    return {
      code: 'session_not_found',
      message: NOTIFICATION_SESSION_UNAVAILABLE_MESSAGE,
    };
  }
  if (code === 'network_error' || error.status === 0) {
    return {
      code: 'network_error',
      message: NOTIFICATION_SAVE_NETWORK_MESSAGE,
    };
  }
  return { code: code || null, message: NOTIFICATION_SAVE_GENERIC_MESSAGE };
}
