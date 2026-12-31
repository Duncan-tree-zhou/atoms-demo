import { cn } from 'cn';
import { Fragment, useId, useState } from 'react';
import type {
  ProviderUsage,
  SessionUsage,
  UsageSessionsResponse,
} from '@/features/console/admin-types';
import { ChevronRightIcon } from '@/features/console/components/Icons';
import type { Session } from '@/features/console/types';
import {
  formatLastUsed,
  formatNumber,
  isSessionTokenLimitReached,
  providerLabel,
  shortSessionId,
} from '../admin-utils';
import {
  orderedVisibleUsageColumns,
  type UsageColumnDefinition,
  type UsageColumnId,
} from '../usage-columns';
import { TokenCountValue } from './TokenCountValue';

export interface UsageTableProps {
  usage: UsageSessionsResponse;
  sessionMap?: ReadonlyMap<string, Session>;
  visibleColumns: readonly UsageColumnId[];
}

function UsageDataCell({
  column,
  usage,
}: {
  column: UsageColumnDefinition;
  usage: SessionUsage;
}) {
  if (column.id === 'owner') {
    const owner = usage.owner_username?.trim() ?? '';
    return (
      <td
        className="px-3 py-1.5 whitespace-nowrap"
        data-usage-column={column.id}
      >
        {owner === '' ? (
          <span className="text-xs text-muted-foreground">—</span>
        ) : (
          <span
            className="block max-w-36 truncate text-xs font-medium text-foreground"
            title={owner}
          >
            {owner}
          </span>
        )}
      </td>
    );
  }
  if (column.id === 'providers') {
    const summary = usage.by_provider
      .map((provider) => providerLabel(provider.provider))
      .join(', ');
    return (
      <td
        className="px-3 py-1.5 whitespace-nowrap"
        data-usage-column={column.id}
      >
        {summary === '' ? (
          <span className="text-xs text-muted-foreground">None</span>
        ) : (
          <span className="block max-w-56 truncate text-xs" title={summary}>
            {summary}
          </span>
        )}
      </td>
    );
  }
  if (
    column.format === 'token' &&
    column.field !== undefined &&
    column.field !== 'last_used_at'
  ) {
    return (
      <td
        className={cn(
          'px-3 py-1.5 whitespace-nowrap tabular-nums',
          column.align === 'right' && 'text-right',
        )}
        data-usage-column={column.id}
      >
        <TokenCountValue value={usage[column.field]} />
      </td>
    );
  }
  if (
    column.format === 'number' &&
    column.field !== undefined &&
    column.field !== 'last_used_at'
  ) {
    return (
      <td
        className={cn(
          'px-3 py-1.5 whitespace-nowrap tabular-nums',
          column.align === 'right' && 'text-right',
        )}
        data-usage-column={column.id}
      >
        {formatNumber(usage[column.field])}
      </td>
    );
  }
  if (column.format === 'last_used') {
    return (
      <td
        className="px-3 py-1.5 whitespace-nowrap"
        data-usage-column={column.id}
      >
        {formatLastUsed(usage.last_used_at)}
      </td>
    );
  }
  return null;
}

function ProviderUsageRow({ provider }: { provider: ProviderUsage }) {
  return (
    <tr
      className="border-b border-border last:border-b-0"
      data-provider-row={provider.provider}
    >
      <th
        className="px-2 py-1 font-medium whitespace-nowrap text-foreground"
        scope="row"
      >
        <span data-provider={provider.provider}>
          {providerLabel(provider.provider)}
        </span>
      </th>
      <td className="px-2 py-1 text-right tabular-nums">
        <TokenCountValue value={provider.total_tokens} />
      </td>
      <td className="px-2 py-1 text-right tabular-nums">
        <TokenCountValue value={provider.input_tokens} />
      </td>
      <td className="px-2 py-1 text-right tabular-nums">
        <TokenCountValue value={provider.output_tokens} />
      </td>
      <td className="px-2 py-1 text-right tabular-nums">
        <TokenCountValue value={provider.cached_input_tokens} />
      </td>
      <td className="px-2 py-1 text-right tabular-nums">
        {formatNumber(provider.request_count)}
      </td>
      <td className="px-2 py-1 whitespace-nowrap">
        {formatLastUsed(provider.last_used_at)}
      </td>
    </tr>
  );
}

