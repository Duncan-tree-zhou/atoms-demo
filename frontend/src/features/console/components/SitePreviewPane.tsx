import { cn } from 'cn';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { SessionRouteConfig } from '@/features/console/admin-types';
import type { ConsoleApi } from '@/features/console/api';
import { ShareKitDialog } from '@/features/share/components/ShareKitDialog';
import { Button } from '@/UI/Base/button';
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/UI/Base/empty';
import {
  buildSafePreviewIframeSrc,
  resolveCanonicalPublishedUrl,
} from '../published-url';
import { timing } from '../timing';
import { isDeletionStatus, type SessionStatus } from '../types';
import {
  AlertIcon,
  CheckIcon,
  CloseIcon,
  CopyIcon,
  ExternalLinkIcon,
  GlobeIcon,
  MonitorIcon,
  RetryIcon,
  ShareIcon,
  SmartphoneIcon,
  UploadIcon,
} from './Icons';

export type PreviewViewport = 'desktop' | 'mobile';

type CopyState = 'idle' | 'copied' | 'failed';

export interface SitePreviewPaneProps {
  sessionId: string;
  sessionTitle: string;
  status: SessionStatus;
  publishedUrl: string | null;
  publishedAt: string | null;
  routeConfig?: SessionRouteConfig | null;
  customRouteName?: string | null;
  publishedCustomUrl?: string | null;
  hasUnpublishedChanges: boolean;
  publishDisabled: boolean;
  publishPending: boolean;
  canPublish: boolean;
  hasBuildableSite?: boolean;
  publishDisabledReason?: string;
  reloadNonce?: number;
  onReload?: () => void;
  onPublish: () => void;
  onClose?: () => void;
  api?: ConsoleApi;
  mode?: 'split' | 'tab';
}

