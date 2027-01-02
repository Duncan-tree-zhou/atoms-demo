import { cn } from 'cn';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router';
import type {
  AdminInviteStatus,
  AdminInviteSummary,
} from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import { PlusIcon, RetryIcon } from '@/features/console/components/Icons';
import {
  describeConsoleError,
  isAbortError,
  isForbiddenError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { useMediaQuery } from '@/shared/hooks/useMediaQuery';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from '@/UI/Base/empty';
import { Skeleton } from '@/UI/Base/skeleton';
import { formatLastUsed, formatNumber, formatTokenCount } from '../admin-utils';
import { AdminCreateInviteDialog } from './AdminCreateInviteDialog';
import { AdminInviteRequestsPanel } from './AdminInviteRequestsPanel';
import { AdminRevokeInviteDialog } from './AdminRevokeInviteDialog';

type InvitesSubView = 'invites' | 'requests';

export interface AdminInvitesTabProps {
  api?: ConsoleApi;
}

const shortDateFormatter = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  day: 'numeric',
  year: 'numeric',
  timeZone: 'UTC',
});

function formatCompactUtcDate(
  value: string | null,
  emptyLabel: string,
): string {
  if (value === null || value.trim() === '') return emptyLabel;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return shortDateFormatter.format(date);
}

function formatInviteDefaults(invite: AdminInviteSummary): string {
  const sessionWord =
    invite.default_max_retained_sessions === 1 ? 'session' : 'sessions';
  const tokenLabel =
    invite.default_max_total_tokens === null
      ? 'Unlimited'
      : `${formatTokenCount(invite.default_max_total_tokens)} tokens`;
  return `${formatNumber(invite.default_max_retained_sessions)} ${sessionWord} · ${tokenLabel}`;
}

function InviteStatusBadge({ status }: { status: AdminInviteStatus }) {
  const label =
    status === 'active'
      ? 'Active'
      : status === 'exhausted'
        ? 'Exhausted'
        : status === 'expired'
          ? 'Expired'
          : 'Revoked';
  const badgeClass =
    status === 'active'
      ? 'bg-success/10 text-success'
      : status === 'revoked'
        ? 'bg-destructive/10 text-destructive'
        : status === 'expired'
          ? 'bg-warning/15 text-warning-foreground'
          : 'bg-muted text-muted-foreground';
  const dotClass =
    status === 'active'
      ? 'bg-success'
      : status === 'revoked'
        ? 'bg-destructive'
        : status === 'expired'
          ? 'bg-warning'
          : 'bg-muted-foreground';

  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap',
        badgeClass,
      )}
      data-invite-status={status}
    >
      <span
        aria-hidden="true"
        className={cn('size-1.5 rounded-full', dotClass)}
      />
      {label}
    </span>
  );
}

