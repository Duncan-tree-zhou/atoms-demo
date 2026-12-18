import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import { useSessions } from '../useSessions';
import { AtomsMark } from './AtomsLogo';
import { ChatView } from './ChatView';
import { MenuIcon, RetryIcon } from './Icons';
import { SessionSidebar } from './SessionSidebar';
import { SessionStatusBadge } from './StatusBadge';
import { WelcomeScreen } from './WelcomeScreen';

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
  ).filter((element) => element.getAttribute('aria-hidden') !== 'true');
}

function ConsolePage() {
  const {
    sessions,
    listState,
    listError,
    creating,
    createError,
    refresh,
    createSession,
    applySessionSnapshot,
    applyStatus,
    applyPublished,
  } = useSessions();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const openButtonRef = useRef<HTMLButtonElement | null>(null);
  const drawerRef = useRef<HTMLDivElement | null>(null);

  const selectedSession = useMemo(
    () => sessions.find((session) => session.id === selectedId) ?? null,
    [selectedId, sessions],
  );

  const handleSelect = useCallback((id: string) => {
    setSelectedId(id);
    setSidebarOpen(false);
  }, []);

  const handleNewSession = useCallback(async () => {
    const session = await createSession();
    if (session) {
      setSelectedId(session.id);
      setSidebarOpen(false);
    }
  }, [createSession]);

  const handleRetry = useCallback(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!sidebarOpen) return;
    const dialog = drawerRef.current;
    if (!dialog) return;

    const previouslyFocused =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    const initialFocusable = getFocusableElements(dialog);
    (initialFocusable[0] ?? dialog).focus();

    const handleKeyDown = (event: KeyboardEvent) => {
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
  }, [sidebarOpen]);

  const hasMobileErrors = createError !== null || listError !== null;

  return (
    <div className="flex h-dvh w-full overflow-hidden bg-background text-foreground">
      <title>Atoms console</title>
      <aside
        aria-label="Session sidebar"
        className="hidden w-80 shrink-0 border-r border-border md:flex md:flex-col"
      >
        <SessionSidebar
          createError={createError}
          creating={creating}
          listError={listError}
          listState={listState}
          onNewSession={() => {
            void handleNewSession();
          }}
          onRetry={handleRetry}
          onSelect={handleSelect}
          selectedId={selectedId}
          sessions={sessions}
        />
      </aside>

      {sidebarOpen && (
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
              listError={listError}
              listState={listState}
              onClose={() => setSidebarOpen(false)}
              onNewSession={() => {
                void handleNewSession();
              }}
              onRetry={handleRetry}
              onSelect={handleSelect}
              selectedId={selectedId}
              sessions={sessions}
            />
          </div>
        </div>
      )}

      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between gap-2 border-b border-border bg-background px-4 py-2 md:hidden">
          <div className="flex min-w-0 items-center gap-2">
            <Button
              aria-controls={sidebarOpen ? 'sessions-drawer' : undefined}
              aria-expanded={sidebarOpen}
              aria-haspopup="dialog"
              aria-label="Open sessions"
              onClick={() => setSidebarOpen(true)}
              ref={openButtonRef}
              size="icon-sm"
              type="button"
              variant="ghost"
            >
              <MenuIcon />
            </Button>
            <span className="inline-flex items-center gap-2">
              <AtomsMark className="size-5 text-primary" />
              <span className="text-sm font-semibold tracking-tight">
                Atoms
              </span>
            </span>
          </div>
          {selectedSession && (
            <SessionStatusBadge status={selectedSession.status} />
          )}
        </header>

        <main className="flex min-h-0 min-w-0 flex-1 flex-col">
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
              creating={creating}
              key={selectedId}
              onNewSession={() => {
                void handleNewSession();
              }}
              onPublished={applyPublished}
              onSessionSnapshot={applySessionSnapshot}
              onStatus={applyStatus}
              sessionId={selectedId}
              titleFallback={selectedSession?.title}
            />
          ) : (
            <WelcomeScreen
              creating={creating}
              hasSessions={sessions.length > 0}
              onNewSession={() => {
                void handleNewSession();
              }}
            />
          )}
        </main>
      </div>
    </div>
  );
}

export default ConsolePage;
