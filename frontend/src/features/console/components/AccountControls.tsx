import { cn } from 'cn';
import { useId } from 'react';
import { Button } from '@/UI/Base/button';

export interface AccountControlsProps {
  username: string;
  pending: boolean;
  error: string | null;
  variant: 'sidebar' | 'header';
  onSignOut: () => void;
}

export function AccountControls({
  username,
  pending,
  error,
  variant,
  onSignOut,
}: AccountControlsProps) {
  const errorId = useId();
  const button = (
    <Button
      aria-busy={pending}
      aria-describedby={error !== null ? errorId : undefined}
      className="shrink-0"
      disabled={pending}
      onClick={onSignOut}
      size="sm"
      type="button"
      variant="outline"
    >
      {pending ? 'Signing out…' : 'Sign out'}
    </Button>
  );
  const errorMessage = error !== null && (
    <p
      className={cn(
        'text-xs leading-relaxed wrap-break-word text-destructive',
        variant === 'sidebar' ? 'mt-2' : 'w-full text-right',
      )}
      id={errorId}
      role="alert"
    >
      {error}
    </p>
  );

  if (variant === 'sidebar') {
    return (
      <div className="border-t border-sidebar-border px-4 py-3">
        <div className="flex min-w-0 items-center justify-between gap-2">
          <div className="min-w-0">
            <p className="text-xs text-muted-foreground">Signed in as</p>
            <p
              className="truncate text-sm font-medium"
              data-console-username="true"
              title={username}
            >
              {username}
            </p>
          </div>
          {button}
        </div>
        {errorMessage}
      </div>
    );
  }

  return (
    <div className="flex min-w-0 flex-wrap items-center justify-end gap-2">
      <span
        className="max-w-24 truncate text-xs text-muted-foreground"
        data-console-username="true"
        title={username}
      >
        {username}
      </span>
      {button}
      {errorMessage}
    </div>
  );
}
