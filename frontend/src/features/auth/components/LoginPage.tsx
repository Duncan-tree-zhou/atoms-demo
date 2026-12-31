import { cn } from 'cn';
import {
  type FormEvent,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import { Navigate, useLocation } from 'react-router';
import { AtomsWordmark } from '@/features/console/components/AtomsLogo';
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
import { AuthSpinner } from './AuthSpinner';

const inputClassName =
  'h-11 w-full min-w-0 rounded-md border border-input bg-background px-3 py-2 text-base text-foreground shadow-xs transition-shadow outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:transition-none disabled:cursor-not-allowed disabled:opacity-60 aria-invalid:border-destructive md:text-sm';

const localeOptionClassName =
  'inline-flex h-11 w-12 items-center justify-center rounded-full text-xs font-semibold tracking-[0.02em] transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background focus-visible:transition-none';

function LoginLanguageToggle({
  locale,
  onChange,
}: {
  locale: LoginLocale;
  onChange: (locale: LoginLocale) => void;
}) {
  const copy = LOGIN_COPY[locale];
  return (
    <fieldset
      aria-label={copy.languageSwitcherLabel}
      className="m-0 inline-flex shrink-0 items-center rounded-full border border-border bg-card/70 p-0.5 shadow-xs"
      data-login-locale-toggle="true"
    >
      <button
        aria-label={copy.zhOptionAriaLabel}
        aria-pressed={locale === 'zh'}
        className={cn(
          localeOptionClassName,
          locale === 'zh'
            ? 'bg-primary text-primary-foreground shadow-xs'
            : 'text-muted-foreground hover:bg-muted hover:text-foreground',
        )}
        onClick={() => onChange('zh')}
        type="button"
      >
        {copy.zhOptionText}
      </button>
      <button
        aria-label={copy.enOptionAriaLabel}
        aria-pressed={locale === 'en'}
        className={cn(
          localeOptionClassName,
          locale === 'en'
            ? 'bg-primary text-primary-foreground shadow-xs'
            : 'text-muted-foreground hover:bg-muted hover:text-foreground',
        )}
        onClick={() => onChange('en')}
        type="button"
      >
        {copy.enOptionText}
      </button>
    </fieldset>
  );
}

function useLoginDocumentMetadata(locale: LoginLocale): void {
  const copy = LOGIN_COPY[locale];
  useLayoutEffect(() => {
    const root = document.documentElement;
    const previousTitle = document.title;
    root.lang = copy.htmlLang;
    document.title = copy.title;
    return () => {
      // Only restore values that still belong to this mount/locale so a newer
      // login mount or console/Admin route title never gets clobbered.
      if (root.lang === copy.htmlLang) root.lang = 'en';
      if (document.title === copy.title) document.title = previousTitle;
    };
  }, [copy.htmlLang, copy.title]);
}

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
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<LoginError | null>(null);
  const pendingRef = useRef(false);
  const mountedRef = useRef(true);
  const copy = LOGIN_COPY[locale];
  const errorMessage = loginErrorMessage(error, locale);

  useLoginDocumentMetadata(locale);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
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
      onSignedIn(user);
    } catch (caught) {
      if (!mountedRef.current) return;
      setError(toLoginError(caught));
      setPending(false);
      pendingRef.current = false;
    }
  };

  const headlineLang = locale === 'zh' ? 'zh-Hans' : undefined;

  return (
    <main className="login-shell relative isolate flex min-h-dvh w-full min-w-0 flex-col text-foreground">
      <div className="relative z-10 mx-auto flex w-full max-w-[75rem] flex-1 flex-col justify-center px-6 py-7 sm:px-8 sm:py-10 lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(22rem,24.5rem)] lg:items-center lg:gap-16 lg:px-12 lg:py-12 xl:gap-20 xl:px-16">
        <div
          className="flex min-w-0 flex-col gap-7 sm:gap-8 lg:gap-11"
          data-login-hero="true"
        >
          <div className="flex items-center justify-between gap-4">
            <AtomsWordmark labelClassName="text-xl" markClassName="size-8" />
            <LoginLanguageToggle
              locale={locale}
              onChange={handleLocaleChange}
            />
          </div>

          <div className="flex min-w-0 flex-col gap-4 sm:gap-5">
            <h1
              aria-label={copy.headline}
              className="text-[2rem] leading-[1.18] font-semibold tracking-[-0.02em] text-balance text-foreground sm:text-[2.5rem] lg:text-[clamp(2.75rem,4.6vw,3.6rem)] lg:leading-[1.12]"
              lang={headlineLang}
            >
              <span>
                {locale === 'zh' ? (
                  <>
                    {'好想法，'}
                    <br className="hidden lg:inline" />
                    {'值得'}
                    <br className="lg:hidden" />
                    {'一个真实的地址。'}
                  </>
                ) : (
                  <>
                    {'Every idea deserves '}
                    <br />
                    {'a real address.'}
                  </>
                )}
              </span>
            </h1>
            {copy.showCounterLine ? (
              <div className="flex items-center gap-3">
                <span
                  aria-hidden="true"
                  className="login-accent h-px w-8 shrink-0"
                />
                <p className="text-sm font-medium tracking-[0.04em] text-foreground/75">
                  {copy.counterLine}
                </p>
              </div>
            ) : (
              <div aria-hidden="true" className="flex items-center">
                <span className="login-accent h-px w-8 shrink-0" />
              </div>
            )}
            <p
              className="max-w-[30rem] text-[0.9375rem] leading-[1.85] text-muted-foreground sm:text-base"
              lang={headlineLang}
            >
              {copy.supportingCopy}
            </p>
          </div>

          <ul
            aria-label={copy.capabilitiesAriaLabel}
            className="flex flex-wrap gap-2"
          >
            {copy.capabilities.map((capability) => (
              <li
                className="inline-flex items-center gap-2 rounded-full border border-border bg-card/70 px-3 py-1.5 text-xs font-medium tracking-[0.01em] text-foreground/80 shadow-xs"
                key={capability}
              >
                <span
                  aria-hidden="true"
                  className="login-accent size-1.5 shrink-0 rounded-full"
                />
                {capability}
              </li>
            ))}
          </ul>

          <div
            className="hidden items-center gap-2.5 border-t border-border/70 pt-5 text-xs tracking-[0.02em] text-muted-foreground lg:flex"
            data-login-footer="true"
          >
            <span
              aria-hidden="true"
              className="login-accent size-1.5 rounded-full"
            />
            <span>{copy.footer}</span>
          </div>
        </div>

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
                  className={inputClassName}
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
                <input
                  aria-invalid={error !== null ? true : undefined}
                  autoComplete="current-password"
                  className={inputClassName}
                  disabled={pending}
                  id={passwordId}
                  name="password"
                  onChange={(event) => {
                    setPassword(event.target.value);
                    clearError();
                  }}
                  required
                  type="password"
                  value={password}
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
          </Card>
        </section>
      </div>
    </main>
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
