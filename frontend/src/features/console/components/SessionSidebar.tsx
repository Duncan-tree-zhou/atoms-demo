import { cn } from 'cn';
import { useId } from 'react';
import { Link } from 'react-router';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/UI/Base/empty';
import { Skeleton } from '@/UI/Base/skeleton';
import type { Session } from '../types';
import type { SessionListState } from '../useSessions';
import { AccountControls } from './AccountControls';
import { AtomsWordmark } from './AtomsLogo';
import {
  ChatIcon,
  ChevronRightIcon,
  CloseIcon,
  DatabaseIcon,
  ExternalLinkIcon,
  GlobeIcon,
  PlusIcon,
  RetryIcon,
  TrashIcon,
} from './Icons';
import { SessionStatusBadge } from './StatusBadge';

type SessionSidebarProps = {
  sessions: Session[];
  limit: number;
  limitReached: boolean;
  limitMessage: string | null;
  listState: SessionListState;
  listError: string | null;
  selectedId: string | null;
  creating: boolean;
  createError: string | null;
  onSelect: (id: string) => void;
  onDeleteSession: (session: Session) => void;
  onNewSession: () => void;
  onRetry: () => void;
  onClose?: () => void;
  showAdminLink?: boolean;
  username?: string;
  lifetimeTokensUsed?: number;
  maxTotalTokens?: number | null;
  signOutPending?: boolean;
  signOutError?: string | null;
  onSignOut?: () => void;
  onChangePassword?: () => void;
};

function SessionSkeleton() {
  return (
    <div
      aria-live="polite"
      className="flex flex-col gap-2 px-2 py-2"
      role="status"
    >
      <span className="sr-only">Loading sessions…</span>
      {[0, 1, 2, 3].map((item) => (
        <div
          className="flex flex-col gap-2 rounded-lg border border-border/60 p-3"
          key={item}
        >
          <Skeleton className="h-4 w-3/4" />
          <Skeleton className="h-4 w-20 rounded-full" />
        </div>
      ))}
    </div>
  );
}

function SessionRow({
  session,
  selected,
  onSelect,
  onDeleteSession,
}: {
  session: Session;
  selected: boolean;
  onSelect: (id: string) => void;
  onDeleteSession: (session: Session) => void;
}) {
  return (
    <li className="flex items-stretch gap-1">
      <button
        aria-current={selected ? 'page' : undefined}
        className={cn(
          'flex min-w-0 flex-1 flex-col gap-1.5 rounded-lg px-3 py-2.5 text-left transition-colors outline-none hover:bg-sidebar-accent focus-visible:ring-2 focus-visible:ring-sidebar-ring',
          selected ? 'bg-sidebar-accent text-sidebar-accent-foreground' : '',
        )}
        data-session-row="true"
        onClick={() => onSelect(session.id)}
        type="button"
      >
        <span className="truncate text-sm font-medium">{session.title}</span>
        <span className="flex flex-wrap items-center gap-2">
          <SessionStatusBadge status={session.status} />
          {session.published_url && (
            <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
              <GlobeIcon className="size-3" />
              Published
            </span>
          )}
        </span>
      </button>
      {session.published_url && (
        <a
          aria-label={`Open published site for ${session.title}`}
          className="flex w-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground outline-none hover:bg-sidebar-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-sidebar-ring"
          href={session.published_url}
          rel="noopener noreferrer"
          target="_blank"
          title={session.published_url}
        >
          <ExternalLinkIcon className="size-3.5" />
        </a>
      )}
      <button
        aria-label={`Delete session ${session.title}`}
        className="flex w-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground outline-none hover:bg-sidebar-accent hover:text-destructive focus-visible:ring-2 focus-visible:ring-sidebar-ring"
        onClick={() => onDeleteSession(session)}
        title={
          session.status === 'deleting'
            ? `View deletion progress for ${session.title}`
            : `Delete session ${session.title}`
        }
        type="button"
      >
        <TrashIcon className="size-3.5" />
      </button>
    </li>
  );
}

