import {
  type FormEvent,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import {
  generateStrongPassword,
  PASSWORD_MAX_LENGTH,
  PASSWORD_MIN_LENGTH,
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

export interface AdminResetPasswordDialogProps {
  user: AdminUserSummary | null;
  api: ConsoleApi;
  onClose: () => void;
  onReset: (updated: AdminUserSummary) => void;
}

export function AdminResetPasswordDialog({
  user,
  api,
  onClose,
  onReset,
}: AdminResetPasswordDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const passwordId = useId();
  const passwordErrorId = useId();

  const dialogRef = useRef<HTMLDivElement | null>(null);
  const passwordInputRef = useRef<HTMLInputElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const submittingRef = useRef(false);
  const mountedRef = useRef(true);

  const [newPassword, setNewPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [passwordError, setPasswordError] = useState<string | null>(null);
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
    setNewPassword('');
    setShowPassword(false);
    setPasswordError(null);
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

  const userId = user?.id ?? null;
  useEffect(() => {
    if (userId === null) {
      abortRef.current?.abort();
      abortRef.current = null;
      resetForm();
      return;
    }
    abortRef.current?.abort();
    abortRef.current = null;
    resetForm();
  }, [resetForm, userId]);

  const handleClose = useCallback(() => {
    if (submittingRef.current) return;
    resetForm();
    onClose();
  }, [onClose, resetForm]);

  useDialogA11y({
    open: user !== null,
    pending: submitting,
    dialogRef,
    initialFocusRef: passwordInputRef,
    onClose: handleClose,
  });

  if (!user) return null;

  const handleGenerate = () => {
    clearCopyTimer();
    setNewPassword(generateStrongPassword());
    setShowPassword(true);
    setPasswordError(null);
    setSubmitError(null);
    setCopied(false);
    setCopyFeedback('Strong password generated.');
  };

  const handleCopy = async () => {
    if (newPassword === '') return;
    clearCopyTimer();
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error('Clipboard unavailable');
      }
      await navigator.clipboard.writeText(newPassword);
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

    const validationError = validateNewPassword(newPassword);
    setPasswordError(validationError);
    setSubmitError(null);
    if (validationError !== null) return;

    submittingRef.current = true;
    setSubmitting(true);
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const updated = await api.resetAdminUserPassword(
        user.id,
        { new_password: newPassword },
        controller.signal,
      );
      if (!mountedRef.current) return;
      if (abortRef.current === controller) abortRef.current = null;
      resetForm();
      onReset(updated);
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
        aria-label="Close reset password overlay"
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
        data-admin-reset-password-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
              {`Reset password for “${user.username}”`}
            </h2>
            <p
              className="text-xs leading-relaxed text-muted-foreground"
              id={descriptionId}
            >
              All active browser sessions and WebSockets for this user will
              disconnect immediately. Their published websites remain online.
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
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Label htmlFor={passwordId}>New password</Label>
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  disabled={submitting}
                  onClick={handleGenerate}
                  size="sm"
                  type="button"
                  variant="outline"
                >
                  Generate
                </Button>
                <Button
                  disabled={submitting || newPassword === ''}
                  onClick={() => {
                    void handleCopy();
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
                setNewPassword(event.target.value);
                setPasswordError(null);
                setSubmitError(null);
                setCopied(false);
                setCopyFeedback(null);
              }}
              ref={passwordInputRef}
              required
              type={showPassword ? 'text' : 'password'}
              value={newPassword}
            />
            <p className="text-xs text-muted-foreground">
              {`Must be ${PASSWORD_MIN_LENGTH}–${PASSWORD_MAX_LENGTH} characters. Copy before submitting; it will not be shown again.`}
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
              {submitting ? 'Resetting…' : 'Reset password'}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
