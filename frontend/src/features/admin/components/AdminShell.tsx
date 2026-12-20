import {
  type ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react';
import { Link } from 'react-router';
import { useAuth } from '@/features/auth/AuthProvider';
import {
  authApi,
  isAuthApiError,
  LOGOUT_ERROR_MESSAGE,
} from '@/features/auth/auth-api';
import { AccountControls } from '@/features/console/components/AccountControls';
import { AtomsWordmark } from '@/features/console/components/AtomsLogo';

export type AdminNavSection = 'admin' | 'config';

const navLinkClassName =
  'rounded-md px-2.5 py-1.5 text-sm font-medium text-muted-foreground outline-none transition-colors hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/60 aria-[current=page]:bg-muted aria-[current=page]:text-foreground';

export function AdminShell({
  active,
  children,
}: {
  active: AdminNavSection;
  children: ReactNode;
}) {
  const auth = useAuth();
  const { signOutSucceeded } = auth;
  const username = auth.user?.username ?? '';
  const [signOutPending, setSignOutPending] = useState(false);
  const [signOutError, setSignOutError] = useState<string | null>(null);
  const signOutPendingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const handleSignOut = useCallback(async () => {
    if (signOutPendingRef.current) return;
    signOutPendingRef.current = true;
    setSignOutPending(true);
    setSignOutError(null);
    try {
      await authApi.logout();
      if (!mountedRef.current) return;
      signOutPendingRef.current = false;
      setSignOutPending(false);
      signOutSucceeded();
    } catch (error) {
      if (!mountedRef.current) return;
      signOutPendingRef.current = false;
      setSignOutPending(false);
      setSignOutError(
        isAuthApiError(error) ? error.message : LOGOUT_ERROR_MESSAGE,
      );
    }
  }, [signOutSucceeded]);

  return (
    <div className="flex min-h-dvh w-full min-w-0 flex-col bg-background text-foreground">
      <header className="border-b border-border bg-background">
        <div className="mx-auto flex w-full max-w-6xl min-w-0 flex-wrap items-center justify-between gap-2 px-4 py-2">
          <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
            <AtomsWordmark markClassName="size-6" />
            <nav aria-label="Primary" className="flex items-center gap-1">
              <Link className={navLinkClassName} to="/">
                Chat console
              </Link>
              <Link
                aria-current={
                  active === 'admin' || active === 'config' ? 'page' : undefined
                }
                className={navLinkClassName}
                to="/admin"
              >
                Admin console
              </Link>
            </nav>
          </div>
          <div className="flex max-w-full min-w-0 flex-wrap items-center justify-end gap-2">
            <AccountControls
              error={signOutError}
              onSignOut={() => {
                void handleSignOut();
              }}
              pending={signOutPending}
              username={username}
              variant="header"
            />
          </div>
        </div>
      </header>
      <main className="mx-auto flex min-h-0 w-full max-w-6xl min-w-0 flex-1 flex-col gap-6 px-4 py-6">
        {children}
      </main>
    </div>
  );
}
