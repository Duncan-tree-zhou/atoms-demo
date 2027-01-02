import { cn } from 'cn';
import {
  type FormEvent,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import { Link } from 'react-router';
import type {
  AdminSessionSummary,
  AdminSessionsSort,
  AdminUserSummary,
} from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import {
  ExternalLinkIcon,
  RetryIcon,
  TrashIcon,
} from '@/features/console/components/Icons';
import { SessionStatusBadge } from '@/features/console/components/StatusBadge';
import { formatBytes } from '@/features/console/data';
import {
  describeConsoleError,
  isAbortError,
  isForbiddenError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { resolveCanonicalPublishedUrl } from '@/features/console/published-url';
import type { SessionStatus } from '@/features/console/types';
import { useMediaQuery } from '@/shared/hooks/useMediaQuery';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button, buttonVariants } from '@/UI/Base/button';
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from '@/UI/Base/empty';
import { Label } from '@/UI/Base/label';
import { Skeleton } from '@/UI/Base/skeleton';
import {
  formatLastUsed,
  formatNumber,
  safeHttpUrl,
  shortSessionId,
} from '../admin-utils';
import { AdminSessionDeleteDialog } from './AdminSessionDeleteDialog';
import { TokenCountValue } from './TokenCountValue';

export interface AdminSessionsTabProps {
  api?: ConsoleApi;
}

interface ResolvedSessionLink {
  href: string;
  label: string;
  isCustomRoute: boolean;
}

const SESSION_STATUS_OPTIONS: readonly {
  value: '' | SessionStatus;
  label: string;
}[] = [
  { value: '', label: 'All statuses' },
  { value: 'idle', label: 'Idle' },
  { value: 'queued', label: 'Queued' },
  { value: 'generating', label: 'Generating' },
  { value: 'awaiting_plan', label: 'Plan ready' },
  { value: 'publishing', label: 'Publishing' },
  { value: 'failed', label: 'Failed' },
  { value: 'deleting', label: 'Deleting' },
  { value: 'delete_ready', label: 'Ready to delete' },
  { value: 'delete_failed', label: 'Delete failed' },
];

const SORT_OPTIONS: readonly { value: AdminSessionsSort; label: string }[] = [
  { value: 'updated_at_desc', label: 'Recently updated' },
  { value: 'created_at_desc', label: 'Recently created' },
  { value: 'tokens_desc', label: 'Most tokens' },
  { value: 'media_bytes_desc', label: 'Largest media' },
];

const fieldClassName =
  'h-9 min-w-0 rounded-md border border-input bg-background px-2.5 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50';

function resolveSessionPublishedLink(
  session: AdminSessionSummary,
): ResolvedSessionLink | null {
  const customRouteName = session.route_names.find(
    (name) => name.trim() !== '',
  );
  const resolved = resolveCanonicalPublishedUrl({
    publishedUrl: session.published_url,
    sessionId: session.id,
    customRouteName: customRouteName ?? null,
    pageOrigin: typeof window !== 'undefined' ? window.location.origin : null,
  });
  if (resolved) {
    return {
      href: resolved.canonicalUrl,
      label: resolved.isCustomRoute ? `/p/${resolved.routeName}/` : 'Open site',
      isCustomRoute: resolved.isCustomRoute,
    };
  }
  const fallback = safeHttpUrl(session.published_url);
  if (!fallback) return null;
  return {
    href: fallback,
    label: 'Open site',
    isCustomRoute: false,
  };
}

export function AdminSessionsTab({ api = consoleApi }: AdminSessionsTabProps) {
  const isDesktop = useMediaQuery('(min-width: 768px)');
  const ownerSelectId = useId();
  const statusSelectId = useId();
  const sortSelectId = useId();
  const searchInputId = useId();

  const [users, setUsers] = useState<AdminUserSummary[]>([]);
  const [sessions, setSessions] = useState<AdminSessionSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusFeedback, setStatusFeedback] = useState<string | null>(null);

  const [ownerId, setOwnerId] = useState('');
  const [statusFilter, setStatusFilter] = useState<'' | SessionStatus>('');
  const [searchDraft, setSearchDraft] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  const [sort, setSort] = useState<AdminSessionsSort>('updated_at_desc');
  const [deleteTarget, setDeleteTarget] = useState<AdminSessionSummary | null>(
    null,
  );

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    const controller = new AbortController();
    void api
      .listAdminUsers(controller.signal)
      .then((res) => {
        if (mountedRef.current) setUsers(res.users);
      })
      .catch(() => {
        // Owner dropdown is best-effort; sessions list remains usable.
      });
    return () => {
      mountedRef.current = false;
      controller.abort();
    };
  }, [api]);

  const loadSessions = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const requestId = requestIdRef.current + 1;
    requestIdRef.current = requestId;
    setRefreshing(true);
    setError(null);

    try {
      const response = await api.listAdminSessions({
        ...(ownerId !== '' ? { ownerId } : {}),
        ...(statusFilter !== '' ? { status: statusFilter } : {}),
        ...(searchQuery !== '' ? { q: searchQuery } : {}),
        sort,
        signal: controller.signal,
      });
      if (!mountedRef.current || requestId !== requestIdRef.current) return;
      setSessions(response.sessions);
      setTotal(response.total);
      setLoading(false);
      setRefreshing(false);
    } catch (caught) {
      if (!mountedRef.current || requestId !== requestIdRef.current) return;
      if (
        isAbortError(caught) ||
        isUnauthorizedError(caught) ||
        isForbiddenError(caught)
      ) {
        return;
      }
      setError(describeConsoleError(caught));
      setLoading(false);
      setRefreshing(false);
    }
  }, [api, ownerId, searchQuery, sort, statusFilter]);

  useEffect(() => {
    void loadSessions();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadSessions]);

  const handleSearchSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSearchQuery(searchDraft.trim());
  };

  const hasActiveFilters =
    ownerId !== '' || statusFilter !== '' || searchQuery !== '';

  const handleClearFilters = () => {
    setOwnerId('');
    setStatusFilter('');
    setSearchDraft('');
    setSearchQuery('');
  };

  const handleSessionUpdated = useCallback((updated: AdminSessionSummary) => {
    setSessions((current) =>
      current.map((item) => (item.id === updated.id ? updated : item)),
    );
    setDeleteTarget((current) =>
      current && current.id === updated.id ? updated : current,
    );
  }, []);

  const handleSessionDeleted = useCallback((sessionId: string) => {
    setSessions((current) => current.filter((item) => item.id !== sessionId));
    setTotal((count) => Math.max(0, count - 1));
    setDeleteTarget(null);
    setStatusFeedback('Session permanently deleted.');
  }, []);

  return (
    <section
      aria-labelledby="admin-sessions-heading"
      className="flex min-w-0 flex-col gap-4"
      data-admin-sessions-tab="true"
    >
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <h1
            className="text-2xl font-semibold tracking-tight"
            id="admin-sessions-heading"
          >
            All sessions
          </h1>
          <p className="text-sm leading-relaxed text-muted-foreground">
            Inspect retained sessions across all accounts (read-only) or run
            safeguarded two-step force deletion.
          </p>
        </div>
        <Button
          aria-busy={refreshing}
          onClick={() => {
            void loadSessions();
          }}
          size="sm"
          type="button"
          variant="outline"
        >
          <RetryIcon className="size-3.5" />
          Refresh
        </Button>
      </div>

      <form
        className="grid min-w-0 grid-cols-1 gap-3 rounded-lg border border-border bg-card p-3 sm:grid-cols-2 lg:grid-cols-4"
        onSubmit={handleSearchSubmit}
      >
        <div className="flex min-w-0 flex-col gap-1">
          <Label
            className="text-xs text-muted-foreground"
            htmlFor={ownerSelectId}
          >
            Owner
          </Label>
          <select
            className={fieldClassName}
            id={ownerSelectId}
            onChange={(event) => setOwnerId(event.target.value)}
            value={ownerId}
          >
            <option value="">All owners</option>
            {users.map((user) => (
              <option key={user.id} value={user.id}>
                {user.is_active ? user.username : `${user.username} (disabled)`}
              </option>
            ))}
          </select>
        </div>

        <div className="flex min-w-0 flex-col gap-1">
          <Label
            className="text-xs text-muted-foreground"
            htmlFor={statusSelectId}
          >
            Status
          </Label>
          <select
            className={fieldClassName}
            id={statusSelectId}
            onChange={(event) =>
              setStatusFilter(event.target.value as '' | SessionStatus)
            }
            value={statusFilter}
          >
            {SESSION_STATUS_OPTIONS.map((option) => (
              <option key={option.value || 'all'} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>

        <div className="flex min-w-0 flex-col gap-1">
          <Label
            className="text-xs text-muted-foreground"
            htmlFor={sortSelectId}
          >
            Sort by
          </Label>
          <select
            className={fieldClassName}
            id={sortSelectId}
            onChange={(event) =>
              setSort(event.target.value as AdminSessionsSort)
            }
            value={sort}
          >
            {SORT_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>

        <div className="flex min-w-0 flex-col gap-1">
          <Label
            className="text-xs text-muted-foreground"
            htmlFor={searchInputId}
          >
            Search
          </Label>
          <div className="flex min-w-0 gap-1.5">
            <input
              className={`${fieldClassName} flex-1`}
              id={searchInputId}
              maxLength={128}
              onChange={(event) => setSearchDraft(event.target.value)}
              placeholder="Title, owner, route, or ID"
              type="search"
              value={searchDraft}
            />
            <Button size="sm" type="submit" variant="outline">
              Search
            </Button>
          </div>
        </div>

        {hasActiveFilters && (
          <div className="flex items-center justify-between gap-2 sm:col-span-2 lg:col-span-4">
            <span className="text-xs text-muted-foreground tabular-nums">
              {`Showing ${formatNumber(sessions.length)} of ${formatNumber(total)} matching sessions`}
            </span>
            <Button
              onClick={handleClearFilters}
              size="sm"
              type="button"
              variant="ghost"
            >
              Clear filters
            </Button>
          </div>
        )}
      </form>

      {statusFeedback !== null && (
        <div
          aria-live="polite"
          className="rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-sm text-foreground"
          role="status"
        >
          {statusFeedback}
        </div>
      )}

      {error !== null && (
        <div className="flex flex-col items-start gap-2">
          <Alert variant="destructive">
            <AlertTitle>Could not load sessions</AlertTitle>
            <AlertDescription>{error}</AlertDescription>
          </Alert>
          <Button
            onClick={() => {
              void loadSessions();
            }}
            size="sm"
            type="button"
            variant="outline"
          >
            <RetryIcon className="size-3.5" />
            Retry
          </Button>
        </div>
      )}

      {loading && (
        <div
          aria-live="polite"
          className="flex flex-col gap-2 rounded-lg border border-border p-3"
          role="status"
        >
          <span className="sr-only">Loading all sessions…</span>
          {[0, 1, 2].map((item) => (
            <Skeleton className="h-10 w-full" key={item} />
          ))}
        </div>
      )}

      {!loading && error === null && sessions.length === 0 && (
        <Empty className="border bg-card p-6">
          <EmptyHeader className="gap-2">
            <EmptyTitle className="text-base">
              {hasActiveFilters
                ? 'No sessions match these filters'
                : 'No retained sessions yet'}
            </EmptyTitle>
            <EmptyDescription>
              {hasActiveFilters
                ? 'Try clearing or widening your filter criteria.'
                : 'Sessions created by any account will appear here.'}
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      )}

      {!loading && sessions.length > 0 && isDesktop && (
        <div
          className="relative max-w-full min-w-0 overflow-x-auto overscroll-x-contain rounded-lg border border-border"
          data-admin-sessions-scroll="true"
        >
          <table
            className="w-max min-w-full border-collapse text-left text-sm"
            data-admin-sessions-table="true"
          >
            <caption className="sr-only">All retained sessions</caption>
            <thead className="bg-muted">
              <tr className="border-b border-border">
                <th
                  className="px-3 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Session
                </th>
                <th
                  className="px-3 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Owner
                </th>
                <th
                  className="px-3 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Status
                </th>
                <th
                  className="px-3 py-2 text-right font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Tokens
                </th>
                <th
                  className="px-3 py-2 text-right font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Media
                </th>
                <th
                  className="px-3 py-2 text-right font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Submissions
                </th>
                <th
                  className="px-3 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Published
                </th>
                <th
                  className="px-3 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Updated
                </th>
                <th
                  className="px-3 py-2 text-right font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Actions
                </th>
              </tr>
            </thead>
            <tbody>
              {sessions.map((session) => {
                const publishedLink = resolveSessionPublishedLink(session);
                return (
                  <tr
                    className="border-b border-border last:border-b-0 hover:bg-muted/30"
                    data-admin-session-row={session.id}
                    key={session.id}
                  >
                    <th
                      className="px-3 py-2 text-left align-middle font-normal"
                      scope="row"
                    >
                      <div className="flex min-w-0 flex-col gap-0.5">
                        <div className="flex items-center gap-2 whitespace-nowrap">
                          <span
                            className="max-w-52 truncate font-medium text-foreground"
                            title={session.title}
                          >
                            {session.title}
                          </span>
                          <code
                            className="font-mono text-xs text-muted-foreground"
                            title={session.id}
                          >
                            {shortSessionId(session.id)}
                          </code>
                        </div>
                        {session.route_names.length > 0 && (
                          <div className="flex flex-wrap gap-1">
                            {session.route_names.map((routeName) => (
                              <span
                                className="inline-flex items-center rounded-sm border border-border bg-muted/50 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground"
                                key={routeName}
                              >
                                /p/{routeName}/
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </th>
                    <td className="px-3 py-2 whitespace-nowrap">
                      <div className="flex items-center gap-1.5">
                        <span className="text-sm font-medium text-foreground">
                          {session.owner_username}
                        </span>
                        {!session.owner_is_active && (
                          <span className="inline-flex items-center rounded-full border border-destructive/30 bg-destructive/10 px-1.5 py-0.5 text-[11px] font-medium text-destructive">
                            Disabled
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap">
                      <SessionStatusBadge status={session.status} />
                    </td>
                    <td className="px-3 py-2 text-right whitespace-nowrap tabular-nums">
                      <TokenCountValue value={session.total_tokens} />
                    </td>
                    <td className="px-3 py-2 text-right text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                      {`${formatNumber(session.media_count)} (${formatBytes(session.media_bytes)})`}
                    </td>
                    <td className="px-3 py-2 text-right whitespace-nowrap tabular-nums">
                      {formatNumber(session.submission_count)}
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap">
                      {publishedLink ? (
                        <a
                          aria-label={`Open published site for ${session.title}`}
                          className="inline-flex items-center gap-1 text-xs font-medium text-primary underline underline-offset-2 outline-none hover:text-primary/80 focus-visible:ring-2 focus-visible:ring-ring/60"
                          href={publishedLink.href}
                          rel="noopener noreferrer"
                          target="_blank"
                          title={publishedLink.href}
                        >
                          Open site
                          <ExternalLinkIcon className="size-3" />
                        </a>
                      ) : (
                        <span className="text-xs text-muted-foreground">—</span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-xs whitespace-nowrap text-muted-foreground">
                      {formatLastUsed(session.updated_at)}
                    </td>
                    <td className="px-3 py-2 text-right whitespace-nowrap">
                      <div className="inline-flex items-center justify-end gap-1.5">
                        <Link
                          aria-label={`Inspect ${session.title}`}
                          className={buttonVariants({
                            variant: 'outline',
                            size: 'sm',
                          })}
                          to={`/admin/sessions/${encodeURIComponent(session.id)}`}
                        >
                          Inspect
                        </Link>
                        <Button
                          aria-label={`Force delete ${session.title}`}
                          onClick={() => {
                            setStatusFeedback(null);
                            setDeleteTarget(session);
                          }}
                          size="sm"
                          type="button"
                          variant="outline"
                        >
                          <TrashIcon className="size-3.5 text-destructive" />
                          Delete
                        </Button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {!loading && sessions.length > 0 && !isDesktop && (
        <ul
          aria-label="All retained sessions"
          className="flex min-w-0 flex-col gap-3"
          data-admin-sessions-cards="true"
        >
          {sessions.map((session) => {
            const publishedLink = resolveSessionPublishedLink(session);
            return (
              <li
                className="min-w-0 rounded-lg border border-border bg-card p-3.5 shadow-xs"
                data-admin-session-card={session.id}
                key={session.id}
              >
                <article
                  aria-label={`Session ${session.title}`}
                  className="flex min-w-0 flex-col gap-3"
                >
                  <div className="flex min-w-0 items-start justify-between gap-2">
                    <div className="flex min-w-0 flex-col gap-0.5">
                      <h2
                        className="text-sm font-semibold wrap-break-word text-foreground"
                        title={session.title}
                      >
                        {session.title}
                      </h2>
                      <code
                        className="font-mono text-xs text-muted-foreground"
                        title={session.id}
                      >
                        {shortSessionId(session.id)}
                      </code>
                    </div>
                    <div className="shrink-0">
                      <SessionStatusBadge status={session.status} />
                    </div>
                  </div>

                  <dl className="grid min-w-0 grid-cols-2 gap-x-3 gap-y-2 border-t border-border pt-2.5 text-xs">
                    <div className="min-w-0">
                      <dt className="text-muted-foreground">Owner</dt>
                      <dd className="mt-0.5 flex min-w-0 flex-wrap items-center gap-1.5 font-medium text-foreground">
                        <span className="truncate">
                          {session.owner_username}
                        </span>
                        {!session.owner_is_active && (
                          <span className="inline-flex shrink-0 items-center rounded-full border border-destructive/30 bg-destructive/10 px-1.5 py-0.5 text-[11px] font-medium text-destructive">
                            Disabled
                          </span>
                        )}
                      </dd>
                    </div>
                    <div className="min-w-0">
                      <dt className="text-muted-foreground">Tokens</dt>
                      <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                        <TokenCountValue value={session.total_tokens} />
                      </dd>
                    </div>
                    <div className="min-w-0">
                      <dt className="text-muted-foreground">Media</dt>
                      <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                        {`${formatNumber(session.media_count)} (${formatBytes(session.media_bytes)})`}
                      </dd>
                    </div>
                    <div className="min-w-0">
                      <dt className="text-muted-foreground">Submissions</dt>
                      <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                        {formatNumber(session.submission_count)}
                      </dd>
                    </div>
                    <div className="min-w-0">
                      <dt className="text-muted-foreground">Published</dt>
                      <dd className="mt-0.5 min-w-0">
                        {publishedLink ? (
                          <a
                            aria-label={`Open published site for ${session.title}`}
                            className="inline-flex max-w-full items-center gap-1 font-medium text-primary underline underline-offset-2 outline-none hover:text-primary/80 focus-visible:ring-2 focus-visible:ring-ring/60"
                            href={publishedLink.href}
                            rel="noopener noreferrer"
                            target="_blank"
                            title={publishedLink.href}
                          >
                            <span
                              className={cn(
                                'min-w-0 truncate',
                                publishedLink.isCustomRoute && 'font-mono',
                              )}
                            >
                              {publishedLink.label}
                            </span>
                            <ExternalLinkIcon className="size-3 shrink-0" />
                          </a>
                        ) : (
                          <span className="text-muted-foreground">—</span>
                        )}
                      </dd>
                    </div>
                    <div className="min-w-0">
                      <dt className="text-muted-foreground">Updated</dt>
                      <dd className="mt-0.5 wrap-break-word text-foreground">
                        {formatLastUsed(session.updated_at)}
                      </dd>
                    </div>
                  </dl>

                  <div className="flex min-w-0 items-center gap-2 border-t border-border pt-2.5">
                    <Link
                      aria-label={`Inspect ${session.title}`}
                      className={cn(
                        buttonVariants({
                          variant: 'outline',
                          size: 'sm',
                        }),
                        'flex-1',
                      )}
                      to={`/admin/sessions/${encodeURIComponent(session.id)}`}
                    >
                      Inspect
                    </Link>
                    <Button
                      aria-label={`Force delete ${session.title}`}
                      className="flex-1"
                      onClick={() => {
                        setStatusFeedback(null);
                        setDeleteTarget(session);
                      }}
                      size="sm"
                      type="button"
                      variant="outline"
                    >
                      <TrashIcon className="size-3.5 text-destructive" />
                      Delete
                    </Button>
                  </div>
                </article>
              </li>
            );
          })}
        </ul>
      )}

      <AdminSessionDeleteDialog
        api={api}
        onClose={() => setDeleteTarget(null)}
        onSessionDeleted={handleSessionDeleted}
        onSessionUpdated={handleSessionUpdated}
        session={deleteTarget}
      />
    </section>
  );
}
