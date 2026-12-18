import { useCallback, useEffect, useRef, useState } from 'react';
import { type ConsoleApi, consoleApi } from './api';
import { describeConsoleError, isAbortError } from './errors';
import {
  applyDeleteProgressToSessions,
  mergeSessionLists,
  patchSessionPublished,
  patchSessionStatus,
  removeSessionFromList,
  sortSessionsByUpdatedAt,
  upsertSession,
} from './sessions-state';
import { timing } from './timing';
import {
  type DeleteProgress,
  isActiveStatus,
  type Session,
  type SessionStatus,
} from './types';

export type SessionListState = 'loading' | 'ready' | 'error';

export interface UseSessionsResult {
  sessions: Session[];
  deleteSnapshots: Record<string, DeleteProgress>;
  listState: SessionListState;
  listError: string | null;
  creating: boolean;
  createError: string | null;
  refresh: (options?: { silent?: boolean }) => Promise<void>;
  createSession: () => Promise<Session | null>;
  clearCreateError: () => void;
  applySessionSnapshot: (session: Session) => void;
  applyStatus: (sessionId: string, status: SessionStatus) => void;
  applyPublished: (
    sessionId: string,
    publishedUrl: string,
    publishedAt: string,
  ) => void;
  applyDeleteProgress: (
    sessionId: string,
    progress: DeleteProgress | null,
  ) => void;
  removeSession: (sessionId: string) => void;
}

export function useSessions(api: ConsoleApi = consoleApi): UseSessionsResult {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [deleteSnapshots, setDeleteSnapshots] = useState<
    Record<string, DeleteProgress>
  >({});
  const [listState, setListState] = useState<SessionListState>('loading');
  const [listError, setListError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const listAbortRef = useRef<AbortController | null>(null);
  const creatingRef = useRef(false);
  // Bumped whenever a WS/session patch updates the local list, so an older
  // in-flight GET /api/sessions response cannot overwrite newer WS state.
  const patchEpochRef = useRef(0);
  // Sessions removed after a final delete must never be resurrected by an
  // older in-flight list response.
  const removedIdsRef = useRef<Set<string>>(new Set());

  const refresh = useCallback(
    async (options?: { silent?: boolean }) => {
      const silent = options?.silent === true;
      const requestId = requestIdRef.current + 1;
      requestIdRef.current = requestId;
      const startedPatchEpoch = patchEpochRef.current;

      listAbortRef.current?.abort();
      const controller = new AbortController();
      listAbortRef.current = controller;

      if (!silent) {
        setListError(null);
        setListState((current) => (current === 'ready' ? current : 'loading'));
      }

      try {
        const fetchedSessions = await api.listSessions(controller.signal);
        if (!mountedRef.current || requestId !== requestIdRef.current) return;
        const nextSessions = fetchedSessions.filter(
          (session) => !removedIdsRef.current.has(session.id),
        );
        if (startedPatchEpoch === patchEpochRef.current) {
          setSessions(sortSessionsByUpdatedAt(nextSessions));
        } else {
          setSessions((current) => mergeSessionLists(current, nextSessions));
        }
        setListState('ready');
        setListError(null);
      } catch (error) {
        if (
          isAbortError(error) ||
          !mountedRef.current ||
          requestId !== requestIdRef.current
        ) {
          return;
        }
        const message = describeConsoleError(error);
        if (!silent) {
          setListError(message);
          setListState('error');
        } else {
          // A focus/visibility refresh can race the initial load; never leave
          // the sidebar stuck on its loading skeleton if that refresh fails.
          setListState((current) =>
            current === 'loading' ? 'error' : current,
          );
          setListError((current) => current ?? message);
        }
      }
    },
    [api],
  );

  useEffect(() => {
    mountedRef.current = true;
    void refresh();

    const handleFocus = () => {
      void refresh({ silent: true });
    };
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') {
        void refresh({ silent: true });
      }
    };

    window.addEventListener('focus', handleFocus);
    document.addEventListener('visibilitychange', handleVisibility);

    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      window.removeEventListener('focus', handleFocus);
      document.removeEventListener('visibilitychange', handleVisibility);
      listAbortRef.current?.abort();
    };
  }, [refresh]);

  const hasActiveSession = sessions.some((session) =>
    isActiveStatus(session.status),
  );

  useEffect(() => {
    if (!hasActiveSession) return;
    const timer = setInterval(() => {
      void refresh({ silent: true });
    }, timing.pollIntervalMs);
    return () => clearInterval(timer);
  }, [hasActiveSession, refresh]);

  const createSession = useCallback(async (): Promise<Session | null> => {
    if (creatingRef.current) return null;
    creatingRef.current = true;
    setCreating(true);
    setCreateError(null);
    let created: Session | null = null;
    try {
      const session = await api.createSession();
      created = session;
      if (mountedRef.current) {
        // Ignore a list refresh that started before the new session existed
        requestIdRef.current += 1;
        listAbortRef.current?.abort();
        setSessions((current) => upsertSession(current, session));
        setListState('ready');
        setListError(null);
      }
    } catch (error) {
      if (mountedRef.current && !isAbortError(error)) {
        setCreateError(describeConsoleError(error));
      }
    }
    creatingRef.current = false;
    if (mountedRef.current) setCreating(false);
    return mountedRef.current ? created : null;
  }, [api]);

  const applySessionSnapshot = useCallback((session: Session) => {
    if (removedIdsRef.current.has(session.id)) return;
    patchEpochRef.current += 1;
    setSessions((current) => upsertSession(current, session));
  }, []);

  const applyStatus = useCallback(
    (sessionId: string, status: SessionStatus) => {
      if (removedIdsRef.current.has(sessionId)) return;
      patchEpochRef.current += 1;
      setSessions((current) => patchSessionStatus(current, sessionId, status));
    },
    [],
  );

  const applyPublished = useCallback(
    (sessionId: string, publishedUrl: string, publishedAt: string) => {
      if (removedIdsRef.current.has(sessionId)) return;
      patchEpochRef.current += 1;
      setSessions((current) =>
        patchSessionPublished(current, sessionId, publishedUrl, publishedAt),
      );
    },
    [],
  );

  const applyDeleteProgress = useCallback(
    (sessionId: string, progress: DeleteProgress | null) => {
      if (removedIdsRef.current.has(sessionId)) return;
      if (progress === null) {
        setDeleteSnapshots((current) => {
          if (!(sessionId in current)) return current;
          const next = { ...current };
          delete next[sessionId];
          return next;
        });
        return;
      }
      patchEpochRef.current += 1;
      setDeleteSnapshots((current) => ({
        ...current,
        [sessionId]: progress,
      }));
      setSessions((current) =>
        applyDeleteProgressToSessions(current, sessionId, progress),
      );
    },
    [],
  );

  const removeSession = useCallback((sessionId: string) => {
    removedIdsRef.current.add(sessionId);
    patchEpochRef.current += 1;
    setDeleteSnapshots((current) => {
      if (!(sessionId in current)) return current;
      const next = { ...current };
      delete next[sessionId];
      return next;
    });
    setSessions((current) => removeSessionFromList(current, sessionId));
  }, []);

  const clearCreateError = useCallback(() => setCreateError(null), []);

  return {
    sessions,
    deleteSnapshots,
    listState,
    listError,
    creating,
    createError,
    refresh,
    createSession,
    clearCreateError,
    applySessionSnapshot,
    applyStatus,
    applyPublished,
    applyDeleteProgress,
    removeSession,
  };
}
