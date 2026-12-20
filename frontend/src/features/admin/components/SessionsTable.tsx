import { cn } from 'cn';
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { ExternalLinkIcon } from '@/features/console/components/Icons';
import { SessionStatusBadge } from '@/features/console/components/StatusBadge';
import type { Session } from '@/features/console/types';
import {
  formatAdminTimestamp,
  safeHttpUrl,
  shortSessionId,
} from '../admin-utils';
import { routePathFor } from '../route-config';
import {
  orderedVisibleSessionColumns,
  type SessionColumnId,
} from '../session-columns';
import type { AdminSessionConfigState } from '../useAdminSessions';
import { LastErrorValue } from './LastErrorValue';

export interface SessionsTableProps {
  sessions: readonly Session[];
  configs: Readonly<Record<string, AdminSessionConfigState>>;
  visibleColumns: readonly SessionColumnId[];
}

const manageRoutesLinkClassName =
  'inline-flex items-center gap-1 rounded-sm text-sm font-medium text-primary underline underline-offset-4 outline-none hover:text-primary/80 focus-visible:ring-2 focus-visible:ring-ring/60';

const cellClassName = 'px-3 py-1.5 whitespace-nowrap align-middle';

function SessionTitleCell({ session }: { session: Session }) {
  return (
    <td className={cellClassName} data-session-column="session">
      <div className="flex min-w-0 items-center gap-2">
        <span
          className="max-w-32 min-w-0 truncate text-sm font-medium text-foreground"
          title={session.title}
        >
          {session.title}
        </span>
        <code
          className="shrink-0 font-mono text-xs text-muted-foreground"
          title={session.id}
        >
          {shortSessionId(session.id)}
        </code>
        <span className="sr-only">Full session ID: {session.id}</span>
      </div>
    </td>
  );
}

function PublishedCell({ session }: { session: Session }) {
  const safePublishedUrl = safeHttpUrl(session.published_url);
  const displayUrl = session.published_url ?? safePublishedUrl;
  return (
    <td className={cellClassName} data-session-column="published">
      {safePublishedUrl !== null && displayUrl !== null ? (
        <a
          aria-label={`Open published site for ${session.title} (opens in a new tab): ${displayUrl}`}
          className="inline-flex max-w-32 min-w-0 items-center gap-1.5 rounded-sm text-sm text-primary underline underline-offset-4 outline-none hover:text-primary/80 focus-visible:ring-2 focus-visible:ring-ring/60"
          href={safePublishedUrl}
          rel="noopener noreferrer"
          target="_blank"
          title={displayUrl}
        >
          <ExternalLinkIcon className="size-3.5 shrink-0" />
          <span className="min-w-0 truncate">{displayUrl}</span>
        </a>
      ) : (
        <span className="text-sm text-muted-foreground">Not published</span>
      )}
    </td>
  );
}

function RoutesCell({
  session,
  entry,
}: {
  session: Session;
  entry: AdminSessionConfigState | undefined;
}) {
  const title = session.title;
  if (entry?.config) {
    const names = entry.config.route_names;
    const countLabel =
      names.length === 1 ? '1 custom route' : `${names.length} custom routes`;
    return (
      <td className={cellClassName} data-session-column="routes">
        <div
          className={cn(
            'flex min-w-0 items-center gap-1.5',
            entry.error === null && 'max-w-52 overflow-hidden',
          )}
        >
          <span className="shrink-0 text-xs text-foreground">{countLabel}</span>
          {names.length > 0 && (
            <ul
              aria-label={`Custom route aliases for ${title}`}
              className="flex min-w-0 items-center gap-1 overflow-hidden"
            >
              {names.map((name) => {
                const path = routePathFor(name);
                return (
                  <li key={name} className="min-w-0 shrink">
                    <code
                      className="block max-w-24 truncate rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground"
                      title={path}
                    >
                      {path}
                    </code>
                  </li>
                );
              })}
            </ul>
          )}
          {entry.error !== null && (
            <span className="shrink-0 text-xs text-destructive">
              Could not refresh custom routes.
            </span>
          )}
        </div>
      </td>
    );
  }
  let content: ReactNode;
  if (entry === undefined || entry.loading) {
    content = (
      <span className="text-xs text-muted-foreground">
        Loading custom routes…
      </span>
    );
  } else if (entry.error !== null) {
    content = (
      <span className="text-xs text-destructive">
        Could not load custom routes.
      </span>
    );
  } else {
    content = (
      <span className="text-xs text-muted-foreground">
        Custom routes unavailable.
      </span>
    );
  }
  return (
    <td className={cellClassName} data-session-column="routes">
      {content}
    </td>
  );
}

