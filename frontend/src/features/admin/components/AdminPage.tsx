import { type ReactNode, useCallback, useMemo, useState } from 'react';
import { Link } from 'react-router';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import {
  ExternalLinkIcon,
  RetryIcon,
} from '@/features/console/components/Icons';
import { SessionStatusBadge } from '@/features/console/components/StatusBadge';
import type { Session } from '@/features/console/types';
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
import { formatUpdatedTime, providerLabel, safeHttpUrl } from '../admin-utils';
import { routePathFor } from '../route-config';
import {
  readStoredUsageColumns,
  resetStoredUsageColumns,
  toggleUsageColumn,
  type UsageColumnId,
  writeStoredUsageColumns,
} from '../usage-columns';
import {
  type AdminSessionConfigState,
  useAdminSessions,
} from '../useAdminSessions';
import { AdminShell } from './AdminShell';
import { UsageColumnsControl } from './UsageColumnsControl';
import { UsageTable } from './UsageTable';

export interface AdminPageProps {
  api?: ConsoleApi;
}

const manageRoutesLinkClassName =
  'inline-flex items-center gap-1 rounded-sm text-sm font-medium text-primary underline underline-offset-4 outline-none hover:text-primary/80 focus-visible:ring-2 focus-visible:ring-ring/60';

function SessionsSkeleton() {
  return (
    <div aria-live="polite" className="flex flex-col gap-3" role="status">
      <span className="sr-only">Loading sessions…</span>
      {[0, 1, 2].map((item) => (
        <div
          className="flex flex-col gap-3 rounded-xl border border-border bg-card p-4"
          key={item}
        >
          <Skeleton className="h-5 w-2/3" />
          <Skeleton className="h-4 w-1/3" />
          <Skeleton className="h-4 w-1/2" />
        </div>
      ))}
    </div>
  );
}

function UsageSkeleton() {
  return (
    <div
      aria-live="polite"
      className="flex flex-col gap-2 rounded-lg border border-border p-3"
      role="status"
    >
      <span className="sr-only">Loading token usage…</span>
      {[0, 1, 2].map((item) => (
        <Skeleton className="h-8 w-full" key={item} />
      ))}
    </div>
  );
}

function SectionError({
  title,
  message,
  onRetry,
  retryLabel,
}: {
  title: string;
  message: string | null;
  onRetry: () => void;
  retryLabel: string;
}) {
  return (
    <div className="flex flex-col items-start gap-3">
      <Alert variant="destructive">
        <AlertTitle>{title}</AlertTitle>
        <AlertDescription>{message ?? 'Please try again.'}</AlertDescription>
      </Alert>
      <Button
        aria-label={retryLabel}
        onClick={onRetry}
        size="sm"
        type="button"
        variant="outline"
      >
        <RetryIcon className="size-3.5" />
        Retry
      </Button>
    </div>
  );
}

function SessionRoutesSummary({
  session,
  entry,
}: {
  session: Session;
  entry: AdminSessionConfigState | undefined;
}) {
  const title = session.title;
  let content: ReactNode;
  if (entry?.config) {
    const names = entry.config.route_names;
    const countLabel =
      names.length === 1 ? '1 custom route' : `${names.length} custom routes`;
    content = (
      <div className="flex min-w-0 flex-col gap-1.5">
        <span className="text-sm text-foreground">{countLabel}</span>
        {names.length > 0 && (
          <ul
            aria-label={`Custom route aliases for ${title}`}
            className="flex min-w-0 flex-wrap gap-1.5"
          >
            {names.map((name) => (
              <li key={name} className="min-w-0">
                <code className="rounded bg-muted px-1.5 py-0.5 text-xs wrap-break-word text-foreground">
                  {routePathFor(name)}
                </code>
              </li>
            ))}
          </ul>
        )}
        {entry.error !== null && (
          <span className="text-xs text-destructive">
            Could not refresh custom routes.
          </span>
        )}
      </div>
    );
  } else if (entry === undefined || entry.loading) {
    content = (
      <span className="text-sm text-muted-foreground">
        Loading custom routes…
      </span>
    );
  } else if (entry.error !== null) {
    content = (
      <span className="text-sm text-destructive">
        Could not load custom routes.
      </span>
    );
  } else {
    content = (
      <span className="text-sm text-muted-foreground">
        Custom routes unavailable.
      </span>
    );
  }

  return (
    <div className="flex min-w-0 flex-col gap-1">
      <dt className="text-xs font-medium text-muted-foreground">
        Custom routes
      </dt>
      <dd className="flex min-w-0 flex-col gap-2">
        {content}
        <Link
          aria-label={`Manage routes for ${title}`}
          className={manageRoutesLinkClassName}
          to={`/admin/sessions/${encodeURIComponent(session.id)}`}
        >
          Manage routes
        </Link>
      </dd>
    </div>
  );
}

