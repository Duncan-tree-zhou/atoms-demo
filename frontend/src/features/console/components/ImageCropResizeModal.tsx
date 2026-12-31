import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  type Crop,
  centerCrop,
  makeAspectCrop,
  type PercentCrop,
  ReactCrop,
} from 'react-image-crop';
import 'react-image-crop/dist/ReactCrop.css';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import {
  computeTargetDimensions,
  DEFAULT_IMAGE_EDIT_SETTINGS,
  type DecodedImageSource,
  decodeImageFile,
  estimateProcessedImageBytes,
  IMAGE_ASPECT_PRESETS,
  IMAGE_DEFAULT_MAX_EDGE,
  IMAGE_MAX_EDGE_PRESETS,
  IMAGE_UPLOAD_MAX_BYTES,
  type ImageAspectPresetId,
  type ImageEditSettings,
  type ImageMaxEdgePreset,
  isFullFrameCrop,
  type PercentCropRect,
  processStaticImage,
  renderRotatedPreviewUrl,
  rotateClockwise,
  rotateCounterClockwise,
} from '../image-processing';
import { formatBytes } from '../media-assets';
import { CloseIcon, RetryIcon, RotateCcwIcon, RotateCwIcon } from './Icons';

export interface ImageCropResizeConfirmResult {
  file: File;
  settings: ImageEditSettings;
  usedFallback: boolean;
}

