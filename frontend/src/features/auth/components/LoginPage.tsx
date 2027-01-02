import { type FormEvent, useEffect, useId, useRef, useState } from 'react';
import { Link, Navigate, useLocation } from 'react-router';
import { Button } from '@/UI/Base/button';
import { Card } from '@/UI/Base/card';
import { Label } from '@/UI/Base/label';
import { useAuth } from '../AuthProvider';
import { type AuthUser, authApi } from '../auth-api';
import {
  LOGIN_COPY,
  type LoginError,
  type LoginLocale,
  loginErrorMessage,
  readStoredLoginLocale,
  toLoginError,
  writeStoredLoginLocale,
} from '../login-i18n';
import { nextParamForRoleFromSearch } from '../next';
import { AuthCheckErrorScreen, AuthCheckingScreen } from './AuthGate';
import {
  AuthPageShell,
  authInputClassName,
  useAuthDocumentMetadata,
} from './AuthPageLayout';
import { AuthSpinner } from './AuthSpinner';
import { PasswordInput } from './PasswordInput';

function LoginForm({ onSignedIn }: { onSignedIn: (user: AuthUser) => void }) {
  const id = useId();
  const usernameId = `${id}-username`;
  const passwordId = `${id}-password`;
  const headingId = `${id}-sign-in-heading`;
  const descriptionId = `${id}-sign-in-description`;
  const [locale, setLocale] = useState<LoginLocale>(() =>
    readStoredLoginLocale(),
  );
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<LoginError | null>(null);
  const [inviteRegistrationEnabled, setInviteRegistrationEnabled] =
    useState(false);
  const [inviteRequestsEnabled, setInviteRequestsEnabled] = useState(false);
  const pendingRef = useRef(false);
  const mountedRef = useRef(true);
  const copy = LOGIN_COPY[locale];
  const errorMessage = loginErrorMessage(error, locale);

  useAuthDocumentMetadata(copy.htmlLang, copy.title);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void authApi.getRegistrationConfig(controller.signal).then(
      (config) => {
        if (!mountedRef.current || controller.signal.aborted) return;
        const inviteOnly = config.mode === 'invite_only';
        setInviteRegistrationEnabled(inviteOnly);
        setInviteRequestsEnabled(config.invite_requests_enabled ?? inviteOnly);
      },
      () => {
        if (!mountedRef.current || controller.signal.aborted) return;
        setInviteRegistrationEnabled(false);
        setInviteRequestsEnabled(false);
      },
    );
    return () => {
      controller.abort();
    };
  }, []);

  const clearError = () => {
    if (error !== null) setError(null);
  };

  const handleLocaleChange = (nextLocale: LoginLocale) => {
    setLocale(nextLocale);
    writeStoredLoginLocale(nextLocale);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pendingRef.current) return;
    pendingRef.current = true;
    setPending(true);
    setError(null);
    try {
      const user = await authApi.login({ username, password });
      if (!mountedRef.current) return;
      setPassword('');
      setShowPassword(false);
      onSignedIn(user);
    } catch (caught) {
      if (!mountedRef.current) return;
      setError(toLoginError(caught));
      setPending(false);
      pendingRef.current = false;
    }
  };

  return (
    <AuthPageShell locale={locale} onLocaleChange={handleLocaleChange}>
      <section
        aria-describedby={descriptionId}
        aria-labelledby={headingId}
        className="mt-9 w-full max-w-[25rem] min-w-0 lg:mt-0 lg:max-w-none"
        data-login-card="true"
      >
        <Card className="login-card w-full gap-5 rounded-2xl border border-border bg-card p-6 ring-1 ring-foreground/5 sm:gap-6 sm:p-8">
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
            className="flex min-w-0 flex-col gap-4"
            noValidate
            onSubmit={handleSubmit}
          >
            <div className="flex min-w-0 flex-col gap-1.5">
              <Label htmlFor={usernameId}>{copy.usernameLabel}</Label>
              <input
                aria-invalid={error !== null ? true : undefined}
                autoCapitalize="none"
                autoComplete="username"
                autoCorrect="off"
                className={authInputClassName}
                disabled={pending}
                id={usernameId}
                name="username"
                onChange={(event) => {
                  setUsername(event.target.value);
                  clearError();
                }}
                required
                spellCheck={false}
                type="text"
                value={username}
              />
            </div>

            <div className="flex min-w-0 flex-col gap-1.5">
              <Label htmlFor={passwordId}>{copy.passwordLabel}</Label>
              <PasswordInput
                aria-invalid={error !== null ? true : undefined}
                autoComplete="current-password"
                className={authInputClassName}
                disabled={pending}
                hideLabel={copy.hidePasswordLabel}
                id={passwordId}
                name="password"
                onChange={(event) => {
                  setPassword(event.target.value);
                  clearError();
                }}
                onVisibleChange={setShowPassword}
                required
                showLabel={copy.showPasswordLabel}
                value={password}
                visible={showPassword}
              />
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
              className="h-11 w-full focus-visible:transition-none"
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

          {(inviteRegistrationEnabled || inviteRequestsEnabled) && (
            <div
              className="flex flex-col gap-2 border-t border-border/70 pt-4 text-center text-sm text-muted-foreground"
              data-login-register-cta="true"
            >
              {inviteRegistrationEnabled && (
                <p>
                  {`${copy.registerPrompt} `}
                  <Link
                    className="font-medium text-primary underline-offset-4 outline-none hover:underline focus-visible:rounded-xs focus-visible:ring-2 focus-visible:ring-ring"
                    to="/register"
                  >
                    {copy.registerLinkText}
                  </Link>
                </p>
              )}
              {inviteRequestsEnabled && (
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
          )}
        </Card>
      </section>
    </AuthPageShell>
  );
}

export function LoginPage() {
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
  return <LoginForm onSignedIn={signInSucceeded} />;
}
