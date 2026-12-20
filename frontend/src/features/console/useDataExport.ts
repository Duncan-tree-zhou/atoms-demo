import { useCallback, useEffect, useRef, useState } from 'react';
import { type ConsoleApi, consoleApi } from './api';
import { isDataCollectionSlug } from './data';
import {
  describeConsoleError,
  isAbortError,
  isUnauthorizedError,
} from './errors';

const OBJECT_URL_REVOKE_DELAY_MS = 750;

export interface DataExportError {
  message: string;
  collection: string | null;
}

export interface UseDataExportParams {
  sessionId: string;
  collection: string | null;
  api?: ConsoleApi;
  enabled?: boolean;
}

export interface UseDataExportResult {
  exporting: boolean;
  error: DataExportError | null;
  exportCurrent: () => void;
  retry: () => void;
}

/**
 * Handles authenticated CSV export downloads for the Data tab. Keeps the last
 * attempted collection so Retry re-exports the same filter, prevents duplicate
 * concurrent clicks, aborts on session switch/unmount, and revokes object URLs.
 */
export function useDataExport({
  sessionId,
  collection,
  api = consoleApi,
  enabled = true,
}: UseDataExportParams): UseDataExportResult {
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState<DataExportError | null>(null);

  const mountedRef = useRef(true);
  const exportingRef = useRef(false);
  const generationRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const sessionIdRef = useRef(sessionId);
  const collectionRef = useRef<string | null>(collection);
  const enabledRef = useRef(enabled);
  const apiRef = useRef(api);
  const pendingUrlsRef = useRef<Map<ReturnType<typeof setTimeout>, string>>(
    new Map(),
  );

  useEffect(() => {
    apiRef.current = api;
  }, [api]);
  const lastCollectionRef = useRef<string | null>(collection);
  useEffect(() => {
    collectionRef.current = collection;
    if (lastCollectionRef.current === collection) return;
    lastCollectionRef.current = collection;
    // A stale export error/Retry belongs to the previously selected filter.
    setError(null);
  }, [collection]);
  useEffect(() => {
    enabledRef.current = enabled;
  }, [enabled]);
  useEffect(() => {
    sessionIdRef.current = sessionId;
  }, [sessionId]);

  const revokePendingUrls = useCallback(() => {
    for (const [timer, objectUrl] of pendingUrlsRef.current) {
      clearTimeout(timer);
      try {
        URL.revokeObjectURL(objectUrl);
      } catch {
        // Ignore environments without object URL support.
      }
    }
    pendingUrlsRef.current.clear();
  }, []);

  const triggerDownload = useCallback((blob: Blob, filename: string) => {
    const objectUrl = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.rel = 'noopener';
    anchor.style.display = 'none';
    let clicked = false;
    document.body.appendChild(anchor);
    try {
      anchor.click();
      clicked = true;
    } finally {
      anchor.remove();
      if (!clicked) {
        try {
          URL.revokeObjectURL(objectUrl);
        } catch {
          // Ignore environments without object URL support.
        }
      }
    }
    if (clicked) {
      const timer = setTimeout(() => {
        pendingUrlsRef.current.delete(timer);
        try {
          URL.revokeObjectURL(objectUrl);
        } catch {
          // Ignore environments without object URL support.
        }
      }, OBJECT_URL_REVOKE_DELAY_MS);
      pendingUrlsRef.current.set(timer, objectUrl);
    }
  }, []);

  const startExport = useCallback(
    async (targetCollection: string | null) => {
      if (!enabledRef.current || exportingRef.current) return;
      const session = sessionIdRef.current;
      const generation = generationRef.current + 1;
      generationRef.current = generation;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      exportingRef.current = true;
      setExporting(true);
      setError(null);
      try {
        const result = await apiRef.current.exportSessionDataCsv(session, {
          ...(targetCollection === null
            ? {}
            : { collection: targetCollection }),
          signal: controller.signal,
        });
        if (
          !mountedRef.current ||
          generation !== generationRef.current ||
          controller.signal.aborted ||
          sessionIdRef.current !== session
        ) {
          return;
        }
        if (abortRef.current === controller) abortRef.current = null;
        triggerDownload(result.blob, result.filename);
        exportingRef.current = false;
        setExporting(false);
      } catch (caught) {
        if (
          !mountedRef.current ||
          generation !== generationRef.current ||
          controller.signal.aborted ||
          sessionIdRef.current !== session
        ) {
          return;
        }
        if (abortRef.current === controller) abortRef.current = null;
        exportingRef.current = false;
        setExporting(false);
        if (isAbortError(caught) || isUnauthorizedError(caught)) return;
        setError({
          message: describeConsoleError(caught),
          collection: targetCollection,
        });
      }
    },
    [triggerDownload],
  );

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      generationRef.current += 1;
      abortRef.current?.abort();
      abortRef.current = null;
      exportingRef.current = false;
      revokePendingUrls();
    };
  }, [revokePendingUrls]);

  // Reset in-flight/error/download state when the selected session changes.
  const lastSessionRef = useRef(sessionId);
  useEffect(() => {
    if (lastSessionRef.current === sessionId) return;
    lastSessionRef.current = sessionId;
    generationRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
    exportingRef.current = false;
    setExporting(false);
    setError(null);
    revokePendingUrls();
  }, [sessionId, revokePendingUrls]);

  const exportCurrent = useCallback(() => {
    const current = collectionRef.current;
    const target = isDataCollectionSlug(current) ? current : null;
    void startExport(target);
  }, [startExport]);

  const retry = useCallback(() => {
    const target = error?.collection ?? null;
    void startExport(isDataCollectionSlug(target) ? target : null);
  }, [error?.collection, startExport]);

  return { exporting, error, exportCurrent, retry };
}
