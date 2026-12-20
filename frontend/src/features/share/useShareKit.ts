import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import {
  ConsoleApiError,
  describeConsoleError,
  isAbortError,
  isSessionNotFoundError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { isDeletionStatus, type SessionStatus } from '@/features/console/types';
import {
  findShareUrlByName,
  resolveShareSelection,
  type SiteShareKit,
  type SiteShareUrl,
} from './share';

export const SHARE_DELETION_UNAVAILABLE_MESSAGE =
  'Share links and QR codes are unavailable while this session is in deletion.';
export const SHARE_NOT_FOUND_MESSAGE =
  'This session could not be found or is no longer available.';

export type ShareKitLoadState = 'loading' | 'ready' | 'error' | 'unavailable';

export interface UseShareKitParams {
  sessionId: string;
  sessionTitle?: string | null;
  sessionStatus?: SessionStatus | null;
  api?: ConsoleApi;
  /** Changes when upstream data (e.g. saved route aliases) changes. */
  refreshKey?: string | number;
}

export interface UseShareKitResult {
  state: ShareKitLoadState;
  share: SiteShareKit | null;
  selectedName: string | null;
  selectedRoute: SiteShareUrl | null;
  errorMessage: string | null;
  unavailableMessage: string | null;
  refreshing: boolean;
  refresh: () => void;
  selectRoute: (name: string) => void;
}

export function useShareKit({
  sessionId,
  sessionTitle = null,
  sessionStatus = null,
  api = consoleApi,
  refreshKey,
}: UseShareKitParams): UseShareKitResult {
  const deletion = isDeletionStatus(sessionStatus ?? undefined);
  const [state, setState] = useState<ShareKitLoadState>(
    deletion ? 'unavailable' : 'loading',
  );
  const [share, setShare] = useState<SiteShareKit | null>(null);
  const [selectedName, setSelectedName] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [unavailableMessage, setUnavailableMessage] = useState<string | null>(
    deletion ? SHARE_DELETION_UNAVAILABLE_MESSAGE : null,
  );
  const [refreshing, setRefreshing] = useState(false);

  const mountedRef = useRef(true);
  const generationRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const apiRef = useRef(api);
  const fallbackTitleRef = useRef<string | null>(sessionTitle);
  const deletionRef = useRef(deletion);
  const sessionIdRef = useRef(sessionId);
  const currentSessionRef = useRef<string | null>(null);
  const lastRefreshKeyRef = useRef(refreshKey);
  const hasDataRef = useRef(false);
  const shareRef = useRef<SiteShareKit | null>(null);
  const selectedNameRef = useRef<string | null>(null);

  useEffect(() => {
    apiRef.current = api;
  }, [api]);
  useEffect(() => {
    fallbackTitleRef.current = sessionTitle;
  }, [sessionTitle]);

  const clearData = useCallback(() => {
    hasDataRef.current = false;
    shareRef.current = null;
    selectedNameRef.current = null;
    setShare(null);
    setSelectedName(null);
  }, []);

  const applyKit = useCallback(
    (kit: SiteShareKit, preferName: string | null) => {
      hasDataRef.current = true;
      shareRef.current = kit;
      const next = resolveShareSelection(kit.urls, preferName);
      selectedNameRef.current = next?.name ?? null;
      setShare(kit);
      setSelectedName(selectedNameRef.current);
    },
    [],
  );

  const runLoad = useCallback(
    async (targetSessionId: string, preserveSelection: boolean) => {
      const controller = new AbortController();
      abortRef.current?.abort();
      abortRef.current = controller;
      const generation = generationRef.current + 1;
      generationRef.current = generation;
      const preferName = preserveSelection ? selectedNameRef.current : null;
      const hadData = hasDataRef.current;
      if (hadData) {
        setRefreshing(true);
      } else {
        setState('loading');
        setRefreshing(false);
      }
      setErrorMessage(null);
      setUnavailableMessage(null);
      try {
        const fallbackTitle = fallbackTitleRef.current;
        const kit = await apiRef.current.getSessionShare(targetSessionId, {
          signal: controller.signal,
          ...(fallbackTitle !== null && fallbackTitle.trim() !== ''
            ? { fallbackTitle }
            : {}),
        });
        if (
          !mountedRef.current ||
          generation !== generationRef.current ||
          controller.signal.aborted ||
          sessionIdRef.current !== targetSessionId
        ) {
          return;
        }
        if (abortRef.current === controller) abortRef.current = null;
        applyKit(kit, preferName);
        setErrorMessage(null);
        setUnavailableMessage(null);
        setRefreshing(false);
        setState('ready');
      } catch (caught) {
        if (
          !mountedRef.current ||
          generation !== generationRef.current ||
          controller.signal.aborted ||
          sessionIdRef.current !== targetSessionId
        ) {
          return;
        }
        if (abortRef.current === controller) abortRef.current = null;
        setRefreshing(false);
        if (isAbortError(caught) || isUnauthorizedError(caught)) return;
        clearData();
        if (
          isSessionNotFoundError(caught) ||
          (caught instanceof ConsoleApiError && caught.status === 404)
        ) {
          setErrorMessage(null);
          setUnavailableMessage(SHARE_NOT_FOUND_MESSAGE);
          setState('unavailable');
          return;
        }
        setUnavailableMessage(null);
        setErrorMessage(describeConsoleError(caught));
        setState('error');
      }
    },
    [applyKit, clearData],
  );

  useEffect(() => {
    mountedRef.current = true;
    const sessionChanged = currentSessionRef.current !== sessionId;
    const refreshKeyChanged = lastRefreshKeyRef.current !== refreshKey;
    currentSessionRef.current = sessionId;
    lastRefreshKeyRef.current = refreshKey;
    sessionIdRef.current = sessionId;
    deletionRef.current = deletion;

    generationRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;

    if (deletion) {
      clearData();
      setErrorMessage(null);
      setRefreshing(false);
      setUnavailableMessage(SHARE_DELETION_UNAVAILABLE_MESSAGE);
      setState('unavailable');
    } else if (sessionChanged) {
      clearData();
      setErrorMessage(null);
      setRefreshing(false);
      setUnavailableMessage(null);
      void runLoad(sessionId, false);
    } else if (refreshKeyChanged) {
      if (hasDataRef.current) {
        void runLoad(sessionId, true);
      } else {
        void runLoad(sessionId, false);
      }
    } else if (!hasDataRef.current) {
      void runLoad(sessionId, false);
    }

    return () => {
      mountedRef.current = false;
      generationRef.current += 1;
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [sessionId, deletion, refreshKey, clearData, runLoad]);

  const refresh = useCallback(() => {
    if (deletionRef.current) return;
    void runLoad(sessionIdRef.current, true);
  }, [runLoad]);

  const selectRoute = useCallback((name: string) => {
    const kit = shareRef.current;
    if (!kit) return;
    const next = findShareUrlByName(kit.urls, name);
    if (!next) return;
    selectedNameRef.current = next.name;
    setSelectedName(next.name);
  }, []);

  const selectedRoute = useMemo(() => {
    if (!share) return null;
    return resolveShareSelection(share.urls, selectedName);
  }, [share, selectedName]);

  return {
    state,
    share,
    selectedName,
    selectedRoute,
    errorMessage,
    unavailableMessage,
    refreshing,
    refresh,
    selectRoute,
  };
}
