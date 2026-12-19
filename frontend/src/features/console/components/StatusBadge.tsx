import { cn } from 'cn';
import type { ConnectionState } from '../chat-state';
import type { SessionStatus } from '../types';

const statusConfig: Record<
  SessionStatus,
  { label: string; badgeClass: string; dotClass: string; pulse: boolean }
> = {
  idle: {
    label: 'Idle',
    badgeClass: 'bg-muted text-muted-foreground',
    dotClass: 'bg-muted-foreground',
    pulse: false,
  },
  queued: {
    label: 'Queued',
    badgeClass: 'bg-warning/15 text-foreground',
    dotClass: 'bg-warning',
    pulse: false,
  },
  generating: {
    label: 'Generating',
    badgeClass: 'bg-info/15 text-foreground',
    dotClass: 'bg-info',
    pulse: true,
  },
  awaiting_plan: {
    label: 'Plan ready',
    badgeClass: 'bg-primary/10 text-foreground',
    dotClass: 'bg-primary',
    pulse: false,
  },
  publishing: {
    label: 'Publishing',
    badgeClass: 'bg-primary/10 text-foreground',
    dotClass: 'bg-primary',
    pulse: true,
  },
  failed: {
    label: 'Failed',
    badgeClass: 'bg-destructive/10 text-destructive',
    dotClass: 'bg-destructive',
    pulse: false,
  },
  deleting: {
    label: 'Deleting',
    badgeClass: 'bg-warning/15 text-foreground',
    dotClass: 'bg-warning',
    pulse: true,
  },
  delete_ready: {
    label: 'Ready to delete',
    badgeClass: 'bg-success/10 text-success',
    dotClass: 'bg-success',
    pulse: false,
  },
  delete_failed: {
    label: 'Delete failed',
    badgeClass: 'bg-destructive/10 text-destructive',
    dotClass: 'bg-destructive',
    pulse: false,
  },
};

export function SessionStatusBadge({
  status,
  className,
}: {
  status: SessionStatus;
  className?: string;
}) {
  const config = statusConfig[status];
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap',
        config.badgeClass,
        className,
      )}
      data-status={status}
    >
      <span
        aria-hidden="true"
        className={cn(
          'size-1.5 shrink-0 rounded-full',
          config.dotClass,
          config.pulse && 'motion-safe:animate-pulse',
        )}
      />
      {config.label}
    </span>
  );
}

const connectionConfig: Record<
  ConnectionState,
  { label: string; dotClass: string }
> = {
  idle: { label: 'Connecting…', dotClass: 'bg-warning' },
  connecting: { label: 'Connecting…', dotClass: 'bg-warning' },
  connected: { label: 'Connected', dotClass: 'bg-success' },
  reconnecting: { label: 'Reconnecting…', dotClass: 'bg-warning' },
  disconnected: { label: 'Disconnected', dotClass: 'bg-destructive' },
};

export function ConnectionBadge({
  connection,
  className,
}: {
  connection: ConnectionState;
  className?: string;
}) {
  const config = connectionConfig[connection];
  return (
    <span
      aria-live="polite"
      className={cn(
        'inline-flex items-center gap-1.5 text-xs font-medium text-muted-foreground',
        className,
      )}
      role="status"
    >
      <span
        aria-hidden="true"
        className={cn(
          'size-1.5 shrink-0 rounded-full',
          config.dotClass,
          connection !== 'connected' && connection !== 'disconnected'
            ? 'motion-safe:animate-pulse'
            : '',
        )}
      />
      {config.label}
    </span>
  );
}
