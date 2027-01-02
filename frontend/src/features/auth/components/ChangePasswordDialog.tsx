import {
  type FormEvent,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import {
  type AuthApi,
  authApi,
  CHANGE_PASSWORD_ERROR_MESSAGE,
  isAuthApiError,
  isUnauthenticatedAuthError,
} from '@/features/auth/auth-api';
import {
  PASSWORD_MAX_LENGTH,
  PASSWORD_MIN_LENGTH,
  validateCurrentPassword,
  validateNewPassword,
} from '@/features/auth/password-utils';
import { CloseIcon } from '@/features/console/components/Icons';
import { isAbortError } from '@/features/console/errors';
import { useDialogA11y } from '@/shared/hooks/useDialogA11y';
import { Button } from '@/UI/Base/button';
import { Label } from '@/UI/Base/label';
import { PasswordInput } from './PasswordInput';

export const PASSWORD_UPDATED_STATUS_MESSAGE =
  'Password updated. Other sessions have been signed out.';

export interface ChangePasswordDialogProps {
  open: boolean;
  onClose: () => void;
  onSuccess: (message: string) => void;
  api?: AuthApi;
}

export function ChangePasswordDialog({
  open,
  onClose,
  onSuccess,
  api = authApi,
}: ChangePasswordDialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const currentId = useId();
  const newId = useId();
  const confirmId = useId();
  const currentErrorId = useId();
  const newErrorId = useId();
  const confirmErrorId = useId();

  const dialogRef = useRef<HTMLDivElement | null>(null);
  const currentInputRef = useRef<HTMLInputElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const submittingRef = useRef(false);
  const mountedRef = useRef(true);

  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showCurrentPassword, setShowCurrentPassword] = useState(false);
  const [showNewPassword, setShowNewPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [currentError, setCurrentError] = useState<string | null>(null);
  const [newError, setNewError] = useState<string | null>(null);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const clearFormState = useCallback(() => {
    setCurrentPassword('');
    setNewPassword('');
    setConfirmPassword('');
    setShowCurrentPassword(false);
    setShowNewPassword(false);
    setShowConfirmPassword(false);
    setCurrentError(null);
    setNewError(null);
    setConfirmError(null);
    setSubmitError(null);
    setSubmitting(false);
    submittingRef.current = false;
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!open) {
      abortRef.current?.abort();
      abortRef.current = null;
      clearFormState();
    }
  }, [clearFormState, open]);

  const handleClose = useCallback(() => {
    if (submittingRef.current) return;
    clearFormState();
    onClose();
  }, [clearFormState, onClose]);

  useDialogA11y({
    open,
    pending: submitting,
    dialogRef,
    initialFocusRef: currentInputRef,
    onClose: handleClose,
  });

  if (!open) return null;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submittingRef.current) return;

    const nextCurrentError = validateCurrentPassword(currentPassword);
    let nextNewError = validateNewPassword(newPassword);
    if (
      nextCurrentError === null &&
      nextNewError === null &&
      newPassword === currentPassword
    ) {
      nextNewError =
        'New password must be different from your current password.';
    }
    const nextConfirmError =
      confirmPassword === ''
        ? 'Confirm your new password.'
        : confirmPassword !== newPassword
          ? 'New password and confirmation do not match.'
          : null;

    setCurrentError(nextCurrentError);
    setNewError(nextNewError);
    setConfirmError(nextConfirmError);
    setSubmitError(null);

    if (
      nextCurrentError !== null ||
      nextNewError !== null ||
      nextConfirmError !== null
    ) {
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      await api.changePassword(
        {
          current_password: currentPassword,
          new_password: newPassword,
        },
        controller.signal,
      );
      if (!mountedRef.current) return;
      if (abortRef.current === controller) abortRef.current = null;
      clearFormState();
      onSuccess(PASSWORD_UPDATED_STATUS_MESSAGE);
      onClose();
    } catch (error) {
      if (!mountedRef.current || isAbortError(error)) return;
      if (abortRef.current === controller) abortRef.current = null;
      submittingRef.current = false;
      setSubmitting(false);
      // Actual session expiry (401 not_authenticated) is handled globally by
      // AuthProvider -> /login; avoid flashing a raw error inside the dialog.
      if (isUnauthenticatedAuthError(error)) return;
      if (isAuthApiError(error)) {
        setSubmitError(error.message);
        return;
      }
      setSubmitError(CHANGE_PASSWORD_ERROR_MESSAGE);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        aria-label="Close change password overlay"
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
        data-change-password-dialog="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-lg font-semibold tracking-tight" id={titleId}>
              Change password
            </h2>
            <p
              className="text-xs leading-relaxed text-muted-foreground"
              id={descriptionId}
            >
              Your current browser stays signed in; all other sessions will be
              signed out.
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
            <Label htmlFor={currentId}>Current password</Label>
            <PasswordInput
              aria-describedby={
                currentError !== null ? currentErrorId : undefined
              }
              aria-invalid={currentError !== null}
              autoComplete="current-password"
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={submitting}
              id={currentId}
              name="current_password"
              onChange={(event) => {
                setCurrentPassword(event.target.value);
                setCurrentError(null);
                setSubmitError(null);
              }}
              onVisibleChange={setShowCurrentPassword}
              ref={currentInputRef}
              required
              value={currentPassword}
              visible={showCurrentPassword}
            />
            {currentError !== null && (
              <p
                className="text-xs text-destructive"
                id={currentErrorId}
                role="alert"
              >
                {currentError}
              </p>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor={newId}>New password</Label>
            <PasswordInput
              aria-describedby={newError !== null ? newErrorId : undefined}
              aria-invalid={newError !== null}
              autoComplete="new-password"
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={submitting}
              id={newId}
              maxLength={PASSWORD_MAX_LENGTH}
              minLength={PASSWORD_MIN_LENGTH}
              name="new_password"
              onChange={(event) => {
                setNewPassword(event.target.value);
                setNewError(null);
                setSubmitError(null);
              }}
              onVisibleChange={setShowNewPassword}
              required
              value={newPassword}
              visible={showNewPassword}
            />
            <p className="text-xs text-muted-foreground">
              {`Use ${PASSWORD_MIN_LENGTH}–${PASSWORD_MAX_LENGTH} characters, different from your current password.`}
            </p>
            {newError !== null && (
              <p
                className="text-xs text-destructive"
                id={newErrorId}
                role="alert"
              >
                {newError}
              </p>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor={confirmId}>Confirm new password</Label>
            <PasswordInput
              aria-describedby={
                confirmError !== null ? confirmErrorId : undefined
              }
              aria-invalid={confirmError !== null}
              autoComplete="new-password"
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={submitting}
              id={confirmId}
              name="confirm_password"
              onChange={(event) => {
                setConfirmPassword(event.target.value);
                setConfirmError(null);
                setSubmitError(null);
              }}
              onVisibleChange={setShowConfirmPassword}
              required
              value={confirmPassword}
              visible={showConfirmPassword}
            />
            {confirmError !== null && (
              <p
                className="text-xs text-destructive"
                id={confirmErrorId}
                role="alert"
              >
                {confirmError}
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
              {submitting ? 'Updating…' : 'Update password'}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
