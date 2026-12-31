import { cn } from 'cn';
import {
  Fragment,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import { Link, useNavigate } from 'react-router';
import type { AdminSessionSummary } from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import { ChatMessage } from '@/features/console/components/ChatMessage';
import { DataStatsSummary } from '@/features/console/components/DataStatsSummary';
import {
  ExternalLinkIcon,
  RetryIcon,
  TrashIcon,
} from '@/features/console/components/Icons';
import { SessionStatusBadge } from '@/features/console/components/StatusBadge';
import {
  asDataObject,
  collectDataColumns,
  DATA_VISIBLE_RECORD_COLUMNS,
  formatBytes,
  formatDataPrimitive,
  formatSubmittedAt,
  isStructuredValue,
  prettyDataJson,
} from '@/features/console/data';
import {
  describeConsoleError,
  isAbortError,
  isForbiddenError,
  isSessionNotFoundError,
  isUnauthorizedError,
} from '@/features/console/errors';
import type {
  Message,
  SiteDataRecord,
  SiteDataResponse,
  SiteDataStatsResponse,
} from '@/features/console/types';
import { Alert, AlertDescription, AlertTitle } from '@/UI/Base/alert';
import { Button, buttonVariants } from '@/UI/Base/button';
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from '@/UI/Base/empty';
import { Label } from '@/UI/Base/label';
import { Skeleton } from '@/UI/Base/skeleton';
import { formatNumber, safeHttpUrl, shortSessionId } from '../admin-utils';
import { AdminSessionDeleteDialog } from './AdminSessionDeleteDialog';
import { TokenCountValue } from './TokenCountValue';

export interface AdminSessionInspectorProps {
  sessionId: string;
  api?: ConsoleApi;
}

type InspectorSubTab = 'chat' | 'data';

function triggerBlobDownload(blob: Blob, filename: string): void {
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = objectUrl;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => {
    URL.revokeObjectURL(objectUrl);
  }, 1000);
}

function recordRowKey(record: SiteDataRecord): string {
  return `${record.collection}:${record.line}:${record.id}`;
}

