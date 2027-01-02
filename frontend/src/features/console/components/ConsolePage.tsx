import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router';
import { useAuth } from '@/features/auth/AuthProvider';
import {
  authApi,
  isAuthApiError,
  LOGOUT_ERROR_MESSAGE,
} from '@/features/auth/auth-api';
import { ChangePasswordDialog } from '@/features/auth/components/ChangePasswordDialog';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import { consoleApi } from '../api';
import type { ChatState, ConnectionState } from '../chat-state';
import { parseConsoleDeepLink } from '../console-link';
import {
  ConsoleApiError,
  describeConsoleError,
  isAbortError,
  isSessionNotFoundError,
  isUnauthorizedError,
} from '../errors';
import type { StarterTemplate } from '../starter-templates';
import {
  type ConsoleTab,
  type DeleteProgress,
  isDeletionStatus,
  type Session,
} from '../types';
import { useSessions } from '../useSessions';
import { useTargetDeletionSocket } from '../useTargetDeletionSocket';
import { AccountControls } from './AccountControls';
import { AtomsMark } from './AtomsLogo';
import { ChatView } from './ChatView';
import { type DeleteActionError, DeleteDialog } from './DeleteDialog';
import { CloseIcon, MenuIcon, RetryIcon } from './Icons';
import { SessionSidebar } from './SessionSidebar';
import { SessionStatusBadge } from './StatusBadge';
import { WelcomeScreen } from './WelcomeScreen';

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

const DESKTOP_MEDIA_QUERY = '(min-width: 768px)';

const TARGET_SOCKET_READY_TIMEOUT_MS = 1500;

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
  ).filter((element) => element.getAttribute('aria-hidden') !== 'true');
}

function viewportMatchesDesktop(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia(DESKTOP_MEDIA_QUERY).matches
  );
}

function useIsDesktop() {
  const [isDesktop, setIsDesktop] = useState(viewportMatchesDesktop);

  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const media = window.matchMedia(DESKTOP_MEDIA_QUERY);
    const update = () =>
      setIsDesktop((current) =>
        current === media.matches ? current : media.matches,
      );
    update();
    window.addEventListener('resize', update);
    if (typeof media.addEventListener === 'function') {
      media.addEventListener('change', update);
      return () => {
        media.removeEventListener('change', update);
        window.removeEventListener('resize', update);
      };
    }
    media.addListener(update);
    return () => {
      media.removeListener(update);
      window.removeEventListener('resize', update);
    };
  }, []);

  return [isDesktop, setIsDesktop] as const;
}