export function SessionSidebar({
  sessions,
  limit,
  limitReached,
  limitMessage,
  listState,
  listError,
  selectedId,
  creating,
  createError,
  onSelect,
  onDeleteSession,
  onNewSession,
  onRetry,
  onClose,
  showAdminLink = false,
  username,
  lifetimeTokensUsed,
  maxTotalTokens,
  signOutPending = false,
  signOutError = null,
  onSignOut,
  onChangePassword,
}: SessionSidebarProps) {
  const limitHintId = useId();
  return (
    <div className="flex h-full min-h-0 flex-col bg-sidebar text-sidebar-foreground">
      <div className="flex items-center justify-between gap-2 px-4 pt-4">
        <AtomsWordmark markClassName="size-6" />
        {onClose && (
          <Button
            aria-label="Close sessions"
            onClick={onClose}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            <CloseIcon />
          </Button>
        )}
      </div>
      <p className="px-4 pt-0.5 text-xs text-muted-foreground">
        AI app builder console
      </p>

      {showAdminLink && (
        <div className="px-4 pt-3">
          <Link
            className="flex min-w-0 items-center justify-between gap-2 rounded-lg border border-sidebar-border px-3 py-2 text-sm font-medium text-sidebar-foreground transition-colors outline-none hover:bg-sidebar-accent focus-visible:ring-2 focus-visible:ring-sidebar-ring"
            to="/admin"
          >
            <span className="inline-flex min-w-0 items-center gap-2">
              <DatabaseIcon className="size-4 shrink-0" />
              <span className="truncate">Admin console</span>
            </span>
            <ChevronRightIcon className="size-4 shrink-0 text-muted-foreground" />
          </Link>
        </div>
      )}

      <div className="px-4 pt-4">
        <Button
          aria-describedby={limitReached ? limitHintId : undefined}
          aria-disabled={limitReached ? 'true' : 'false'}
          className="w-full"
          disabled={creating}
          onClick={onNewSession}
          type="button"
        >
          <PlusIcon className="size-4" />
          {creating ? 'Creating…' : 'New session'}
        </Button>
        {limitReached && (
          <p
            className="mt-1.5 text-xs leading-relaxed text-muted-foreground"
            id={limitHintId}
          >
            {`Maximum ${limit} sessions. Delete a session before creating a new one.`}
          </p>
        )}
      </div>

      {limitMessage && (
        <div className="px-4 pt-3">
          <div
            aria-atomic="true"
            aria-live="polite"
            className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm leading-relaxed wrap-break-word text-foreground"
            data-session-limit-message="true"
            role="status"
          >
            {limitMessage}
          </div>
        </div>
      )}

      {createError && (
        <div className="px-4 pt-3">
          <Alert variant="destructive">
            <AlertTitle>Could not create a session</AlertTitle>
            <AlertDescription>{createError}</AlertDescription>
          </Alert>
        </div>
      )}

      <div className="mt-4 flex min-h-0 flex-1 flex-col border-t border-sidebar-border">
        <p
          className="px-4 pt-3 pb-1 text-xs font-medium text-muted-foreground tabular-nums"
          data-session-count="true"
        >
          {`Sessions ${sessions.length}/${limit}`}
        </p>
        {listState === 'loading' && <SessionSkeleton />}

        {listState === 'error' && (
          <div className="flex flex-col items-start gap-3 px-4 py-4">
            <Alert variant="destructive">
              <AlertTitle>Could not load sessions</AlertTitle>
              <AlertDescription>
                {listError ?? 'Please try again.'}
              </AlertDescription>
            </Alert>
            <Button onClick={onRetry} size="sm" type="button" variant="outline">
              <RetryIcon className="size-3.5" />
              Retry
            </Button>
          </div>
        )}

        {listState === 'ready' && sessions.length === 0 && (
          <div className="px-3 py-4">
            <Empty className="gap-3 border p-6">
              <EmptyHeader className="gap-2">
                <EmptyMedia className="mb-0" variant="icon">
                  <ChatIcon className="size-5" />
                </EmptyMedia>
                <EmptyTitle className="text-base">No sessions yet</EmptyTitle>
                <EmptyDescription>
                  Create a session to start building a site with Aether.
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          </div>
        )}

        {listState === 'ready' && sessions.length > 0 && (
          <nav
            aria-label="Sessions"
            className="relative min-h-0 flex-1 overflow-y-auto overscroll-y-contain px-2 py-2"
          >
            <ul className="flex flex-col gap-1">
              {sessions.map((session) => (
                <SessionRow
                  key={session.id}
                  onDeleteSession={onDeleteSession}
                  onSelect={onSelect}
                  selected={session.id === selectedId}
                  session={session}
                />
              ))}
            </ul>
          </nav>
        )}
      </div>

      {username !== undefined && onSignOut !== undefined && (
        <AccountControls
          error={signOutError}
          lifetimeTokensUsed={lifetimeTokensUsed}
          maxTotalTokens={maxTotalTokens}
          onChangePassword={onChangePassword}
          onSignOut={onSignOut}
          pending={signOutPending}
          username={username}
          variant="sidebar"
        />
      )}
    </div>
  );
}
