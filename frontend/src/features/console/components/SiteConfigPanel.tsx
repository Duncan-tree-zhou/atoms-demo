import {
  type FormEvent,
  type KeyboardEvent,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import { ShareKitSection } from '@/features/share/components/ShareKitSection';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button } from '@/UI/Base/button';
import { Label } from '@/UI/Base/label';
import { Skeleton } from '@/UI/Base/skeleton';
import type { SessionRouteConfig } from '../admin-types';
import { type ConsoleApi, consoleApi } from '../api';
import {
  buildRoutePreview,
  LEGACY_ROUTE_NAMES_NOTICE,
  MAX_CUSTOM_ROUTE_NAMES,
  MAX_CUSTOM_ROUTE_NAMES_MESSAGE,
  normalizeRouteName,
  ROUTE_DELETING_MESSAGE,
  ROUTE_NOT_FOUND_DESCRIPTION,
  ROUTE_NOT_FOUND_TITLE,
  routePathFor,
} from '../route-config';
import { timing } from '../timing';
import type { Session } from '../types';
import { useRouteConfig } from '../useRouteConfig';
import { CheckIcon, CopyIcon, RetryIcon } from './Icons';

export interface SiteConfigPanelProps {
  sessionId: string;
  session?: Session | null;
  api?: ConsoleApi;
  onBackToChat?: () => void;
  onConfigSaved?: (config: SessionRouteConfig) => void;
}

const inputClassName =
  'h-9 w-full min-w-0 rounded-md border border-input bg-background px-3 py-1 font-mono text-sm text-foreground shadow-xs transition-shadow outline-none placeholder:font-sans placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-60 aria-invalid:border-destructive aria-invalid:ring-destructive/20';

const sectionClassName =
  'flex min-w-0 flex-col gap-4 rounded-xl border border-border bg-card p-4 shadow-xs';

function ConfigSkeleton() {
  return (
    <div aria-live="polite" className="flex flex-col gap-4" role="status">
      <span className="sr-only">Loading route configuration…</span>
      <div className={sectionClassName}>
        <Skeleton className="h-6 w-1/3" />
        <Skeleton className="h-9 w-full" />
        <Skeleton className="h-4 w-1/2" />
      </div>
      <div className={sectionClassName}>
        <Skeleton className="h-6 w-1/4" />
        <Skeleton className="h-16 w-full" />
        <Skeleton className="h-9 w-36" />
      </div>
    </div>
  );
}

/**
 * Per-session Site config tab content: the immutable default route, editable
 * custom route names, saved routes, and the reusable Share & QR section.
 */
