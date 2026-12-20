import { cn } from 'cn';
import { useEffect, useId, useRef } from 'react';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import { DEFAULT_DELETE_FAILURE_MESSAGE, deriveDeleteView } from '../deletion';
import type { DeleteProgress, DeleteStep, Session } from '../types';
import { CheckIcon, CloseIcon, RetryIcon, TrashIcon } from './Icons';

export interface DeleteActionError {
  message: string;
  retryable: boolean;
}

export interface DeleteDialogProps {
  session: Session;
  snapshot: DeleteProgress | null;
  startPending: boolean;
  finalPending: boolean;
  startError: DeleteActionError | null;
  finalError: string | null;
  refreshPending?: boolean;
  refreshError?: string | null;
  onRetryRefresh?: () => void;
  onClose: () => void;
  onRetryCleanup: () => void;
  onFinalDelete: () => void;
}

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
  ).filter((element) => element.getAttribute('aria-hidden') !== 'true');
}

const stepStateLabels: Record<DeleteStep['status'], string> = {
  pending: 'Pending',
  active: 'In progress',
  done: 'Done',
  error: 'Failed',
};

function StepMarker({
  status,
  index,
}: {
  status: DeleteStep['status'];
  index: number;
}) {
  if (status === 'active') {
    return (
      <span
        aria-hidden="true"
        className="flex size-7 shrink-0 items-center justify-center rounded-full border border-primary/40 bg-primary/10"
      >
        <span className="size-4 rounded-full border-2 border-primary/30 border-t-primary motion-safe:animate-spin" />
      </span>
    );
  }
  if (status === 'done') {
    return (
      <span
        aria-hidden="true"
        className="flex size-7 shrink-0 items-center justify-center rounded-full border border-success/40 bg-success/10 text-success"
      >
        <CheckIcon className="size-4" />
      </span>
    );
  }
  if (status === 'error') {
    return (
      <span
        aria-hidden="true"
        className="flex size-7 shrink-0 items-center justify-center rounded-full border border-destructive/40 bg-destructive/10 text-destructive"
      >
        <CloseIcon className="size-4" />
      </span>
    );
  }
  return (
    <span
      aria-hidden="true"
      className="flex size-7 shrink-0 items-center justify-center rounded-full border border-border bg-muted text-xs font-medium text-muted-foreground"
    >
      {index + 1}
    </span>
  );
}

function FlowchartConnector() {
  return (
    <svg
      aria-hidden="true"
      className="my-0.5 h-6 w-3 shrink-0 text-muted-foreground/50"
      data-flow-connector="true"
      fill="none"
      focusable="false"
      stroke="currentColor"
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={1.6}
      viewBox="0 0 12 24"
    >
      <path d="M6 0v19" />
      <path d="m2 16 4 4 4-4" />
    </svg>
  );
}

function DeleteFlowchart({
  steps,
  status,
  fromSnapshot,
  snapshot,
}: {
  steps: DeleteStep[];
  status: ReturnType<typeof deriveDeleteView>['status'];
  fromSnapshot: boolean;
  snapshot: DeleteProgress | null;
}) {
  return (
    <div className="flex flex-col gap-2">
      <ol
        aria-label="Deletion cleanup steps"
        className="flex flex-col gap-0"
        data-deletion-fallback={
          status !== null && !fromSnapshot ? 'true' : undefined
        }
      >
        {steps.map((step, index) => {
          const stateLabel = stepStateLabels[step.status];
          const stepError =
            step.status === 'error'
              ? step.error?.trim() ||
                (snapshot?.error?.step === step.id
                  ? snapshot.error.message.trim()
                  : '')
              : '';
          const isLast = index === steps.length - 1;
          return (
            <li
              aria-current={step.status === 'active' ? 'step' : undefined}
              className="relative flex items-stretch gap-3"
              data-step-id={step.id}
              data-step-status={step.status}
              key={step.id}
            >
              <div className="flex flex-col items-center">
                <StepMarker index={index} status={step.status} />
                {!isLast && <FlowchartConnector />}
              </div>
              <div
                className={cn(
                  'flex min-w-0 flex-1 flex-col gap-0.5 pb-4',
                  isLast && 'pb-0',
                )}
              >
                <span
                  className={cn(
                    'text-sm wrap-break-word',
                    step.status === 'pending' && 'text-muted-foreground',
                    step.status === 'active' && 'font-semibold text-foreground',
                    step.status === 'done' && 'font-medium text-foreground',
                    step.status === 'error' && 'font-semibold text-destructive',
                  )}
                >
                  {step.label}
                </span>
                <span
                  className={cn(
                    'text-xs',
                    step.status === 'pending' && 'text-muted-foreground',
                    step.status === 'active' && 'text-primary',
                    step.status === 'done' && 'text-success',
                    step.status === 'error' && 'text-destructive',
                  )}
                >
                  {stateLabel}
                </span>
                {stepError !== '' && (
                  <p className="text-xs wrap-break-word text-destructive">
                    {stepError}
                  </p>
                )}
              </div>
            </li>
          );
        })}
      </ol>
      {status === 'delete_failed' && !fromSnapshot && (
        <p className="text-xs text-muted-foreground">
          Step details are unavailable for this failed attempt. Retry cleanup to
          see step progress.
        </p>
      )}
    </div>
  );
}

