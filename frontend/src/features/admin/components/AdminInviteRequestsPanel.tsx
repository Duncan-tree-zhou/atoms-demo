import { cn } from 'cn';
import { useCallback, useEffect, useRef, useState } from 'react';
import type {
  AdminInviteEmailDeliveryStatus,
  AdminInviteRequestActionResponse,
  AdminInviteRequestStatus,
  AdminInviteRequestStatusFilter,
  AdminInviteRequestSummary,
  AdminInviteStatus,
} from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import { RetryIcon } from '@/features/console/components/Icons';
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
import { formatLastUsed } from '../admin-utils';
import { AdminApproveRequestDialog } from './AdminApproveRequestDialog';
import { AdminDeleteRequestDialog } from './AdminDeleteRequestDialog';
import { AdminInviteIssuedResultDialog } from './AdminInviteIssuedResultDialog';
import { AdminRejectRequestDialog } from './AdminRejectRequestDialog';
import { AdminResendRequestDialog } from './AdminResendRequestDialog';

const STATUS_FILTERS: readonly {
  value: AdminInviteRequestStatusFilter;
  label: string;
}[] = [
  { value: 'all', label: 'All' },
  { value: 'pending', label: 'Pending' },
  { value: 'approved', label: 'Approved' },
  { value: 'rejected', label: 'Rejected' },
];

const shortDateFormatter = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  day: 'numeric',
  year: 'numeric',
  timeZone: 'UTC',
});

function formatCompactUtcDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return shortDateFormatter.format(date);
}

function RequestStatusBadge({ status }: { status: AdminInviteRequestStatus }) {
  const label =
    status === 'pending'
      ? 'Pending'
      : status === 'approved'
        ? 'Approved'
        : 'Rejected';
  const badgeClass =
    status === 'approved'
      ? 'bg-success/10 text-success'
      : status === 'pending'
        ? 'bg-warning/15 text-warning-foreground'
        : 'bg-muted text-muted-foreground';
  const dotClass =
    status === 'approved'
      ? 'bg-success'
      : status === 'pending'
        ? 'bg-warning'
        : 'bg-muted-foreground';

  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap',
        badgeClass,
      )}
      data-request-status={status}
    >
      <span
        aria-hidden="true"
        className={cn('size-1.5 rounded-full', dotClass)}
      />
      {label}
    </span>
  );
}

function EmailDeliveryBadge({
  status,
}: {
  status: AdminInviteEmailDeliveryStatus;
}) {
  const label =
    status === 'sent'
      ? 'Email sent'
      : status === 'failed'
        ? 'Email failed'
        : status === 'sending'
          ? 'Sending…'
          : 'Not sent';
  const badgeClass =
    status === 'sent'
      ? 'bg-success/10 text-success'
      : status === 'failed'
        ? 'bg-destructive/10 text-destructive'
        : status === 'sending'
          ? 'bg-warning/15 text-warning-foreground'
          : 'bg-muted text-muted-foreground';

  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap',
        badgeClass,
      )}
      data-email-delivery-status={status}
    >
      {label}
    </span>
  );
}

function IssuedInviteStatusTag({
  status,
  usedCount,
}: {
  status: AdminInviteStatus;
  usedCount: number;
}) {
  const label =
    usedCount > 0
      ? 'Used'
      : status === 'active'
        ? 'Active'
        : status === 'expired'
          ? 'Expired'
          : status === 'revoked'
            ? 'Revoked'
            : 'Exhausted';
  const badgeClass =
    status === 'active' && usedCount === 0
      ? 'bg-success/10 text-success'
      : status === 'revoked'
        ? 'bg-destructive/10 text-destructive'
        : status === 'expired'
          ? 'bg-warning/15 text-warning-foreground'
          : 'bg-muted text-muted-foreground';

  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full px-1.5 py-0.5 text-[11px] font-medium whitespace-nowrap',
        badgeClass,
      )}
    >
      {label}
    </span>
  );
}