function ProviderBreakdown({
  usage,
  title,
}: {
  usage: SessionUsage;
  title: string;
}) {
  if (usage.by_provider.length === 0) {
    return <p className="text-xs text-muted-foreground">No token usage yet</p>;
  }
  return (
    <div className="relative max-w-full min-w-0 overflow-x-auto overscroll-x-contain">
      <table className="w-max min-w-full border-collapse text-left text-xs">
        <caption className="sr-only">
          Token usage by provider for {title}
        </caption>
        <thead>
          <tr className="border-b border-border">
            <th
              className="px-2 py-1 font-medium whitespace-nowrap text-muted-foreground"
              scope="col"
            >
              Provider
            </th>
            <th
              className="px-2 py-1 text-right font-medium whitespace-nowrap text-muted-foreground"
              scope="col"
            >
              Total tokens
            </th>
            <th
              className="px-2 py-1 text-right font-medium whitespace-nowrap text-muted-foreground"
              scope="col"
            >
              Input tokens
            </th>
            <th
              className="px-2 py-1 text-right font-medium whitespace-nowrap text-muted-foreground"
              scope="col"
            >
              Output tokens
            </th>
            <th
              className="px-2 py-1 text-right font-medium whitespace-nowrap text-muted-foreground"
              scope="col"
            >
              Cached input tokens
            </th>
            <th
              className="px-2 py-1 text-right font-medium whitespace-nowrap text-muted-foreground"
              scope="col"
            >
              Requests
            </th>
            <th
              className="px-2 py-1 font-medium whitespace-nowrap text-muted-foreground"
              scope="col"
            >
              Last used
            </th>
          </tr>
        </thead>
        <tbody>
          {usage.by_provider.map((provider, index) => (
            <ProviderUsageRow
              key={`${provider.provider}-${index}`}
              provider={provider}
            />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function UsageRow({
  usage,
  session,
  visibleColumns,
  expanded,
  sessionTokenLimit,
  onToggleProviders,
}: {
  usage: SessionUsage;
  session: Session | undefined;
  visibleColumns: readonly UsageColumnDefinition[];
  expanded: boolean;
  sessionTokenLimit?: number;
  onToggleProviders: () => void;
}) {
  const providerRowId = useId();
  const title =
    (usage.session_title !== undefined && usage.session_title.trim() !== ''
      ? usage.session_title
      : undefined) ??
    session?.title ??
    usage.session_id;
  const fullId = usage.session_id;
  const shortId = shortSessionId(fullId);
  const providerCount = usage.by_provider.length;
  const limitReached = isSessionTokenLimitReached(
    usage.total_tokens,
    sessionTokenLimit,
  );

  return (
    <>
      <tr
        className="border-b border-border hover:bg-muted/40"
        data-admin-usage={fullId}
      >
        <th
          className="px-3 py-1.5 text-left align-middle font-normal"
          scope="row"
        >
          <div className="flex min-w-0 items-center gap-2 whitespace-nowrap">
            <span
              className="max-w-56 min-w-0 truncate text-sm font-medium text-foreground"
              title={title}
            >
              {title}
            </span>
            <code
              className="shrink-0 font-mono text-xs text-muted-foreground"
              title={fullId}
            >
              {shortId}
            </code>
            <span className="sr-only">Full session ID: {fullId}</span>
            <button
              aria-controls={expanded ? providerRowId : undefined}
              aria-expanded={expanded}
              aria-label={`${expanded ? 'Hide' : 'Show'} provider breakdown for ${title}`}
              className="inline-flex shrink-0 items-center gap-0.5 rounded-sm px-1 py-0.5 text-xs font-medium text-muted-foreground outline-none hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/60"
              onClick={onToggleProviders}
              type="button"
            >
              <ChevronRightIcon
                className={cn('size-3', expanded && 'rotate-90')}
              />
              <span>
                Providers{providerCount > 0 ? ` (${providerCount})` : ''}
              </span>
            </button>
            {limitReached && (
              <span
                className="inline-flex shrink-0 items-center gap-1 rounded-full border border-destructive/30 bg-destructive/10 px-1.5 py-0.5 text-[11px] font-medium whitespace-nowrap text-destructive"
                data-usage-limit-reached="true"
              >
                <span
                  aria-hidden="true"
                  className="size-1.5 shrink-0 rounded-full bg-destructive"
                />
                Limit reached
              </span>
            )}
          </div>
        </th>
        {visibleColumns
          .filter((column) => column.id !== 'session')
          .map((column) => (
            <UsageDataCell column={column} key={column.id} usage={usage} />
          ))}
      </tr>
      {expanded && (
        <tr
          className="border-b border-border bg-muted/30 last:border-b-0"
          data-admin-provider-row={fullId}
          id={providerRowId}
        >
          <td className="px-3 py-2" colSpan={visibleColumns.length}>
            <ProviderBreakdown title={title} usage={usage} />
          </td>
        </tr>
      )}
    </>
  );
}

/**
 * Compact semantic Token usage table for /admin. The header is sticky inside
 * the scroll container and the container itself scrolls horizontally on narrow
 * viewports so the page never overflows.
 */
export function UsageTable({
  usage,
  sessionMap,
  visibleColumns,
}: UsageTableProps) {
  const [expandedSessions, setExpandedSessions] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const columns = orderedVisibleUsageColumns(visibleColumns);
  const sessionTokenLimit = usage.session_token_limit;

  const handleToggleProviders = (sessionId: string) => {
    setExpandedSessions((current) => {
      const next = new Set(current);
      if (next.has(sessionId)) next.delete(sessionId);
      else next.add(sessionId);
      return next;
    });
  };

  return (
    <div
      className="relative max-h-80 max-w-full min-w-0 overflow-auto overscroll-x-contain overscroll-y-contain rounded-lg border border-border"
      data-admin-usage-scroll="true"
    >
      <table
        className="w-max min-w-full border-collapse text-left text-sm"
        data-admin-usage-table="true"
      >
        <caption className="sr-only">Token usage by session</caption>
        <thead className="sticky top-0 z-10 bg-muted">
          <tr className="border-b border-border">
            {columns.map((column) => (
              <th
                className={cn(
                  'bg-muted px-3 py-2 font-medium whitespace-nowrap text-muted-foreground',
                  column.align === 'right' ? 'text-right' : 'text-left',
                )}
                data-usage-header={column.id}
                key={column.id}
                scope="col"
              >
                {column.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {usage.sessions.map((sessionUsage) => {
            const sessionId = sessionUsage.session_id;
            const expanded = expandedSessions.has(sessionId);
            return (
              <Fragment key={sessionId}>
                <UsageRow
                  expanded={expanded}
                  onToggleProviders={() => handleToggleProviders(sessionId)}
                  session={sessionMap?.get(sessionId)}
                  sessionTokenLimit={sessionTokenLimit}
                  usage={sessionUsage}
                  visibleColumns={columns}
                />
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
