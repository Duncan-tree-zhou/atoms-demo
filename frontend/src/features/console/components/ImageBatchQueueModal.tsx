import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import {
  computeTargetDimensions,
  DEFAULT_IMAGE_EDIT_SETTINGS,
  decodeImageFile,
  IMAGE_DEFAULT_MAX_EDGE,
  IMAGE_MAX_EDGE_PRESETS,
  type ImageEditSettings,
  type ImageMaxEdgePreset,
  isFullFrameCrop,
  processStaticImage,
} from '../image-processing';
import { formatBytes } from '../media-assets';
import { CloseIcon, CropIcon, TrashIcon } from './Icons';
import { ImageCropResizeModal } from './ImageCropResizeModal';

export interface BatchQueueItemError {
  filename: string;
  message: string;
}

export interface ImageBatchQueueConfirmResult {
  files: File[];
  errors: BatchQueueItemError[];
}

export interface ImageBatchQueueModalProps {
  files: readonly File[];
  disabled?: boolean;
  onConfirm: (result: ImageBatchQueueConfirmResult) => void;
  onCancel: () => void;
}

interface BatchQueueItem {
  id: string;
  file: File;
  naturalWidth: number | null;
  naturalHeight: number | null;
  decodeFailed: boolean;
  settings: ImageEditSettings;
  customMaxEdge: boolean;
}

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
  ).filter((element) => element.getAttribute('aria-hidden') !== 'true');
}

function isImeComposingEvent(event: KeyboardEvent): boolean {
  return event.isComposing || event.key === 'Process' || event.keyCode === 229;
}

