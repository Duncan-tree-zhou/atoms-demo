import { type FormEvent, useId } from 'react';
import {
  Alert,
  AlertAction,
  AlertDescription,
  AlertTitle,
} from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import { Label } from '@/UI/Base/label';
import { Skeleton } from '@/UI/Base/skeleton';
import type { ConsoleApi } from '../api';
import {
  EMAIL_SAVED_ENABLED_UNAVAILABLE_NOTE,
  EMAIL_UNAVAILABLE_HINT,
  MAX_CHAT_IDS_MESSAGE,
  MAX_EMAIL_RECIPIENTS,
  MAX_RECIPIENTS_MESSAGE,
  MAX_TELEGRAM_CHAT_IDS,
  MAX_WEBHOOKS,
  MAX_WEBHOOKS_MESSAGE,
  NOTIFICATION_DELETING_MESSAGE,
  TELEGRAM_SAVED_ENABLED_UNAVAILABLE_NOTE,
  TELEGRAM_UNAVAILABLE_HINT,
} from '../notifications';
import type { SessionStatus } from '../types';
import { useSessionNotifications } from '../useSessionNotifications';
import { RetryIcon } from './Icons';

export interface NotificationsSectionProps {
  sessionId: string;
  open: boolean;
  panelId: string;
  sessionStatus?: SessionStatus | null;
  api?: ConsoleApi;
}

const inputClassName =
  'h-9 w-full min-w-0 rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground shadow-xs transition-shadow outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60 aria-invalid:border-destructive aria-invalid:ring-destructive/20';

const subsectionClassName =
  'flex min-w-0 flex-col gap-2 rounded-lg border border-border bg-card/60 p-3';

const deletionStatusLabel = (status: SessionStatus | null): string | null =>
  status === 'deleting'
    ? 'Deleting'
    : status === 'delete_ready'
      ? 'Ready to delete'
      : status === 'delete_failed'
        ? 'Delete failed'
        : null;

