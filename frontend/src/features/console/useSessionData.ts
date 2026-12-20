import { useCallback, useEffect, useRef, useState } from 'react';
import { type ConsoleApi, consoleApi } from './api';
import { DATA_REFRESH_INTERVAL_MS, isDataCollectionSlug } from './data';
import {
  describeConsoleError,
  isAbortError,
  isSessionNotFoundError,
  isUnauthorizedError,
} from './errors';
import type { SiteDataResponse, SiteDataStatsResponse } from './types';

export const SESSION_DATA_DELETED_MESSAGE =
  'This session was deleted. Website data is no longer available.';

export interface UseSessionDataParams {
  sessionId: string;
  api?: ConsoleApi;
  onSessionDeleted?: (sessionId: string) => void;
  initialCollection?: string | null;
  onCollectionChange?: (collection: string | null) => void;
}

export interface UseSessionDataResult {
  data: SiteDataResponse | null;
  stats: SiteDataStatsResponse | null;
  collection: string | null;
  setCollection: (collection: string | null) => void;
  refresh: () => void;
  retryStats: () => void;
  loading: boolean;
  statsLoading: boolean;
  refreshing: boolean;
  error: string | null;
  statsError: string | null;
  deletedMessage: string | null;
  documentVisible: boolean;
  lastUpdatedAt: number | null;
}

function initialDocumentVisible(): boolean {
  return typeof document === 'undefined'
    ? true
    : document.visibilityState === 'visible';
}

