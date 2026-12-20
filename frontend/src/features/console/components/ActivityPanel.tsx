import { cn } from 'cn';
import { useId } from 'react';
import {
  type ActivityItem,
  isActivityItemExpanded,
  isActivityPanelExpanded,
  type ThinkingActivityItem,
  type ToolActivityItem,
  type TurnActivity,
} from '../chat-state';
import { AlertIcon, ChevronRightIcon, ThinkingIcon, ToolIcon } from './Icons';

const RESULT_SNIPPET_LIMIT = 120;
const ARGUMENT_PREVIEW_LIMIT = 240;

export function compactPreview(
  value: string,
  limit = RESULT_SNIPPET_LIMIT,
): string {
  const oneLine = value.replace(/\s+/g, ' ').trim();
  if (oneLine === '') return '';
  const characters = Array.from(oneLine);
  if (characters.length <= limit) return oneLine;
  return `${characters.slice(0, Math.max(1, limit - 1)).join('')}…`;
}

function activitySummary(activity: TurnActivity): string {
  const thinkingCount = activity.items.filter(
    (item) => item.kind === 'thinking',
  ).length;
  const toolCount = activity.items.filter(
    (item) => item.kind === 'tool',
  ).length;
  const parts = ['Technical details'];
  if (thinkingCount > 0) {
    parts.push(
      `${thinkingCount} thinking ${thinkingCount === 1 ? 'step' : 'steps'}`,
    );
  }
  if (toolCount > 0) {
    parts.push(`${toolCount} tool ${toolCount === 1 ? 'call' : 'calls'}`);
  }
  return parts.join(' · ');
}

function liveStatus(activity: TurnActivity): string {
  const streamingThinking = activity.items.some(
    (item) => item.kind === 'thinking' && item.status === 'streaming',
  );
  if (streamingThinking) return 'Thinking in progress';
  const runningTool = activity.items.find(
    (item) => item.kind === 'tool' && item.status === 'running',
  );
  if (runningTool && runningTool.kind === 'tool') {
    return `Running tool ${runningTool.name.trim() === '' ? 'unknown' : runningTool.name}`;
  }
  const errorCount = activity.items.filter(
    (item) => item.kind === 'tool' && item.isError,
  ).length;
  if (errorCount > 0) {
    return `${errorCount} tool ${errorCount === 1 ? 'error' : 'errors'}`;
  }
  return activity.finished ? 'Activity finished' : '';
}

export function ActivityPanel({
  activity,
  onTogglePanel,
  onToggleItem,
}: {
  activity: TurnActivity;
  onTogglePanel: () => void;
  onToggleItem: (itemId: string) => void;
}) {
  const baseId = useId();
  const panelId = `${baseId}-activity-panel`;
  const expanded = isActivityPanelExpanded(activity);
  const summary = activitySummary(activity);
  const status = liveStatus(activity);

  return (
    <section
      aria-label="Technical details"
      className="w-full min-w-0 rounded-xl border border-border bg-card/60 text-sm text-card-foreground shadow-xs"
    >
      <button
        aria-controls={panelId}
        aria-expanded={expanded}
        className="flex w-full min-w-0 items-center gap-2 rounded-xl px-3 py-2 text-left text-xs outline-none hover:bg-muted/50 focus-visible:ring-3 focus-visible:ring-ring/50 sm:text-sm"
        onClick={onTogglePanel}
        type="button"
      >
        <ChevronRightIcon
          className={cn(
            'size-4 shrink-0 text-muted-foreground transition-transform',
            expanded && 'rotate-90',
          )}
        />
        <span className="min-w-0 flex-1 leading-snug wrap-break-word">
          <span className="font-semibold text-foreground">{summary}</span>
          <span aria-hidden="true"> · </span>
          <span className="text-muted-foreground">
            {expanded ? 'Collapse' : 'Expand'}
          </span>
        </span>
      </button>
      <span aria-live="polite" className="sr-only" role="status">
        {status}
      </span>
      {activity.truncated && (
        <p className="px-3 pb-2 text-[11px] leading-snug text-muted-foreground sm:text-xs">
          Activity truncated — some details were omitted.
        </p>
      )}
      <div
        className="border-t border-border/70 px-3 py-2"
        hidden={!expanded}
        id={panelId}
      >
        <ol
          aria-label="Thinking and tool activity"
          className="flex min-w-0 flex-col gap-1.5"
        >
          {activity.items.map((item) => (
            <ActivityItemRow
              item={item}
              key={item.id}
              onToggle={() => onToggleItem(item.id)}
            />
          ))}
        </ol>
      </div>
    </section>
  );
}

function ActivityItemRow({
  item,
  onToggle,
}: {
  item: ActivityItem;
  onToggle: () => void;
}) {
  return item.kind === 'thinking' ? (
    <ThinkingRow item={item} onToggle={onToggle} />
  ) : (
    <ToolRow item={item} onToggle={onToggle} />
  );
}

