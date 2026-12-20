import { useCallback, useEffect, useRef, useState } from 'react';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import {
  describeConsoleError,
  isAbortError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { SHARE_QR_SIZE, type SiteShareUrl } from './share';

export type ShareQrPreviewState = 'idle' | 'loading' | 'ready' | 'error';

export interface UseShareQrPreviewParams {
  sessionId: string;
  route: SiteShareUrl | null;
  enabled: boolean;
  api?: ConsoleApi;
}

export interface UseShareQrPreviewResult {
  state: ShareQrPreviewState;
  objectUrl: string | null;
  errorMessage: string | null;
  retry: () => void;
}

export function useShareQrPreview({
  sessionId,
  route,
  enabled,
  api = consoleApi,
}: UseShareQrPreviewParams): UseShareQrPreviewResult {
  const routeKey = route === null ? null : `${route.name}\u0000${route.url}`;
  const routeName = route?.name ?? null;
  const [state, setState] = useState<ShareQrPreviewState>('idle');
  const [objectUrl, setObjectUrl] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const generationRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const objectUrlRef = useRef<string | null>(null);
  const apiRef = useRef(api);
  const sessionIdRef = useRef(sessionId);
  const routeNameRef = useRef<string | null>(routeName);
  const routeKeyRef = useRef<string | null>(routeKey);
  const enabledRef = useRef(enabled);

  useEffect(() => {
    apiRef.current = api;
  }, [api]);

  const revokeObjectUrl = useCallback(() => {
    if (objectUrlRef.current !== null) {
      const current = objectUrlRef.current;
      objectUrlRef.current = null;
      try {
        URL.revokeObjectURL(current);
      } catch {
        // Ignore environments without object URL support.
      }
    }
  }, []);

  const load = useCallback(async () => {
    const targetSession = sessionIdRef.current;
    const targetRoute = routeNameRef.current;
    const targetKey = routeKeyRef.current;
    if (!enabledRef.current || targetRoute === null || targetKey === null) {
      return;
    }
    const controller = new AbortController();
    abortRef.current?.abort();
    abortRef.current = controller;
    const generation = generationRef.current + 1;
    generationRef.current = generation;
    revokeObjectUrl();
    setObjectUrl(null);
    setErrorMessage(null);
    setState('loading');
    try {
      const blob = await apiRef.current.getSessionShareQr(targetSession, {
        route: targetRoute,
        format: 'png',
        size: SHARE_QR_SIZE,
        signal: controller.signal,
      });
      if (
        !mountedRef.current ||
        generation !== generationRef.current ||
        controller.signal.aborted ||
        sessionIdRef.current !== targetSession ||
        routeKeyRef.current !== targetKey
      ) {
        return;
      }
      if (abortRef.current === controller) abortRef.current = null;
      const nextUrl = URL.createObjectURL(blob);
      objectUrlRef.current = nextUrl;
      setObjectUrl(nextUrl);
      setErrorMessage(null);
      setState('ready');
    } catch (caught) {
      if (
        !mountedRef.current ||
        generation !== generationRef.current ||
        controller.signal.aborted ||
        sessionIdRef.current !== targetSession ||
        routeKeyRef.current !== targetKey
      ) {
        return;
      }
      if (abortRef.current === controller) abortRef.current = null;
      if (isAbortError(caught) || isUnauthorizedError(caught)) return;
      setObjectUrl(null);
      setErrorMessage(describeConsoleError(caught));
      setState('error');
    }
  }, [revokeObjectUrl]);

  useEffect(() => {
    mountedRef.current = true;
    sessionIdRef.current = sessionId;
    routeKeyRef.current = routeKey;
    routeNameRef.current = routeName;
    enabledRef.current = enabled;
    generationRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
    revokeObjectUrl();
    setObjectUrl(null);
    setErrorMessage(null);
    if (enabled && routeName !== null) {
      void load();
    } else {
      setState('idle');
    }
    return () => {
      mountedRef.current = false;
      generationRef.current += 1;
      abortRef.current?.abort();
      abortRef.current = null;
      revokeObjectUrl();
    };
  }, [sessionId, routeKey, routeName, enabled, load, revokeObjectUrl]);

  const retry = useCallback(() => {
    if (!enabledRef.current || routeNameRef.current === null) return;
    void load();
  }, [load]);

  return { state, objectUrl, errorMessage, retry };
}
