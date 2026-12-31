import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  type ConsoleApi,
  consoleApi,
  type MediaAssetUpdateBody,
  type MediaUploadProgress,
} from './api';
import {
  ConsoleApiError,
  describeMediaError,
  isAbortError,
  isUnauthorizedError,
} from './errors';
import {
  computeQuotaFromAssets,
  MEDIA_SESSION_MAX_ASSETS,
  MEDIA_SESSION_QUOTA_BYTES,
  sortMediaAssets,
  validateMediaFileForUpload,
} from './media-assets';
import type {
  MediaAsset,
  MediaAssetKind,
  MediaAssetStatus,
  MediaDeleteResult,
  MediaQuota,
} from './types';

export const ASSET_PROCESSING_POLL_INTERVAL_MS = 2000;
const ASSET_PROCESSING_MAX_POLL_ATTEMPTS = 60;

export interface ActiveMediaUpload {
  localId: string;
  filename: string;
  sizeBytes: number;
  kind: MediaAssetKind;
  assetId: string | null;
  uploadId: string | null;
  uploadedBytes: number;
  totalBytes: number;
  percent: number;
  partNo: number;
  totalParts: number;
  phase: MediaUploadProgress['phase'];
  source: 'assets' | 'composer';
}

export interface MediaUploadFeedbackError {
  id: string;
  filename: string;
  message: string;
  source: 'assets' | 'composer';
}

export interface PublishedDeleteNotice {
  assetId: string;
  displayName: string;
}

export interface UseSessionAssetsParams {
  sessionId: string;
  enabled: boolean;
  disabled: boolean;
  api?: ConsoleApi;
  processingPollIntervalMs?: number;
}

export interface UploadFilesOptions {
  source?: 'assets' | 'composer';
  onAssetReady?: (asset: MediaAsset) => void;
}

export interface UseSessionAssetsResult {
  assets: MediaAsset[];
  quota: MediaQuota;
  loading: boolean;
  refreshing: boolean;
  error: string | null;
  activeUploads: ActiveMediaUpload[];
  uploadErrors: MediaUploadFeedbackError[];
  publishedDeleteNotice: PublishedDeleteNotice | null;
  refresh: () => Promise<void>;
  uploadFiles: (
    files: readonly File[] | FileList,
    options?: UploadFilesOptions,
  ) => Promise<MediaAsset[]>;
  reportUploadError: (
    filename: string,
    message: string,
    source: 'assets' | 'composer',
  ) => void;
  cancelUpload: (localId: string) => void;
  dismissUploadError: (errorId: string) => void;
  clearPublishedDeleteNotice: () => void;
  updateAsset: (
    assetId: string,
    body: MediaAssetUpdateBody,
  ) => Promise<MediaAsset>;
  deleteAsset: (assetId: string) => Promise<MediaDeleteResult>;
  handleAssetUpdated: (incomingSessionId: string, asset: MediaAsset) => void;
  handleAssetDeleted: (incomingSessionId: string, assetId: string) => void;
  handleSocketReady: (incomingSessionId: string, isReconnect: boolean) => void;
}

interface QuotaLimits {
  limit_bytes: number;
  max_assets: number;
}

const DEFAULT_QUOTA_LIMITS: QuotaLimits = {
  limit_bytes: MEDIA_SESSION_QUOTA_BYTES,
  max_assets: MEDIA_SESSION_MAX_ASSETS,
};

const ASSET_STATUS_RANK: Record<MediaAssetStatus, number> = {
  uploading: 0,
  processing: 1,
  ready: 2,
  failed: 2,
  deleting: 3,
  deleted: 4,
};