function ConsolePage() {
  const location = useLocation();
  const [initialDeepLink] = useState(() =>
    parseConsoleDeepLink(location.search),
  );
  const auth = useAuth();
  const { refreshUser, signOutSucceeded } = auth;
  const username = auth.user?.username ?? '';
  const lifetimeTokensUsed = auth.user?.lifetime_tokens_used;
  const maxTotalTokens = auth.user?.max_total_tokens;
  const isAdmin = auth.user?.role === 'admin';
  const [signOutPending, setSignOutPending] = useState(false);
  const [signOutError, setSignOutError] = useState<string | null>(null);
  const [changePasswordOpen, setChangePasswordOpen] = useState(false);
  const [passwordStatus, setPasswordStatus] = useState<string | null>(null);
  const signOutPendingRef = useRef(false);
  const mountedRef = useRef(true);
  const {
    sessions,
    limit,
    limitReached,
    limitMessage,
    deleteSnapshots,
    listState,
    listError,
    creating,
    createError,
    refresh,
    createSession,
    applySessionSnapshot,
    applyStatus,
    applyPublished,
    applyDeleteProgress,
    removeSession,
  } = useSessions();
  const [selectedId, setSelectedId] = useState<string | null>(
    initialDeepLink.sessionId,
  );
  const [activeTab, setActiveTab] = useState<ConsoleTab>(initialDeepLink.tab);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [limitMessageTarget, setLimitMessageTarget] = useState<
    'sidebar' | 'welcome'
  >('sidebar');
  const [isDesktop, setIsDesktop] = useIsDesktop();
  const drawerOpen = sidebarOpen && !isDesktop;
  const openButtonRef = useRef<HTMLButtonElement | null>(null);
  const drawerRef = useRef<HTMLDivElement | null>(null);

  const [deleteTargetId, setDeleteTargetId] = useState<string | null>(null);
  const [deleteStartPending, setDeleteStartPending] = useState(false);
  const [deleteFinalPending, setDeleteFinalPending] = useState(false);
  const [deleteStartError, setDeleteStartError] =
    useState<DeleteActionError | null>(null);
  const [deleteFinalError, setDeleteFinalError] = useState<string | null>(null);
  const [deleteRefreshPending, setDeleteRefreshPending] = useState(false);
  const [deleteRefreshError, setDeleteRefreshError] = useState<string | null>(
    null,
  );
  const [pendingStartId, setPendingStartId] = useState<string | null>(null);
  const [deleteResetKey, setDeleteResetKey] = useState(0);
  const [pendingStarterPrompt, setPendingStarterPrompt] = useState<{
    sessionId: string;
    prompt: string;
  } | null>(null);

  const creatingSessionRef = useRef(false);
  const deleteTargetRef = useRef<string | null>(null);
  const startRequestRef = useRef(0);
  const finalRequestRef = useRef(0);
  const refreshRequestRef = useRef(0);
  const selectedIdRef = useRef<string | null>(null);
  const sessionsRef = useRef<Session[]>(sessions);
  const targetConnectionRef = useRef<ConnectionState>('idle');
  // Per-session chat cache (plan cards, progress, Technical details, messages)
  // so switching sessions keeps each session's history. Removed on deletion.
  const sessionCacheRef = useRef<Record<string, ChatState>>({});
  const removedCacheIdsRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Silently refresh current user quota/role on focus or tab visibility return
  // without transitioning AuthProvider back to 'checking'.
  useEffect(() => {
    const handleFocus = () => {
      void refreshUser();
    };
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') {
        void refreshUser();
      }
    };
    window.addEventListener('focus', handleFocus);
    document.addEventListener('visibilitychange', handleVisibility);
    return () => {
      window.removeEventListener('focus', handleFocus);
      document.removeEventListener('visibilitychange', handleVisibility);
    };
  }, [refreshUser]);

  const handleTurnFinished = useCallback(() => {
    void refreshUser();
  }, [refreshUser]);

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

  const handleSignOutClick = useCallback(() => {
    void handleSignOut();
  }, [handleSignOut]);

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

  const getCachedChatState = useCallback(
    (sessionId: string): ChatState | null =>
      sessionCacheRef.current[sessionId] ?? null,
    [],
  );

  const handleChatStateChange = useCallback(
    (sessionId: string, state: ChatState) => {
      if (removedCacheIdsRef.current.has(sessionId)) return;
      sessionCacheRef.current[sessionId] = state;
    },
    [],
  );

  useEffect(() => {
    selectedIdRef.current = selectedId;
  }, [selectedId]);

  useEffect(() => {
    if (selectedId === null) setActiveTab('chat');
  }, [selectedId]);

  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);

  const selectedSession = useMemo(
    () => sessions.find((session) => session.id === selectedId) ?? null,
    [selectedId, sessions],
  );

  const deleteTargetSession = useMemo(
    () => sessions.find((session) => session.id === deleteTargetId) ?? null,
    [deleteTargetId, sessions],
  );

  const deleteTargetSnapshot: DeleteProgress | null = deleteTargetId
    ? (deleteSnapshots[deleteTargetId] ?? null)
    : null;

  const closeDeleteDialog = useCallback(() => {
    deleteTargetRef.current = null;
    targetConnectionRef.current = 'idle';
    setDeleteTargetId(null);
    setDeleteStartPending(false);
    setDeleteFinalPending(false);
    setDeleteStartError(null);
    setDeleteFinalError(null);
    setDeleteRefreshPending(false);
    setDeleteRefreshError(null);
    setPendingStartId(null);
    startRequestRef.current += 1;
    finalRequestRef.current += 1;
    refreshRequestRef.current += 1;
  }, []);

  const openDeleteDialog = useCallback((sessionId: string) => {
    startRequestRef.current += 1;
    finalRequestRef.current += 1;
    refreshRequestRef.current += 1;
    deleteTargetRef.current = sessionId;
    targetConnectionRef.current = 'idle';
    setDeleteTargetId(sessionId);
    setDeleteStartPending(false);
    setDeleteFinalPending(false);
    setDeleteStartError(null);
    setDeleteFinalError(null);
    setDeleteRefreshPending(false);
    setDeleteRefreshError(null);
    setPendingStartId(null);
  }, []);

  const handleSessionRemoved = useCallback(
    (sessionId: string) => {
      if (deleteTargetRef.current === sessionId) {
        closeDeleteDialog();
      }
      const wasSelected = selectedIdRef.current === sessionId;
      removedCacheIdsRef.current.add(sessionId);
      delete sessionCacheRef.current[sessionId];
      setPendingStarterPrompt((current) =>
        current?.sessionId === sessionId ? null : current,
      );
      removeSession(sessionId);
      setSelectedId((current) => {
        if (current !== sessionId) return current;
        const remaining = sessionsRef.current.filter(
          (session) => session.id !== sessionId,
        );
        return remaining[0]?.id ?? null;
      });
      if (wasSelected) setActiveTab('chat');
    },
    [closeDeleteDialog, removeSession],
  );

  const fetchSessionSnapshot = useCallback(
    async (
      sessionId: string,
    ): Promise<{ session: Session | null; error: string | null }> => {
      try {
        const session = await consoleApi.getSession(sessionId);
        applySessionSnapshot(session);
        return { session, error: null };
      } catch (error) {
        if (isUnauthorizedError(error)) {
          return { session: null, error: null };
        }
        if (isSessionNotFoundError(error)) {
          handleSessionRemoved(sessionId);
          return { session: null, error: null };
        }
        return { session: null, error: describeConsoleError(error) };
      }
    },
    [applySessionSnapshot, handleSessionRemoved],
  );

  const refreshSessionState = useCallback(
    async (sessionId: string): Promise<Session | null> => {
      const result = await fetchSessionSnapshot(sessionId);
      return result.session;
    },
    [fetchSessionSnapshot],
  );

  const handleSessionDeleted = useCallback(
    (sessionId: string) => {
      handleSessionRemoved(sessionId);
    },
    [handleSessionRemoved],
  );

  const handleDeleteProgress = useCallback(
    (sessionId: string, progress: DeleteProgress | null) => {
      applyDeleteProgress(sessionId, progress);
    },
    [applyDeleteProgress],
  );

  const deletionSocketTargetId =
    deleteTargetId !== null && deleteTargetId !== selectedId
      ? deleteTargetId
      : null;
  const targetConnection = useTargetDeletionSocket({
    targetId: deletionSocketTargetId,
    onSessionSnapshot: applySessionSnapshot,
    onStatus: applyStatus,
    onDeleteProgress: handleDeleteProgress,
    onSessionDeleted: handleSessionDeleted,
  });

  useEffect(() => {
    targetConnectionRef.current = targetConnection;
  }, [targetConnection]);

  const refreshDeleteTarget = useCallback(
    async (sessionId: string) => {
      const requestId = refreshRequestRef.current + 1;
      refreshRequestRef.current = requestId;
      setDeleteRefreshPending(true);
      setDeleteRefreshError(null);
      const result = await fetchSessionSnapshot(sessionId);
      if (
        requestId !== refreshRequestRef.current ||
        deleteTargetRef.current !== sessionId
      ) {
        return;
      }
      setDeleteRefreshPending(false);
      if (result.error) setDeleteRefreshError(result.error);
    },
    [fetchSessionSnapshot],
  );

  const startCleanup = useCallback(
    async (sessionId: string) => {
      const requestId = startRequestRef.current + 1;
      startRequestRef.current = requestId;
      applyDeleteProgress(sessionId, null);
      if (selectedIdRef.current === sessionId) {
        setDeleteResetKey((key) => key + 1);
      }
      setDeleteStartPending(true);
      setDeleteStartError(null);
      setDeleteFinalError(null);
      try {
        const updated = await consoleApi.startSessionDeletion(sessionId);
        applySessionSnapshot(updated);
        if (startRequestRef.current === requestId) {
          setDeleteStartPending(false);
        }
      } catch (error) {
        if (isAbortError(error)) {
          if (startRequestRef.current === requestId) {
            setDeleteStartPending(false);
          }
          return;
        }
        if (isUnauthorizedError(error)) return;
        if (isSessionNotFoundError(error)) {
          handleSessionRemoved(sessionId);
          return;
        }
        const message = describeConsoleError(error);
        const code = error instanceof ConsoleApiError ? error.code : null;
        if (code === 'delete_in_progress') {
          const refreshed = await refreshSessionState(sessionId);
          if (!refreshed) applyStatus(sessionId, 'deleting');
          if (startRequestRef.current === requestId) {
            setDeleteStartError({ message, retryable: false });
          }
        } else if (code === 'cleanup_already_complete') {
          applyDeleteProgress(sessionId, null);
          const refreshed = await refreshSessionState(sessionId);
          if (!refreshed) applyStatus(sessionId, 'delete_ready');
          if (startRequestRef.current === requestId) {
            setDeleteStartError({ message, retryable: false });
          }
        } else if (
          code === 'turn_in_progress' ||
          code === 'publish_in_progress'
        ) {
          if (startRequestRef.current === requestId) {
            setDeleteStartError({ message, retryable: false });
          }
        } else {
          const retryable =
            code === 'internal_error' ||
            code === 'network_error' ||
            (error instanceof ConsoleApiError && error.status >= 500);
          if (startRequestRef.current === requestId) {
            setDeleteStartError({ message, retryable });
          }
        }
        if (startRequestRef.current === requestId) {
          setDeleteStartPending(false);
        }
      }
    },
    [
      applyDeleteProgress,
      applySessionSnapshot,
      applyStatus,
      handleSessionRemoved,
      refreshSessionState,
    ],
  );

  const finalDelete = useCallback(
    async (sessionId: string) => {
      const requestId = finalRequestRef.current + 1;
      finalRequestRef.current = requestId;
      setDeleteFinalPending(true);
      setDeleteFinalError(null);
      try {
        await consoleApi.deleteSession(sessionId);
        handleSessionRemoved(sessionId);
      } catch (error) {
        if (isAbortError(error)) {
          if (finalRequestRef.current === requestId) {
            setDeleteFinalPending(false);
          }
          return;
        }
        if (isUnauthorizedError(error)) return;
        if (isSessionNotFoundError(error)) {
          handleSessionRemoved(sessionId);
          return;
        }
        const message = describeConsoleError(error);
        const code = error instanceof ConsoleApiError ? error.code : null;
        if (code === 'cleanup_required') {
          applyDeleteProgress(sessionId, null);
          await refreshSessionState(sessionId);
          if (finalRequestRef.current === requestId) {
            setDeleteFinalError(message);
          }
        } else if (code === 'delete_in_progress') {
          applyDeleteProgress(sessionId, null);
          const refreshed = await refreshSessionState(sessionId);
          if (!refreshed) applyStatus(sessionId, 'deleting');
          if (finalRequestRef.current === requestId) {
            setDeleteFinalError(message);
          }
        } else if (finalRequestRef.current === requestId) {
          setDeleteFinalError(message);
        }
        if (finalRequestRef.current === requestId) {
          setDeleteFinalPending(false);
        }
      }
    },
    [
      applyDeleteProgress,
      applyStatus,
      handleSessionRemoved,
      refreshSessionState,
    ],
  );

  const requestStartCleanup = useCallback(
    (sessionId: string) => {
      if (
        selectedIdRef.current === sessionId ||
        targetConnectionRef.current === 'connected'
      ) {
        setPendingStartId(null);
        void startCleanup(sessionId);
        return;
      }
      startRequestRef.current += 1;
      applyDeleteProgress(sessionId, null);
      setDeleteStartPending(true);
      setDeleteStartError(null);
      setDeleteFinalError(null);
      setPendingStartId(sessionId);
    },
    [applyDeleteProgress, startCleanup],
  );

  useEffect(() => {
    if (pendingStartId === null) return;
    if (deleteTargetRef.current !== pendingStartId) {
      setPendingStartId(null);
      return;
    }
    if (
      selectedIdRef.current === pendingStartId ||
      targetConnection === 'connected'
    ) {
      setPendingStartId(null);
      void startCleanup(pendingStartId);
      return;
    }
    const timer = setTimeout(() => {
      if (deleteTargetRef.current !== pendingStartId) return;
      setPendingStartId(null);
      void startCleanup(pendingStartId);
    }, TARGET_SOCKET_READY_TIMEOUT_MS);
    return () => clearTimeout(timer);
  }, [pendingStartId, startCleanup, targetConnection]);

  useEffect(() => {
    if (deleteTargetId === null) return;
    if (deleteTargetSession) return;
    closeDeleteDialog();
  }, [closeDeleteDialog, deleteTargetId, deleteTargetSession]);

  const handleSelect = useCallback((id: string) => {
    setPendingStarterPrompt(null);
    setSelectedId(id);
    setSidebarOpen(false);
  }, []);

  const handleInitialPromptConsumed = useCallback((sessionId: string) => {
    setPendingStarterPrompt((current) =>
      current?.sessionId === sessionId ? null : current,
    );
  }, []);

  const handleNewSession = useCallback(
    async (
      source: 'sidebar' | 'welcome' = 'sidebar',
      starterTemplate?: StarterTemplate,
    ) => {
      if (creatingSessionRef.current) return;
      setLimitMessageTarget(source);
      if (limitReached) {
        setPendingStarterPrompt(null);
        await createSession();
        return;
      }
      creatingSessionRef.current = true;
      try {
        const session = await createSession();
        if (!mountedRef.current) return;
        if (session) {
          removedCacheIdsRef.current.delete(session.id);
          setPendingStarterPrompt(
            starterTemplate
              ? { sessionId: session.id, prompt: starterTemplate.prompt }
              : null,
          );
          setSelectedId(session.id);
          setActiveTab('chat');
          setSidebarOpen(false);
        } else {
          setPendingStarterPrompt(null);
        }
      } finally {
        creatingSessionRef.current = false;
      }
    },
    [createSession, limitReached],
  );

  const handleRetry = useCallback(() => {
    void refresh();
  }, [refresh]);

  const handleDeleteAction = useCallback(
    (session: Session) => {
      setSidebarOpen(false);
      openDeleteDialog(session.id);
      if (isDeletionStatus(session.status)) {
        if (selectedIdRef.current !== session.id) {
          void refreshDeleteTarget(session.id);
        }
        return;
      }
      requestStartCleanup(session.id);
    },
    [openDeleteDialog, refreshDeleteTarget, requestStartCleanup],
  );

  // Crossing into the desktop breakpoint closes the mobile drawer so its focus
  // trap cannot remain active over hidden elements and the desktop sidebar is
  // the single accessible session sidebar.
  useEffect(() => {
    if (isDesktop && sidebarOpen) setSidebarOpen(false);
  }, [isDesktop, sidebarOpen]);

  useEffect(() => {
    if (!sidebarOpen || isDesktop) return;
    const dialog = drawerRef.current;
    if (!dialog) return;

    const previouslyFocused =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    const initialFocusable = getFocusableElements(dialog);
    (initialFocusable[0] ?? dialog).focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (!dialog.isConnected || viewportMatchesDesktop()) {
        setSidebarOpen(false);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        setSidebarOpen(false);
        return;
      }
      if (event.key !== 'Tab') return;
      const focusable = getFocusableElements(dialog);
      if (focusable.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (!first || !last) return;
      const active = document.activeElement;
      if (event.shiftKey) {
        if (active === first || !dialog.contains(active)) {
          event.preventDefault();
          last.focus();
        }
        return;
      }
      if (active === last || !dialog.contains(active)) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      const target = previouslyFocused?.isConnected
        ? previouslyFocused
        : openButtonRef.current;
      if (target?.isConnected) target.focus();
    };
  }, [isDesktop, sidebarOpen]);

  const hasMobileErrors = createError !== null || listError !== null;
  const desktopLimitMessage =
    isDesktop &&
    limitMessage &&
    (limitMessageTarget === 'sidebar' || selectedId !== null)
      ? limitMessage
      : null;
  const drawerLimitMessage = drawerOpen ? limitMessage : null;
  const welcomeLimitMessage =
    limitMessage &&
    selectedId === null &&
    !drawerOpen &&
    (!isDesktop || limitMessageTarget === 'welcome')
      ? limitMessage
      : null;

  return (
    <div className="relative flex h-dvh w-full overflow-hidden bg-background text-foreground">
      <title>Aether console</title>
      <aside
        aria-hidden={drawerOpen ? true : undefined}
        aria-label="Session sidebar"
        className="hidden w-80 shrink-0 border-r border-border md:flex md:flex-col"
      >
        <SessionSidebar
          createError={createError}
          creating={creating}
          lifetimeTokensUsed={isDesktop ? lifetimeTokensUsed : undefined}
          limit={limit}
          limitMessage={desktopLimitMessage}
          limitReached={limitReached}
          listError={listError}
          listState={listState}
          maxTotalTokens={isDesktop ? maxTotalTokens : undefined}
          onChangePassword={isDesktop ? handleOpenChangePassword : undefined}
          onDeleteSession={handleDeleteAction}
          onNewSession={() => {
            void handleNewSession('sidebar');
          }}
          onRetry={handleRetry}
          onSelect={handleSelect}
          onSignOut={isDesktop ? handleSignOutClick : undefined}
          selectedId={selectedId}
          sessions={sessions}
          showAdminLink={isAdmin}
          signOutError={isDesktop ? signOutError : null}
          signOutPending={isDesktop ? signOutPending : false}
          username={isDesktop ? username : undefined}
        />
      </aside>

      {drawerOpen && (
        <div className="fixed inset-0 z-50 md:hidden">
          <button
            aria-label="Close sessions overlay"
            className="absolute inset-0 bg-foreground/30"
            onClick={() => setSidebarOpen(false)}
            type="button"
          />
          <div
            aria-label="Sessions"
            aria-modal="true"
            className="absolute inset-y-0 left-0 flex w-80 max-w-[85vw] flex-col border-r border-border bg-sidebar text-sidebar-foreground shadow-xl outline-none"
            id="sessions-drawer"
            ref={drawerRef}
            role="dialog"
            tabIndex={-1}
          >
            <SessionSidebar
              createError={createError}
              creating={creating}
              limit={limit}
              limitMessage={drawerLimitMessage}
              limitReached={limitReached}
              listError={listError}
              listState={listState}
              onClose={() => setSidebarOpen(false)}
              onDeleteSession={handleDeleteAction}
              onNewSession={() => {
                void handleNewSession('sidebar');
              }}
              onRetry={handleRetry}
              onSelect={handleSelect}
              selectedId={selectedId}
              sessions={sessions}
              showAdminLink={isAdmin}
            />
          </div>
        </div>
      )}

      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-background px-3 py-2 md:hidden">
          <div className="flex min-w-0 items-center gap-2">
            <Button
              aria-controls={drawerOpen ? 'sessions-drawer' : undefined}
              aria-expanded={drawerOpen}
              aria-haspopup="dialog"
              aria-label="Open sessions"
              onClick={() => {
                const desktop = viewportMatchesDesktop();
                setIsDesktop(desktop);
                if (!desktop) setSidebarOpen(true);
              }}
              ref={openButtonRef}
              size="icon-sm"
              type="button"
              variant="ghost"
            >
              <MenuIcon />
            </Button>
            <span className="inline-flex min-w-0 items-center gap-2">
              <AtomsMark className="size-5 text-primary" />
              <span className="text-sm font-semibold tracking-tight">
                Aether
              </span>
            </span>
            {isAdmin && (
              <Link
                aria-label="Admin console"
                className="rounded-md px-2 py-1 text-sm font-medium text-foreground transition-colors outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/60"
                to="/admin"
              >
                Admin
              </Link>
            )}
          </div>
          <div className="flex min-w-0 flex-wrap items-center justify-end gap-2">
            {selectedSession && (
              <SessionStatusBadge status={selectedSession.status} />
            )}
            {!isDesktop && (
              <AccountControls
                error={signOutError}
                onChangePassword={handleOpenChangePassword}
                onSignOut={handleSignOutClick}
                pending={signOutPending}
                username={username}
                variant="header"
              />
            )}
          </div>
        </header>

        <main
          className="flex min-h-0 min-w-0 flex-1 flex-col"
          data-console-main="true"
          tabIndex={-1}
        >
          {passwordStatus !== null && (
            <div
              aria-live="polite"
              className="flex items-center justify-between gap-2 border-b border-success/40 bg-success/10 px-4 py-2 text-sm text-foreground"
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
          {hasMobileErrors && (
            <div className="flex flex-col gap-2 border-b border-border bg-background px-4 py-3 md:hidden">
              {createError && (
                <Alert variant="destructive">
                  <AlertTitle>Could not create a session</AlertTitle>
                  <AlertDescription>{createError}</AlertDescription>
                </Alert>
              )}
              {listError && (
                <>
                  <Alert variant="destructive">
                    <AlertTitle>Could not load sessions</AlertTitle>
                    <AlertDescription>{listError}</AlertDescription>
                  </Alert>
                  <Button
                    className="self-start"
                    onClick={handleRetry}
                    size="sm"
                    type="button"
                    variant="outline"
                  >
                    <RetryIcon className="size-3.5" />
                    Retry
                  </Button>
                </>
              )}
            </div>
          )}
          {selectedId ? (
            <ChatView
              activeTab={activeTab}
              creating={creating}
              deletionResetToken={deleteResetKey}
              initialPrompt={
                pendingStarterPrompt?.sessionId === selectedId
                  ? pendingStarterPrompt.prompt
                  : null
              }
              initialState={getCachedChatState(selectedId)}
              key={selectedId}
              onDeleteProgress={handleDeleteProgress}
              onDeleteSession={handleDeleteAction}
              onInitialPromptConsumed={handleInitialPromptConsumed}
              onNewSession={() => {
                void handleNewSession('sidebar');
              }}
              onPublished={applyPublished}
              onSessionDeleted={handleSessionDeleted}
              onSessionSnapshot={applySessionSnapshot}
              onStateChange={handleChatStateChange}
              onStatus={applyStatus}
              onTabChange={setActiveTab}
              onTurnFinished={handleTurnFinished}
              sessionId={selectedId}
              titleFallback={selectedSession?.title}
            />
          ) : (
            <WelcomeScreen
              creating={creating}
              hasSessions={sessions.length > 0}
              limit={limit}
              limitMessage={welcomeLimitMessage}
              limitReached={limitReached}
              onNewSession={() => {
                void handleNewSession('welcome');
              }}
              onSelectTemplate={(template) => {
                void handleNewSession('welcome', template);
              }}
            />
          )}
        </main>
      </div>

      {deleteTargetSession && (
        <DeleteDialog
          finalError={deleteFinalError}
          finalPending={deleteFinalPending}
          onClose={closeDeleteDialog}
          onFinalDelete={() => {
            void finalDelete(deleteTargetSession.id);
          }}
          onRetryCleanup={() => {
            requestStartCleanup(deleteTargetSession.id);
          }}
          onRetryRefresh={() => {
            void refreshDeleteTarget(deleteTargetSession.id);
          }}
          refreshError={deleteRefreshError}
          refreshPending={deleteRefreshPending}
          session={deleteTargetSession}
          snapshot={deleteTargetSnapshot}
          startError={deleteStartError}
          startPending={deleteStartPending}
        />
      )}
      <ChangePasswordDialog
        onClose={handleCloseChangePassword}
        onSuccess={handlePasswordUpdated}
        open={changePasswordOpen}
      />
    </div>
  );
}

export default ConsolePage;
