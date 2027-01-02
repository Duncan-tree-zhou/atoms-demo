import { useCallback, useEffect, useId, useRef, useState } from 'react';
import type { AdminInviteRequestActionResponse } from '@/features/console/admin-types';
import {
  CheckIcon,
  CloseIcon,
  CopyIcon,
} from '@/features/console/components/Icons';
import { timing } from '@/features/console/timing';
import { useDialogA11y } from '@/shared/hooks/useDialogA11y';
import { Button } from '@/UI/Base/button';

export interface AdminInviteIssuedResultDialogProps {
  result: AdminInviteRequestActionResponse | null;
  mode: 'approve' | 'resend';
  onClose: () => void;
}

export function AdminInviteIssuedResultDialog({
  result,
  mode,
  onClose,
}: AdminInviteIssuedResultDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const copyLinkBtnRef = useRef<HTMLButtonElement | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);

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

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearCopyTimer();
    };
  }, [clearCopyTimer]);

  const resultCode = result?.code ?? null;
  useEffect(() => {
    if (resultCode === null) {
      clearCopyTimer();
      setCopiedTarget(null);
      setCopyFeedback(null);
    }
  }, [clearCopyTimer, resultCode]);

  const handleClose = useCallback(() => {
    clearCopyTimer();
    setCopiedTarget(null);
    setCopyFeedback(null);
    onClose();
  }, [clearCopyTimer, onClose]);

  useDialogA11y({
    open: result !== null,
    pending: false,
    dialogRef,
    initialFocusRef: copyLinkBtnRef,
    onClose: handleClose,
  });

  if (!result) return null;

  const deliveryStatus = result.request.email_delivery_status;
  const heading =
    mode === 'resend' ? 'Invite reissued' : 'Invite request approved';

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

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        aria-label="Close issued invite overlay"
        className="absolute inset-0 bg-foreground/35"
        onClick={handleClose}
        type="button"
      />
      <div
        aria-describedby={descriptionId}
        aria-labelledby={titleId}
        aria-modal="true"
        className="relative z-10 flex max-h-[calc(100dvh-2rem)] w-full max-w-md min-w-0 flex-col gap-4 overflow-y-auto rounded-xl border border-border bg-card p-5 text-card-foreground shadow-xl outline-none"
        data-admin-invite-issued-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
              {heading}
            </h2>
            <p
              className="text-xs leading-relaxed wrap-break-word text-muted-foreground"
              id={descriptionId}
            >
              {`Single-use invite issued for ${result.request.applicant_name} (${result.request.email}).`}
            </p>
          </div>
          <Button
            aria-label="Close dialog"
            onClick={handleClose}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            <CloseIcon />
          </Button>
        </div>

        {result.email_sent && deliveryStatus === 'sent' ? (
          <div
            className="rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-xs leading-relaxed text-foreground"
            data-email-delivery-banner="sent"
            role="status"
          >
            {`Official invite email sent to ${result.request.email}.`}
          </div>
        ) : deliveryStatus === 'failed' || result.email_error !== null ? (
          <div
            className="flex flex-col gap-1 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs leading-relaxed text-destructive"
            data-email-delivery-banner="failed"
            role="alert"
          >
            <p className="font-medium">
              Official email delivery failed. The invite code was still created.
            </p>
            {result.email_error !== null && (
              <p className="wrap-break-word">{result.email_error}</p>
            )}
            <p className="text-foreground/80">
              Copy the link or code below to share manually, or use Reissue
              &amp; Resend later.
            </p>
          </div>
        ) : (
          <div
            className="rounded-lg border border-border bg-muted/50 px-3 py-2 text-xs leading-relaxed text-foreground"
            data-email-delivery-banner="not_sent"
            role="status"
          >
            Invite code created without sending an email. Share the link or code
            below manually.
          </div>
        )}

        <div className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs leading-relaxed text-foreground">
          This full invite code is shown <strong>once only</strong> and cannot
          be retrieved again after closing this dialog.
        </div>

        <div className="flex min-w-0 flex-col gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">
            Invite code
          </span>
          <code
            className="block w-full rounded-md border border-border bg-muted/50 px-3 py-2 font-mono text-sm break-all text-foreground select-all"
            data-issued-invite-code="true"
          >
            {result.code}
          </code>
        </div>

        <div className="flex min-w-0 flex-col gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">
            Shareable registration link
          </span>
          <code
            className="block w-full rounded-md border border-border bg-muted/50 px-3 py-2 font-mono text-xs break-all text-foreground select-all"
            data-issued-invite-url="true"
          >
            {result.invite_url}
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
              void handleCopy('code', result.code);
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
              void handleCopy('link', result.invite_url);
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
    </div>
  );
}
