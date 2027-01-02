import { cn } from 'cn';
import {
  Fragment,
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useMemo,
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
import { Label } from '@/UI/Base/label';
import { Skeleton } from '@/UI/Base/skeleton';
import { type ConsoleApi, consoleApi } from '../api';
import {
  asDataObject,
  collectDataColumns,
  DATA_LONG_VALUE_THRESHOLD,
  DATA_TABLE_VALUE_PREVIEW_LENGTH,
  DATA_VISIBLE_RECORD_COLUMNS,
  formatBytes,
  formatDataPrimitive,
  formatSubmittedAt,
  formatUpdatedTime,
  isStructuredValue,
  prettyDataJson,
} from '../data';
import {
  describeActiveNotifications,
  summarizeActiveNotifications,
} from '../notifications';
import type { JsonValue, SessionStatus, SiteDataRecord } from '../types';
import { useDataExport } from '../useDataExport';
import { useSessionData } from '../useSessionData';
import { useSessionNotifications } from '../useSessionNotifications';
import { DataStatsSummary } from './DataStatsSummary';
import { BellIcon, DatabaseIcon, RetryIcon } from './Icons';
import { NotificationsSection } from './NotificationsSection';

export interface DataPanelProps {
  sessionId: string;
  api?: ConsoleApi;
  sessionStatus?: SessionStatus | null;
  onSessionDeleted?: (sessionId: string) => void;
  initialCollection?: string | null;
  onCollectionChange?: (collection: string | null) => void;
  initialExpandedRecords?: Set<string>;
  onExpandedRecordsChange?: (expanded: Set<string>) => void;
  onTotalRecordsChange?: (totalRecords: number) => void;
}

function pluralWord(count: number, singular: string): string {
  return count === 1 ? singular : `${singular}s`;
}

function pluralize(count: number, singular: string): string {
  return `${count} ${pluralWord(count, singular)}`;
}

function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(() => {
    if (
      typeof window === 'undefined' ||
      typeof window.matchMedia !== 'function'
    ) {
      return true;
    }
    return window.matchMedia(query).matches;
  });

  useEffect(() => {
    if (
      typeof window === 'undefined' ||
      typeof window.matchMedia !== 'function'
    ) {
      setMatches(true);
      return;
    }
    const media = window.matchMedia(query);
    const update = () => setMatches(media.matches);
    update();
    if (typeof media.addEventListener === 'function') {
      media.addEventListener('change', update);
      return () => {
        media.removeEventListener('change', update);
      };
    }
    media.addListener(update);
    return () => {
      media.removeListener(update);
    };
  }, [query]);

  return matches;
}

function DataValue({
  value,
  fieldLabel,
  variant = 'card',
}: {
  value: JsonValue;
  fieldLabel: string;
  variant?: 'card' | 'table';
}) {
  const [expanded, setExpanded] = useState(false);
  const text = formatDataPrimitive(value);
  const characters = Array.from(text);
  const structured = isStructuredValue(value);
  const threshold =
    variant === 'table'
      ? DATA_TABLE_VALUE_PREVIEW_LENGTH
      : DATA_LONG_VALUE_THRESHOLD;
  const isLong = characters.length > threshold;
  const truncated = `${characters.slice(0, threshold - 1).join('')}…`;

  if (variant === 'table') {
    if (structured) {
      return (
        <span className="block w-40 truncate font-mono text-xs" title={text}>
          {text}
        </span>
      );
    }
    if (!isLong) {
      return (
        <span className="block w-40 truncate" title={text}>
          {text}
        </span>
      );
    }
    return (
      <span className="flex max-w-44 min-w-0 flex-col items-start gap-1">
        <span
          className={cn(
            'block w-40',
            expanded ? 'wrap-break-word whitespace-pre-wrap' : 'truncate',
          )}
          title={text}
        >
          {expanded ? text : truncated}
        </span>
        <button
          aria-expanded={expanded}
          aria-label={`${expanded ? 'Show less' : 'Show full value'} for ${fieldLabel}`}
          className="rounded-sm text-xs font-medium whitespace-nowrap text-primary underline underline-offset-2 outline-none hover:text-primary/80 focus-visible:ring-2 focus-visible:ring-ring/50"
          onClick={() => setExpanded((current) => !current)}
          type="button"
        >
          {expanded ? 'Show less' : 'Show full value'}
        </button>
      </span>
    );
  }

  const valueClassName = cn(
    'max-w-full min-w-0 wrap-anywhere whitespace-pre-wrap',
    structured && 'font-mono text-xs',
  );
  if (!isLong) {
    return <span className={valueClassName}>{text}</span>;
  }
  return (
    <span className="flex max-w-full min-w-0 flex-col items-start gap-1">
      <span className={valueClassName} title={expanded ? undefined : text}>
        {expanded ? text : truncated}
      </span>
      <button
        aria-expanded={expanded}
        aria-label={`${expanded ? 'Show less' : 'Show full value'} for ${fieldLabel}`}
        className="rounded-sm text-xs font-medium text-primary underline underline-offset-2 outline-none hover:text-primary/80 focus-visible:ring-2 focus-visible:ring-ring/50"
        onClick={() => setExpanded((current) => !current)}
        type="button"
      >
        {expanded ? 'Show less' : 'Show full value'}
      </button>
    </span>
  );
}

