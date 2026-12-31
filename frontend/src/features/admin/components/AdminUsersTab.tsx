import { cn } from 'cn';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useAuth } from '@/features/auth/AuthProvider';
import type { AdminUserSummary } from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import { RetryIcon } from '@/features/console/components/Icons';
import {
  describeConsoleError,
  isAbortError,
  isForbiddenError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import { Skeleton } from '@/UI/Base/skeleton';
import { formatLastUsed, formatNumber } from '../admin-utils';
import { AdminDisableUserDialog } from './AdminDisableUserDialog';
import { TokenCountValue } from './TokenCountValue';

export interface AdminUsersTabProps {
  api?: ConsoleApi;
}

const MIN_QUOTA = 1;
const MAX_QUOTA = 100;

interface PartialOfflineFailure {
  userId: string;
  username: string;
  failedSessionIds: string[];
}

export function AdminUsersTab({ api = consoleApi }: AdminUsersTabProps) {
  const auth = useAuth();
  const currentUserId = auth.user?.id ?? null;

  const [users, setUsers] = useState<AdminUserSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [partialFailure, setPartialFailure] =
    useState<PartialOfflineFailure | null>(null);

  const [disableTarget, setDisableTarget] = useState<AdminUserSummary | null>(
    null,
  );
  const [mutatingUserId, setMutatingUserId] = useState<string | null>(null);
  const [editingQuotaUserId, setEditingQuotaUserId] = useState<string | null>(
    null,
  );
  const [quotaDraft, setQuotaDraft] = useState('');
  const [quotaValidationError, setQuotaValidationError] = useState<
    string | null
  >(null);

  const mountedRef = useRef(true);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadUsers = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setRefreshing(true);
    setLoadError(null);
    try {
      const response = await api.listAdminUsers(controller.signal);
      if (!mountedRef.current) return;
      setUsers(response.users);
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
    void loadUsers();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadUsers]);

  const activeAdminCount = users.filter(
    (user) => user.role === 'admin' && user.is_active,
  ).length;

  const applyUpdatedUser = (updated: AdminUserSummary) => {
    setUsers((current) =>
      current.map((item) => (item.id === updated.id ? updated : item)),
    );
  };

  const handleDisableUser = async (target: AdminUserSummary) => {
    setMutatingUserId(target.id);
    setActionError(null);
    setStatusMessage(null);
    setPartialFailure(null);
    try {
      const result = await api.updateAdminUser(target.id, { is_active: false });
      if (!mountedRef.current) return;
      applyUpdatedUser(result.user);
      setDisableTarget(null);
      setMutatingUserId(null);
      const { sites_taken_offline, failed_session_ids } =
        result.offline_enforcement;
      if (failed_session_ids.length > 0) {
        setPartialFailure({
          userId: result.user.id,
          username: result.user.username,
          failedSessionIds: failed_session_ids,
        });
      }
      const siteWord = sites_taken_offline === 1 ? 'site' : 'sites';
      setStatusMessage(
        `Disabled ${result.user.username}. ${formatNumber(sites_taken_offline)} published ${siteWord} taken offline.`,
      );
    } catch (caught) {
      if (!mountedRef.current) return;
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setDisableTarget(null);
      setMutatingUserId(null);
      setActionError(describeConsoleError(caught));
    }
  };

  const handleEnableUser = async (target: AdminUserSummary) => {
    setMutatingUserId(target.id);
    setActionError(null);
    setStatusMessage(null);
    setPartialFailure(null);
    try {
      const result = await api.updateAdminUser(target.id, { is_active: true });
      if (!mountedRef.current) return;
      applyUpdatedUser(result.user);
      setMutatingUserId(null);
      setStatusMessage(
        `Re-enabled ${result.user.username}. Previously published sites remain offline until manually republished.`,
      );
    } catch (caught) {
      if (!mountedRef.current) return;
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setMutatingUserId(null);
      setActionError(describeConsoleError(caught));
    }
  };

  const beginEditQuota = (user: AdminUserSummary) => {
    setEditingQuotaUserId(user.id);
    setQuotaDraft(String(user.max_retained_sessions));
    setQuotaValidationError(null);
    setActionError(null);
  };

  const cancelEditQuota = () => {
    setEditingQuotaUserId(null);
    setQuotaDraft('');
    setQuotaValidationError(null);
  };

  const saveQuota = async (user: AdminUserSummary) => {
    const trimmed = quotaDraft.trim();
    if (!/^\d+$/.test(trimmed)) {
      setQuotaValidationError(
        `Enter a whole number between ${MIN_QUOTA} and ${MAX_QUOTA}.`,
      );
      return;
    }
    const parsed = Number.parseInt(trimmed, 10);
    if (parsed < MIN_QUOTA || parsed > MAX_QUOTA) {
      setQuotaValidationError(
        `Quota must be between ${MIN_QUOTA} and ${MAX_QUOTA}.`,
      );
      return;
    }
    setMutatingUserId(user.id);
    setQuotaValidationError(null);
    setActionError(null);
    setStatusMessage(null);
    try {
      const result = await api.updateAdminUser(user.id, {
        max_retained_sessions: parsed,
      });
      if (!mountedRef.current) return;
      applyUpdatedUser(result.user);
      setEditingQuotaUserId(null);
      setQuotaDraft('');
      setMutatingUserId(null);
      setStatusMessage(
        `Updated session quota for ${result.user.username} to ${formatNumber(result.user.max_retained_sessions)}.`,
      );
    } catch (caught) {
      if (!mountedRef.current) return;
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setMutatingUserId(null);
      setActionError(describeConsoleError(caught));
    }
  };

  return (
    <section
      aria-labelledby="admin-users-heading"
      className="flex min-w-0 flex-col gap-4"
      data-admin-users-tab="true"
    >
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <h1
            className="text-2xl font-semibold tracking-tight"
            id="admin-users-heading"
          >
            Users
          </h1>
          <p className="text-sm leading-relaxed text-muted-foreground">
            Manage account status and per-user retained-session quotas.
          </p>
        </div>
        <Button
          aria-busy={refreshing}
          onClick={() => {
            void loadUsers();
          }}
          size="sm"
          type="button"
          variant="outline"
        >
          <RetryIcon className="size-3.5" />
          Refresh
        </Button>
      </div>

      {statusMessage !== null && (
        <div
          aria-live="polite"
          className="rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-sm text-foreground"
          role="status"
        >
          {statusMessage}
        </div>
      )}

      {partialFailure !== null && (
        <Alert variant="destructive">
          <AlertTitle>Offline enforcement partially failed</AlertTitle>
          <AlertDescription className="flex flex-wrap items-center justify-between gap-2">
            <span>
              {`${partialFailure.failedSessionIds.length} published session(s) for ${partialFailure.username} could not be taken offline cleanly. Retry to complete teardown.`}
            </span>
            <Button
              disabled={mutatingUserId !== null}
              onClick={() => {
                const target = users.find(
                  (u) => u.id === partialFailure.userId,
                );
                if (target) void handleDisableUser(target);
              }}
              size="sm"
              type="button"
              variant="outline"
            >
              <RetryIcon className="size-3.5" />
              Retry offline cleanup
            </Button>
          </AlertDescription>
        </Alert>
      )}

      {actionError !== null && (
        <Alert variant="destructive">
          <AlertTitle>Could not update account</AlertTitle>
          <AlertDescription>{actionError}</AlertDescription>
        </Alert>
      )}

      {loadError !== null && (
        <div className="flex flex-col items-start gap-2">
          <Alert variant="destructive">
            <AlertTitle>Could not load users</AlertTitle>
            <AlertDescription>{loadError}</AlertDescription>
          </Alert>
          <Button
            onClick={() => {
              void loadUsers();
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
          <span className="sr-only">Loading users…</span>
          {[0, 1].map((item) => (
            <Skeleton className="h-10 w-full" key={item} />
          ))}
        </div>
      )}

      {!loading && users.length > 0 && (
        <div
          className="relative max-w-full min-w-0 overflow-x-auto overscroll-x-contain rounded-lg border border-border"
          data-admin-users-scroll="true"
        >
          <table
            className="w-max min-w-full border-collapse text-left text-sm"
            data-admin-users-table="true"
          >
            <caption className="sr-only">Platform user accounts</caption>
            <thead className="bg-muted">
              <tr className="border-b border-border">
                <th
                  className="px-3 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Username
                </th>
                <th
                  className="px-3 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Role
                </th>
                <th
                  className="px-3 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Status
                </th>
                <th
                  className="px-3 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Sessions / Quota
                </th>
                <th
                  className="px-3 py-2 text-right font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Total tokens
                </th>
                <th
                  className="px-3 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Last login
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
              {users.map((user) => {
                const isSelf =
                  currentUserId !== null && user.id === currentUserId;
                const isLastActiveAdmin =
                  user.role === 'admin' &&
                  user.is_active &&
                  activeAdminCount <= 1;
                const disableBlockedReason = isSelf
                  ? 'You cannot disable your own account.'
                  : isLastActiveAdmin
                    ? 'Cannot disable the last active admin account.'
                    : null;
                const isEditingQuota = editingQuotaUserId === user.id;
                const isMutating = mutatingUserId === user.id;
                const reasonId = `disable-reason-${user.id}`;

                return (
                  <tr
                    className="border-b border-border last:border-b-0 hover:bg-muted/30"
                    data-admin-user-row={user.username}
                    key={user.id}
                  >
                    <th
                      className="px-3 py-2 text-left align-middle font-medium whitespace-nowrap text-foreground"
                      scope="row"
                    >
                      <div className="flex items-center gap-1.5">
                        <span>{user.username}</span>
                        {isSelf && (
                          <span className="rounded-full border border-border bg-muted px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground">
                            You
                          </span>
                        )}
                      </div>
                    </th>
                    <td className="px-3 py-2 whitespace-nowrap">
                      <span
                        className={cn(
                          'inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium capitalize',
                          user.role === 'admin'
                            ? 'bg-primary/15 text-primary'
                            : 'bg-muted text-muted-foreground',
                        )}
                      >
                        {user.role}
                      </span>
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap">
                      <span
                        className={cn(
                          'inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium',
                          user.is_active
                            ? 'bg-success/10 text-success'
                            : 'bg-destructive/10 text-destructive',
                        )}
                        data-user-active={String(user.is_active)}
                      >
                        <span
                          aria-hidden="true"
                          className={cn(
                            'size-1.5 rounded-full',
                            user.is_active ? 'bg-success' : 'bg-destructive',
                          )}
                        />
                        {user.is_active ? 'Active' : 'Disabled'}
                      </span>
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap">
                      {isEditingQuota ? (
                        <div className="flex flex-col gap-1">
                          <div className="flex items-center gap-1.5">
                            <span className="text-xs text-muted-foreground tabular-nums">
                              {`${formatNumber(user.session_count)} /`}
                            </span>
                            <input
                              aria-label={`Max retained sessions for ${user.username}`}
                              className="h-8 w-20 rounded-md border border-input bg-background px-2 text-sm tabular-nums outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
                              disabled={isMutating}
                              max={MAX_QUOTA}
                              min={MIN_QUOTA}
                              onChange={(event) => {
                                setQuotaDraft(event.target.value);
                                setQuotaValidationError(null);
                              }}
                              type="number"
                              value={quotaDraft}
                            />
                            <Button
                              disabled={isMutating}
                              onClick={() => {
                                void saveQuota(user);
                              }}
                              size="sm"
                              type="button"
                              variant="default"
                            >
                              Save
                            </Button>
                            <Button
                              disabled={isMutating}
                              onClick={cancelEditQuota}
                              size="sm"
                              type="button"
                              variant="ghost"
                            >
                              Cancel
                            </Button>
                          </div>
                          {quotaValidationError !== null && (
                            <p
                              className="text-xs text-destructive"
                              role="alert"
                            >
                              {quotaValidationError}
                            </p>
                          )}
                        </div>
                      ) : (
                        <div className="flex items-center gap-2 tabular-nums">
                          <span>
                            {`${formatNumber(user.session_count)} / ${formatNumber(user.max_retained_sessions)}`}
                          </span>
                          <Button
                            aria-label={`Edit session quota for ${user.username}`}
                            disabled={mutatingUserId !== null}
                            onClick={() => beginEditQuota(user)}
                            size="sm"
                            type="button"
                            variant="ghost"
                          >
                            Edit quota
                          </Button>
                        </div>
                      )}
                    </td>
                    <td className="px-3 py-2 text-right whitespace-nowrap tabular-nums">
                      <TokenCountValue value={user.total_tokens} />
                    </td>
                    <td className="px-3 py-2 text-xs whitespace-nowrap text-muted-foreground">
                      {formatLastUsed(user.last_login_at)}
                    </td>
                    <td className="px-3 py-2 text-right whitespace-nowrap">
                      <div className="inline-flex flex-col items-end gap-0.5">
                        {user.is_active ? (
                          <>
                            <Button
                              aria-describedby={
                                disableBlockedReason ? reasonId : undefined
                              }
                              aria-label={`Disable ${user.username}`}
                              disabled={
                                disableBlockedReason !== null ||
                                mutatingUserId !== null
                              }
                              onClick={() => {
                                setActionError(null);
                                setDisableTarget(user);
                              }}
                              size="sm"
                              title={disableBlockedReason ?? undefined}
                              type="button"
                              variant="outline"
                            >
                              Disable
                            </Button>
                            {disableBlockedReason !== null && (
                              <span
                                className="text-[11px] text-muted-foreground"
                                id={reasonId}
                              >
                                {isSelf
                                  ? 'Cannot disable self'
                                  : 'Last active admin'}
                              </span>
                            )}
                          </>
                        ) : (
                          <Button
                            aria-busy={isMutating}
                            aria-label={`Enable ${user.username}`}
                            disabled={mutatingUserId !== null}
                            onClick={() => {
                              void handleEnableUser(user);
                            }}
                            size="sm"
                            type="button"
                            variant="outline"
                          >
                            {isMutating ? 'Enabling…' : 'Enable'}
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <AdminDisableUserDialog
        onCancel={() => setDisableTarget(null)}
        onConfirm={() => {
          if (disableTarget) void handleDisableUser(disableTarget);
        }}
        pending={disableTarget !== null && mutatingUserId === disableTarget.id}
        user={disableTarget}
      />
    </section>
  );
}
