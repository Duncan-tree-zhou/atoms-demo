import { useId, useRef } from 'react';
import type { AdminInviteRequestSummary } from '@/features/console/admin-types';
import { CloseIcon } from '@/features/console/components/Icons';
import { useDialogA11y } from '@/shared/hooks/useDialogA11y';
import { Button } from '@/UI/Base/button';

export interface AdminDeleteRequestDialogProps {
  request: AdminInviteRequestSummary | null;
  pending: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

export function AdminDeleteRequestDialog({
  request,
  pending,
  onCancel,
  onConfirm,
}: AdminDeleteRequestDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const cancelButtonRef = useRef<HTMLButtonElement | null>(null);

  useDialogA11y({
    open: request !== null,
    pending,
    dialogRef,
    initialFocusRef: cancelButtonRef,
    onClose: onCancel,
  });

  if (!request) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        aria-label="Close delete request overlay"
        className="absolute inset-0 bg-foreground/35"
        disabled={pending}
        onClick={onCancel}
        type="button"
      />
      <div
        aria-describedby={descriptionId}
        aria-labelledby={titleId}
        aria-modal="true"
        className="relative z-10 flex w-full max-w-md min-w-0 flex-col gap-4 rounded-xl border border-border bg-card p-5 text-card-foreground shadow-xl outline-none"
        data-admin-delete-request-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
            {`Delete request from “${request.applicant_name}”?`}
          </h2>
          <Button
            aria-label="Close dialog"
            disabled={pending}
            onClick={onCancel}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            <CloseIcon />
          </Button>
        </div>

        <div
          className="flex flex-col gap-2 text-sm leading-relaxed text-muted-foreground"
          id={descriptionId}
        >
          <p className="rounded-md border border-border bg-muted/40 px-2.5 py-1.5 text-xs break-all text-foreground">
            {request.email}
          </p>
          <p>
            This permanently deletes the invite request record. Any invite code
            already issued for this request will remain intact under Invites.
          </p>
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          <Button
            disabled={pending}
            onClick={onCancel}
            ref={cancelButtonRef}
            size="sm"
            type="button"
            variant="outline"
          >
            Cancel
          </Button>
          <Button
            aria-busy={pending}
            disabled={pending}
            onClick={onConfirm}
            size="sm"
            type="button"
            variant="destructive"
          >
            {pending ? 'Deleting…' : 'Delete request'}
          </Button>
        </div>
      </div>
    </div>
  );
}