export function NotificationsSection({
  sessionId,
  open,
  panelId,
  sessionStatus = null,
  api,
}: NotificationsSectionProps) {
  const rawId = useId();
  const baseId = `notifications-${rawId.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const headingId = `${baseId}-heading`;
  const deletionNoteId = `${baseId}-deletion-note`;
  const emailHintId = `${baseId}-email-hint`;
  const telegramHintId = `${baseId}-telegram-hint`;
  const emailEnabledId = `${baseId}-email-enabled`;
  const emailEnabledErrorId = `${baseId}-email-enabled-error`;
  const telegramEnabledId = `${baseId}-telegram-enabled`;
  const telegramEnabledErrorId = `${baseId}-telegram-enabled-error`;

  const notification = useSessionNotifications({
    sessionId,
    open,
    sessionStatus,
    ...(api ? { api } : {}),
  });

  const {
    state,
    form,
    validation,
    dirty,
    saving,
    loadError,
    saveError,
    savedNotice,
    deletionStatus,
    deletionDisabled,
    savedEnabledWhileUnavailable,
    available,
    atMaxWebhooks,
    atMaxRecipients,
    atMaxChatIds,
  } = notification;

  const controlsDisabled = deletionDisabled || saving;
  const statusLabel = deletionStatusLabel(deletionStatus);
  const loading = state === 'idle' || state === 'loading';

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (deletionDisabled || saving) return;
    if (validation.hasErrors || !dirty) return;
    void notification.save();
  };

  const emailToggleDescribedBy =
    [
      !available.email ? emailHintId : null,
      validation.emailEnabledError !== null ? emailEnabledErrorId : null,
    ]
      .filter((value): value is string => value !== null)
      .join(' ') || undefined;
  const telegramToggleDescribedBy =
    [
      !available.telegram ? telegramHintId : null,
      validation.telegramEnabledError !== null ? telegramEnabledErrorId : null,
    ]
      .filter((value): value is string => value !== null)
      .join(' ') || undefined;

  return (
    <section
      aria-labelledby={headingId}
      className="flex min-w-0 flex-col gap-3 rounded-xl border border-border bg-card p-3 sm:p-4"
      hidden={!open}
      id={panelId}
    >
      <div className="flex min-w-0 flex-col gap-1">
        <h3 className="text-sm font-semibold text-foreground" id={headingId}>
          Notifications
        </h3>
        <p className="text-xs leading-relaxed text-muted-foreground">
          Get notified when visitors submit your published site&apos;s forms.
          Changes apply to new submissions after you save.
        </p>
      </div>

      {loading && (
        <div
          aria-busy="true"
          className="flex min-w-0 flex-col gap-2"
          role="status"
        >
          <span className="sr-only">Loading notification settings…</span>
          <Skeleton className="h-8 w-full" />
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-8 w-2/3" />
        </div>
      )}

      {state === 'error' && (
        <div className="flex min-w-0 flex-col items-start gap-2">
          <Alert variant="destructive">
            <AlertTitle>Could not load notification settings</AlertTitle>
            <AlertDescription>
              {loadError ?? 'Please try again.'}
            </AlertDescription>
            <AlertAction>
              <Button
                aria-label="Retry loading notification settings"
                onClick={notification.retry}
                size="sm"
                type="button"
                variant="outline"
              >
                <RetryIcon className="size-3.5" />
                Retry
              </Button>
            </AlertAction>
          </Alert>
        </div>
      )}

      {state === 'not_found' && (
        <div
          className="rounded-lg border border-border bg-muted/30 px-3 py-2 text-sm"
          data-notifications-unavailable="true"
        >
          <p className="font-medium text-foreground">
            Notifications unavailable
          </p>
          <p className="text-xs leading-relaxed text-muted-foreground">
            This session is no longer available.
          </p>
        </div>
      )}

      {state === 'ready' && (
        <form
          aria-busy={saving}
          className="flex min-w-0 flex-col gap-4"
          data-notifications-form="true"
          noValidate
          onSubmit={handleSubmit}
        >
          {deletionDisabled && (
            <p
              className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm leading-relaxed wrap-break-word text-foreground"
              data-notifications-deletion-note="true"
              id={deletionNoteId}
              role="note"
            >
              {`${NOTIFICATION_DELETING_MESSAGE}${
                statusLabel === null ? '' : ` Current status: ${statusLabel}.`
              }`}
            </p>
          )}

          {savedEnabledWhileUnavailable.email && (
            <p
              className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs leading-relaxed wrap-break-word text-foreground"
              data-notifications-saved-unavailable="email"
            >
              {EMAIL_SAVED_ENABLED_UNAVAILABLE_NOTE}
            </p>
          )}
          {savedEnabledWhileUnavailable.telegram && (
            <p
              className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs leading-relaxed wrap-break-word text-foreground"
              data-notifications-saved-unavailable="telegram"
            >
              {TELEGRAM_SAVED_ENABLED_UNAVAILABLE_NOTE}
            </p>
          )}

          <section
            aria-labelledby={`${baseId}-webhooks-heading`}
            className={subsectionClassName}
          >
            <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-2">
              <div className="flex min-w-0 flex-col gap-0.5">
                <h4
                  className="text-sm font-semibold text-foreground"
                  id={`${baseId}-webhooks-heading`}
                >
                  Webhooks
                </h4>
                <p className="text-xs leading-relaxed text-muted-foreground">
                  Up to {MAX_WEBHOOKS} https:// URLs. URLs must include a host
                  and must not contain a username or password.
                </p>
              </div>
              <span className="text-xs text-muted-foreground tabular-nums">
                {`${form.webhooks.length} of ${MAX_WEBHOOKS}`}
              </span>
            </div>

            {form.webhooks.length === 0 ? (
              <p className="text-xs text-muted-foreground">
                No webhooks configured.
              </p>
            ) : (
              <ul className="flex min-w-0 flex-col gap-2">
                {form.webhooks.map((row, index) => {
                  const inputId = `${baseId}-${row.id}`;
                  const enabledId = `${inputId}-enabled`;
                  const errorId = `${inputId}-error`;
                  const error = validation.webhookErrors[row.id];
                  return (
                    <li
                      className="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border p-2.5"
                      key={row.id}
                    >
                      <div className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-end">
                        <div className="flex min-w-0 flex-1 flex-col gap-1">
                          <Label htmlFor={inputId}>
                            {`Webhook URL ${index + 1}`}
                          </Label>
                          <input
                            aria-describedby={error ? errorId : undefined}
                            aria-invalid={error ? true : undefined}
                            autoCapitalize="none"
                            autoComplete="off"
                            autoCorrect="off"
                            className={inputClassName}
                            disabled={controlsDisabled}
                            id={inputId}
                            onChange={(event) =>
                              notification.updateWebhook(row.id, {
                                url: event.target.value,
                              })
                            }
                            placeholder="https://hooks.example.com/aether"
                            spellCheck={false}
                            type="url"
                            value={row.url}
                          />
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <div className="flex items-center gap-1.5">
                            <input
                              aria-label={`Enable webhook ${index + 1}`}
                              checked={row.enabled}
                              className="size-4 rounded border-input accent-primary outline-none focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                              disabled={controlsDisabled}
                              id={enabledId}
                              onChange={(event) =>
                                notification.updateWebhook(row.id, {
                                  enabled: event.target.checked,
                                })
                              }
                              type="checkbox"
                            />
                            <Label className="text-xs" htmlFor={enabledId}>
                              Enabled
                            </Label>
                          </div>
                          <Button
                            aria-label={`Remove webhook ${index + 1}`}
                            disabled={controlsDisabled}
                            onClick={() => notification.removeWebhook(row.id)}
                            size="sm"
                            type="button"
                            variant="outline"
                          >
                            Remove
                          </Button>
                        </div>
                      </div>
                      {error !== undefined && (
                        <p
                          className="text-xs leading-relaxed wrap-break-word text-destructive"
                          id={errorId}
                        >
                          {error}
                        </p>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
            {validation.webhookCountError !== null && (
              <p className="text-xs text-destructive">
                {validation.webhookCountError}
              </p>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <Button
                disabled={controlsDisabled || atMaxWebhooks}
                onClick={notification.addWebhook}
                size="sm"
                type="button"
                variant="outline"
              >
                Add webhook
              </Button>
              {atMaxWebhooks && (
                <p
                  className="text-xs text-muted-foreground"
                  data-notifications-max="webhooks"
                >
                  {MAX_WEBHOOKS_MESSAGE}
                </p>
              )}
            </div>
          </section>

          <section
            aria-labelledby={`${baseId}-email-heading`}
            className={subsectionClassName}
          >
            <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-2">
              <div className="flex min-w-0 flex-col gap-0.5">
                <h4
                  className="text-sm font-semibold text-foreground"
                  id={`${baseId}-email-heading`}
                >
                  Email
                </h4>
                <p className="text-xs leading-relaxed text-muted-foreground">
                  Up to {MAX_EMAIL_RECIPIENTS} recipients. Enabled channels
                  require at least one recipient.
                </p>
              </div>
              <span className="text-xs text-muted-foreground tabular-nums">
                {`${form.email.recipients.length} of ${MAX_EMAIL_RECIPIENTS}`}
              </span>
            </div>

            {!available.email && (
              <p
                className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs leading-relaxed wrap-break-word text-foreground"
                data-notifications-unavailable="email"
                id={emailHintId}
              >
                {EMAIL_UNAVAILABLE_HINT}
              </p>
            )}

            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <input
                aria-describedby={emailToggleDescribedBy}
                aria-invalid={
                  validation.emailEnabledError !== null ? true : undefined
                }
                checked={form.email.enabled}
                className="size-4 rounded border-input accent-primary outline-none focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                disabled={controlsDisabled || !available.email}
                id={emailEnabledId}
                onChange={(event) =>
                  notification.setEmailEnabled(event.target.checked)
                }
                type="checkbox"
              />
              <Label className="text-sm" htmlFor={emailEnabledId}>
                Enable email notifications
              </Label>
            </div>
            {validation.emailEnabledError !== null && (
              <p
                className="text-xs leading-relaxed wrap-break-word text-destructive"
                id={emailEnabledErrorId}
              >
                {validation.emailEnabledError}
              </p>
            )}

            {form.email.recipients.length === 0 ? (
              <p className="text-xs text-muted-foreground">
                No recipients configured.
              </p>
            ) : (
              <ul className="flex min-w-0 flex-col gap-2">
                {form.email.recipients.map((row, index) => {
                  const inputId = `${baseId}-${row.id}`;
                  const errorId = `${inputId}-error`;
                  const error = validation.recipientErrors[row.id];
                  return (
                    <li className="flex min-w-0 flex-col gap-1.5" key={row.id}>
                      <div className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-end">
                        <div className="flex min-w-0 flex-1 flex-col gap-1">
                          <Label htmlFor={inputId}>
                            {`Recipient ${index + 1}`}
                          </Label>
                          <input
                            aria-describedby={error ? errorId : undefined}
                            aria-invalid={error ? true : undefined}
                            autoCapitalize="none"
                            autoComplete="off"
                            autoCorrect="off"
                            className={inputClassName}
                            disabled={controlsDisabled}
                            id={inputId}
                            inputMode="email"
                            onChange={(event) =>
                              notification.updateRecipient(
                                row.id,
                                event.target.value,
                              )
                            }
                            placeholder="name@example.com"
                            spellCheck={false}
                            type="email"
                            value={row.value}
                          />
                        </div>
                        <Button
                          aria-label={`Remove recipient ${index + 1}`}
                          disabled={controlsDisabled}
                          onClick={() => notification.removeRecipient(row.id)}
                          size="sm"
                          type="button"
                          variant="outline"
                        >
                          Remove
                        </Button>
                      </div>
                      {error !== undefined && (
                        <p
                          className="text-xs leading-relaxed wrap-break-word text-destructive"
                          id={errorId}
                        >
                          {error}
                        </p>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
            {validation.recipientCountError !== null && (
              <p className="text-xs text-destructive">
                {validation.recipientCountError}
              </p>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <Button
                disabled={controlsDisabled || atMaxRecipients}
                onClick={notification.addRecipient}
                size="sm"
                type="button"
                variant="outline"
              >
                Add recipient
              </Button>
              {atMaxRecipients && (
                <p
                  className="text-xs text-muted-foreground"
                  data-notifications-max="recipients"
                >
                  {MAX_RECIPIENTS_MESSAGE}
                </p>
              )}
            </div>
          </section>

          <section
            aria-labelledby={`${baseId}-telegram-heading`}
            className={subsectionClassName}
          >
            <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-2">
              <div className="flex min-w-0 flex-col gap-0.5">
                <h4
                  className="text-sm font-semibold text-foreground"
                  id={`${baseId}-telegram-heading`}
                >
                  Telegram
                </h4>
                <p className="text-xs leading-relaxed text-muted-foreground">
                  Up to {MAX_TELEGRAM_CHAT_IDS} chat IDs (5-20 digits, optional
                  leading -). Enabled channels require at least one chat ID.
                </p>
              </div>
              <span className="text-xs text-muted-foreground tabular-nums">
                {`${form.telegram.chat_ids.length} of ${MAX_TELEGRAM_CHAT_IDS}`}
              </span>
            </div>

            {!available.telegram && (
              <p
                className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs leading-relaxed wrap-break-word text-foreground"
                data-notifications-unavailable="telegram"
                id={telegramHintId}
              >
                {TELEGRAM_UNAVAILABLE_HINT}
              </p>
            )}

            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <input
                aria-describedby={telegramToggleDescribedBy}
                aria-invalid={
                  validation.telegramEnabledError !== null ? true : undefined
                }
                checked={form.telegram.enabled}
                className="size-4 rounded border-input accent-primary outline-none focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                disabled={controlsDisabled || !available.telegram}
                id={telegramEnabledId}
                onChange={(event) =>
                  notification.setTelegramEnabled(event.target.checked)
                }
                type="checkbox"
              />
              <Label className="text-sm" htmlFor={telegramEnabledId}>
                Enable Telegram notifications
              </Label>
            </div>
            {validation.telegramEnabledError !== null && (
              <p
                className="text-xs leading-relaxed wrap-break-word text-destructive"
                id={telegramEnabledErrorId}
              >
                {validation.telegramEnabledError}
              </p>
            )}

            {form.telegram.chat_ids.length === 0 ? (
              <p className="text-xs text-muted-foreground">
                No chat IDs configured.
              </p>
            ) : (
              <ul className="flex min-w-0 flex-col gap-2">
                {form.telegram.chat_ids.map((row, index) => {
                  const inputId = `${baseId}-${row.id}`;
                  const errorId = `${inputId}-error`;
                  const error = validation.chatIdErrors[row.id];
                  return (
                    <li className="flex min-w-0 flex-col gap-1.5" key={row.id}>
                      <div className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-end">
                        <div className="flex min-w-0 flex-1 flex-col gap-1">
                          <Label htmlFor={inputId}>
                            {`Telegram chat ID ${index + 1}`}
                          </Label>
                          <input
                            aria-describedby={error ? errorId : undefined}
                            aria-invalid={error ? true : undefined}
                            autoCapitalize="none"
                            autoComplete="off"
                            autoCorrect="off"
                            className={inputClassName}
                            disabled={controlsDisabled}
                            id={inputId}
                            onChange={(event) =>
                              notification.updateChatId(
                                row.id,
                                event.target.value,
                              )
                            }
                            placeholder="123456789"
                            spellCheck={false}
                            type="text"
                            value={row.value}
                          />
                        </div>
                        <Button
                          aria-label={`Remove chat ID ${index + 1}`}
                          disabled={controlsDisabled}
                          onClick={() => notification.removeChatId(row.id)}
                          size="sm"
                          type="button"
                          variant="outline"
                        >
                          Remove
                        </Button>
                      </div>
                      {error !== undefined && (
                        <p
                          className="text-xs leading-relaxed wrap-break-word text-destructive"
                          id={errorId}
                        >
                          {error}
                        </p>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
            {validation.chatIdCountError !== null && (
              <p className="text-xs text-destructive">
                {validation.chatIdCountError}
              </p>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <Button
                disabled={controlsDisabled || atMaxChatIds}
                onClick={notification.addChatId}
                size="sm"
                type="button"
                variant="outline"
              >
                Add chat ID
              </Button>
              {atMaxChatIds && (
                <p
                  className="text-xs text-muted-foreground"
                  data-notifications-max="chat-ids"
                >
                  {MAX_CHAT_IDS_MESSAGE}
                </p>
              )}
            </div>
          </section>

          {saveError !== null && (
            <div
              className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm leading-relaxed wrap-break-word text-destructive"
              data-notifications-save-error="true"
              role="alert"
            >
              {saveError.message}
            </div>
          )}

          {savedNotice !== null && (
            <p
              aria-live="polite"
              className="rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-sm leading-relaxed text-foreground"
              data-notifications-saved-notice="true"
              role="status"
            >
              {savedNotice}
            </p>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <Button
              aria-busy={saving}
              disabled={
                deletionDisabled || saving || validation.hasErrors || !dirty
              }
              type="submit"
            >
              {saving ? 'Saving…' : 'Save'}
            </Button>
            <Button
              disabled={
                deletionDisabled || saving || (!dirty && saveError === null)
              }
              onClick={notification.cancel}
              type="button"
              variant="outline"
            >
              Cancel
            </Button>
          </div>
        </form>
      )}
    </section>
  );
}
