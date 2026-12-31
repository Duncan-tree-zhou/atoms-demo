import { cn } from 'cn';
import {
  type ChangeEvent,
  type DragEvent,
  useCallback,
  useRef,
  useState,
} from 'react';
import {
  Alert,
  AlertAction,
  AlertDescription,
  AlertTitle,
} from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/UI/Base/empty';
import { Skeleton } from '@/UI/Base/skeleton';
import type { MediaAssetUpdateBody } from '../api';
import {
  formatBytes,
  MEDIA_ACCEPT_ATTRIBUTE,
  MEDIA_FORMAT_HINTS,
} from '../media-assets';
import {
  isDeletionStatus,
  type MediaAsset,
  type MediaQuota,
  type SessionStatus,
} from '../types';
import type {
  ActiveMediaUpload,
  MediaUploadFeedbackError,
  PublishedDeleteNotice,
} from '../useSessionAssets';
import { AssetCard } from './AssetCard';
import { AssetPreviewModal } from './AssetPreviewModal';
import { CloseIcon, ImageIcon, RetryIcon, UploadIcon } from './Icons';

export type AssetKindFilter = 'all' | 'image' | 'video';

export interface AssetsPanelProps {
  assets: MediaAsset[];
  quota: MediaQuota;
  loading: boolean;
  refreshing: boolean;
  error: string | null;
  sessionStatus: SessionStatus;
  activeUploads: ActiveMediaUpload[];
  uploadErrors: MediaUploadFeedbackError[];
  publishedDeleteNotice: PublishedDeleteNotice | null;
  onRefresh: () => void;
  onUploadFiles: (files: readonly File[] | FileList) => void;
  onCancelUpload: (localId: string) => void;
  onDismissUploadError: (errorId: string) => void;
  onClearPublishedDeleteNotice: () => void;
  onUpdateAsset: (
    assetId: string,
    body: MediaAssetUpdateBody,
  ) => Promise<unknown>;
  onDeleteAsset: (assetId: string) => Promise<unknown>;
  onUseInChat: (asset: MediaAsset) => void;
}

