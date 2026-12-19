import { cn } from 'cn';
import { useEffect, useState } from 'react';
import type {
  ProgressPlanItem,
  ProgressSnapshot,
  ProgressStage,
  ProgressStatus,
} from '../types';
import { AlertIcon, CheckIcon, StopIcon } from './Icons';

const STAGE_LABELS: Record<ProgressStage, string> = {
  analyzing: 'Analyzing',
  planning: 'Planning',
  building: 'Building',
  checking: 'Checking',
  wrapping_up: 'Wrapping up',
};

export type ProgressPlaceholder = 'queued' | 'generating';

const PLACEHOLDER_COPY: Record<
  ProgressPlaceholder,
  { badge: string; detail: string; title: string }
> = {
  queued: {
    badge: 'Queued',
    detail: 'Your request is queued and will start as soon as a slot is free.',
    title: 'Waiting for a generation slot…',
  },
  generating: {
    badge: 'In progress',
    detail: 'Aether is reading your request and planning the work.',
    title: 'Working on your request…',
  },
};

export function formatElapsed(elapsedMs: number): string {
  const totalSeconds = Math.floor(Math.max(0, elapsedMs) / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, '0')}`;
}

export function Spinner({ className }: { className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        'inline-block size-3.5 shrink-0 rounded-full border-2 border-current border-t-transparent motion-safe:animate-spin',
        className,
      )}
    />
  );
}

function ElapsedTimer({ startedAt }: { startedAt: number | null }) {
  const [fallbackStart] = useState(() => Date.now());
  const start = startedAt ?? fallbackStart;
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);

  const elapsed = formatElapsed(now - start);
  return (
    <span
      aria-label={`Elapsed time ${elapsed}`}
      className="tabular-nums"
      role="timer"
    >
      Elapsed {elapsed}
    </span>
  );
}

function StatusBadge({
  status,
  placeholder,
}: {
  status: ProgressStatus;
  placeholder: ProgressPlaceholder | null;
}) {
  if (status === 'done') {
    return (
      <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-success/15 px-2 py-0.5 text-[11px] font-medium text-foreground sm:text-xs">
        <CheckIcon className="size-3.5 text-success" />
        Done
      </span>
    );
  }
  if (status === 'error') {
    return (
      <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-destructive/10 px-2 py-0.5 text-[11px] font-medium text-destructive sm:text-xs">
        <AlertIcon className="size-3.5" />
        Error
      </span>
    );
  }
  if (status === 'cancelled') {
    return (
      <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-warning/15 px-2 py-0.5 text-[11px] font-medium text-foreground sm:text-xs">
        <StopIcon className="size-3.5 text-warning" />
        Cancelled
      </span>
    );
  }
  return (
    <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-info/10 px-2 py-0.5 text-[11px] font-medium text-info sm:text-xs">
      <Spinner className="size-3" />
      {placeholder === 'queued' ? 'Queued' : 'In progress'}
    </span>
  );
}

function statusToneClass(status: ProgressStatus): string {
  switch (status) {
    case 'done':
      return 'border-success/30 bg-success/5';
    case 'error':
      return 'border-destructive/40 bg-destructive/5';
    case 'cancelled':
      return 'border-warning/40 bg-warning/5';
    default:
      return 'border-info/30 bg-info/5';
  }
}

function PlanItemRow({
  item,
  overallRunning,
}: {
  item: ProgressPlanItem;
  overallRunning: boolean;
}) {
  const done = item.status === 'done';
  const inProgress = item.status === 'in_progress';
  const current = inProgress && overallRunning;
  const statusText = done
    ? 'Done'
    : item.status === 'pending'
      ? 'Pending'
      : overallRunning
        ? 'In progress'
        : 'In progress, stopped';

  return (
    <li
      aria-current={current ? 'step' : undefined}
      className={cn(
        'flex min-w-0 items-start gap-2 rounded-md px-1 py-0.5 text-xs leading-relaxed sm:text-sm',
        done && 'text-foreground',
        current && 'bg-info/10 font-medium text-foreground',
        inProgress && !overallRunning && 'text-muted-foreground',
        item.status === 'pending' && 'text-muted-foreground',
      )}
    >
      <span
        aria-hidden="true"
        className="mt-0.5 flex size-4 shrink-0 items-center justify-center"
      >
        {done ? (
          <CheckIcon className="size-3.5 text-success" />
        ) : current ? (
          <Spinner className="size-3 text-info" />
        ) : (
          <span
            className={cn(
              'size-2 rounded-full border',
              inProgress
                ? 'border-muted-foreground bg-muted-foreground/40'
                : 'border-muted-foreground/50',
            )}
          />
        )}
      </span>
      <span className="min-w-0 flex-1 wrap-break-word">{item.label}</span>
      <span className="sr-only">{statusText}</span>
    </li>
  );
}

export interface ProgressCardProps {
  progress: ProgressSnapshot | null;
  placeholder: ProgressPlaceholder | null;
  startedAt: number | null;
}

export function ProgressCard({
  progress,
  placeholder,
  startedAt,
}: ProgressCardProps) {
  const placeholderKey = placeholder ?? 'generating';
  const placeholderCopy = PLACEHOLDER_COPY[placeholderKey];
  const status: ProgressStatus = progress?.status ?? 'running';
  const running = status === 'running';
  const title = progress ? progress.title : placeholderCopy.title;
  const detail = progress ? progress.detail : placeholderCopy.detail;

  return (
    <section
      aria-label={`Progress: ${title}`}
      className={cn(
        'w-full min-w-0 rounded-xl border px-3 py-3 text-sm text-card-foreground shadow-xs sm:px-4',
        statusToneClass(status),
      )}
    >
      <div
        aria-atomic="true"
        aria-live="polite"
        className="flex min-w-0 flex-col gap-1.5"
      >
        <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
          <h2 className="min-w-0 flex-1 text-sm leading-snug font-semibold wrap-break-word">
            {title}
          </h2>
          <StatusBadge
            placeholder={progress ? null : placeholderKey}
            status={status}
          />
        </div>
        {detail !== null && detail !== '' && (
          <p className="text-xs leading-relaxed wrap-break-word text-muted-foreground sm:text-sm">
            {detail}
          </p>
        )}
        {progress && (
          <span className="sr-only">Stage: {STAGE_LABELS[progress.stage]}</span>
        )}
      </div>

      {running && (
        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5">
            <Spinner className="size-3 text-info" />
            <span>
              {progress
                ? 'Working'
                : placeholderKey === 'queued'
                  ? 'Waiting for a free slot'
                  : 'Starting'}
            </span>
          </span>
          <ElapsedTimer startedAt={startedAt} />
        </div>
      )}

      {progress && progress.plan.length > 0 && (
        <ol
          aria-label="Progress plan"
          className="mt-3 flex min-w-0 flex-col gap-1.5"
        >
          {progress.plan.map((item) => (
            <PlanItemRow item={item} key={item.id} overallRunning={running} />
          ))}
        </ol>
      )}
    </section>
  );
}
