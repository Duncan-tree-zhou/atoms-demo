import { cn } from 'cn';
import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';
import { Button } from '@/UI/Base/button';
import { getAssetThumbnailUrl } from '../media-assets';
import type { MediaAsset } from '../types';
import { CheckIcon, CloseIcon, ImageIcon, PlayIcon, VideoIcon } from './Icons';

export interface ComposerAssetPickerProps {
  sessionId?: string;
  assets: readonly MediaAsset[];
  selectedAssetIds: ReadonlySet<string>;
  disabled?: boolean;
  onToggleAsset: (asset: MediaAsset) => void;
}

interface PopoverPosition {
  left: number;
  top: number;
  maxHeight: number;
  placement: 'top' | 'bottom';
}

const VIEWPORT_MARGIN = 8;
const TRIGGER_GAP = 8;
const MAX_POPOVER_HEIGHT = 320;
const MIN_POPOVER_HEIGHT = 140;

function getAssetLabel(asset: MediaAsset): string {
  const display = asset.display_name.trim();
  return display !== '' ? display : asset.original_filename;
}

/**
 * Overflow-safe quick media library popover anchored to the Composer's
 * `Library` button. Renders into `document.body` via `createPortal` with
 * viewport-clamped `position: fixed` coordinates so scroll containers and
 * narrow mobile viewports (`390×844`) never clip the picker.
 */
