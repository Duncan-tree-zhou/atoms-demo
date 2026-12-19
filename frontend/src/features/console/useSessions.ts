import { useCallback, useEffect, useRef, useState } from 'react';
import { type ConsoleApi, consoleApi } from './api';
import {
  describeConsoleError,
  isAbortError,
  isSessionLimitReachedError,
  isUnauthorizedError,
  sessionLimitReachedMessage,
  sessionLimitReachedMessageForError,
} from './errors';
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
  SESSION_LIMIT_DEFAULT,
  type Session,
  type SessionStatus,
} from './types';

export type SessionListState = 'loading' | 'ready' | 'error';

export interface UseSessionsResult {
  sessions: Session[];
  limit: number;
  limitReached: boolean;
  limitMessage: string | null;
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
  const [limit, setLimit] = useState(SESSION_LIMIT_DEFAULT);
  const [limitMessage, setLimitMessage] = useState<string | null>(null);
  // After a 409 session_limit_reached the server knows the slot is taken even
  // if the local list is stale; keep creation blocked until a successful list
  // refresh makes the count authoritative again.
  const [limitReachedOverride, setLimitReachedOverride] = useState(false);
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
        const fetched = await api.listSessions(controller.signal);
        if (!mountedRef.current || requestId !== requestIdRef.current) return;
        const nextSessions = fetched.sessions.filter(
          (session) => !removedIdsRef.current.has(session.id),
        );
        if (startedPatchEpoch === patchEpochRef.current) {
          setSessions(sortSessionsByUpdatedAt(nextSessions));
        } else {
          setSessions((current) => mergeSessionLists(current, nextSessions));
        }
        setLimit(fetched.limit);
        setLimitReachedOverride(false);
        setListState('ready');
        setListError(null);
      } catch (error) {
        if (
          isAbortError(error) ||
          isUnauthorizedError(error) ||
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

  const limitReached = sessions.length >= limit || limitReachedOverride;

  // Clear stale limit guidance once a deletion or refreshed list frees a slot
  // (or the limit increases). A 409 at a stale local count keeps the message
  // visible until the refreshed list is authoritative again.
  const wasLimitReachedRef = useRef(limitReached);
  useEffect(() => {
    if (limitMessage !== null && wasLimitReachedRef.current && !limitReached) {
      setLimitMessage(null);
    }
    wasLimitReachedRef.current = limitReached;
  }, [limitMessage, limitReached]);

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
    if (limitReached) {
      setCreateError(null);
      setLimitMessage(sessionLimitReachedMessage(limit));
      return null;
    }
    creatingRef.current = true;
    setCreating(true);
    setCreateError(null);
    setLimitMessage(null);
    let created: Session | null = null;
    let limitError = false;
    try {
      const session = await api.createSession();
      created = session;
      if (mountedRef.current) {
        // Ignore a list refresh that started before the new session existed
        requestIdRef.current += 1;
        listAbortRef.current?.abort();
        setLimitReachedOverride(false);
        setLimitMessage(null);
        setSessions((current) => upsertSession(current, session));
        setListState('ready');
        setListError(null);
      }
    } catch (error) {
      if (
        mountedRef.current &&
        !isAbortError(error) &&
        !isUnauthorizedError(error)
      ) {
        if (isSessionLimitReachedError(error)) {
          limitError = true;
          setCreateError(null);
          setLimitReachedOverride(true);
          setLimitMessage(sessionLimitReachedMessageForError(error, limit));
        } else {
          setCreateError(describeConsoleError(error));
        }
      }
    }
    if (limitError) {
      // Refresh sessions (and limit) so the server count drives availability;
      // failures are handled inside refresh and keep the guidance visible.
      await refresh({ silent: true });
    }
    creatingRef.current = false;
    if (mountedRef.current) setCreating(false);
    return mountedRef.current ? created : null;
  }, [api, limit, limitReached, refresh]);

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
    // A final DELETE / session_deleted frees a retained slot server-side.
    setLimitReachedOverride(false);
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
    clearCreateError,
    applySessionSnapshot,
    applyStatus,
    applyPublished,
    applyDeleteProgress,
    removeSession,
  };
}