function CollectionBadge({ collection }: { collection: string }) {
  return (
    <span className="inline-flex max-w-full items-center rounded-full border border-border bg-muted/60 px-2 py-0.5 font-mono text-xs whitespace-nowrap text-foreground">
      {collection}
    </span>
  );
}

function recordRowKey(record: SiteDataRecord): string {
  return `${record.collection}:${record.line}:${record.id}`;
}

function recordHasExpandable(
  record: SiteDataRecord,
  columns: string[],
): boolean {
  const object = asDataObject(record.data);
  if (!object) return true;
  const keys = Object.keys(object);
  if (keys.some((key) => !columns.includes(key))) return true;
  return keys.some((key) => {
    const value = object[key];
    return value !== undefined && isStructuredValue(value);
  });
}

function DataTable({
  records,
  columns,
  showCollection,
  expandedRecords,
  onToggleRecord,
  idPrefix,
}: {
  records: SiteDataRecord[];
  columns: string[];
  showCollection: boolean;
  expandedRecords: Set<string>;
  onToggleRecord: (key: string) => void;
  idPrefix: string;
}) {
  const anyExpandable = records.some((record) =>
    recordHasExpandable(record, columns),
  );
  const columnCount =
    columns.length + 1 + (showCollection ? 1 : 0) + (anyExpandable ? 1 : 0);

  return (
    <div
      className="relative max-w-full overflow-x-auto overscroll-x-contain rounded-lg border border-border"
      data-data-table-scroll="true"
    >
      <table className="w-max min-w-full border-collapse text-left text-sm">
        <thead>
          <tr className="border-b border-border bg-muted/40">
            {columns.map((column) => (
              <th
                className="min-w-48 px-3 py-2 font-medium whitespace-nowrap text-foreground"
                key={column}
                scope="col"
              >
                <span className="block max-w-40 truncate" title={column}>
                  {column}
                </span>
              </th>
            ))}
            <th
              className="min-w-44 px-3 py-2 font-medium whitespace-nowrap text-foreground"
              scope="col"
              title="submitted_at"
            >
              Submitted
            </th>
            {showCollection && (
              <th
                className="min-w-32 px-3 py-2 font-medium whitespace-nowrap text-foreground"
                scope="col"
              >
                Collection
              </th>
            )}
            {anyExpandable && (
              <th
                className="min-w-24 px-3 py-2 font-medium whitespace-nowrap text-foreground"
                scope="col"
              >
                Details
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {records.map((record) => {
            const key = recordRowKey(record);
            const object = asDataObject(record.data);
            const isExpanded = expandedRecords.has(key);
            const detailId = `${idPrefix}-details-${key}`;
            const expandable = recordHasExpandable(record, columns);
            return (
              <Fragment key={key}>
                <tr className="border-b border-border align-top last:border-b-0">
                  {columns.map((column) => {
                    const value = object ? object[column] : undefined;
                    return (
                      <td
                        className="min-w-48 px-3 py-2 align-top whitespace-nowrap"
                        key={column}
                      >
                        {value === undefined ? (
                          <span className="text-muted-foreground">—</span>
                        ) : (
                          <DataValue
                            fieldLabel={column}
                            value={value}
                            variant="table"
                          />
                        )}
                      </td>
                    );
                  })}
                  <td className="min-w-44 px-3 py-2 align-top whitespace-nowrap">
                    <time
                      className="text-xs text-muted-foreground"
                      dateTime={record.submitted_at}
                      title={record.submitted_at}
                    >
                      {formatSubmittedAt(record.submitted_at)}
                    </time>
                  </td>
                  {showCollection && (
                    <td className="min-w-32 px-3 py-2 align-top whitespace-nowrap">
                      <CollectionBadge collection={record.collection} />
                    </td>
                  )}
                  {anyExpandable && (
                    <td className="min-w-24 px-3 py-2 align-top whitespace-nowrap">
                      {expandable && (
                        <button
                          aria-controls={detailId}
                          aria-expanded={isExpanded}
                          aria-label={`${isExpanded ? 'Hide' : 'Show'} JSON details for ${record.collection} record ${record.id}`}
                          className="rounded-sm text-xs font-medium whitespace-nowrap text-primary underline underline-offset-2 outline-none hover:text-primary/80 focus-visible:ring-2 focus-visible:ring-ring/50"
                          onClick={() => onToggleRecord(key)}
                          type="button"
                        >
                          {isExpanded ? 'Hide details' : 'Details'}
                        </button>
                      )}
                    </td>
                  )}
                </tr>
                {isExpanded && (
                  <tr className="border-b border-border bg-muted/20 last:border-b-0">
                    <td className="px-3 py-3" colSpan={columnCount}>
                      <div className="sticky left-3 w-[calc(100vw-24rem)] max-w-3xl">
                        <pre
                          className="max-w-full overflow-x-auto rounded-md border border-border bg-background p-3 font-mono text-xs leading-relaxed wrap-break-word whitespace-pre-wrap"
                          id={detailId}
                        >
                          {prettyDataJson(record.data)}
                        </pre>
                      </div>
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function DataCards({
  records,
  columns,
  expandedRecords,
  onToggleRecord,
  idPrefix,
}: {
  records: SiteDataRecord[];
  columns: string[];
  expandedRecords: Set<string>;
  onToggleRecord: (key: string) => void;
  idPrefix: string;
}) {
  return (
    <ul className="flex min-w-0 flex-col gap-3">
      {records.map((record) => {
        const key = recordRowKey(record);
        const object = asDataObject(record.data);
        const fields: [string, JsonValue][] = object
          ? Object.entries(object)
          : [['Value', record.data]];
        const expandable = recordHasExpandable(record, columns);
        const isExpanded = expandedRecords.has(key);
        const detailId = `${idPrefix}-details-${key}`;
        return (
          <li
            className="min-w-0 rounded-lg border border-border bg-card p-3 shadow-xs"
            key={key}
          >
            <article
              aria-label={`Record from ${record.collection}`}
              className="flex min-w-0 flex-col gap-2"
            >
              <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
                <CollectionBadge collection={record.collection} />
                <time
                  className="text-xs text-muted-foreground"
                  dateTime={record.submitted_at}
                  title={record.submitted_at}
                >
                  {formatSubmittedAt(record.submitted_at)}
                </time>
              </div>
              {fields.length === 0 ? (
                <p className="text-sm text-muted-foreground">No fields</p>
              ) : (
                <dl className="flex min-w-0 flex-col gap-2">
                  {fields.map(([field, value]) => (
                    <div className="min-w-0" key={field}>
                      <dt className="text-xs font-medium wrap-anywhere text-muted-foreground">
                        {field}
                      </dt>
                      <dd className="min-w-0 text-sm wrap-anywhere">
                        <DataValue fieldLabel={field} value={value} />
                      </dd>
                    </div>
                  ))}
                </dl>
              )}
              {expandable && (
                <div className="min-w-0">
                  <button
                    aria-controls={detailId}
                    aria-expanded={isExpanded}
                    aria-label={`${isExpanded ? 'Hide' : 'Show'} JSON details for ${record.collection} record ${record.id}`}
                    className="rounded-sm text-xs font-medium text-primary underline underline-offset-2 outline-none hover:text-primary/80 focus-visible:ring-2 focus-visible:ring-ring/50"
                    onClick={() => onToggleRecord(key)}
                    type="button"
                  >
                    {isExpanded ? 'Hide details' : 'Details'}
                  </button>
                  {isExpanded && (
                    <pre
                      className="mt-2 max-w-full overflow-x-auto rounded-md border border-border bg-background p-3 font-mono text-xs leading-relaxed wrap-anywhere whitespace-pre-wrap"
                      id={detailId}
                    >
                      {prettyDataJson(record.data)}
                    </pre>
                  )}
                </div>
              )}
            </article>
          </li>
        );
      })}
    </ul>
  );
}

export function DataPanel({
  sessionId,
  api = consoleApi,
  sessionStatus = null,
  onSessionDeleted,
  initialCollection = null,
  onCollectionChange,
  initialExpandedRecords,
  onExpandedRecordsChange,
  onTotalRecordsChange,
}: DataPanelProps) {
  const {
    data,
    stats,
    collection,
    setCollection,
    refresh,
    retryStats,
    loading,
    statsLoading,
    refreshing,
    error,
    statsError,
    deletedMessage,
    documentVisible,
    lastUpdatedAt,
  } = useSessionData({
    sessionId,
    api,
    onSessionDeleted,
    initialCollection,
    onCollectionChange,
  });
  const csvExport = useDataExport({
    sessionId,
    collection,
    api,
    enabled: deletedMessage === null,
  });
  const isDesktop = useMediaQuery('(min-width: 768px)');
  const selectId = useId();
  const rawIdPrefix = useId();
  const idPrefix = rawIdPrefix.replace(/[^a-zA-Z0-9_-]/g, '');
  const notificationsDialogId = `${idPrefix}-notifications-dialog`;
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const lastSessionIdRef = useRef(sessionId);
  const notification = useSessionNotifications({
    sessionId,
    enabled: deletedMessage === null,
    open: notificationsOpen && deletedMessage === null,
    sessionStatus,
    api,
  });
  const activeNotifications = useMemo(
    () =>
      deletedMessage === null
        ? summarizeActiveNotifications(notification.notifications)
        : summarizeActiveNotifications(null),
    [deletedMessage, notification.notifications],
  );
  const notificationsDescription = useMemo(
    () => describeActiveNotifications(activeNotifications),
    [activeNotifications],
  );
  const [expandedRecords, setExpandedRecords] = useState<Set<string>>(
    () => new Set(initialExpandedRecords ?? []),
  );

  useEffect(() => {
    if (lastSessionIdRef.current === sessionId) return;
    lastSessionIdRef.current = sessionId;
    setNotificationsOpen(false);
  }, [sessionId]);

  useEffect(() => {
    if (deletedMessage !== null) {
      setNotificationsOpen(false);
    }
  }, [deletedMessage]);

  const handleCloseNotifications = useCallback(() => {
    setNotificationsOpen(false);
  }, []);

  const records = data?.records ?? [];
  const columns = collectDataColumns(records, DATA_VISIBLE_RECORD_COLUMNS);
  const showCollection =
    new Set(records.map((record) => record.collection)).size > 1;
  const allCollectionsTotal =
    data?.collections.reduce(
      (sum, collectionItem) => sum + collectionItem.record_count,
      0,
    ) ?? 0;
  const reportedTotalRecords =
    stats?.total_records ?? (data !== null ? allCollectionsTotal : null);

  useEffect(() => {
    if (reportedTotalRecords !== null) {
      onTotalRecordsChange?.(reportedTotalRecords);
    }
  }, [onTotalRecordsChange, reportedTotalRecords]);
  const collectionCount = data?.collections.length ?? 0;
  const autoRefreshHint =
    deletedMessage !== null
      ? 'Auto-refresh stopped'
      : documentVisible
        ? 'Refreshes every 5s'
        : 'Auto-refresh paused while hidden';
  const truncatedNote =
    data?.truncated === true
      ? collection !== null
        ? `Showing latest ${data.records.length} of ${data.total_records} matching records`
        : `Showing latest ${data.records.length} of ${data.total_records} records`
      : null;

  const toggleRecord = (key: string) => {
    const next = new Set(expandedRecords);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    setExpandedRecords(next);
    onExpandedRecordsChange?.(next);
  };

  let body: ReactNode;
  if (deletedMessage !== null) {
    body = (
      <Alert variant="destructive">
        <AlertTitle>Session deleted</AlertTitle>
        <AlertDescription>{deletedMessage}</AlertDescription>
      </Alert>
    );
  } else if (data === null && error !== null) {
    body = (
      <div className="mx-auto flex w-full max-w-lg flex-col items-start gap-3">
        <Alert variant="destructive">
          <AlertTitle>Could not load website data</AlertTitle>
          <AlertDescription>{error}</AlertDescription>
        </Alert>
        <Button onClick={refresh} size="sm" type="button" variant="outline">
          <RetryIcon className="size-3.5" />
          Retry
        </Button>
      </div>
    );
  } else if (data === null) {
    body = (
      <div aria-busy="true" className="flex flex-col gap-3" role="status">
        <span className="sr-only">Loading website data…</span>
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-10 w-full" />
      </div>
    );
  } else {
    body = (
      <div className="flex min-w-0 flex-col gap-3">
        {error !== null && (
          <Alert variant="destructive">
            <AlertTitle>Could not refresh website data</AlertTitle>
            <AlertDescription>{error}</AlertDescription>
            <AlertAction>
              <Button
                onClick={refresh}
                size="sm"
                type="button"
                variant="outline"
              >
                Retry
              </Button>
            </AlertAction>
          </Alert>
        )}
        {records.length === 0 ? (
          <div className="mx-auto flex h-full max-w-xl items-center justify-center py-6">
            <Empty className="border-0 p-0">
              <EmptyHeader className="gap-2">
                <EmptyMedia className="mb-0" variant="icon">
                  <DatabaseIcon className="size-5" />
                </EmptyMedia>
                <EmptyTitle>No data yet</EmptyTitle>
                <EmptyDescription>
                  {collection === null
                    ? "Submissions from your published site's forms will appear here."
                    : `No records match “${collection}” yet. Submissions from the published site's forms will appear here, or choose “All collections” to see every record.`}
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          </div>
        ) : isDesktop ? (
          <DataTable
            columns={columns}
            expandedRecords={expandedRecords}
            idPrefix={idPrefix}
            onToggleRecord={toggleRecord}
            records={records}
            showCollection={showCollection}
          />
        ) : (
          <DataCards
            columns={columns}
            expandedRecords={expandedRecords}
            idPrefix={idPrefix}
            onToggleRecord={toggleRecord}
            records={records}
          />
        )}
        <p className="text-xs text-muted-foreground">
          Read-only view — website submissions are shown as safe plain text.
        </p>
      </div>
    );
  }

  return (
    <section
      aria-busy={loading || refreshing}
      aria-label="Website data"
      className="flex min-h-0 min-w-0 flex-1 flex-col"
    >
      <div className="flex flex-col gap-3 border-b border-border px-4 py-3 sm:px-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-base font-semibold">Website data</h2>
            {data && (
              <div className="flex min-w-0 flex-col gap-0.5 text-sm">
                {collection !== null ? (
                  <>
                    <p className="font-medium text-foreground">
                      {data.total_records} matching{' '}
                      {pluralWord(data.total_records, 'record')} in {collection}
                    </p>
                    <p className="text-muted-foreground">
                      {allCollectionsTotal} total across all collections
                    </p>
                  </>
                ) : (
                  <p className="text-foreground">
                    <span className="font-medium">
                      {data.total_records} matching{' '}
                      {pluralWord(data.total_records, 'record')} across all
                      collections
                    </span>
                    <span className="text-muted-foreground">
                      {' '}
                      · {pluralize(collectionCount, 'collection')}
                    </span>
                  </p>
                )}
                {truncatedNote !== null && (
                  <p className="text-xs font-medium text-foreground">
                    {truncatedNote}
                  </p>
                )}
              </div>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex min-w-0 flex-col items-end gap-0.5 text-xs text-muted-foreground">
              <p>
                {lastUpdatedAt !== null
                  ? `Last updated ${formatUpdatedTime(lastUpdatedAt)}`
                  : 'Last updated —'}
              </p>
              <p>{autoRefreshHint}</p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                aria-busy={refreshing}
                disabled={loading || refreshing || deletedMessage !== null}
                onClick={refresh}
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
              <Button
                aria-busy={csvExport.exporting}
                disabled={deletedMessage !== null || csvExport.exporting}
                onClick={csvExport.exportCurrent}
                size="sm"
                type="button"
                variant="outline"
              >
                {csvExport.exporting ? 'Exporting…' : 'Export CSV'}
              </Button>
              <Button
                aria-controls={
                  deletedMessage === null && notificationsOpen
                    ? notificationsDialogId
                    : undefined
                }
                aria-description={notificationsDescription}
                aria-expanded={deletedMessage === null && notificationsOpen}
                aria-haspopup="dialog"
                disabled={deletedMessage !== null}
                onClick={() => setNotificationsOpen(true)}
                size="sm"
                type="button"
                variant="outline"
              >
                <BellIcon className="size-3.5" />
                Notifications
                {activeNotifications.active && (
                  <span
                    aria-hidden="true"
                    className="inline-flex items-center gap-1 rounded-full bg-success/15 px-1.5 py-0.5 text-[10px] leading-none font-semibold text-success"
                    data-notifications-active-indicator="true"
                  >
                    <span className="size-1.5 rounded-full bg-success" />
                    On
                  </span>
                )}
              </Button>
            </div>
          </div>
        </div>
        {csvExport.error !== null && (
          <Alert variant="destructive">
            <AlertTitle>Could not export CSV</AlertTitle>
            <AlertDescription>{csvExport.error.message}</AlertDescription>
            <AlertAction>
              <Button
                aria-label="Retry CSV export"
                onClick={csvExport.retry}
                size="sm"
                type="button"
                variant="outline"
              >
                Retry
              </Button>
            </AlertAction>
          </Alert>
        )}
        <div className="flex min-w-0 flex-col gap-1 sm:flex-row sm:items-center sm:gap-2">
          <Label className="text-xs text-muted-foreground" htmlFor={selectId}>
            Collection
          </Label>
          <select
            className="h-9 w-full min-w-0 rounded-md border border-input bg-background px-2.5 text-sm text-foreground shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 sm:w-80"
            disabled={data === null || deletedMessage !== null}
            id={selectId}
            onChange={(event) => {
              const value = event.target.value;
              setCollection(value === '' ? null : value);
            }}
            value={collection ?? ''}
          >
            <option value="">All collections</option>
            {data?.collections.map((collectionItem) => (
              <option key={collectionItem.name} value={collectionItem.name}>
                {`${collectionItem.name} (${pluralize(
                  collectionItem.record_count,
                  'record',
                )}, ${formatBytes(collectionItem.size_bytes)})`}
              </option>
            ))}
          </select>
        </div>
      </div>
      <div className="relative min-h-0 flex-1 overflow-y-auto overscroll-y-contain px-4 py-4 sm:px-6">
        <div className="flex min-w-0 flex-col gap-4">
          {deletedMessage === null && (
            <DataStatsSummary
              error={statsError}
              loading={statsLoading}
              onRetry={retryStats}
              refreshing={refreshing}
              stats={stats}
            />
          )}
          {body}
        </div>
      </div>
      <NotificationsSection
        dialogId={notificationsDialogId}
        notification={notification}
        onClose={handleCloseNotifications}
        open={deletedMessage === null && notificationsOpen}
      />
    </section>
  );
}