export function AdminSessionInspector({
  sessionId,
  api = consoleApi,
}: AdminSessionInspectorProps) {
  const navigate = useNavigate();
  const collectionSelectId = useId();
  const [subTab, setSubTab] = useState<InspectorSubTab>('chat');

  const [session, setSession] = useState<AdminSessionSummary | null>(null);
  const [sessionLoading, setSessionLoading] = useState(true);
  const [sessionError, setSessionError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);

  const [messages, setMessages] = useState<Message[]>([]);
  const [messagesLoading, setMessagesLoading] = useState(true);
  const [messagesError, setMessagesError] = useState<string | null>(null);
  const [transcriptPending, setTranscriptPending] = useState(false);
  const [transcriptError, setTranscriptError] = useState<string | null>(null);

  const [collection, setCollection] = useState<string | null>(null);
  const [data, setData] = useState<SiteDataResponse | null>(null);
  const [dataLoading, setDataLoading] = useState(false);
  const [dataError, setDataError] = useState<string | null>(null);
  const [stats, setStats] = useState<SiteDataStatsResponse | null>(null);
  const [statsLoading, setStatsLoading] = useState(false);
  const [statsError, setStatsError] = useState<string | null>(null);
  const [csvPending, setCsvPending] = useState(false);
  const [csvError, setCsvError] = useState<string | null>(null);
  const [expandedRecords, setExpandedRecords] = useState<Set<string>>(
    () => new Set(),
  );
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);

  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadSessionAndMessages = useCallback(async () => {
    setSessionLoading(true);
    setMessagesLoading(true);
    setSessionError(null);
    setMessagesError(null);
    setNotFound(false);

    const controller = new AbortController();
    const sessionPromise = api
      .getAdminSession(sessionId, controller.signal)
      .then((fetched) => {
        if (!mountedRef.current) return;
        setSession(fetched);
        setSessionLoading(false);
      })
      .catch((caught: unknown) => {
        if (
          !mountedRef.current ||
          isAbortError(caught) ||
          isUnauthorizedError(caught) ||
          isForbiddenError(caught)
        ) {
          return;
        }
        if (isSessionNotFoundError(caught)) {
          setNotFound(true);
        } else {
          setSessionError(describeConsoleError(caught));
        }
        setSessionLoading(false);
      });

    const messagesPromise = api
      .getAdminSessionMessages(sessionId, controller.signal)
      .then((fetched) => {
        if (!mountedRef.current) return;
        setMessages(fetched);
        setMessagesLoading(false);
      })
      .catch((caught: unknown) => {
        if (
          !mountedRef.current ||
          isAbortError(caught) ||
          isUnauthorizedError(caught) ||
          isForbiddenError(caught)
        ) {
          return;
        }
        if (!isSessionNotFoundError(caught)) {
          setMessagesError(describeConsoleError(caught));
        }
        setMessagesLoading(false);
      });

    await Promise.all([sessionPromise, messagesPromise]);
  }, [api, sessionId]);

  useEffect(() => {
    void loadSessionAndMessages();
  }, [loadSessionAndMessages]);

  const loadData = useCallback(
    async (selectedCollection: string | null) => {
      setDataLoading(true);
      setDataError(null);
      try {
        const fetched = await api.getAdminSessionData(sessionId, {
          ...(selectedCollection !== null
            ? { collection: selectedCollection }
            : {}),
        });
        if (!mountedRef.current) return;
        setData(fetched);
        setDataLoading(false);
      } catch (caught) {
        if (
          !mountedRef.current ||
          isAbortError(caught) ||
          isUnauthorizedError(caught) ||
          isForbiddenError(caught)
        ) {
          return;
        }
        setDataError(describeConsoleError(caught));
        setDataLoading(false);
      }
    },
    [api, sessionId],
  );

  const loadStats = useCallback(async () => {
    setStatsLoading(true);
    setStatsError(null);
    try {
      const fetched = await api.getAdminSessionDataStats(sessionId);
      if (!mountedRef.current) return;
      setStats(fetched);
      setStatsLoading(false);
    } catch (caught) {
      if (
        !mountedRef.current ||
        isAbortError(caught) ||
        isUnauthorizedError(caught) ||
        isForbiddenError(caught)
      ) {
        return;
      }
      setStatsError(describeConsoleError(caught));
      setStatsLoading(false);
    }
  }, [api, sessionId]);

  useEffect(() => {
    if (subTab !== 'data' || notFound) return;
    void loadData(collection);
    void loadStats();
  }, [collection, loadData, loadStats, notFound, subTab]);

  const handleDownloadTranscript = async () => {
    if (transcriptPending) return;
    setTranscriptPending(true);
    setTranscriptError(null);
    try {
      const exported = await api.exportAdminSessionTranscript(sessionId);
      if (!mountedRef.current) return;
      triggerBlobDownload(exported.blob, exported.filename);
      setTranscriptPending(false);
    } catch (caught) {
      if (!mountedRef.current) return;
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setTranscriptError(describeConsoleError(caught));
      setTranscriptPending(false);
    }
  };

  const handleExportCsv = async () => {
    if (csvPending) return;
    setCsvPending(true);
    setCsvError(null);
    try {
      const exported = await api.exportAdminSessionDataCsv(sessionId, {
        ...(collection !== null ? { collection } : {}),
      });
      if (!mountedRef.current) return;
      triggerBlobDownload(exported.blob, exported.filename);
      setCsvPending(false);
    } catch (caught) {
      if (!mountedRef.current) return;
      if (isUnauthorizedError(caught) || isForbiddenError(caught)) return;
      setCsvError(describeConsoleError(caught));
      setCsvPending(false);
    }
  };

  const toggleRecord = (key: string) => {
    setExpandedRecords((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const publishedHref = safeHttpUrl(session?.published_url);
  const records = data?.records ?? [];
  const columns = collectDataColumns(records, DATA_VISIBLE_RECORD_COLUMNS);

  if (notFound) {
    return (
      <section className="flex min-w-0 flex-col items-start gap-4">
        <Link
          className={buttonVariants({ variant: 'outline', size: 'sm' })}
          to="/admin/sessions"
        >
          Back to All Sessions
        </Link>
        <Alert variant="destructive">
          <AlertTitle>Session not found</AlertTitle>
          <AlertDescription>
            This session no longer exists or has been permanently deleted.
          </AlertDescription>
        </Alert>
      </section>
    );
  }

  return (
    <section
      aria-label="Read-only session inspector"
      className="flex min-w-0 flex-col gap-4"
      data-admin-session-inspector={sessionId}
    >
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <Link
          className={buttonVariants({ variant: 'outline', size: 'sm' })}
          to="/admin/sessions"
        >
          Back to All Sessions
        </Link>
        <span
          className="inline-flex items-center rounded-full border border-info/40 bg-info/15 px-2.5 py-0.5 text-xs font-medium text-foreground"
          data-admin-readonly-badge="true"
        >
          Read-only admin view
        </span>
      </div>

      {sessionLoading && session === null && (
        <div className="flex flex-col gap-2 rounded-lg border border-border p-4">
          <Skeleton className="h-6 w-1/3" />
          <Skeleton className="h-4 w-2/3" />
        </div>
      )}

      {sessionError !== null && (
        <Alert variant="destructive">
          <AlertTitle>Could not load session metadata</AlertTitle>
          <AlertDescription>{sessionError}</AlertDescription>
        </Alert>
      )}

      {session !== null && (
        <div className="flex min-w-0 flex-col gap-3 rounded-lg border border-border bg-card p-4 shadow-xs">
          <div className="flex min-w-0 flex-wrap items-start justify-between gap-3">
            <div className="flex min-w-0 flex-col gap-1">
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                <h1 className="truncate text-xl font-semibold tracking-tight">
                  {session.title}
                </h1>
                <SessionStatusBadge status={session.status} />
              </div>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                <span>
                  Owner:{' '}
                  <strong className="font-medium text-foreground">
                    {session.owner_username}
                  </strong>
                </span>
                {!session.owner_is_active && (
                  <span className="inline-flex items-center rounded-full border border-destructive/30 bg-destructive/10 px-1.5 py-0.5 text-[11px] font-medium text-destructive">
                    Owner disabled
                  </span>
                )}
                <code className="font-mono" title={session.id}>
                  {shortSessionId(session.id)}
                </code>
                {publishedHref && (
                  <a
                    className="inline-flex items-center gap-1 font-medium text-primary underline underline-offset-2"
                    href={publishedHref}
                    rel="noopener noreferrer"
                    target="_blank"
                  >
                    Published site
                    <ExternalLinkIcon className="size-3" />
                  </a>
                )}
              </div>
            </div>
            <Button
              onClick={() => setDeleteDialogOpen(true)}
              size="sm"
              type="button"
              variant="outline"
            >
              <TrashIcon className="size-3.5 text-destructive" />
              Force delete
            </Button>
          </div>

          <dl className="grid grid-cols-2 gap-2 border-t border-border pt-3 text-xs sm:grid-cols-4">
            <div>
              <dt className="text-muted-foreground">Total tokens</dt>
              <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                <TokenCountValue value={session.total_tokens} />
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Media assets</dt>
              <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                {`${formatNumber(session.media_count)} (${formatBytes(session.media_bytes)})`}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Form submissions</dt>
              <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                {formatNumber(session.submission_count)}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Custom routes</dt>
              <dd className="mt-0.5 font-mono text-foreground">
                {session.route_names.length > 0
                  ? session.route_names.map((r) => `/p/${r}/`).join(', ')
                  : 'Default only'}
              </dd>
            </div>
          </dl>
        </div>
      )}

      <div
        aria-label="Session inspection views"
        className="flex gap-1 border-b border-border"
        role="tablist"
      >
        <button
          aria-selected={subTab === 'chat'}
          className={cn(
            'border-b-2 px-3 py-2 text-sm font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/60',
            subTab === 'chat'
              ? 'border-primary text-foreground'
              : 'border-transparent text-muted-foreground hover:text-foreground',
          )}
          onClick={() => setSubTab('chat')}
          role="tab"
          type="button"
        >
          Chat history
        </button>
        <button
          aria-selected={subTab === 'data'}
          className={cn(
            'border-b-2 px-3 py-2 text-sm font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/60',
            subTab === 'data'
              ? 'border-primary text-foreground'
              : 'border-transparent text-muted-foreground hover:text-foreground',
          )}
          onClick={() => setSubTab('data')}
          role="tab"
          type="button"
        >
          Form submissions
        </button>
      </div>

      {subTab === 'chat' && (
        <div
          aria-label="Chat history"
          className="flex min-w-0 flex-col gap-3"
          data-admin-inspector-chat="true"
          role="tabpanel"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs text-muted-foreground">
              Read-only conversation transcript. Chat sending and editing are
              disabled in the Admin console.
            </p>
            <Button
              aria-busy={transcriptPending}
              disabled={transcriptPending}
              onClick={() => {
                void handleDownloadTranscript();
              }}
              size="sm"
              type="button"
              variant="outline"
            >
              {transcriptPending ? 'Downloading…' : 'Download .md'}
            </Button>
          </div>

          {transcriptError !== null && (
            <Alert variant="destructive">
              <AlertTitle>Could not download transcript</AlertTitle>
              <AlertDescription>{transcriptError}</AlertDescription>
            </Alert>
          )}

          {messagesLoading && (
            <div className="flex flex-col gap-2">
              <Skeleton className="h-14 w-2/3" />
              <Skeleton className="h-16 w-3/4" />
            </div>
          )}

          {!messagesLoading && messagesError !== null && (
            <Alert variant="destructive">
              <AlertTitle>Could not load chat messages</AlertTitle>
              <AlertDescription>{messagesError}</AlertDescription>
            </Alert>
          )}

          {!messagesLoading &&
            messagesError === null &&
            messages.length === 0 && (
              <Empty className="border bg-card p-6">
                <EmptyHeader className="gap-1">
                  <EmptyTitle className="text-base">No messages yet</EmptyTitle>
                  <EmptyDescription>
                    This session does not have any saved chat messages.
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            )}

          {!messagesLoading && messages.length > 0 && (
            <div className="flex min-w-0 flex-col gap-3 rounded-lg border border-border bg-background p-4">
              {messages.map((message) => (
                <ChatMessage key={message.id} message={message} />
              ))}
            </div>
          )}
        </div>
      )}

      {subTab === 'data' && (
        <div
          aria-label="Form submissions"
          className="flex min-w-0 flex-col gap-4"
          data-admin-inspector-data="true"
          role="tabpanel"
        >
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div className="flex min-w-0 flex-col gap-1">
              <Label
                className="text-xs text-muted-foreground"
                htmlFor={collectionSelectId}
              >
                Collection
              </Label>
              <select
                className="h-9 w-64 max-w-full rounded-md border border-input bg-background px-2.5 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
                disabled={data === null}
                id={collectionSelectId}
                onChange={(event) => {
                  const value = event.target.value;
                  setCollection(value === '' ? null : value);
                }}
                value={collection ?? ''}
              >
                <option value="">All collections</option>
                {data?.collections.map((item) => (
                  <option key={item.name} value={item.name}>
                    {`${item.name} (${item.record_count})`}
                  </option>
                ))}
              </select>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                disabled={dataLoading}
                onClick={() => {
                  void loadData(collection);
                  void loadStats();
                }}
                size="sm"
                type="button"
                variant="outline"
              >
                <RetryIcon className="size-3.5" />
                Refresh
              </Button>
              <Button
                aria-busy={csvPending}
                disabled={csvPending}
                onClick={() => {
                  void handleExportCsv();
                }}
                size="sm"
                type="button"
                variant="outline"
              >
                {csvPending ? 'Exporting…' : 'Export CSV'}
              </Button>
            </div>
          </div>

          {csvError !== null && (
            <Alert variant="destructive">
              <AlertTitle>Could not export CSV</AlertTitle>
              <AlertDescription>{csvError}</AlertDescription>
            </Alert>
          )}

          <DataStatsSummary
            error={statsError}
            loading={statsLoading && stats === null}
            onRetry={() => {
              void loadStats();
            }}
            refreshing={statsLoading && stats !== null}
            stats={stats}
          />

          {dataError !== null && (
            <Alert variant="destructive">
              <AlertTitle>Could not load form submissions</AlertTitle>
              <AlertDescription>{dataError}</AlertDescription>
            </Alert>
          )}

          {dataLoading && data === null && (
            <div className="flex flex-col gap-2">
              <Skeleton className="h-10 w-full" />
              <Skeleton className="h-10 w-full" />
            </div>
          )}

          {!dataLoading && data !== null && records.length === 0 && (
            <Empty className="border bg-card p-6">
              <EmptyHeader className="gap-1">
                <EmptyTitle className="text-base">
                  No form submissions yet
                </EmptyTitle>
                <EmptyDescription>
                  Read-only view — submissions collected by this session&apos;s
                  published site appear here.
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          )}

          {data !== null && records.length > 0 && (
            <div className="relative max-w-full min-w-0 overflow-x-auto overscroll-x-contain rounded-lg border border-border">
              <table className="w-max min-w-full border-collapse text-left text-sm">
                <caption className="sr-only">
                  Read-only form submission records
                </caption>
                <thead className="bg-muted/40">
                  <tr className="border-b border-border">
                    {columns.map((column) => (
                      <th
                        className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
                        key={column}
                        scope="col"
                      >
                        {column}
                      </th>
                    ))}
                    <th
                      className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
                      scope="col"
                    >
                      Collection
                    </th>
                    <th
                      className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
                      scope="col"
                    >
                      Submitted
                    </th>
                    <th
                      className="px-3 py-2 font-medium whitespace-nowrap text-foreground"
                      scope="col"
                    >
                      JSON
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {records.map((record) => {
                    const key = recordRowKey(record);
                    const object = asDataObject(record.data);
                    const expanded = expandedRecords.has(key);
                    return (
                      <Fragment key={key}>
                        <tr className="border-b border-border last:border-b-0">
                          {columns.map((column) => {
                            const value = object ? object[column] : undefined;
                            const text =
                              value === undefined
                                ? '—'
                                : formatDataPrimitive(value);
                            return (
                              <td
                                className="max-w-52 truncate px-3 py-2 align-top"
                                key={column}
                                title={text}
                              >
                                <span
                                  className={cn(
                                    value !== undefined &&
                                      isStructuredValue(value) &&
                                      'font-mono text-xs',
                                  )}
                                >
                                  {text}
                                </span>
                              </td>
                            );
                          })}
                          <td className="px-3 py-2 align-top font-mono text-xs whitespace-nowrap">
                            {record.collection}
                          </td>
                          <td className="px-3 py-2 align-top text-xs whitespace-nowrap text-muted-foreground">
                            {formatSubmittedAt(record.submitted_at)}
                          </td>
                          <td className="px-3 py-2 align-top whitespace-nowrap">
                            <button
                              aria-expanded={expanded}
                              className="text-xs font-medium text-primary underline underline-offset-2 outline-none focus-visible:ring-2 focus-visible:ring-ring/60"
                              onClick={() => toggleRecord(key)}
                              type="button"
                            >
                              {expanded ? 'Hide JSON' : 'View JSON'}
                            </button>
                          </td>
                        </tr>
                        {expanded && (
                          <tr className="border-b border-border bg-muted/20 last:border-b-0">
                            <td
                              className="px-3 py-2"
                              colSpan={columns.length + 3}
                            >
                              <pre className="max-w-full overflow-x-auto rounded-md border border-border bg-background p-2.5 font-mono text-xs whitespace-pre-wrap">
                                {prettyDataJson(record.data)}
                              </pre>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      <AdminSessionDeleteDialog
        api={api}
        onClose={() => setDeleteDialogOpen(false)}
        onSessionDeleted={() => {
          setDeleteDialogOpen(false);
          void navigate('/admin/sessions', { replace: true });
        }}
        onSessionUpdated={(updated) => setSession(updated)}
        session={deleteDialogOpen ? session : null}
      />
    </section>
  );
}
