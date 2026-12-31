import { useEffect, useId, useRef } from 'react';
import type { AdminUserSummary } from '@/features/console/admin-types';
import { CloseIcon } from '@/features/console/components/Icons';
import { Button } from '@/UI/Base/button';

export interface AdminDisableUserDialogProps {
  user: AdminUserSummary | null;
  pending: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function AdminDisableUserDialog({
  user,
  pending,
  onConfirm,
  onCancel,
}: AdminDisableUserDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!user) return;
    dialogRef.current?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !pending) {
        event.preventDefault();
        onCancel();
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [onCancel, pending, user]);

  if (!user) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        aria-label="Close disable confirmation overlay"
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
        data-admin-disable-user-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
            {`Disable account “${user.username}”?`}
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
          <p>Disabling this account takes effect immediately:</p>
          <ul className="list-disc space-y-1 pl-5 text-foreground">
            <li>
              Immediately disconnects all active browser sessions and
              WebSockets.
            </li>
            <li>
              Takes all published websites and published media offline
              immediately.
            </li>
            <li>Stops all public form submissions for their websites.</li>
          </ul>
          <p className="text-xs text-muted-foreground">
            Draft workspaces, messages, and stored form data are preserved. You
            can re-enable the account later (sites stay offline until manually
            republished).
          </p>
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          <Button
            disabled={pending}
            onClick={onCancel}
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
            {pending ? 'Disabling…' : `Disable ${user.username}`}
          </Button>
        </div>
      </div>
    </div>
  );
}
