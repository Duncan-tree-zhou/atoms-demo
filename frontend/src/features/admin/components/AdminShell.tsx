import { cn } from 'cn';
import {
  type KeyboardEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react';
import { Link, useNavigate } from 'react-router';
import { useAuth } from '@/features/auth/AuthProvider';
import {
  authApi,
  isAuthApiError,
  LOGOUT_ERROR_MESSAGE,
} from '@/features/auth/auth-api';
import { ChangePasswordDialog } from '@/features/auth/components/ChangePasswordDialog';
import { AccountControls } from '@/features/console/components/AccountControls';
import { AtomsWordmark } from '@/features/console/components/AtomsLogo';
import { CloseIcon } from '@/features/console/components/Icons';
import { Button } from '@/UI/Base/button';

export type AdminSectionTab = 'overview' | 'sessions' | 'users' | 'invites';

const ADMIN_TABS: readonly {
  id: AdminSectionTab;
  label: string;
  mobileLabel: string;
  to: string;
  panelId: string;
}[] = [
  {
    id: 'overview',
    label: 'Overview & Usage',
    mobileLabel: 'Overview',
    to: '/admin',
    panelId: 'admin-panel-overview',
  },
  {
    id: 'sessions',
    label: 'All Sessions',
    mobileLabel: 'Sessions',
    to: '/admin/sessions',
    panelId: 'admin-panel-sessions',
  },
  {
    id: 'users',
    label: 'Users',
    mobileLabel: 'Users',
    to: '/admin/users',
    panelId: 'admin-panel-users',
  },
  {
    id: 'invites',
    label: 'Invites',
    mobileLabel: 'Invites',
    to: '/admin/invites',
    panelId: 'admin-panel-invites',
  },
];

export function adminPanelIdFor(tab: AdminSectionTab): string {
  return (
    ADMIN_TABS.find((item) => item.id === tab)?.panelId ??
    'admin-panel-overview'
  );
}

export function adminTabIdFor(tab: AdminSectionTab): string {
  return `admin-tab-${tab}`;
}

export function AdminShell({
  activeTab,
  children,
}: {
  activeTab: AdminSectionTab;
  children: ReactNode;
}) {
  const auth = useAuth();
  const navigate = useNavigate();
  const { signOutSucceeded } = auth;
  const username = auth.user?.username ?? '';
  const [signOutPending, setSignOutPending] = useState(false);
  const [signOutError, setSignOutError] = useState<string | null>(null);
  const [changePasswordOpen, setChangePasswordOpen] = useState(false);
  const [passwordStatus, setPasswordStatus] = useState<string | null>(null);
  const signOutPendingRef = useRef(false);
  const mountedRef = useRef(true);
  const tabRefs = useRef<Record<AdminSectionTab, HTMLButtonElement | null>>({
    overview: null,
    sessions: null,
    users: null,
    invites: null,
  });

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

  const handleOpenChangePassword = useCallback(() => {
    setPasswordStatus(null);
    setChangePasswordOpen(true);
  }, []);

  const handleCloseChangePassword = useCallback(() => {
    setChangePasswordOpen(false);
  }, []);

  const handlePasswordUpdated = useCallback((message: string) => {
    setPasswordStatus(message);
  }, []);

  const handleTabKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    index: number,
  ) => {
    let nextIndex: number | null = null;
    if (event.key === 'ArrowRight') {
      nextIndex = (index + 1) % ADMIN_TABS.length;
    } else if (event.key === 'ArrowLeft') {
      nextIndex = (index - 1 + ADMIN_TABS.length) % ADMIN_TABS.length;
    } else if (event.key === 'Home') {
      nextIndex = 0;
    } else if (event.key === 'End') {
      nextIndex = ADMIN_TABS.length - 1;
    }
    if (nextIndex === null) return;
    event.preventDefault();
    const nextTab = ADMIN_TABS[nextIndex];
    if (!nextTab) return;
    tabRefs.current[nextTab.id]?.focus();
    void navigate(nextTab.to);
  };

  return (
    <div className="flex min-h-dvh w-full min-w-0 flex-col bg-background text-foreground">
      <header className="border-b border-border bg-background">
        <div className="mx-auto flex w-full max-w-6xl min-w-0 flex-wrap items-center justify-between gap-2 px-4 py-2.5">
          <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
            <AtomsWordmark markClassName="size-6" />
            <span className="inline-flex items-center rounded-full border border-border bg-muted px-2 py-0.5 text-xs font-medium text-foreground">
              Admin
            </span>
            <Link
              className="rounded-md border border-border px-2.5 py-1 text-xs font-medium text-foreground transition-colors outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/60"
              to="/"
            >
              Switch to Builder
            </Link>
          </div>
          <div className="flex max-w-full min-w-0 flex-wrap items-center justify-end gap-2">
            <AccountControls
              error={signOutError}
              onChangePassword={handleOpenChangePassword}
              onSignOut={() => {
                void handleSignOut();
              }}
              pending={signOutPending}
              username={username}
              variant="header"
            />
          </div>
        </div>
        <div className="mx-auto w-full max-w-6xl min-w-0 px-3 sm:px-4">
          <div
            aria-label="Admin console sections"
            className="flex min-w-0 gap-0.5 overflow-x-auto overscroll-x-contain sm:gap-1"
            role="tablist"
          >
            {ADMIN_TABS.map((tab, index) => {
              const selected = tab.id === activeTab;
              return (
                <button
                  aria-controls={tab.panelId}
                  aria-label={tab.label}
                  aria-selected={selected}
                  className={cn(
                    'relative shrink-0 border-b-2 px-2.5 py-2 text-[13px] font-medium whitespace-nowrap transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/60 focus-visible:ring-inset sm:px-3 sm:text-sm',
                    selected
                      ? 'border-primary text-foreground'
                      : 'border-transparent text-muted-foreground hover:text-foreground',
                  )}
                  id={adminTabIdFor(tab.id)}
                  key={tab.id}
                  onClick={() => {
                    void navigate(tab.to);
                  }}
                  onKeyDown={(event) => handleTabKeyDown(event, index)}
                  ref={(node) => {
                    tabRefs.current[tab.id] = node;
                  }}
                  role="tab"
                  tabIndex={selected ? 0 : -1}
                  type="button"
                >
                  <span className="sm:hidden">{tab.mobileLabel}</span>
                  <span className="hidden sm:inline">{tab.label}</span>
                </button>
              );
            })}
          </div>
        </div>
      </header>
      <main className="mx-auto flex min-h-0 w-full max-w-6xl min-w-0 flex-1 flex-col gap-5 px-4 py-5">
        {passwordStatus !== null && (
          <div
            aria-live="polite"
            className="flex items-center justify-between gap-2 rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-sm text-foreground"
            data-password-status="true"
            role="status"
          >
            <span className="min-w-0 wrap-break-word">{passwordStatus}</span>
            <Button
              aria-label="Dismiss password update notice"
              className="shrink-0"
              onClick={() => setPasswordStatus(null)}
              size="icon-sm"
              type="button"
              variant="ghost"
            >
              <CloseIcon className="size-3.5" />
            </Button>
          </div>
        )}
        {children}
      </main>
      <ChangePasswordDialog
        onClose={handleCloseChangePassword}
        onSuccess={handlePasswordUpdated}
        open={changePasswordOpen}
      />
    </div>
  );
}