function SessionCard({
  session,
  configEntry,
}: {
  session: Session;
  configEntry: AdminSessionConfigState | undefined;
}) {
  const safePublishedUrl = safeHttpUrl(session.published_url);
  return (
    <li
      className="flex min-w-0 flex-col gap-4 rounded-xl border border-border bg-card p-4 shadow-xs"
      data-admin-session={session.id}
    >
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 flex-col gap-1">
          <h3 className="min-w-0 text-base leading-snug font-medium wrap-anywhere">
            {session.title}
          </h3>
          <p className="min-w-0 font-mono text-xs wrap-anywhere text-muted-foreground">
            {session.id}
          </p>
        </div>
        <SessionStatusBadge status={session.status} />
      </div>
      <dl className="grid min-w-0 gap-4 sm:grid-cols-2">
        <div className="flex min-w-0 flex-col gap-1">
          <dt className="text-xs font-medium text-muted-foreground">
            Published site
          </dt>
          <dd className="min-w-0 text-sm">
            {safePublishedUrl !== null ? (
              <a
                aria-label={`Open published site for ${session.title} (opens in a new tab)`}
                className="inline-flex min-w-0 items-center gap-1.5 rounded-sm text-primary underline underline-offset-4 outline-none hover:text-primary/80 focus-visible:ring-2 focus-visible:ring-ring/60"
                href={safePublishedUrl}
                rel="noopener noreferrer"
                target="_blank"
              >
                <ExternalLinkIcon className="size-3.5 shrink-0" />
                <span className="min-w-0 wrap-anywhere">
                  {session.published_url}
                </span>
              </a>
            ) : (
              <span className="text-muted-foreground">Not published</span>
            )}
          </dd>
        </div>
        <SessionRoutesSummary entry={configEntry} session={session} />
      </dl>
    </li>
  );
}