export function ComposerAssetPicker({
  sessionId,
  assets,
  selectedAssetIds,
  disabled = false,
  onToggleAsset,
}: ComposerAssetPickerProps) {
  const baseId = useId();
  const popoverId = `${baseId}-library-popover`;
  const headingId = `${baseId}-library-heading`;

  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<PopoverPosition | null>(null);

  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const anchorRectRef = useRef<{ left: number; top: number } | null>(null);
  const lastSessionIdRef = useRef(sessionId);

  const readyAssets = useMemo(
    () => assets.filter((asset) => asset.status === 'ready'),
    [assets],
  );

  const selectedReadyCount = useMemo(
    () =>
      readyAssets.reduce(
        (count, asset) => count + (selectedAssetIds.has(asset.id) ? 1 : 0),
        0,
      ),
    [readyAssets, selectedAssetIds],
  );

  const closeAndFocusTrigger = useCallback(() => {
    setOpen(false);
    triggerRef.current?.focus({ preventScroll: true });
  }, []);

  // Reset open state cleanly when switching sessions or entering deletion.
  useEffect(() => {
    if (lastSessionIdRef.current !== sessionId) {
      lastSessionIdRef.current = sessionId;
      setOpen(false);
    }
  }, [sessionId]);

  useEffect(() => {
    if (disabled && open) {
      setOpen(false);
    }
  }, [disabled, open]);

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current;
    const popover = popoverRef.current;
    if (!trigger || !popover) return;

    const triggerRect = trigger.getBoundingClientRect();
    const popoverRect = popover.getBoundingClientRect();
    anchorRectRef.current = { left: triggerRect.left, top: triggerRect.top };

    const viewportWidth = window.innerWidth;
    const viewportHeight = window.innerHeight;
    const popoverWidth = Math.min(
      popoverRect.width || 352,
      Math.max(200, viewportWidth - VIEWPORT_MARGIN * 2),
    );

    const maxLeft = Math.max(
      VIEWPORT_MARGIN,
      viewportWidth - popoverWidth - VIEWPORT_MARGIN,
    );
    const left = Math.min(Math.max(VIEWPORT_MARGIN, triggerRect.left), maxLeft);

    const spaceAbove = Math.max(
      0,
      triggerRect.top - TRIGGER_GAP - VIEWPORT_MARGIN,
    );
    const spaceBelow = Math.max(
      0,
      viewportHeight - triggerRect.bottom - TRIGGER_GAP - VIEWPORT_MARGIN,
    );

    const preferTop =
      spaceAbove >= MIN_POPOVER_HEIGHT || spaceAbove >= spaceBelow;
    const placement: 'top' | 'bottom' = preferTop ? 'top' : 'bottom';
    const availableHeight = placement === 'top' ? spaceAbove : spaceBelow;
    const maxHeight = Math.max(
      120,
      Math.min(MAX_POPOVER_HEIGHT, availableHeight),
    );
    const measuredHeight = Math.min(popoverRect.height || maxHeight, maxHeight);

    let top =
      placement === 'top'
        ? triggerRect.top - measuredHeight - TRIGGER_GAP
        : triggerRect.bottom + TRIGGER_GAP;

    const maxTop = Math.max(
      VIEWPORT_MARGIN,
      viewportHeight - measuredHeight - VIEWPORT_MARGIN,
    );
    top = Math.min(Math.max(VIEWPORT_MARGIN, top), maxTop);

    setPosition({ left, top, maxHeight, placement });
  }, []);

  // biome-ignore lint/correctness/useExhaustiveDependencies: recompute popover position when ready asset count changes height
  useLayoutEffect(() => {
    if (!open) {
      setPosition(null);
      anchorRectRef.current = null;
      return;
    }
    updatePosition();
  }, [open, readyAssets.length, updatePosition]);

  useEffect(() => {
    if (!open || position === null) return;
    const popover = popoverRef.current;
    if (popover && !popover.contains(document.activeElement)) {
      popover.focus({ preventScroll: true });
    }
  }, [open, position]);

  useEffect(() => {
    if (!open) return;

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      closeAndFocusTrigger();
    };

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Node)) return;
      if (triggerRef.current?.contains(target)) return;
      if (popoverRef.current?.contains(target)) return;
      setOpen(false);
    };

    const handleScroll = (event: Event) => {
      const target = event.target;
      if (target instanceof Node && popoverRef.current?.contains(target)) {
        return;
      }
      if (event.isTrusted && anchorRectRef.current && triggerRef.current) {
        const current = triggerRef.current.getBoundingClientRect();
        if (
          Math.abs(current.top - anchorRectRef.current.top) < 2 &&
          Math.abs(current.left - anchorRectRef.current.left) < 2
        ) {
          return;
        }
      }
      setOpen(false);
    };

    const handleResize = () => {
      updatePosition();
    };

    document.addEventListener('keydown', handleKeyDown);
    document.addEventListener('pointerdown', handlePointerDown);
    window.addEventListener('scroll', handleScroll, true);
    window.addEventListener('resize', handleResize);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      document.removeEventListener('pointerdown', handlePointerDown);
      window.removeEventListener('scroll', handleScroll, true);
      window.removeEventListener('resize', handleResize);
    };
  }, [closeAndFocusTrigger, open, updatePosition]);

  const popoverNode =
    open && typeof document !== 'undefined'
      ? createPortal(
          <div
            aria-labelledby={headingId}
            className={cn(
              'fixed z-50 flex w-[min(22rem,calc(100vw-1rem))] flex-col overflow-hidden rounded-xl border border-border bg-popover text-popover-foreground shadow-lg outline-none',
              position === null && 'invisible',
            )}
            data-composer-asset-picker="true"
            data-placement={position?.placement ?? 'top'}
            id={popoverId}
            ref={popoverRef}
            role="dialog"
            style={{
              left: position?.left ?? 0,
              top: position?.top ?? 0,
              maxHeight: position?.maxHeight ?? MAX_POPOVER_HEIGHT,
            }}
            tabIndex={-1}
          >
            <div className="flex items-center justify-between gap-2 border-b border-border px-3 py-2">
              <div className="flex min-w-0 items-center gap-2">
                <h2
                  className="truncate text-xs font-semibold text-foreground"
                  id={headingId}
                >
                  Asset library
                </h2>
                {selectedReadyCount > 0 && (
                  <span className="shrink-0 rounded-full bg-primary/15 px-1.5 py-0.5 text-[10px] leading-none font-semibold text-primary tabular-nums">
                    {selectedReadyCount} selected
                  </span>
                )}
              </div>
              <Button
                aria-label="Close asset library"
                onClick={closeAndFocusTrigger}
                size="icon-xs"
                type="button"
                variant="ghost"
              >
                <CloseIcon className="size-3.5" />
              </Button>
            </div>

            <div className="min-h-0 flex-1 overflow-y-auto overscroll-y-contain p-2.5">
              {readyAssets.length === 0 ? (
                <div className="flex flex-col items-center justify-center gap-2 py-6 text-center">
                  <span className="inline-flex size-9 items-center justify-center rounded-full bg-muted text-muted-foreground">
                    <ImageIcon className="size-4" />
                  </span>
                  <p className="max-w-60 text-xs leading-relaxed text-muted-foreground">
                    No uploaded assets yet — use Attach or the Assets tab
                  </p>
                </div>
              ) : (
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                  {readyAssets.map((asset) => {
                    const label = getAssetLabel(asset);
                    const thumbUrl = getAssetThumbnailUrl(asset);
                    const isSelected = selectedAssetIds.has(asset.id);
                    const isVideo = asset.kind === 'video';
                    return (
                      <button
                        aria-label={`${isSelected ? 'Remove' : 'Attach'} ${label}`}
                        aria-pressed={isSelected}
                        className={cn(
                          'group flex min-w-0 flex-col rounded-lg border p-1 text-left transition-all outline-none focus-visible:ring-2 focus-visible:ring-ring/60',
                          isSelected
                            ? 'border-primary bg-primary/5 ring-2 ring-primary/30'
                            : 'border-border bg-card hover:border-ring/60 hover:bg-muted/40',
                        )}
                        data-library-asset-id={asset.id}
                        key={asset.id}
                        onClick={() => onToggleAsset(asset)}
                        type="button"
                      >
                        <div className="relative aspect-[4/3] w-full overflow-hidden rounded-md bg-muted">
                          {thumbUrl ? (
                            <img
                              alt=""
                              className="size-full object-cover"
                              loading="lazy"
                              src={thumbUrl}
                            />
                          ) : (
                            <div className="flex size-full items-center justify-center text-muted-foreground">
                              {isVideo ? (
                                <VideoIcon className="size-5" />
                              ) : (
                                <ImageIcon className="size-5" />
                              )}
                            </div>
                          )}
                          <span className="absolute bottom-1 left-1 inline-flex items-center gap-0.5 rounded bg-background/85 px-1 py-0.5 text-[10px] leading-none font-medium text-foreground shadow-2xs backdrop-blur-xs">
                            {isVideo && <PlayIcon className="size-2.5" />}
                            {isVideo ? 'Video' : 'Image'}
                          </span>
                          {isSelected && (
                            <span
                              aria-hidden="true"
                              className="absolute top-1 right-1 inline-flex size-5 items-center justify-center rounded-full bg-primary text-primary-foreground shadow-xs"
                              data-library-selected-check="true"
                            >
                              <CheckIcon className="size-3" />
                            </span>
                          )}
                        </div>
                        <span
                          className="mt-1 block w-full truncate px-0.5 text-xs font-medium text-foreground"
                          title={label}
                        >
                          {label}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          </div>,
          document.body,
        )
      : null;

  return (
    <>
      <Button
        aria-controls={open ? popoverId : undefined}
        aria-expanded={open}
        aria-haspopup="dialog"
        className="shrink-0"
        disabled={disabled}
        onClick={() => setOpen((current) => !current)}
        ref={triggerRef}
        size="xs"
        title={
          disabled
            ? 'Asset library is disabled while the session is being deleted.'
            : 'Attach from session media library'
        }
        type="button"
        variant={open ? 'secondary' : 'outline'}
      >
        <ImageIcon className="size-3.5" />
        Library
      </Button>
      {popoverNode}
    </>
  );
}
