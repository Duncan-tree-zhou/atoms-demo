import { useId, useRef } from 'react';
import type { AdminUserSummary } from '@/features/console/admin-types';
import { CloseIcon } from '@/features/console/components/Icons';
import { useDialogA11y } from '@/shared/hooks/useDialogA11y';
import { Button } from '@/UI/Base/button';

export interface AdminDeleteUserDialogProps {
  user: AdminUserSummary | null;
  pending: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function AdminDeleteUserDialog({
  user,
  pending,
  onConfirm,
  onCancel,
}: AdminDeleteUserDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const cancelBtnRef = useRef<HTMLButtonElement | null>(null);

  useDialogA11y({
    open: user !== null,
    pending,
    dialogRef,
    initialFocusRef: cancelBtnRef,
    onClose: onCancel,
  });

  if (!user) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        aria-label="Close delete user confirmation overlay"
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
        data-admin-delete-user-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
            {`Delete user “${user.username}”?`}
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
          <p>
            Permanently delete the account{' '}
            <span className="font-medium text-foreground">{user.username}</span>
            ? This cannot be undone.
          </p>
          <p className="text-xs text-muted-foreground">
            Any active sessions and WebSockets for this account will disconnect
            immediately. Accounts that own retained sessions or media assets
            cannot be deleted until those sessions are removed.
          </p>
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          <Button
            disabled={pending}
            onClick={onCancel}
            ref={cancelBtnRef}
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
            {pending ? 'Deleting…' : `Delete ${user.username}`}
          </Button>
        </div>
      </div>
    </div>
  );
}
