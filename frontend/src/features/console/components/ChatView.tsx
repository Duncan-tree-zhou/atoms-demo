import { cn } from 'cn';
import { Fragment, useEffect, useRef } from 'react';
import {
  Alert,
  AlertAction,
  AlertDescription,
  AlertTitle,
} from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/UI/Base/empty';
import { Skeleton } from '@/UI/Base/skeleton';
import type { Session, SessionStatus } from '../types';
import { useSessionChat } from '../useSessionChat';
import { ActivityPanel } from './ActivityPanel';
import { ChatMessage, StreamingMessage, TypingIndicator } from './ChatMessage';
import { Composer } from './Composer';
import { CloseIcon, RetryIcon, SparkleIcon, UploadIcon } from './Icons';
import { PublishPanel } from './PublishPanel';
import { ConnectionBadge, SessionStatusBadge } from './StatusBadge';

type ChatViewProps = {
  sessionId: string;
  titleFallback?: string;
  creating?: boolean;
  onSessionSnapshot: (session: Session) => void;
  onStatus: (sessionId: string, status: SessionStatus) => void;
  onPublished: (
    sessionId: string,
    publishedUrl: string,
    publishedAt: string,
  ) => void;
  onNewSession?: () => void;
};

const statusBannerConfig: Record<
  Exclude<SessionStatus, 'failed'>,
  { text: string; className: string; dotClass: string }
> = {
  idle: {
    text: 'Ready for your next message.',
    className: 'border-border bg-muted/40 text-muted-foreground',
    dotClass: 'bg-success',
  },
  queued: {
    text: 'Queued — waiting for a free generation slot.',
    className: 'border-warning/30 bg-warning/10 text-foreground',
    dotClass: 'bg-warning',
  },
  generating: {
    text: 'Generating — Atoms is building your site.',
    className: 'border-info/30 bg-info/10 text-foreground',
    dotClass: 'bg-info',
  },
  publishing: {
    text: 'Publishing — building and uploading your site.',
    className: 'border-primary/20 bg-primary/5 text-foreground',
    dotClass: 'bg-primary',
  },
};

function LoadingChat({ titleFallback }: { titleFallback?: string }) {
  return (
    <section
      aria-busy="true"
      aria-label="Session chat"
      className="flex min-h-0 flex-1 flex-col"
    >
      <header className="flex items-center justify-between gap-2 border-b border-border px-4 py-3 sm:px-6">
        <div className="flex min-w-0 items-center gap-2">
          {titleFallback ? (
            <h1 className="truncate text-base font-semibold">
              {titleFallback}
            </h1>
          ) : (
            <Skeleton className="h-5 w-40" />
          )}
          <Skeleton className="h-5 w-14 rounded-full" />
        </div>
        <Skeleton className="h-5 w-20" />
      </header>
      <div
        aria-live="polite"
        className="min-h-0 flex-1 overflow-y-auto px-4 py-6 sm:px-6"
        role="status"
      >
        <span className="sr-only">Loading session…</span>
        <div className="mx-auto flex max-w-3xl flex-col gap-4">
          <Skeleton className="h-12 w-2/3 self-end rounded-2xl" />
          <Skeleton className="h-24 w-3/4 rounded-2xl" />
          <Skeleton className="h-12 w-1/2 self-end rounded-2xl" />
        </div>
      </div>
    </section>
  );
}