export interface ImageCropResizeModalProps {
  file: File;
  mode?: 'upload' | 'batch-item';
  initialSettings?: Partial<ImageEditSettings>;
  disabled?: boolean;
  onConfirm?: (result: ImageCropResizeConfirmResult) => void;
  onSaveSettings?: (settings: ImageEditSettings) => void;
  onCancel: () => void;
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

function buildCenteredAspectCrop(
  aspect: number,
  width: number,
  height: number,
): PercentCrop {
  const safeW = Math.max(1, width);
  const safeH = Math.max(1, height);
  const imageAspect = safeW / safeH;
  const initial =
    imageAspect > aspect
      ? { unit: '%' as const, height: 90 }
      : { unit: '%' as const, width: 90 };
  return centerCrop(
    makeAspectCrop(initial, aspect, safeW, safeH),
    safeW,
    safeH,
  );
}

function toReactCrop(crop: PercentCropRect | null): PercentCrop | undefined {
  if (!crop || isFullFrameCrop(crop)) return undefined;
  return {
    unit: '%',
    x: crop.x,
    y: crop.y,
    width: crop.width,
    height: crop.height,
  };
}

function fromPercentCrop(crop: PercentCrop): PercentCropRect | null {
  if (crop.width <= 0.1 || crop.height <= 0.1) return null;
  const rect: PercentCropRect = {
    x: crop.x,
    y: crop.y,
    width: crop.width,
    height: crop.height,
  };
  return isFullFrameCrop(rect) ? null : rect;
}

export function ImageCropResizeModal({
  file,
  mode = 'upload',
  initialSettings,
  disabled = false,
  onConfirm,
  onSaveSettings,
  onCancel,
}: ImageCropResizeModalProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const confirmButtonRef = useRef<HTMLButtonElement | null>(null);
  const decodedRef = useRef<DecodedImageSource | null>(null);
  const mountedRef = useRef(true);
  const processingRef = useRef(false);

  const [aspectPreset, setAspectPreset] = useState<ImageAspectPresetId>(
    initialSettings?.aspectPreset ?? DEFAULT_IMAGE_EDIT_SETTINGS.aspectPreset,
  );
  const [maxEdge, setMaxEdge] = useState<ImageMaxEdgePreset>(
    initialSettings?.maxEdge ?? DEFAULT_IMAGE_EDIT_SETTINGS.maxEdge,
  );
  const [rotation, setRotation] = useState(
    initialSettings?.rotation ?? DEFAULT_IMAGE_EDIT_SETTINGS.rotation,
  );
  const [cropRect, setCropRect] = useState<PercentCropRect | null>(
    initialSettings?.crop ?? DEFAULT_IMAGE_EDIT_SETTINGS.crop,
  );
  const [activeCrop, setActiveCrop] = useState<Crop | undefined>(() =>
    toReactCrop(initialSettings?.crop ?? null),
  );

  const [naturalDims, setNaturalDims] = useState<{
    width: number;
    height: number;
  } | null>(null);
  const [decodeFailed, setDecodeFailed] = useState(false);
  const [decodedVersion, setDecodedVersion] = useState(0);
  const [rawPreviewUrl, setRawPreviewUrl] = useState<string | null>(null);
  const [rotatedPreviewUrl, setRotatedPreviewUrl] = useState<string | null>(
    null,
  );
  const [processing, setProcessing] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Create and cleanly revoke the raw file preview URL.
  useEffect(() => {
    let url: string | null = null;
    try {
      url = URL.createObjectURL(file);
    } catch {
      url = null;
    }
    setRawPreviewUrl(url);
    return () => {
      if (url !== null) {
        try {
          URL.revokeObjectURL(url);
        } catch {
          // Ignore revoke errors.
        }
      }
    };
  }, [file]);

  // Decode image once via EXIF-safe createImageBitmap (with HTMLImageElement fallback).
  useEffect(() => {
    let cancelled = false;
    setNaturalDims(null);
    setDecodeFailed(false);
    setErrorMessage(null);

    if (decodedRef.current) {
      decodedRef.current.close();
      decodedRef.current = null;
    }

    void decodeImageFile(file)
      .then((decoded) => {
        if (cancelled || !mountedRef.current) {
          decoded.close();
          return;
        }
        decodedRef.current = decoded;
        setNaturalDims({ width: decoded.width, height: decoded.height });
        setDecodeFailed(false);
        setDecodedVersion((current) => current + 1);
      })
      .catch(() => {
        if (cancelled || !mountedRef.current) return;
        setNaturalDims(null);
        setDecodeFailed(true);
        if (file.size > IMAGE_UPLOAD_MAX_BYTES) {
          setErrorMessage(
            `Could not decode "${file.name}" in this browser and the original file exceeds the 15 MiB upload limit (${formatBytes(file.size)}). Please resize it or choose a smaller file (≤ 15 MiB).`,
          );
        }
      });

    return () => {
      cancelled = true;
      if (decodedRef.current) {
        decodedRef.current.close();
        decodedRef.current = null;
      }
    };
  }, [file]);

  // Render an upright rotated preview URL whenever rotation !== 0, revoking cleanly on change/unmount.
  useEffect(() => {
    if (rotation === 0 || decodedVersion === 0) {
      setRotatedPreviewUrl(null);
      return;
    }
    const decoded = decodedRef.current;
    if (!decoded) {
      setRotatedPreviewUrl(null);
      return;
    }

    let cancelled = false;
    let createdUrl: string | null = null;

    void renderRotatedPreviewUrl(decoded, rotation)
      .then((url) => {
        if (cancelled || !mountedRef.current) {
          try {
            URL.revokeObjectURL(url);
          } catch {
            // Ignore revoke errors.
          }
          return;
        }
        createdUrl = url;
        setRotatedPreviewUrl(url);
      })
      .catch(() => {
        if (!cancelled && mountedRef.current) {
          setRotatedPreviewUrl(null);
        }
      });

    return () => {
      cancelled = true;
      if (createdUrl !== null) {
        try {
          URL.revokeObjectURL(createdUrl);
        } catch {
          // Ignore revoke errors.
        }
      }
    };
  }, [rotation, decodedVersion]);

  const previewUrl =
    rotation === 0 ? rawPreviewUrl : (rotatedPreviewUrl ?? rawPreviewUrl);

  const selectedAspectPreset =
    IMAGE_ASPECT_PRESETS.find((preset) => preset.id === aspectPreset) ??
    IMAGE_ASPECT_PRESETS[0];
  const aspectValue = selectedAspectPreset?.aspect;

  const targetDims = useMemo(() => {
    if (!naturalDims) return null;
    return computeTargetDimensions({
      sourceWidth: naturalDims.width,
      sourceHeight: naturalDims.height,
      rotation,
      crop: cropRect,
      maxEdge,
    });
  }, [cropRect, maxEdge, naturalDims, rotation]);

  const estimatedBytes = useMemo(() => {
    if (!naturalDims || !targetDims) return null;
    return estimateProcessedImageBytes({
      originalBytes: file.size,
      originalWidth: naturalDims.width,
      originalHeight: naturalDims.height,
      outputWidth: targetDims.outputWidth,
      outputHeight: targetDims.outputHeight,
      sourceMime: file.type,
    });
  }, [file.size, file.type, naturalDims, targetDims]);

  const handleSelectAspect = useCallback(
    (presetId: ImageAspectPresetId) => {
      setAspectPreset(presetId);
      setErrorMessage(null);
      const preset = IMAGE_ASPECT_PRESETS.find((item) => item.id === presetId);
      if (!preset || preset.aspect === undefined) {
        setActiveCrop(undefined);
        setCropRect(null);
        return;
      }
      const rotW = targetDims?.rotatedWidth ?? naturalDims?.width ?? 1600;
      const rotH = targetDims?.rotatedHeight ?? naturalDims?.height ?? 900;
      const nextCrop = buildCenteredAspectCrop(preset.aspect, rotW, rotH);
      setActiveCrop(nextCrop);
      setCropRect(fromPercentCrop(nextCrop));
    },
    [
      naturalDims?.height,
      naturalDims?.width,
      targetDims?.rotatedHeight,
      targetDims?.rotatedWidth,
    ],
  );

  const handleRotate = useCallback(
    (direction: 'left' | 'right') => {
      setErrorMessage(null);
      setRotation((current) => {
        const next =
          direction === 'left'
            ? rotateCounterClockwise(current)
            : rotateClockwise(current);
        if (naturalDims && aspectValue !== undefined) {
          const rotW =
            next === 90 || next === 270
              ? naturalDims.height
              : naturalDims.width;
          const rotH =
            next === 90 || next === 270
              ? naturalDims.width
              : naturalDims.height;
          const centered = buildCenteredAspectCrop(aspectValue, rotW, rotH);
          setActiveCrop(centered);
          setCropRect(fromPercentCrop(centered));
        } else {
          setActiveCrop(undefined);
          setCropRect(null);
        }
        return next;
      });
    },
    [aspectValue, naturalDims],
  );

  const handleReset = useCallback(() => {
    setAspectPreset(DEFAULT_IMAGE_EDIT_SETTINGS.aspectPreset);
    setMaxEdge(DEFAULT_IMAGE_EDIT_SETTINGS.maxEdge);
    setRotation(DEFAULT_IMAGE_EDIT_SETTINGS.rotation);
    setCropRect(null);
    setActiveCrop(undefined);
    setErrorMessage(null);
  }, []);

  const currentSettings = useMemo<ImageEditSettings>(
    () => ({
      aspectPreset,
      maxEdge,
      rotation,
      crop: cropRect,
    }),
    [aspectPreset, cropRect, maxEdge, rotation],
  );

  const runExportAndConfirm = useCallback(
    async (settingsToApply: ImageEditSettings) => {
      if (processingRef.current || disabled) return;
      if (mode === 'batch-item') {
        onSaveSettings?.(settingsToApply);
        return;
      }

      processingRef.current = true;
      setProcessing(true);
      setErrorMessage(null);

      try {
        const result = await processStaticImage(file, settingsToApply);
        if (!mountedRef.current) return;
        if (!result.ok) {
          setErrorMessage(result.message);
          return;
        }
        onConfirm?.({
          file: result.file,
          settings: settingsToApply,
          usedFallback: result.usedFallback,
        });
      } finally {
        processingRef.current = false;
        if (mountedRef.current) {
          setProcessing(false);
        }
      }
    },
    [disabled, file, mode, onConfirm, onSaveSettings],
  );

  const handleConfirm = useCallback(() => {
    void runExportAndConfirm(currentSettings);
  }, [currentSettings, runExportAndConfirm]);

  const handleSkipCropAndOptimize = useCallback(() => {
    void runExportAndConfirm({
      aspectPreset: 'free',
      maxEdge: IMAGE_DEFAULT_MAX_EDGE,
      rotation: 0,
      crop: null,
    });
  }, [runExportAndConfirm]);

  const onCancelRef = useRef(onCancel);
  const handleConfirmRef = useRef(handleConfirm);
  const disabledRef = useRef(disabled);

  useEffect(() => {
    onCancelRef.current = onCancel;
  }, [onCancel]);

  useEffect(() => {
    handleConfirmRef.current = handleConfirm;
  }, [handleConfirm]);

  useEffect(() => {
    disabledRef.current = disabled;
  }, [disabled]);

  // Mount-only focus and keyboard handling so parent WS re-renders never steal focus.
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    const previouslyFocused =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    (confirmButtonRef.current ?? dialog).focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (isImeComposingEvent(event)) return;

      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        onCancelRef.current();
        return;
      }

