import { type FormEvent, useEffect, useId, useRef, useState } from 'react';
import { Link, Navigate, useLocation } from 'react-router';
import { Button, buttonVariants } from '@/UI/Base/button';
import { Card } from '@/UI/Base/card';
import { Label } from '@/UI/Base/label';
import { useAuth } from '../AuthProvider';
import { type AuthUser, authApi, type RegistrationMode } from '../auth-api';
import {
  LOGIN_COPY,
  type LoginLocale,
  REGISTER_COPY,
  type RegisterError,
  readStoredLoginLocale,
  registerErrorMessage,
  toRegisterError,
  writeStoredLoginLocale,
} from '../login-i18n';
import { nextParamForRoleFromSearch } from '../next';
import {
  ADMIN_USERNAME_PATTERN,
  codePointLength,
  normalizeAdminUsername,
  PASSWORD_MAX_LENGTH,
  PASSWORD_MIN_LENGTH,
} from '../password-utils';
import { AuthCheckErrorScreen, AuthCheckingScreen } from './AuthGate';
import {
  AuthPageShell,
  authInputClassName,
  useAuthDocumentMetadata,
} from './AuthPageLayout';
import { AuthSpinner } from './AuthSpinner';
import { PasswordInput } from './PasswordInput';

type FieldValidationKey =
  | 'invite_required'
  | 'invite_invalid'
  | 'username_required'
  | 'username_invalid'
  | 'password_blank'
  | 'password_length'
  | 'confirm_mismatch';

interface RegisterFieldErrors {
  inviteCode: FieldValidationKey | null;
  username: FieldValidationKey | null;
  password: FieldValidationKey | null;
  confirmPassword: FieldValidationKey | null;
}

const EMPTY_FIELD_ERRORS: RegisterFieldErrors = {
  inviteCode: null,
  username: null,
  password: null,
  confirmPassword: null,
};

function hasAsciiControlChars(value: string): boolean {
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (code !== undefined && (code < 0x20 || code === 0x7f)) return true;
  }
  return false;
}

function inviteParamFromSearch(search: string): string {
  const raw = new URLSearchParams(search).get('invite');
  if (raw === null) return '';
  return raw.trim();
}

function fieldErrorText(
  key: FieldValidationKey | null,
  locale: LoginLocale,
): string | null {
  if (key === null) return null;
  const copy = REGISTER_COPY[locale];
  switch (key) {
    case 'invite_required':
      return copy.validationInviteRequired;
    case 'invite_invalid':
      return copy.validationInviteInvalid;
    case 'username_required':
      return copy.validationUsernameRequired;
    case 'username_invalid':
      return copy.validationUsernameInvalid;
    case 'password_blank':
      return copy.validationPasswordBlank;
    case 'password_length':
      return copy.validationPasswordLength;
    case 'confirm_mismatch':
      return copy.validationConfirmMismatch;
  }
}

function validateRegisterForm(values: {
  inviteCode: string;
  username: string;
  password: string;
  confirmPassword: string;
}): RegisterFieldErrors {
  const trimmedInvite = values.inviteCode.trim();
  let inviteCode: FieldValidationKey | null = null;
  if (trimmedInvite === '') {
    inviteCode = 'invite_required';
  } else if (
    codePointLength(trimmedInvite) > 64 ||
    hasAsciiControlChars(trimmedInvite)
  ) {
    inviteCode = 'invite_invalid';
  }

  const normalizedUsername = normalizeAdminUsername(values.username);
  let username: FieldValidationKey | null = null;
  if (normalizedUsername === '') {
    username = 'username_required';
  } else if (!ADMIN_USERNAME_PATTERN.test(normalizedUsername)) {
    username = 'username_invalid';
  }

  let password: FieldValidationKey | null = null;
  if (values.password === '' || values.password.trim() === '') {
    password = 'password_blank';
  } else {
    const len = codePointLength(values.password);
    if (len < PASSWORD_MIN_LENGTH || len > PASSWORD_MAX_LENGTH) {
      password = 'password_length';
    }
  }

  let confirmPassword: FieldValidationKey | null = null;
  if (values.confirmPassword !== values.password) {
    confirmPassword = 'confirm_mismatch';
  }

  return { inviteCode, username, password, confirmPassword };
}

