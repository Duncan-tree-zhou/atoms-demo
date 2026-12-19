import { Navigate, Outlet, useLocation } from 'react-router';
import { AtomsMark } from '@/features/console/components/AtomsLogo';
import { RetryIcon } from '@/features/console/components/Icons';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import { useAuth } from '../AuthProvider';
import { loginPathFor } from '../next';
import { AuthSpinner } from './AuthSpinner';

export function AuthCheckingScreen() {
  return (
    <main className="flex min-h-dvh w-full items-center justify-center bg-background px-4 py-8">
      <title>Aether</title>
      <div
        aria-atomic="true"
        aria-live="polite"
        className="flex flex-col items-center gap-3 text-center"
        role="status"
      >
        <AuthSpinner className="size-7 text-primary" />
        <p className="text-sm text-muted-foreground">Checking your session…</p>
      </div>
    </main>
  );
}

export function AuthCheckErrorScreen({
  message,
  onRetry,
}: {
  message: string | null;
  onRetry: () => void;
}) {
  return (
    <main className="flex min-h-dvh w-full items-center justify-center bg-background px-4 py-8">
      <title>Aether</title>
      <div className="flex w-full max-w-sm flex-col items-stretch gap-4">
        <div className="flex justify-center">
          <AtomsMark className="size-9 text-primary" />
        </div>
        <Alert variant="destructive">
          <AlertTitle>Could not check your session</AlertTitle>
          <AlertDescription>{message ?? 'Please try again.'}</AlertDescription>
        </Alert>
        <Button
          className="self-start"
          onClick={onRetry}
          type="button"
          variant="outline"
        >
          <RetryIcon className="size-4" />
          Retry
        </Button>
      </div>
    </main>
  );
}

/** Route guard for console routes: resolves /me before rendering children. */
export function RequireAuth() {
  const auth = useAuth();
  const location = useLocation();

  if (auth.status === 'checking') return <AuthCheckingScreen />;
  if (auth.status === 'error') {
    return (
      <AuthCheckErrorScreen
        message={auth.errorMessage}
        onRetry={auth.retryCheck}
      />
    );
  }
  if (auth.status === 'unauthenticated') {
    if (auth.reason === 'signed_out') {
      return <Navigate replace to="/login" />;
    }
    return (
      <Navigate replace to={loginPathFor(location.pathname, location.search)} />
    );
  }
  return <Outlet />;
}