function ThinkingRow({
  item,
  onToggle,
}: {
  item: ThinkingActivityItem;
  onToggle: () => void;
}) {
  const contentId = useId();
  const expanded = isActivityItemExpanded(item);
  const streaming = item.status === 'streaming';
  return (
    <li className="min-w-0 rounded-lg border border-border/60 bg-background/60">
      <button
        aria-controls={contentId}
        aria-expanded={expanded}
        className="flex w-full min-w-0 items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs outline-none hover:bg-muted/50 focus-visible:ring-3 focus-visible:ring-ring/50 sm:text-sm"
        onClick={onToggle}
        type="button"
      >
        <ChevronRightIcon
          className={cn(
            'size-3.5 shrink-0 text-muted-foreground transition-transform',
            expanded && 'rotate-90',
          )}
        />
        <ThinkingIcon className="size-3.5 shrink-0 text-info" />
        <span className="shrink-0 font-medium">Thinking</span>
        <span className="sr-only"> (step {item.step})</span>
        {streaming && (
          <span
            className="inline-flex shrink-0 items-center gap-1 text-[11px] font-medium text-info sm:text-xs"
            role="status"
          >
            <span
              aria-hidden="true"
              className="size-1.5 rounded-full bg-info motion-safe:animate-pulse"
            />
            Streaming
          </span>
        )}
        <span className="ml-auto shrink-0 text-xs text-muted-foreground">
          {expanded ? 'Collapse' : 'Expand'}
        </span>
      </button>
      <div
        className="px-2.5 pb-2 pl-8 text-xs sm:text-sm"
        hidden={!expanded}
        id={contentId}
      >
        <p className="leading-relaxed wrap-break-word whitespace-pre-wrap text-foreground/90">
          {item.text || (streaming ? '…' : 'No thinking text was streamed.')}
          {streaming && (
            <span
              aria-hidden="true"
              className="ml-0.5 inline-block h-3 w-1 translate-y-0.5 rounded-xs bg-info motion-safe:animate-pulse"
            />
          )}
        </p>
      </div>
    </li>
  );
}

function ToolRow({
  item,
  onToggle,
}: {
  item: ToolActivityItem;
  onToggle: () => void;
}) {
  const contentId = useId();
  const expanded = isActivityItemExpanded(item);
  const running = item.status === 'running';
  const truncated = item.status === 'truncated';
  const isError = item.isError || item.status === 'error';
  const displayName = item.name.trim() === '' ? 'unknown' : item.name;
  const statusLabel = running
    ? 'Running'
    : isError
      ? 'Error'
      : truncated
        ? 'Activity truncated'
        : 'Completed';
  const summaryPreview = compactPreview(item.summary);
  const argumentsPreview = compactPreview(
    item.arguments,
    ARGUMENT_PREVIEW_LIMIT,
  );
  return (
    <li
      className={cn(
        'min-w-0 rounded-lg border bg-background/60',
        isError ? 'border-destructive/40' : 'border-border/60',
      )}
    >
      <button
        aria-controls={contentId}
        aria-expanded={expanded}
        className="flex w-full min-w-0 items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs outline-none hover:bg-muted/50 focus-visible:ring-3 focus-visible:ring-ring/50 sm:text-sm"
        onClick={onToggle}
        type="button"
      >
        <ChevronRightIcon
          className={cn(
            'size-3.5 shrink-0 text-muted-foreground transition-transform',
            expanded && 'rotate-90',
          )}
        />
        {isError ? (
          <AlertIcon className="size-3.5 shrink-0 text-destructive" />
        ) : (
          <ToolIcon className="size-3.5 shrink-0 text-muted-foreground" />
        )}
        <span className="flex min-w-0 flex-1 items-center gap-1.5">
          <span
            className={cn(
              'max-w-[45%] shrink-0 truncate font-medium',
              isError && 'text-destructive',
            )}
          >
            {displayName}
          </span>
          <span
            className={cn(
              'inline-flex shrink-0 items-center gap-1 rounded-full px-1.5 py-0.5 text-[11px] font-medium',
              running && 'bg-info/10 text-info',
              !running &&
                !isError &&
                !truncated &&
                'bg-success/15 text-foreground',
              truncated && 'bg-muted text-muted-foreground',
              isError && 'bg-destructive/10 text-destructive',
            )}
          >
            {running && (
              <span
                aria-hidden="true"
                className="size-1.5 rounded-full bg-info motion-safe:animate-pulse"
              />
            )}
            {statusLabel}
          </span>
          {!running && !truncated && summaryPreview !== '' && (
            <span
              className={cn(
                'min-w-0 flex-1 truncate text-xs',
                isError ? 'text-destructive/90' : 'text-muted-foreground',
              )}
            >
              {summaryPreview}
            </span>
          )}
          {(running || truncated) && argumentsPreview !== '' && (
            <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">
              {argumentsPreview}
            </span>
          )}
        </span>
        <span className="shrink-0 text-xs text-muted-foreground">
          {expanded ? 'Collapse' : 'Expand'}
        </span>
      </button>
      <div
        className="flex min-w-0 flex-col gap-1.5 px-2.5 pb-2 pl-8 text-xs sm:text-sm"
        hidden={!expanded}
        id={contentId}
      >
        {argumentsPreview !== '' && (
          <div className="min-w-0">
            <span className="text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
              Arguments
            </span>
            <code className="mt-0.5 block max-h-32 overflow-y-auto overscroll-y-contain rounded-md bg-muted/60 px-2 py-1 font-mono text-xs leading-relaxed wrap-break-word whitespace-pre-wrap text-foreground/90">
              {argumentsPreview}
            </code>
          </div>
        )}
        {!running && !truncated && (
          <div className="min-w-0">
            <span className="text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
              Result
            </span>
            <p
              className={cn(
                'mt-0.5 leading-relaxed wrap-break-word whitespace-pre-wrap',
                isError ? 'text-destructive' : 'text-foreground/90',
              )}
            >
              {item.summary.trim() === ''
                ? 'No result summary was provided.'
                : item.summary}
            </p>
          </div>
        )}
        {truncated && (
          <p className="text-xs leading-relaxed text-muted-foreground">
            The matching tool result was omitted by the activity cap.
          </p>
        )}
        {!running && item.callId !== '' && (
          <p className="text-[11px] wrap-break-word text-muted-foreground">
            Call ID: {item.callId}
          </p>
        )}
      </div>
    </li>
  );
}