export function SitePreviewPane({
  sessionId,
  sessionTitle,
  status,
  publishedUrl,
  publishedAt,
  routeConfig = null,
  customRouteName = null,
  publishedCustomUrl = null,
  hasUnpublishedChanges,
  publishDisabled,
  publishPending,
  canPublish,
  hasBuildableSite = true,
  publishDisabledReason,
  reloadNonce = 1,
  onReload,
  onPublish,
  onClose,
  api,
  mode = 'split',
}: SitePreviewPaneProps) {
  const [viewport, setViewport] = useState<PreviewViewport>('desktop');
  const [manualReloads, setManualReloads] = useState(0);
  const [copyState, setCopyState] = useState<CopyState>('idle');
  const [shareOpen, setShareOpen] = useState(false);

  const mountedRef = useRef(true);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastSessionIdRef = useRef(sessionId);

  const clearCopyTimer = useCallback(() => {
    if (copyTimerRef.current !== null) {
      clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearCopyTimer();
    };
  }, [clearCopyTimer]);

  // Reset all preview-local state cleanly whenever the active session changes,
  // even if the parent rerenders without changing the React `key`.
  useEffect(() => {
    if (lastSessionIdRef.current === sessionId) return;
    lastSessionIdRef.current = sessionId;
    clearCopyTimer();
    setViewport('desktop');
    setManualReloads(0);
    setCopyState('idle');
    setShareOpen(false);
  }, [clearCopyTimer, sessionId]);

  const inDeletion = isDeletionStatus(status);
  useEffect(() => {
    if (inDeletion && shareOpen) setShareOpen(false);
  }, [inDeletion, shareOpen]);

  const pageOrigin =
    typeof globalThis.location !== 'undefined'
      ? globalThis.location.origin
      : null;

  const resolved = useMemo(
    () =>
      resolveCanonicalPublishedUrl({
        publishedUrl,
        sessionId,
        routeConfig,
        customRouteName,
        publishedCustomUrl,
        pageOrigin,
      }),
    [
      customRouteName,
      pageOrigin,
      publishedCustomUrl,
      publishedUrl,
      routeConfig,
      sessionId,
    ],
  );

  const effectiveReloadNonce = Math.max(1, reloadNonce) + manualReloads;

  const iframeSrc = useMemo(
    () =>
      resolved
        ? buildSafePreviewIframeSrc(
            resolved.previewPath,
            effectiveReloadNonce,
            pageOrigin,
          )
        : null,
    [effectiveReloadNonce, pageOrigin, resolved],
  );

  const isPublished = resolved !== null && iframeSrc !== null;
  const isPublishing = publishPending || status === 'publishing';
  const showShareAction = isPublished && !inDeletion;
  const showUnpublishedBanner =
    hasUnpublishedChanges && isPublished && !inDeletion;
  const bannerPublishDisabled = isPublishing || publishDisabled || !canPublish;
  const emptyPublishDisabled =
    isPublishing || publishDisabled || !canPublish || !hasBuildableSite;

  const emptyDisabledReason = !hasBuildableSite
    ? 'Generate a site in Chat first before publishing.'
    : publishDisabledReason;

  const shareRefreshKey = useMemo(() => {
    const routesKey =
      routeConfig?.routes
        .map((route) => `${route.name}:${route.url}`)
        .join('|') ?? '';
    return `${publishedAt ?? ''}|${routesKey}|${customRouteName ?? ''}`;
  }, [customRouteName, publishedAt, routeConfig]);

  const scheduleCopyReset = useCallback(() => {
    clearCopyTimer();
    copyTimerRef.current = setTimeout(() => {
      copyTimerRef.current = null;
      if (mountedRef.current) setCopyState('idle');
    }, timing.copiedFeedbackMs);
  }, [clearCopyTimer]);

  const handleCopy = useCallback(async () => {
    if (!resolved) return;
    try {
      await navigator.clipboard.writeText(resolved.canonicalUrl);
      if (!mountedRef.current) return;
      setCopyState('copied');
    } catch {
      if (!mountedRef.current) return;
      setCopyState('failed');
    }
    scheduleCopyReset();
  }, [resolved, scheduleCopyReset]);

  const handleReload = useCallback(() => {
    setManualReloads((count) => count + 1);
    onReload?.();
  }, [onReload]);

  const closeShare = useCallback(() => setShareOpen(false), []);

  const iframeTitle = `Live preview of ${sessionTitle.trim() || 'published site'}`;
  const showViewportSwitcher = mode === 'split';
  const activeViewport: PreviewViewport =
    mode === 'split' ? viewport : 'desktop';

  return (
    <div
      className="flex min-h-0 min-w-0 flex-1 flex-col bg-background"
      data-preview-mode={mode}
      data-site-preview-pane="true"
    >
      <div className="flex min-w-0 flex-col gap-2 border-b border-border bg-muted/20 px-3 py-2.5">
        <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1.5 text-xs font-semibold tracking-tight text-foreground">
              <span
                aria-hidden="true"
                className={cn(
                  'size-2 shrink-0 rounded-full',
                  isPublished ? 'bg-success' : 'bg-muted-foreground/40',
                )}
              />
              Live preview
            </span>
            {showViewportSwitcher && (
              <fieldset
                aria-label="Preview viewport"
                className="m-0 inline-flex items-center rounded-lg border border-border bg-background p-0.5"
              >
                <button
                  aria-label="Desktop viewport"
                  aria-pressed={viewport === 'desktop'}
                  className={cn(
                    'inline-flex h-6 items-center gap-1 rounded-md px-2 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/50',
                    viewport === 'desktop'
                      ? 'bg-primary text-primary-foreground shadow-xs'
                      : 'text-muted-foreground hover:text-foreground',
                  )}
                  onClick={() => setViewport('desktop')}
                  type="button"
                >
                  <MonitorIcon className="size-3.5" />
                  <span>Desktop</span>
                </button>
                <button
                  aria-label="Mobile 390px viewport"
                  aria-pressed={viewport === 'mobile'}
                  className={cn(
                    'inline-flex h-6 items-center gap-1 rounded-md px-2 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/50',
                    viewport === 'mobile'
                      ? 'bg-primary text-primary-foreground shadow-xs'
                      : 'text-muted-foreground hover:text-foreground',
                  )}
                  onClick={() => setViewport('mobile')}
                  type="button"
                >
                  <SmartphoneIcon className="size-3.5" />
                  <span>390px</span>
                </button>
              </fieldset>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-1">
            {isPublished && resolved && (
              <>
                <Button
                  aria-label="Reload preview"
                  onClick={handleReload}
                  size="icon-sm"
                  title="Reload preview"
                  type="button"
                  variant="ghost"
                >
                  <RetryIcon className="size-3.5" />
                </Button>
                <Button
                  aria-label={
                    copyState === 'copied'
                      ? 'Copied preview URL'
                      : 'Copy preview URL'
                  }
                  onClick={() => {
                    void handleCopy();
                  }}
                  size="icon-sm"
                  title={
                    copyState === 'copied'
                      ? 'Copied'
                      : copyState === 'failed'
                        ? 'Copy failed'
                        : 'Copy URL'
                  }
                  type="button"
                  variant="ghost"
                >
                  {copyState === 'copied' ? (
                    <CheckIcon className="size-3.5 text-success" />
                  ) : (
                    <CopyIcon className="size-3.5" />
                  )}
                </Button>
                <a
                  aria-label="Open published site in new tab"
                  className="inline-flex size-8 items-center justify-center rounded-lg text-foreground transition-colors outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50"
                  href={resolved.canonicalUrl}
                  rel="noopener noreferrer"
                  target="_blank"
                  title="Open in new tab"
                >
                  <ExternalLinkIcon className="size-3.5" />
                </a>
                {showShareAction && (
                  <Button
                    aria-haspopup="dialog"
                    aria-label="Share & QR"
                    data-share-kit-trigger="true"
                    onClick={() => setShareOpen(true)}
                    size="icon-sm"
                    title="Share & QR"
                    type="button"
                    variant="ghost"
                  >
                    <ShareIcon className="size-3.5" />
                  </Button>
                )}
              </>
            )}
            {onClose && (
              <Button
                aria-label="Close preview"
                onClick={onClose}
                size="icon-sm"
                title="Close preview"
                type="button"
                variant="ghost"
              >
                <CloseIcon className="size-3.5" />
              </Button>
            )}
          </div>
        </div>

        {isPublished && resolved && (
          <div className="flex min-w-0 items-center gap-2 rounded-lg border border-border bg-background px-2.5 py-1.5">
            <GlobeIcon className="size-3.5 shrink-0 text-muted-foreground" />
            <input
              aria-label="Published site URL"
              aria-readonly="true"
              className="min-w-0 flex-1 truncate bg-transparent font-mono text-xs text-foreground outline-none"
              data-preview-url-bar="true"
              onFocus={(event) => event.currentTarget.select()}
              readOnly
              title={resolved.canonicalUrl}
              type="text"
              value={resolved.canonicalUrl}
            />
            {resolved.isCustomRoute && (
              <span className="shrink-0 rounded-full bg-primary/10 px-1.5 py-0.5 text-[10px] font-medium text-foreground">
                Short URL
              </span>
            )}
          </div>
        )}

        <p
          aria-live="polite"
          className={cn(
            'text-xs',
            copyState === 'idle'
              ? 'sr-only'
              : copyState === 'copied'
                ? 'text-success'
                : 'text-destructive',
          )}
          role="status"
        >
          {copyState === 'copied'
            ? 'Preview URL copied to clipboard.'
            : copyState === 'failed'
              ? "Couldn't copy the preview URL. Copy it from the address bar."
              : ''}
        </p>
      </div>

      {showUnpublishedBanner && (
        <div
          aria-live="polite"
          className="flex min-w-0 flex-wrap items-center justify-between gap-2 border-b border-warning/40 bg-warning/15 px-3 py-2 text-xs text-foreground"
          data-unpublished-changes-banner="true"
          role="status"
        >
          <div className="flex min-w-0 flex-1 items-center gap-2 font-medium">
            <AlertIcon className="size-4 shrink-0 text-warning" />
            <span className="min-w-0 wrap-break-word">
              Unpublished changes — click Publish to update preview
            </span>
          </div>
          <Button
            aria-busy={isPublishing}
            className="shrink-0"
            disabled={bannerPublishDisabled}
            onClick={onPublish}
            size="xs"
            title={publishDisabledReason}
            type="button"
          >
            {isPublishing ? (
              <span
                aria-hidden="true"
                className="size-3 animate-spin rounded-full border-2 border-current border-t-transparent"
                data-publish-spinner="true"
              />
            ) : (
              <UploadIcon className="size-3" />
            )}
            {isPublishing ? 'Publishing…' : 'Publish'}
          </Button>
        </div>
      )}

      {isPublished && iframeSrc ? (
        activeViewport === 'mobile' ? (
          <div
            className="relative flex min-h-0 min-w-0 flex-1 items-stretch justify-center overflow-auto bg-muted/40 p-4"
            data-preview-stage="mobile"
          >
            <div
              className="flex min-h-0 w-[390px] max-w-full shrink-0 flex-col overflow-hidden rounded-2xl border border-border bg-background shadow-md"
              data-preview-mobile-frame="true"
            >
              <div
                aria-hidden="true"
                className="flex shrink-0 items-center justify-center border-b border-border/70 bg-muted/30 py-1.5"
              >
                <span className="h-1 w-10 rounded-full bg-border" />
              </div>
              <iframe
                className="min-h-0 w-full flex-1 border-0 bg-background"
                data-preview-iframe="true"
                data-preview-viewport="mobile"
                src={iframeSrc}
                title={iframeTitle}
              />
            </div>
          </div>
        ) : (
          <div
            className="relative flex min-h-0 min-w-0 flex-1 flex-col bg-background"
            data-preview-stage="desktop"
          >
            <iframe
              className="h-full min-h-0 w-full min-w-0 flex-1 border-0 bg-background"
              data-preview-iframe="true"
              data-preview-viewport="desktop"
              src={iframeSrc}
              title={iframeTitle}
            />
          </div>
        )
      ) : (
        <div
          className="flex min-h-0 min-w-0 flex-1 items-center justify-center overflow-y-auto p-6"
          data-preview-empty="true"
        >
          <div className="w-full max-w-sm rounded-xl border border-border bg-card p-6 shadow-xs">
            <Empty className="gap-4 border-0 p-0">
              <EmptyHeader className="gap-2">
                <EmptyMedia className="mb-0" variant="icon">
                  <GlobeIcon className="size-5" />
                </EmptyMedia>
                <EmptyTitle>
                  This site hasn&apos;t been published yet
                </EmptyTitle>
                <EmptyDescription>
                  Publish your site to inspect it live here and test desktop and
                  mobile layouts without leaving the console.
                </EmptyDescription>
              </EmptyHeader>
              <div className="flex flex-col items-center gap-2">
                <Button
                  aria-busy={isPublishing}
                  disabled={emptyPublishDisabled}
                  onClick={onPublish}
                  size="sm"
                  title={emptyDisabledReason}
                  type="button"
                >
                  {isPublishing ? (
                    <span
                      aria-hidden="true"
                      className="size-3.5 animate-spin rounded-full border-2 border-current border-t-transparent"
                      data-publish-spinner="true"
                    />
                  ) : (
                    <UploadIcon className="size-3.5" />
                  )}
                  {isPublishing ? 'Publishing…' : 'Publish & preview'}
                </Button>
                {emptyPublishDisabled &&
                  emptyDisabledReason &&
                  !isPublishing && (
                    <p className="text-center text-xs text-muted-foreground">
                      {emptyDisabledReason}
                    </p>
                  )}
              </div>
            </Empty>
          </div>
        </div>
      )}

      {shareOpen && showShareAction && (
        <ShareKitDialog
          api={api}
          onClose={closeShare}
          refreshKey={shareRefreshKey}
          sessionId={sessionId}
          sessionStatus={status}
          sessionTitle={sessionTitle}
        />
      )}
    </div>
  );
}
