import { cn } from 'cn';
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { safeHttpUrl } from '@/features/admin/admin-utils';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import {
  CopyIcon,
  DownloadIcon,
  ImageIcon,
  RetryIcon,
} from '@/features/console/components/Icons';
import {
  describeConsoleError,
  isAbortError,
  isUnauthorizedError,
} from '@/features/console/errors';
import { timing } from '@/features/console/timing';
import type { SessionStatus } from '@/features/console/types';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import { Label } from '@/UI/Base/label';
import { Skeleton } from '@/UI/Base/skeleton';
import {
  buildShareText,
  SHARE_DOWNLOAD_URL_REVOKE_DELAY_MS,
  SHARE_QR_SIZE,
  type ShareQrFormat,
  shareQrAltText,
  shareQrFilename,
  shareRouteOptionLabel,
} from '../share';
import { useShareKit } from '../useShareKit';
import { useShareQrPreview } from '../useShareQr';

export interface ShareKitContentProps {
  sessionId: string;
  sessionTitle?: string | null;
  sessionStatus?: SessionStatus | null;
  api?: ConsoleApi;
  refreshKey?: string | number;
}

type CopyKind = 'link' | 'text';
type CopyFeedback = {
  kind: CopyKind;
  status: 'copied' | 'failed';
} | null;

const sectionClassName =
  'flex min-w-0 flex-col gap-2.5 rounded-xl border border-border bg-card p-3.5 sm:p-4';
const subsectionHeadingClassName = 'text-base font-semibold tracking-tight';
const selectClassName =
  'h-9 w-full min-w-0 rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground shadow-xs transition-shadow outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60';

function formatPublishedAt(value: string | null): string | null {
  if (!value) return null;
  const timestamp = Date.parse(value);
  if (Number.isNaN(timestamp)) return null;
  return `Published ${new Date(timestamp).toLocaleString(undefined, {
    dateStyle: 'medium',
    timeStyle: 'short',
  })}`;
}

function copyFeedbackMessage(feedback: CopyFeedback): string {
  if (feedback === null) return '';
  if (feedback.status === 'copied') {
    return feedback.kind === 'link'
      ? 'Link copied to clipboard.'
      : 'Share text copied to clipboard.';
  }
  return feedback.kind === 'link'
    ? "Couldn't copy the link automatically. Select the link and copy it manually."
    : "Couldn't copy the share text automatically. Copy the title and link manually.";
}

function ShareKitLoading() {
  return (
    <div
      aria-busy="true"
      aria-live="polite"
      className="flex flex-col gap-3"
      role="status"
    >
      <span className="inline-flex items-center gap-2 text-sm text-muted-foreground">
        <span
          aria-hidden="true"
          className="size-4 shrink-0 rounded-full border-2 border-primary/30 border-t-primary motion-safe:animate-spin"
        />
        Loading share kit…
      </span>
      <Skeleton className="h-9 w-full" />
      <Skeleton className="h-24 w-full" />
      <Skeleton className="h-40 w-full" />
    </div>
  );
}

function ShareKitError({
  message,
  onRetry,
}: {
  message: string | null;
  onRetry: () => void;
}) {
  return (
    <div className="flex flex-col items-start gap-3">
      <Alert variant="destructive">
        <AlertTitle>Could not load share kit</AlertTitle>
        <AlertDescription>{message ?? 'Please try again.'}</AlertDescription>
      </Alert>
      <Button
        aria-label="Retry loading share kit"
        onClick={onRetry}
        size="sm"
        type="button"
        variant="outline"
      >
        <RetryIcon className="size-3.5" />
        Retry
      </Button>
    </div>
  );
}