export function SiteConfigPanel({
  sessionId,
  session = null,
  api = consoleApi,
  onBackToChat,
  onConfigSaved,
}: SiteConfigPanelProps) {
  const route = useRouteConfig(sessionId, api, { session, onConfigSaved });
  const metadata = session ?? route.session;
  const effectiveStatus = route.deletionStatus ?? metadata?.status ?? null;
  const formId = useId();
  const defaultUrlId = `${formId}-default-url`;
  const deletionNoteId = `${formId}-deletion-note`;
  const legacyNoteId = `${formId}-legacy-note`;
  const [copiedNotice, setCopiedNotice] = useState<string | null>(null);
  const [copyError, setCopyError] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
        copyTimerRef.current = null;
      }
    };
  }, []);

  const handleCopyDefaultUrl = useCallback(async () => {
    const value = route.config?.default_url ?? '';
    if (value === '') return;
    setCopyError(null);
    setCopiedNotice(null);
    try {
      if (
        typeof navigator === 'undefined' ||
        !navigator.clipboard ||
        typeof navigator.clipboard.writeText !== 'function'
      ) {
        throw new Error('Clipboard unavailable');
      }
      await navigator.clipboard.writeText(value);
      if (!mountedRef.current) return;
      setCopiedNotice('Copied default URL.');
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        if (mountedRef.current) setCopiedNotice(null);
      }, timing.copiedFeedbackMs);
    } catch {
      if (!mountedRef.current) return;
      setCopyError(
        'Could not copy the URL. Select the URL field and copy it manually.',
      );
    }
  }, [route.config?.default_url]);

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (route.deletionDisabled || route.saving) return;
    if (route.validation.hasErrors) return;
    void route.save();
  };

  const handleInputKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter') {
      event.preventDefault();
    }
  };

  const deletionStatusLabel =
    route.deletionStatus === 'deleting'
      ? 'Deleting'
      : route.deletionStatus === 'delete_ready'
        ? 'Ready to delete'
        : route.deletionStatus === 'delete_failed'
          ? 'Delete failed'
          : null;

  return (
    <section
      aria-busy={route.state === 'loading'}
      aria-label="Site configuration"
      className="flex min-h-0 min-w-0 flex-1 flex-col"
    >
      <div className="relative min-h-0 flex-1 overflow-y-auto overscroll-y-contain px-4 py-5 sm:px-6">
        <div className="mx-auto flex w-full max-w-3xl min-w-0 flex-col gap-4">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-lg font-semibold tracking-tight">
              Site configuration
            </h2>
            <p className="text-sm leading-relaxed text-muted-foreground">
              Configure this session&apos;s default route, custom route aliases,
              and sharing.
            </p>
          </div>

          {route.state === 'loading' && <ConfigSkeleton />}

          {route.state === 'not_found' && (
            <section
              aria-labelledby="site-config-not-found-heading"
              className={sectionClassName}
            >
              <div className="flex min-w-0 flex-col gap-2">
                <h3
                  className="text-lg font-semibold tracking-tight"
                  id="site-config-not-found-heading"
                >
                  {ROUTE_NOT_FOUND_TITLE}
                </h3>
                <p className="text-sm leading-relaxed text-muted-foreground">
                  {ROUTE_NOT_FOUND_DESCRIPTION}
                </p>
                {sessionId !== '' && (
                  <p className="min-w-0 font-mono text-xs wrap-anywhere text-muted-foreground">
                    {sessionId}
                  </p>
                )}
              </div>
              {onBackToChat && (
                <div>
                  <Button onClick={onBackToChat} size="sm" type="button">
                    Back to Chat
                  </Button>
                </div>
              )}
            </section>
          )}

          {route.state === 'error' && (
            <div className="flex flex-col items-start gap-3">
              <Alert variant="destructive">
                <AlertTitle>Could not load route configuration</AlertTitle>
                <AlertDescription>
                  {route.loadError ?? 'Please try again.'}
                </AlertDescription>
              </Alert>
              <Button
                aria-label="Retry loading route configuration"
                onClick={route.retry}
                size="sm"
                type="button"
                variant="outline"
              >
                <RetryIcon className="size-3.5" />
                Retry
              </Button>
            </div>
          )}

          {route.state === 'ready' && route.config !== null && (
            <>
              <section
                aria-labelledby="default-route-heading"
                className={sectionClassName}
              >
                <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-2">
                  <h3
                    className="text-lg font-semibold tracking-tight"
                    id="default-route-heading"
                  >
                    Default route
                  </h3>
                  <span className="text-xs text-muted-foreground">
                    Always available and read-only
                  </span>
                </div>
                <p className="text-sm leading-relaxed text-muted-foreground">
                  {`Every session keeps its immutable default path. Custom route names never remove this URL.`}
                </p>
                <div className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-end">
                  <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                    <Label htmlFor={defaultUrlId}>Default route URL</Label>
                    <input
                      aria-readonly="true"
                      className={inputClassName}
                      id={defaultUrlId}
                      onFocus={(event) => event.currentTarget.select()}
                      readOnly
                      type="text"
                      value={route.config.default_url}
                    />
                  </div>
                  <Button
                    className="w-fit"
                    onClick={() => {
                      void handleCopyDefaultUrl();
                    }}
                    size="sm"
                    type="button"
                    variant="outline"
                  >
                    {copiedNotice !== null ? (
                      <CheckIcon className="size-3.5" />
                    ) : (
                      <CopyIcon className="size-3.5" />
                    )}
                    Copy URL
                  </Button>
                </div>
                <p className="text-xs break-all text-muted-foreground">
                  <span>Relative path: </span>
                  <code className="rounded bg-muted px-1.5 py-0.5 text-foreground">
                    {routePathFor(route.config.default_route_name)}
                  </code>
                </p>
                {copiedNotice !== null && (
                  <p
                    aria-live="polite"
                    className="text-sm text-success"
                    role="status"
                  >
                    {copiedNotice}
                  </p>
                )}
                {copyError !== null && (
                  <p className="text-sm text-destructive" role="alert">
                    {copyError}
                  </p>
                )}
              </section>

              <section
                aria-labelledby="custom-routes-heading"
                className={sectionClassName}
              >
                <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-2">
                  <div className="flex min-w-0 flex-col gap-1">
                    <h3
                      className="text-lg font-semibold tracking-tight"
                      id="custom-routes-heading"
                    >
                      Custom route names
                    </h3>
                    <p className="text-sm leading-relaxed text-muted-foreground">
                      {`Add a friendly path under /p/<route-name>/ beside the default route. Up to ${MAX_CUSTOM_ROUTE_NAMES} friendly ${MAX_CUSTOM_ROUTE_NAMES === 1 ? 'path' : 'paths'}; names are compared after trimming whitespace and lowercasing.`}
                    </p>
                  </div>
                  <span className="text-xs text-muted-foreground tabular-nums">
                    {`${route.rows.length} of ${MAX_CUSTOM_ROUTE_NAMES} used`}
                  </span>
                </div>

                {route.legacyTruncated && (
                  <p
                    className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm leading-relaxed wrap-break-word text-foreground"
                    data-route-legacy-notice="true"
                    id={legacyNoteId}
                    role="note"
                  >
                    {LEGACY_ROUTE_NAMES_NOTICE}
                  </p>
                )}

                {route.deletionDisabled && (
                  <p
                    className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm leading-relaxed wrap-break-word text-foreground"
                    data-route-deletion-note="true"
                    id={deletionNoteId}
                    role="note"
                  >
                    {`${ROUTE_DELETING_MESSAGE}${
                      deletionStatusLabel === null
                        ? ''
                        : ` Current status: ${deletionStatusLabel}.`
                    }`}
                  </p>
                )}

                <form
                  aria-busy={route.saving}
                  className="flex min-w-0 flex-col gap-4"
                  noValidate
                  onSubmit={handleSubmit}
                >
                  <fieldset
                    aria-describedby={
                      [
                        route.legacyTruncated ? legacyNoteId : null,
                        route.deletionDisabled ? deletionNoteId : null,
                      ]
                        .filter((value): value is string => value !== null)
                        .join(' ') || undefined
                    }
                    className="flex min-w-0 flex-col gap-3 border-0 p-0"
                    disabled={route.deletionDisabled}
                  >
                    <legend className="sr-only">Custom route names</legend>
                    {route.rows.length === 0 ? (
                      <p className="rounded-lg border border-dashed border-border px-3 py-4 text-sm text-muted-foreground">
                        {`No custom route names yet. Add up to ${MAX_CUSTOM_ROUTE_NAMES} friendly ${MAX_CUSTOM_ROUTE_NAMES === 1 ? 'path' : 'paths'} for this session's published site.`}
                      </p>
                    ) : (
                      <ol className="flex min-w-0 flex-col gap-3">
                        {route.rows.map((row, index) => {
                          const inputId = `${formId}-${row.id}`;
                          const errorId = `${inputId}-error`;
                          const previewId = `${inputId}-preview`;
                          const error = route.validation.rowErrors[row.id];
                          const preview = buildRoutePreview(
                            row.value,
                            route.config?.default_url ?? '',
                            route.config?.routes ?? [],
                          );
                          const normalizedPreview = normalizeRouteName(
                            row.value,
                          );
                          const describedBy =
                            error === undefined
                              ? previewId
                              : `${errorId} ${previewId}`;
                          return (
                            <li
                              className="flex min-w-0 flex-col gap-2 rounded-lg border border-border p-3"
                              key={row.id}
                            >
                              <div className="flex min-w-0 flex-wrap items-end gap-2">
                                <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                                  <Label htmlFor={inputId}>
                                    {`Route name ${index + 1}`}
                                  </Label>
                                  <input
                                    aria-describedby={describedBy}
                                    aria-invalid={
                                      error !== undefined ? true : undefined
                                    }
                                    autoCapitalize="none"
                                    autoComplete="off"
                                    autoCorrect="off"
                                    className={inputClassName}
                                    disabled={
                                      route.deletionDisabled || route.saving
                                    }
                                    id={inputId}
                                    onChange={(event) =>
                                      route.updateRow(
                                        row.id,
                                        event.target.value,
                                      )
                                    }
                                    onKeyDown={handleInputKeyDown}
                                    placeholder="my-shop"
                                    spellCheck={false}
                                    type="text"
                                    value={row.value}
                                  />
                                </div>
                                <Button
                                  aria-label={`Remove route name ${index + 1}`}
                                  disabled={
                                    route.deletionDisabled || route.saving
                                  }
                                  onClick={() => route.removeRow(row.id)}
                                  size="sm"
                                  type="button"
                                  variant="outline"
                                >
                                  Remove
                                </Button>
                              </div>
                              {error !== undefined && (
                                <p
                                  className="text-xs leading-relaxed wrap-break-word text-destructive"
                                  id={errorId}
                                >
                                  {error}
                                </p>
                              )}
                              <div
                                className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground"
                                id={previewId}
                              >
                                <span>Route URL preview:</span>
                                {normalizedPreview === '' ? (
                                  <span>
                                    Enter a route name to preview its URL.
                                  </span>
                                ) : (
                                  <>
                                    <code className="rounded bg-muted px-1.5 py-0.5 break-all text-foreground">
                                      {preview.path}
                                    </code>
                                    {preview.absoluteUrl !== null && (
                                      <span className="min-w-0 break-all">
                                        {preview.absoluteUrl}
                                      </span>
                                    )}
                                  </>
                                )}
                              </div>
                            </li>
                          );
                        })}
                      </ol>
                    )}

                    <div className="flex flex-wrap items-center gap-2">
                      {!route.atMaxRoutes && (
                        <Button
                          disabled={route.deletionDisabled || route.saving}
                          onClick={route.addRow}
                          size="sm"
                          type="button"
                          variant="outline"
                        >
                          Add route name
                        </Button>
                      )}
                      {route.atMaxRoutes && (
                        <p
                          className="text-xs leading-relaxed text-muted-foreground"
                          data-route-max-message="true"
                        >
                          {MAX_CUSTOM_ROUTE_NAMES_MESSAGE}
                        </p>
                      )}
                    </div>
                  </fieldset>

                  {route.validation.hasErrors &&
                    route.validation.summary !== null && (
                      <div
                        className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm leading-relaxed wrap-break-word text-destructive"
                        data-route-validation-alert="true"
                        role="alert"
                      >
                        {route.validation.summary}
                      </div>
                    )}

                  {route.saveError !== null && (
                    <div
                      className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm leading-relaxed wrap-break-word text-destructive"
                      data-route-save-error="true"
                      role="alert"
                    >
                      {route.saveError.message}
                    </div>
                  )}

                  {route.savedNotice !== null && (
                    <p
                      aria-live="polite"
                      className="rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-sm leading-relaxed text-foreground"
                      data-route-saved-notice="true"
                      role="status"
                    >
                      {route.savedNotice}
                    </p>
                  )}

                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      aria-busy={route.saving}
                      disabled={
                        route.deletionDisabled ||
                        route.saving ||
                        route.validation.hasErrors
                      }
                      type="submit"
                    >
                      {route.saving ? 'Saving…' : 'Save route names'}
                    </Button>
                    <Button
                      disabled={
                        route.deletionDisabled ||
                        route.saving ||
                        (!route.dirty && route.saveError === null)
                      }
                      onClick={route.cancel}
                      type="button"
                      variant="outline"
                    >
                      Cancel
                    </Button>
                  </div>
                </form>
              </section>

              <section
                aria-labelledby="saved-routes-heading"
                className={sectionClassName}
              >
                <div className="flex min-w-0 flex-col gap-1">
                  <h3
                    className="text-lg font-semibold tracking-tight"
                    id="saved-routes-heading"
                  >
                    Saved routes
                  </h3>
                  <p className="text-sm leading-relaxed text-muted-foreground">
                    {`Paths returned by the server for this session's published site.`}
                  </p>
                </div>
                <ul
                  aria-label="Saved route configuration"
                  className="flex min-w-0 flex-col gap-2"
                >
                  {route.config.routes.map((savedRoute) => (
                    <li
                      className="flex min-w-0 flex-col gap-1 rounded-lg border border-border p-3"
                      key={`${savedRoute.is_default ? 'default' : 'custom'}:${savedRoute.name}`}
                    >
                      <div className="flex min-w-0 flex-wrap items-center gap-2">
                        <code className="rounded bg-muted px-1.5 py-0.5 text-xs break-all text-foreground">
                          {routePathFor(savedRoute.name)}
                        </code>
                        <span
                          className={
                            savedRoute.is_default
                              ? 'inline-flex items-center rounded-full bg-primary/10 px-2 py-0.5 text-xs font-medium text-foreground'
                              : 'inline-flex items-center rounded-full bg-muted px-2 py-0.5 text-xs font-medium text-muted-foreground'
                          }
                        >
                          {savedRoute.is_default ? 'Default' : 'Custom'}
                        </span>
                      </div>
                      <p className="min-w-0 text-xs break-all text-muted-foreground">
                        {savedRoute.url}
                      </p>
                    </li>
                  ))}
                </ul>
              </section>

              <ShareKitSection
                api={api}
                key={sessionId}
                refreshKey={route.config.routes
                  .map((savedRoute) => `${savedRoute.name}:${savedRoute.url}`)
                  .join('|')}
                sessionId={sessionId}
                sessionStatus={effectiveStatus}
                sessionTitle={metadata?.title ?? null}
              />
            </>
          )}
        </div>
      </div>
    </section>
  );
}