export function AssetsPanel({
  assets,
  quota,
  loading,
  refreshing,
  error,
  sessionStatus,
  activeUploads,
  uploadErrors,
  publishedDeleteNotice,
  onRefresh,
  onUploadFiles,
  onCancelUpload,
  onDismissUploadError,
  onClearPublishedDeleteNotice,
  onUpdateAsset,
  onDeleteAsset,
  onUseInChat,
}: AssetsPanelProps) {
  const [filter, setFilter] = useState<AssetKindFilter>('all');
  const [dragging, setDragging] = useState(false);
  const [previewAssetId, setPreviewAssetId] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const handleClosePreview = useCallback(() => {
    setPreviewAssetId(null);
  }, []);

  const deletionDisabled = isDeletionStatus(sessionStatus);
  const previewAsset =
    previewAssetId !== null
      ? (assets.find(
          (item) => item.id === previewAssetId && item.status === 'ready',
        ) ?? null)
      : null;

  const imageCount = assets.filter((item) => item.kind === 'image').length;
  const videoCount = assets.filter((item) => item.kind === 'video').length;
  const filteredAssets = assets.filter((item) => {
    if (filter === 'all') return true;
    return item.kind === filter;
  });

  const bytePercent = Math.min(
    100,
    Math.round((quota.used_bytes / Math.max(1, quota.limit_bytes)) * 100),
  );
  const countPercent = Math.min(
    100,
    Math.round((quota.asset_count / Math.max(1, quota.max_assets)) * 100),
  );

  const handleFileInputChange = (event: ChangeEvent<HTMLInputElement>) => {
    const files = event.target.files;
    if (files && files.length > 0 && !deletionDisabled) {
      onUploadFiles(files);
    }
    event.target.value = '';
  };

  const handleDragOver = (event: DragEvent<HTMLDivElement>) => {
    if (deletionDisabled) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
    if (!dragging) setDragging(true);
  };

  const handleDragLeave = (event: DragEvent<HTMLDivElement>) => {
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
      setDragging(false);
    }
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    if (deletionDisabled) return;
    const files = event.dataTransfer.files;
    if (files && files.length > 0) {
      onUploadFiles(files);
    }
  };

  return (
    <section
      aria-label="Session assets"
      className="relative min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-y-contain px-4 py-5 sm:px-6"
    >
      <div className="mx-auto flex max-w-5xl flex-col gap-5">
        <header className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 className="text-base font-semibold text-foreground">Assets</h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {MEDIA_FORMAT_HINTS}
            </p>
          </div>
          <Button
            aria-label="Refresh assets"
            disabled={refreshing}
            onClick={onRefresh}
            size="sm"
            type="button"
            variant="outline"
          >
            <RetryIcon
              className={cn(
                'size-3.5',
                refreshing && 'motion-safe:animate-spin',
              )}
            />
            {refreshing ? 'Refreshing…' : 'Refresh'}
          </Button>
        </header>

        <section
          aria-label="Media quota"
          className="grid grid-cols-1 gap-3 rounded-xl border border-border bg-card p-3.5 sm:grid-cols-2"
        >
          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2 text-xs">
              <span className="font-medium text-foreground">Storage</span>
              <span className="text-muted-foreground">
                {formatBytes(quota.used_bytes)} /{' '}
                {formatBytes(quota.limit_bytes)}
              </span>
            </div>
            <div
              aria-label="Media storage usage"
              aria-valuemax={100}
              aria-valuemin={0}
              aria-valuenow={bytePercent}
              className="h-2 w-full overflow-hidden rounded-full bg-muted"
              role="progressbar"
            >
              <div
                className={cn(
                  'h-full rounded-full transition-all',
                  bytePercent >= 90 ? 'bg-destructive' : 'bg-primary',
                )}
                style={{ width: `${bytePercent}%` }}
              />
            </div>
          </div>

          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2 text-xs">
              <span className="font-medium text-foreground">Asset count</span>
              <span className="text-muted-foreground">
                {quota.asset_count} / {quota.max_assets}
              </span>
            </div>
            <div
              aria-label="Asset count usage"
              aria-valuemax={100}
              aria-valuemin={0}
              aria-valuenow={countPercent}
              className="h-2 w-full overflow-hidden rounded-full bg-muted"
              role="progressbar"
            >
              <div
                className={cn(
                  'h-full rounded-full transition-all',
                  countPercent >= 90 ? 'bg-destructive' : 'bg-primary',
                )}
                style={{ width: `${countPercent}%` }}
              />
            </div>
          </div>
        </section>

        {deletionDisabled && (
          <div
            className="rounded-lg border border-warning/30 bg-warning/10 px-3.5 py-2.5 text-sm text-foreground"
            role="note"
          >
            This session is in deletion. Uploading, editing, and deleting media
            assets are disabled until cleanup finishes or is finalized.
          </div>
        )}

        {publishedDeleteNotice && (
          <Alert role="status">
            <AlertTitle>Removed from draft library</AlertTitle>
            <AlertDescription>
              &ldquo;{publishedDeleteNotice.displayName}&rdquo; was removed from
              this session&apos;s draft assets. Your currently published site
              will keep working until your next Publish.
            </AlertDescription>
            <AlertAction>
              <Button
                aria-label="Dismiss published asset notice"
                onClick={onClearPublishedDeleteNotice}
                size="icon-xs"
                type="button"
                variant="ghost"
              >
                <CloseIcon className="size-3" />
              </Button>
            </AlertAction>
          </Alert>
        )}

        {/* biome-ignore lint/a11y/noStaticElementInteractions: Drag-and-drop dropzone supplements the keyboard-accessible file picker button */}
        <div
          className={cn(
            'flex flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed px-4 py-6 text-center transition-colors',
            deletionDisabled
              ? 'border-border bg-muted/30 opacity-60'
              : dragging
                ? 'border-primary bg-primary/5'
                : 'border-border bg-muted/20 hover:border-ring/60',
          )}
          data-dropzone="assets"
          onDragLeave={handleDragLeave}
          onDragOver={handleDragOver}
          onDrop={handleDrop}
        >
          <input
            accept={MEDIA_ACCEPT_ATTRIBUTE}
            aria-label="Upload media files"
            className="sr-only"
            disabled={deletionDisabled}
            multiple
            onChange={handleFileInputChange}
            ref={fileInputRef}
            type="file"
          />
          <UploadIcon className="size-6 text-muted-foreground" />
          <div className="space-y-0.5">
            <p className="text-sm font-medium text-foreground">
              Drag and drop images or MP4 videos here
            </p>
            <p className="text-xs text-muted-foreground">
              {MEDIA_FORMAT_HINTS}
            </p>
          </div>
          <Button
            disabled={deletionDisabled}
            onClick={() => fileInputRef.current?.click()}
            size="sm"
            type="button"
            variant="outline"
          >
            <UploadIcon className="size-3.5" />
            Choose files
          </Button>
        </div>

        {activeUploads.length > 0 && (
          <section aria-label="Active uploads" className="flex flex-col gap-2">
            {activeUploads.map((upload) => (
              <div
                className="flex flex-col gap-1.5 rounded-lg border border-border bg-card p-3"
                data-active-upload={upload.localId}
                key={upload.localId}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium text-foreground">
                      {upload.filename}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {upload.phase === 'init'
                        ? 'Preparing upload…'
                        : upload.phase === 'completing'
                          ? 'Finalizing upload…'
                          : `Uploading ${formatBytes(upload.uploadedBytes)} / ${formatBytes(upload.totalBytes)} (${upload.percent}%)`}
                    </p>
                  </div>
                  <Button
                    aria-label={`Cancel upload ${upload.filename}`}
                    onClick={() => onCancelUpload(upload.localId)}
                    size="xs"
                    type="button"
                    variant="outline"
                  >
                    Cancel
                  </Button>
                </div>
                <div
                  aria-label={`Upload progress for ${upload.filename}`}
                  aria-valuemax={100}
                  aria-valuemin={0}
                  aria-valuenow={upload.percent}
                  className="h-1.5 w-full overflow-hidden rounded-full bg-muted"
                  role="progressbar"
                >
                  <div
                    className="h-full rounded-full bg-primary transition-all"
                    style={{ width: `${upload.percent}%` }}
                  />
                </div>
              </div>
            ))}
          </section>
        )}

        {uploadErrors.length > 0 && (
          <div className="flex flex-col gap-2">
            {uploadErrors.map((item) => (
              <Alert key={item.id} variant="destructive">
                <AlertTitle>Could not upload {item.filename}</AlertTitle>
                <AlertDescription>{item.message}</AlertDescription>
                <AlertAction>
                  <Button
                    aria-label={`Dismiss upload error for ${item.filename}`}
                    onClick={() => onDismissUploadError(item.id)}
                    size="icon-xs"
                    type="button"
                    variant="ghost"
                  >
                    <CloseIcon className="size-3" />
                  </Button>
                </AlertAction>
              </Alert>
            ))}
          </div>
        )}

        {error && (
          <Alert variant="destructive">
            <AlertTitle>Could not load assets</AlertTitle>
            <AlertDescription>{error}</AlertDescription>
            <AlertAction>
              <Button
                onClick={onRefresh}
                size="xs"
                type="button"
                variant="outline"
              >
                Retry
              </Button>
            </AlertAction>
          </Alert>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2">
          <fieldset
            aria-label="Filter assets"
            className="m-0 flex flex-wrap items-center gap-1.5 border-0 p-0"
          >
            {(
              [
                { id: 'all', label: `All (${assets.length})` },
                { id: 'image', label: `Images (${imageCount})` },
                { id: 'video', label: `Videos (${videoCount})` },
              ] as const
            ).map((pill) => (
              <Button
                aria-pressed={filter === pill.id}
                key={pill.id}
                onClick={() => setFilter(pill.id)}
                size="xs"
                type="button"
                variant={filter === pill.id ? 'default' : 'outline'}
              >
                {pill.label}
              </Button>
            ))}
          </fieldset>
        </div>

        {loading ? (
          <div
            aria-busy="true"
            className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3"
          >
            <Skeleton className="h-56 w-full rounded-xl" />
            <Skeleton className="h-56 w-full rounded-xl" />
            <Skeleton className="h-56 w-full rounded-xl" />
          </div>
        ) : filteredAssets.length === 0 ? (
          <Empty className="rounded-xl border border-border bg-card py-10">
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <ImageIcon className="size-5" />
              </EmptyMedia>
              <EmptyTitle>
                {assets.length === 0
                  ? 'No media assets yet'
                  : `No ${filter === 'image' ? 'images' : 'videos'} in this session`}
              </EmptyTitle>
              <EmptyDescription>
                {assets.length === 0
                  ? 'Upload images or MP4 videos to use in your generated website.'
                  : 'Switch the filter above or upload a matching file.'}
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        ) : (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {filteredAssets.map((asset) => (
              <AssetCard
                asset={asset}
                disabled={deletionDisabled}
                key={asset.id}
                onDelete={onDeleteAsset}
                onPreview={(selected) => setPreviewAssetId(selected.id)}
                onUpdate={onUpdateAsset}
                onUseInChat={onUseInChat}
              />
            ))}
          </div>
        )}
      </div>

      {previewAsset && (
        <AssetPreviewModal
          asset={previewAsset}
          disabled={deletionDisabled}
          onClose={handleClosePreview}
          onUseInChat={onUseInChat}
        />
      )}
    </section>
  );
}
