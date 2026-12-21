import { type FormEvent, useEffect, useId, useRef, useState } from 'react';
import { Navigate, useLocation } from 'react-router';
import { AtomsWordmark } from '@/features/console/components/AtomsLogo';
import { Button } from '@/UI/Base/button';
import { Card } from '@/UI/Base/card';
import { Label } from '@/UI/Base/label';
import { useAuth } from '../AuthProvider';
import {
  type AuthUser,
  authApi,
  isAuthApiError,
  LOGIN_UNAVAILABLE_MESSAGE,
} from '../auth-api';
import { nextParamFromSearch } from '../next';
import { AuthCheckErrorScreen, AuthCheckingScreen } from './AuthGate';
import { AuthSpinner } from './AuthSpinner';

const SLOGAN = '好想法，值得一个真实的地址。';
const ENGLISH_COUNTER_LINE = 'Every idea deserves a real address.';
const SUPPORTING_COPY =
  '和 Aether 聊聊你想做的东西，它会一步步帮你把它变成可以访问的网站。';
const CAPABILITIES = [
  'Plan first',
  'Sandboxed agent',
  'Publish in a click',
] as const;

const inputClassName =
  'h-11 w-full min-w-0 rounded-md border border-input bg-background px-3 py-2 text-base text-foreground shadow-xs transition-shadow outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:transition-none disabled:cursor-not-allowed disabled:opacity-60 aria-invalid:border-destructive md:text-sm';

function LoginForm({ onSignedIn }: { onSignedIn: (user: AuthUser) => void }) {
  const id = useId();
  const usernameId = `${id}-username`;
  const passwordId = `${id}-password`;
  const headingId = `${id}-sign-in-heading`;
  const descriptionId = `${id}-sign-in-description`;
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pendingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const clearError = () => {
    if (error !== null) setError(null);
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
      setError(
        isAuthApiError(caught) ? caught.message : LOGIN_UNAVAILABLE_MESSAGE,
      );
      setPending(false);
      pendingRef.current = false;
    }
  };

  return (
    <main className="login-shell relative isolate flex min-h-dvh w-full min-w-0 flex-col text-foreground">
      <title>Sign in | Aether</title>
      <div className="relative z-10 mx-auto flex w-full max-w-[75rem] flex-1 flex-col justify-center px-6 py-7 sm:px-8 sm:py-10 lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(22rem,24.5rem)] lg:items-center lg:gap-16 lg:px-12 lg:py-12 xl:gap-20 xl:px-16">
        <div
          className="flex min-w-0 flex-col gap-7 sm:gap-8 lg:gap-11"
          data-login-hero="true"
        >
          <div className="flex items-center">
            <AtomsWordmark labelClassName="text-xl" markClassName="size-8" />
          </div>

          <div className="flex min-w-0 flex-col gap-4 sm:gap-5">
            <h1
              aria-label={SLOGAN}
              className="text-[2rem] leading-[1.18] font-semibold tracking-[-0.02em] text-foreground sm:text-[2.5rem] lg:text-[clamp(2.75rem,4.6vw,3.6rem)] lg:leading-[1.12]"
              lang="zh-Hans"
            >
              <span>
                {'好想法，'}
                <br className="hidden lg:inline" />
                {'值得'}
                <br className="lg:hidden" />
                {'一个真实的地址。'}
              </span>
            </h1>
            <div className="flex items-center gap-3">
              <span
                aria-hidden="true"
                className="login-accent h-px w-8 shrink-0"
              />
              <p className="text-sm font-medium tracking-[0.04em] text-foreground/75">
                {ENGLISH_COUNTER_LINE}
              </p>
            </div>
            <p
              className="max-w-[30rem] text-[0.9375rem] leading-[1.85] text-muted-foreground sm:text-base"
              lang="zh-Hans"
            >
              {SUPPORTING_COPY}
            </p>
          </div>

          <ul aria-label="Aether capabilities" className="flex flex-wrap gap-2">
            {CAPABILITIES.map((capability) => (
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
            <span>Aether · AI app builder console</span>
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
                Sign in to Aether
              </h2>
              <p
                className="text-sm leading-relaxed text-muted-foreground"
                id={descriptionId}
              >
                Use your Aether account to open the console.
              </p>
            </div>

            <form
              aria-busy={pending}
              className="flex min-w-0 flex-col gap-4"
              noValidate
              onSubmit={handleSubmit}
            >
              <div className="flex min-w-0 flex-col gap-1.5">
                <Label htmlFor={usernameId}>Username</Label>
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
                <Label htmlFor={passwordId}>Password</Label>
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

              {error !== null && (
                <div
                  className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm leading-relaxed wrap-break-word text-destructive"
                  role="alert"
                >
                  {error}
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
                    Signing in…
                  </>
                ) : (
                  'Sign in'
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
  const next = nextParamFromSearch(location.search);
  const {
    status,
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
  if (status === 'authenticated') {
    return <Navigate replace to={next} />;
  }
  return <LoginForm onSignedIn={signInSucceeded} />;
}
