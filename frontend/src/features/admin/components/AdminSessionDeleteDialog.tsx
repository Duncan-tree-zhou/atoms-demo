import { useCallback, useEffect, useId, useRef, useState } from 'react';
import type { AdminSessionSummary } from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import {
  CloseIcon,
  RetryIcon,
  TrashIcon,
} from '@/features/console/components/Icons';
import { SessionStatusBadge } from '@/features/console/components/StatusBadge';
import {
  ConsoleApiError,
  describeConsoleError,
  isAbortError,
  isForbiddenError,
  isSessionNotFoundError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { timing } from '@/features/console/timing';
import type { SessionStatus } from '@/features/console/types';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';

export interface AdminSessionDeleteDialogProps {
  session: AdminSessionSummary | null;
  api?: ConsoleApi;
  onClose: () => void;
  onSessionUpdated: (session: AdminSessionSummary) => void;
  onSessionDeleted: (sessionId: string) => void;
}

export function AdminSessionDeleteDialog({
  session,
  api = consoleApi,
  onClose,
  onSessionUpdated,
  onSessionDeleted,
}: AdminSessionDeleteDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const [current, setCurrent] = useState<AdminSessionSummary | null>(session);
  const [startPending, setStartPending] = useState(false);
  const [finalPending, setFinalPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const dialogRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const prevSessionIdRef = useRef<string | null>(session?.id ?? null);

  useEffect(() => {
    const nextId = session?.id ?? null;
    if (nextId !== prevSessionIdRef.current) {
      prevSessionIdRef.current = nextId;
      setCurrent(session);
      setStartPending(false);
      setFinalPending(false);
      setError(null);
      return;
    }
    if (session) {
      setCurrent((prev) => (prev && prev.id === session.id ? session : prev));
    }
  }, [session]);

  useEffect(() => {
    if (!session) return;
    dialogRef.current?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !startPending && !finalPending) {
        event.preventDefault();
        onClose();
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [finalPending, onClose, session, startPending]);

  const pollSession = useCallback(
    async (sessionId: string, signal: AbortSignal) => {
      try {
        const fetched = await api.getAdminSession(sessionId, signal);
        if (!mountedRef.current) return;
        setCurrent(fetched);
        onSessionUpdated(fetched);
      } catch (caught) {
        if (
          !mountedRef.current ||
          isAbortError(caught) ||
          isUnauthorizedError(caught) ||
          isForbiddenError(caught)
        ) {
          return;
        }
        if (isSessionNotFoundError(caught)) {
          onSessionDeleted(sessionId);
          return;
        }
        setError(describeConsoleError(caught));
      }
    },
    [api, onSessionDeleted, onSessionUpdated],
  );

  // Poll GET /api/admin/sessions/{id} while staged cleanup is running.
  const currentId = current?.id ?? null;
  const currentStatus: SessionStatus | null = current?.status ?? null;
  useEffect(() => {
    if (currentId === null || currentStatus !== 'deleting') return;
    const controller = new AbortController();
    const timer = setInterval(() => {
      void pollSession(currentId, controller.signal);
    }, timing.pollIntervalMs);
    return () => {
      clearInterval(timer);
      controller.abort();
    };
  }, [currentId, currentStatus, pollSession]);

  if (!session || !current) return null;

  const isDeleting = current.status === 'deleting';
  const isDeleteReady = current.status === 'delete_ready';
  const isDeleteFailed = current.status === 'delete_failed';
  const busy = startPending || finalPending;

  const handleStartCleanup = async () => {
    if (busy) return;
    setStartPending(true);
    setError(null);
    try {
      const updated = await api.startAdminSessionDeletion(current.id);
      if (!mountedRef.current) return;
      const merged: AdminSessionSummary = { ...current, ...updated };
      setCurrent(merged);
      onSessionUpdated(merged);
      setStartPending(false);
    } catch (caught) {
      if (!mountedRef.current) return;
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      if (isSessionNotFoundError(caught)) {
        onSessionDeleted(current.id);
        return;
      }
      if (
        caught instanceof ConsoleApiError &&
        (caught.code === 'cleanup_already_complete' ||
          caught.code === 'delete_in_progress')
      ) {
        try {
          const refreshed = await api.getAdminSession(current.id);
          if (mountedRef.current) {
            setCurrent(refreshed);
            onSessionUpdated(refreshed);
          }
        } catch {
          // Keep error message below if refresh fails.
        }
      }
      setError(describeConsoleError(caught));
      setStartPending(false);
    }
  };

  const handleFinalizeDelete = async () => {
    if (busy || !isDeleteReady) return;
    setFinalPending(true);
    setError(null);
    try {
      await api.deleteAdminSession(current.id);
      if (!mountedRef.current) return;
      setFinalPending(false);
      onSessionDeleted(current.id);
    } catch (caught) {
      if (!mountedRef.current) return;
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      if (isSessionNotFoundError(caught)) {
        onSessionDeleted(current.id);
        return;
      }
      setError(describeConsoleError(caught));
      setFinalPending(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        aria-label="Close delete dialog overlay"
        className="absolute inset-0 bg-foreground/35"
        disabled={busy}
        onClick={onClose}
        type="button"
      />
      <div
        aria-describedby={descriptionId}
        aria-labelledby={titleId}
        aria-modal="true"
        className="relative z-10 flex w-full max-w-lg min-w-0 flex-col gap-4 rounded-xl border border-border bg-card p-5 text-card-foreground shadow-xl outline-none"
        data-admin-delete-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
              Force delete session
            </h2>
            <p className="text-xs text-muted-foreground" id={descriptionId}>
              Two-step safeguarded deletion: first run staged cleanup to take
              the website offline and clean files, then confirm permanent
              deletion.
            </p>
          </div>
          <Button
            aria-label="Close dialog"
            disabled={busy}
            onClick={onClose}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            <CloseIcon />
          </Button>
        </div>

        <div className="flex min-w-0 flex-col gap-2 rounded-lg border border-border bg-muted/30 p-3 text-sm">
          <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
            <span className="truncate font-medium" title={current.title}>
              {current.title}
            </span>
            <SessionStatusBadge status={current.status} />
          </div>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
            <span>Owner: {current.owner_username}</span>
            <code className="font-mono">{current.id}</code>
          </div>
        </div>

        {isDeleting && (
          <div
            aria-live="polite"
            className="rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs text-foreground"
            role="status"
          >
            Staged cleanup is running (taking website offline, cleaning files,
            and removing publication config)…
          </div>
        )}

        {isDeleteReady && (
          <div
            aria-live="polite"
            className="rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-xs text-foreground"
            role="status"
          >
            Staged cleanup completed. You can now permanently delete this
            session record and free the owner&apos;s session slot.
          </div>
        )}

        {isDeleteFailed && current.last_error && (
          <Alert variant="destructive">
            <AlertTitle>Staged cleanup failed</AlertTitle>
            <AlertDescription>{current.last_error}</AlertDescription>
          </Alert>
        )}

        {error !== null && (
          <Alert variant="destructive">
            <AlertTitle>Action failed</AlertTitle>
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        )}

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          <Button
            disabled={busy}
            onClick={onClose}
            size="sm"
            type="button"
            variant="outline"
          >
            Close
          </Button>
          {!isDeleteReady && (
            <Button
              aria-busy={startPending || isDeleting}
              disabled={busy || isDeleting}
              onClick={() => {
                void handleStartCleanup();
              }}
              size="sm"
              type="button"
              variant="outline"
            >
              <RetryIcon className="size-3.5" />
              {startPending
                ? 'Starting cleanup…'
                : isDeleting
                  ? 'Cleaning up…'
                  : isDeleteFailed
                    ? 'Retry cleanup'
                    : 'Start staged cleanup'}
            </Button>
          )}
          <Button
            aria-busy={finalPending}
            disabled={!isDeleteReady || busy}
            onClick={() => {
              void handleFinalizeDelete();
            }}
            size="sm"
            type="button"
            variant="destructive"
          >
            <TrashIcon className="size-3.5" />
            {finalPending ? 'Deleting…' : 'Finalize permanent delete'}
          </Button>
        </div>
      </div>
    </div>
  );
}
