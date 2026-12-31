import { cn } from 'cn';
import { useEffect, useId, useRef, useState } from 'react';
import { Button } from '@/UI/Base/button';
import {
  formatBytes,
  formatDimensions,
  formatDurationMs,
  getAssetPreviewUrl,
  getVideoPosterUrl,
} from '../media-assets';
import type { MediaAsset } from '../types';
import { ChatIcon, CloseIcon } from './Icons';

export interface AssetPreviewModalProps {
  asset: MediaAsset;
  disabled?: boolean;
  onClose: () => void;
  onUseInChat: (asset: MediaAsset) => void;
}

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), video[controls], [tabindex]:not([tabindex="-1"])';

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
  ).filter((element) => element.getAttribute('aria-hidden') !== 'true');
}

export function AssetPreviewModal({
  asset,
  disabled = false,
  onClose,
  onUseInChat,
}: AssetPreviewModalProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const onCloseRef = useRef(onClose);
  const [zoomed, setZoomed] = useState(false);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  const previewUrl = getAssetPreviewUrl(asset);
  const posterUrl = getVideoPosterUrl(asset);
  const dimensions = formatDimensions(asset.width, asset.height);
  const duration = formatDurationMs(asset.duration_ms);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    const previouslyFocused =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    (closeButtonRef.current ?? dialog).focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onCloseRef.current();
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

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        aria-label="Close asset preview"
        className="absolute inset-0 bg-foreground/60"
        onClick={onClose}
        type="button"
      />
      <div
        aria-labelledby={titleId}
        aria-modal="true"
        className="relative z-10 flex max-h-[90dvh] w-full max-w-4xl flex-col overflow-hidden rounded-xl border border-border bg-card text-card-foreground shadow-xl outline-none"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3 sm:gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-base font-semibold" id={titleId}>
              {asset.display_name}
            </h2>
            <p className="truncate text-xs text-muted-foreground">
              {asset.original_filename} · {asset.mime_type} ·{' '}
              {formatBytes(asset.size_bytes)}
              {dimensions ? ` · ${dimensions}` : ''}
              {duration ? ` · ${duration}` : ''}
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {asset.kind === 'image' && previewUrl && (
              <Button
                onClick={() => setZoomed((current) => !current)}
                size="sm"
                type="button"
                variant="outline"
              >
                {zoomed ? 'Reset zoom' : 'Zoom in'}
              </Button>
            )}
            <Button
              disabled={disabled}
              onClick={() => {
                onClose();
                onUseInChat(asset);
              }}
              size="sm"
              type="button"
            >
              <ChatIcon className="size-3.5" />
              Use in chat
            </Button>
            <Button
              aria-label="Close preview"
              onClick={onClose}
              ref={closeButtonRef}
              size="icon-sm"
              type="button"
              variant="ghost"
            >
              <CloseIcon className="size-4" />
            </Button>
          </div>
        </header>

        <div className="flex min-h-0 flex-1 items-center justify-center overflow-auto bg-muted/40 p-4">
          {asset.kind === 'video' && previewUrl ? (
            // biome-ignore lint/a11y/useMediaCaption: User-uploaded MP4 assets do not include separate caption tracks in MVP
            <video
              className="max-h-[65dvh] max-w-full rounded-lg bg-foreground/10"
              controls
              playsInline
              poster={posterUrl ?? undefined}
              preload="metadata"
              src={previewUrl}
            />
          ) : previewUrl ? (
            // biome-ignore lint/a11y/useKeyWithClickEvents: Keyboard zoom is provided by the dedicated header Zoom button
            <img
              alt={asset.alt_text ?? asset.display_name}
              className={cn(
                'rounded-lg transition-transform',
                zoomed
                  ? 'max-w-none cursor-zoom-out'
                  : 'max-h-[65dvh] max-w-full cursor-zoom-in object-contain',
              )}
              onClick={() => setZoomed((current) => !current)}
              src={previewUrl}
            />
          ) : (
            <p className="text-sm text-muted-foreground">
              Preview is unavailable for this asset.
            </p>
          )}
        </div>

        {(asset.alt_text || asset.tags.length > 0) && (
          <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-3 text-xs text-muted-foreground">
            {asset.alt_text && (
              <p className="min-w-0 wrap-break-word">
                <span className="font-medium text-foreground">Alt text:</span>{' '}
                {asset.alt_text}
              </p>
            )}
            {asset.tags.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                {asset.tags.map((tag) => (
                  <span
                    className="rounded-full border border-border bg-muted px-2 py-0.5 text-xs text-foreground"
                    key={tag}
                  >
                    {tag}
                  </span>
                ))}
              </div>
            )}
          </footer>
        )}
      </div>
    </div>
  );
}
