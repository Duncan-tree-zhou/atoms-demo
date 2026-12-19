import { cn } from 'cn';
import { Button } from '@/UI/Base/button';
import type { Plan, PlanStatus } from '../types';
import { Spinner } from './ProgressCard';

const PLAN_STATUS_COPY: Record<
  PlanStatus,
  { label: string; className: string; dotClassName: string }
> = {
  pending: {
    label: 'Pending',
    className: 'bg-warning/15 text-foreground',
    dotClassName: 'bg-warning',
  },
  approved: {
    label: 'Approved',
    className: 'bg-success/15 text-foreground',
    dotClassName: 'bg-success',
  },
  superseded: {
    label: 'Superseded',
    className: 'bg-muted text-muted-foreground',
    dotClassName: 'bg-muted-foreground',
  },
};

export interface PlanCardProps {
  plan: Plan;
  canApprove: boolean;
  approvePending: boolean;
  onApprove: (planId: string) => void;
  onModify: () => void;
}

export function PlanCard({
  plan,
  canApprove,
  approvePending,
  onApprove,
  onModify,
}: PlanCardProps) {
  const statusCopy = PLAN_STATUS_COPY[plan.status];
  const showActions = plan.status === 'pending' && canApprove;
  const showInactiveNote = plan.status === 'pending' && !canApprove;

  return (
    <section
      aria-label={`Plan: ${plan.title}`}
      className="w-full min-w-0 rounded-xl border border-primary/20 bg-card px-3 py-3 text-sm text-card-foreground shadow-xs sm:px-4"
      data-plan-id={plan.plan_id}
      data-plan-status={plan.status}
    >
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <p className="text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
            Plan
          </p>
          <h2 className="min-w-0 text-sm leading-snug font-semibold wrap-break-word sm:text-base">
            {plan.title}
          </h2>
        </div>
        <span
          aria-live="polite"
          className={cn(
            'inline-flex shrink-0 items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap sm:text-xs',
            statusCopy.className,
          )}
        >
          <span
            aria-hidden="true"
            className={cn(
              'size-1.5 shrink-0 rounded-full',
              statusCopy.dotClassName,
            )}
          />
          {statusCopy.label}
        </span>
      </div>
      <p className="mt-1.5 text-xs leading-relaxed wrap-break-word text-muted-foreground sm:text-sm">
        {plan.summary}
      </p>
      <ol
        aria-label="Plan steps"
        className="mt-3 flex min-w-0 flex-col gap-1.5"
      >
        {plan.steps.map((step, index) => (
          <li
            className="flex min-w-0 items-start gap-2 rounded-md px-1 py-0.5 text-xs leading-relaxed sm:text-sm"
            key={step.id}
          >
            <span
              aria-hidden="true"
              className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-muted text-[11px] font-semibold text-muted-foreground"
            >
              {index + 1}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block font-medium wrap-break-word text-foreground">
                {step.title}
              </span>
              {step.detail !== null && step.detail !== '' && (
                <span className="mt-0.5 block text-xs leading-relaxed wrap-break-word text-muted-foreground sm:text-sm">
                  {step.detail}
                </span>
              )}
            </span>
          </li>
        ))}
      </ol>
      {showActions && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button
            aria-busy={approvePending || undefined}
            disabled={approvePending}
            onClick={() => onApprove(plan.plan_id)}
            size="sm"
            type="button"
          >
            {approvePending && <Spinner className="size-3" />}
            Start implementation
          </Button>
          <Button
            disabled={approvePending}
            onClick={onModify}
            size="sm"
            type="button"
            variant="outline"
          >
            Modify plan
          </Button>
          {approvePending && (
            <span
              aria-live="polite"
              className="text-xs text-muted-foreground"
              role="status"
            >
              Starting implementation…
            </span>
          )}
        </div>
      )}
      {showInactiveNote && (
        <p className="mt-2 text-xs text-muted-foreground">
          This plan is not awaiting approval right now.
        </p>
      )}
    </section>
  );
}
