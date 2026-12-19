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

const inputClassName =
  'h-9 w-full min-w-0 rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground shadow-xs transition-shadow outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60 aria-invalid:border-destructive';

function LoginForm({ onSignedIn }: { onSignedIn: (user: AuthUser) => void }) {
  const id = useId();
  const usernameId = `${id}-username`;
  const passwordId = `${id}-password`;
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
    <main className="flex min-h-dvh w-full min-w-0 items-center justify-center bg-muted/30 px-4 py-8">
      <title>Sign in | Aether</title>
      <Card className="w-full max-w-sm gap-5 p-6 sm:p-8">
        <div className="flex flex-col items-center gap-2 text-center">
          <AtomsWordmark markClassName="size-8" />
          <h1 className="text-xl font-semibold tracking-tight">
            Sign in to Aether
          </h1>
          <p className="text-sm text-muted-foreground">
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
            className="w-full"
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
