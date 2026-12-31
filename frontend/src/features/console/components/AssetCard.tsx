import { cn } from 'cn';
import {
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import { Button } from '@/UI/Base/button';
import type { MediaAssetUpdateBody } from '../api';
import { describeMediaError, isUnauthorizedError } from '../errors';
import {
  formatBytes,
  formatDimensions,
  formatDurationMs,
  getAssetThumbnailUrl,
  MEDIA_ALT_TEXT_MAX,
  MEDIA_DISPLAY_NAME_MAX,
  validateAssetMetadataEdit,
} from '../media-assets';
import type { MediaAsset } from '../types';
import {
  AlertIcon,
  ChatIcon,
  ImageIcon,
  PencilIcon,
  PlayIcon,
  TrashIcon,
  VideoIcon,
} from './Icons';

export interface AssetCardProps {
  asset: MediaAsset;
  disabled: boolean;
  onPreview: (asset: MediaAsset) => void;
  onUseInChat: (asset: MediaAsset) => void;
  onUpdate: (assetId: string, body: MediaAssetUpdateBody) => Promise<unknown>;
  onDelete: (assetId: string) => Promise<unknown>;
}

const statusConfig: Record<
  MediaAsset['status'],
  { label: string; className: string }
> = {
  uploading: {
    label: 'Uploading',
    className: 'border-info/30 bg-info/10 text-info',
  },
  processing: {
    label: 'Processing',
    className: 'border-warning/30 bg-warning/10 text-warning',
  },
  ready: {
    label: 'Ready',
    className: 'border-success/30 bg-success/10 text-success',
  },
  failed: {
    label: 'Failed',
    className: 'border-destructive/30 bg-destructive/10 text-destructive',
  },
  deleting: {
    label: 'Deleting',
    className: 'border-warning/30 bg-warning/10 text-warning',
  },
  deleted: {
    label: 'Deleted',
    className: 'border-border bg-muted text-muted-foreground',
  },
};

function isImeComposing(event: ReactKeyboardEvent<HTMLElement>): boolean {
  return (
    event.nativeEvent.isComposing ||
    event.key === 'Process' ||
    event.nativeEvent.keyCode === 229
  );
}

function areTagsEqual(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false;
  for (let index = 0; index < a.length; index += 1) {
    if (a[index] !== b[index]) return false;
  }
  return true;
}

export function AssetCard({
  asset,
  disabled,
  onPreview,
  onUseInChat,
  onUpdate,
  onDelete,
}: AssetCardProps) {
  const nameInputId = useId();
  const altInputId = useId();
  const tagsInputId = useId();

  const [editing, setEditing] = useState(false);
  const [displayNameDraft, setDisplayNameDraft] = useState(asset.display_name);
  const [altTextDraft, setAltTextDraft] = useState(asset.alt_text ?? '');
  const [tagsDraft, setTagsDraft] = useState(asset.tags.join(', '));
  const [saving, setSaving] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [restoreEditFocus, setRestoreEditFocus] = useState(false);

  const editButtonRef = useRef<HTMLButtonElement | null>(null);
  const nameInputRef = useRef<HTMLInputElement | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (disabled) {
      setEditing(false);
      setConfirmingDelete(false);
      setEditError(null);
      setDeleteError(null);
    }
  }, [disabled]);

  useEffect(() => {
    if (editing) {
      nameInputRef.current?.focus();
    } else if (restoreEditFocus) {
      setRestoreEditFocus(false);
      editButtonRef.current?.focus();
    }
  }, [editing, restoreEditFocus]);

  const startEdit = () => {
    if (disabled) return;
    setDisplayNameDraft(asset.display_name);
    setAltTextDraft(asset.alt_text ?? '');
    setTagsDraft(asset.tags.join(', '));
    setEditError(null);
    setConfirmingDelete(false);
    setEditing(true);
  };

  const cancelEdit = () => {
    if (saving) return;
    setEditing(false);
    setEditError(null);
    setRestoreEditFocus(true);
  };

  const metadataValidation = editing
    ? validateAssetMetadataEdit({
        displayName: displayNameDraft,
        altText: altTextDraft,
        tagsText: tagsDraft,
      })
    : null;
  const isMetadataUnchanged =
    metadataValidation?.ok === true &&
    metadataValidation.value.display_name === asset.display_name &&
    metadataValidation.value.alt_text === asset.alt_text &&
    areTagsEqual(metadataValidation.value.tags, asset.tags);

  const submitEdit = async () => {
    if (saving || disabled) return;
    const validated = validateAssetMetadataEdit({
      displayName: displayNameDraft,
      altText: altTextDraft,
      tagsText: tagsDraft,
    });
    if (!validated.ok) {
      setEditError(validated.error);
      return;
    }
    if (
      validated.value.display_name === asset.display_name &&
      validated.value.alt_text === asset.alt_text &&
      areTagsEqual(validated.value.tags, asset.tags)
    ) {
      setEditing(false);
      setEditError(null);
      setRestoreEditFocus(true);
      return;
    }
    setSaving(true);
    setEditError(null);
    try {
      await onUpdate(asset.id, validated.value);
      if (!mountedRef.current) return;
      setSaving(false);
      setEditing(false);
      setRestoreEditFocus(true);
    } catch (caught) {
      if (!mountedRef.current) return;
      setSaving(false);
      if (isUnauthorizedError(caught)) return;
      setEditError(describeMediaError(caught));
    }
  };

  const handleEditFormSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void submitEdit();
  };

  const handleEditKeyDown = (event: ReactKeyboardEvent<HTMLElement>) => {
    if (isImeComposing(event)) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      cancelEdit();
    } else if (
      event.key === 'Enter' &&
      event.target instanceof HTMLInputElement
    ) {
      event.preventDefault();
      void submitEdit();
    }
  };

  const handleDeleteConfirm = async () => {
    if (deleting || disabled) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      await onDelete(asset.id);
    } catch (caught) {
      if (!mountedRef.current) return;
      setDeleting(false);
      if (isUnauthorizedError(caught)) return;
      setDeleteError(describeMediaError(caught));
    }
  };

  const thumbnailUrl = getAssetThumbnailUrl(asset);
  const dimensions = formatDimensions(asset.width, asset.height);
  const duration = formatDurationMs(asset.duration_ms);
  const badge = statusConfig[asset.status];
  const isReady = asset.status === 'ready';
  const isFailed = asset.status === 'failed';
  const isBusy = asset.status === 'uploading' || asset.status === 'processing';

  return (
    <article
      aria-label={`Media asset ${asset.display_name}`}
      className="flex min-w-0 flex-col overflow-hidden rounded-xl border border-border bg-card text-card-foreground shadow-xs"
      data-asset-id={asset.id}
      data-asset-status={asset.status}
    >
      <div className="relative aspect-video w-full overflow-hidden border-b border-border bg-muted/60">
        {isReady && thumbnailUrl ? (
          <button
            aria-label={`Preview ${asset.display_name}`}
            className="group relative flex size-full items-center justify-center overflow-hidden outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
            onClick={() => onPreview(asset)}
            type="button"
          >
            <img
              alt={asset.alt_text ?? asset.display_name}
              className="size-full object-cover transition-transform duration-200 group-hover:scale-105"
              loading="lazy"
              src={thumbnailUrl}
            />
            {asset.kind === 'video' && (
              <span
                aria-hidden="true"
                className="absolute inset-0 flex items-center justify-center bg-foreground/20 transition-colors group-hover:bg-foreground/30"
              >
                <span className="flex size-10 items-center justify-center rounded-full bg-background/90 text-foreground shadow-sm">
                  <PlayIcon className="size-4 translate-x-0.5" />
                </span>
              </span>
            )}
          </button>
        ) : (
          <div className="flex size-full flex-col items-center justify-center gap-2 px-3 text-center text-muted-foreground">
            {isBusy ? (
              <span
                aria-hidden="true"
                className="size-6 rounded-full border-2 border-muted-foreground/30 border-t-primary motion-safe:animate-spin"
              />
            ) : isFailed ? (
              <AlertIcon className="size-6 text-destructive" />
            ) : asset.kind === 'video' ? (
              <VideoIcon className="size-6" />
            ) : (
              <ImageIcon className="size-6" />
            )}
            <span className="text-xs font-medium">
              {asset.status === 'uploading'
                ? 'Uploading…'
                : asset.status === 'processing'
                  ? 'Processing…'
                  : isFailed
                    ? 'Processing failed'
                    : 'No preview'}
            </span>
          </div>
        )}

        <div className="pointer-events-none absolute top-2 left-2 flex flex-wrap items-center gap-1">
          <span
            className={cn(
              'inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium backdrop-blur-xs',
              badge.className,
            )}
          >
            {badge.label}
          </span>
        </div>

        {asset.kind === 'video' && duration && (
          <span
            className="pointer-events-none absolute right-2 bottom-2 rounded-md bg-foreground/80 px-1.5 py-0.5 font-mono text-xs font-medium text-background"
            data-video-duration="true"
          >
            {duration}
          </span>
        )}
      </div>

      <div className="flex min-w-0 flex-1 flex-col gap-2.5 p-3">
        {editing ? (
          <form
            className="flex flex-col gap-2"
            onKeyDown={handleEditKeyDown}
            onSubmit={handleEditFormSubmit}
          >
            <div className="flex flex-col gap-1">
              <label
                className="text-xs font-medium text-foreground"
                htmlFor={nameInputId}
              >
                Display name
              </label>
              <input
                className="h-8 w-full rounded-md border border-input bg-background px-2 text-sm text-foreground outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 disabled:opacity-50"
                disabled={saving}
                id={nameInputId}
                maxLength={MEDIA_DISPLAY_NAME_MAX}
                onChange={(event) => setDisplayNameDraft(event.target.value)}
                ref={nameInputRef}
                type="text"
                value={displayNameDraft}
              />
            </div>

            <div className="flex flex-col gap-1">
              <label
                className="text-xs font-medium text-foreground"
                htmlFor={altInputId}
              >
                Alt text
              </label>
              <input
                className="h-8 w-full rounded-md border border-input bg-background px-2 text-xs text-foreground outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 disabled:opacity-50"
                disabled={saving}
                id={altInputId}
                maxLength={MEDIA_ALT_TEXT_MAX}
                onChange={(event) => setAltTextDraft(event.target.value)}
                placeholder="Describe this asset for accessibility"
                type="text"
                value={altTextDraft}
              />
            </div>

            <div className="flex flex-col gap-1">
              <label
                className="text-xs font-medium text-foreground"
                htmlFor={tagsInputId}
              >
                Tags
              </label>
              <input
                className="h-8 w-full rounded-md border border-input bg-background px-2 text-xs text-foreground outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 disabled:opacity-50"
                disabled={saving}
                id={tagsInputId}
                onChange={(event) => setTagsDraft(event.target.value)}
                placeholder="hero, coffee, banner"
                type="text"
                value={tagsDraft}
              />
            </div>

            {editError && (
              <p className="text-xs text-destructive" role="alert">
                {editError}
              </p>
            )}

            <div className="flex items-center gap-1.5 pt-0.5">
              <Button
                disabled={saving || isMetadataUnchanged}
                size="xs"
                type="submit"
              >
                {saving ? 'Saving…' : 'Save'}
              </Button>
              <Button
                disabled={saving}
                onClick={cancelEdit}
                size="xs"
                type="button"
                variant="outline"
              >
                Cancel
              </Button>
            </div>
          </form>
        ) : (
          <>
            <div className="min-w-0">
              <h3
                className="truncate text-sm font-semibold text-foreground"
                title={asset.display_name}
              >
                {asset.display_name}
              </h3>
              <p className="mt-0.5 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-muted-foreground">
                <span className="inline-flex items-center gap-1">
                  {asset.kind === 'video' ? (
                    <VideoIcon className="size-3" />
                  ) : (
                    <ImageIcon className="size-3" />
                  )}
                  {asset.kind === 'video'
                    ? 'MP4'
                    : asset.mime_type.replace('image/', '').toUpperCase()}
                </span>
                {dimensions && <span>· {dimensions}</span>}
                {duration && <span>· {duration}</span>}
                {asset.size_bytes > 0 && (
                  <span>· {formatBytes(asset.size_bytes)}</span>
                )}
              </p>
            </div>

            {asset.alt_text && (
              <p className="line-clamp-2 text-xs wrap-break-word text-muted-foreground">
                {asset.alt_text}
              </p>
            )}

            {asset.tags.length > 0 && (
              <div className="flex flex-wrap gap-1">
                {asset.tags.map((tag) => (
                  <span
                    className="max-w-full truncate rounded-full border border-border bg-muted/60 px-2 py-0.5 text-xs text-muted-foreground"
                    key={tag}
                  >
                    {tag}
                  </span>
                ))}
              </div>
            )}

            {isFailed && (
              <div
                className="rounded-md border border-destructive/30 bg-destructive/5 px-2.5 py-2 text-xs text-destructive"
                role="alert"
              >
                {asset.error_message ??
                  'This media file could not be processed.'}
              </div>
            )}

            {deleteError && (
              <p className="text-xs text-destructive" role="alert">
                {deleteError}
              </p>
            )}

            <div className="mt-auto flex flex-wrap items-center gap-1.5 pt-1">
              {isReady && (
                <Button
                  disabled={disabled}
                  onClick={() => onUseInChat(asset)}
                  size="xs"
                  type="button"
                >
                  <ChatIcon className="size-3" />
                  Use in chat
                </Button>
              )}

              {!isFailed && (
                <Button
                  aria-label={`Edit ${asset.display_name}`}
                  disabled={disabled || deleting}
                  onClick={startEdit}
                  ref={editButtonRef}
                  size="xs"
                  type="button"
                  variant="outline"
                >
                  <PencilIcon className="size-3" />
                  Edit
                </Button>
              )}

              {confirmingDelete ? (
                <div className="flex flex-wrap items-center gap-1.5">
                  <Button
                    disabled={disabled || deleting}
                    onClick={() => {
                      void handleDeleteConfirm();
                    }}
                    size="xs"
                    type="button"
                    variant="destructive"
                  >
                    {deleting ? 'Deleting…' : 'Confirm delete'}
                  </Button>
                  <Button
                    disabled={deleting}
                    onClick={() => {
                      setConfirmingDelete(false);
                      setDeleteError(null);
                    }}
                    size="xs"
                    type="button"
                    variant="outline"
                  >
                    Cancel
                  </Button>
                </div>
              ) : (
                <Button
                  aria-label={
                    isFailed
                      ? `Dismiss failed asset ${asset.display_name}`
                      : `Delete ${asset.display_name}`
                  }
                  disabled={disabled || deleting}
                  onClick={() => {
                    if (isFailed) {
                      void handleDeleteConfirm();
                    } else {
                      setConfirmingDelete(true);
                      setDeleteError(null);
                    }
                  }}
                  size="xs"
                  type="button"
                  variant="outline"
                >
                  <TrashIcon className="size-3" />
                  {isFailed ? (deleting ? 'Removing…' : 'Dismiss') : 'Delete'}
                </Button>
              )}
            </div>
          </>
        )}
      </div>
    </article>
  );
}