export function ChatView({
  sessionId,
  titleFallback,
  creating = false,
  onSessionSnapshot,
  onStatus,
  onPublished,
  onNewSession,
}: ChatViewProps) {
  const {
    state,
    streamingText,
    composerDisabled,
    cancelDisabled,
    isTurnActive,
    showPublish,
    publishDisabled,
    sendMessage,
    cancelTurn,
    publish,
    retry,
    clearActionError,
    toggleActivityPanel,
    toggleActivityItem,
  } = useSessionChat({
    onPublished,
    onSessionSnapshot,
    onStatus,
    sessionId,
  });

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const session = state.session;
  const status = session?.status;
  const messageCount = state.messages.length;
  const visibleActivity =
    state.activity !== null && state.activity.items.length > 0
      ? state.activity
      : null;
  const activityScrollKey =
    visibleActivity === null
      ? ''
      : `${visibleActivity.turnId}:${visibleActivity.items
          .map((item) =>
            item.kind === 'thinking'
              ? `t${item.step}:${item.status}:${item.text.length}`
              : `u${item.id}:${item.status}:${item.arguments.length}:${item.summary.length}`,
          )
          .join('|')}`;

  // biome-ignore lint/correctness/useExhaustiveDependencies: scroll to the newest message when history, status, streaming or activity changes
  useEffect(() => {
    const element = scrollRef.current;
    if (!element) return;
    element.scrollTop = element.scrollHeight;
  }, [messageCount, status, streamingText, activityScrollKey]);

  if (state.loading && !session) {
    return <LoadingChat titleFallback={titleFallback} />;
  }

  if (state.fatalError) {
    return (
      <section
        aria-label="Session unavailable"
        className="flex min-h-0 flex-1 items-center justify-center px-6 py-10"
      >
        <div className="flex w-full max-w-md flex-col items-start gap-4">
          <Alert variant="destructive">
            <AlertTitle>Session unavailable</AlertTitle>
            <AlertDescription>{state.fatalError}</AlertDescription>
          </Alert>
          {onNewSession && (
            <Button
              disabled={creating}
              onClick={onNewSession}
              type="button"
              variant="outline"
            >
              {creating ? 'Creating…' : 'Start a new session'}
            </Button>
          )}
        </div>
      </section>
    );
  }

  if (!session) {
    return (
      <section
        aria-label="Session chat"
        className="flex min-h-0 flex-1 items-center justify-center px-6 py-10"
      >
        <div className="flex w-full max-w-md flex-col items-start gap-4">
          <Alert variant="destructive">
            <AlertTitle>Could not load this session</AlertTitle>
            <AlertDescription>
              {state.loadError ?? 'Please try again.'}
            </AlertDescription>
          </Alert>
          <Button onClick={retry} type="button" variant="outline">
            <RetryIcon className="size-4" />
            Retry
          </Button>
        </div>
      </section>
    );
  }

  const currentStatus = session.status;
  const visibleActionError =
    state.actionError && state.actionError !== session.last_error
      ? state.actionError
      : null;

  let activityInsertIndex = -1;
  if (visibleActivity) {
    let lastUserIndex = -1;
    for (let index = state.messages.length - 1; index >= 0; index -= 1) {
      if (state.messages[index]?.role === 'user') {
        lastUserIndex = index;
        break;
      }
    }
    if (lastUserIndex !== -1) {
      activityInsertIndex = lastUserIndex + 1;
    } else {
      const lastMessage = state.messages.at(-1);
      activityInsertIndex =
        lastMessage?.role === 'assistant'
          ? state.messages.length - 1
          : state.messages.length;
    }
  }

  let composerHint = 'Enter to send · Shift+Enter for a new line';
  if (state.connection === 'reconnecting') {
    composerHint = 'Reconnecting to the session…';
  } else if (state.connection === 'connecting') {
    composerHint = 'Connecting to the session…';
  } else if (state.connection === 'disconnected') {
    composerHint = 'Disconnected from the session.';
  } else if (currentStatus === 'publishing') {
    composerHint = 'Wait for publishing to finish.';
  } else if (isTurnActive) {
    composerHint = 'Cancel the active turn to send another message.';
  } else if (state.pendingSend) {
    composerHint = 'Sending your message…';
  }

  return (
    <section aria-label="Session chat" className="flex min-h-0 flex-1 flex-col">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3 sm:px-6">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <h1 className="truncate text-base font-semibold">{session.title}</h1>
          <SessionStatusBadge status={currentStatus} />
        </div>
        <div className="flex items-center gap-3">
          <ConnectionBadge connection={state.connection} />
          {showPublish && (
            <Button
              disabled={publishDisabled}
              onClick={() => {
                void publish();
              }}
              size="sm"
              type="button"
            >
              <UploadIcon className="size-3.5" />
              {state.publishPending ? 'Publishing…' : 'Publish'}
            </Button>
          )}
        </div>
      </header>

      {currentStatus === 'failed' ? (
        <div className="px-4 pt-3 sm:px-6">
          <Alert variant="destructive">
            <AlertTitle>Last action failed</AlertTitle>
            <AlertDescription>
              {session.last_error ??
                'The last turn or publish failed. You can send another message or publish again.'}
            </AlertDescription>
          </Alert>
        </div>
      ) : (
        <div className="px-4 pt-3 sm:px-6">
          <div
            aria-live="polite"
            className={cn(
              'flex items-center gap-2 rounded-lg border px-3 py-2 text-sm',
              statusBannerConfig[currentStatus].className,
            )}
            role="status"
          >
            <span
              aria-hidden="true"
              className={cn(
                'size-1.5 shrink-0 rounded-full',
                statusBannerConfig[currentStatus].dotClass,
                (currentStatus === 'queued' ||
                  currentStatus === 'generating' ||
                  currentStatus === 'publishing') &&
                  'motion-safe:animate-pulse',
              )}
            />
            {statusBannerConfig[currentStatus].text}
          </div>
        </div>
      )}

      {visibleActionError && (
        <div className="px-4 pt-3 sm:px-6">
          <Alert variant="destructive">
            <AlertTitle>Something went wrong</AlertTitle>
            <AlertDescription>{visibleActionError}</AlertDescription>
            <AlertAction>
              <Button
                aria-label="Dismiss error"
                onClick={clearActionError}
                size="icon-xs"
                type="button"
                variant="ghost"
              >
                <CloseIcon className="size-3" />
              </Button>
            </AlertAction>
          </Alert>
        </div>
      )}

      {state.publishError && (
        <div className="px-4 pt-3 sm:px-6">
          <Alert variant="destructive">
            <AlertTitle>Publish failed</AlertTitle>
            <AlertDescription>{state.publishError}</AlertDescription>
          </Alert>
        </div>
      )}

      {session.published_url && (
        <PublishPanel
          publishedAt={session.published_at}
          url={session.published_url}
        />
      )}

      <div
        className="min-h-0 flex-1 overflow-y-auto px-4 py-5 sm:px-6"
        ref={scrollRef}
      >
        {messageCount === 0 &&
        streamingText === '' &&
        !isTurnActive &&
        visibleActivity === null ? (
          <div className="mx-auto flex h-full max-w-xl items-center justify-center py-6">
            <Empty className="border-0 p-0">
              <EmptyHeader className="gap-2">
                <EmptyMedia className="mb-0" variant="icon">
                  <SparkleIcon className="size-5" />
                </EmptyMedia>
                <EmptyTitle>Start building with Atoms</EmptyTitle>
                <EmptyDescription>
                  Describe the site you want to build below. Atoms writes the
                  code in this session; publish when you are ready.
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          </div>
        ) : (
          <div className="mx-auto flex max-w-3xl flex-col gap-4">
            {state.messages.map((message, index) => (
              <Fragment key={message.id}>
                {visibleActivity && index === activityInsertIndex && (
                  <ActivityPanel
                    activity={visibleActivity}
                    onToggleItem={toggleActivityItem}
                    onTogglePanel={toggleActivityPanel}
                  />
                )}
                <ChatMessage message={message} />
              </Fragment>
            ))}
            {visibleActivity &&
              activityInsertIndex >= state.messages.length && (
                <ActivityPanel
                  activity={visibleActivity}
                  onToggleItem={toggleActivityItem}
                  onTogglePanel={toggleActivityPanel}
                />
              )}
            {streamingText !== '' && <StreamingMessage text={streamingText} />}
            {currentStatus === 'generating' && streamingText === '' && (
              <TypingIndicator />
            )}
          </div>
        )}
      </div>

      <Composer
        cancelDisabled={cancelDisabled}
        cancelRequested={state.cancelRequested}
        disabled={composerDisabled}
        hint={composerHint}
        isTurnActive={isTurnActive}
        onCancel={cancelTurn}
        onSend={sendMessage}
      />
    </section>
  );
}
