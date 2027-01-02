import {
  type FormEvent,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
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

export interface AdminResendRequestDialogProps {
  request: AdminInviteRequestSummary | null;
  smtpConfigured: boolean;
  api: ConsoleApi;
  onClose: () => void;
  onResent: (result: AdminInviteRequestActionResponse) => void;
}

export function AdminResendRequestDialog({
  request,
  smtpConfigured,
  api,
  onClose,
  onResent,
}: AdminResendRequestDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const cancelButtonRef = useRef<HTMLButtonElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const submittingRef = useRef(false);
  const mountedRef = useRef(true);

  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const resetState = useCallback(() => {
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
      resetState();
      return;
    }
    abortRef.current?.abort();
    abortRef.current = null;
    resetState();
  }, [requestId, resetState]);

  const handleClose = useCallback(() => {
    if (submittingRef.current) return;
    resetState();
    onClose();
  }, [onClose, resetState]);

  useDialogA11y({
    open: request !== null,
    pending: submitting,
    dialogRef,
    initialFocusRef: cancelButtonRef,
    onClose: handleClose,
  });

  if (!request) return null;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submittingRef.current) return;

    submittingRef.current = true;
    setSubmitting(true);
    setSubmitError(null);
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const result = await api.resendAdminInviteRequest(
        request.id,
        {},
        controller.signal,
      );
      if (!mountedRef.current) return;
      if (abortRef.current === controller) abortRef.current = null;
      resetState();
      onResent(result);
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
        aria-label="Close reissue invite overlay"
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
        data-admin-resend-request-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
            {`Reissue & resend invite for ${request.applicant_name}?`}
          </h2>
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

        <form className="flex flex-col gap-3.5" onSubmit={handleSubmit}>
          {submitError !== null && (
            <div
              className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm leading-relaxed wrap-break-word text-destructive"
              role="alert"
            >
              {submitError}
            </div>
          )}

          <div
            className="flex flex-col gap-2 text-sm leading-relaxed text-muted-foreground"
            id={descriptionId}
          >
            <p>
              {request.issued_invite !== null
                ? `This will immediately revoke the previous unused invite (${request.issued_invite.code_prefix}…), generate a fresh single-use invite code with the same quotas, and email it to ${request.email}.`
                : `This will generate a fresh single-use invite code and email it to ${request.email}.`}
            </p>
            {!smtpConfigured && (
              <p className="rounded-md border border-warning/40 bg-warning/10 px-2.5 py-1.5 text-xs text-foreground">
                Official email (SMTP) is not configured on this deployment. A
                new invite code will still be generated for you to copy
                manually.
              </p>
            )}
          </div>

          <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
            <Button
              disabled={submitting}
              onClick={handleClose}
              ref={cancelButtonRef}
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
              {submitting ? 'Reissuing…' : 'Reissue & Resend'}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