      if (
        event.key === 'Enter' &&
        !event.shiftKey &&
        !event.ctrlKey &&
        !event.metaKey &&
        !event.altKey
      ) {
        if (processingRef.current || disabledRef.current) return;
        const target = event.target;
        if (target instanceof HTMLElement) {
          const button = target.closest('button');
          if (button && button !== confirmButtonRef.current) {
            return;
          }
          if (
            target.tagName === 'INPUT' ||
            target.tagName === 'TEXTAREA' ||
            target.tagName === 'SELECT' ||
            target.tagName === 'A'
          ) {
            return;
          }
        }
        event.preventDefault();
        handleConfirmRef.current();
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

  const oversizedFallbackBlocked =
    decodeFailed && file.size > IMAGE_UPLOAD_MAX_BYTES;
  const confirmDisabled = disabled || processing || oversizedFallbackBlocked;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-2 sm:p-4">
      <button
        aria-label="Close crop and resize dialog"
        className="absolute inset-0 bg-foreground/60"
        onClick={onCancel}
        tabIndex={-1}
        type="button"
      />
      <div
        aria-labelledby={titleId}
        aria-modal="true"
        className="relative z-10 flex max-h-[92dvh] w-full max-w-4xl flex-col overflow-hidden rounded-xl border border-border bg-card text-card-foreground shadow-xl outline-none"
        data-image-crop-modal="true"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <header className="flex items-center justify-between gap-2 border-b border-border px-3 py-2.5 sm:px-4 sm:py-3">
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-base font-semibold" id={titleId}>
              {mode === 'batch-item' ? 'Crop image' : 'Crop & optimize image'}
            </h2>
            <p className="truncate text-xs text-muted-foreground">
              {file.name} · {formatBytes(file.size)}
              {naturalDims
                ? ` · ${naturalDims.width}×${naturalDims.height}`
                : ''}
            </p>
          </div>
          <Button
            aria-label="Close dialog"
            onClick={onCancel}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            <CloseIcon className="size-4" />
          </Button>
        </header>

        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3 sm:p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-muted/30 p-2.5">
            <fieldset
              aria-label="Aspect ratio"
              className="m-0 flex min-w-0 flex-wrap items-center gap-1 border-0 p-0"
            >
              <legend className="sr-only">Aspect ratio</legend>
              <span className="mr-1 text-xs font-medium text-muted-foreground">
                Aspect
              </span>
              {IMAGE_ASPECT_PRESETS.map((preset) => (
                <Button
                  aria-pressed={aspectPreset === preset.id}
                  disabled={processing || decodeFailed}
                  key={preset.id}
                  onClick={() => handleSelectAspect(preset.id)}
                  size="xs"
                  type="button"
                  variant={aspectPreset === preset.id ? 'default' : 'outline'}
                >
                  {preset.label}
                </Button>
              ))}
            </fieldset>

            <fieldset
              aria-label="Max longest edge"
              className="m-0 flex min-w-0 flex-wrap items-center gap-1 border-0 p-0"
            >
              <legend className="sr-only">Max longest edge</legend>
              <span className="mr-1 text-xs font-medium text-muted-foreground">
                Max edge
              </span>
              {IMAGE_MAX_EDGE_PRESETS.map((edge) => (
                <Button
                  aria-pressed={maxEdge === edge}
                  disabled={processing}
                  key={edge}
                  onClick={() => {
                    setMaxEdge(edge);
                    setErrorMessage(null);
                  }}
                  size="xs"
                  type="button"
                  variant={maxEdge === edge ? 'default' : 'outline'}
                >
                  {edge}px
                </Button>
              ))}
            </fieldset>

            <div className="flex flex-wrap items-center gap-1">
              <Button
                aria-label="Rotate left 90°"
                disabled={processing || decodeFailed}
                onClick={() => handleRotate('left')}
                size="xs"
                type="button"
                variant="outline"
              >
                <RotateCcwIcon className="size-3.5" />
                <span className="hidden sm:inline">Rotate left</span>
              </Button>
              <Button
                aria-label="Rotate right 90°"
                disabled={processing || decodeFailed}
                onClick={() => handleRotate('right')}
                size="xs"
                type="button"
                variant="outline"
              >
                <RotateCwIcon className="size-3.5" />
                <span className="hidden sm:inline">Rotate right</span>
              </Button>
              <Button
                disabled={processing}
                onClick={handleReset}
                size="xs"
                type="button"
                variant="ghost"
              >
                <RetryIcon className="size-3.5" />
                Reset
              </Button>
            </div>
          </div>

          <div className="flex min-h-44 flex-1 items-center justify-center overflow-auto rounded-lg border border-border bg-muted/40 p-2 sm:min-h-60 sm:p-4">
            {decodeFailed ? (
              <div className="max-w-md space-y-1 text-center text-sm text-muted-foreground">
                <p className="font-medium text-foreground">
                  Preview unavailable for this image
                </p>
                <p className="text-xs">
                  {file.size <= IMAGE_UPLOAD_MAX_BYTES
                    ? 'You can still confirm to upload the original file and let the server optimize it to ≤ 2560px.'
                    : 'This file cannot be decoded in the browser and exceeds the 15 MiB upload limit.'}
                </p>
              </div>
            ) : previewUrl ? (
              <ReactCrop
                aspect={aspectValue}
                className="max-h-[46dvh] max-w-full sm:max-h-[54dvh]"
                crop={activeCrop}
                disabled={processing}
                minHeight={16}
                minWidth={16}
                onChange={(pixelCrop, percentCrop) => {
                  setActiveCrop(pixelCrop);
                  setCropRect(fromPercentCrop(percentCrop));
                }}
                onComplete={(_pixelCrop, percentCrop) => {
                  setCropRect(fromPercentCrop(percentCrop));
                }}
                ruleOfThirds
              >
                <img
                  alt={file.name}
                  className="block max-h-[46dvh] max-w-full object-contain select-none sm:max-h-[54dvh]"
                  src={previewUrl}
                />
              </ReactCrop>
            ) : (
              <p className="text-xs text-muted-foreground">Loading preview…</p>
            )}
          </div>

          <div
            aria-live="polite"
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-muted/20 px-3 py-2 text-xs"
            data-crop-metrics="true"
          >
            {naturalDims && targetDims ? (
              <>
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-muted-foreground">
                  <span>
                    <strong className="font-medium text-foreground">
                      Original:
                    </strong>{' '}
                    {naturalDims.width}×{naturalDims.height} (
                    {formatBytes(file.size)})
                  </span>
                  <span aria-hidden="true">→</span>
                  <span>
                    <strong className="font-medium text-foreground">
                      Output:
                    </strong>{' '}
                    {targetDims.outputWidth}×{targetDims.outputHeight}
                    {estimatedBytes !== null
                      ? ` (~${formatBytes(estimatedBytes)}, WebP)`
                      : ''}
                  </span>
                  {rotation !== 0 && (
                    <span className="rounded bg-muted px-1.5 py-0.5 text-foreground">
                      {rotation}°
                    </span>
                  )}
                </div>
                {targetDims.originalSizeKept && (
                  <span
                    className="inline-flex shrink-0 items-center rounded-full border border-success/30 bg-success/10 px-2 py-0.5 font-medium text-foreground"
                    data-not-upscaled-badge="true"
                  >
                    Original size kept (not upscaled)
                  </span>
                )}
              </>
            ) : (
              <span className="text-muted-foreground">
                Original file: {formatBytes(file.size)} · Target max edge:{' '}
                {maxEdge}px
              </span>
            )}
          </div>

          {errorMessage && (
            <Alert variant="destructive">
              <AlertTitle>Could not prepare image</AlertTitle>
              <AlertDescription>{errorMessage}</AlertDescription>
            </Alert>
          )}
        </div>

        <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-3 py-2.5 sm:px-4 sm:py-3">
          <Button
            disabled={processing}
            onClick={onCancel}
            size="sm"
            type="button"
            variant="outline"
          >
            Cancel
          </Button>
          <div className="flex flex-wrap items-center justify-end gap-2">
            {mode === 'upload' && (
              <Button
                disabled={confirmDisabled}
                onClick={handleSkipCropAndOptimize}
                size="sm"
                type="button"
                variant="outline"
              >
                Skip crop &amp; optimize
              </Button>
            )}
            <Button
              disabled={confirmDisabled}
              onClick={handleConfirm}
              ref={confirmButtonRef}
              size="sm"
              type="button"
            >
              {processing
                ? 'Optimizing…'
                : mode === 'batch-item'
                  ? 'Apply crop'
                  : 'Confirm & Upload'}
              {!processing && (
                <span
                  aria-hidden="true"
                  className="ml-1 hidden rounded border border-primary-foreground/30 px-1 font-mono text-[10px] font-normal opacity-80 sm:inline"
                >
                  Enter
                </span>
              )}
            </Button>
          </div>
        </footer>
      </div>
    </div>
  );
}
