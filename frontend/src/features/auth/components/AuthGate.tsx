import { Link, Navigate, Outlet, useLocation } from 'react-router';
import { AtomsMark } from '@/features/console/components/AtomsLogo';
import { RetryIcon } from '@/features/console/components/Icons';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button, buttonVariants } from '@/UI/Base/button';
import { Card } from '@/UI/Base/card';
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

export function AdminForbiddenScreen() {
  return (
    <main
      className="flex min-h-dvh w-full min-w-0 items-center justify-center bg-background px-4 py-8 text-foreground"
      data-admin-forbidden="true"
    >
      <title>Access denied | Aether</title>
      <Card className="flex w-full max-w-md min-w-0 flex-col items-start gap-4 rounded-2xl border border-border bg-card p-6 shadow-xs sm:p-8">
        <div className="flex items-center gap-3">
          <AtomsMark className="size-8 shrink-0 text-primary" />
          <span className="inline-flex items-center rounded-full border border-destructive/30 bg-destructive/10 px-2.5 py-0.5 text-xs font-medium text-destructive">
            403 Unauthorized
          </span>
        </div>
        <div className="flex min-w-0 flex-col gap-1.5">
          <h1 className="text-xl font-semibold tracking-tight text-card-foreground">
            Admin access required
          </h1>
          <p className="text-sm leading-relaxed text-muted-foreground">
            Your account does not have permission to view the Admin console.
          </p>
        </div>
        <Link
          className={buttonVariants({
            variant: 'default',
            className: 'focus-visible:ring-2 focus-visible:ring-ring/60',
          })}
          to="/"
        >
          Back to workspace
        </Link>
      </Card>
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

/**
 * Route guard for `/admin/*`: verifies `user.role === 'admin'` before rendering
 * any Admin Console component so non-admins see a clean 403 Unauthorized screen
 * with zero admin data flash and zero `/api/admin/*` or `/api/usage/*` calls.
 */
export function RequireAdmin() {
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
  if (auth.status === 'unauthenticated' || auth.user === null) {
    if (auth.reason === 'signed_out') {
      return <Navigate replace to="/login" />;
    }
    return (
      <Navigate replace to={loginPathFor(location.pathname, location.search)} />
    );
  }
  if (auth.user.role !== 'admin') {
    return <AdminForbiddenScreen />;
  }
  return <Outlet />;
}
