import { useCallback, useEffect, useMemo, useState } from 'react';
import { Button } from '@/UI/Base/button';
import { useSessions } from '../useSessions';
import { AtomsMark } from './AtomsLogo';
import { ChatView } from './ChatView';
import { MenuIcon } from './Icons';
import { SessionSidebar } from './SessionSidebar';
import { SessionStatusBadge } from './StatusBadge';
import { WelcomeScreen } from './WelcomeScreen';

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
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setSidebarOpen(false);
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [sidebarOpen]);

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
        <div
          aria-label="Sessions"
          aria-modal="true"
          className="fixed inset-0 z-50 md:hidden"
          id="sessions-drawer"
          role="dialog"
        >
          <button
            aria-label="Close sessions overlay"
            className="absolute inset-0 bg-foreground/30"
            onClick={() => setSidebarOpen(false)}
            type="button"
          />
          <div className="absolute inset-y-0 left-0 flex w-80 max-w-[85vw] flex-col border-r border-border bg-sidebar text-sidebar-foreground shadow-xl">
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
              aria-controls="sessions-drawer"
              aria-expanded={sidebarOpen}
              aria-label="Open sessions"
              onClick={() => setSidebarOpen(true)}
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
