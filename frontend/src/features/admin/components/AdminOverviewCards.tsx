import { cn } from 'cn';
import type { AdminOverviewResponse } from '@/features/console/admin-types';
import { RetryIcon } from '@/features/console/components/Icons';
import { formatBytes } from '@/features/console/data';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import { Skeleton } from '@/UI/Base/skeleton';
import { formatNumber, shortSessionId } from '../admin-utils';
import type { AdminUsageState } from '../useAdminUsage';
import { TokenCountValue } from './TokenCountValue';

export interface AdminOverviewCardsProps {
  overview: AdminOverviewResponse | null;
  state: AdminUsageState;
  error: string | null;
  onRetry: () => void;
}

const cardClassName =
  'flex min-w-0 flex-col gap-1 rounded-lg border border-border bg-card px-3.5 py-2.5 shadow-xs';

function formatStorageBackend(
  backend: AdminOverviewResponse['storage']['media_backend'],
): string {
  return backend === 'aliyun_oss' ? 'Aliyun OSS' : 'Local FS';
}

export function AdminOverviewCards({
  overview,
  state,
  error,
  onRetry,
}: AdminOverviewCardsProps) {
  if (state === 'loading' && overview === null) {
    return (
      <section
        aria-label="Platform overview"
        className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3"
        data-admin-overview-section="true"
      >
        <span className="sr-only" role="status">
          Loading platform overview…
        </span>
        {[0, 1, 2, 3, 4, 5].map((item) => (
          <Skeleton className="h-20 w-full rounded-lg" key={item} />
        ))}
      </section>
    );
  }

  const diskPct = overview?.storage.host_disk_free_pct ?? null;
  const minFreePct = overview?.storage.host_disk_min_free_pct ?? 20;
  const diskCritical = diskPct !== null && diskPct < minFreePct;
  const diskWarning =
    diskPct !== null && !diskCritical && diskPct <= minFreePct + 5;

  return (
    <section
      aria-label="Platform overview"
      className="flex min-w-0 flex-col gap-3"
      data-admin-overview-section="true"
    >
      {error !== null && (
        <div className="flex flex-col items-start gap-2">
          <Alert variant="destructive">
            <AlertTitle>
              {overview === null
                ? 'Could not load platform overview'
                : 'Could not refresh platform overview'}
            </AlertTitle>
            <AlertDescription>{error}</AlertDescription>
          </Alert>
          <Button
            aria-label="Retry loading platform overview"
            onClick={onRetry}
            size="sm"
            type="button"
            variant="outline"
          >
            <RetryIcon className="size-3.5" />
            Retry
          </Button>
        </div>
      )}

      {overview !== null && (
        <dl className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <div className={cardClassName} data-overview-card="users">
            <dt className="text-xs font-medium text-muted-foreground">Users</dt>
            <dd className="text-lg font-semibold text-foreground tabular-nums">
              {`${formatNumber(overview.users.active)} / ${formatNumber(overview.users.total)} active`}
            </dd>
            <p className="text-xs text-muted-foreground tabular-nums">
              {`${formatNumber(overview.users.active_admins)} / ${formatNumber(overview.users.admins)} active admins`}
            </p>
          </div>

          <div className={cardClassName} data-overview-card="sessions">
            <dt className="text-xs font-medium text-muted-foreground">
              Retained sessions
            </dt>
            <dd className="text-lg font-semibold text-foreground tabular-nums">
              {`${formatNumber(overview.sessions.total)} / ${formatNumber(overview.sessions.global_limit)}`}
            </dd>
            <p className="text-xs text-muted-foreground tabular-nums">
              {`${formatNumber(overview.sessions.published)} published · ${formatNumber(overview.sessions.deleting)} deleting`}
            </p>
          </div>

          <div className={cardClassName} data-overview-card="runtime">
            <dt className="text-xs font-medium text-muted-foreground">
              Runtime capacity
            </dt>
            <dd className="text-lg font-semibold text-foreground tabular-nums">
              {`${formatNumber(overview.runtime.generating_turns)} / ${formatNumber(overview.runtime.max_concurrent_turns)} turns`}
            </dd>
            <p className="text-xs text-muted-foreground tabular-nums">
              {`${formatNumber(overview.runtime.queued_turns)} queued · Publish: ${
                overview.runtime.publish_busy
                  ? overview.runtime.publishing_session_id
                    ? `Busy (${shortSessionId(overview.runtime.publishing_session_id)})`
                    : 'Busy'
                  : 'Idle'
              }`}
            </p>
          </div>

          <div className={cardClassName} data-overview-card="disk">
            <div className="flex items-center justify-between gap-2">
              <dt className="text-xs font-medium text-muted-foreground">
                Host free disk
              </dt>
              {(diskCritical || diskWarning) && (
                <span
                  className={cn(
                    'inline-flex items-center rounded-full px-1.5 py-0.5 text-[11px] font-medium whitespace-nowrap',
                    diskCritical
                      ? 'border border-destructive/30 bg-destructive/10 text-destructive'
                      : 'border border-warning/40 bg-warning/15 text-foreground',
                  )}
                  data-disk-warning="true"
                >
                  {diskCritical
                    ? `Below ${minFreePct}% watermark`
                    : `Near ${minFreePct}% watermark`}
                </span>
              )}
            </div>
            <dd className="text-lg font-semibold text-foreground tabular-nums">
              {diskPct === null ? 'Unavailable' : `${diskPct.toFixed(1)}% free`}
            </dd>
            <p className="text-xs text-muted-foreground tabular-nums">
              {overview.storage.host_disk_free_bytes !== null &&
              overview.storage.host_disk_total_bytes !== null
                ? `${formatBytes(overview.storage.host_disk_free_bytes)} free of ${formatBytes(overview.storage.host_disk_total_bytes)}`
                : `Safety watermark: ${minFreePct}%`}
            </p>
          </div>

          <div className={cardClassName} data-overview-card="media">
            <div className="flex items-center justify-between gap-2">
              <dt className="text-xs font-medium text-muted-foreground">
                Media storage
              </dt>
              <span className="inline-flex items-center rounded-full border border-border bg-muted px-1.5 py-0.5 text-[11px] font-medium whitespace-nowrap text-muted-foreground">
                {formatStorageBackend(overview.storage.media_backend)}
              </span>
            </div>
            <dd className="text-lg font-semibold text-foreground tabular-nums">
              {`${formatNumber(overview.storage.media_blob_count)} blobs (${formatBytes(overview.storage.media_physical_bytes)})`}
            </dd>
            <p className="text-xs text-muted-foreground tabular-nums">
              {`${formatNumber(overview.storage.media_asset_count)} assets · ${formatBytes(overview.storage.media_logical_bytes)} logical`}
            </p>
          </div>

          <div className={cardClassName} data-overview-card="usage">
            <dt className="text-xs font-medium text-muted-foreground">
              Aggregate tokens
            </dt>
            <dd className="text-lg font-semibold text-foreground tabular-nums">
              <TokenCountValue value={overview.usage.total_tokens} />
            </dd>
            <p className="text-xs text-muted-foreground tabular-nums">
              {`${formatNumber(overview.usage.request_count)} requests across retained sessions`}
            </p>
          </div>
        </dl>
      )}
    </section>
  );
}