function AdminPage({ api = consoleApi }: AdminPageProps = {}) {
  const admin = useAdminSessions(api);
  const [visibleUsageColumns, setVisibleUsageColumns] = useState<
    UsageColumnId[]
  >(() => readStoredUsageColumns());
  const handleToggleUsageColumn = useCallback(
    (id: UsageColumnId) => {
      const next = toggleUsageColumn(visibleUsageColumns, id);
      setVisibleUsageColumns(writeStoredUsageColumns(next));
    },
    [visibleUsageColumns],
  );
  const handleResetUsageColumns = useCallback(() => {
    setVisibleUsageColumns(resetStoredUsageColumns());
  }, []);
  const sessionMap = useMemo(
    () => new Map(admin.sessions.map((session) => [session.id, session])),
    [admin.sessions],
  );
  const hasLoadedAny =
    admin.sessionsState !== 'loading' || admin.usageState !== 'loading';
  const updatedTime = formatUpdatedTime(admin.lastUpdatedAt);
  const usage = admin.usage;

  return (
    <AdminShell active="admin">
      <title>Admin console | Aether</title>
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <h1 className="text-2xl font-semibold tracking-tight">
            Admin console
          </h1>
          <p className="text-sm leading-relaxed text-muted-foreground">
            Manage retained sessions, configure published-site routes, and
            monitor token usage across providers.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {admin.refreshing && hasLoadedAny && (
            <span
              aria-live="polite"
              className="text-xs text-muted-foreground"
              data-admin-refreshing="true"
              role="status"
            >
              Refreshing…
            </span>
          )}
          <Button
            aria-busy={admin.refreshing}
            onClick={admin.refresh}
            size="sm"
            type="button"
            variant="outline"
          >
            <RetryIcon className="size-3.5" />
            Refresh
          </Button>
        </div>
      </div>
      <p className="text-xs leading-relaxed text-muted-foreground">
        Auto-refreshes every 10 seconds while this page is visible.
        {admin.documentVisible ? '' : ' Auto-refresh paused while hidden.'}
        {updatedTime === null ? '' : ` Last updated ${updatedTime} UTC.`}
      </p>

      <section
        aria-labelledby="admin-sessions-heading"
        className="flex min-w-0 flex-col gap-3"
        data-admin-sessions-section="true"
      >
        <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-2">
          <h2
            className="text-lg font-semibold tracking-tight"
            id="admin-sessions-heading"
          >
            Sessions
          </h2>
          {admin.sessionsState === 'ready' && (
            <span className="text-xs text-muted-foreground tabular-nums">
              {admin.sessions.length === 1
                ? '1 retained session'
                : `${admin.sessions.length} retained sessions`}
            </span>
          )}
        </div>

        {admin.sessionsState === 'loading' && <SessionsSkeleton />}

        {admin.sessionsState === 'error' && (
          <SectionError
            message={admin.sessionsError}
            onRetry={admin.refresh}
            retryLabel="Retry loading sessions"
            title="Could not load sessions"
          />
        )}

        {admin.sessionsState === 'ready' && admin.sessionsError !== null && (
          <SectionError
            message={admin.sessionsError}
            onRetry={admin.refresh}
            retryLabel="Retry refreshing sessions"
            title="Could not refresh sessions"
          />
        )}

        {admin.sessionsState === 'ready' && admin.sessions.length === 0 && (
          <Empty className="border bg-card p-6">
            <EmptyHeader className="gap-2">
              <EmptyMedia className="mb-0" variant="icon">
                <ExternalLinkIcon className="size-5" />
              </EmptyMedia>
              <EmptyTitle className="text-base">No sessions yet</EmptyTitle>
              <EmptyDescription>
                Create a session in the chat console to manage it here.
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        )}

        {admin.sessionsState === 'ready' && admin.sessions.length > 0 && (
          <ul
            className="flex min-w-0 flex-col gap-3"
            aria-label="Retained sessions"
          >
            {admin.sessions.map((session) => (
              <SessionCard
                configEntry={admin.configs[session.id]}
                key={session.id}
                session={session}
              />
            ))}
          </ul>
        )}
      </section>

      <section
        aria-labelledby="admin-usage-heading"
        className="flex min-w-0 flex-col gap-3"
        data-admin-usage-section="true"
      >
        <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
            <h2
              className="text-lg font-semibold tracking-tight"
              id="admin-usage-heading"
            >
              Token usage
            </h2>
            {usage !== null && (
              <span className="text-xs wrap-break-word text-muted-foreground">
                {`Configured providers: ${
                  usage.providers.length === 0
                    ? 'None'
                    : usage.providers.map(providerLabel).join(', ')
                }`}
              </span>
            )}
          </div>
          <UsageColumnsControl
            onReset={handleResetUsageColumns}
            onToggle={handleToggleUsageColumn}
            visibleColumns={visibleUsageColumns}
          />
        </div>

        {admin.usageState === 'loading' && <UsageSkeleton />}

        {admin.usageState === 'error' && (
          <SectionError
            message={admin.usageError}
            onRetry={admin.refresh}
            retryLabel="Retry loading token usage"
            title="Could not load token usage"
          />
        )}

        {admin.usageState === 'ready' && admin.usageError !== null && (
          <SectionError
            message={admin.usageError}
            onRetry={admin.refresh}
            retryLabel="Retry refreshing token usage"
            title="Could not refresh token usage"
          />
        )}

        {admin.usageState === 'ready' &&
          usage !== null &&
          usage.sessions.length === 0 && (
            <Empty className="border bg-card p-6">
              <EmptyHeader className="gap-2">
                <EmptyTitle className="text-base">
                  No token usage yet
                </EmptyTitle>
                <EmptyDescription>
                  Token usage appears here after a session makes model requests.
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          )}

        {admin.usageState === 'ready' &&
          usage !== null &&
          usage.sessions.length > 0 && (
            <UsageTable
              sessionMap={sessionMap}
              usage={usage}
              visibleColumns={visibleUsageColumns}
            />
          )}
      </section>
    </AdminShell>
  );
}

export default AdminPage;
