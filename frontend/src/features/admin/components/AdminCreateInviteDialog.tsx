import {
  type FormEvent,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import { codePointLength } from '@/features/auth/password-utils';
import type {
  AdminInviteCreateResponse,
  AdminInviteSummary,
} from '@/features/console/admin-types';
import type { ConsoleApi } from '@/features/console/api';
import {
  CheckIcon,
  CloseIcon,
  CopyIcon,
} from '@/features/console/components/Icons';
import {
  describeConsoleError,
  isAbortError,
  isForbiddenError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { timing } from '@/features/console/timing';
import { useDialogA11y } from '@/shared/hooks/useDialogA11y';
import { Button } from '@/UI/Base/button';
import { Label } from '@/UI/Base/label';

const MIN_MAX_USES = 1;
const MAX_MAX_USES = 1000;
const DEFAULT_MAX_USES = 1;

const MIN_EXPIRY_HOURS = 1;
const MAX_EXPIRY_HOURS = 8760;

const MIN_SESSIONS = 1;
const MAX_SESSIONS = 100;
const DEFAULT_SESSIONS = 3;

const DEFAULT_TOKEN_CAP = 5_000_000;
const MAX_NOTE_LENGTH = 200;

type ExpiryPreset = '24' | '168' | '720' | 'never' | 'custom';

function hasAsciiControlChars(value: string): boolean {
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (code !== undefined && (code < 0x20 || code === 0x7f)) return true;
  }
  return false;
}

function parsePositiveSafeInt(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number(trimmed);
  if (!Number.isSafeInteger(parsed) || parsed < 1) return null;
  return parsed;
}

export interface AdminCreateInviteDialogProps {
  open: boolean;
  api: ConsoleApi;
  onClose: () => void;
  onCreated: (invite: AdminInviteSummary) => void;
}

export function AdminCreateInviteDialog({
  open,
  api,
  onClose,
  onCreated,
}: AdminCreateInviteDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const noteId = useId();
  const noteErrorId = useId();
  const maxUsesId = useId();
  const maxUsesErrorId = useId();
  const expiryPresetId = useId();
  const customHoursId = useId();
  const customHoursErrorId = useId();
  const sessionsId = useId();
  const sessionsErrorId = useId();
  const tokenCapId = useId();
  const tokenCapErrorId = useId();
  const tokenUnlimitedId = useId();

  const dialogRef = useRef<HTMLDivElement | null>(null);
  const noteInputRef = useRef<HTMLInputElement | null>(null);
  const copyLinkBtnRef = useRef<HTMLButtonElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const submittingRef = useRef(false);
  const mountedRef = useRef(true);

  const [note, setNote] = useState('');
  const [maxUsesDraft, setMaxUsesDraft] = useState(String(DEFAULT_MAX_USES));
  const [expiryPreset, setExpiryPreset] = useState<ExpiryPreset>('168');
  const [customHoursDraft, setCustomHoursDraft] = useState('48');
  const [sessionsDraft, setSessionsDraft] = useState(String(DEFAULT_SESSIONS));
  const [tokenCapUnlimited, setTokenCapUnlimited] = useState(false);
  const [tokenCapDraft, setTokenCapDraft] = useState(String(DEFAULT_TOKEN_CAP));

  const [noteError, setNoteError] = useState<string | null>(null);
  const [maxUsesError, setMaxUsesError] = useState<string | null>(null);
  const [customHoursError, setCustomHoursError] = useState<string | null>(null);
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [tokenCapError, setTokenCapError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const [createdResult, setCreatedResult] =
    useState<AdminInviteCreateResponse | null>(null);
  const [copiedTarget, setCopiedTarget] = useState<'link' | 'code' | null>(
    null,
  );
  const [copyFeedback, setCopyFeedback] = useState<string | null>(null);

  const clearCopyTimer = useCallback(() => {
    if (copyTimerRef.current !== null) {
      clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
  }, []);

  const resetAll = useCallback(() => {
    clearCopyTimer();
    setNote('');
    setMaxUsesDraft(String(DEFAULT_MAX_USES));
    setExpiryPreset('168');
    setCustomHoursDraft('48');
    setSessionsDraft(String(DEFAULT_SESSIONS));
    setTokenCapUnlimited(false);
    setTokenCapDraft(String(DEFAULT_TOKEN_CAP));
    setNoteError(null);
    setMaxUsesError(null);
    setCustomHoursError(null);
    setSessionsError(null);
    setTokenCapError(null);
    setSubmitError(null);
    setSubmitting(false);
    submittingRef.current = false;
    setCreatedResult(null);
    setCopiedTarget(null);
    setCopyFeedback(null);
  }, [clearCopyTimer]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearCopyTimer();
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [clearCopyTimer]);

  useEffect(() => {
    if (!open) {
      abortRef.current?.abort();
      abortRef.current = null;
      resetAll();
    }
  }, [open, resetAll]);

  useEffect(() => {
    if (createdResult !== null) {
      copyLinkBtnRef.current?.focus();
    }
  }, [createdResult]);

  const handleClose = useCallback(() => {
    if (submittingRef.current) return;
    resetAll();
    onClose();
  }, [onClose, resetAll]);

  useDialogA11y({
    open,
    pending: submitting,
    dialogRef,
    initialFocusRef: createdResult !== null ? copyLinkBtnRef : noteInputRef,
    onClose: handleClose,
  });

  if (!open) return null;

  const fullInviteUrl =
    createdResult !== null
      ? `${window.location.origin}${createdResult.invite_path}`
      : '';

  const handleCopy = async (target: 'link' | 'code', value: string) => {
    clearCopyTimer();
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error('Clipboard unavailable');
      }
      await navigator.clipboard.writeText(value);
      if (!mountedRef.current) return;
      setCopiedTarget(target);
      setCopyFeedback(
        target === 'link'
          ? 'Invite link copied to clipboard.'
          : 'Invite code copied to clipboard.',
      );
      copyTimerRef.current = setTimeout(() => {
        if (!mountedRef.current) return;
        setCopiedTarget(null);
      }, timing.copiedFeedbackMs);
    } catch {
      if (!mountedRef.current) return;
      setCopiedTarget(null);
      setCopyFeedback(
        target === 'link'
          ? 'Could not copy invite link. Copy it manually.'
          : 'Could not copy invite code. Copy it manually.',
      );
    }
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submittingRef.current) return;

    const trimmedNote = note.trim();
    let nextNoteError: string | null = null;
    if (
      codePointLength(trimmedNote) > MAX_NOTE_LENGTH ||
      hasAsciiControlChars(trimmedNote)
    ) {
      nextNoteError = `Note must be at most ${MAX_NOTE_LENGTH} printable characters.`;
    }

    let nextMaxUsesError: string | null = null;
    let parsedMaxUses = DEFAULT_MAX_USES;
    if (!/^\d+$/.test(maxUsesDraft.trim())) {
      nextMaxUsesError = `Enter a whole number between ${MIN_MAX_USES} and ${MAX_MAX_USES}.`;
    } else {
      parsedMaxUses = Number.parseInt(maxUsesDraft.trim(), 10);
      if (parsedMaxUses < MIN_MAX_USES || parsedMaxUses > MAX_MAX_USES) {
        nextMaxUsesError = `Max uses must be between ${MIN_MAX_USES} and ${MAX_MAX_USES}.`;
      }
    }

    let nextCustomHoursError: string | null = null;
    let expiresInHours: number | null = 168;
    if (expiryPreset === 'never') {
      expiresInHours = null;
    } else if (expiryPreset === 'custom') {
      if (!/^\d+$/.test(customHoursDraft.trim())) {
        nextCustomHoursError = `Enter whole hours between ${MIN_EXPIRY_HOURS} and ${MAX_EXPIRY_HOURS}.`;
      } else {
        const parsed = Number.parseInt(customHoursDraft.trim(), 10);
        if (parsed < MIN_EXPIRY_HOURS || parsed > MAX_EXPIRY_HOURS) {
          nextCustomHoursError = `Expiry must be between ${MIN_EXPIRY_HOURS} and ${MAX_EXPIRY_HOURS} hours.`;
        } else {
          expiresInHours = parsed;
        }
      }
    } else {
      expiresInHours = Number.parseInt(expiryPreset, 10);
    }

    let nextSessionsError: string | null = null;
    let parsedSessions = DEFAULT_SESSIONS;
    if (!/^\d+$/.test(sessionsDraft.trim())) {
      nextSessionsError = `Enter a whole number between ${MIN_SESSIONS} and ${MAX_SESSIONS}.`;
    } else {
      parsedSessions = Number.parseInt(sessionsDraft.trim(), 10);
      if (parsedSessions < MIN_SESSIONS || parsedSessions > MAX_SESSIONS) {
        nextSessionsError = `Default sessions must be between ${MIN_SESSIONS} and ${MAX_SESSIONS}.`;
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

    setNoteError(nextNoteError);
    setMaxUsesError(nextMaxUsesError);
    setCustomHoursError(nextCustomHoursError);
    setSessionsError(nextSessionsError);
    setTokenCapError(nextTokenCapError);
    setSubmitError(null);

    if (
      nextNoteError !== null ||
      nextMaxUsesError !== null ||
      nextCustomHoursError !== null ||
      nextSessionsError !== null ||
      nextTokenCapError !== null
    ) {
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const result = await api.createAdminInvite(
        {
          note: trimmedNote,
          max_uses: parsedMaxUses,
          expires_in_hours: expiresInHours,
          default_max_retained_sessions: parsedSessions,
          default_max_total_tokens: parsedTokenCap,
        },
        controller.signal,
      );
      if (!mountedRef.current) return;
      if (abortRef.current === controller) abortRef.current = null;
      submittingRef.current = false;
      setSubmitting(false);
      setCreatedResult(result);
      onCreated(result.invite);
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
        aria-label="Close create invite overlay"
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
        data-admin-create-invite-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
              {createdResult !== null
                ? 'Invite code created'
                : 'Create invite code'}
            </h2>
            <p
              className="text-xs leading-relaxed text-muted-foreground"
              id={descriptionId}
            >
              {createdResult !== null
                ? 'Share this link or code with your invited user. The full code will not be shown again.'
                : 'Generate a single-use or multi-use invite code with default account quotas.'}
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

        {createdResult !== null ? (
          <div
            className="flex min-w-0 flex-col gap-4"
            data-invite-created-panel="true"
          >
            <div className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs leading-relaxed text-foreground">
              This full invite code is shown <strong>once only</strong> and
              cannot be retrieved again after closing this dialog.
            </div>

            <div className="flex min-w-0 flex-col gap-1.5">
              <span className="text-xs font-medium text-muted-foreground">
                Invite code
              </span>
              <code
                className="block w-full rounded-md border border-border bg-muted/50 px-3 py-2 font-mono text-sm break-all text-foreground select-all"
                data-created-invite-code="true"
              >
                {createdResult.code}
              </code>
            </div>

            <div className="flex min-w-0 flex-col gap-1.5">
              <span className="text-xs font-medium text-muted-foreground">
                Shareable registration link
              </span>
              <code
                className="block w-full rounded-md border border-border bg-muted/50 px-3 py-2 font-mono text-xs break-all text-foreground select-all"
                data-created-invite-link="true"
              >
                {fullInviteUrl}
              </code>
            </div>

            {copyFeedback !== null && (
              <p
                aria-live="polite"
                className="text-xs text-muted-foreground"
                role="status"
              >
                {copyFeedback}
              </p>
            )}

            <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
              <Button
                onClick={() => {
                  void handleCopy('code', createdResult.code);
                }}
                size="sm"
                type="button"
                variant="outline"
              >
                {copiedTarget === 'code' ? (
                  <CheckIcon className="size-3.5" />
                ) : (
                  <CopyIcon className="size-3.5" />
                )}
                {copiedTarget === 'code' ? 'Code copied' : 'Copy Code'}
              </Button>
              <Button
                onClick={() => {
                  void handleCopy('link', fullInviteUrl);
                }}
                ref={copyLinkBtnRef}
                size="sm"
                type="button"
                variant="default"
              >
                {copiedTarget === 'link' ? (
                  <CheckIcon className="size-3.5" />
                ) : (
                  <CopyIcon className="size-3.5" />
                )}
                {copiedTarget === 'link' ? 'Link copied' : 'Copy Invite Link'}
              </Button>
              <Button
                onClick={handleClose}
                size="sm"
                type="button"
                variant="outline"
              >
                Done
              </Button>
            </div>
          </div>
        ) : (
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

            <div className="flex flex-col gap-1.5">
              <Label htmlFor={noteId}>Note (optional)</Label>
              <input
                aria-describedby={noteError !== null ? noteErrorId : undefined}
                aria-invalid={noteError !== null}
                className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                disabled={submitting}
                id={noteId}
                maxLength={MAX_NOTE_LENGTH}
                onChange={(event) => {
                  setNote(event.target.value);
                  setNoteError(null);
                  setSubmitError(null);
                }}
                placeholder="e.g. Beta cohort wave 1"
                ref={noteInputRef}
                type="text"
                value={note}
              />
              {noteError !== null && (
                <p
                  className="text-xs text-destructive"
                  id={noteErrorId}
                  role="alert"
                >
                  {noteError}
                </p>
              )}
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={maxUsesId}>Max uses</Label>
                <input
                  aria-describedby={
                    maxUsesError !== null ? maxUsesErrorId : undefined
                  }
                  aria-invalid={maxUsesError !== null}
                  className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground tabular-nums shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                  disabled={submitting}
                  id={maxUsesId}
                  max={MAX_MAX_USES}
                  min={MIN_MAX_USES}
                  onChange={(event) => {
                    setMaxUsesDraft(event.target.value);
                    setMaxUsesError(null);
                    setSubmitError(null);
                  }}
                  type="number"
                  value={maxUsesDraft}
                />
                {maxUsesError !== null && (
                  <p
                    className="text-xs text-destructive"
                    id={maxUsesErrorId}
                    role="alert"
                  >
                    {maxUsesError}
                  </p>
                )}
              </div>

              <div className="flex flex-col gap-1.5">
                <Label htmlFor={expiryPresetId}>Expires in</Label>
                <select
                  className="h-9 w-full rounded-md border border-input bg-background px-2.5 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                  disabled={submitting}
                  id={expiryPresetId}
                  onChange={(event) => {
                    setExpiryPreset(event.target.value as ExpiryPreset);
                    setCustomHoursError(null);
                    setSubmitError(null);
                  }}
                  value={expiryPreset}
                >
                  <option value="24">24 hours</option>
                  <option value="168">7 days</option>
                  <option value="720">30 days</option>
                  <option value="never">Never</option>
                  <option value="custom">Custom hours</option>
                </select>
              </div>
            </div>

            {expiryPreset === 'custom' && (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={customHoursId}>Custom expiry (hours)</Label>
                <input
                  aria-describedby={
                    customHoursError !== null ? customHoursErrorId : undefined
                  }
                  aria-invalid={customHoursError !== null}
                  className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground tabular-nums shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                  disabled={submitting}
                  id={customHoursId}
                  max={MAX_EXPIRY_HOURS}
                  min={MIN_EXPIRY_HOURS}
                  onChange={(event) => {
                    setCustomHoursDraft(event.target.value);
                    setCustomHoursError(null);
                    setSubmitError(null);
                  }}
                  type="number"
                  value={customHoursDraft}
                />
                <p className="text-xs text-muted-foreground">
                  {`Allowed range: ${MIN_EXPIRY_HOURS}–${MAX_EXPIRY_HOURS} hours (up to 1 year).`}
                </p>
                {customHoursError !== null && (
                  <p
                    className="text-xs text-destructive"
                    id={customHoursErrorId}
                    role="alert"
                  >
                    {customHoursError}
                  </p>
                )}
              </div>
            )}

            <div className="flex flex-col gap-1.5">
              <Label htmlFor={sessionsId}>Default max retained sessions</Label>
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
                <Label htmlFor={tokenCapId}>Default lifetime token cap</Label>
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
                  ? 'Invited users will have no lifetime token cap (the 100M per-session cap still applies).'
                  : 'Default 5,000,000 tokens across all sessions ever owned by the invited user.'}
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

            <div className="flex flex-wrap items-center justify-end gap-2 pt-2">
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
                {submitting ? 'Creating…' : 'Create invite'}
              </Button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
