import { useCallback, useEffect, useRef, useState } from 'react';
import {
  type ConsoleApi,
  consoleApi,
  type MediaAssetUpdateBody,
  type MediaUploadProgress,
} from './api';
import {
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
  MediaDeleteResult,
  MediaQuota,
} from './types';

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

const DEFAULT_QUOTA: MediaQuota = {
  used_bytes: 0,
  limit_bytes: MEDIA_SESSION_QUOTA_BYTES,
  asset_count: 0,
  max_assets: MEDIA_SESSION_MAX_ASSETS,
};

export function useSessionAssets({
  sessionId,
  enabled,
  disabled,
  api = consoleApi,
}: UseSessionAssetsParams): UseSessionAssetsResult {
  const [assets, setAssets] = useState<MediaAsset[]>([]);
  const [quota, setQuota] = useState<MediaQuota>(DEFAULT_QUOTA);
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
  const fetchAbortRef = useRef<AbortController | null>(null);
  const fetchGenerationRef = useRef(0);
  const uploadControllersRef = useRef<Map<string, AbortController>>(new Map());
  const pendingReadyCallbacksRef = useRef<
    Map<string, (asset: MediaAsset) => void>
  >(new Map());
  const uploadSeqRef = useRef(0);
  const quotaRef = useRef<MediaQuota>(DEFAULT_QUOTA);
  const assetsRef = useRef<MediaAsset[]>(assets);

  useEffect(() => {
    quotaRef.current = quota;
  }, [quota]);

  useEffect(() => {
    assetsRef.current = assets;
  }, [assets]);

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
        setAssets(sortMediaAssets(result.assets));
        setQuota(result.quota);
        setHasLoaded(true);
        setError(null);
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
    setQuota(DEFAULT_QUOTA);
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
      if (
        incomingAsset.status === 'deleted' ||
        incomingAsset.status === 'deleting'
      ) {
        setAssets((current) => {
          const next = current.filter((item) => item.id !== incomingAsset.id);
          setQuota(computeQuotaFromAssets(next, quotaRef.current));
          return next;
        });
        pendingReadyCallbacksRef.current.delete(incomingAsset.id);
        return;
      }

      setAssets((current) => {
        const exists = current.some((item) => item.id === incomingAsset.id);
        const next = exists
          ? current.map((item) =>
              item.id === incomingAsset.id ? incomingAsset : item,
            )
          : sortMediaAssets([incomingAsset, ...current]);
        setQuota(computeQuotaFromAssets(next, quotaRef.current));
        return next;
      });

      if (incomingAsset.status === 'ready') {
        const pendingCallback = pendingReadyCallbacksRef.current.get(
          incomingAsset.id,
        );
        if (pendingCallback) {
          pendingReadyCallbacksRef.current.delete(incomingAsset.id);
          pendingCallback(incomingAsset);
        }
      } else if (incomingAsset.status === 'failed') {
        pendingReadyCallbacksRef.current.delete(incomingAsset.id);
      }
    },
    [],
  );

  const handleAssetDeleted = useCallback(
    (incomingSessionId: string, assetId: string) => {
      if (incomingSessionId !== sessionIdRef.current) return;
      pendingReadyCallbacksRef.current.delete(assetId);
      setAssets((current) => {
        const next = current.filter((item) => item.id !== assetId);
        setQuota(computeQuotaFromAssets(next, quotaRef.current));
        return next;
      });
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

  const clearPublishedDeleteNotice = useCallback(() => {
    setPublishedDeleteNotice(null);
  }, []);

  const uploadSingleFile = useCallback(
    async (
      file: File,
      source: 'assets' | 'composer',
      onAssetReady?: (asset: MediaAsset) => void,
    ): Promise<MediaAsset | null> => {
      const targetSessionId = sessionIdRef.current;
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
          return null;
        }
        setAssets((current) => {
          const exists = current.some((item) => item.id === asset.id);
          const next = exists
            ? current.map((item) => (item.id === asset.id ? asset : item))
            : sortMediaAssets([asset, ...current]);
          setQuota(computeQuotaFromAssets(next, quotaRef.current));
          return next;
        });

        if (onAssetReady) {
          if (asset.status === 'ready') {
            onAssetReady(asset);
          } else if (asset.status === 'processing') {
            pendingReadyCallbacksRef.current.set(asset.id, onAssetReady);
          }
        }
        return asset;
      } catch (caught) {
        if (isUnauthorizedError(caught)) return null;
        if (isAbortError(caught)) {
          if (
            initializedAssetId !== null &&
            mountedRef.current &&
            sessionIdRef.current === targetSessionId
          ) {
            const removedId = initializedAssetId;
            setAssets((current) => {
              const next = current.filter((item) => item.id !== removedId);
              setQuota(computeQuotaFromAssets(next, quotaRef.current));
              return next;
            });
          }
          return null;
        }
        if (mountedRef.current && sessionIdRef.current === targetSessionId) {
          if (initializedAssetId !== null) {
            const removedId = initializedAssetId;
            setAssets((current) => {
              const next = current.filter((item) => item.id !== removedId);
              setQuota(computeQuotaFromAssets(next, quotaRef.current));
              return next;
            });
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
      if (disabled) return [];
      const list = Array.from(files);
      if (list.length === 0) return [];
      const source = options.source ?? 'assets';
      const uploaded: MediaAsset[] = [];
      for (const file of list) {
        const result = await uploadSingleFile(
          file,
          source,
          options.onAssetReady,
        );
        if (result) uploaded.push(result);
      }
      return uploaded;
    },
    [disabled, uploadSingleFile],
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
        setAssets((current) =>
          current.map((item) => (item.id === updated.id ? updated : item)),
        );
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
        setAssets((current) => {
          const next = current.filter((item) => item.id !== assetId);
          setQuota(computeQuotaFromAssets(next, quotaRef.current));
          return next;
        });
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
