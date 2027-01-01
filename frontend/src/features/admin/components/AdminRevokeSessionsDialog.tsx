import { useId, useRef } from 'react';
import type { AdminUserSummary } from '@/features/console/admin-types';
import { CloseIcon } from '@/features/console/components/Icons';
import { useDialogA11y } from '@/shared/hooks/useDialogA11y';
import { Button } from '@/UI/Base/button';

export interface AdminRevokeSessionsDialogProps {
  user: AdminUserSummary | null;
  pending: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function AdminRevokeSessionsDialog({
  user,
  pending,
  onConfirm,
  onCancel,
}: AdminRevokeSessionsDialogProps) {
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
        aria-label="Close sign out confirmation overlay"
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
        data-admin-revoke-sessions-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
            {`Sign out “${user.username}” everywhere?`}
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
            This immediately revokes all active browser sessions and WebSockets
            for{' '}
            <span className="font-medium text-foreground">{user.username}</span>
            .
          </p>
          <p className="text-xs text-muted-foreground">
            Their account remains active, their password is unchanged, and their
            published websites remain online.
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
            variant="default"
          >
            {pending ? 'Signing out…' : `Sign out ${user.username}`}
          </Button>
        </div>
      </div>
    </div>
  );
}
