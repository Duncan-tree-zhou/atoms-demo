import { useCallback, useEffect, useRef, useState } from 'react';
import type { UsageSessionsResponse } from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import {
  describeConsoleError,
  isAbortError,
  isUnauthorizedError,
} from '@/features/console/errors';
import type { Session } from '@/features/console/types';

export const ADMIN_REFRESH_INTERVAL_MS = 10_000;

export type AdminUsageState = 'loading' | 'ready' | 'error';

export interface UseAdminUsageResult {
  /** Session list used only to resolve friendly titles for usage rows. */
  sessions: Session[];
  usage: UsageSessionsResponse | null;
  usageState: AdminUsageState;
  usageError: string | null;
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

/**
 * Loads token usage for `/admin` with manual Refresh and ~10s visible
 * auto-refresh. Session metadata (`GET /api/sessions`) is fetched in parallel
 * only to resolve session titles; its failure never blocks or breaks token
 * usage monitoring.
 */
export function useAdminUsage(
  api: ConsoleApi = consoleApi,
): UseAdminUsageResult {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [usage, setUsage] = useState<UsageSessionsResponse | null>(null);
  const [usageState, setUsageState] = useState<AdminUsageState>('loading');
  const [usageError, setUsageError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [documentVisible, setDocumentVisible] = useState(
    initialDocumentVisible,
  );
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);

  const mountedRef = useRef(true);
  const cycleRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const inFlightRef = useRef(false);
  const hasUsageRef = useRef(false);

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

      if (!hasUsageRef.current) {
        setUsageState('loading');
        setUsageError(null);
      }

      const sessionsPromise = (async () => {
        try {
          const fetched = await api.listSessions(controller.signal);
          if (!mountedRef.current || cycle !== cycleRef.current) return;
          setSessions(fetched.sessions);
        } catch (caught) {
          // Title lookup is best-effort; token usage stays independent.
          if (
            !mountedRef.current ||
            cycle !== cycleRef.current ||
            isAbortError(caught) ||
            isUnauthorizedError(caught)
          ) {
            return;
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
    [api],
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
    usage,
    usageState,
    usageError,
    refreshing,
    documentVisible,
    lastUpdatedAt,
    refresh,
  };
}
