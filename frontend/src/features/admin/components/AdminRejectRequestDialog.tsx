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
import type { AdminInviteRequestSummary } from '@/features/console/admin-types';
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

export interface AdminRejectRequestDialogProps {
  request: AdminInviteRequestSummary | null;
  api: ConsoleApi;
  onClose: () => void;
  onRejected: (updated: AdminInviteRequestSummary) => void;
}

export function AdminRejectRequestDialog({
  request,
  api,
  onClose,
  onRejected,
}: AdminRejectRequestDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const noteId = useId();
  const noteErrorId = useId();

  const dialogRef = useRef<HTMLDivElement | null>(null);
  const noteInputRef = useRef<HTMLInputElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const submittingRef = useRef(false);
  const mountedRef = useRef(true);

  const [adminNote, setAdminNote] = useState('');
  const [noteError, setNoteError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const resetForm = useCallback(() => {
    setAdminNote('');
    setNoteError(null);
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
      resetForm();
      return;
    }
    abortRef.current?.abort();
    abortRef.current = null;
    resetForm();
  }, [requestId, resetForm]);

  const handleClose = useCallback(() => {
    if (submittingRef.current) return;
    resetForm();
    onClose();
  }, [onClose, resetForm]);

  useDialogA11y({
    open: request !== null,
    pending: submitting,
    dialogRef,
    initialFocusRef: noteInputRef,
    onClose: handleClose,
  });

  if (!request) return null;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submittingRef.current) return;

    const trimmedNote = adminNote.trim();
    if (
      codePointLength(trimmedNote) > INVITE_REQUEST_ADMIN_NOTE_MAX_LENGTH ||
      hasAsciiControlChars(trimmedNote)
    ) {
      setNoteError(
        `Admin note must be at most ${INVITE_REQUEST_ADMIN_NOTE_MAX_LENGTH} printable characters.`,
      );
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    setNoteError(null);
    setSubmitError(null);
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const updated = await api.rejectAdminInviteRequest(
        request.id,
        { admin_note: trimmedNote === '' ? null : trimmedNote },
        controller.signal,
      );
      if (!mountedRef.current) return;
      if (abortRef.current === controller) abortRef.current = null;
      resetForm();
      onRejected(updated);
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
        aria-label="Close reject request overlay"
        className="absolute inset-0 bg-foreground/35"
        disabled={submitting}
        onClick={handleClose}
        type="button"
      />
      <div
        aria-describedby={descriptionId}
        aria-labelledby={titleId}
        aria-modal="true"
        className="relative z-10 flex w-full max-w-md min-w-0 flex-col gap-4 rounded-xl border border-border bg-card p-5 text-card-foreground shadow-xl outline-none"
        data-admin-reject-request-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
              {`Reject request from ${request.applicant_name}?`}
            </h2>
            <p
              className="text-xs leading-relaxed text-muted-foreground"
              id={descriptionId}
            >
              Rejecting marks this request as rejected for internal records. No
              email will be sent and no invite code will be created.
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
            <Label htmlFor={noteId}>Admin note (optional)</Label>
            <input
              aria-describedby={noteError !== null ? noteErrorId : undefined}
              aria-invalid={noteError !== null}
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={submitting}
              id={noteId}
              maxLength={INVITE_REQUEST_ADMIN_NOTE_MAX_LENGTH}
              onChange={(event) => {
                setAdminNote(event.target.value);
                setNoteError(null);
                setSubmitError(null);
              }}
              placeholder="e.g. Outside current beta scope"
              ref={noteInputRef}
              type="text"
              value={adminNote}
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
              variant="destructive"
            >
              {submitting ? 'Rejecting…' : 'Reject request'}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
