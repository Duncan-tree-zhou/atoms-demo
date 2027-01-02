import { cn } from 'cn';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useAuth } from '@/features/auth/AuthProvider';
import type { AdminUserSummary } from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import { PlusIcon, RetryIcon } from '@/features/console/components/Icons';
import {
  ConsoleApiError,
  describeConsoleError,
  isAbortError,
  isForbiddenError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { useMediaQuery } from '@/shared/hooks/useMediaQuery';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import { Skeleton } from '@/UI/Base/skeleton';
import { formatLastUsed, formatNumber, formatTokenCount } from '../admin-utils';
import { AdminCreateUserDialog } from './AdminCreateUserDialog';
import { AdminDeleteUserDialog } from './AdminDeleteUserDialog';
import { AdminDisableUserDialog } from './AdminDisableUserDialog';
import { AdminEditUserDialog } from './AdminEditUserDialog';
import { AdminResetPasswordDialog } from './AdminResetPasswordDialog';
import { AdminRevokeSessionsDialog } from './AdminRevokeSessionsDialog';
import {
  type AdminUserActionItem,
  AdminUserActionsMenu,
} from './AdminUserActionsMenu';
import { TokenCountValue } from './TokenCountValue';

export interface AdminUsersTabProps {
  api?: ConsoleApi;
}

interface PartialOfflineFailure {
  userId: string;
  username: string;
  failedSessionIds: string[];
}

function sortAdminUsers(list: AdminUserSummary[]): AdminUserSummary[] {
  return [...list].sort((a, b) => {
    if (a.role !== b.role) return a.role === 'admin' ? -1 : 1;
    const nameCmp = a.username.localeCompare(b.username);
    return nameCmp !== 0 ? nameCmp : a.id.localeCompare(b.id);
  });
}

function UserRoleBadge({ role }: { role: AdminUserSummary['role'] }) {
  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium capitalize',
        role === 'admin'
          ? 'bg-primary/15 text-primary'
          : 'bg-muted text-muted-foreground',
      )}
    >
      {role}
    </span>
  );
}

function UserStatusBadge({ isActive }: { isActive: boolean }) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium',
        isActive
          ? 'bg-success/10 text-success'
          : 'bg-destructive/10 text-destructive',
      )}
      data-user-active={String(isActive)}
    >
      <span
        aria-hidden="true"
        className={cn(
          'size-1.5 rounded-full',
          isActive ? 'bg-success' : 'bg-destructive',
        )}
      />
      {isActive ? 'Active' : 'Disabled'}
    </span>
  );
}

