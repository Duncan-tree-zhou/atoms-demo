import {
  type FormEvent,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import {
  hasAsciiControlChars,
  INVITE_REQUEST_ADMIN_NOTE_MAX_LENGTH,
} from '@/features/auth/invite-request-utils';
import { codePointLength } from '@/features/auth/password-utils';
import type {
  AdminInviteRequestActionResponse,
  AdminInviteRequestSummary,
} from '@/features/console/admin-types';
import type { ConsoleApi } from '@/features/console/api';
import { CloseIcon } from '@/features/console/components/Icons';
import {
  describeConsoleError,
  isAbortError,
  isForbiddenError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { useDialogA11y } from '@/shared/hooks/useDialogA11y';
import { Button } from '@/UI/Base/button';
import { Label } from '@/UI/Base/label';

const MIN_SESSIONS = 1;
const MAX_SESSIONS = 100;
const DEFAULT_SESSIONS = 3;
const DEFAULT_TOKEN_CAP = 5_000_000;
const MIN_EXPIRY_DAYS = 1;
const MAX_EXPIRY_DAYS = 365;
const DEFAULT_EXPIRY_DAYS = 7;

function parsePositiveSafeInt(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number(trimmed);
  if (!Number.isSafeInteger(parsed) || parsed < 1) return null;
  return parsed;
}

export interface AdminApproveRequestDialogProps {
  request: AdminInviteRequestSummary | null;
  smtpConfigured: boolean;
  api: ConsoleApi;
  onClose: () => void;
  onApproved: (result: AdminInviteRequestActionResponse) => void;
}

export function AdminApproveRequestDialog({
  request,
  smtpConfigured,
  api,
  onClose,
  onApproved,
}: AdminApproveRequestDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const sessionsId = useId();
  const sessionsErrorId = useId();
  const tokenCapId = useId();
  const tokenCapErrorId = useId();
  const tokenUnlimitedId = useId();
  const expiryDaysId = useId();
  const expiryDaysErrorId = useId();
  const expiryNeverId = useId();
  const adminNoteId = useId();
  const adminNoteErrorId = useId();
  const sendEmailId = useId();

  const dialogRef = useRef<HTMLDivElement | null>(null);
  const sessionsInputRef = useRef<HTMLInputElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const submittingRef = useRef(false);
  const mountedRef = useRef(true);

  const [sessionsDraft, setSessionsDraft] = useState(String(DEFAULT_SESSIONS));
  const [tokenCapUnlimited, setTokenCapUnlimited] = useState(false);
  const [tokenCapDraft, setTokenCapDraft] = useState(String(DEFAULT_TOKEN_CAP));
  const [expiryNever, setExpiryNever] = useState(false);
  const [expiryDaysDraft, setExpiryDaysDraft] = useState(
    String(DEFAULT_EXPIRY_DAYS),
  );
  const [adminNote, setAdminNote] = useState('');
  const [sendEmail, setSendEmail] = useState(smtpConfigured);

  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [tokenCapError, setTokenCapError] = useState<string | null>(null);
  const [expiryDaysError, setExpiryDaysError] = useState<string | null>(null);
  const [adminNoteError, setAdminNoteError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const resetForm = useCallback((defaultSendEmail: boolean) => {
    setSessionsDraft(String(DEFAULT_SESSIONS));
    setTokenCapUnlimited(false);
    setTokenCapDraft(String(DEFAULT_TOKEN_CAP));
    setExpiryNever(false);
    setExpiryDaysDraft(String(DEFAULT_EXPIRY_DAYS));
    setAdminNote('');
    setSendEmail(defaultSendEmail);
    setSessionsError(null);
    setTokenCapError(null);
    setExpiryDaysError(null);
    setAdminNoteError(null);
    setSubmitError(null);
    setSubmitting(false);
    submittingRef.current = false;
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, []);

  const requestId = request?.id ?? null;
  useEffect(() => {
    if (requestId === null) {
      abortRef.current?.abort();
      abortRef.current = null;
      resetForm(smtpConfigured);
      return;
    }
    abortRef.current?.abort();
    abortRef.current = null;
    resetForm(smtpConfigured);
  }, [requestId, resetForm, smtpConfigured]);

  const handleClose = useCallback(() => {
    if (submittingRef.current) return;
    resetForm(smtpConfigured);
    onClose();
  }, [onClose, resetForm, smtpConfigured]);

  useDialogA11y({
    open: request !== null,
    pending: submitting,
    dialogRef,
    initialFocusRef: sessionsInputRef,
    onClose: handleClose,
  });

  if (!request) return null;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submittingRef.current) return;

    let nextSessionsError: string | null = null;
    let parsedSessions = DEFAULT_SESSIONS;
    if (!/^\d+$/.test(sessionsDraft.trim())) {
      nextSessionsError = `Enter a whole number between ${MIN_SESSIONS} and ${MAX_SESSIONS}.`;
    } else {
      parsedSessions = Number.parseInt(sessionsDraft.trim(), 10);
      if (parsedSessions < MIN_SESSIONS || parsedSessions > MAX_SESSIONS) {
        nextSessionsError = `Max sessions must be between ${MIN_SESSIONS} and ${MAX_SESSIONS}.`;
      }
    }

    let nextTokenCapError: string | null = null;
    let parsedTokenCap: number | null = null;
    if (!tokenCapUnlimited) {
      const candidate = parsePositiveSafeInt(tokenCapDraft);
      if (candidate === null) {
        nextTokenCapError =
          'Enter a positive whole number of tokens (or select Unlimited).';
      } else {
        parsedTokenCap = candidate;
      }
    }

    let nextExpiryDaysError: string | null = null;
    let parsedExpiryDays: number | null = null;
    if (!expiryNever) {
      if (!/^\d+$/.test(expiryDaysDraft.trim())) {
        nextExpiryDaysError = `Enter whole days between ${MIN_EXPIRY_DAYS} and ${MAX_EXPIRY_DAYS} (or select Never).`;
      } else {
        const parsed = Number.parseInt(expiryDaysDraft.trim(), 10);
        if (parsed < MIN_EXPIRY_DAYS || parsed > MAX_EXPIRY_DAYS) {
          nextExpiryDaysError = `Expiry must be between ${MIN_EXPIRY_DAYS} and ${MAX_EXPIRY_DAYS} days.`;
        } else {
          parsedExpiryDays = parsed;
        }
      }
    }

    const trimmedNote = adminNote.trim();
    let nextAdminNoteError: string | null = null;
    if (
      codePointLength(trimmedNote) > INVITE_REQUEST_ADMIN_NOTE_MAX_LENGTH ||
      hasAsciiControlChars(trimmedNote)
    ) {
      nextAdminNoteError = `Admin note must be at most ${INVITE_REQUEST_ADMIN_NOTE_MAX_LENGTH} printable characters.`;
    }

    setSessionsError(nextSessionsError);
    setTokenCapError(nextTokenCapError);
    setExpiryDaysError(nextExpiryDaysError);
    setAdminNoteError(nextAdminNoteError);
    setSubmitError(null);

    if (
      nextSessionsError !== null ||
      nextTokenCapError !== null ||
      nextExpiryDaysError !== null ||
      nextAdminNoteError !== null
    ) {
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const result = await api.approveAdminInviteRequest(
        request.id,
        {
          max_retained_sessions: parsedSessions,
          max_total_tokens: parsedTokenCap,
          expires_in_days: parsedExpiryDays,
          admin_note: trimmedNote === '' ? null : trimmedNote,
          send_email: sendEmail,
        },
        controller.signal,
      );
      if (!mountedRef.current) return;
      if (abortRef.current === controller) abortRef.current = null;
      resetForm(smtpConfigured);
      onApproved(result);
    } catch (caught) {
      if (!mountedRef.current || isAbortError(caught)) return;
      if (abortRef.current === controller) abortRef.current = null;
      submittingRef.current = false;
      setSubmitting(false);
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setSubmitError(describeConsoleError(caught));
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        aria-label="Close approve request overlay"
        className="absolute inset-0 bg-foreground/35"
        disabled={submitting}
        onClick={handleClose}
        type="button"
      />
      <div
        aria-describedby={descriptionId}
        aria-labelledby={titleId}
        aria-modal="true"
        className="relative z-10 flex max-h-[calc(100dvh-2rem)] w-full max-w-md min-w-0 flex-col gap-4 overflow-y-auto rounded-xl border border-border bg-card p-5 text-card-foreground shadow-xl outline-none"
        data-admin-approve-request-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
              Approve invite request
            </h2>
            <p
              className="text-xs leading-relaxed text-muted-foreground"
              id={descriptionId}
            >
              Generate a single-use invite code with account quotas and
              optionally send it via official email.
            </p>
          </div>
          <Button
            aria-label="Close dialog"
            disabled={submitting}
            onClick={handleClose}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            <CloseIcon />
          </Button>
        </div>

        <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-muted/40 p-3 text-xs">
          <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5">
            <span className="font-semibold text-foreground">
              {request.applicant_name}
            </span>
            <span className="break-all text-muted-foreground">
              {request.email}
            </span>
          </div>
          <p className="leading-relaxed wrap-break-word whitespace-pre-wrap text-foreground/90">
            {request.reason}
          </p>
        </div>

        <form
          className="flex flex-col gap-3.5"
          noValidate
          onSubmit={handleSubmit}
        >
          {submitError !== null && (
            <div
              className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm leading-relaxed wrap-break-word text-destructive"
              role="alert"
            >
              {submitError}
            </div>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={sessionsId}>Max retained sessions</Label>
              <input
                aria-describedby={
                  sessionsError !== null ? sessionsErrorId : undefined
                }
                aria-invalid={sessionsError !== null}
                className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground tabular-nums shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                disabled={submitting}
                id={sessionsId}
                max={MAX_SESSIONS}
                min={MIN_SESSIONS}
                onChange={(event) => {
                  setSessionsDraft(event.target.value);
                  setSessionsError(null);
                  setSubmitError(null);
                }}
                ref={sessionsInputRef}
                type="number"
                value={sessionsDraft}
              />
              {sessionsError !== null && (
                <p
                  className="text-xs text-destructive"
                  id={sessionsErrorId}
                  role="alert"
                >
                  {sessionsError}
                </p>
              )}
            </div>

            <div className="flex flex-col gap-1.5">
              <div className="flex items-center justify-between gap-2">
                <Label htmlFor={expiryDaysId}>Expires in (days)</Label>
                <label
                  className="flex cursor-pointer items-center gap-1.5 text-xs text-foreground"
                  htmlFor={expiryNeverId}
                >
                  <input
                    checked={expiryNever}
                    className="size-3.5 rounded border-input accent-primary"
                    disabled={submitting}
                    id={expiryNeverId}
                    onChange={(event) => {
                      setExpiryNever(event.target.checked);
                      setExpiryDaysError(null);
                      setSubmitError(null);
                    }}
                    type="checkbox"
                  />
                  <span>Never</span>
                </label>
              </div>
              {!expiryNever ? (
                <input
                  aria-describedby={
                    expiryDaysError !== null ? expiryDaysErrorId : undefined
                  }
                  aria-invalid={expiryDaysError !== null}
                  className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground tabular-nums shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                  disabled={submitting}
                  id={expiryDaysId}
                  max={MAX_EXPIRY_DAYS}
                  min={MIN_EXPIRY_DAYS}
                  onChange={(event) => {
                    setExpiryDaysDraft(event.target.value);
                    setExpiryDaysError(null);
                    setSubmitError(null);
                  }}
                  type="number"
                  value={expiryDaysDraft}
                />
              ) : (
                <p className="flex h-9 items-center text-xs text-muted-foreground">
                  Invite code will never expire.
                </p>
              )}
              {expiryDaysError !== null && (
                <p
                  className="text-xs text-destructive"
                  id={expiryDaysErrorId}
                  role="alert"
                >
                  {expiryDaysError}
                </p>
              )}
            </div>
          </div>

          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <Label htmlFor={tokenCapId}>Lifetime token cap</Label>
              <label
                className="flex cursor-pointer items-center gap-1.5 text-xs text-foreground"
                htmlFor={tokenUnlimitedId}
              >
                <input
                  checked={tokenCapUnlimited}
                  className="size-3.5 rounded border-input accent-primary"
                  disabled={submitting}
                  id={tokenUnlimitedId}
                  onChange={(event) => {
                    setTokenCapUnlimited(event.target.checked);
                    setTokenCapError(null);
                    setSubmitError(null);
                  }}
                  type="checkbox"
                />
                <span>Unlimited</span>
              </label>
            </div>
            {!tokenCapUnlimited && (
              <input
                aria-describedby={
                  tokenCapError !== null ? tokenCapErrorId : undefined
                }
                aria-invalid={tokenCapError !== null}
                className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground tabular-nums shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                disabled={submitting}
                id={tokenCapId}
                min={1}
                onChange={(event) => {
                  setTokenCapDraft(event.target.value);
                  setTokenCapError(null);
                  setSubmitError(null);
                }}
                type="number"
                value={tokenCapDraft}
              />
            )}
            <p className="text-xs text-muted-foreground">
              {tokenCapUnlimited
                ? 'No per-user lifetime token cap (the 100M per-session cap still applies).'
                : 'Default 5,000,000 tokens across all sessions ever owned by this user.'}
            </p>
            {tokenCapError !== null && (
              <p
                className="text-xs text-destructive"
                id={tokenCapErrorId}
                role="alert"
              >
                {tokenCapError}
              </p>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor={adminNoteId}>Admin note (optional)</Label>
            <input
              aria-describedby={
                adminNoteError !== null ? adminNoteErrorId : undefined
              }
              aria-invalid={adminNoteError !== null}
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={submitting}
              id={adminNoteId}
              maxLength={INVITE_REQUEST_ADMIN_NOTE_MAX_LENGTH}
              onChange={(event) => {
                setAdminNote(event.target.value);
                setAdminNoteError(null);
                setSubmitError(null);
              }}
              placeholder="e.g. Approved for beta cohort"
              type="text"
              value={adminNote}
            />
            {adminNoteError !== null && (
              <p
                className="text-xs text-destructive"
                id={adminNoteErrorId}
                role="alert"
              >
                {adminNoteError}
              </p>
            )}
          </div>

          <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-muted/30 p-3">
            <label
              className="flex cursor-pointer items-center gap-2 text-sm font-medium text-foreground"
              htmlFor={sendEmailId}
            >
              <input
                checked={sendEmail}
                className="size-4 rounded border-input accent-primary"
                disabled={submitting}
                id={sendEmailId}
                onChange={(event) => setSendEmail(event.target.checked)}
                type="checkbox"
              />
              <span>Send invite via official email</span>
            </label>
            {!smtpConfigured && (
              <p
                className="text-xs leading-relaxed text-warning-foreground"
                data-smtp-unconfigured-notice="true"
              >
                Official email (SMTP) is not configured on this deployment. You
                can still approve and copy the one-time invite link manually.
              </p>
            )}
          </div>

          <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
            <Button
              disabled={submitting}
              onClick={handleClose}
              size="sm"
              type="button"
              variant="outline"
            >
              Cancel
            </Button>
            <Button
              aria-busy={submitting}
              disabled={submitting}
              size="sm"
              type="submit"
              variant="default"
            >
              {submitting
                ? sendEmail
                  ? 'Approving & sending…'
                  : 'Approving…'
                : 'Approve & issue invite'}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
