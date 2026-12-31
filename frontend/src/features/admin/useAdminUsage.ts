import { useCallback, useEffect, useRef, useState } from 'react';
import type {
  AdminOverviewResponse,
  AdminUserSummary,
  UsageSessionsResponse,
} from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import {
  describeConsoleError,
  isAbortError,
  isForbiddenError,
  isUnauthorizedError,
} from '@/features/console/errors';

export const ADMIN_REFRESH_INTERVAL_MS = 10_000;

export type AdminUsageState = 'loading' | 'ready' | 'error';

export interface UseAdminUsageResult {
  overview: AdminOverviewResponse | null;
  overviewState: AdminUsageState;
  overviewError: string | null;
  users: AdminUserSummary[];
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
 * Loads global overview KPIs (`GET /api/admin/overview`), token usage
 * (`GET /api/usage/sessions` with optional `owner_id`), and owner options
 * (`GET /api/admin/users`) for `/admin` with manual Refresh and ~10s visible
 * auto-refresh. Overview, usage, and owner-filter failures are isolated so
 * each section stays resilient.
 */
export function useAdminUsage(
  api: ConsoleApi = consoleApi,
  ownerId = '',
): UseAdminUsageResult {
  const [overview, setOverview] = useState<AdminOverviewResponse | null>(null);
  const [overviewState, setOverviewState] =
    useState<AdminUsageState>('loading');
  const [overviewError, setOverviewError] = useState<string | null>(null);
  const [users, setUsers] = useState<AdminUserSummary[]>([]);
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
  const hasOverviewRef = useRef(false);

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

      if (!hasOverviewRef.current) {
        setOverviewState('loading');
        setOverviewError(null);
      }
      if (!hasUsageRef.current) {
        setUsageState('loading');
        setUsageError(null);
      }

      const overviewPromise = (async () => {
        try {
          const fetched = await api.getAdminOverview(controller.signal);
          if (!mountedRef.current || cycle !== cycleRef.current) return;
          hasOverviewRef.current = true;
          setOverview(fetched);
          setOverviewState('ready');
          setOverviewError(null);
        } catch (caught) {
          if (!mountedRef.current || cycle !== cycleRef.current) return;
          if (
            isAbortError(caught) ||
            isUnauthorizedError(caught) ||
            isForbiddenError(caught)
          ) {
            return;
          }
          const message = describeConsoleError(caught);
          if (hasOverviewRef.current) {
            setOverviewError(message);
          } else {
            setOverviewState('error');
            setOverviewError(message);
          }
        }
      })();

      const usersPromise = (async () => {
        try {
          const fetched = await api.listAdminUsers(controller.signal);
          if (!mountedRef.current || cycle !== cycleRef.current) return;
          setUsers(fetched.users);
        } catch (caught) {
          if (
            !mountedRef.current ||
            cycle !== cycleRef.current ||
            isAbortError(caught) ||
            isUnauthorizedError(caught) ||
            isForbiddenError(caught)
          ) {
            return;
          }
        }
      })();

      const usagePromise = (async () => {
        try {
          const trimmedOwner = ownerId.trim();
          const fetched = await api.getUsageSessions(
            trimmedOwner === ''
              ? controller.signal
              : { ownerId: trimmedOwner, signal: controller.signal },
          );
          if (!mountedRef.current || cycle !== cycleRef.current) return;
          hasUsageRef.current = true;
          setUsage(fetched);
          setUsageState('ready');
          setUsageError(null);
        } catch (caught) {
          if (!mountedRef.current || cycle !== cycleRef.current) return;
          if (
            isAbortError(caught) ||
            isUnauthorizedError(caught) ||
            isForbiddenError(caught)
          ) {
            return;
          }
          const message = describeConsoleError(caught);
          if (hasUsageRef.current) {
            setUsageError(message);
          } else {
            setUsageState('error');
            setUsageError(message);
          }
        }
      })();

      await Promise.all([overviewPromise, usersPromise, usagePromise]);
      if (!mountedRef.current || cycle !== cycleRef.current) return;
      inFlightRef.current = false;
      setRefreshing(false);
      setLastUpdatedAt(Date.now());
    },
    [api, ownerId],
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
    overview,
    overviewState,
    overviewError,
    users,
    usage,
    usageState,
    usageError,
    refreshing,
    documentVisible,
    lastUpdatedAt,
    refresh,
  };
}
