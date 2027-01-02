import { cn } from 'cn';
import {
  type ChangeEvent,
  type ClipboardEvent,
  type DragEvent,
  type FormEvent,
  type KeyboardEvent,
  type RefObject,
  useId,
  useMemo,
  useRef,
  useState,
} from 'react';
import { Button } from '@/UI/Base/button';
import { Label } from '@/UI/Base/label';
import {
  getAssetThumbnailUrl,
  MEDIA_ACCEPT_ATTRIBUTE,
  serializeComposerMessage,
} from '../media-assets';
import type { MediaAsset } from '../types';
import type {
  ActiveMediaUpload,
  MediaUploadFeedbackError,
} from '../useSessionAssets';
import { ComposerAssetPicker } from './ComposerAssetPicker';
import {
  CloseIcon,
  ImageIcon,
  PaperclipIcon,
  PlayIcon,
  SendIcon,
  StopIcon,
  VideoIcon,
} from './Icons';

export interface ComposerProcessingAttachment {
  assetId: string;
  filename: string;
}

type ComposerProps = {
  sessionId?: string;
  disabled: boolean;
  mediaDisabled?: boolean;
  isTurnActive: boolean;
  cancelDisabled: boolean;
  cancelRequested: boolean;
  hint: string;
  placeholder?: string;
  value?: string;
  onValueChange?: (value: string) => void;
  textareaRef?: RefObject<HTMLTextAreaElement | null>;
  attachedAssets?: readonly MediaAsset[];
  availableAssets?: readonly MediaAsset[];
  activeUploads?: ActiveMediaUpload[];
  processingAttachments?: ComposerProcessingAttachment[];
  uploadErrors?: MediaUploadFeedbackError[];
  onAttachFiles?: (files: readonly File[] | FileList) => void;
  onToggleAsset?: (asset: MediaAsset) => void;
  onRemoveAttachedAsset?: (assetId: string) => void;
  onCancelUpload?: (localId: string) => void;
  onDismissUploadError?: (errorId: string) => void;
  onSend: (text: string) => boolean;
  onCancel: () => void;
};

function extractClipboardFiles(
  clipboardData: DataTransfer | null | undefined,
): File[] {
  if (!clipboardData) return [];
  const files: File[] = [];
  if (clipboardData.files && clipboardData.files.length > 0) {
    for (const file of Array.from(clipboardData.files)) {
      files.push(file);
    }
    return files;
  }
  if (clipboardData.items) {
    for (const item of Array.from(clipboardData.items)) {
      if (item.kind !== 'file') continue;
      const file = item.getAsFile();
      if (file) files.push(file);
    }
  }
  return files;
}

