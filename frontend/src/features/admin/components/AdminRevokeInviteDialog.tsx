import { useId, useRef } from 'react';
import type { AdminInviteSummary } from '@/features/console/admin-types';
import { CloseIcon } from '@/features/console/components/Icons';
import { useDialogA11y } from '@/shared/hooks/useDialogA11y';
import { Button } from '@/UI/Base/button';

export interface AdminRevokeInviteDialogProps {
  invite: AdminInviteSummary | null;
  pending: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

export function AdminRevokeInviteDialog({
  invite,
  pending,
  onCancel,
  onConfirm,
}: AdminRevokeInviteDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const cancelButtonRef = useRef<HTMLButtonElement | null>(null);

  useDialogA11y({
    open: invite !== null,
    pending,
    dialogRef,
    initialFocusRef: cancelButtonRef,
    onClose: onCancel,
  });

  if (!invite) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        aria-label="Close revoke invite overlay"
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
        data-admin-revoke-invite-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
            {`Revoke invite “${invite.code_prefix}…”?`}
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
          {invite.note !== '' && (
            <p className="rounded-md border border-border bg-muted/40 px-2.5 py-1.5 text-xs text-foreground">
              {`Note: ${invite.note}`}
            </p>
          )}
          <p>
            Future registrations using this invite code will be blocked
            immediately. Accounts that already registered with this code will
            not be affected.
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
            {pending ? 'Revoking…' : 'Revoke invite'}
          </Button>
        </div>
      </div>
    </div>
  );
}