export function ImageBatchQueueModal({
  files,
  disabled = false,
  onConfirm,
  onCancel,
}: ImageBatchQueueModalProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const confirmButtonRef = useRef<HTMLButtonElement | null>(null);
  const mountedRef = useRef(true);
  const processingRef = useRef(false);
  const abortedRef = useRef(false);
  const thumbUrlsRef = useRef<Map<string, string>>(new Map());

  const [sharedMaxEdge, setSharedMaxEdge] = useState<ImageMaxEdgePreset>(
    IMAGE_DEFAULT_MAX_EDGE,
  );
  const [items, setItems] = useState<BatchQueueItem[]>(() =>
    files.map((file, index) => ({
      id: `batch-${index}-${file.name}-${file.size}`,
      file,
      naturalWidth: null,
      naturalHeight: null,
      decodeFailed: false,
      settings: { ...DEFAULT_IMAGE_EDIT_SETTINGS },
      customMaxEdge: false,
    })),
  );
  const [thumbUrls, setThumbUrls] = useState<Record<string, string>>({});
  const [editingItemId, setEditingItemId] = useState<string | null>(null);
  const [processingIndex, setProcessingIndex] = useState<number | null>(null);
  const [batchError, setBatchError] = useState<string | null>(null);

  const revokeThumbUrl = useCallback((id: string) => {
    const url = thumbUrlsRef.current.get(id);
    if (url !== undefined) {
      thumbUrlsRef.current.delete(id);
      try {
        URL.revokeObjectURL(url);
      } catch {
        // Ignore revoke errors.
      }
    }
    setThumbUrls((current) => {
      if (!(id in current)) return current;
      const next = { ...current };
      delete next[id];
      return next;
    });
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    abortedRef.current = false;
    return () => {
      mountedRef.current = false;
      abortedRef.current = true;
    };
  }, []);

  // Create and cleanly revoke thumbnail object URLs on mount/files change/unmount.
  useEffect(() => {
    const created = new Map<string, string>();
    const nextMap: Record<string, string> = {};
    for (const [index, file] of files.entries()) {
      const id = `batch-${index}-${file.name}-${file.size}`;
      try {
        const url = URL.createObjectURL(file);
        created.set(id, url);
        thumbUrlsRef.current.set(id, url);
        nextMap[id] = url;
      } catch {
        // Ignore environments without object URL support.
      }
    }
    setThumbUrls(nextMap);

    return () => {
      for (const [id, url] of created.entries()) {
        if (thumbUrlsRef.current.get(id) === url) {
          thumbUrlsRef.current.delete(id);
        }
        try {
          URL.revokeObjectURL(url);
        } catch {
          // Ignore revoke errors.
        }
      }
    };
  }, [files]);

  // Decode natural dimensions for each queued file so users see live output sizes.
  useEffect(() => {
    let cancelled = false;
    const initialEntries = files.map((file, index) => ({
      id: `batch-${index}-${file.name}-${file.size}`,
      file,
    }));

    for (const entry of initialEntries) {
      void decodeImageFile(entry.file)
        .then((decoded) => {
          const { width, height } = decoded;
          decoded.close();
          if (cancelled || !mountedRef.current) return;
          setItems((current) =>
            current.map((item) =>
              item.id === entry.id
                ? {
                    ...item,
                    naturalWidth: width,
                    naturalHeight: height,
                    decodeFailed: false,
                  }
                : item,
            ),
          );
        })
        .catch(() => {
          if (cancelled || !mountedRef.current) return;
          setItems((current) =>
            current.map((item) =>
              item.id === entry.id ? { ...item, decodeFailed: true } : item,
            ),
          );
        });
    }

    return () => {
      cancelled = true;
    };
  }, [files]);

  const handleSelectSharedMaxEdge = useCallback((edge: ImageMaxEdgePreset) => {
    setSharedMaxEdge(edge);
    setBatchError(null);
    setItems((current) =>
      current.map((item) =>
        item.customMaxEdge
          ? item
          : {
              ...item,
              settings: { ...item.settings, maxEdge: edge },
            },
      ),
    );
  }, []);

  const handleRemoveItem = useCallback(
    (itemId: string) => {
      if (processingRef.current) return;
      revokeThumbUrl(itemId);
      setItems((current) => {
        const next = current.filter((item) => item.id !== itemId);
        if (next.length === 0) {
          queueMicrotask(() => {
            if (mountedRef.current) onCancel();
          });
        }
        return next;
      });
    },
    [onCancel, revokeThumbUrl],
  );

  const handleSaveItemCrop = useCallback(
    (itemId: string, nextSettings: ImageEditSettings) => {
      setItems((current) =>
        current.map((item) =>
          item.id === itemId
            ? {
                ...item,
                settings: nextSettings,
                customMaxEdge: nextSettings.maxEdge !== sharedMaxEdge,
              }
            : item,
        ),
      );
      setEditingItemId(null);
    },
    [sharedMaxEdge],
  );

  const handleOptimizeAndUploadAll = useCallback(async () => {
    if (processingRef.current || disabled || items.length === 0) return;
    processingRef.current = true;
    abortedRef.current = false;
    setBatchError(null);
    const processedFiles: File[] = [];
    const errors: BatchQueueItemError[] = [];

    try {
      for (const [index, item] of items.entries()) {
        if (abortedRef.current || !mountedRef.current) return;
        setProcessingIndex(index + 1);
        const result = await processStaticImage(item.file, item.settings);
        if (abortedRef.current || !mountedRef.current) return;
        if (result.ok) {
          processedFiles.push(result.file);
        } else {
          errors.push({
            filename: item.file.name,
            message: result.message,
          });
        }
      }

      if (abortedRef.current || !mountedRef.current) return;
      if (processedFiles.length === 0 && errors.length > 0) {
        setBatchError(
          errors.map((err) => `${err.filename}: ${err.message}`).join(' '),
        );
        return;
      }
      onConfirm({ files: processedFiles, errors });
    } finally {
      processingRef.current = false;
      if (mountedRef.current) {
        setProcessingIndex(null);
      }
    }
  }, [disabled, items, onConfirm]);

  const onCancelRef = useRef(onCancel);
  const editingItemIdRef = useRef(editingItemId);

  useEffect(() => {
    onCancelRef.current = onCancel;
  }, [onCancel]);

  useEffect(() => {
    editingItemIdRef.current = editingItemId;
  }, [editingItemId]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    const previouslyFocused =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    (confirmButtonRef.current ?? dialog).focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      // While the child single-item crop modal is open, let it own keyboard events.
      if (editingItemIdRef.current !== null) return;
      if (isImeComposingEvent(event)) return;

      if (event.key === 'Escape') {
        event.preventDefault();
        abortedRef.current = true;
        onCancelRef.current();
        return;
      }

      if (event.key !== 'Tab') return;
      const focusable = getFocusableElements(dialog);
      if (focusable.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (!first || !last) return;
      const active = document.activeElement;
      if (event.shiftKey) {
        if (active === first || !dialog.contains(active)) {
          event.preventDefault();
          last.focus();
        }
        return;
      }
      if (active === last || !dialog.contains(active)) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      if (previouslyFocused?.isConnected) {
        previouslyFocused.focus();
      }
    };
  }, []);

  const editingItem =
    editingItemId !== null
      ? (items.find((item) => item.id === editingItemId) ?? null)
      : null;
  const isProcessing = processingIndex !== null;

  return (
    <>
      <div className="fixed inset-0 z-50 flex items-center justify-center p-2 sm:p-4">
        <button
          aria-label="Close batch optimization queue"
          className="absolute inset-0 bg-foreground/60"
          onClick={() => {
            abortedRef.current = true;
            onCancel();
          }}
          tabIndex={-1}
          type="button"
        />
        <div
          aria-labelledby={titleId}
          aria-modal="true"
          className="relative z-10 flex max-h-[90dvh] w-full max-w-3xl flex-col overflow-hidden rounded-xl border border-border bg-card text-card-foreground shadow-xl outline-none"
          data-image-batch-queue-modal="true"
          ref={dialogRef}
          role="dialog"
          tabIndex={-1}
        >
          <header className="flex items-center justify-between gap-2 border-b border-border px-3 py-2.5 sm:px-4 sm:py-3">
            <div className="min-w-0 flex-1">
              <h2 className="truncate text-base font-semibold" id={titleId}>
                Optimize &amp; upload images ({items.length})
              </h2>
              <p className="truncate text-xs text-muted-foreground">
                Static images auto-resize to ≤ {sharedMaxEdge}px WebP (never
                upscaled). Optionally crop individual images below.
              </p>
            </div>
            <Button
              aria-label="Close batch queue"
              onClick={() => {
                abortedRef.current = true;
                onCancel();
              }}
              size="icon-sm"
              type="button"
              variant="ghost"
            >
              <CloseIcon className="size-4" />
            </Button>
          </header>

          <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3 sm:p-4">
            <fieldset
              aria-label="Shared max longest edge"
              className="m-0 flex flex-wrap items-center gap-1.5 rounded-lg border border-border bg-muted/30 p-2.5"
            >
              <legend className="sr-only">Shared max longest edge</legend>
              <span className="mr-1 text-xs font-medium text-muted-foreground">
                Max edge for all
              </span>
              {IMAGE_MAX_EDGE_PRESETS.map((edge) => (
                <Button
                  aria-pressed={sharedMaxEdge === edge}
                  disabled={isProcessing}
                  key={edge}
                  onClick={() => handleSelectSharedMaxEdge(edge)}
                  size="xs"
                  type="button"
                  variant={sharedMaxEdge === edge ? 'default' : 'outline'}
                >
                  {edge}px
                </Button>
              ))}
            </fieldset>

            {batchError && (
              <Alert variant="destructive">
                <AlertTitle>Could not prepare images</AlertTitle>
                <AlertDescription>{batchError}</AlertDescription>
              </Alert>
            )}

            <ul className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              {items.map((item) => {
                const target =
                  item.naturalWidth !== null && item.naturalHeight !== null
                    ? computeTargetDimensions({
                        sourceWidth: item.naturalWidth,
                        sourceHeight: item.naturalHeight,
                        rotation: item.settings.rotation,
                        crop: item.settings.crop,
                        maxEdge: item.settings.maxEdge,
                      })
                    : null;
                const isCropped =
                  !isFullFrameCrop(item.settings.crop) ||
                  item.settings.rotation !== 0;

                return (
                  <li
                    className="flex min-w-0 items-center gap-3 rounded-lg border border-border bg-background p-2.5"
                    data-batch-item={item.file.name}
                    key={item.id}
                  >
                    <div className="flex size-16 shrink-0 items-center justify-center overflow-hidden rounded-md border border-border bg-muted/40">
                      {thumbUrls[item.id] && !item.decodeFailed ? (
                        <img
                          alt={item.file.name}
                          className="size-full object-cover"
                          src={thumbUrls[item.id]}
                        />
                      ) : (
                        <span className="text-[10px] text-muted-foreground">
                          IMG
                        </span>
                      )}
                    </div>
                    <div className="min-w-0 flex-1 space-y-1">
                      <p
                        className="truncate text-sm font-medium text-foreground"
                        title={item.file.name}
                      >
                        {item.file.name}
                      </p>
                      <p className="truncate text-xs text-muted-foreground">
                        {formatBytes(item.file.size)}
                        {item.naturalWidth && item.naturalHeight && target
                          ? ` · ${item.naturalWidth}×${item.naturalHeight} → ${target.outputWidth}×${target.outputHeight}`
                          : ` · ≤ ${item.settings.maxEdge}px`}
                      </p>
                      <div className="flex flex-wrap items-center gap-1">
                        {isCropped && (
                          <span className="rounded bg-primary/10 px-1.5 py-0.5 text-[10px] font-medium text-primary">
                            Cropped
                            {item.settings.rotation !== 0
                              ? ` · ${item.settings.rotation}°`
                              : ''}
                          </span>
                        )}
                        {target?.originalSizeKept && (
                          <span className="rounded bg-success/10 px-1.5 py-0.5 text-[10px] font-medium text-foreground">
                            Not upscaled
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="flex shrink-0 flex-col gap-1">
                      <Button
                        aria-label={`Crop ${item.file.name}`}
                        disabled={isProcessing || disabled}
                        onClick={() => setEditingItemId(item.id)}
                        size="xs"
                        type="button"
                        variant="outline"
                      >
                        <CropIcon className="size-3" />
                        Crop
                      </Button>
                      <Button
                        aria-label={`Remove ${item.file.name}`}
                        disabled={isProcessing}
                        onClick={() => handleRemoveItem(item.id)}
                        size="xs"
                        type="button"
                        variant="ghost"
                      >
                        <TrashIcon className="size-3" />
                        Remove
                      </Button>
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>

          <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-3 py-2.5 sm:px-4 sm:py-3">
            <Button
              disabled={isProcessing}
              onClick={() => {
                abortedRef.current = true;
                onCancel();
              }}
              size="sm"
              type="button"
              variant="outline"
            >
              Cancel
            </Button>
            <Button
              disabled={disabled || isProcessing || items.length === 0}
              onClick={() => {
                void handleOptimizeAndUploadAll();
              }}
              ref={confirmButtonRef}
              size="sm"
              type="button"
            >
              {isProcessing
                ? `Optimizing ${processingIndex}/${items.length}…`
                : `Optimize & Upload All (${items.length})`}
            </Button>
          </footer>
        </div>
      </div>

      {editingItem && (
        <ImageCropResizeModal
          disabled={disabled}
          file={editingItem.file}
          initialSettings={editingItem.settings}
          mode="batch-item"
          onCancel={() => setEditingItemId(null)}
          onSaveSettings={(nextSettings) =>
            handleSaveItemCrop(editingItem.id, nextSettings)
          }
        />
      )}
    </>
  );
}
