import { formatBytes, formatSubmittedAt } from '../data';
import type { SiteDataStatsResponse } from '../types';
import { RetryIcon } from './Icons';

const countFormatter = new Intl.NumberFormat('en-US');

function formatStatCount(value: number): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) {
    return '0';
  }
  return countFormatter.format(Math.floor(value));
}

function pluralWord(count: number, singular: string): string {
  return count === 1 ? singular : `${singular}s`;
}

export interface DataStatsSummaryProps {
  stats: SiteDataStatsResponse | null;
  loading: boolean;
  refreshing: boolean;
  error: string | null;
  onRetry: () => void;
}

const cardClassName =
  'flex min-w-0 flex-col gap-0.5 rounded-lg border border-border bg-card px-3 py-2 shadow-xs';

export function DataStatsSummary({
  stats,
  loading,
  refreshing,
  error,
  onRetry,
}: DataStatsSummaryProps) {
  if (loading) {
    return (
      <section
        aria-busy="true"
        aria-label="Submission statistics"
        className="flex min-w-0 flex-col gap-2"
      >
        <div className="flex min-w-0 flex-col gap-2" role="status">
          <span className="sr-only">Loading submission statistics…</span>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <div className="h-16 rounded-lg border border-border bg-muted/40" />
            <div className="h-16 rounded-lg border border-border bg-muted/40" />
            <div className="h-16 rounded-lg border border-border bg-muted/40" />
            <div className="h-16 rounded-lg border border-border bg-muted/40" />
          </div>
        </div>
      </section>
    );
  }

  return (
    <section
      aria-busy={refreshing}
      aria-label="Submission statistics"
      className="flex min-w-0 flex-col gap-2"
    >
      {stats !== null && (
        <div className="flex min-w-0 flex-col gap-2">
          <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-foreground">
              Submission statistics
            </h3>
            {refreshing && (
              <span
                aria-hidden="true"
                className="inline-flex items-center gap-1 text-xs text-muted-foreground"
              >
                <RetryIcon className="size-3 motion-safe:animate-spin" />
                Updating…
              </span>
            )}
          </div>
          <dl className="grid min-w-0 grid-cols-2 gap-2 sm:grid-cols-4">
            <div className={cardClassName}>
              <dt className="text-xs text-muted-foreground">
                Total submissions
              </dt>
              <dd className="text-lg font-semibold text-foreground tabular-nums">
                {formatStatCount(stats.total_records)}
              </dd>
            </div>
            <div className={cardClassName}>
              <dt className="text-xs text-muted-foreground">Last 24 hours</dt>
              <dd className="text-lg font-semibold text-foreground tabular-nums">
                {formatStatCount(stats.total_last_24h)}
              </dd>
            </div>
            <div className={cardClassName}>
              <dt className="text-xs text-muted-foreground">Last 7 days</dt>
              <dd className="text-lg font-semibold text-foreground tabular-nums">
                {formatStatCount(stats.total_last_7d)}
              </dd>
            </div>
            <div className={cardClassName}>
              <dt className="text-xs text-muted-foreground">
                Latest submission
              </dt>
              <dd className="text-sm font-medium wrap-anywhere text-foreground">
                {stats.last_submitted_at === null ? (
                  'No submissions yet'
                ) : (
                  <time
                    dateTime={stats.last_submitted_at}
                    title={stats.last_submitted_at}
                  >
                    {formatSubmittedAt(stats.last_submitted_at)}
                  </time>
                )}
              </dd>
            </div>
          </dl>
          {stats.collections.length === 0 ? (
            <p className="text-xs text-muted-foreground">
              No submissions yet — per-collection counts will appear here once
              forms are submitted.
            </p>
          ) : (
            <div className="flex min-w-0 flex-col gap-1">
              <p className="text-xs font-medium text-muted-foreground">
                Collections
              </p>
              <ul
                aria-label="Collection statistics"
                className="flex min-w-0 flex-wrap gap-2"
              >
                {stats.collections.map((collection, index) => (
                  <li
                    className="inline-flex max-w-full min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 rounded-lg border border-border bg-muted/30 px-2.5 py-1.5 text-xs"
                    key={`${collection.name}:${index}`}
                  >
                    <span className="max-w-full font-mono break-all text-foreground">
                      {collection.name}
                    </span>
                    <span className="whitespace-nowrap text-muted-foreground tabular-nums">
                      {`${formatStatCount(collection.record_count)} ${pluralWord(collection.record_count, 'record')}`}
                    </span>
                    <span className="whitespace-nowrap text-muted-foreground tabular-nums">
                      {formatBytes(collection.size_bytes)}
                    </span>
                    {collection.last_submitted_at !== null && (
                      <time
                        className="whitespace-nowrap text-muted-foreground"
                        dateTime={collection.last_submitted_at}
                        title={collection.last_submitted_at}
                      >
                        {formatSubmittedAt(collection.last_submitted_at)}
                      </time>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {error !== null && (
        <div
          className="flex min-w-0 flex-wrap items-start justify-between gap-2 rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm text-destructive"
          role="alert"
        >
          <div className="flex min-w-0 flex-col gap-0.5">
            <p className="font-medium">
              {stats === null
                ? 'Submission statistics unavailable'
                : 'Could not refresh submission statistics'}
            </p>
            <p className="min-w-0 text-xs wrap-break-word">{error}</p>
          </div>
          <button
            aria-label="Retry submission statistics"
            className="inline-flex shrink-0 items-center gap-1 rounded-md border border-input bg-background px-2.5 py-1 text-xs font-medium text-foreground shadow-xs outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50"
            onClick={onRetry}
            type="button"
          >
            <RetryIcon className="size-3" />
            Retry
          </button>
        </div>
      )}
    </section>
  );
}