export function AdminInvitesTab({ api = consoleApi }: AdminInvitesTabProps) {
  const isDesktop = useMediaQuery('(min-width: 768px)');
  const [searchParams, setSearchParams] = useSearchParams();
  const activeSubView: InvitesSubView =
    searchParams.get('view') === 'requests' ? 'requests' : 'invites';
  const [pendingRequestCount, setPendingRequestCount] = useState<number>(0);

  const [invites, setInvites] = useState<AdminInviteSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [revokeTarget, setRevokeTarget] = useState<AdminInviteSummary | null>(
    null,
  );
  const [revokingId, setRevokingId] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const revokingRef = useRef(false);
  const listAbortRef = useRef<AbortController | null>(null);
  const pendingCountAbortRef = useRef<AbortController | null>(null);
  const revokeAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      listAbortRef.current?.abort();
      listAbortRef.current = null;
      pendingCountAbortRef.current?.abort();
      pendingCountAbortRef.current = null;
      revokeAbortRef.current?.abort();
      revokeAbortRef.current = null;
    };
  }, []);

  const loadPendingRequestCount = useCallback(async () => {
    pendingCountAbortRef.current?.abort();
    const controller = new AbortController();
    pendingCountAbortRef.current = controller;
    try {
      const response = await api.listAdminInviteRequests({
        status: 'pending',
        signal: controller.signal,
      });
      if (!mountedRef.current) return;
      setPendingRequestCount(response.pending_count);
    } catch {
      // Non-blocking badge probe; Requests view surfaces errors directly.
    }
  }, [api]);

  const loadInvites = useCallback(async () => {
    listAbortRef.current?.abort();
    const controller = new AbortController();
    listAbortRef.current = controller;
    setRefreshing(true);
    setLoadError(null);
    try {
      const response = await api.listAdminInvites(controller.signal);
      if (!mountedRef.current) return;
      setInvites(response.invites);
      setLoading(false);
      setRefreshing(false);
    } catch (caught) {
      if (!mountedRef.current) return;
      if (
        isAbortError(caught) ||
        isUnauthorizedError(caught) ||
        isForbiddenError(caught)
      ) {
        return;
      }
      setLoadError(describeConsoleError(caught));
      setLoading(false);
      setRefreshing(false);
    }
  }, [api]);

  useEffect(() => {
    void loadInvites();
    void loadPendingRequestCount();
    return () => {
      listAbortRef.current?.abort();
      pendingCountAbortRef.current?.abort();
    };
  }, [loadInvites, loadPendingRequestCount]);

  const handleSelectSubView = useCallback(
    (next: InvitesSubView) => {
      setSearchParams(
        (prev) => {
          const updated = new URLSearchParams(prev);
          if (next === 'requests') {
            updated.set('view', 'requests');
          } else {
            updated.delete('view');
          }
          return updated;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const handleRevoke = async (target: AdminInviteSummary) => {
    if (revokingRef.current) return;
    revokingRef.current = true;
    setRevokingId(target.id);
    setActionError(null);
    setStatusMessage(null);
    revokeAbortRef.current?.abort();
    const controller = new AbortController();
    revokeAbortRef.current = controller;

    try {
      const updated = await api.revokeAdminInvite(target.id, controller.signal);
      if (!mountedRef.current) return;
      if (revokeAbortRef.current === controller) revokeAbortRef.current = null;
      setInvites((current) =>
        current.map((item) => (item.id === updated.id ? updated : item)),
      );
      setRevokeTarget(null);
      revokingRef.current = false;
      setRevokingId(null);
      setStatusMessage(`Revoked invite ${updated.code_prefix}….`);
    } catch (caught) {
      if (!mountedRef.current || isAbortError(caught)) return;
      if (revokeAbortRef.current === controller) revokeAbortRef.current = null;
      setRevokeTarget(null);
      revokingRef.current = false;
      setRevokingId(null);
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setActionError(describeConsoleError(caught));
    }
  };

  return (
    <section
      aria-labelledby="admin-invites-heading"
      className="flex min-w-0 flex-col gap-4"
      data-admin-invites-tab="true"
    >
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <h1
            className="text-2xl font-semibold tracking-tight"
            id="admin-invites-heading"
          >
            Invites
          </h1>
          <p className="text-sm leading-relaxed text-muted-foreground">
            Create invite codes with default session and lifetime token quotas,
            review public invite requests, and revoke unused invites at any
            time.
          </p>
        </div>
        {activeSubView === 'invites' && (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              disabled={revokingId !== null}
              onClick={() => {
                setActionError(null);
                setCreateOpen(true);
              }}
              size="sm"
              type="button"
              variant="default"
            >
              <PlusIcon className="size-3.5" />
              Create Invite
            </Button>
            <Button
              aria-busy={refreshing}
              onClick={() => {
                void loadInvites();
                void loadPendingRequestCount();
              }}
              size="sm"
              type="button"
              variant="outline"
            >
              <RetryIcon className="size-3.5" />
              Refresh
            </Button>
          </div>
        )}
      </div>

      <fieldset
        aria-label="Invites views"
        className="m-0 inline-flex w-fit max-w-full items-center rounded-lg border border-border bg-muted/60 p-0.5"
        data-admin-invites-subview-switch="true"
      >
        <button
          aria-pressed={activeSubView === 'invites'}
          className={cn(
            'inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring',
            activeSubView === 'invites'
              ? 'bg-background text-foreground shadow-xs'
              : 'text-muted-foreground hover:text-foreground',
          )}
          data-invites-subview="invites"
          onClick={() => handleSelectSubView('invites')}
          type="button"
        >
          Invites
        </button>
        <button
          aria-pressed={activeSubView === 'requests'}
          className={cn(
            'inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring',
            activeSubView === 'requests'
              ? 'bg-background text-foreground shadow-xs'
              : 'text-muted-foreground hover:text-foreground',
          )}
          data-invites-subview="requests"
          onClick={() => handleSelectSubView('requests')}
          type="button"
        >
          <span>Requests</span>
          {pendingRequestCount > 0 && (
            <span
              className="inline-flex min-w-5 items-center justify-center rounded-full bg-primary/15 px-1.5 py-0.5 text-[11px] font-semibold text-primary tabular-nums"
              data-pending-requests-badge="true"
            >
              {pendingRequestCount}
            </span>
          )}
        </button>
      </fieldset>

      {activeSubView === 'requests' ? (
        <AdminInviteRequestsPanel
          api={api}
          onInviteIssued={() => {
            void loadInvites();
          }}
          onPendingCountChange={setPendingRequestCount}
        />
      ) : (
        <>
          {statusMessage !== null && (
            <div
              aria-live="polite"
              className="rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-sm text-foreground"
              role="status"
            >
              {statusMessage}
            </div>
          )}

          {actionError !== null && (
            <Alert variant="destructive">
              <AlertTitle>Could not update invite</AlertTitle>
              <AlertDescription>{actionError}</AlertDescription>
            </Alert>
          )}

          {loadError !== null && (
            <div className="flex flex-col items-start gap-2">
              <Alert variant="destructive">
                <AlertTitle>Could not load invites</AlertTitle>
                <AlertDescription>{loadError}</AlertDescription>
              </Alert>
              <Button
                onClick={() => {
                  void loadInvites();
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
              <span className="sr-only">Loading invites…</span>
              {[0, 1].map((item) => (
                <Skeleton className="h-10 w-full" key={item} />
              ))}
            </div>
          )}

          {!loading && loadError === null && invites.length === 0 && (
            <Empty className="border bg-card p-6">
              <EmptyHeader className="gap-2">
                <EmptyTitle className="text-base">
                  No invite codes yet
                </EmptyTitle>
                <EmptyDescription>
                  Create an invite code to share a registration link with a new
                  user.
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          )}

          {!loading && invites.length > 0 && isDesktop && (
            <div
              className="relative max-w-full min-w-0 overflow-x-auto overscroll-x-contain rounded-lg border border-border"
              data-admin-invites-scroll="true"
            >
              <table
                className="w-full border-collapse text-left text-sm"
                data-admin-invites-table="true"
              >
                <caption className="sr-only">Admin invite codes</caption>
                <thead className="bg-muted">
                  <tr className="border-b border-border">
                    <th
                      className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                      scope="col"
                    >
                      Code
                    </th>
                    <th
                      className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                      scope="col"
                    >
                      Note
                    </th>
                    <th
                      className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                      scope="col"
                    >
                      Status
                    </th>
                    <th
                      className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                      scope="col"
                    >
                      Uses
                    </th>
                    <th
                      className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                      scope="col"
                    >
                      Defaults
                    </th>
                    <th
                      className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                      scope="col"
                    >
                      Expires
                    </th>
                    <th
                      className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                      scope="col"
                    >
                      Created
                    </th>
                    <th
                      className="px-2.5 py-2 text-right font-medium whitespace-nowrap text-muted-foreground"
                      scope="col"
                    >
                      Actions
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {invites.map((invite) => {
                    const canRevoke =
                      invite.status === 'active' && revokingId === null;
                    return (
                      <tr
                        className="border-b border-border last:border-b-0 hover:bg-muted/30"
                        data-admin-invite-row={invite.code_prefix}
                        key={invite.id}
                      >
                        <th
                          className="px-2.5 py-2 text-left align-middle font-mono text-xs font-medium whitespace-nowrap text-foreground"
                          scope="row"
                        >
                          {`${invite.code_prefix}…`}
                        </th>
                        <td className="max-w-40 px-2.5 py-2 align-middle">
                          <span
                            className="block truncate text-sm text-foreground"
                            title={invite.note || undefined}
                          >
                            {invite.note || '—'}
                          </span>
                        </td>
                        <td className="px-2.5 py-2 align-middle whitespace-nowrap">
                          <InviteStatusBadge status={invite.status} />
                        </td>
                        <td className="px-2.5 py-2 align-middle whitespace-nowrap tabular-nums">
                          {`${formatNumber(invite.used_count)} / ${formatNumber(invite.max_uses)}`}
                        </td>
                        <td className="px-2.5 py-2 align-middle text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                          {formatInviteDefaults(invite)}
                        </td>
                        <td
                          className="px-2.5 py-2 align-middle text-xs whitespace-nowrap text-muted-foreground"
                          title={
                            invite.expires_at !== null
                              ? formatLastUsed(invite.expires_at)
                              : 'Never expires'
                          }
                        >
                          {formatCompactUtcDate(invite.expires_at, 'Never')}
                        </td>
                        <td
                          className="px-2.5 py-2 align-middle text-xs whitespace-nowrap text-muted-foreground"
                          title={formatLastUsed(invite.created_at)}
                        >
                          <div className="flex flex-col leading-tight">
                            <span>
                              {formatCompactUtcDate(invite.created_at, '—')}
                            </span>
                            {invite.created_by_username !== null && (
                              <span className="max-w-28 truncate text-[11px] text-muted-foreground/80">
                                {`by ${invite.created_by_username}`}
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="px-2.5 py-2 text-right align-middle whitespace-nowrap">
                          <Button
                            aria-label={`Revoke invite ${invite.code_prefix}`}
                            disabled={!canRevoke}
                            onClick={() => {
                              setActionError(null);
                              setRevokeTarget(invite);
                            }}
                            size="sm"
                            type="button"
                            variant="outline"
                          >
                            Revoke
                          </Button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {!loading && invites.length > 0 && !isDesktop && (
            <ul
              aria-label="Admin invite codes"
              className="flex min-w-0 flex-col gap-3"
              data-admin-invites-cards="true"
            >
              {invites.map((invite) => {
                const canRevoke =
                  invite.status === 'active' && revokingId === null;
                return (
                  <li
                    className="min-w-0 rounded-lg border border-border bg-card p-3.5 shadow-xs"
                    data-admin-invite-card={invite.code_prefix}
                    key={invite.id}
                  >
                    <article
                      aria-label={`Invite ${invite.code_prefix}`}
                      className="flex min-w-0 flex-col gap-3"
                    >
                      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
                        <span className="truncate font-mono text-sm font-semibold text-foreground">
                          {`${invite.code_prefix}…`}
                        </span>
                        <InviteStatusBadge status={invite.status} />
                      </div>

                      {invite.note !== '' && (
                        <p className="text-sm wrap-break-word text-foreground">
                          {invite.note}
                        </p>
                      )}

                      <dl className="grid min-w-0 grid-cols-2 gap-x-3 gap-y-2 border-t border-border pt-2.5 text-xs">
                        <div className="min-w-0">
                          <dt className="text-muted-foreground">Uses</dt>
                          <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                            {`${formatNumber(invite.used_count)} / ${formatNumber(invite.max_uses)}`}
                          </dd>
                        </div>
                        <div className="min-w-0">
                          <dt className="text-muted-foreground">Expires</dt>
                          <dd className="mt-0.5 wrap-break-word text-foreground">
                            {invite.expires_at === null
                              ? 'Never'
                              : formatLastUsed(invite.expires_at)}
                          </dd>
                        </div>
                        <div className="col-span-2 min-w-0">
                          <dt className="text-muted-foreground">Defaults</dt>
                          <dd className="mt-0.5 font-medium wrap-break-word text-foreground tabular-nums">
                            {formatInviteDefaults(invite)}
                          </dd>
                        </div>
                        <div className="col-span-2 min-w-0">
                          <dt className="text-muted-foreground">Created</dt>
                          <dd className="mt-0.5 wrap-break-word text-foreground">
                            {invite.created_by_username !== null
                              ? `${formatLastUsed(invite.created_at)} · by ${invite.created_by_username}`
                              : formatLastUsed(invite.created_at)}
                          </dd>
                        </div>
                      </dl>

                      <div className="flex min-w-0 items-center justify-end border-t border-border pt-2.5">
                        <Button
                          aria-label={`Revoke invite ${invite.code_prefix}`}
                          className="w-full"
                          disabled={!canRevoke}
                          onClick={() => {
                            setActionError(null);
                            setRevokeTarget(invite);
                          }}
                          size="sm"
                          type="button"
                          variant="outline"
                        >
                          Revoke
                        </Button>
                      </div>
                    </article>
                  </li>
                );
              })}
            </ul>
          )}

          <AdminCreateInviteDialog
            api={api}
            onClose={() => setCreateOpen(false)}
            onCreated={(created) => {
              setInvites((current) => [
                created,
                ...current.filter((item) => item.id !== created.id),
              ]);
              setStatusMessage(`Created invite ${created.code_prefix}….`);
            }}
            open={createOpen}
          />

          <AdminRevokeInviteDialog
            invite={revokeTarget}
            onCancel={() => setRevokeTarget(null)}
            onConfirm={() => {
              if (revokeTarget) void handleRevoke(revokeTarget);
            }}
            pending={revokeTarget !== null && revokingId === revokeTarget.id}
          />
        </>
      )}
    </section>
  );
}
