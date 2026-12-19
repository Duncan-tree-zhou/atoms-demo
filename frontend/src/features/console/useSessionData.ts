import { useCallback, useEffect, useRef, useState } from 'react';
import { type ConsoleApi, consoleApi } from './api';
import { DATA_REFRESH_INTERVAL_MS, isDataCollectionSlug } from './data';
import {
  describeConsoleError,
  isAbortError,
  isSessionNotFoundError,
  isUnauthorizedError,
} from './errors';
import type { SiteDataResponse } from './types';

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
  collection: string | null;
  setCollection: (collection: string | null) => void;
  refresh: () => void;
  loading: boolean;
  refreshing: boolean;
  error: string | null;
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
  const [collection, setCollectionState] = useState<string | null>(
    initialCollection,
  );
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [deletedMessage, setDeletedMessage] = useState<string | null>(null);
  const [documentVisible, setDocumentVisible] = useState(
    initialDocumentVisible,
  );
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);

  const mountedRef = useRef(true);
  const generationRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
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

  const load = useCallback(
    async (requestedCollection: string | null) => {
      if (!mountedRef.current || deletedRef.current) return;
      const generation = generationRef.current + 1;
      generationRef.current = generation;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      refreshingRef.current = true;
      setRefreshing(true);
      if (!hasDataRef.current) setError(null);

      try {
        let response = await api.getSessionData(sessionId, {
          ...(requestedCollection === null
            ? {}
            : { collection: requestedCollection }),
          signal: controller.signal,
        });
        if (!mountedRef.current || generation !== generationRef.current) {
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
          if (!mountedRef.current || generation !== generationRef.current) {
            return;
          }
        }
        hasDataRef.current = true;
        setData(response);
        setLastUpdatedAt(Date.now());
        setError(null);
        setDeletedMessage(null);
        setRefreshing(false);
        refreshingRef.current = false;
        if (abortRef.current === controller) abortRef.current = null;
      } catch (caught) {
        if (!mountedRef.current || generation !== generationRef.current) {
          return;
        }
        if (isAbortError(caught)) return;
        if (isUnauthorizedError(caught)) return;
        if (isSessionNotFoundError(caught)) {
          deletedRef.current = true;
          hasDataRef.current = false;
          setData(null);
          setDeletedMessage(SESSION_DATA_DELETED_MESSAGE);
          setError(null);
          setLastUpdatedAt(null);
          setRefreshing(false);
          refreshingRef.current = false;
          abortRef.current = null;
          callbacksRef.current.onSessionDeleted?.(sessionId);
          return;
        }
        setError(describeConsoleError(caught));
        setRefreshing(false);
        refreshingRef.current = false;
        if (abortRef.current === controller) abortRef.current = null;
      }
    },
    [api, sessionId],
  );

  // Fetch whenever the panel mounts or the selected session changes. On mount
  // (e.g. returning to the Data tab), reuse the page-session collection filter;
  // a session change always resets the filter back to All collections.
  useEffect(() => {
    mountedRef.current = true;
    generationRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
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
    setRefreshing(false);
    setError(null);
    setDeletedMessage(null);
    setLastUpdatedAt(null);
    void load(nextCollection);
    if (sessionChanged) {
      callbacksRef.current.onCollectionChange?.(nextCollection);
    }
    return () => {
      mountedRef.current = false;
      generationRef.current += 1;
      abortRef.current?.abort();
      abortRef.current = null;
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

  // Auto-refresh every ~5s only while the panel is mounted (Data tab active),
  // the session exists, and the document is visible.
  useEffect(() => {
    if (deletedMessage !== null || !documentVisible) return;
    const timer = setInterval(() => {
      if (!mountedRef.current || deletedRef.current) return;
      if (document.visibilityState !== 'visible') return;
      if (refreshingRef.current) return;
      void load(collectionRef.current);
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

  const loading = data === null && error === null && deletedMessage === null;

  return {
    data,
    collection,
    setCollection,
    refresh,
    loading,
    refreshing,
    error,
    deletedMessage,
    documentVisible,
    lastUpdatedAt,
  };
}