function StatusBanner({
  status,
  startPending,
}: {
  status: ReturnType<typeof deriveDeleteView>['status'];
  startPending: boolean;
}) {
  let text = 'Cleanup not started.';
  let icon: 'spinner' | 'check' | 'dot' = 'dot';
  if (status === 'deleting') {
    text = 'Deleting…';
    icon = 'spinner';
  } else if (status === 'delete_ready') {
    text = 'Cleanup complete';
    icon = 'check';
  } else if (startPending) {
    text = 'Starting cleanup…';
    icon = 'spinner';
  }
  return (
    <div
      aria-live="polite"
      className={cn(
        'flex items-center gap-2 rounded-lg border px-3 py-2 text-sm',
        status === 'delete_ready'
          ? 'border-success/30 bg-success/5 text-foreground'
          : 'border-border bg-muted/40 text-foreground',
      )}
      role="status"
    >
      {icon === 'spinner' && (
        <span
          aria-hidden="true"
          className="size-4 shrink-0 rounded-full border-2 border-primary/30 border-t-primary motion-safe:animate-spin"
        />
      )}
      {icon === 'check' && (
        <CheckIcon className="size-4 shrink-0 text-success" />
      )}
      {icon === 'dot' && (
        <span
          aria-hidden="true"
          className="size-1.5 shrink-0 rounded-full bg-muted-foreground"
        />
      )}
      <span>{text}</span>
    </div>
  );
}

