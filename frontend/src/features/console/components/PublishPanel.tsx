import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { safeHttpUrl } from '@/features/admin/admin-utils';
import type { SessionRouteConfig } from '@/features/console/admin-types';
import type { ConsoleApi } from '@/features/console/api';
import { ShareKitDialog } from '@/features/share/components/ShareKitDialog';
import { Button } from '@/UI/Base/button';
import { resolveCanonicalPublishedUrl } from '../published-url';
import { timing } from '../timing';
import { isDeletionStatus, type SessionStatus } from '../types';
import { CheckIcon, CopyIcon, ExternalLinkIcon, ShareIcon } from './Icons';

type CopyState = 'idle' | 'copied' | 'failed';

function formatPublishedAt(value: string | null): string {
  if (!value) return 'Your site is live.';
  const timestamp = Date.parse(value);
  if (Number.isNaN(timestamp)) return 'Your site is live.';
  return `Published ${new Date(timestamp).toLocaleString(undefined, {
    dateStyle: 'medium',
    timeStyle: 'short',
  })}`;
}

export function PublishPanel({
  url,
  publishedAt,
  sessionId,
  sessionTitle = null,
  status = null,
  routeConfig = null,
  customRouteName = null,
  publishedCustomUrl = null,
  api,
}: {
  url: string;
  publishedAt: string | null;
  sessionId: string;
  sessionTitle?: string | null;
  status?: SessionStatus | null;
  routeConfig?: SessionRouteConfig | null;
  customRouteName?: string | null;
  publishedCustomUrl?: string | null;
  api?: ConsoleApi;
}) {
  const [copyState, setCopyState] = useState<CopyState>('idle');
  const [shareOpen, setShareOpen] = useState(false);
  const resetTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);

  const pageOrigin =
    typeof globalThis.location !== 'undefined'
      ? globalThis.location.origin
      : null;

  const resolved = useMemo(
    () =>
      resolveCanonicalPublishedUrl({
        publishedUrl: url,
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
      routeConfig,
      sessionId,
      url,
    ],
  );

  const displayUrl = resolved?.canonicalUrl ?? safeHttpUrl(url) ?? '';
  const shareRefreshKey = useMemo(() => {
    const routesKey =
      routeConfig?.routes
        .map((route) => `${route.name}:${route.url}`)
        .join('|') ?? '';
    return `${publishedAt ?? ''}|${routesKey}|${customRouteName ?? ''}`;
  }, [customRouteName, publishedAt, routeConfig]);

  const clearResetTimer = useCallback(() => {
    if (resetTimerRef.current !== null) {
      clearTimeout(resetTimerRef.current);
      resetTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearResetTimer();
    };
  }, [clearResetTimer]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: reset transient copy feedback cleanly when session or URL changes
  useEffect(() => {
    clearResetTimer();
    setCopyState('idle');
  }, [clearResetTimer, sessionId, displayUrl]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: close Share & QR dialog only when switching sessions
  useEffect(() => {
    setShareOpen(false);
  }, [sessionId]);

  const scheduleReset = useCallback(() => {
    clearResetTimer();
    resetTimerRef.current = setTimeout(() => {
      resetTimerRef.current = null;
      if (mountedRef.current) setCopyState('idle');
    }, timing.copiedFeedbackMs);
  }, [clearResetTimer]);

  const handleCopy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(displayUrl);
      if (!mountedRef.current) return;
      setCopyState('copied');
    } catch {
      if (!mountedRef.current) return;
      setCopyState('failed');
    }
    scheduleReset();
  }, [displayUrl, scheduleReset]);

  const closeShare = useCallback(() => setShareOpen(false), []);
  const showShareAction =
    displayUrl !== '' && !isDeletionStatus(status ?? undefined);

  return (
    <section
      aria-label="Published site"
      className="mx-4 mt-3 flex flex-col gap-2 rounded-xl border border-success/30 bg-success/5 p-3 sm:mx-6"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 text-xs font-semibold tracking-wide text-success uppercase">
          <span
            aria-hidden="true"
            className="size-1.5 rounded-full bg-success"
          />
          Published site
        </span>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            aria-label="Copy published URL"
            onClick={() => {
              void handleCopy();
            }}
            size="sm"
            type="button"
            variant="outline"
          >
            {copyState === 'copied' ? (
              <CheckIcon className="size-3.5" />
            ) : (
              <CopyIcon className="size-3.5" />
            )}
            {copyState === 'copied'
              ? 'Copied'
              : copyState === 'failed'
                ? 'Copy failed'
                : 'Copy'}
          </Button>
          {showShareAction && (
            <Button
              aria-haspopup="dialog"
              data-share-kit-trigger="true"
              onClick={() => setShareOpen(true)}
              size="sm"
              type="button"
              variant="outline"
            >
              <ShareIcon className="size-3.5" />
              Share &amp; QR
            </Button>
          )}
        </div>
      </div>
      <a
        className="inline-flex min-w-0 items-start gap-1.5 rounded-sm text-sm font-medium break-all text-foreground underline underline-offset-4 hover:text-primary focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        href={displayUrl}
        rel="noopener noreferrer"
        target="_blank"
      >
        <span className="break-all">{displayUrl}</span>
        <ExternalLinkIcon className="mt-0.5 size-3.5 shrink-0" />
      </a>
      <p
        aria-live="polite"
        className="text-xs text-muted-foreground"
        role="status"
      >
        {copyState === 'copied'
          ? 'Link copied to clipboard.'
          : copyState === 'failed'
            ? "Couldn't copy the link automatically. Select and copy it manually."
            : formatPublishedAt(publishedAt)}
      </p>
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
    </section>
  );
}
