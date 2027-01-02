import { cn } from 'cn';
import {
  formatDurationMs,
  getAssetThumbnailUrl,
  type ParsedAssetChatReference,
  parseAssetChatMessage,
} from '../media-assets';
import type { MediaAsset, Message } from '../types';
import { ImageIcon, PlayIcon, VideoIcon } from './Icons';
import { MarkdownContent } from './MarkdownContent';

export interface ChatMessageProps {
  message: Message;
  assetsById?: ReadonlyMap<string, MediaAsset>;
  assetsLoaded?: boolean;
  onPreviewAsset?: (asset: MediaAsset) => void;
}

function MessageAssetCard({
  reference,
  liveAsset,
  assetsKnown,
  onPreviewAsset,
}: {
  reference: ParsedAssetChatReference;
  liveAsset: MediaAsset | undefined;
  assetsKnown: boolean;
  onPreviewAsset?: (asset: MediaAsset) => void;
}) {
  const isLive = liveAsset !== undefined && liveAsset.status === 'ready';
  const mediaKind = liveAsset?.kind ?? reference.kind;
  const isVideo = mediaKind === 'video';
  const label =
    (liveAsset
      ? liveAsset.display_name.trim() || liveAsset.original_filename
      : reference.filename) || (isVideo ? 'Uploaded video' : 'Uploaded image');
  const thumbUrl = isLive ? getAssetThumbnailUrl(liveAsset) : null;
  const duration = isLive ? formatDurationMs(liveAsset.duration_ms) : null;
  const isMissing = assetsKnown && !isLive;

  const cardBody = (
    <>
      <span
        className={cn(
          'relative flex size-11 shrink-0 items-center justify-center overflow-hidden rounded-lg',
          isMissing
            ? 'bg-primary-foreground/10 text-primary-foreground/70'
            : 'bg-primary-foreground/15 text-primary-foreground',
        )}
      >
        {thumbUrl ? (
          <img
            alt={liveAsset?.alt_text ?? label}
            className="size-full object-cover"
            loading="lazy"
            src={thumbUrl}
          />
        ) : isVideo ? (
          <VideoIcon className="size-4" />
        ) : (
          <ImageIcon className="size-4" />
        )}
        {isVideo && !isMissing && (
          <span
            aria-hidden="true"
            className="absolute right-0.5 bottom-0.5 inline-flex size-4 items-center justify-center rounded-full bg-foreground/80 text-background shadow-2xs"
          >
            <PlayIcon className="size-2.5" />
          </span>
        )}
      </span>
      <span className="flex min-w-0 flex-1 flex-col items-start gap-0.5">
        <span
          className="block max-w-44 truncate text-xs leading-tight font-semibold"
          title={label}
        >
          {label}
        </span>
        <span className="inline-flex items-center gap-1 text-[11px] leading-none text-primary-foreground/80">
          {isVideo ? (
            <VideoIcon className="size-3 shrink-0" />
          ) : (
            <ImageIcon className="size-3 shrink-0" />
          )}
          <span>
            {isVideo ? 'Video' : 'Image'}
            {duration ? ` · ${duration}` : ''}
            {isMissing ? ' · Removed' : ''}
          </span>
        </span>
      </span>
    </>
  );

  if (isLive && onPreviewAsset) {
    return (
      <button
        aria-label={`Preview ${label}`}
        className="group inline-flex max-w-full cursor-pointer items-center gap-2.5 rounded-xl border border-primary-foreground/25 bg-primary-foreground/10 p-1.5 pr-3 text-left text-primary-foreground transition-colors outline-none hover:bg-primary-foreground/20 focus-visible:ring-2 focus-visible:ring-primary-foreground/70"
        data-message-asset-card={reference.assetId}
        onClick={() => onPreviewAsset(liveAsset)}
        type="button"
      >
        {cardBody}
      </button>
    );
  }

  return (
    <div
      className={cn(
        'inline-flex max-w-full items-center gap-2.5 rounded-xl border p-1.5 pr-3 text-left text-primary-foreground',
        isMissing
          ? 'border-dashed border-primary-foreground/25 bg-primary-foreground/5 opacity-85'
          : 'border-primary-foreground/20 bg-primary-foreground/10',
      )}
      data-asset-missing={isMissing ? 'true' : undefined}
      data-message-asset-card={reference.assetId}
    >
      {cardBody}
    </div>
  );
}

export function ChatMessage({
  message,
  assetsById,
  assetsLoaded = true,
  onPreviewAsset,
}: ChatMessageProps) {
  const isUser = message.role === 'user';
  const parsedUserContent = isUser
    ? parseAssetChatMessage(message.content)
    : null;
  const assetsKnown = assetsById !== undefined && assetsLoaded;

  return (
    <article
      aria-label={isUser ? 'Your message' : 'Aether message'}
      className={cn('flex w-full', isUser ? 'justify-end' : 'justify-start')}
    >
      <div
        className={cn(
          'flex max-w-[85%] min-w-0 flex-col gap-1.5 rounded-2xl px-4 py-2.5 text-sm shadow-xs ring-1 sm:max-w-[75%]',
          isUser
            ? 'rounded-br-sm bg-primary text-primary-foreground ring-primary/20'
            : 'rounded-bl-sm bg-card text-card-foreground ring-foreground/10',
        )}
      >
        <span
          className={cn(
            'text-xs font-medium',
            isUser ? 'text-primary-foreground/75' : 'text-muted-foreground',
          )}
        >
          {isUser ? 'You' : 'Aether'}
        </span>
        {isUser && parsedUserContent ? (
          parsedUserContent.references.length > 0 ? (
            <div className="flex min-w-0 flex-col gap-2">
              <ul
                aria-label="Attached media"
                className="flex flex-wrap gap-2"
                data-message-assets="true"
              >
                {parsedUserContent.references.map((reference) => (
                  <li className="max-w-full" key={reference.assetId}>
                    <MessageAssetCard
                      assetsKnown={assetsKnown}
                      liveAsset={assetsById?.get(reference.assetId)}
                      onPreviewAsset={onPreviewAsset}
                      reference={reference}
                    />
                  </li>
                ))}
              </ul>
              {parsedUserContent.text !== '' && (
                <p className="leading-relaxed wrap-break-word whitespace-pre-wrap">
                  {parsedUserContent.text}
                </p>
              )}
            </div>
          ) : (
            <p className="leading-relaxed wrap-break-word whitespace-pre-wrap">
              {message.content}
            </p>
          )
        ) : (
          <MarkdownContent content={message.content} />
        )}
      </div>
    </article>
  );
}

export function StreamingMessage({ text }: { text: string }) {
  return (
    <article
      aria-label="Aether is responding"
      className="flex w-full justify-start"
    >
      <div className="flex max-w-[85%] min-w-0 flex-col gap-1 rounded-2xl rounded-bl-sm bg-card px-4 py-2.5 text-sm text-card-foreground shadow-xs ring-1 ring-foreground/10 sm:max-w-[75%]">
        <span className="text-xs font-medium text-muted-foreground">
          Aether
        </span>
        <MarkdownContent
          content={text}
          trailing={
            <span
              aria-hidden="true"
              className="ml-0.5 inline-block h-4 w-1.5 translate-y-0.5 rounded-xs bg-primary motion-safe:animate-pulse"
            />
          }
        />
      </div>
    </article>
  );
}