export function DeleteDialog({
  session,
  snapshot,
  startPending,
  finalPending,
  startError,
  finalError,
  refreshPending = false,
  refreshError = null,
  onRetryRefresh,
  onClose,
  onRetryCleanup,
  onFinalDelete,
}: DeleteDialogProps) {
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const titleId = useId();
  const descriptionId = useId();
  const finalHintId = useId();
  const view = deriveDeleteView(session, snapshot);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const previouslyFocused =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    const initialFocusable = getFocusableElements(dialog);
    (initialFocusable[0] ?? dialog).focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key !== 'Tab') return;
      const focusable = getFocusableElements(dialog);
      if (focusable.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (!first || !last) return;
      const active = document.activeElement;
      if (event.shiftKey) {
        if (active === first || !dialog.contains(active)) {
          event.preventDefault();
          last.focus();
        }
        return;
      }
      if (active === last || !dialog.contains(active)) {
        event.preventDefault();
        first.focus();
      }
    };

    const focusIfPossible = (element: HTMLElement | null): boolean => {
      if (!element?.isConnected) return false;
      element.focus();
      return document.activeElement === element;
    };

    const restoreFallback = (): boolean => {
      const selectors = [
        '[data-session-row][aria-current="page"]',
        '[data-session-row]',
        '[data-welcome-heading]',
        '[data-console-main]',
      ];
      for (const selector of selectors) {
        for (const candidate of document.querySelectorAll<HTMLElement>(
          selector,
        )) {
          if (focusIfPossible(candidate)) return true;
        }
      }
      return false;
    };

    const restoreFocus = () => {
      if (previouslyFocused?.isConnected) {
        if (document.activeElement !== previouslyFocused) {
          previouslyFocused.focus();
        }
        return;
      }
      restoreFallback();
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      restoreFocus();
      // The trigger (or the dialog itself) can be removed in the same commit
      // as the dialog; re-evaluate once the navigation DOM has settled.
      queueMicrotask(restoreFocus);
    };
  }, [onClose]);

  const canFinalDelete =
    session.status === 'delete_ready' &&
    view.status === 'delete_ready' &&
    view.steps.length === 3 &&
    view.steps.every((step) => step.status === 'done') &&
    !finalPending &&
    !startPending;
  const showRetry =
    view.status === 'delete_failed' ||
    (startError?.retryable === true &&
      view.status !== 'deleting' &&
      view.status !== 'delete_ready') ||
    (finalError !== null && view.status === null);
  const showNeutralStatus =
    view.status === null && !startPending && !refreshPending && !refreshError;
  const showStatusBanner =
    (view.status !== null && view.status !== 'delete_failed') ||
    startPending ||
    showNeutralStatus;

  let finalHint = 'Start cleanup and finish all steps before final deletion.';
  if (view.status === 'delete_ready') {
    finalHint =
      'All cleanup steps finished. This permanently removes the session and its messages.';
  } else if (view.status === 'deleting') {
    finalHint = 'Available after all cleanup steps finish.';
  } else if (view.status === 'delete_failed') {
    finalHint =
      'Retry cleanup first; final deletion unlocks when cleanup succeeds.';
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-3 sm:p-6">
      <button
        aria-label="Close delete dialog overlay"
        className="absolute inset-0 bg-foreground/40"
        onClick={onClose}
        type="button"
      />
      <div
        aria-describedby={descriptionId}
        aria-labelledby={titleId}
        aria-modal="true"
        className="relative z-10 flex max-h-[90dvh] w-full max-w-lg flex-col overflow-hidden rounded-xl border border-border bg-background text-foreground shadow-xl outline-none"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3 border-b border-border px-4 py-3 sm:px-5">
          <div className="flex min-w-0 flex-col gap-0.5">
            <h2 className="text-base font-semibold tracking-tight" id={titleId}>
              Delete session
            </h2>
            <p
              className="truncate text-xs text-muted-foreground"
              id={descriptionId}
            >
              {session.title}
            </p>
          </div>
          <Button
            aria-label="Close delete dialog"
            onClick={onClose}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            <CloseIcon />
          </Button>
        </div>

        <div
          aria-busy={
            view.status === 'deleting' ||
            startPending ||
            finalPending ||
            refreshPending
          }
          className="relative flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto overscroll-y-contain px-4 py-4 sm:px-5"
        >
          {refreshPending && (
            <div
              aria-live="polite"
              className="flex items-center gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2 text-sm text-foreground"
              role="status"
            >
              <span
                aria-hidden="true"
                className="size-4 shrink-0 rounded-full border-2 border-primary/30 border-t-primary motion-safe:animate-spin"
              />
              <span>Refreshing session state…</span>
            </div>
          )}

          {refreshError && (
            <div className="flex flex-col items-start gap-2">
              <Alert variant="destructive">
                <AlertTitle>Could not refresh session state</AlertTitle>
                <AlertDescription>{refreshError}</AlertDescription>
              </Alert>
              {onRetryRefresh && (
                <Button
                  disabled={refreshPending}
                  onClick={onRetryRefresh}
                  size="sm"
                  type="button"
                  variant="outline"
                >
                  <RetryIcon className="size-3.5" />
                  Retry refresh
                </Button>
              )}
            </div>
          )}

          {view.status === 'delete_failed' && (
            <Alert variant="destructive">
              <AlertTitle>Deletion failed</AlertTitle>
              <AlertDescription>
                {view.failureMessage ?? DEFAULT_DELETE_FAILURE_MESSAGE}
              </AlertDescription>
            </Alert>
          )}

          {showStatusBanner && (
            <StatusBanner status={view.status} startPending={startPending} />
          )}

          {startError && (
            <Alert variant="destructive">
              <AlertTitle>Could not start cleanup</AlertTitle>
              <AlertDescription>{startError.message}</AlertDescription>
            </Alert>
          )}

          {finalError && (
            <Alert variant="destructive">
              <AlertTitle>Could not delete session</AlertTitle>
              <AlertDescription>{finalError}</AlertDescription>
            </Alert>
          )}

          <DeleteFlowchart
            fromSnapshot={view.fromSnapshot}
            snapshot={snapshot}
            status={view.status}
            steps={view.steps}
          />
        </div>

        <div className="flex flex-col-reverse gap-3 border-t border-border px-4 py-3 sm:flex-row sm:items-center sm:justify-between sm:px-5">
          <div className="flex flex-wrap gap-2">
            {showRetry && (
              <Button
                aria-busy={startPending}
                disabled={startPending}
                onClick={onRetryCleanup}
                size="sm"
                type="button"
                variant="outline"
              >
                <RetryIcon className="size-3.5" />
                Retry cleanup
              </Button>
            )}
          </div>
          <div className="flex flex-col gap-1.5 sm:items-end">
            <p className="text-xs text-muted-foreground" id={finalHintId}>
              {finalHint}
            </p>
            <Button
              aria-busy={finalPending}
              aria-describedby={finalHintId}
              className="w-full sm:w-auto"
              disabled={!canFinalDelete}
              onClick={onFinalDelete}
              type="button"
              variant="destructive"
            >
              {finalPending ? (
                <span
                  aria-hidden="true"
                  className="size-3.5 rounded-full border-2 border-destructive/30 border-t-destructive motion-safe:animate-spin"
                />
              ) : (
                <TrashIcon className="size-3.5" />
              )}
              Final cleanup / Delete session
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