export function AdminUsersTab({ api = consoleApi }: AdminUsersTabProps) {
  const auth = useAuth();
  const currentUserId = auth.user?.id ?? null;
  const isDesktop = useMediaQuery('(min-width: 768px)');

  const [users, setUsers] = useState<AdminUserSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [partialFailure, setPartialFailure] =
    useState<PartialOfflineFailure | null>(null);

  const [openMenuUserId, setOpenMenuUserId] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [editTarget, setEditTarget] = useState<AdminUserSummary | null>(null);
  const [resetPasswordTarget, setResetPasswordTarget] =
    useState<AdminUserSummary | null>(null);
  const [revokeTarget, setRevokeTarget] = useState<AdminUserSummary | null>(
    null,
  );
  const [disableTarget, setDisableTarget] = useState<AdminUserSummary | null>(
    null,
  );
  const [deleteTarget, setDeleteTarget] = useState<AdminUserSummary | null>(
    null,
  );

  const [mutatingUserId, setMutatingUserId] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const mutatingRef = useRef(false);
  const listAbortRef = useRef<AbortController | null>(null);
  const mutationAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      listAbortRef.current?.abort();
      listAbortRef.current = null;
      mutationAbortRef.current?.abort();
      mutationAbortRef.current = null;
    };
  }, []);

  const prevIsDesktopRef = useRef(isDesktop);

  // Close any open dropdown when switching between desktop table and mobile cards.
  useEffect(() => {
    if (prevIsDesktopRef.current !== isDesktop) {
      prevIsDesktopRef.current = isDesktop;
      setOpenMenuUserId(null);
    }
  }, [isDesktop]);

  const loadUsers = useCallback(async () => {
    listAbortRef.current?.abort();
    const controller = new AbortController();
    listAbortRef.current = controller;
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
      listAbortRef.current?.abort();
    };
  }, [loadUsers]);

  const activeAdminCount = users.filter(
    (user) => user.role === 'admin' && user.is_active,
  ).length;

  const applyUpdatedUser = useCallback((updated: AdminUserSummary) => {
    setUsers((current) =>
      sortAdminUsers(
        current.map((item) => (item.id === updated.id ? updated : item)),
      ),
    );
  }, []);

  const beginMutation = (userId: string): AbortController | null => {
    if (mutatingRef.current) return null;
    mutatingRef.current = true;
    setOpenMenuUserId(null);
    setMutatingUserId(userId);
    mutationAbortRef.current?.abort();
    const controller = new AbortController();
    mutationAbortRef.current = controller;
    return controller;
  };

  const endMutation = (controller: AbortController) => {
    if (mutationAbortRef.current === controller) {
      mutationAbortRef.current = null;
    }
    mutatingRef.current = false;
    setMutatingUserId(null);
  };

  const handleDisableUser = async (target: AdminUserSummary) => {
    const controller = beginMutation(target.id);
    if (!controller) return;
    setActionError(null);
    setStatusMessage(null);
    setPartialFailure(null);
    try {
      const result = await api.updateAdminUser(
        target.id,
        { is_active: false },
        controller.signal,
      );
      if (!mountedRef.current) return;
      applyUpdatedUser(result.user);
      setDisableTarget(null);
      endMutation(controller);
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
      if (!mountedRef.current || isAbortError(caught)) return;
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setDisableTarget(null);
      endMutation(controller);
      setActionError(describeConsoleError(caught));
    }
  };

  const handleEnableUser = async (target: AdminUserSummary) => {
    const controller = beginMutation(target.id);
    if (!controller) return;
    setActionError(null);
    setStatusMessage(null);
    setPartialFailure(null);
    try {
      const result = await api.updateAdminUser(
        target.id,
        { is_active: true },
        controller.signal,
      );
      if (!mountedRef.current) return;
      applyUpdatedUser(result.user);
      endMutation(controller);
      setStatusMessage(
        `Re-enabled ${result.user.username}. Previously published sites remain offline until manually republished.`,
      );
    } catch (caught) {
      if (!mountedRef.current || isAbortError(caught)) return;
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      endMutation(controller);
      setActionError(describeConsoleError(caught));
    }
  };

  const handleRevokeSessions = async (target: AdminUserSummary) => {
    const controller = beginMutation(target.id);
    if (!controller) return;
    setActionError(null);
    setStatusMessage(null);
    try {
      const updated = await api.revokeAdminUserSessions(
        target.id,
        controller.signal,
      );
      if (!mountedRef.current) return;
      applyUpdatedUser(updated);
      setRevokeTarget(null);
      endMutation(controller);
      setStatusMessage(
        `Signed out all active sessions for ${updated.username}.`,
      );
    } catch (caught) {
      if (!mountedRef.current || isAbortError(caught)) return;
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setRevokeTarget(null);
      endMutation(controller);
      setActionError(describeConsoleError(caught));
    }
  };

  const handleDeleteUser = async (target: AdminUserSummary) => {
    const controller = beginMutation(target.id);
    if (!controller) return;
    setActionError(null);
    setStatusMessage(null);
    try {
      await api.deleteAdminUser(target.id, controller.signal);
      if (!mountedRef.current) return;
      setUsers((current) => current.filter((item) => item.id !== target.id));
      setDeleteTarget(null);
      endMutation(controller);
      setStatusMessage(`Deleted user ${target.username}.`);
    } catch (caught) {
      if (!mountedRef.current || isAbortError(caught)) return;
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setDeleteTarget(null);
      endMutation(controller);
      setActionError(describeConsoleError(caught));
      if (
        caught instanceof ConsoleApiError &&
        caught.code === 'user_has_sessions'
      ) {
        void loadUsers();
      }
    }
  };

  const buildActionItems = (user: AdminUserSummary): AdminUserActionItem[] => {
    const isSelf = currentUserId !== null && user.id === currentUserId;
    const isLastActiveAdmin =
      user.role === 'admin' && user.is_active && activeAdminCount <= 1;
    const isMutating = mutatingUserId === user.id;

    const resetBlockedReason = isSelf
      ? 'Use Change password for your own account'
      : null;
    const revokeBlockedReason = isSelf
      ? 'Use Sign out in the header for your own session'
      : null;
    const disableBlockedReason = isSelf
      ? 'Cannot disable your own account'
      : isLastActiveAdmin
        ? 'Cannot disable the last active admin'
        : null;
    const deleteBlockedReason = isSelf
      ? 'Cannot delete your own account'
      : isLastActiveAdmin
        ? 'Cannot delete the last active admin'
        : user.session_count > 0
          ? user.session_count === 1
            ? "Delete user's 1 session first"
            : `Delete user's ${formatNumber(user.session_count)} sessions first`
          : null;

    return [
      {
        id: 'reset-password',
        label: 'Reset password',
        ariaLabel: `Reset password for ${user.username}`,
        disabled: resetBlockedReason !== null || mutatingUserId !== null,
        disabledReason: resetBlockedReason,
        onSelect: () => {
          setActionError(null);
          setResetPasswordTarget(user);
        },
      },
      {
        id: 'sign-out',
        label: 'Sign out',
        ariaLabel: `Sign out ${user.username}`,
        disabled: revokeBlockedReason !== null || mutatingUserId !== null,
        disabledReason: revokeBlockedReason,
        onSelect: () => {
          setActionError(null);
          setRevokeTarget(user);
        },
      },
      user.is_active
        ? {
            id: 'disable',
            label: 'Disable',
            ariaLabel: `Disable ${user.username}`,
            disabled: disableBlockedReason !== null || mutatingUserId !== null,
            disabledReason: disableBlockedReason,
            onSelect: () => {
              setActionError(null);
              setDisableTarget(user);
            },
          }
        : {
            id: 'enable',
            label: isMutating ? 'Enabling…' : 'Enable',
            ariaLabel: `Enable ${user.username}`,
            disabled: mutatingUserId !== null,
            onSelect: () => {
              void handleEnableUser(user);
            },
          },
      {
        id: 'delete',
        label: 'Delete',
        ariaLabel: `Delete ${user.username}`,
        disabled: deleteBlockedReason !== null || mutatingUserId !== null,
        disabledReason: deleteBlockedReason,
        destructive: true,
        dividerBefore: true,
        onSelect: () => {
          setActionError(null);
          setDeleteTarget(user);
        },
      },
    ];
  };

  const editTargetIsSelf =
    editTarget !== null &&
    currentUserId !== null &&
    editTarget.id === currentUserId;
  const editTargetIsLastActiveAdmin =
    editTarget !== null &&
    editTarget.role === 'admin' &&
    editTarget.is_active &&
    activeAdminCount <= 1;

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
            Create accounts, manage roles, reset passwords, revoke sessions, and
            adjust per-user session and lifetime token quotas.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            disabled={mutatingUserId !== null}
            onClick={() => {
              setActionError(null);
              setOpenMenuUserId(null);
              setCreateOpen(true);
            }}
            size="sm"
            type="button"
            variant="default"
          >
            <PlusIcon className="size-3.5" />
            New User
          </Button>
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

      {!loading && users.length > 0 && isDesktop && (
        <div
          className="relative max-w-full min-w-0 overflow-x-auto overscroll-x-contain rounded-lg border border-border"
          data-admin-users-scroll="true"
        >
          <table
            className="w-full border-collapse text-left text-sm"
            data-admin-users-table="true"
          >
            <caption className="sr-only">Platform user accounts</caption>
            <thead className="bg-muted">
              <tr className="border-b border-border">
                <th
                  className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Username
                </th>
                <th
                  className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Role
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
                  Sessions / Quota
                </th>
                <th
                  className="px-2.5 py-2 text-right font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Tokens / Cap
                </th>
                <th
                  className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Last login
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
              {users.map((user) => {
                const isSelf =
                  currentUserId !== null && user.id === currentUserId;
                const actionItems = buildActionItems(user);

                return (
                  <tr
                    className="border-b border-border last:border-b-0 hover:bg-muted/30"
                    data-admin-user-row={user.username}
                    key={user.id}
                  >
                    <th
                      className="px-2.5 py-2 text-left align-middle font-medium whitespace-nowrap text-foreground"
                      scope="row"
                    >
                      <div className="flex max-w-48 flex-col gap-0.5">
                        <div className="flex items-center gap-1.5">
                          <span className="truncate" title={user.username}>
                            {user.username}
                          </span>
                          {isSelf && (
                            <span className="shrink-0 rounded-full border border-border bg-muted px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground">
                              You
                            </span>
                          )}
                        </div>
                        {user.invited_by_code_prefix !== null && (
                          <span
                            className="truncate font-mono text-[11px] font-normal text-muted-foreground"
                            data-user-invite-prefix={
                              user.invited_by_code_prefix
                            }
                            title={`Registered with invite ${user.invited_by_code_prefix}`}
                          >
                            {`Invite ${user.invited_by_code_prefix}`}
                          </span>
                        )}
                      </div>
                    </th>
                    <td className="px-2.5 py-2 whitespace-nowrap">
                      <UserRoleBadge role={user.role} />
                    </td>
                    <td className="px-2.5 py-2 whitespace-nowrap">
                      <UserStatusBadge isActive={user.is_active} />
                    </td>
                    <td className="px-2.5 py-2 whitespace-nowrap tabular-nums">
                      {`${formatNumber(user.session_count)} / ${formatNumber(user.max_retained_sessions)}`}
                    </td>
                    <td className="px-2.5 py-2 text-right whitespace-nowrap tabular-nums">
                      <span
                        className="inline-flex items-center justify-end gap-1"
                        data-user-token-budget="true"
                      >
                        <TokenCountValue value={user.lifetime_tokens_used} />
                        <span
                          aria-hidden="true"
                          className="text-muted-foreground"
                        >
                          /
                        </span>
                        {user.max_total_tokens === null ? (
                          <span className="text-xs text-muted-foreground">
                            Unlimited
                          </span>
                        ) : (
                          <TokenCountValue value={user.max_total_tokens} />
                        )}
                      </span>
                    </td>
                    <td className="px-2.5 py-2 text-xs whitespace-nowrap text-muted-foreground">
                      {formatLastUsed(user.last_login_at)}
                    </td>
                    <td className="px-2.5 py-2 text-right whitespace-nowrap">
                      <div className="inline-flex items-center justify-end gap-1.5">
                        <Button
                          aria-label={`Edit ${user.username}`}
                          disabled={mutatingUserId !== null}
                          onClick={() => {
                            setActionError(null);
                            setOpenMenuUserId(null);
                            setEditTarget(user);
                          }}
                          size="sm"
                          type="button"
                          variant="outline"
                        >
                          Edit
                        </Button>
                        <AdminUserActionsMenu
                          disabled={mutatingUserId !== null}
                          items={actionItems}
                          onOpenChange={(nextOpen) =>
                            setOpenMenuUserId(nextOpen ? user.id : null)
                          }
                          open={openMenuUserId === user.id}
                          username={user.username}
                        />
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {!loading && users.length > 0 && !isDesktop && (
        <ul
          aria-label="Platform user accounts"
          className="flex min-w-0 flex-col gap-3"
          data-admin-users-cards="true"
        >
          {users.map((user) => {
            const isSelf = currentUserId !== null && user.id === currentUserId;
            const actionItems = buildActionItems(user);

            return (
              <li
                className="min-w-0 rounded-lg border border-border bg-card p-3.5 shadow-xs"
                data-admin-user-card={user.username}
                key={user.id}
              >
                <article
                  aria-label={`User ${user.username}`}
                  className="flex min-w-0 flex-col gap-3"
                >
                  <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
                    <div className="flex min-w-0 flex-col gap-0.5">
                      <div className="flex min-w-0 items-center gap-1.5">
                        <span
                          className="truncate text-sm font-semibold text-foreground"
                          title={user.username}
                        >
                          {user.username}
                        </span>
                        {isSelf && (
                          <span className="shrink-0 rounded-full border border-border bg-muted px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground">
                            You
                          </span>
                        )}
                      </div>
                      {user.invited_by_code_prefix !== null && (
                        <span
                          className="truncate font-mono text-[11px] text-muted-foreground"
                          data-user-invite-prefix={user.invited_by_code_prefix}
                        >
                          {`Invite ${user.invited_by_code_prefix}`}
                        </span>
                      )}
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                      <UserRoleBadge role={user.role} />
                      <UserStatusBadge isActive={user.is_active} />
                    </div>
                  </div>

                  <dl className="grid min-w-0 grid-cols-2 gap-x-3 gap-y-2 border-t border-border pt-2.5 text-xs">
                    <div className="min-w-0">
                      <dt className="text-muted-foreground">
                        Sessions / Quota
                      </dt>
                      <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                        {`${formatNumber(user.session_count)} / ${formatNumber(user.max_retained_sessions)}`}
                      </dd>
                    </div>
                    <div className="min-w-0">
                      <dt className="text-muted-foreground">Tokens / Cap</dt>
                      <dd
                        className="mt-0.5 font-medium text-foreground tabular-nums"
                        data-user-token-budget="true"
                      >
                        <span className="inline-flex flex-wrap items-center gap-1">
                          <TokenCountValue value={user.lifetime_tokens_used} />
                          <span
                            aria-hidden="true"
                            className="text-muted-foreground"
                          >
                            /
                          </span>
                          {user.max_total_tokens === null ? (
                            <span className="text-muted-foreground">
                              Unlimited
                            </span>
                          ) : (
                            <TokenCountValue value={user.max_total_tokens} />
                          )}
                        </span>
                      </dd>
                    </div>
                    <div className="col-span-2 min-w-0">
                      <dt className="text-muted-foreground">Last login</dt>
                      <dd className="mt-0.5 wrap-break-word text-foreground">
                        {formatLastUsed(user.last_login_at)}
                      </dd>
                    </div>
                  </dl>

                  <div className="flex min-w-0 items-center justify-end gap-2 border-t border-border pt-2.5">
                    <Button
                      aria-label={`Edit ${user.username}`}
                      className="flex-1"
                      disabled={mutatingUserId !== null}
                      onClick={() => {
                        setActionError(null);
                        setOpenMenuUserId(null);
                        setEditTarget(user);
                      }}
                      size="sm"
                      type="button"
                      variant="outline"
                    >
                      Edit
                    </Button>
                    <AdminUserActionsMenu
                      disabled={mutatingUserId !== null}
                      items={actionItems}
                      onOpenChange={(nextOpen) =>
                        setOpenMenuUserId(nextOpen ? user.id : null)
                      }
                      open={openMenuUserId === user.id}
                      username={user.username}
                    />
                  </div>
                </article>
              </li>
            );
          })}
        </ul>
      )}

      <AdminCreateUserDialog
        api={api}
        onClose={() => setCreateOpen(false)}
        onCreated={(created) => {
          setUsers((current) => sortAdminUsers([...current, created]));
          setCreateOpen(false);
          setStatusMessage(`Created user ${created.username}.`);
        }}
        open={createOpen}
      />

      <AdminEditUserDialog
        api={api}
        isLastActiveAdmin={editTargetIsLastActiveAdmin}
        isSelf={editTargetIsSelf}
        onClose={() => setEditTarget(null)}
        onSaved={(updated, changes) => {
          applyUpdatedUser(updated);
          setEditTarget(null);
          const tokenCapLabel =
            updated.max_total_tokens === null
              ? 'Unlimited'
              : `${formatTokenCount(updated.max_total_tokens)} tokens`;
          if (changes.roleChanged) {
            setStatusMessage(
              `Updated ${updated.username} (role: ${updated.role}, quota: ${formatNumber(updated.max_retained_sessions)}). Active sessions have been signed out.`,
            );
          } else if (changes.tokenCapChanged && !changes.quotaChanged) {
            setStatusMessage(
              `Updated token budget for ${updated.username} to ${tokenCapLabel}.`,
            );
          } else if (changes.tokenCapChanged && changes.quotaChanged) {
            setStatusMessage(
              `Updated quotas for ${updated.username} (sessions: ${formatNumber(updated.max_retained_sessions)}, token budget: ${tokenCapLabel}).`,
            );
          } else {
            setStatusMessage(
              `Updated session quota for ${updated.username} to ${formatNumber(updated.max_retained_sessions)}.`,
            );
          }
        }}
        user={editTarget}
      />

      <AdminResetPasswordDialog
        api={api}
        onClose={() => setResetPasswordTarget(null)}
        onReset={(updated) => {
          applyUpdatedUser(updated);
          setResetPasswordTarget(null);
          setStatusMessage(
            `Password reset for ${updated.username}. Active sessions have been signed out.`,
          );
        }}
        user={resetPasswordTarget}
      />

      <AdminRevokeSessionsDialog
        onCancel={() => setRevokeTarget(null)}
        onConfirm={() => {
          if (revokeTarget) void handleRevokeSessions(revokeTarget);
        }}
        pending={revokeTarget !== null && mutatingUserId === revokeTarget.id}
        user={revokeTarget}
      />

      <AdminDisableUserDialog
        onCancel={() => setDisableTarget(null)}
        onConfirm={() => {
          if (disableTarget) void handleDisableUser(disableTarget);
        }}
        pending={disableTarget !== null && mutatingUserId === disableTarget.id}
        user={disableTarget}
      />

      <AdminDeleteUserDialog
        onCancel={() => setDeleteTarget(null)}
        onConfirm={() => {
          if (deleteTarget) void handleDeleteUser(deleteTarget);
        }}
        pending={deleteTarget !== null && mutatingUserId === deleteTarget.id}
        user={deleteTarget}
      />
    </section>
  );
}