export function useSessionData({
  sessionId,
  api = consoleApi,
  onSessionDeleted,
  initialCollection = null,
  onCollectionChange,
}: UseSessionDataParams): UseSessionDataResult {
  const [data, setData] = useState<SiteDataResponse | null>(null);
  const [stats, setStats] = useState<SiteDataStatsResponse | null>(null);
  const [collection, setCollectionState] = useState<string | null>(
    initialCollection,
  );
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statsError, setStatsError] = useState<string | null>(null);
  const [deletedMessage, setDeletedMessage] = useState<string | null>(null);
  const [documentVisible, setDocumentVisible] = useState(
    initialDocumentVisible,
  );
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);

  const mountedRef = useRef(true);
  const dataGenerationRef = useRef(0);
  const statsGenerationRef = useRef(0);
  const dataAbortRef = useRef<AbortController | null>(null);
  const statsAbortRef = useRef<AbortController | null>(null);
  const dataInFlightRef = useRef(false);
  const statsInFlightRef = useRef(false);
  const refreshingRef = useRef(false);
  const collectionRef = useRef<string | null>(initialCollection);
  const initialCollectionRef = useRef<string | null>(initialCollection);
  const previousSessionIdRef = useRef<string | null>(null);
  const deletedRef = useRef(false);
  const hasDataRef = useRef(false);
  const callbacksRef = useRef({ onSessionDeleted, onCollectionChange });

  useEffect(() => {
    callbacksRef.current = { onSessionDeleted, onCollectionChange };
  }, [onSessionDeleted, onCollectionChange]);

  const syncRefreshing = useCallback(() => {
    const next = dataInFlightRef.current || statsInFlightRef.current;
    if (refreshingRef.current === next) return;
    refreshingRef.current = next;
    if (mountedRef.current) setRefreshing(next);
  }, []);

  const handleSessionDeleted = useCallback(() => {
    if (deletedRef.current) return;
    deletedRef.current = true;
    hasDataRef.current = false;
    dataGenerationRef.current += 1;
    statsGenerationRef.current += 1;
    dataInFlightRef.current = false;
    statsInFlightRef.current = false;
    refreshingRef.current = false;
    dataAbortRef.current?.abort();
    dataAbortRef.current = null;
    statsAbortRef.current?.abort();
    statsAbortRef.current = null;
    if (mountedRef.current) {
      setData(null);
      setStats(null);
      setDeletedMessage(SESSION_DATA_DELETED_MESSAGE);
      setError(null);
      setStatsError(null);
      setLastUpdatedAt(null);
      setRefreshing(false);
      callbacksRef.current.onSessionDeleted?.(sessionId);
    }
  }, [sessionId]);

  const loadStats = useCallback(async () => {
    if (!mountedRef.current || deletedRef.current) return;
    statsAbortRef.current?.abort();
    const controller = new AbortController();
    statsAbortRef.current = controller;
    const generation = statsGenerationRef.current + 1;
    statsGenerationRef.current = generation;
    statsInFlightRef.current = true;
    setStatsError(null);
    syncRefreshing();
    try {
      const response = await api.getSessionDataStats(
        sessionId,
        controller.signal,
      );
      if (
        !mountedRef.current ||
        generation !== statsGenerationRef.current ||
        controller.signal.aborted ||
        deletedRef.current
      ) {
        return;
      }
      setStats(response);
      setStatsError(null);
    } catch (caught) {
      if (
        !mountedRef.current ||
        generation !== statsGenerationRef.current ||
        controller.signal.aborted
      ) {
        return;
      }
      if (isAbortError(caught) || isUnauthorizedError(caught)) return;
      // Stats failures stay isolated from the records table and session
      // lifecycle; the records request owns 404/session-deleted handling.
      setStatsError(describeConsoleError(caught));
    } finally {
      if (statsAbortRef.current === controller) statsAbortRef.current = null;
      if (generation === statsGenerationRef.current) {
        statsInFlightRef.current = false;
        syncRefreshing();
      }
    }
  }, [api, sessionId, syncRefreshing]);

  const loadData = useCallback(
    async (requestedCollection: string | null) => {
      if (!mountedRef.current || deletedRef.current) return;
      dataAbortRef.current?.abort();
      const controller = new AbortController();
      dataAbortRef.current = controller;
      const generation = dataGenerationRef.current + 1;
      dataGenerationRef.current = generation;
      dataInFlightRef.current = true;
      if (!hasDataRef.current) setError(null);
      syncRefreshing();

      try {
        let response = await api.getSessionData(sessionId, {
          ...(requestedCollection === null
            ? {}
            : { collection: requestedCollection }),
          signal: controller.signal,
        });
        if (
          !mountedRef.current ||
          generation !== dataGenerationRef.current ||
          controller.signal.aborted ||
          deletedRef.current
        ) {
          return;
        }
        if (
          requestedCollection !== null &&
          !response.collections.some(
            (item) => item.name === requestedCollection,
          )
        ) {
          // The selected collection disappeared between refreshes: fall back
          // to All collections safely and fetch the unfiltered view.
          collectionRef.current = null;
          setCollectionState(null);
          callbacksRef.current.onCollectionChange?.(null);
          response = await api.getSessionData(sessionId, {
            signal: controller.signal,
          });
          if (
            !mountedRef.current ||
            generation !== dataGenerationRef.current ||
            controller.signal.aborted ||
            deletedRef.current
          ) {
            return;
          }
        }
        hasDataRef.current = true;
        setData(response);
        setLastUpdatedAt(Date.now());
        setError(null);
        setDeletedMessage(null);
      } catch (caught) {
        if (
          !mountedRef.current ||
          generation !== dataGenerationRef.current ||
          controller.signal.aborted
        ) {
          return;
        }
        if (isAbortError(caught)) return;
        if (isUnauthorizedError(caught)) return;
        if (isSessionNotFoundError(caught)) {
          handleSessionDeleted();
          return;
        }
        setError(describeConsoleError(caught));
      } finally {
        if (dataAbortRef.current === controller) dataAbortRef.current = null;
        if (generation === dataGenerationRef.current) {
          dataInFlightRef.current = false;
          syncRefreshing();
        }
      }
    },
    [api, handleSessionDeleted, sessionId, syncRefreshing],
  );

  const load = useCallback(
    (
      requestedCollection: string | null,
      options: { keepStatsInFlight?: boolean } = {},
    ) => {
      if (!mountedRef.current || deletedRef.current) return;
      void loadData(requestedCollection);
      // Manual Refresh, visibility resume, filter changes and session changes
      // abort/restart both requests. Background auto-refresh ticks leave a slow
      // in-flight stats request alone instead of aborting it every 5s.
      if (options.keepStatsInFlight && statsInFlightRef.current) return;
      void loadStats();
    },
    [loadData, loadStats],
  );

  // Fetch whenever the panel mounts or the selected session changes. On mount
  // (e.g. returning to the Data tab), reuse the page-session collection filter;
  // a session change always resets the filter back to All collections.
  useEffect(() => {
    mountedRef.current = true;
    dataGenerationRef.current += 1;
    statsGenerationRef.current += 1;
    dataAbortRef.current?.abort();
    statsAbortRef.current?.abort();
    dataAbortRef.current = null;
    statsAbortRef.current = null;
    dataInFlightRef.current = false;
    statsInFlightRef.current = false;
    refreshingRef.current = false;
    const previousSessionId = previousSessionIdRef.current;
    const sessionChanged = previousSessionId !== sessionId;
    const nextCollection =
      previousSessionId === null
        ? initialCollectionRef.current
        : previousSessionId === sessionId
          ? collectionRef.current
          : null;
    previousSessionIdRef.current = sessionId;
    collectionRef.current = nextCollection;
    deletedRef.current = false;
    hasDataRef.current = false;
    setCollectionState(nextCollection);
    setData(null);
    setStats(null);
    setRefreshing(false);
    setError(null);
    setStatsError(null);
    setDeletedMessage(null);
    setLastUpdatedAt(null);
    void load(nextCollection);
    if (sessionChanged) {
      callbacksRef.current.onCollectionChange?.(nextCollection);
    }
    return () => {
      mountedRef.current = false;
      dataGenerationRef.current += 1;
      statsGenerationRef.current += 1;
      dataAbortRef.current?.abort();
      statsAbortRef.current?.abort();
      dataAbortRef.current = null;
      statsAbortRef.current = null;
      dataInFlightRef.current = false;
      statsInFlightRef.current = false;
      refreshingRef.current = false;
    };
  }, [load, sessionId]);

  // Re-fetch when returning to the Data tab's document visibility.
  useEffect(() => {
    const handleVisibility = () => {
      const visible = initialDocumentVisible();
      setDocumentVisible(visible);
      if (visible && mountedRef.current && !deletedRef.current) {
        void load(collectionRef.current);
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);
    return () => {
      document.removeEventListener('visibilitychange', handleVisibility);
    };
  }, [load]);

  // Auto-refresh data and stats every ~5s only while the panel is mounted (Data
  // tab active), the session exists, and the document is visible.
  useEffect(() => {
    if (deletedMessage !== null || !documentVisible) return;
    const timer = setInterval(() => {
      if (!mountedRef.current || deletedRef.current) return;
      if (document.visibilityState !== 'visible') return;
      // Preserve the existing no-overlap guarantee for records refreshes;
      // a slow stats request must not suppress the next data tick. Do not
      // abort/restart an in-flight stats request from the background tick.
      if (dataInFlightRef.current) return;
      void load(collectionRef.current, { keepStatsInFlight: true });
    }, DATA_REFRESH_INTERVAL_MS);
    return () => {
      clearInterval(timer);
    };
  }, [deletedMessage, documentVisible, load]);

  const setCollection = useCallback(
    (next: string | null) => {
      if (deletedRef.current) return;
      if (next !== null && !isDataCollectionSlug(next)) return;
      if (next === collectionRef.current) return;
      collectionRef.current = next;
      setCollectionState(next);
      callbacksRef.current.onCollectionChange?.(next);
      void load(next);
    },
    [load],
  );

  const refresh = useCallback(() => {
    if (deletedRef.current) return;
    void load(collectionRef.current);
  }, [load]);

  const retryStats = useCallback(() => {
    if (deletedRef.current) return;
    void loadStats();
  }, [loadStats]);

  const loading = data === null && error === null && deletedMessage === null;
  const statsLoading =
    stats === null && statsError === null && deletedMessage === null;

  return {
    data,
    stats,
    collection,
    setCollection,
    refresh,
    retryStats,
    loading,
    statsLoading,
    refreshing,
    error,
    statsError,
    deletedMessage,
    documentVisible,
    lastUpdatedAt,
  };
}
