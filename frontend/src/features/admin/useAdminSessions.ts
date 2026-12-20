import { useCallback, useEffect, useRef, useState } from 'react';
import type {
  SessionRouteConfig,
  UsageSessionsResponse,
} from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import {
  describeConsoleError,
  isAbortError,
  isUnauthorizedError,
} from '@/features/console/errors';
import type { Session } from '@/features/console/types';

export const ADMIN_REFRESH_INTERVAL_MS = 10_000;

export type AdminSectionState = 'loading' | 'ready' | 'error';

export interface AdminSessionConfigState {
  config: SessionRouteConfig | null;
  loading: boolean;
  error: string | null;
}

export interface UseAdminSessionsResult {
  sessions: Session[];
  sessionsState: AdminSectionState;
  sessionsError: string | null;
  usage: UsageSessionsResponse | null;
  usageState: AdminSectionState;
  usageError: string | null;
  configs: Record<string, AdminSessionConfigState>;
  refreshing: boolean;
  documentVisible: boolean;
  lastUpdatedAt: number | null;
  refresh: () => void;
}

function initialDocumentVisible(): boolean {
  return typeof document === 'undefined'
    ? true
    : document.visibilityState === 'visible';
}

export function useAdminSessions(
  api: ConsoleApi = consoleApi,
): UseAdminSessionsResult {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [sessionsState, setSessionsState] =
    useState<AdminSectionState>('loading');
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [usage, setUsage] = useState<UsageSessionsResponse | null>(null);
  const [usageState, setUsageState] = useState<AdminSectionState>('loading');
  const [usageError, setUsageError] = useState<string | null>(null);
  const [configs, setConfigs] = useState<
    Record<string, AdminSessionConfigState>
  >({});
  const [refreshing, setRefreshing] = useState(false);
  const [documentVisible, setDocumentVisible] = useState(
    initialDocumentVisible,
  );
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);

  const mountedRef = useRef(true);
  const cycleRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const inFlightRef = useRef(false);
  const hasSessionsRef = useRef(false);
  const hasUsageRef = useRef(false);

  const fetchConfigs = useCallback(
    async (
      sessionList: Session[],
      signal: AbortSignal,
      cycle: number,
    ): Promise<void> => {
      const ids = sessionList.map((session) => session.id).slice(0, 10);
      if (ids.length === 0) {
        if (mountedRef.current && cycle === cycleRef.current) {
          setConfigs({});
        }
        return;
      }
      setConfigs((current) => {
        const next: Record<string, AdminSessionConfigState> = {};
        for (const id of ids) {
          const existing = current[id];
          next[id] = existing
            ? { ...existing, loading: true }
            : { config: null, loading: true, error: null };
        }
        return next;
      });
      await Promise.all(
        ids.map(async (id) => {
          try {
            const config = await api.getSessionConfig(id, signal);
            if (
              !mountedRef.current ||
              cycle !== cycleRef.current ||
              signal.aborted
            ) {
              return;
            }
            setConfigs((current) => ({
              ...current,
              [id]: { config, loading: false, error: null },
            }));
          } catch (caught) {
            if (
              !mountedRef.current ||
              cycle !== cycleRef.current ||
              signal.aborted ||
              isAbortError(caught) ||
              isUnauthorizedError(caught)
            ) {
              return;
            }
            const message = describeConsoleError(caught);
            setConfigs((current) => {
              const existing = current[id];
              return {
                ...current,
                [id]: {
                  config: existing?.config ?? null,
                  loading: false,
                  error: message,
                },
              };
            });
          }
        }),
      );
    },
    [api],
  );

  const runCycle = useCallback(
    async (mode: 'initial' | 'manual' | 'auto'): Promise<void> => {
      if (!mountedRef.current) return;
      if (mode === 'auto' && inFlightRef.current) return;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const cycle = cycleRef.current + 1;
      cycleRef.current = cycle;
      inFlightRef.current = true;
      setRefreshing(true);

      if (!hasSessionsRef.current) {
        setSessionsState('loading');
        setSessionsError(null);
      }
      if (!hasUsageRef.current) {
        setUsageState('loading');
        setUsageError(null);
      }

      const sessionsPromise = (async () => {
        try {
          const fetched = await api.listSessions(controller.signal);
          if (!mountedRef.current || cycle !== cycleRef.current) return;
          hasSessionsRef.current = true;
          setSessions(fetched.sessions);
          setSessionsState('ready');
          setSessionsError(null);
          await fetchConfigs(fetched.sessions, controller.signal, cycle);
        } catch (caught) {
          if (!mountedRef.current || cycle !== cycleRef.current) return;
          if (isAbortError(caught) || isUnauthorizedError(caught)) return;
          const message = describeConsoleError(caught);
          if (hasSessionsRef.current) {
            setSessionsError(message);
          } else {
            setSessionsState('error');
            setSessionsError(message);
          }
        }
      })();

      const usagePromise = (async () => {
        try {
          const fetched = await api.getUsageSessions(controller.signal);
          if (!mountedRef.current || cycle !== cycleRef.current) return;
          hasUsageRef.current = true;
          setUsage(fetched);
          setUsageState('ready');
          setUsageError(null);
        } catch (caught) {
          if (!mountedRef.current || cycle !== cycleRef.current) return;
          if (isAbortError(caught) || isUnauthorizedError(caught)) return;
          const message = describeConsoleError(caught);
          if (hasUsageRef.current) {
            setUsageError(message);
          } else {
            setUsageState('error');
            setUsageError(message);
          }
        }
      })();

      await Promise.all([sessionsPromise, usagePromise]);
      if (!mountedRef.current || cycle !== cycleRef.current) return;
      inFlightRef.current = false;
      setRefreshing(false);
      setLastUpdatedAt(Date.now());
    },
    [api, fetchConfigs],
  );

  useEffect(() => {
    mountedRef.current = true;
    void runCycle('initial');

    const handleVisibility = () => {
      const visible = document.visibilityState === 'visible';
      setDocumentVisible(visible);
      if (visible && mountedRef.current) {
        void runCycle('auto');
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);

    return () => {
      mountedRef.current = false;
      document.removeEventListener('visibilitychange', handleVisibility);
      abortRef.current?.abort();
      abortRef.current = null;
      cycleRef.current += 1;
      inFlightRef.current = false;
    };
  }, [runCycle]);

  useEffect(() => {
    if (!documentVisible) return;
    const timer = setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      if (inFlightRef.current) return;
      void runCycle('auto');
    }, ADMIN_REFRESH_INTERVAL_MS);
    return () => {
      clearInterval(timer);
    };
  }, [documentVisible, runCycle]);

  const refresh = useCallback(() => {
    void runCycle('manual');
  }, [runCycle]);

  return {
    sessions,
    sessionsState,
    sessionsError,
    usage,
    usageState,
    usageError,
    configs,
    refreshing,
    documentVisible,
    lastUpdatedAt,
    refresh,
  };
}
