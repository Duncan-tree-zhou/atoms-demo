import {
  type FormEvent,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import type { AuthRole } from '@/features/auth/auth-api';
import type {
  AdminUserPatchBody,
  AdminUserSummary,
} from '@/features/console/admin-types';
import type { ConsoleApi } from '@/features/console/api';
import { CloseIcon } from '@/features/console/components/Icons';
import {
  describeConsoleError,
  isAbortError,
  isForbiddenError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { useDialogA11y } from '@/shared/hooks/useDialogA11y';
import { Button } from '@/UI/Base/button';
import { Label } from '@/UI/Base/label';

const MIN_QUOTA = 1;
const MAX_QUOTA = 100;
const DEFAULT_TOKEN_CAP = 5_000_000;

function parsePositiveSafeInt(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number(trimmed);
  if (!Number.isSafeInteger(parsed) || parsed < 1) return null;
  return parsed;
}

export interface AdminEditUserSavedChanges {
  roleChanged: boolean;
  quotaChanged: boolean;
  tokenCapChanged: boolean;
}

export interface AdminEditUserDialogProps {
  user: AdminUserSummary | null;
  isSelf: boolean;
  isLastActiveAdmin: boolean;
  api: ConsoleApi;
  onClose: () => void;
  onSaved: (
    updated: AdminUserSummary,
    changes: AdminEditUserSavedChanges,
  ) => void;
}

export function AdminEditUserDialog({
  user,
  isSelf,
  isLastActiveAdmin,
  api,
  onClose,
  onSaved,
}: AdminEditUserDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const roleId = useId();
  const roleHintId = useId();
  const quotaId = useId();
  const quotaErrorId = useId();
  const tokenCapId = useId();
  const tokenUnlimitedId = useId();
  const tokenCapErrorId = useId();

  const dialogRef = useRef<HTMLDivElement | null>(null);
  const quotaInputRef = useRef<HTMLInputElement | null>(null);
  const roleSelectRef = useRef<HTMLSelectElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const submittingRef = useRef(false);
  const mountedRef = useRef(true);

  const [role, setRole] = useState<AuthRole>('user');
  const [quotaDraft, setQuotaDraft] = useState('10');
  const [tokenCapUnlimited, setTokenCapUnlimited] = useState(true);
  const [tokenCapDraft, setTokenCapDraft] = useState(String(DEFAULT_TOKEN_CAP));
  const [quotaError, setQuotaError] = useState<string | null>(null);
  const [tokenCapError, setTokenCapError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, []);

  useEffect(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    submittingRef.current = false;
    setSubmitting(false);
    setQuotaError(null);
    setTokenCapError(null);
    setSubmitError(null);
    if (user) {
      setRole(user.role);
      setQuotaDraft(String(user.max_retained_sessions));
      if (user.max_total_tokens === null) {
        setTokenCapUnlimited(true);
        setTokenCapDraft(String(DEFAULT_TOKEN_CAP));
      } else {
        setTokenCapUnlimited(false);
        setTokenCapDraft(String(user.max_total_tokens));
      }
    }
  }, [user]);

  const handleClose = useCallback(() => {
    if (submittingRef.current) return;
    onClose();
  }, [onClose]);

  const roleDemoteBlockedReason =
    user !== null && user.role === 'admin'
      ? isSelf
        ? 'You cannot demote your own admin account.'
        : isLastActiveAdmin
          ? 'Cannot demote the last active admin account.'
          : null
      : null;

  useDialogA11y({
    open: user !== null,
    pending: submitting,
    dialogRef,
    initialFocusRef:
      roleDemoteBlockedReason !== null ? quotaInputRef : roleSelectRef,
    onClose: handleClose,
  });

  if (!user) return null;

  const roleChanged = role !== user.role;
  const parsedQuotaCandidate = /^\d+$/.test(quotaDraft.trim())
    ? Number.parseInt(quotaDraft.trim(), 10)
    : null;
  const quotaChanged = parsedQuotaCandidate !== user.max_retained_sessions;
  const tokenCapTarget: number | null | 'invalid' = tokenCapUnlimited
    ? null
    : (parsePositiveSafeInt(tokenCapDraft) ?? 'invalid');
  const tokenCapChanged = tokenCapTarget !== user.max_total_tokens;
  const hasChanges = roleChanged || quotaChanged || tokenCapChanged;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submittingRef.current) return;

    const trimmedQuota = quotaDraft.trim();
    let nextQuotaError: string | null = null;
    let parsedQuota = user.max_retained_sessions;
    if (!/^\d+$/.test(trimmedQuota)) {
      nextQuotaError = `Enter a whole number between ${MIN_QUOTA} and ${MAX_QUOTA}.`;
    } else {
      parsedQuota = Number.parseInt(trimmedQuota, 10);
      if (parsedQuota < MIN_QUOTA || parsedQuota > MAX_QUOTA) {
        nextQuotaError = `Quota must be between ${MIN_QUOTA} and ${MAX_QUOTA}.`;
      }
    }

    let nextTokenCapError: string | null = null;
    let parsedTokenCap: number | null = null;
    if (!tokenCapUnlimited) {
      const candidate = parsePositiveSafeInt(tokenCapDraft);
      if (candidate === null) {
        nextTokenCapError =
          'Enter a positive whole number of tokens (or select Unlimited).';
      } else {
        parsedTokenCap = candidate;
      }
    }

    setQuotaError(nextQuotaError);
    setTokenCapError(nextTokenCapError);
    setSubmitError(null);
    if (nextQuotaError !== null || nextTokenCapError !== null) {
      return;
    }

    const body: AdminUserPatchBody = {};
    const didChangeRole = role !== user.role;
    const didChangeQuota = parsedQuota !== user.max_retained_sessions;
    const didChangeTokenCap = parsedTokenCap !== user.max_total_tokens;

    if (didChangeRole) {
      body.role = role;
    }
    if (didChangeQuota) {
      body.max_retained_sessions = parsedQuota;
    }
    if (didChangeTokenCap) {
      // Explicit null when switching a capped user to Unlimited; omitted when untouched.
      body.max_total_tokens = parsedTokenCap;
    }
    if (!didChangeRole && !didChangeQuota && !didChangeTokenCap) {
      handleClose();
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const result = await api.updateAdminUser(
        user.id,
        body,
        controller.signal,
      );
      if (!mountedRef.current) return;
      if (abortRef.current === controller) abortRef.current = null;
      submittingRef.current = false;
      setSubmitting(false);
      onSaved(result.user, {
        roleChanged: didChangeRole,
        quotaChanged: didChangeQuota,
        tokenCapChanged: didChangeTokenCap,
      });
    } catch (caught) {
      if (!mountedRef.current || isAbortError(caught)) return;
      if (abortRef.current === controller) abortRef.current = null;
      submittingRef.current = false;
      setSubmitting(false);
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setSubmitError(describeConsoleError(caught));
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        aria-label="Close edit user overlay"
        className="absolute inset-0 bg-foreground/35"
        disabled={submitting}
        onClick={handleClose}
        type="button"
      />
      <div
        aria-describedby={descriptionId}
        aria-labelledby={titleId}
        aria-modal="true"
        className="relative z-10 flex max-h-[calc(100dvh-2rem)] w-full max-w-md min-w-0 flex-col gap-4 overflow-y-auto rounded-xl border border-border bg-card p-5 text-card-foreground shadow-xl outline-none"
        data-admin-edit-user-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
              {`Edit user “${user.username}”`}
            </h2>
            <p
              className="text-xs leading-relaxed text-muted-foreground"
              id={descriptionId}
            >
              Update account role, retained-session quota, and lifetime token
              cap.
            </p>
          </div>
          <Button
            aria-label="Close dialog"
            disabled={submitting}
            onClick={handleClose}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            <CloseIcon />
          </Button>
        </div>

        <form
          className="flex flex-col gap-3.5"
          noValidate
          onSubmit={handleSubmit}
        >
          {submitError !== null && (
            <div
              className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm leading-relaxed wrap-break-word text-destructive"
              role="alert"
            >
              {submitError}
            </div>
          )}

          <div className="flex flex-col gap-1.5">
            <Label htmlFor={roleId}>Role</Label>
            <select
              aria-describedby={
                roleDemoteBlockedReason !== null ? roleHintId : undefined
              }
              className="h-9 w-full rounded-md border border-input bg-background px-2.5 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={submitting || roleDemoteBlockedReason !== null}
              id={roleId}
              onChange={(event) => {
                const next = event.target.value;
                if (next === 'user' || next === 'admin') {
                  setRole(next);
                  setSubmitError(null);
                }
              }}
              ref={roleSelectRef}
              title={roleDemoteBlockedReason ?? undefined}
              value={role}
            >
              <option value="user">User</option>
              <option value="admin">Admin</option>
            </select>
            {roleDemoteBlockedReason !== null && (
              <p className="text-xs text-muted-foreground" id={roleHintId}>
                {roleDemoteBlockedReason}
              </p>
            )}
            {roleChanged && (
              <p className="rounded-md border border-warning/40 bg-warning/10 px-2.5 py-2 text-xs leading-relaxed text-foreground">
                Changing role will immediately sign out all active sessions for
                this user so their new role takes effect. Published sites remain
                online.
              </p>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor={quotaId}>Max retained sessions</Label>
            <input
              aria-describedby={quotaError !== null ? quotaErrorId : undefined}
              aria-invalid={quotaError !== null}
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground tabular-nums shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={submitting}
              id={quotaId}
              max={MAX_QUOTA}
              min={MIN_QUOTA}
              onChange={(event) => {
                setQuotaDraft(event.target.value);
                setQuotaError(null);
                setSubmitError(null);
              }}
              ref={quotaInputRef}
              type="number"
              value={quotaDraft}
            />
            <p className="text-xs text-muted-foreground">
              {`Allowed range: ${MIN_QUOTA}–${MAX_QUOTA}. Existing sessions are not deleted when lowering the limit.`}
            </p>
            {quotaError !== null && (
              <p
                className="text-xs text-destructive"
                id={quotaErrorId}
                role="alert"
              >
                {quotaError}
              </p>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <Label htmlFor={tokenCapId}>Lifetime token cap</Label>
              <label
                className="flex cursor-pointer items-center gap-1.5 text-xs text-foreground"
                htmlFor={tokenUnlimitedId}
              >
                <input
                  checked={tokenCapUnlimited}
                  className="size-3.5 rounded border-input accent-primary"
                  disabled={submitting}
                  id={tokenUnlimitedId}
                  onChange={(event) => {
                    setTokenCapUnlimited(event.target.checked);
                    setTokenCapError(null);
                    setSubmitError(null);
                  }}
                  type="checkbox"
                />
                <span>Unlimited</span>
              </label>
            </div>
            {!tokenCapUnlimited && (
              <input
                aria-describedby={
                  tokenCapError !== null ? tokenCapErrorId : undefined
                }
                aria-invalid={tokenCapError !== null}
                className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground tabular-nums shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                disabled={submitting}
                id={tokenCapId}
                min={1}
                onChange={(event) => {
                  setTokenCapDraft(event.target.value);
                  setTokenCapError(null);
                  setSubmitError(null);
                }}
                type="number"
                value={tokenCapDraft}
              />
            )}
            <p className="text-xs text-muted-foreground">
              {tokenCapUnlimited
                ? 'Unlimited lifetime tokens (the 100M per-session cap still applies).'
                : 'Raising or setting Unlimited immediately unblocks turns without re-login.'}
            </p>
            {tokenCapError !== null && (
              <p
                className="text-xs text-destructive"
                id={tokenCapErrorId}
                role="alert"
              >
                {tokenCapError}
              </p>
            )}
          </div>

          <div className="flex flex-wrap items-center justify-end gap-2 pt-2">
            <Button
              disabled={submitting}
              onClick={handleClose}
              size="sm"
              type="button"
              variant="outline"
            >
              Cancel
            </Button>
            <Button
              aria-busy={submitting}
              disabled={submitting || !hasChanges}
              size="sm"
              type="submit"
              variant="default"
            >
              {submitting ? 'Saving…' : 'Save changes'}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
