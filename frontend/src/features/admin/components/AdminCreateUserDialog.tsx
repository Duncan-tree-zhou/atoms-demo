import {
  type FormEvent,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import type { AuthRole } from '@/features/auth/auth-api';
import {
  generateStrongPassword,
  normalizeAdminUsername,
  PASSWORD_MAX_LENGTH,
  PASSWORD_MIN_LENGTH,
  validateAdminUsername,
  validateNewPassword,
} from '@/features/auth/password-utils';
import type { AdminUserSummary } from '@/features/console/admin-types';
import type { ConsoleApi } from '@/features/console/api';
import {
  CheckIcon,
  CloseIcon,
  CopyIcon,
} from '@/features/console/components/Icons';
import {
  describeConsoleError,
  isAbortError,
  isForbiddenError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { timing } from '@/features/console/timing';
import { useDialogA11y } from '@/shared/hooks/useDialogA11y';
import { Button } from '@/UI/Base/button';
import { Label } from '@/UI/Base/label';

const MIN_QUOTA = 1;
const MAX_QUOTA = 100;
const DEFAULT_QUOTA = 10;
const DEFAULT_TOKEN_CAP = 5_000_000;

function parsePositiveSafeInt(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number(trimmed);
  if (!Number.isSafeInteger(parsed) || parsed < 1) return null;
  return parsed;
}

export interface AdminCreateUserDialogProps {
  open: boolean;
  api: ConsoleApi;
  onClose: () => void;
  onCreated: (user: AdminUserSummary) => void;
}

export function AdminCreateUserDialog({
  open,
  api,
  onClose,
  onCreated,
}: AdminCreateUserDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const usernameId = useId();
  const passwordId = useId();
  const roleId = useId();
  const quotaId = useId();
  const tokenCapId = useId();
  const tokenUnlimitedId = useId();
  const activeId = useId();
  const usernameErrorId = useId();
  const passwordErrorId = useId();
  const quotaErrorId = useId();
  const tokenCapErrorId = useId();

  const dialogRef = useRef<HTMLDivElement | null>(null);
  const usernameInputRef = useRef<HTMLInputElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const submittingRef = useRef(false);
  const mountedRef = useRef(true);

  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [role, setRole] = useState<AuthRole>('user');
  const [quotaDraft, setQuotaDraft] = useState(String(DEFAULT_QUOTA));
  const [tokenCapUnlimited, setTokenCapUnlimited] = useState(true);
  const [tokenCapDraft, setTokenCapDraft] = useState(String(DEFAULT_TOKEN_CAP));
  const [isActive, setIsActive] = useState(true);

  const [usernameError, setUsernameError] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [quotaError, setQuotaError] = useState<string | null>(null);
  const [tokenCapError, setTokenCapError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [copyFeedback, setCopyFeedback] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const clearCopyTimer = useCallback(() => {
    if (copyTimerRef.current !== null) {
      clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
  }, []);

  const resetForm = useCallback(() => {
    clearCopyTimer();
    setUsername('');
    setPassword('');
    setShowPassword(false);
    setRole('user');
    setQuotaDraft(String(DEFAULT_QUOTA));
    setTokenCapUnlimited(true);
    setTokenCapDraft(String(DEFAULT_TOKEN_CAP));
    setIsActive(true);
    setUsernameError(null);
    setPasswordError(null);
    setQuotaError(null);
    setTokenCapError(null);
    setSubmitError(null);
    setCopyFeedback(null);
    setCopied(false);
    setSubmitting(false);
    submittingRef.current = false;
  }, [clearCopyTimer]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearCopyTimer();
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [clearCopyTimer]);

  useEffect(() => {
    if (!open) {
      abortRef.current?.abort();
      abortRef.current = null;
      resetForm();
    }
  }, [open, resetForm]);

  const handleClose = useCallback(() => {
    if (submittingRef.current) return;
    resetForm();
    onClose();
  }, [onClose, resetForm]);

  useDialogA11y({
    open,
    pending: submitting,
    dialogRef,
    initialFocusRef: usernameInputRef,
    onClose: handleClose,
  });

  if (!open) return null;

  const normalizedPreview = normalizeAdminUsername(username);
  const showNormalizedPreview =
    username.trim() !== '' && normalizedPreview !== username;

  const handleGeneratePassword = () => {
    clearCopyTimer();
    const generated = generateStrongPassword();
    setPassword(generated);
    setShowPassword(true);
    setPasswordError(null);
    setSubmitError(null);
    setCopied(false);
    setCopyFeedback('Strong password generated.');
  };

  const handleCopyPassword = async () => {
    if (password === '') return;
    clearCopyTimer();
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error('Clipboard unavailable');
      }
      await navigator.clipboard.writeText(password);
      if (!mountedRef.current) return;
      setCopied(true);
      setCopyFeedback('Password copied to clipboard.');
      copyTimerRef.current = setTimeout(() => {
        if (!mountedRef.current) return;
        setCopied(false);
      }, timing.copiedFeedbackMs);
    } catch {
      if (!mountedRef.current) return;
      setCopied(false);
      setCopyFeedback('Could not copy password. Copy it manually.');
    }
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submittingRef.current) return;

    const nextUsernameError = validateAdminUsername(username);
    const nextPasswordError = validateNewPassword(password);
    const trimmedQuota = quotaDraft.trim();
    let nextQuotaError: string | null = null;
    let parsedQuota = DEFAULT_QUOTA;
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

    setUsernameError(nextUsernameError);
    setPasswordError(nextPasswordError);
    setQuotaError(nextQuotaError);
    setTokenCapError(nextTokenCapError);
    setSubmitError(null);

    if (
      nextUsernameError !== null ||
      nextPasswordError !== null ||
      nextQuotaError !== null ||
      nextTokenCapError !== null
    ) {
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const created = await api.createAdminUser(
        {
          username: normalizeAdminUsername(username),
          password,
          role,
          max_retained_sessions: parsedQuota,
          max_total_tokens: parsedTokenCap,
          is_active: isActive,
        },
        controller.signal,
      );
      if (!mountedRef.current) return;
      if (abortRef.current === controller) abortRef.current = null;
      resetForm();
      onCreated(created);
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
        aria-label="Close new user overlay"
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
        data-admin-create-user-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
              Create new user
            </h2>
            <p
              className="text-xs leading-relaxed text-muted-foreground"
              id={descriptionId}
            >
              Add a new account. Copy the password before closing; it will not
              be shown again.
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
            <Label htmlFor={usernameId}>Username</Label>
            <input
              aria-describedby={
                usernameError !== null ? usernameErrorId : undefined
              }
              aria-invalid={usernameError !== null}
              autoCapitalize="none"
              autoComplete="off"
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={submitting}
              id={usernameId}
              onChange={(event) => {
                setUsername(event.target.value);
                setUsernameError(null);
                setSubmitError(null);
              }}
              placeholder="e.g. alice_1"
              ref={usernameInputRef}
              required
              spellCheck={false}
              type="text"
              value={username}
            />
            <p className="text-xs text-muted-foreground">
              {showNormalizedPreview
                ? `Saved as "${normalizedPreview}". 2–64 lowercase letters, digits, ".", "_", or "-".`
                : '2–64 lowercase letters, digits, ".", "_", or "-", starting with a letter or digit.'}
            </p>
            {usernameError !== null && (
              <p
                className="text-xs text-destructive"
                id={usernameErrorId}
                role="alert"
              >
                {usernameError}
              </p>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Label htmlFor={passwordId}>Password</Label>
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  disabled={submitting}
                  onClick={handleGeneratePassword}
                  size="sm"
                  type="button"
                  variant="outline"
                >
                  Generate
                </Button>
                <Button
                  disabled={submitting || password === ''}
                  onClick={() => {
                    void handleCopyPassword();
                  }}
                  size="sm"
                  type="button"
                  variant="outline"
                >
                  {copied ? (
                    <CheckIcon className="size-3.5" />
                  ) : (
                    <CopyIcon className="size-3.5" />
                  )}
                  {copied ? 'Copied' : 'Copy'}
                </Button>
                <Button
                  disabled={submitting}
                  onClick={() => setShowPassword((current) => !current)}
                  size="sm"
                  type="button"
                  variant="ghost"
                >
                  {showPassword ? 'Hide' : 'Show'}
                </Button>
              </div>
            </div>
            <input
              aria-describedby={
                passwordError !== null ? passwordErrorId : undefined
              }
              aria-invalid={passwordError !== null}
              autoComplete="new-password"
              className="h-9 w-full rounded-md border border-input bg-background px-3 font-mono text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={submitting}
              id={passwordId}
              maxLength={PASSWORD_MAX_LENGTH}
              minLength={PASSWORD_MIN_LENGTH}
              onChange={(event) => {
                setPassword(event.target.value);
                setPasswordError(null);
                setSubmitError(null);
                setCopied(false);
                setCopyFeedback(null);
              }}
              required
              type={showPassword ? 'text' : 'password'}
              value={password}
            />
            <p className="text-xs text-muted-foreground">
              {`Must be ${PASSWORD_MIN_LENGTH}–${PASSWORD_MAX_LENGTH} characters (non-blank).`}
            </p>
            {copyFeedback !== null && (
              <p
                aria-live="polite"
                className="text-xs text-muted-foreground"
                role="status"
              >
                {copyFeedback}
              </p>
            )}
            {passwordError !== null && (
              <p
                className="text-xs text-destructive"
                id={passwordErrorId}
                role="alert"
              >
                {passwordError}
              </p>
            )}
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={roleId}>Role</Label>
              <select
                className="h-9 w-full rounded-md border border-input bg-background px-2.5 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
                disabled={submitting}
                id={roleId}
                onChange={(event) => {
                  const next = event.target.value;
                  if (next === 'user' || next === 'admin') {
                    setRole(next);
                  }
                }}
                value={role}
              >
                <option value="user">User</option>
                <option value="admin">Admin</option>
              </select>
            </div>

            <div className="flex flex-col gap-1.5">
              <Label htmlFor={quotaId}>Max retained sessions</Label>
              <input
                aria-describedby={
                  quotaError !== null ? quotaErrorId : undefined
                }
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
                type="number"
                value={quotaDraft}
              />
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
                ? 'No per-user lifetime token cap (the 100M per-session cap still applies).'
                : 'Cumulative lifetime cap across all sessions ever owned by this user.'}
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

          <label
            className="flex cursor-pointer items-center gap-2 text-sm text-foreground"
            htmlFor={activeId}
          >
            <input
              checked={isActive}
              className="size-4 rounded border-input accent-primary"
              disabled={submitting}
              id={activeId}
              onChange={(event) => setIsActive(event.target.checked)}
              type="checkbox"
            />
            <span>Account active (can sign in immediately)</span>
          </label>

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
              disabled={submitting}
              size="sm"
              type="submit"
              variant="default"
            >
              {submitting ? 'Creating…' : 'Create user'}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