export function ShareKitContent({
  sessionId,
  sessionTitle = null,
  sessionStatus = null,
  api = consoleApi,
  refreshKey,
}: ShareKitContentProps) {
  const kitHeadingId = useId();
  const linkHeadingId = useId();
  const selectId = useId();
  const qrHeadingId = useId();
  const cardHeadingId = useId();
  const seoHeadingId = useId();
  const publishFirstHeadingId = useId();
  const noUrlHeadingId = useId();

  const kit = useShareKit({
    sessionId,
    sessionTitle,
    sessionStatus,
    api,
    refreshKey,
  });
  const share = kit.share;
  const selectedRoute = kit.selectedRoute;
  const published = kit.state === 'ready' && share?.published === true;

  const qr = useShareQrPreview({
    sessionId,
    route: published ? selectedRoute : null,
    enabled: published,
    api,
  });

  const [copyFeedback, setCopyFeedback] = useState<CopyFeedback>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const copyGenerationRef = useRef(0);
  const [downloading, setDownloading] = useState<ShareQrFormat | null>(null);
  const [downloadError, setDownloadError] = useState<{
    format: ShareQrFormat;
    message: string;
  } | null>(null);
  const [failedShareImageUrl, setFailedShareImageUrl] = useState<string | null>(
    null,
  );
  const [failedFaviconUrl, setFailedFaviconUrl] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const downloadingRef = useRef<ShareQrFormat | null>(null);
  const downloadGenerationRef = useRef(0);
  const downloadAbortRef = useRef<AbortController | null>(null);
  const pendingDownloadUrlsRef = useRef<
    Map<ReturnType<typeof setTimeout>, string>
  >(new Map());

  const revokePendingDownloadUrls = useCallback(() => {
    for (const [timer, url] of pendingDownloadUrlsRef.current) {
      clearTimeout(timer);
      try {
        URL.revokeObjectURL(url);
      } catch {
        // Ignore environments without object URL support.
      }
    }
    pendingDownloadUrlsRef.current.clear();
  }, []);

  // Clear copy/download transient state and release timers/resources when the
  // selected route or session changes or the panel unmounts.
  const selectedUrl = selectedRoute?.url ?? null;
  const currentSelectionRef = useRef<{
    selectedUrl: string | null;
    sessionId: string;
  }>({ selectedUrl, sessionId });
  const lastSelectionRef = useRef<{
    selectedUrl: string | null;
    sessionId: string;
  }>({ selectedUrl, sessionId });
  useEffect(() => {
    currentSelectionRef.current = { selectedUrl, sessionId };
    if (
      lastSelectionRef.current.selectedUrl === selectedUrl &&
      lastSelectionRef.current.sessionId === sessionId
    ) {
      return;
    }
    lastSelectionRef.current = { selectedUrl, sessionId };
    copyGenerationRef.current += 1;
    if (copyTimerRef.current !== null) {
      clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
    setCopyFeedback(null);
    downloadGenerationRef.current += 1;
    downloadAbortRef.current?.abort();
    downloadAbortRef.current = null;
    downloadingRef.current = null;
    setDownloading(null);
    setDownloadError(null);
  }, [selectedUrl, sessionId]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      copyGenerationRef.current += 1;
      if (copyTimerRef.current !== null) {
        clearTimeout(copyTimerRef.current);
        copyTimerRef.current = null;
      }
      downloadGenerationRef.current += 1;
      downloadAbortRef.current?.abort();
      downloadAbortRef.current = null;
      downloadingRef.current = null;
      revokePendingDownloadUrls();
    };
  }, [revokePendingDownloadUrls]);

  const refreshShareKit = kit.refresh;
  const handleRefresh = useCallback(() => {
    setFailedShareImageUrl(null);
    setFailedFaviconUrl(null);
    refreshShareKit();
  }, [refreshShareKit]);

  const handleCopy = useCallback(
    async (kind: CopyKind) => {
      if (!share?.published || !selectedRoute) return;
      const targetSessionId = sessionId;
      const targetUrl = selectedRoute.url;
      const value =
        kind === 'link' ? targetUrl : buildShareText(share.title, targetUrl);
      const copyGeneration = copyGenerationRef.current + 1;
      copyGenerationRef.current = copyGeneration;
      if (copyTimerRef.current !== null) {
        clearTimeout(copyTimerRef.current);
        copyTimerRef.current = null;
      }
      setCopyFeedback(null);
      let status: 'copied' | 'failed';
      try {
        if (
          typeof navigator === 'undefined' ||
          !navigator.clipboard ||
          typeof navigator.clipboard.writeText !== 'function'
        ) {
          throw new Error('Clipboard unavailable');
        }
        await navigator.clipboard.writeText(value);
        status = 'copied';
      } catch {
        status = 'failed';
      }
      if (
        !mountedRef.current ||
        copyGeneration !== copyGenerationRef.current ||
        currentSelectionRef.current.sessionId !== targetSessionId ||
        currentSelectionRef.current.selectedUrl !== targetUrl
      ) {
        return;
      }
      setCopyFeedback({ kind, status });
      copyTimerRef.current = setTimeout(() => {
        copyTimerRef.current = null;
        if (
          mountedRef.current &&
          copyGeneration === copyGenerationRef.current
        ) {
          setCopyFeedback(null);
        }
      }, timing.copiedFeedbackMs);
    },
    [selectedRoute, sessionId, share],
  );

  const startDownload = useCallback(
    async (format: ShareQrFormat) => {
      if (!share?.published || !selectedRoute) return;
      if (downloadingRef.current !== null) return;
      const routeName = selectedRoute.name;
      const generation = downloadGenerationRef.current + 1;
      downloadGenerationRef.current = generation;
      downloadAbortRef.current?.abort();
      const controller = new AbortController();
      downloadAbortRef.current = controller;
      downloadingRef.current = format;
      setDownloading(format);
      setDownloadError(null);
      try {
        const blob = await api.getSessionShareQr(sessionId, {
          route: routeName,
          format,
          size: SHARE_QR_SIZE,
          signal: controller.signal,
        });
        if (
          !mountedRef.current ||
          generation !== downloadGenerationRef.current ||
          controller.signal.aborted
        ) {
          return;
        }
        if (downloadAbortRef.current === controller) {
          downloadAbortRef.current = null;
        }
        const filename = shareQrFilename(routeName, sessionId, format);
        const objectUrl = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = objectUrl;
        anchor.download = filename;
        anchor.rel = 'noopener';
        anchor.style.display = 'none';
        let clickSucceeded = false;
        document.body.appendChild(anchor);
        try {
          anchor.click();
          clickSucceeded = true;
        } finally {
          anchor.remove();
          if (!clickSucceeded) {
            try {
              URL.revokeObjectURL(objectUrl);
            } catch {
              // Ignore environments without object URL support.
            }
          }
        }
        if (clickSucceeded) {
          const timer = setTimeout(() => {
            pendingDownloadUrlsRef.current.delete(timer);
            try {
              URL.revokeObjectURL(objectUrl);
            } catch {
              // Ignore environments without object URL support.
            }
          }, SHARE_DOWNLOAD_URL_REVOKE_DELAY_MS);
          pendingDownloadUrlsRef.current.set(timer, objectUrl);
        }
        downloadingRef.current = null;
        setDownloading(null);
      } catch (caught) {
        if (
          !mountedRef.current ||
          generation !== downloadGenerationRef.current ||
          controller.signal.aborted
        ) {
          return;
        }
        if (downloadAbortRef.current === controller) {
          downloadAbortRef.current = null;
        }
        downloadingRef.current = null;
        setDownloading(null);
        if (isAbortError(caught) || isUnauthorizedError(caught)) return;
        setDownloadError({ format, message: describeConsoleError(caught) });
      }
    },
    [api, selectedRoute, sessionId, share],
  );

  if (kit.state === 'loading') return <ShareKitLoading />;

  if (kit.state === 'error') {
    return <ShareKitError message={kit.errorMessage} onRetry={kit.refresh} />;
  }

  if (kit.state === 'unavailable' || !share) {
    return (
      <section aria-labelledby={kitHeadingId} className={sectionClassName}>
        <h3 className={subsectionHeadingClassName} id={kitHeadingId}>
          Share kit unavailable
        </h3>
        <p className="text-sm leading-relaxed wrap-break-word text-muted-foreground">
          {kit.unavailableMessage ?? 'The share kit is not available.'}
        </p>
      </section>
    );
  }

  const publishedAtLabel = formatPublishedAt(share.published_at);
  const shareImageUrl = safeHttpUrl(share.image_url);
  const shareImageSrc =
    shareImageUrl !== null && failedShareImageUrl !== shareImageUrl
      ? shareImageUrl
      : null;
  const faviconUrl = safeHttpUrl(share.favicon_url);
  const faviconSrc =
    faviconUrl !== null && failedFaviconUrl !== faviconUrl ? faviconUrl : null;
  const shareImageFailed =
    shareImageUrl !== null && failedShareImageUrl === shareImageUrl;

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 text-xs wrap-break-word text-muted-foreground">
          {publishedAtLabel ??
            (share.published ? 'Published site' : 'Not published yet')}
        </p>
        <Button
          aria-busy={kit.refreshing}
          aria-label="Refresh share kit"
          disabled={kit.refreshing}
          onClick={handleRefresh}
          size="sm"
          type="button"
          variant="outline"
        >
          <RetryIcon
            className={cn(
              'size-3.5',
              kit.refreshing && 'motion-safe:animate-spin',
            )}
          />
          {kit.refreshing ? 'Refreshing…' : 'Refresh'}
        </Button>
      </div>

      {!share.published ? (
        <section
          aria-labelledby={publishFirstHeadingId}
          className={sectionClassName}
        >
          <h3 className={subsectionHeadingClassName} id={publishFirstHeadingId}>
            Publish your site first
          </h3>
          <p className="text-sm leading-relaxed text-muted-foreground">
            Publish your site to unlock share links, QR codes, and link previews
            for its default route and custom aliases.
          </p>
        </section>
      ) : selectedRoute === null ? (
        <section aria-labelledby={noUrlHeadingId} className={sectionClassName}>
          <h3 className={subsectionHeadingClassName} id={noUrlHeadingId}>
            No shareable links yet
          </h3>
          <p className="text-sm leading-relaxed text-muted-foreground">
            This published site has no shareable URLs yet. Refresh to try again.
          </p>
        </section>
      ) : (
        <div className="grid min-w-0 gap-3 md:grid-cols-2 md:items-start">
          <div className="flex min-w-0 flex-col gap-3">
            <section
              aria-labelledby={linkHeadingId}
              className={sectionClassName}
            >
              <div className="flex min-w-0 flex-col gap-1">
                <h3 className={subsectionHeadingClassName} id={linkHeadingId}>
                  Share link
                </h3>
                <p className="text-sm leading-relaxed text-muted-foreground">
                  Choose a share route, then copy the link or share text.
                </p>
              </div>
              <div className="flex min-w-0 flex-col gap-1.5">
                <Label htmlFor={selectId}>Share link route</Label>
                <select
                  className={selectClassName}
                  id={selectId}
                  onChange={(event) => kit.selectRoute(event.target.value)}
                  title={
                    selectedRoute.is_default
                      ? `${selectedRoute.name} (default route)`
                      : `${selectedRoute.name} (custom alias)`
                  }
                  value={selectedRoute.name}
                >
                  {share.urls.map((route) => (
                    <option
                      key={route.name}
                      title={
                        route.is_default
                          ? `${route.name} (default route)`
                          : `${route.name} (custom alias)`
                      }
                      value={route.name}
                    >
                      {shareRouteOptionLabel(route)}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex min-w-0 flex-col gap-1">
                <span className="text-xs font-medium text-muted-foreground">
                  Selected URL
                </span>
                <p className="min-w-0 text-sm break-all text-foreground">
                  {selectedRoute.url}
                </p>
              </div>
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                <Button
                  onClick={() => {
                    void handleCopy('link');
                  }}
                  size="sm"
                  type="button"
                  variant="outline"
                >
                  <CopyIcon className="size-3.5" />
                  Copy link
                </Button>
                <Button
                  onClick={() => {
                    void handleCopy('text');
                  }}
                  size="sm"
                  type="button"
                  variant="outline"
                >
                  <CopyIcon className="size-3.5" />
                  Copy share text
                </Button>
              </div>
              <p
                aria-live="polite"
                className="min-h-4 text-xs wrap-break-word text-muted-foreground"
                role="status"
              >
                {copyFeedbackMessage(copyFeedback)}
              </p>
            </section>

            <section aria-labelledby={qrHeadingId} className={sectionClassName}>
              <div className="flex min-w-0 flex-col gap-1">
                <h3 className={subsectionHeadingClassName} id={qrHeadingId}>
                  QR code
                </h3>
                <p className="text-sm leading-relaxed text-muted-foreground">
                  Scanning the code opens the selected share link.
                </p>
              </div>
              <div className="flex min-w-0 flex-col gap-3 sm:flex-row sm:items-start">
                <div className="flex min-w-0 flex-col items-start gap-2">
                  {qr.state === 'loading' && (
                    <div
                      aria-live="polite"
                      className="flex h-40 w-40 max-w-full items-center justify-center rounded-lg border border-border bg-muted/40 p-3 text-center text-xs text-muted-foreground"
                      role="status"
                    >
                      <span
                        aria-hidden="true"
                        className="mr-1.5 size-4 shrink-0 rounded-full border-2 border-primary/30 border-t-primary motion-safe:animate-spin"
                      />
                      Generating QR code…
                    </div>
                  )}
                  {qr.state === 'ready' &&
                    qr.objectUrl !== null &&
                    selectedRoute !== null && (
                      <img
                        alt={shareQrAltText(selectedRoute)}
                        className="h-40 w-40 max-w-full rounded-lg border border-border bg-background object-contain"
                        src={qr.objectUrl}
                      />
                    )}
                  {qr.state === 'error' && (
                    <div className="flex w-full min-w-0 flex-col items-start gap-2">
                      <Alert variant="destructive">
                        <AlertTitle>Could not load QR code</AlertTitle>
                        <AlertDescription>
                          {qr.errorMessage ?? 'Please try again.'}
                        </AlertDescription>
                      </Alert>
                      <Button
                        onClick={qr.retry}
                        size="sm"
                        type="button"
                        variant="outline"
                      >
                        <RetryIcon className="size-3.5" />
                        Retry QR code
                      </Button>
                    </div>
                  )}
                </div>
                <div className="flex min-w-0 flex-1 flex-col gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      aria-busy={downloading === 'png'}
                      disabled={downloading !== null}
                      onClick={() => {
                        void startDownload('png');
                      }}
                      size="sm"
                      type="button"
                      variant="outline"
                    >
                      {downloading === 'png' ? (
                        <span
                          aria-hidden="true"
                          className="size-3.5 shrink-0 rounded-full border-2 border-primary/30 border-t-primary motion-safe:animate-spin"
                        />
                      ) : (
                        <DownloadIcon className="size-3.5" />
                      )}
                      {downloading === 'png'
                        ? 'Downloading PNG…'
                        : 'Download PNG'}
                    </Button>
                    <Button
                      aria-busy={downloading === 'svg'}
                      disabled={downloading !== null}
                      onClick={() => {
                        void startDownload('svg');
                      }}
                      size="sm"
                      type="button"
                      variant="outline"
                    >
                      {downloading === 'svg' ? (
                        <span
                          aria-hidden="true"
                          className="size-3.5 shrink-0 rounded-full border-2 border-primary/30 border-t-primary motion-safe:animate-spin"
                        />
                      ) : (
                        <DownloadIcon className="size-3.5" />
                      )}
                      {downloading === 'svg'
                        ? 'Downloading SVG…'
                        : 'Download SVG'}
                    </Button>
                  </div>
                  {downloadError !== null && (
                    <div className="flex min-w-0 flex-col items-start gap-2">
                      <Alert variant="destructive">
                        <AlertTitle>Could not download QR code</AlertTitle>
                        <AlertDescription>
                          {downloadError.message}
                        </AlertDescription>
                      </Alert>
                      <Button
                        onClick={() => {
                          void startDownload(downloadError.format);
                        }}
                        size="sm"
                        type="button"
                        variant="outline"
                      >
                        <RetryIcon className="size-3.5" />
                        {`Retry ${
                          downloadError.format === 'png' ? 'PNG' : 'SVG'
                        } download`}
                      </Button>
                    </div>
                  )}
                  <p className="text-xs leading-relaxed text-muted-foreground">
                    Downloads are saved as qr-&lt;route&gt;.png or
                    qr-&lt;route&gt;.svg.
                  </p>
                </div>
              </div>
            </section>
          </div>

          <div className="flex min-w-0 flex-col gap-3">
            <section
              aria-labelledby={cardHeadingId}
              className={sectionClassName}
            >
              <div className="flex min-w-0 flex-col gap-1">
                <h3 className={subsectionHeadingClassName} id={cardHeadingId}>
                  Share card preview
                </h3>
                <p className="text-sm leading-relaxed text-muted-foreground">
                  How this link previews in social and chat apps.
                </p>
              </div>
              <article
                aria-label="Share card preview"
                className="flex w-full max-w-md min-w-0 flex-col overflow-hidden rounded-xl border border-border bg-background"
              >
                <div className="flex aspect-[1200/630] w-full items-center justify-center overflow-hidden border-b border-border bg-muted">
                  {shareImageSrc !== null ? (
                    <img
                      alt={`Share preview for ${share.title}`}
                      className="h-full w-full object-cover"
                      onError={() => setFailedShareImageUrl(shareImageUrl)}
                      src={shareImageSrc}
                    />
                  ) : (
                    <div className="flex flex-col items-center gap-1.5 px-4 py-6 text-center text-muted-foreground">
                      <ImageIcon className="size-6" />
                      <span className="text-xs">
                        {shareImageFailed
                          ? 'Share image unavailable'
                          : 'No share image'}
                      </span>
                    </div>
                  )}
                </div>
                <div className="flex min-w-0 flex-col gap-1 p-3">
                  <p className="line-clamp-2 min-w-0 text-sm leading-snug font-semibold wrap-break-word text-foreground">
                    {share.title}
                  </p>
                  {share.description !== null ? (
                    <p className="line-clamp-3 min-w-0 text-xs leading-relaxed wrap-break-word text-muted-foreground">
                      {share.description}
                    </p>
                  ) : (
                    <p className="min-w-0 text-xs text-muted-foreground italic">
                      No description
                    </p>
                  )}
                  <p className="min-w-0 text-xs break-all text-muted-foreground">
                    {selectedRoute.url}
                  </p>
                </div>
              </article>
            </section>

            <section
              aria-labelledby={seoHeadingId}
              className={sectionClassName}
            >
              <div className="flex min-w-0 flex-col gap-1">
                <h3 className={subsectionHeadingClassName} id={seoHeadingId}>
                  SEO &amp; metadata
                </h3>
                <p className="text-sm leading-relaxed text-muted-foreground">
                  These values come from the published page. Ask your agent to
                  change them, then Publish again.
                </p>
              </div>
              <dl className="grid min-w-0 grid-cols-1 gap-2 text-sm sm:grid-cols-[auto_minmax(0,1fr)] sm:gap-x-4">
                <dt className="text-xs font-medium text-muted-foreground sm:pt-0.5">
                  Title
                </dt>
                <dd className="min-w-0 wrap-break-word text-foreground">
                  {share.title}
                </dd>
                <dt className="text-xs font-medium text-muted-foreground sm:pt-0.5">
                  Description
                </dt>
                <dd className="min-w-0 wrap-break-word text-foreground">
                  {share.description ?? 'No description'}
                </dd>
                <dt className="text-xs font-medium text-muted-foreground sm:pt-0.5">
                  Favicon
                </dt>
                <dd className="flex min-w-0 items-center gap-2 text-foreground">
                  {faviconSrc !== null ? (
                    <img
                      alt={`Favicon for ${share.title}`}
                      className="size-6 shrink-0 rounded border border-border bg-background object-contain"
                      onError={() => setFailedFaviconUrl(faviconUrl)}
                      src={faviconSrc}
                    />
                  ) : (
                    <span className="inline-flex size-6 shrink-0 items-center justify-center rounded border border-border bg-muted text-muted-foreground">
                      <ImageIcon className="size-3.5" />
                    </span>
                  )}
                  <span className="min-w-0 wrap-break-word">
                    {faviconSrc !== null ? 'Custom favicon' : 'Default favicon'}
                  </span>
                </dd>
              </dl>
            </section>
          </div>
        </div>
      )}
    </div>
  );
}