function canResendRequest(req: AdminInviteRequestSummary): {
  allowed: boolean;
  reason?: string;
} {
  if (req.status !== 'approved') {
    return { allowed: false, reason: 'Only approved requests can be resent.' };
  }
  if (req.email_delivery_status === 'sending') {
    return { allowed: false, reason: 'Email delivery is already in progress.' };
  }
  if (req.issued_invite !== null && req.issued_invite.used_count > 0) {
    return {
      allowed: false,
      reason: 'Invite already used to register an account.',
    };
  }
  return { allowed: true };
}

export interface AdminInviteRequestsPanelProps {
  api?: ConsoleApi;
  onPendingCountChange?: (pendingCount: number) => void;
  onInviteIssued?: () => void;
}

export function AdminInviteRequestsPanel({
  api = consoleApi,
  onPendingCountChange,
  onInviteIssued,
}: AdminInviteRequestsPanelProps) {
  const isDesktop = useMediaQuery('(min-width: 768px)');
  const [statusFilter, setStatusFilter] =
    useState<AdminInviteRequestStatusFilter>('all');
  const [requests, setRequests] = useState<AdminInviteRequestSummary[]>([]);
  const [smtpConfigured, setSmtpConfigured] = useState(true);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const [approveTarget, setApproveTarget] =
    useState<AdminInviteRequestSummary | null>(null);
  const [resendTarget, setResendTarget] =
    useState<AdminInviteRequestSummary | null>(null);
  const [rejectTarget, setRejectTarget] =
    useState<AdminInviteRequestSummary | null>(null);
  const [deleteTarget, setDeleteTarget] =
    useState<AdminInviteRequestSummary | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const [issuedResult, setIssuedResult] = useState<{
    mode: 'approve' | 'resend';
    data: AdminInviteRequestActionResponse;
  } | null>(null);

  const mountedRef = useRef(true);
  const deletingRef = useRef(false);
  const listAbortRef = useRef<AbortController | null>(null);
  const deleteAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      listAbortRef.current?.abort();
      listAbortRef.current = null;
      deleteAbortRef.current?.abort();
      deleteAbortRef.current = null;
    };
  }, []);

  const loadRequests = useCallback(
    async (filter: AdminInviteRequestStatusFilter) => {
      listAbortRef.current?.abort();
      const controller = new AbortController();
      listAbortRef.current = controller;
      setRefreshing(true);
      setLoadError(null);
      try {
        const response = await api.listAdminInviteRequests({
          status: filter,
          signal: controller.signal,
        });
        if (!mountedRef.current) return;
        setRequests(response.requests);
        setSmtpConfigured(response.smtp_configured);
        onPendingCountChange?.(response.pending_count);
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
    },
    [api, onPendingCountChange],
  );

  useEffect(() => {
    void loadRequests(statusFilter);
    return () => {
      listAbortRef.current?.abort();
    };
  }, [loadRequests, statusFilter]);

  const handleDelete = async (target: AdminInviteRequestSummary) => {
    if (deletingRef.current) return;
    deletingRef.current = true;
    setDeletingId(target.id);
    setActionError(null);
    setStatusMessage(null);
    deleteAbortRef.current?.abort();
    const controller = new AbortController();
    deleteAbortRef.current = controller;

    try {
      await api.deleteAdminInviteRequest(target.id, controller.signal);
      if (!mountedRef.current) return;
      if (deleteAbortRef.current === controller) deleteAbortRef.current = null;
      setDeleteTarget(null);
      deletingRef.current = false;
      setDeletingId(null);
      setStatusMessage(`Deleted invite request from ${target.applicant_name}.`);
      void loadRequests(statusFilter);
    } catch (caught) {
      if (!mountedRef.current || isAbortError(caught)) return;
      if (deleteAbortRef.current === controller) deleteAbortRef.current = null;
      setDeleteTarget(null);
      deletingRef.current = false;
      setDeletingId(null);
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setActionError(describeConsoleError(caught));
    }
  };

  return (
    <div
      className="flex min-w-0 flex-col gap-4"
      data-admin-invite-requests-panel="true"
    >
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <fieldset
          aria-label="Filter invite requests by status"
          className="m-0 flex flex-wrap items-center gap-1.5 border-0 p-0"
        >
          {STATUS_FILTERS.map((option) => {
            const active = statusFilter === option.value;
            return (
              <button
                aria-pressed={active}
                className={cn(
                  'rounded-full border px-3 py-1 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring',
                  active
                    ? 'border-primary bg-primary text-primary-foreground'
                    : 'border-border bg-card text-muted-foreground hover:bg-muted hover:text-foreground',
                )}
                data-request-filter={option.value}
                key={option.value}
                onClick={() => {
                  setActionError(null);
                  setStatusFilter(option.value);
                }}
                type="button"
              >
                {option.label}
              </button>
            );
          })}
        </fieldset>
        <Button
          aria-busy={refreshing}
          onClick={() => {
            void loadRequests(statusFilter);
          }}
          size="sm"
          type="button"
          variant="outline"
        >
          <RetryIcon className="size-3.5" />
          Refresh
        </Button>
      </div>

      {!smtpConfigured && !loading && (
        <div
          className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs leading-relaxed text-foreground"
          data-requests-smtp-warning="true"
          role="status"
        >
          Official email (SMTP) is not configured on this deployment. Approved
          invite codes can still be copied and shared manually.
        </div>
      )}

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
          <AlertTitle>Could not update invite request</AlertTitle>
          <AlertDescription>{actionError}</AlertDescription>
        </Alert>
      )}

      {loadError !== null && (
        <div className="flex flex-col items-start gap-2">
          <Alert variant="destructive">
            <AlertTitle>Could not load invite requests</AlertTitle>
            <AlertDescription>{loadError}</AlertDescription>
          </Alert>
          <Button
            onClick={() => {
              void loadRequests(statusFilter);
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
          <span className="sr-only">Loading invite requests…</span>
          {[0, 1].map((item) => (
            <Skeleton className="h-10 w-full" key={item} />
          ))}
        </div>
      )}

      {!loading && loadError === null && requests.length === 0 && (
        <Empty className="border bg-card p-6">
          <EmptyHeader className="gap-2">
            <EmptyTitle className="text-base">
              {statusFilter === 'all'
                ? 'No invite requests yet'
                : `No ${statusFilter} invite requests`}
            </EmptyTitle>
            <EmptyDescription>
              {statusFilter === 'all'
                ? 'Public requests submitted via /request-invite will appear here for manual review.'
                : 'Switch to another status filter or check back later.'}
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      )}

      {!loading && requests.length > 0 && isDesktop && (
        <div
          className="relative max-w-full min-w-0 overflow-x-auto overscroll-x-contain rounded-lg border border-border"
          data-admin-invite-requests-scroll="true"
        >
          <table
            className="w-full border-collapse text-left text-sm"
            data-admin-invite-requests-table="true"
          >
            <caption className="sr-only">Invite requests</caption>
            <thead className="bg-muted">
              <tr className="border-b border-border">
                <th
                  className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Applicant
                </th>
                <th
                  className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Reason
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
                  Invite &amp; Email
                </th>
                <th
                  className="px-2.5 py-2 font-medium whitespace-nowrap text-muted-foreground"
                  scope="col"
                >
                  Submitted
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
              {requests.map((req) => {
                const resendCheck = canResendRequest(req);
                const canDelete =
                  req.email_delivery_status !== 'sending' &&
                  deletingId === null;
                return (
                  <tr
                    className="border-b border-border last:border-b-0 hover:bg-muted/30"
                    data-admin-invite-request-row={req.id}
                    key={req.id}
                  >
                    <th
                      className="max-w-44 px-2.5 py-2 text-left align-top font-normal text-foreground"
                      scope="row"
                    >
                      <div className="flex min-w-0 flex-col leading-snug">
                        <span
                          className="truncate font-medium text-foreground"
                          title={req.applicant_name}
                        >
                          {req.applicant_name}
                        </span>
                        <span
                          className="truncate text-xs text-muted-foreground"
                          title={req.email}
                        >
                          {req.email}
                        </span>
                      </div>
                    </th>
                    <td className="max-w-52 px-2.5 py-2 align-top">
                      <p
                        className="line-clamp-2 text-xs leading-relaxed text-foreground"
                        title={req.reason}
                      >
                        {req.reason}
                      </p>
                      {req.admin_note !== null && req.admin_note !== '' && (
                        <p
                          className="mt-0.5 truncate text-[11px] text-muted-foreground"
                          title={`Admin note: ${req.admin_note}`}
                        >
                          {`Note: ${req.admin_note}`}
                        </p>
                      )}
                    </td>
                    <td className="px-2.5 py-2 align-top whitespace-nowrap">
                      <RequestStatusBadge status={req.status} />
                    </td>
                    <td className="max-w-48 px-2.5 py-2 align-top">
                      {req.status === 'approved' ? (
                        <div className="flex min-w-0 flex-col gap-1">
                          {req.issued_invite !== null && (
                            <div className="flex flex-wrap items-center gap-1">
                              <span className="font-mono text-xs text-foreground">
                                {`${req.issued_invite.code_prefix}…`}
                              </span>
                              <IssuedInviteStatusTag
                                status={req.issued_invite.status}
                                usedCount={req.issued_invite.used_count}
                              />
                            </div>
                          )}
                          <div className="flex flex-wrap items-center gap-1">
                            <EmailDeliveryBadge
                              status={req.email_delivery_status}
                            />
                          </div>
                          {req.email_delivery_status === 'failed' &&
                            req.email_error !== null && (
                              <span
                                className="truncate text-[11px] text-destructive"
                                title={req.email_error}
                              >
                                {req.email_error}
                              </span>
                            )}
                        </div>
                      ) : (
                        <span className="text-xs text-muted-foreground">—</span>
                      )}
                    </td>
                    <td
                      className="px-2.5 py-2 align-top text-xs whitespace-nowrap text-muted-foreground"
                      title={formatLastUsed(req.created_at)}
                    >
                      <div className="flex flex-col leading-tight">
                        <span>{formatCompactUtcDate(req.created_at)}</span>
                        {req.reviewed_by_username !== null && (
                          <span className="max-w-24 truncate text-[11px] text-muted-foreground/80">
                            {`by ${req.reviewed_by_username}`}
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-2.5 py-2 text-right align-top whitespace-nowrap">
                      <div className="inline-flex items-center justify-end gap-1.5">
                        {req.status === 'pending' && (
                          <>
                            <Button
                              aria-label={`Approve request from ${req.applicant_name}`}
                              className="h-7 px-2 text-xs"
                              disabled={deletingId !== null}
                              onClick={() => {
                                setActionError(null);
                                setApproveTarget(req);
                              }}
                              size="sm"
                              type="button"
                              variant="default"
                            >
                              Approve
                            </Button>
                            <Button
                              aria-label={`Reject request from ${req.applicant_name}`}
                              className="h-7 px-2 text-xs"
                              disabled={deletingId !== null}
                              onClick={() => {
                                setActionError(null);
                                setRejectTarget(req);
                              }}
                              size="sm"
                              type="button"
                              variant="outline"
                            >
                              Reject
                            </Button>
                          </>
                        )}
                        {req.status === 'approved' && (
                          <Button
                            aria-label={`Reissue and resend invite for ${req.applicant_name}`}
                            className="h-7 px-2 text-xs"
                            disabled={
                              !resendCheck.allowed || deletingId !== null
                            }
                            onClick={() => {
                              setActionError(null);
                              setResendTarget(req);
                            }}
                            size="sm"
                            title={resendCheck.reason}
                            type="button"
                            variant="outline"
                          >
                            Reissue &amp; Resend
                          </Button>
                        )}
                        <Button
                          aria-label={`Delete request from ${req.applicant_name}`}
                          className="h-7 px-2 text-xs text-destructive hover:text-destructive"
                          disabled={!canDelete}
                          onClick={() => {
                            setActionError(null);
                            setDeleteTarget(req);
                          }}
                          size="sm"
                          title={
                            req.email_delivery_status === 'sending'
                              ? 'Email delivery is in progress.'
                              : undefined
                          }
                          type="button"
                          variant="ghost"
                        >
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

      {!loading && requests.length > 0 && !isDesktop && (
        <ul
          aria-label="Invite requests"
          className="flex min-w-0 flex-col gap-3"
          data-admin-invite-requests-cards="true"
        >
          {requests.map((req) => {
            const resendCheck = canResendRequest(req);
            const canDelete =
              req.email_delivery_status !== 'sending' && deletingId === null;
            return (
              <li
                className="min-w-0 rounded-lg border border-border bg-card p-3.5 shadow-xs"
                data-admin-invite-request-card={req.id}
                key={req.id}
              >
                <article
                  aria-label={`Request from ${req.applicant_name}`}
                  className="flex min-w-0 flex-col gap-3"
                >
                  <div className="flex min-w-0 items-start justify-between gap-2">
                    <div className="flex min-w-0 flex-col">
                      <span className="truncate text-sm font-semibold text-foreground">
                        {req.applicant_name}
                      </span>
                      <span className="text-xs break-all text-muted-foreground">
                        {req.email}
                      </span>
                    </div>
                    <RequestStatusBadge status={req.status} />
                  </div>

                  <p className="text-sm leading-relaxed wrap-break-word whitespace-pre-wrap text-foreground">
                    {req.reason}
                  </p>

                  {req.admin_note !== null && req.admin_note !== '' && (
                    <p className="rounded-md border border-border bg-muted/40 px-2.5 py-1.5 text-xs wrap-break-word text-muted-foreground">
                      {`Admin note: ${req.admin_note}`}
                    </p>
                  )}

                  <dl className="grid min-w-0 grid-cols-1 gap-2 border-t border-border pt-2.5 text-xs">
                    {req.status === 'approved' && (
                      <div className="min-w-0">
                        <dt className="text-muted-foreground">
                          Invite &amp; Email
                        </dt>
                        <dd className="mt-1 flex flex-col gap-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            {req.issued_invite !== null && (
                              <>
                                <span className="font-mono text-xs text-foreground">
                                  {`${req.issued_invite.code_prefix}…`}
                                </span>
                                <IssuedInviteStatusTag
                                  status={req.issued_invite.status}
                                  usedCount={req.issued_invite.used_count}
                                />
                              </>
                            )}
                            <EmailDeliveryBadge
                              status={req.email_delivery_status}
                            />
                          </div>
                          {req.email_delivery_status === 'failed' &&
                            req.email_error !== null && (
                              <span className="wrap-break-word text-destructive">
                                {req.email_error}
                              </span>
                            )}
                        </dd>
                      </div>
                    )}
                    <div className="min-w-0">
                      <dt className="text-muted-foreground">Submitted</dt>
                      <dd className="mt-0.5 wrap-break-word text-foreground">
                        {req.reviewed_by_username !== null
                          ? `${formatLastUsed(req.created_at)} · reviewed by ${req.reviewed_by_username}`
                          : formatLastUsed(req.created_at)}
                      </dd>
                    </div>
                  </dl>

                  <div className="flex min-w-0 flex-wrap items-center gap-2 border-t border-border pt-2.5">
                    {req.status === 'pending' && (
                      <>
                        <Button
                          aria-label={`Approve request from ${req.applicant_name}`}
                          className="flex-1"
                          disabled={deletingId !== null}
                          onClick={() => {
                            setActionError(null);
                            setApproveTarget(req);
                          }}
                          size="sm"
                          type="button"
                          variant="default"
                        >
                          Approve
                        </Button>
                        <Button
                          aria-label={`Reject request from ${req.applicant_name}`}
                          className="flex-1"
                          disabled={deletingId !== null}
                          onClick={() => {
                            setActionError(null);
                            setRejectTarget(req);
                          }}
                          size="sm"
                          type="button"
                          variant="outline"
                        >
                          Reject
                        </Button>
                      </>
                    )}
                    {req.status === 'approved' && (
                      <div className="flex min-w-0 flex-1 flex-col gap-1">
                        <Button
                          aria-label={`Reissue and resend invite for ${req.applicant_name}`}
                          className="w-full"
                          disabled={!resendCheck.allowed || deletingId !== null}
                          onClick={() => {
                            setActionError(null);
                            setResendTarget(req);
                          }}
                          size="sm"
                          title={resendCheck.reason}
                          type="button"
                          variant="outline"
                        >
                          Reissue &amp; Resend
                        </Button>
                        {!resendCheck.allowed && resendCheck.reason && (
                          <span className="text-[11px] text-muted-foreground">
                            {resendCheck.reason}
                          </span>
                        )}
                      </div>
                    )}
                    <Button
                      aria-label={`Delete request from ${req.applicant_name}`}
                      className="text-destructive hover:text-destructive"
                      disabled={!canDelete}
                      onClick={() => {
                        setActionError(null);
                        setDeleteTarget(req);
                      }}
                      size="sm"
                      type="button"
                      variant="outline"
                    >
                      Delete
                    </Button>
                  </div>
                </article>
              </li>
            );
          })}
        </ul>
      )}

      <AdminApproveRequestDialog
        api={api}
        onApproved={(result) => {
          setApproveTarget(null);
          setIssuedResult({ mode: 'approve', data: result });
          setStatusMessage(
            result.email_sent
              ? `Approved request from ${result.request.applicant_name} and sent official invite email.`
              : `Approved request from ${result.request.applicant_name} and issued invite ${result.invite.code_prefix}….`,
          );
          void loadRequests(statusFilter);
          onInviteIssued?.();
        }}
        onClose={() => setApproveTarget(null)}
        request={approveTarget}
        smtpConfigured={smtpConfigured}
      />

      <AdminResendRequestDialog
        api={api}
        onClose={() => setResendTarget(null)}
        onResent={(result) => {
          setResendTarget(null);
          setIssuedResult({ mode: 'resend', data: result });
          setStatusMessage(
            result.email_sent
              ? `Reissued invite ${result.invite.code_prefix}… and emailed ${result.request.email}.`
              : `Reissued invite ${result.invite.code_prefix}… for ${result.request.applicant_name}.`,
          );
          void loadRequests(statusFilter);
          onInviteIssued?.();
        }}
        request={resendTarget}
        smtpConfigured={smtpConfigured}
      />

      <AdminInviteIssuedResultDialog
        mode={issuedResult?.mode ?? 'approve'}
        onClose={() => setIssuedResult(null)}
        result={issuedResult?.data ?? null}
      />

      <AdminRejectRequestDialog
        api={api}
        onClose={() => setRejectTarget(null)}
        onRejected={(updated) => {
          setRejectTarget(null);
          setStatusMessage(
            `Rejected invite request from ${updated.applicant_name}.`,
          );
          void loadRequests(statusFilter);
        }}
        request={rejectTarget}
      />

      <AdminDeleteRequestDialog
        onCancel={() => setDeleteTarget(null)}
        onConfirm={() => {
          if (deleteTarget) void handleDelete(deleteTarget);
        }}
        pending={deleteTarget !== null && deletingId === deleteTarget.id}
        request={deleteTarget}
      />
    </div>
  );
}