function shouldApplyIncomingAsset(
  existing: MediaAsset | undefined,
  incoming: MediaAsset,
): boolean {
  if (!existing) return true;
  const existingRank = ASSET_STATUS_RANK[existing.status];
  const incomingRank = ASSET_STATUS_RANK[incoming.status];
  if (incomingRank < existingRank) return false;
  if (incomingRank > existingRank) return true;
  const existingMs = Date.parse(existing.updated_at);
  const incomingMs = Date.parse(incoming.updated_at);
  if (
    Number.isFinite(existingMs) &&
    Number.isFinite(incomingMs) &&
    incomingMs < existingMs
  ) {
    return false;
  }
  return true;
}

function mergeIncomingAsset(
  current: MediaAsset[],
  incoming: MediaAsset,
): MediaAsset[] {
  if (incoming.status === 'deleted' || incoming.status === 'deleting') {
    return current.filter((item) => item.id !== incoming.id);
  }
  const existing = current.find((item) => item.id === incoming.id);
  if (!shouldApplyIncomingAsset(existing, incoming)) {
    return current;
  }
  if (existing) {
    return current.map((item) => (item.id === incoming.id ? incoming : item));
  }
  return sortMediaAssets([incoming, ...current]);
}

export function useSessionAssets({
  sessionId,
  enabled,
  disabled,
  api = consoleApi,
  processingPollIntervalMs = ASSET_PROCESSING_POLL_INTERVAL_MS,
}: UseSessionAssetsParams): UseSessionAssetsResult {
  const [assets, setAssets] = useState<MediaAsset[]>([]);
  const [quotaLimits, setQuotaLimits] =
    useState<QuotaLimits>(DEFAULT_QUOTA_LIMITS);
  const [hasLoaded, setHasLoaded] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeUploads, setActiveUploads] = useState<ActiveMediaUpload[]>([]);
  const [uploadErrors, setUploadErrors] = useState<MediaUploadFeedbackError[]>(
    [],
  );
  const [publishedDeleteNotice, setPublishedDeleteNotice] =
    useState<PublishedDeleteNotice | null>(null);

  const mountedRef = useRef(true);
  const sessionIdRef = useRef(sessionId);
  const disabledRef = useRef(disabled);
  const fetchAbortRef = useRef<AbortController | null>(null);
  const fetchGenerationRef = useRef(0);
  const uploadControllersRef = useRef<Map<string, AbortController>>(new Map());
  const pendingReadyCallbacksRef = useRef<
    Map<string, (asset: MediaAsset) => void>
  >(new Map());
  const uploadSeqRef = useRef(0);
  const assetsRef = useRef<MediaAsset[]>(assets);

  useEffect(() => {
    assetsRef.current = assets;
  }, [assets]);

  useEffect(() => {
    disabledRef.current = disabled;
  }, [disabled]);

  const quota = useMemo(
    () =>
      computeQuotaFromAssets(assets, {
        used_bytes: 0,
        asset_count: 0,
        limit_bytes: quotaLimits.limit_bytes,
        max_assets: quotaLimits.max_assets,
      }),
    [assets, quotaLimits.limit_bytes, quotaLimits.max_assets],
  );

  const abortAllUploads = useCallback(() => {
    for (const controller of uploadControllersRef.current.values()) {
      controller.abort();
    }
    uploadControllersRef.current.clear();
    pendingReadyCallbacksRef.current.clear();
  }, []);

  const fetchAssets = useCallback(
    async (options: { silent?: boolean } = {}) => {
      const targetSessionId = sessionId;
      fetchAbortRef.current?.abort();
      const controller = new AbortController();
      fetchAbortRef.current = controller;
      const generation = fetchGenerationRef.current + 1;
      fetchGenerationRef.current = generation;
      if (!options.silent) {
        setRefreshing(true);
      }
      try {
        const result = await api.listSessionAssets(targetSessionId, {
          signal: controller.signal,
        });
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          sessionIdRef.current !== targetSessionId ||
          generation !== fetchGenerationRef.current
        ) {
          return;
        }
        const sorted = sortMediaAssets(result.assets);
        setAssets(sorted);
        setQuotaLimits({
          limit_bytes: result.quota.limit_bytes,
          max_assets: result.quota.max_assets,
        });
        setHasLoaded(true);
        setError(null);

        // Drain any Composer auto-insert callbacks that finished while WS was
        // disconnected and recovered via reconnect hydration.
        for (const [assetId, callback] of [
          ...pendingReadyCallbacksRef.current.entries(),
        ]) {
          const hydrated = sorted.find((item) => item.id === assetId);
          if (
            !hydrated ||
            hydrated.status === 'failed' ||
            hydrated.status === 'deleted' ||
            hydrated.status === 'deleting'
          ) {
            pendingReadyCallbacksRef.current.delete(assetId);
          } else if (hydrated.status === 'ready') {
            pendingReadyCallbacksRef.current.delete(assetId);
            callback(hydrated);
          }
        }
      } catch (caught) {
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          sessionIdRef.current !== targetSessionId ||
          generation !== fetchGenerationRef.current
        ) {
          return;
        }
        if (isAbortError(caught) || isUnauthorizedError(caught)) return;
        setHasLoaded(true);
        if (!options.silent) {
          setError(describeMediaError(caught));
        }
      } finally {
        if (fetchAbortRef.current === controller) {
          fetchAbortRef.current = null;
        }
        if (
          mountedRef.current &&
          generation === fetchGenerationRef.current &&
          !options.silent
        ) {
          setRefreshing(false);
        }
      }
    },
    [api, sessionId],
  );

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      fetchAbortRef.current?.abort();
      fetchAbortRef.current = null;
      abortAllUploads();
    };
  }, [abortAllUploads]);

  // Reset per-session state and abort stale requests/uploads on session switch.
  useEffect(() => {
    sessionIdRef.current = sessionId;
    fetchGenerationRef.current += 1;
    fetchAbortRef.current?.abort();
    fetchAbortRef.current = null;
    abortAllUploads();
    setAssets([]);
    setQuotaLimits(DEFAULT_QUOTA_LIMITS);
    setHasLoaded(false);
    setRefreshing(false);
    setError(null);
    setActiveUploads([]);
    setUploadErrors([]);
    setPublishedDeleteNotice(null);
  }, [abortAllUploads, sessionId]);

  // Hydrate when the session is loaded/ready or switched.
  useEffect(() => {
    if (!enabled) return;
    void fetchAssets();
  }, [enabled, fetchAssets]);

  // Abort active uploads if the session enters a deletion status.
  useEffect(() => {
    if (!disabled) return;
    abortAllUploads();
    setActiveUploads([]);
  }, [abortAllUploads, disabled]);

  const handleAssetUpdated = useCallback(
    (incomingSessionId: string, incomingAsset: MediaAsset) => {
      if (incomingSessionId !== sessionIdRef.current) return;
      setAssets((current) => mergeIncomingAsset(current, incomingAsset));

      if (
        incomingAsset.status === 'deleted' ||
        incomingAsset.status === 'deleting' ||
        incomingAsset.status === 'failed'
      ) {
        pendingReadyCallbacksRef.current.delete(incomingAsset.id);
        return;
      }

      if (incomingAsset.status === 'ready') {
        const pendingCallback = pendingReadyCallbacksRef.current.get(
          incomingAsset.id,
        );
        if (pendingCallback) {
          pendingReadyCallbacksRef.current.delete(incomingAsset.id);
          pendingCallback(incomingAsset);
        }
      }
    },
    [],
  );

  const handleAssetDeleted = useCallback(
    (incomingSessionId: string, assetId: string) => {
      if (incomingSessionId !== sessionIdRef.current) return;
      pendingReadyCallbacksRef.current.delete(assetId);
      setAssets((current) => current.filter((item) => item.id !== assetId));
    },
    [],
  );

  const handleSocketReady = useCallback(
    (incomingSessionId: string, isReconnect: boolean) => {
      if (!isReconnect || incomingSessionId !== sessionIdRef.current) return;
      void fetchAssets({ silent: true });
    },
    [fetchAssets],
  );

  // Bounded GET /api/sessions/{id}/assets/{asset_id} fallback polling whenever
  // any asset remains in `processing` (contract requires WS + single-asset GET
  // fallback in case a live WS frame is missed).
  const processingKey = useMemo(
    () =>
      assets
        .filter((item) => item.status === 'processing')
        .map((item) => item.id)
        .sort()
        .join(','),
    [assets],
  );

  useEffect(() => {
    if (!enabled || processingKey === '') return;
    const ids = processingKey.split(',');
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let activeController: AbortController | null = null;
    let attempts = 0;

    const clearTimer = () => {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    };

    const scheduleNext = () => {
      if (
        disposed ||
        attempts >= ASSET_PROCESSING_MAX_POLL_ATTEMPTS ||
        (typeof document !== 'undefined' &&
          document.visibilityState !== 'visible')
      ) {
        return;
      }
      clearTimer();
      timer = setTimeout(() => {
        timer = null;
        void runPoll();
      }, processingPollIntervalMs);
    };

    const runPoll = async () => {
      if (
        disposed ||
        !mountedRef.current ||
        sessionIdRef.current !== sessionId
      ) {
        return;
      }
      attempts += 1;
      const controller = new AbortController();
      activeController = controller;
      try {
        for (const assetId of ids) {
          if (disposed || controller.signal.aborted) return;
          try {
            const latest = await api.getSessionAsset(
              sessionId,
              assetId,
              controller.signal,
            );
            if (disposed || controller.signal.aborted) return;
            handleAssetUpdated(sessionId, latest);
          } catch (caught) {
            if (isAbortError(caught) || isUnauthorizedError(caught)) return;
            if (
              caught instanceof ConsoleApiError &&
              caught.code === 'asset_not_found'
            ) {
              handleAssetDeleted(sessionId, assetId);
            }
          }
        }
      } finally {
        if (activeController === controller) {
          activeController = null;
        }
      }
      scheduleNext();
    };

    const handleVisibilityChange = () => {
      if (
        typeof document !== 'undefined' &&
        document.visibilityState === 'visible' &&
        timer === null &&
        activeController === null
      ) {
        scheduleNext();
      }
    };

    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', handleVisibilityChange);
    }
    scheduleNext();

    return () => {
      disposed = true;
      clearTimer();
      activeController?.abort();
      activeController = null;
      if (typeof document !== 'undefined') {
        document.removeEventListener(
          'visibilitychange',
          handleVisibilityChange,
        );
      }
    };
  }, [
    api,
    enabled,
    handleAssetDeleted,
    handleAssetUpdated,
    processingKey,
    processingPollIntervalMs,
    sessionId,
  ]);

  const cancelUpload = useCallback((localId: string) => {
    const controller = uploadControllersRef.current.get(localId);
    if (controller) {
      controller.abort();
      uploadControllersRef.current.delete(localId);
    }
    setActiveUploads((current) =>
      current.filter((upload) => upload.localId !== localId),
    );
  }, []);

  const dismissUploadError = useCallback((errorId: string) => {
    setUploadErrors((current) => current.filter((item) => item.id !== errorId));
  }, []);

  const reportUploadError = useCallback(
    (filename: string, message: string, source: 'assets' | 'composer') => {
      if (!mountedRef.current) return;
      uploadSeqRef.current += 1;
      const errorId = `upload-error-${uploadSeqRef.current}`;
      setUploadErrors((current) => [
        {
          id: errorId,
          filename,
          message,
          source,
        },
        ...current,
      ]);
    },
    [],
  );

  const clearPublishedDeleteNotice = useCallback(() => {
    setPublishedDeleteNotice(null);
  }, []);

  const uploadSingleFile = useCallback(
    async (
      targetSessionId: string,
      file: File,
      source: 'assets' | 'composer',
      onAssetReady?: (asset: MediaAsset) => void,
    ): Promise<MediaAsset | null> => {
      if (
        !mountedRef.current ||
        sessionIdRef.current !== targetSessionId ||
        disabledRef.current
      ) {
        return null;
      }

      uploadSeqRef.current += 1;
      const localId = `upload-${uploadSeqRef.current}`;

      const validated = validateMediaFileForUpload(file);
      if (!validated.ok) {
        if (mountedRef.current && sessionIdRef.current === targetSessionId) {
          setUploadErrors((current) => [
            {
              id: localId,
              filename: file.name,
              message: validated.message,
              source,
            },
            ...current,
          ]);
        }
        return null;
      }

      if (
        !mountedRef.current ||
        sessionIdRef.current !== targetSessionId ||
        disabledRef.current
      ) {
        return null;
      }

      const controller = new AbortController();
      uploadControllersRef.current.set(localId, controller);

      const initialUpload: ActiveMediaUpload = {
        localId,
        filename: file.name,
        sizeBytes: file.size,
        kind: validated.kind,
        assetId: null,
        uploadId: null,
        uploadedBytes: 0,
        totalBytes: file.size,
        percent: 0,
        partNo: 0,
        totalParts: 1,
        phase: 'init',
        source,
      };
      setActiveUploads((current) => [initialUpload, ...current]);

      let initializedAssetId: string | null = null;
      try {
        const asset = await api.uploadSessionAsset(targetSessionId, file, {
          signal: controller.signal,
          onInit: (init) => {
            initializedAssetId = init.asset_id;
            if (
              !mountedRef.current ||
              sessionIdRef.current !== targetSessionId
            ) {
              return;
            }
            // Register onAssetReady as soon as asset_id is known so a fast WS
            // `asset_updated(ready)` arriving before HTTP 202 settles still
            // triggers Composer auto-insert.
            if (onAssetReady) {
              pendingReadyCallbacksRef.current.set(init.asset_id, onAssetReady);
            }
            setActiveUploads((current) =>
              current.map((item) =>
                item.localId === localId
                  ? {
                      ...item,
                      assetId: init.asset_id,
                      uploadId: init.upload_id,
                      totalParts: Math.max(
                        1,
                        Math.ceil(
                          file.size / Math.max(1, init.part_size_bytes),
                        ),
                      ),
                    }
                  : item,
              ),
            );
          },
          onProgress: (progress) => {
            if (
              !mountedRef.current ||
              sessionIdRef.current !== targetSessionId
            ) {
              return;
            }
            setActiveUploads((current) =>
              current.map((item) =>
                item.localId === localId
                  ? {
                      ...item,
                      uploadedBytes: progress.uploadedBytes,
                      totalBytes: progress.totalBytes,
                      percent: progress.percent,
                      partNo: progress.partNo,
                      totalParts: progress.totalParts,
                      phase: progress.phase,
                    }
                  : item,
              ),
            );
          },
        });

        if (!mountedRef.current || sessionIdRef.current !== targetSessionId) {
          if (initializedAssetId !== null) {
            pendingReadyCallbacksRef.current.delete(initializedAssetId);
          }
          return null;
        }

        const existing = assetsRef.current.find((item) => item.id === asset.id);
        const effectiveAsset =
          existing && !shouldApplyIncomingAsset(existing, asset)
            ? existing
            : asset;

        setAssets((current) => mergeIncomingAsset(current, asset));

        if (effectiveAsset.status === 'ready') {
          const pendingCallback = pendingReadyCallbacksRef.current.get(
            effectiveAsset.id,
          );
          if (pendingCallback) {
            pendingReadyCallbacksRef.current.delete(effectiveAsset.id);
            pendingCallback(effectiveAsset);
          }
        } else if (
          effectiveAsset.status === 'failed' ||
          effectiveAsset.status === 'deleted' ||
          effectiveAsset.status === 'deleting'
        ) {
          pendingReadyCallbacksRef.current.delete(effectiveAsset.id);
        }

        return effectiveAsset;
      } catch (caught) {
        if (initializedAssetId !== null) {
          pendingReadyCallbacksRef.current.delete(initializedAssetId);
        }
        if (isUnauthorizedError(caught)) return null;
        if (isAbortError(caught)) {
          if (
            initializedAssetId !== null &&
            mountedRef.current &&
            sessionIdRef.current === targetSessionId
          ) {
            const removedId = initializedAssetId;
            setAssets((current) =>
              current.filter((item) => item.id !== removedId),
            );
          }
          return null;
        }
        if (mountedRef.current && sessionIdRef.current === targetSessionId) {
          if (initializedAssetId !== null) {
            const removedId = initializedAssetId;
            setAssets((current) =>
              current.filter((item) => item.id !== removedId),
            );
          }
          setUploadErrors((current) => [
            {
              id: localId,
              filename: file.name,
              message: describeMediaError(caught),
              source,
            },
            ...current,
          ]);
        }
        return null;
      } finally {
        uploadControllersRef.current.delete(localId);
        if (mountedRef.current && sessionIdRef.current === targetSessionId) {
          setActiveUploads((current) =>
            current.filter((item) => item.localId !== localId),
          );
        }
      }
    },
    [api],
  );

  const uploadFiles = useCallback(
    async (
      files: readonly File[] | FileList,
      options: UploadFilesOptions = {},
    ): Promise<MediaAsset[]> => {
      const startedSessionId = sessionIdRef.current;
      if (!mountedRef.current || disabledRef.current) return [];
      const list = Array.from(files);
      if (list.length === 0) return [];
      const source = options.source ?? 'assets';
      const uploaded: MediaAsset[] = [];
      for (const file of list) {
        if (
          !mountedRef.current ||
          sessionIdRef.current !== startedSessionId ||
          disabledRef.current
        ) {
          break;
        }
        const result = await uploadSingleFile(
          startedSessionId,
          file,
          source,
          options.onAssetReady,
        );
        if (result) uploaded.push(result);
      }
      return uploaded;
    },
    [uploadSingleFile],
  );

  const updateAsset = useCallback(
    async (
      assetId: string,
      body: MediaAssetUpdateBody,
    ): Promise<MediaAsset> => {
      const targetSessionId = sessionIdRef.current;
      const updated = await api.updateSessionAsset(
        targetSessionId,
        assetId,
        body,
      );
      if (mountedRef.current && sessionIdRef.current === targetSessionId) {
        setAssets((current) => mergeIncomingAsset(current, updated));
      }
      return updated;
    },
    [api],
  );

  const deleteAsset = useCallback(
    async (assetId: string): Promise<MediaDeleteResult> => {
      const targetSessionId = sessionIdRef.current;
      const existing = assetsRef.current.find((item) => item.id === assetId);
      const result = await api.deleteSessionAsset(targetSessionId, assetId);
      if (mountedRef.current && sessionIdRef.current === targetSessionId) {
        pendingReadyCallbacksRef.current.delete(assetId);
        setAssets((current) => current.filter((item) => item.id !== assetId));
        if (result.still_used_by_published) {
          setPublishedDeleteNotice({
            assetId,
            displayName: existing?.display_name ?? 'Asset',
          });
        }
      }
      return result;
    },
    [api],
  );

  const refresh = useCallback(async () => {
    await fetchAssets();
  }, [fetchAssets]);

  const loading = enabled && !hasLoaded && error === null;

  return {
    assets,
    quota,
    loading,
    refreshing,
    error,
    activeUploads,
    uploadErrors,
    publishedDeleteNotice,
    refresh,
    uploadFiles,
    reportUploadError,
    cancelUpload,
    dismissUploadError,
    clearPublishedDeleteNotice,
    updateAsset,
    deleteAsset,
    handleAssetUpdated,
    handleAssetDeleted,
    handleSocketReady,
  };
}
