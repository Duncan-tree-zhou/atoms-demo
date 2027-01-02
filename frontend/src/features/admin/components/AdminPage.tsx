import { useCallback, useId, useState } from 'react';
import { useLocation, useParams } from 'react-router';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import { RetryIcon } from '@/features/console/components/Icons';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from '@/UI/Base/empty';
import { Label } from '@/UI/Base/label';
import { Skeleton } from '@/UI/Base/skeleton';
import {
  formatTokenCount,
  formatUpdatedTime,
  providerLabel,
} from '../admin-utils';
import {
  readStoredUsageColumns,
  resetStoredUsageColumns,
  toggleUsageColumn,
  type UsageColumnId,
  writeStoredUsageColumns,
} from '../usage-columns';
import { useAdminUsage } from '../useAdminUsage';
import { AdminInvitesTab } from './AdminInvitesTab';
import { AdminOverviewCards } from './AdminOverviewCards';
import { AdminSessionInspector } from './AdminSessionInspector';
import { AdminSessionsTab } from './AdminSessionsTab';
import {
  type AdminSectionTab,
  AdminShell,
  adminPanelIdFor,
  adminTabIdFor,
} from './AdminShell';
import { AdminUsersTab } from './AdminUsersTab';
import { UsageColumnsControl } from './UsageColumnsControl';
import { UsageTable } from './UsageTable';

export interface AdminPageProps {
  api?: ConsoleApi;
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

function AdminOverviewAndUsage({ api }: { api: ConsoleApi }) {
  const ownerFilterId = useId();
  const [ownerFilter, setOwnerFilter] = useState('');
  const admin = useAdminUsage(api, ownerFilter);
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

  const hasLoadedUsage = admin.usageState !== 'loading';
  const updatedTime = formatUpdatedTime(admin.lastUpdatedAt);
  const usage = admin.usage;

  return (
    <div className="flex min-w-0 flex-col gap-5">
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <h1 className="text-2xl font-semibold tracking-tight">
            Admin console
          </h1>
          <p className="text-sm leading-relaxed text-muted-foreground">
            Monitor platform health, capacity, and provider token usage across
            all accounts.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {admin.refreshing && hasLoadedUsage && (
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

      <AdminOverviewCards
        error={admin.overviewError}
        onRetry={admin.refresh}
        overview={admin.overview}
        state={admin.overviewState}
      />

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
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center gap-1.5">
              <Label
                className="text-xs whitespace-nowrap text-muted-foreground"
                htmlFor={ownerFilterId}
              >
                Owner
              </Label>
              <select
                aria-label="Filter usage by owner"
                className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
                id={ownerFilterId}
                onChange={(event) => setOwnerFilter(event.target.value)}
                value={ownerFilter}
              >
                <option value="">All owners</option>
                {admin.users.map((user) => (
                  <option key={user.id} value={user.id}>
                    {user.username}
                  </option>
                ))}
              </select>
            </div>
            <UsageColumnsControl
              onReset={handleResetUsageColumns}
              onToggle={handleToggleUsageColumn}
              visibleColumns={visibleUsageColumns}
            />
          </div>
        </div>

        {usage?.session_token_limit !== undefined && (
          <p
            className="text-xs leading-relaxed text-muted-foreground"
            data-admin-fixed-token-limit="true"
          >
            {`Fixed limit: ${formatTokenCount(usage.session_token_limit)} tokens per session`}
          </p>
        )}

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
                  {ownerFilter !== ''
                    ? 'No sessions with recorded usage match this owner.'
                    : 'Token usage appears here after a session makes model requests.'}
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          )}

        {admin.usageState === 'ready' &&
          usage !== null &&
          usage.sessions.length > 0 && (
            <UsageTable usage={usage} visibleColumns={visibleUsageColumns} />
          )}
      </section>
    </div>
  );
}

function resolveAdminTab(pathname: string): AdminSectionTab {
  const normalized = pathname.replace(/\/+$/, '').toLowerCase();
  if (normalized === '/admin/invites') return 'invites';
  if (normalized === '/admin/users') return 'users';
  if (
    normalized === '/admin/sessions' ||
    normalized.startsWith('/admin/sessions/')
  ) {
    return 'sessions';
  }
  return 'overview';
}

function AdminPage({ api = consoleApi }: AdminPageProps = {}) {
  const location = useLocation();
  const { sessionId } = useParams<{ sessionId?: string }>();
  const activeTab = resolveAdminTab(location.pathname);

  return (
    <AdminShell activeTab={activeTab}>
      <title>Admin console | Aether</title>
      <div
        aria-labelledby={adminTabIdFor(activeTab)}
        className="flex min-w-0 flex-1 flex-col"
        id={adminPanelIdFor(activeTab)}
        role="tabpanel"
      >
        {activeTab === 'overview' && <AdminOverviewAndUsage api={api} />}
        {activeTab === 'sessions' &&
          (sessionId !== undefined && sessionId.trim() !== '' ? (
            <AdminSessionInspector
              api={api}
              key={sessionId}
              sessionId={sessionId}
            />
          ) : (
            <AdminSessionsTab api={api} />
          ))}
        {activeTab === 'users' && <AdminUsersTab api={api} />}
        {activeTab === 'invites' && <AdminInvitesTab api={api} />}
      </div>
    </AdminShell>
  );
}

export default AdminPage;