function SessionCell({
  columnId,
  session,
  entry,
}: {
  columnId: SessionColumnId;
  session: Session;
  entry: AdminSessionConfigState | undefined;
}) {
  switch (columnId) {
    case 'session':
      return <SessionTitleCell session={session} />;
    case 'status':
      return (
        <td className={cellClassName} data-session-column="status">
          <SessionStatusBadge status={session.status} />
        </td>
      );
    case 'published':
      return <PublishedCell session={session} />;
    case 'routes':
      return <RoutesCell entry={entry} session={session} />;
    case 'updated':
      return (
        <td
          className={cn(cellClassName, 'tabular-nums')}
          data-session-column="updated"
        >
          <span title={session.updated_at}>
            {formatAdminTimestamp(session.updated_at)}
          </span>
        </td>
      );
    case 'created':
      return (
        <td
          className={cn(cellClassName, 'tabular-nums')}
          data-session-column="created"
        >
          <span title={session.created_at}>
            {formatAdminTimestamp(session.created_at)}
          </span>
        </td>
      );
    case 'last_error': {
      const errorText = session.last_error?.trim() ?? '';
      return (
        <td className={cellClassName} data-session-column="last_error">
          {errorText !== '' ? (
            <LastErrorValue error={session.last_error ?? errorText} />
          ) : (
            <span className="text-muted-foreground">
              <span aria-hidden="true">—</span>
              <span className="sr-only">No last error</span>
            </span>
          )}
        </td>
      );
    }
    case 'actions':
      return (
        <td className={cellClassName} data-session-column="actions">
          <Link
            aria-label={`Manage routes for ${session.title}`}
            className={manageRoutesLinkClassName}
            to={`/admin/sessions/${encodeURIComponent(session.id)}`}
          >
            Manage routes
          </Link>
        </td>
      );
  }
}

/**
 * Compact semantic Sessions table for /admin. The header is sticky inside the
 * scroll container and the container itself scrolls horizontally on narrow
 * viewports so the page never overflows.
 */
export function SessionsTable({
  sessions,
  configs,
  visibleColumns,
}: SessionsTableProps) {
  const columns = orderedVisibleSessionColumns(visibleColumns);

  return (
    <div
      className="max-h-80 max-w-full min-w-0 overflow-auto overscroll-x-contain rounded-lg border border-border"
      data-admin-sessions-scroll="true"
    >
      <table
        className="w-max min-w-full border-collapse text-left text-sm"
        data-admin-sessions-table="true"
      >
        <caption className="sr-only">Retained sessions</caption>
        <thead className="sticky top-0 z-10 bg-muted">
          <tr className="border-b border-border">
            {columns.map((column) => (
              <th
                className="bg-muted px-3 py-2 text-left font-medium whitespace-nowrap text-muted-foreground"
                data-session-header={column.id}
                key={column.id}
                scope="col"
              >
                {column.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {sessions.map((session) => (
            <tr
              className="border-b border-border align-middle last:border-b-0 hover:bg-muted/40"
              data-admin-session={session.id}
              key={session.id}
            >
              {columns.map((column) => (
                <SessionCell
                  columnId={column.id}
                  entry={configs[session.id]}
                  key={column.id}
                  session={session}
                />
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
