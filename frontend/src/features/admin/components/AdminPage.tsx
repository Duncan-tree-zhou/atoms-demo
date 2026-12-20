import { type ReactNode, useMemo } from 'react';
import { Link } from 'react-router';
import type {
  ProviderUsage,
  SessionUsage,
} from '@/features/console/admin-types';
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
import {
  formatLastUsed,
  formatTokenCount,
  formatUpdatedTime,
  providerLabel,
  safeHttpUrl,
} from '../admin-utils';
import { routePathFor } from '../route-config';
import {
  type AdminSessionConfigState,
  useAdminSessions,
} from '../useAdminSessions';
import { AdminShell } from './AdminShell';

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
    <div aria-live="polite" className="flex flex-col gap-3" role="status">
      <span className="sr-only">Loading token usage…</span>
      {[0, 1].map((item) => (
        <div
          className="flex flex-col gap-3 rounded-xl border border-border bg-card p-4"
          key={item}
        >
          <Skeleton className="h-5 w-1/2" />
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-20 w-full" />
        </div>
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

function ProviderUsageTable({
  usage,
  title,
}: {
  usage: SessionUsage;
  title: string;
}) {
  if (usage.by_provider.length === 0) {
    return <p className="text-sm text-muted-foreground">No token usage yet</p>;
  }
  return (
    <div className="max-w-full min-w-0 overflow-x-auto overscroll-x-contain rounded-lg border border-border">
      <table className="w-max min-w-full border-collapse text-left text-sm">
        <caption className="sr-only">
          Token usage by provider for {title}
        </caption>
        <thead>
          <tr className="border-b border-border bg-muted/40">
            <th
              className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
              scope="col"
            >
              Provider
            </th>
            <th
              className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
              scope="col"
            >
              Total tokens
            </th>
            <th
              className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
              scope="col"
            >
              Input tokens
            </th>
            <th
              className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
              scope="col"
            >
              Output tokens
            </th>
            <th
              className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
              scope="col"
            >
              Cached input tokens
            </th>
            <th
              className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
              scope="col"
            >
              Requests
            </th>
            <th
              className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
              scope="col"
            >
              Last used
            </th>
          </tr>
        </thead>
        <tbody>
          {usage.by_provider.map((provider: ProviderUsage) => (
            <tr
              className="border-b border-border last:border-b-0"
              data-provider-row={provider.provider}
              key={provider.provider}
            >
              <th
                className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
                scope="row"
              >
                <span data-provider={provider.provider}>
                  {providerLabel(provider.provider)}
                </span>
              </th>
              <td className="px-3 py-2 tabular-nums">
                {formatTokenCount(provider.total_tokens)}
              </td>
              <td className="px-3 py-2 tabular-nums">
                {formatTokenCount(provider.input_tokens)}
              </td>
              <td className="px-3 py-2 tabular-nums">
                {formatTokenCount(provider.output_tokens)}
              </td>
              <td className="px-3 py-2 tabular-nums">
                {formatTokenCount(provider.cached_input_tokens)}
              </td>
              <td className="px-3 py-2 tabular-nums">
                {formatTokenCount(provider.request_count)}
              </td>
              <td className="px-3 py-2 whitespace-nowrap">
                {formatLastUsed(provider.last_used_at)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function UsageCard({
  usage,
  session,
}: {
  usage: SessionUsage;
  session: Session | undefined;
}) {
  const title = session?.title ?? usage.session_id;
  const totals = [
    { label: 'Total tokens', value: formatTokenCount(usage.total_tokens) },
    { label: 'Input tokens', value: formatTokenCount(usage.input_tokens) },
    { label: 'Output tokens', value: formatTokenCount(usage.output_tokens) },
    {
      label: 'Cached input tokens',
      value: formatTokenCount(usage.cached_input_tokens),
    },
    { label: 'Requests', value: formatTokenCount(usage.request_count) },
    { label: 'Last used', value: formatLastUsed(usage.last_used_at) },
  ];
  return (
    <li
      className="flex min-w-0 flex-col gap-4 rounded-xl border border-border bg-card p-4 shadow-xs"
      data-admin-usage={usage.session_id}
    >
      <div className="flex min-w-0 flex-col gap-1">
        <h3 className="min-w-0 text-base leading-snug font-medium wrap-anywhere">
          {`Token usage for ${title}`}
        </h3>
        <p className="min-w-0 font-mono text-xs wrap-anywhere text-muted-foreground">
          {usage.session_id}
        </p>
      </div>
      <dl
        aria-label={`Token usage totals for ${title}`}
        className="grid min-w-0 grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6"
      >
        {totals.map((item) => (
          <div className="flex min-w-0 flex-col gap-0.5" key={item.label}>
            <dt className="text-xs text-muted-foreground">{item.label}</dt>
            <dd className="min-w-0 text-sm font-medium wrap-break-word tabular-nums">
              {item.value}
            </dd>
          </div>
        ))}
      </dl>
      <div className="flex min-w-0 flex-col gap-2">
        <h4 className="text-sm font-medium text-foreground">
          Provider breakdown
        </h4>
        <ProviderUsageTable title={title} usage={usage} />
      </div>
    </li>
  );
}

function AdminPage({ api = consoleApi }: AdminPageProps = {}) {
  const admin = useAdminSessions(api);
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
        <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-2">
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
            <ul
              className="flex min-w-0 flex-col gap-3"
              aria-label="Token usage by session"
            >
              {usage.sessions.map((sessionUsage) => (
                <UsageCard
                  key={sessionUsage.session_id}
                  session={sessionMap.get(sessionUsage.session_id)}
                  usage={sessionUsage}
                />
              ))}
            </ul>
          )}
      </section>
    </AdminShell>
  );
}

export default AdminPage;