export function Composer({
  sessionId,
  disabled,
  mediaDisabled = false,
  isTurnActive,
  cancelDisabled,
  cancelRequested,
  hint,
  placeholder = 'Describe the site you want to build…',
  value,
  onValueChange,
  textareaRef,
  attachedAssets = [],
  availableAssets = [],
  activeUploads = [],
  processingAttachments = [],
  uploadErrors = [],
  onAttachFiles,
  onToggleAsset,
  onRemoveAttachedAsset,
  onCancelUpload,
  onDismissUploadError,
  onSend,
  onCancel,
}: ComposerProps) {
  const id = useId();
  const [internalDraft, setInternalDraft] = useState('');
  const [dragging, setDragging] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const isControlled = value !== undefined && onValueChange !== undefined;
  const draft = isControlled ? value : internalDraft;
  const setDraft = (next: string) => {
    if (isControlled) {
      onValueChange(next);
    } else {
      setInternalDraft(next);
    }
  };

  const selectedAssetIds = useMemo(
    () => new Set(attachedAssets.map((asset) => asset.id)),
    [attachedAssets],
  );

  const canSend =
    !disabled && (draft.trim() !== '' || attachedAssets.length > 0);
  const attachEnabled = onAttachFiles !== undefined && !mediaDisabled;

  const submit = () => {
    if (!canSend) return;
    const payload = serializeComposerMessage(draft, attachedAssets);
    if (payload === '') return;
    if (onSend(payload)) setDraft('');
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    submit();
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== 'Enter' || event.shiftKey) return;
    if (event.nativeEvent.isComposing) return;
    event.preventDefault();
    submit();
  };

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const files = event.target.files;
    if (files && files.length > 0 && attachEnabled) {
      onAttachFiles(files);
    }
    event.target.value = '';
  };

  const handleDragOver = (event: DragEvent<HTMLDivElement>) => {
    if (!attachEnabled) return;
    if (
      event.dataTransfer.types &&
      !Array.from(event.dataTransfer.types).includes('Files')
    ) {
      return;
    }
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
    if (!attachEnabled) return;
    const files = event.dataTransfer.files;
    setDragging(false);
    if (files && files.length > 0) {
      event.preventDefault();
      onAttachFiles(files);
    }
  };

  const handlePaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    if (!attachEnabled) return;
    const files = extractClipboardFiles(event.clipboardData);
    if (files.length === 0) return;
    event.preventDefault();
    onAttachFiles(files);
  };

  return (
    <form
      className="border-t border-border bg-background px-4 py-3 sm:px-6"
      onSubmit={handleSubmit}
    >
      <div className="mx-auto flex max-w-3xl flex-col gap-2">
        <Label className="sr-only" htmlFor={id}>
          Message
        </Label>
        {/* biome-ignore lint/a11y/noStaticElementInteractions: Dropzone wraps the accessible textarea and attach button */}
        <div
          className={cn(
            'flex flex-col gap-2 rounded-xl border border-input bg-card p-2 shadow-xs transition-shadow focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/30',
            disabled && 'bg-muted/40',
            dragging && 'border-primary ring-3 ring-primary/25',
          )}
          data-composer-dropzone="true"
          onDragLeave={handleDragLeave}
          onDragOver={handleDragOver}
          onDrop={handleDrop}
        >
          {attachedAssets.length > 0 && (
            <ul
              aria-label="Attached assets"
              className="flex flex-wrap items-center gap-1.5 px-1"
              data-composer-attached-assets="true"
            >
              {attachedAssets.map((asset) => {
                const label =
                  asset.display_name.trim() !== ''
                    ? asset.display_name.trim()
                    : asset.original_filename;
                const thumbUrl = getAssetThumbnailUrl(asset);
                const isVideo = asset.kind === 'video';
                return (
                  <li
                    className="inline-flex max-w-full items-center gap-1.5 rounded-lg border border-border bg-muted/60 py-1 pr-1 pl-1 text-xs text-foreground"
                    data-composer-asset-chip={asset.id}
                    key={asset.id}
                  >
                    <span className="relative flex size-7 shrink-0 items-center justify-center overflow-hidden rounded-md bg-background ring-1 ring-border/60">
                      {thumbUrl ? (
                        <img
                          alt=""
                          className="size-full object-cover"
                          src={thumbUrl}
                        />
                      ) : isVideo ? (
                        <VideoIcon className="size-3.5 text-muted-foreground" />
                      ) : (
                        <ImageIcon className="size-3.5 text-muted-foreground" />
                      )}
                      {isVideo && (
                        <span
                          aria-hidden="true"
                          className="absolute right-0.5 bottom-0.5 inline-flex size-3 items-center justify-center rounded-full bg-foreground/80 text-background"
                        >
                          <PlayIcon className="size-2" />
                        </span>
                      )}
                    </span>
                    <span
                      className="max-w-36 truncate font-medium sm:max-w-44"
                      title={label}
                    >
                      {label}
                    </span>
                    {onRemoveAttachedAsset && (
                      <Button
                        aria-label={`Remove ${label}`}
                        disabled={disabled}
                        onClick={() => onRemoveAttachedAsset(asset.id)}
                        size="icon-xs"
                        type="button"
                        variant="ghost"
                      >
                        <CloseIcon className="size-3" />
                      </Button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}

          {(activeUploads.length > 0 || processingAttachments.length > 0) && (
            <div
              aria-label="Composer media uploads"
              className="flex flex-wrap items-center gap-1.5 px-1"
              role="status"
            >
              {activeUploads.map((upload) => (
                <div
                  className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-border bg-muted/70 px-2 py-1 text-xs text-foreground"
                  key={upload.localId}
                >
                  <span className="max-w-44 truncate font-medium">
                    {upload.filename}
                  </span>
                  <span className="shrink-0 text-muted-foreground">
                    {upload.phase === 'completing'
                      ? 'Finalizing…'
                      : `${upload.percent}%`}
                  </span>
                  {onCancelUpload && (
                    <Button
                      aria-label={`Cancel upload ${upload.filename}`}
                      onClick={() => onCancelUpload(upload.localId)}
                      size="icon-xs"
                      type="button"
                      variant="ghost"
                    >
                      <CloseIcon className="size-3" />
                    </Button>
                  )}
                </div>
              ))}
              {processingAttachments.map((item) => (
                <div
                  className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-warning/30 bg-warning/10 px-2 py-1 text-xs text-foreground"
                  key={item.assetId}
                >
                  <span
                    aria-hidden="true"
                    className="size-3 shrink-0 rounded-full border-2 border-warning/40 border-t-warning motion-safe:animate-spin"
                  />
                  <span className="max-w-44 truncate font-medium">
                    {item.filename}
                  </span>
                  <span className="shrink-0 text-muted-foreground">
                    Processing…
                  </span>
                </div>
              ))}
            </div>
          )}

          {uploadErrors.length > 0 && (
            <div className="flex flex-col gap-1 px-1">
              {uploadErrors.map((item) => (
                <div
                  className="flex items-center justify-between gap-2 rounded-md border border-destructive/30 bg-destructive/5 px-2.5 py-1.5 text-xs text-destructive"
                  key={item.id}
                  role="alert"
                >
                  <span className="min-w-0 wrap-break-word">
                    {item.filename}: {item.message}
                  </span>
                  {onDismissUploadError && (
                    <Button
                      aria-label={`Dismiss upload error for ${item.filename}`}
                      onClick={() => onDismissUploadError(item.id)}
                      size="icon-xs"
                      type="button"
                      variant="ghost"
                    >
                      <CloseIcon className="size-3" />
                    </Button>
                  )}
                </div>
              ))}
            </div>
          )}

          <textarea
            aria-describedby={`${id}-hint`}
            className="max-h-40 min-h-16 w-full resize-none bg-transparent px-1.5 py-1.5 text-sm leading-relaxed text-foreground outline-none placeholder:text-muted-foreground disabled:cursor-not-allowed disabled:opacity-60"
            disabled={disabled}
            id={id}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={handleKeyDown}
            onPaste={handlePaste}
            placeholder={placeholder}
            ref={textareaRef}
            rows={2}
            value={draft}
          />
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
              {onAttachFiles && (
                <>
                  <input
                    accept={MEDIA_ACCEPT_ATTRIBUTE}
                    aria-label="Attach media files"
                    className="sr-only"
                    disabled={mediaDisabled}
                    multiple
                    onChange={handleFileChange}
                    ref={fileInputRef}
                    type="file"
                  />
                  <Button
                    aria-label="Attach media"
                    className="shrink-0"
                    disabled={mediaDisabled}
                    onClick={() => fileInputRef.current?.click()}
                    size="xs"
                    title={
                      mediaDisabled
                        ? 'Attaching media is disabled while the session is being deleted.'
                        : 'Attach image or MP4 video'
                    }
                    type="button"
                    variant="outline"
                  >
                    <PaperclipIcon className="size-3.5" />
                    Attach
                  </Button>
                </>
              )}
              {onToggleAsset && (
                <ComposerAssetPicker
                  assets={availableAssets}
                  disabled={mediaDisabled}
                  onToggleAsset={onToggleAsset}
                  selectedAssetIds={selectedAssetIds}
                  sessionId={sessionId}
                />
              )}
              <p
                className="min-w-0 truncate px-1 text-xs text-muted-foreground"
                id={`${id}-hint`}
              >
                {hint}
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              {isTurnActive && (
                <Button
                  disabled={cancelDisabled}
                  onClick={onCancel}
                  size="sm"
                  type="button"
                  variant="outline"
                >
                  <StopIcon className="size-3.5" />
                  {cancelRequested ? 'Cancelling…' : 'Cancel'}
                </Button>
              )}
              <Button disabled={!canSend} size="sm" type="submit">
                <SendIcon className="size-3.5" />
                Send
              </Button>
            </div>
          </div>
        </div>
      </div>
    </form>
  );
}
