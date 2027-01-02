import { cn } from 'cn';
import { useId } from 'react';
import {
  formatExactTokenCount,
  formatTokenCount,
} from '@/features/admin/admin-utils';
import { Button } from '@/UI/Base/button';

export interface AccountControlsProps {
  username: string;
  pending: boolean;
  error: string | null;
  variant: 'sidebar' | 'header';
  lifetimeTokensUsed?: number;
  maxTotalTokens?: number | null;
  onSignOut: () => void;
  onChangePassword?: () => void;
}

export function AccountControls({
  username,
  pending,
  error,
  variant,
  lifetimeTokensUsed,
  maxTotalTokens,
  onSignOut,
  onChangePassword,
}: AccountControlsProps) {
  const errorId = useId();
  const changePasswordButton = onChangePassword !== undefined && (
    <Button
      className="shrink-0"
      disabled={pending}
      onClick={onChangePassword}
      size="sm"
      type="button"
      variant="outline"
    >
      Change password
    </Button>
  );
  const signOutButton = (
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

  const hasFiniteTokenCap =
    typeof maxTotalTokens === 'number' &&
    Number.isFinite(maxTotalTokens) &&
    maxTotalTokens > 0;
  const usedTokens =
    typeof lifetimeTokensUsed === 'number' &&
    Number.isFinite(lifetimeTokensUsed) &&
    lifetimeTokensUsed >= 0
      ? lifetimeTokensUsed
      : 0;
  const tokenCapRatio = hasFiniteTokenCap
    ? Math.min(1, usedTokens / maxTotalTokens)
    : 0;
  const tokenCapReached = hasFiniteTokenCap && usedTokens >= maxTotalTokens;
  const tokenCapWarning =
    hasFiniteTokenCap && !tokenCapReached && tokenCapRatio >= 0.8;

  if (variant === 'sidebar') {
    return (
      <div className="border-t border-sidebar-border px-4 py-3">
        <div className="flex min-w-0 flex-col gap-2">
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
          {hasFiniteTokenCap && (
            <div
              className="flex min-w-0 flex-col gap-1"
              data-user-token-quota="true"
            >
              <div className="flex items-baseline justify-between gap-2 text-[11px] leading-tight">
                <span className="shrink-0 text-muted-foreground">
                  Token budget
                </span>
                <span
                  className={cn(
                    'truncate font-medium tabular-nums',
                    tokenCapReached
                      ? 'text-destructive'
                      : tokenCapWarning
                        ? 'text-warning-foreground'
                        : 'text-foreground',
                  )}
                  title={`${formatExactTokenCount(usedTokens)} / ${formatExactTokenCount(maxTotalTokens)} tokens`}
                >
                  {`${formatTokenCount(usedTokens)} / ${formatTokenCount(maxTotalTokens)} tokens`}
                </span>
              </div>
              <div
                aria-label={`Lifetime token usage: ${formatExactTokenCount(usedTokens)} of ${formatExactTokenCount(maxTotalTokens)} tokens`}
                aria-valuemax={maxTotalTokens}
                aria-valuemin={0}
                aria-valuenow={Math.min(usedTokens, maxTotalTokens)}
                className="h-1.5 w-full overflow-hidden rounded-full bg-muted"
                role="progressbar"
              >
                <div
                  className={cn(
                    'h-full rounded-full transition-[width] duration-200',
                    tokenCapReached
                      ? 'bg-destructive'
                      : tokenCapWarning
                        ? 'bg-warning'
                        : 'bg-primary',
                  )}
                  style={{ width: `${Math.round(tokenCapRatio * 100)}%` }}
                />
              </div>
              {tokenCapReached && (
                <p className="text-[11px] leading-snug text-destructive">
                  Token limit reached — contact an admin to raise your quota.
                </p>
              )}
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            {changePasswordButton}
            {signOutButton}
          </div>
        </div>
        {errorMessage}
      </div>
    );
  }

  return (
    <div className="flex max-w-full min-w-0 flex-wrap items-center justify-end gap-1.5">
      <span
        className="max-w-24 truncate text-xs text-muted-foreground"
        data-console-username="true"
        title={username}
      >
        {username}
      </span>
      {changePasswordButton}
      {signOutButton}
      {errorMessage}
    </div>
  );
}