function RegisterForm({
  initialInviteCode,
  onRegistered,
}: {
  initialInviteCode: string;
  onRegistered: (user: AuthUser) => void;
}) {
  const id = useId();
  const inviteId = `${id}-invite`;
  const inviteErrorId = `${id}-invite-error`;
  const usernameId = `${id}-username`;
  const usernameErrorId = `${id}-username-error`;
  const passwordId = `${id}-password`;
  const passwordErrorId = `${id}-password-error`;
  const confirmId = `${id}-confirm`;
  const confirmErrorId = `${id}-confirm-error`;
  const headingId = `${id}-register-heading`;
  const descriptionId = `${id}-register-description`;

  const [locale, setLocale] = useState<LoginLocale>(() =>
    readStoredLoginLocale(),
  );
  const [registrationMode, setRegistrationMode] = useState<
    RegistrationMode | 'checking'
  >('checking');
  const [inviteRequestsEnabled, setInviteRequestsEnabled] = useState(true);
  const [inviteCode, setInviteCode] = useState(initialInviteCode);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [fieldErrors, setFieldErrors] =
    useState<RegisterFieldErrors>(EMPTY_FIELD_ERRORS);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<RegisterError | null>(null);

  const pendingRef = useRef(false);
  const mountedRef = useRef(true);
  const submitAbortRef = useRef<AbortController | null>(null);

  const copy = REGISTER_COPY[locale];
  const loginCopy = LOGIN_COPY[locale];
  const errorMessage = registerErrorMessage(error, locale);

  useAuthDocumentMetadata(copy.htmlLang, copy.title);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      submitAbortRef.current?.abort();
      submitAbortRef.current = null;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void authApi.getRegistrationConfig(controller.signal).then(
      (config) => {
        if (!mountedRef.current || controller.signal.aborted) return;
        setRegistrationMode(config.mode);
        setInviteRequestsEnabled(
          config.invite_requests_enabled ?? config.mode === 'invite_only',
        );
      },
      () => {
        if (!mountedRef.current || controller.signal.aborted) return;
        // If config discovery transiently fails, keep the form accessible;
        // POST /api/auth/register remains authoritative server-side.
        setRegistrationMode('invite_only');
        setInviteRequestsEnabled(true);
      },
    );
    return () => {
      controller.abort();
    };
  }, []);

  const handleLocaleChange = (nextLocale: LoginLocale) => {
    setLocale(nextLocale);
    writeStoredLoginLocale(nextLocale);
  };

  const clearServerError = () => {
    if (error !== null) setError(null);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pendingRef.current) return;

    const validation = validateRegisterForm({
      inviteCode,
      username,
      password,
      confirmPassword,
    });
    setFieldErrors(validation);
    setError(null);
    if (
      validation.inviteCode !== null ||
      validation.username !== null ||
      validation.password !== null ||
      validation.confirmPassword !== null
    ) {
      return;
    }

    pendingRef.current = true;
    setPending(true);
    submitAbortRef.current?.abort();
    const controller = new AbortController();
    submitAbortRef.current = controller;

    try {
      const user = await authApi.register(
        {
          username: normalizeAdminUsername(username),
          password,
          invite_code: inviteCode.trim(),
        },
        controller.signal,
      );
      if (!mountedRef.current) return;
      if (submitAbortRef.current === controller) submitAbortRef.current = null;
      setPassword('');
      setConfirmPassword('');
      setShowPassword(false);
      setShowConfirmPassword(false);
      onRegistered(user);
    } catch (caught) {
      if (!mountedRef.current || controller.signal.aborted) return;
      if (submitAbortRef.current === controller) submitAbortRef.current = null;
      const mapped = toRegisterError(caught);
      setError(mapped);
      if (mapped.kind === 'registration_disabled') {
        setRegistrationMode('disabled');
      }
      setPending(false);
      pendingRef.current = false;
    }
  };

  const normalizedUsernamePreview = normalizeAdminUsername(username);
  const showUsernamePreview =
    username.trim() !== '' && normalizedUsernamePreview !== username;

  const inviteErr = fieldErrorText(fieldErrors.inviteCode, locale);
  const usernameErr = fieldErrorText(fieldErrors.username, locale);
  const passwordErr = fieldErrorText(fieldErrors.password, locale);
  const confirmErr = fieldErrorText(fieldErrors.confirmPassword, locale);

  return (
    <AuthPageShell locale={locale} onLocaleChange={handleLocaleChange}>
      <section
        aria-describedby={
          registrationMode === 'checking' ? undefined : descriptionId
        }
        aria-label={
          registrationMode === 'checking' ? copy.cardHeading : undefined
        }
        aria-labelledby={
          registrationMode === 'checking' ? undefined : headingId
        }
        className="mt-9 w-full max-w-[25rem] min-w-0 lg:mt-0 lg:max-w-none"
        data-register-card="true"
      >
        <Card className="login-card w-full gap-5 rounded-2xl border border-border bg-card p-6 ring-1 ring-foreground/5 sm:gap-6 sm:p-8">
          {registrationMode === 'checking' ? (
            <div
              aria-live="polite"
              className="flex flex-col items-center gap-3 py-8 text-center"
              role="status"
            >
              <AuthSpinner className="size-6 text-primary" />
              <p className="text-sm text-muted-foreground">
                {copy.checkingConfigLabel}
              </p>
            </div>
          ) : registrationMode === 'disabled' ? (
            <div
              className="flex min-w-0 flex-col gap-4"
              data-registration-disabled="true"
            >
              <div className="flex flex-col gap-2">
                <span
                  aria-hidden="true"
                  className="login-accent h-1 w-7 rounded-full"
                />
                <h2
                  className="text-2xl font-semibold tracking-tight text-card-foreground"
                  id={headingId}
                >
                  {copy.disabledHeading}
                </h2>
                <p
                  className="text-sm leading-relaxed text-muted-foreground"
                  id={descriptionId}
                >
                  {copy.disabledDescription}
                </p>
              </div>

              {errorMessage !== null && (
                <div
                  className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm leading-relaxed wrap-break-word text-destructive"
                  role="alert"
                >
                  {errorMessage}
                </div>
              )}

              <Link
                className={buttonVariants({
                  variant: 'default',
                  size: 'lg',
                  className: 'h-11 w-full focus-visible:transition-none',
                })}
                to="/login"
              >
                {copy.backToLoginText}
              </Link>
            </div>
          ) : (
            <>
              <div className="flex flex-col gap-2">
                <span
                  aria-hidden="true"
                  className="login-accent h-1 w-7 rounded-full"
                />
                <h2
                  className="text-2xl font-semibold tracking-tight text-card-foreground"
                  id={headingId}
                >
                  {copy.cardHeading}
                </h2>
                <p
                  className="text-sm leading-relaxed text-muted-foreground"
                  id={descriptionId}
                >
                  {copy.cardDescription}
                </p>
              </div>

              <form
                aria-busy={pending}
                className="flex min-w-0 flex-col gap-3.5"
                noValidate
                onSubmit={handleSubmit}
              >
                <div className="flex min-w-0 flex-col gap-1.5">
                  <Label htmlFor={inviteId}>{copy.inviteCodeLabel}</Label>
                  <input
                    aria-describedby={
                      inviteErr !== null ? inviteErrorId : undefined
                    }
                    aria-invalid={
                      inviteErr !== null ||
                      error?.kind === 'invalid_invite_code'
                        ? true
                        : undefined
                    }
                    autoCapitalize="characters"
                    autoComplete="off"
                    autoCorrect="off"
                    className={`${authInputClassName} font-mono`}
                    disabled={pending}
                    id={inviteId}
                    maxLength={64}
                    name="invite_code"
                    onChange={(event) => {
                      setInviteCode(event.target.value);
                      if (fieldErrors.inviteCode !== null) {
                        setFieldErrors((prev) => ({
                          ...prev,
                          inviteCode: null,
                        }));
                      }
                      clearServerError();
                    }}
                    required
                    spellCheck={false}
                    type="text"
                    value={inviteCode}
                  />
                  <p className="text-xs text-muted-foreground">
                    {copy.inviteCodeHint}
                  </p>
                  {inviteErr !== null && (
                    <p
                      className="text-xs text-destructive"
                      id={inviteErrorId}
                      role="alert"
                    >
                      {inviteErr}
                    </p>
                  )}
                </div>

                <div className="flex min-w-0 flex-col gap-1.5">
                  <Label htmlFor={usernameId}>{copy.usernameLabel}</Label>
                  <input
                    aria-describedby={
                      usernameErr !== null ? usernameErrorId : undefined
                    }
                    aria-invalid={
                      usernameErr !== null ||
                      error?.kind === 'username_already_exists'
                        ? true
                        : undefined
                    }
                    autoCapitalize="none"
                    autoComplete="username"
                    autoCorrect="off"
                    className={authInputClassName}
                    disabled={pending}
                    id={usernameId}
                    maxLength={64}
                    name="username"
                    onChange={(event) => {
                      setUsername(event.target.value);
                      if (fieldErrors.username !== null) {
                        setFieldErrors((prev) => ({ ...prev, username: null }));
                      }
                      clearServerError();
                    }}
                    required
                    spellCheck={false}
                    type="text"
                    value={username}
                  />
                  <p className="text-xs text-muted-foreground">
                    {showUsernamePreview
                      ? `${copy.usernameSavedAs(normalizedUsernamePreview)} ${copy.usernameHint}`
                      : copy.usernameHint}
                  </p>
                  {usernameErr !== null && (
                    <p
                      className="text-xs text-destructive"
                      id={usernameErrorId}
                      role="alert"
                    >
                      {usernameErr}
                    </p>
                  )}
                </div>

                <div className="flex min-w-0 flex-col gap-1.5">
                  <Label htmlFor={passwordId}>{copy.passwordLabel}</Label>
                  <PasswordInput
                    aria-describedby={
                      passwordErr !== null ? passwordErrorId : undefined
                    }
                    aria-invalid={passwordErr !== null ? true : undefined}
                    autoComplete="new-password"
                    className={authInputClassName}
                    disabled={pending}
                    hideLabel={loginCopy.hidePasswordLabel}
                    id={passwordId}
                    maxLength={PASSWORD_MAX_LENGTH}
                    minLength={PASSWORD_MIN_LENGTH}
                    name="password"
                    onChange={(event) => {
                      setPassword(event.target.value);
                      if (fieldErrors.password !== null) {
                        setFieldErrors((prev) => ({ ...prev, password: null }));
                      }
                      clearServerError();
                    }}
                    onVisibleChange={setShowPassword}
                    required
                    showLabel={loginCopy.showPasswordLabel}
                    value={password}
                    visible={showPassword}
                  />
                  <p className="text-xs text-muted-foreground">
                    {copy.passwordHint}
                  </p>
                  {passwordErr !== null && (
                    <p
                      className="text-xs text-destructive"
                      id={passwordErrorId}
                      role="alert"
                    >
                      {passwordErr}
                    </p>
                  )}
                </div>

                <div className="flex min-w-0 flex-col gap-1.5">
                  <Label htmlFor={confirmId}>{copy.confirmPasswordLabel}</Label>
                  <PasswordInput
                    aria-describedby={
                      confirmErr !== null ? confirmErrorId : undefined
                    }
                    aria-invalid={confirmErr !== null ? true : undefined}
                    autoComplete="new-password"
                    className={authInputClassName}
                    disabled={pending}
                    hideLabel={loginCopy.hidePasswordLabel}
                    id={confirmId}
                    maxLength={PASSWORD_MAX_LENGTH}
                    name="confirm_password"
                    onChange={(event) => {
                      setConfirmPassword(event.target.value);
                      if (fieldErrors.confirmPassword !== null) {
                        setFieldErrors((prev) => ({
                          ...prev,
                          confirmPassword: null,
                        }));
                      }
                      clearServerError();
                    }}
                    onVisibleChange={setShowConfirmPassword}
                    required
                    showLabel={loginCopy.showPasswordLabel}
                    value={confirmPassword}
                    visible={showConfirmPassword}
                  />
                  {confirmErr !== null && (
                    <p
                      className="text-xs text-destructive"
                      id={confirmErrorId}
                      role="alert"
                    >
                      {confirmErr}
                    </p>
                  )}
                </div>

                {errorMessage !== null && (
                  <div
                    className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm leading-relaxed wrap-break-word text-destructive"
                    role="alert"
                  >
                    {errorMessage}
                  </div>
                )}

                <Button
                  aria-busy={pending}
                  className="mt-1 h-11 w-full focus-visible:transition-none"
                  disabled={pending}
                  size="lg"
                  type="submit"
                >
                  {pending ? (
                    <>
                      <AuthSpinner className="size-4" />
                      {copy.submittingLabel}
                    </>
                  ) : (
                    copy.submitLabel
                  )}
                </Button>
              </form>

              <div className="flex flex-col gap-2 border-t border-border/70 pt-4 text-center text-sm text-muted-foreground">
                <p>
                  {`${copy.signInPrompt} `}
                  <Link
                    className="font-medium text-primary underline-offset-4 outline-none hover:underline focus-visible:rounded-xs focus-visible:ring-2 focus-visible:ring-ring"
                    to="/login"
                  >
                    {copy.signInLinkText}
                  </Link>
                </p>
                {registrationMode === 'invite_only' &&
                  inviteRequestsEnabled && (
                    <p className="text-xs text-muted-foreground">
                      {`${copy.requestInvitePrompt} `}
                      <Link
                        className="font-medium text-foreground/80 underline-offset-4 outline-none hover:text-foreground hover:underline focus-visible:rounded-xs focus-visible:ring-2 focus-visible:ring-ring"
                        to="/request-invite"
                      >
                        {copy.requestInviteLinkText}
                      </Link>
                    </p>
                  )}
              </div>
            </>
          )}
        </Card>
      </section>
    </AuthPageShell>
  );
}

export function RegisterPage() {
  const auth = useAuth();
  const location = useLocation();
  const {
    status,
    user,
    reason,
    errorMessage,
    retryCheck,
    signInSucceeded,
    clearSignedOutReason,
  } = auth;

  useEffect(() => {
    if (status === 'unauthenticated' && reason === 'signed_out') {
      clearSignedOutReason();
    }
  }, [status, reason, clearSignedOutReason]);

  if (status === 'checking') return <AuthCheckingScreen />;
  if (status === 'error') {
    return <AuthCheckErrorScreen message={errorMessage} onRetry={retryCheck} />;
  }
  if (status === 'authenticated' && user !== null) {
    return (
      <Navigate
        replace
        to={nextParamForRoleFromSearch(location.search, user.role)}
      />
    );
  }
  return (
    <RegisterForm
      initialInviteCode={inviteParamFromSearch(location.search)}
      onRegistered={signInSucceeded}
    />
  );
}
