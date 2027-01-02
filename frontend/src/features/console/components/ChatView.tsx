import { cn } from 'cn';
import {
  Fragment,
  type KeyboardEvent as ReactKeyboardEvent,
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
import { Skeleton } from '@/UI/Base/skeleton';
import type { SessionRouteConfig } from '../admin-types';
import { consoleApi } from '../api';
import {
  type ChatState,
  type ProgressCardModel,
  pendingPlan,
  progressCardsForState,
  type TurnActivity,
} from '../chat-state';
import {
  describeConsoleError,
  isAbortError,
  isUnauthorizedError,
} from '../errors';
import { classifyMediaFileForIntake } from '../image-processing';
import { hasUnpublishedSiteChanges } from '../published-url';
import { limitRouteConfig } from '../route-config';
import type { StarterTemplate } from '../starter-templates';
import {
  readTechnicalDetailsPreference,
  writeTechnicalDetailsPreference,
} from '../technical-details-preference';
import {
  type ConsoleTab,
  type DeleteProgress,
  isDeletionStatus,
  type MediaAsset,
  type Message,
  messageTurnId,
  type Plan,
  type Session,
  type SessionStatus,
} from '../types';
import { useSessionAssets } from '../useSessionAssets';
import { useSessionChat } from '../useSessionChat';
import { ActivityPanel } from './ActivityPanel';
import { AssetPreviewModal } from './AssetPreviewModal';
import { AssetsPanel } from './AssetsPanel';
import { ChatMessage, StreamingMessage } from './ChatMessage';
import { Composer, type ComposerProcessingAttachment } from './Composer';
import { DataPanel } from './DataPanel';
import {
  ChatIcon,
  CloseIcon,
  DatabaseIcon,
  DownloadIcon,
  EyeIcon,
  GlobeIcon,
  ImageIcon,
  RetryIcon,
  SparkleIcon,
  TrashIcon,
  UploadIcon,
} from './Icons';
import { ImageBatchQueueModal } from './ImageBatchQueueModal';
import { ImageCropResizeModal } from './ImageCropResizeModal';
import { PlanCard } from './PlanCard';
import { ProgressCard } from './ProgressCard';
import { PublishPanel } from './PublishPanel';
import { SiteConfigPanel } from './SiteConfigPanel';
import { SitePreviewPane } from './SitePreviewPane';
import { StarterTemplateGrid } from './StarterTemplateGrid';
import { ConnectionBadge, SessionStatusBadge } from './StatusBadge';
import { TechnicalDetailsSwitch } from './TechnicalDetailsSwitch';

type ChatViewProps = {
  sessionId: string;
  titleFallback?: string;
  creating?: boolean;
  deletionResetToken?: number;
  initialState?: ChatState | null;
  onStateChange?: (sessionId: string, state: ChatState) => void;
  onSessionSnapshot: (session: Session) => void;
  onStatus: (sessionId: string, status: SessionStatus) => void;
  onPublished: (
    sessionId: string,
    publishedUrl: string,
    publishedAt: string,
  ) => void;
  onDeleteProgress?: (
    sessionId: string,
    progress: DeleteProgress | null,
  ) => void;
  onSessionDeleted?: (sessionId: string) => void;
  onDeleteSession: (session: Session) => void;
  onNewSession?: () => void;
  onTurnFinished?: (sessionId: string) => void;
  initialPrompt?: string | null;
  onInitialPromptConsumed?: (sessionId: string) => void;
  activeTab: ConsoleTab;
  onTabChange: (tab: ConsoleTab) => void;
};

const DESKTOP_CONSOLE_TAB_ORDER: readonly ConsoleTab[] = [
  'chat',
  'assets',
  'data',
  'site-config',
];

const MOBILE_CONSOLE_TAB_ORDER: readonly ConsoleTab[] = [
  'chat',
  'assets',
  'data',
  'site-config',
  'preview',
];

const WIDE_DESKTOP_MEDIA_QUERY = '(min-width: 1024px)';

function viewportMatchesWideDesktop(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia(WIDE_DESKTOP_MEDIA_QUERY).matches
  );
}

function useIsWideDesktop(): boolean {
  const [isWideDesktop, setIsWideDesktop] = useState(
    viewportMatchesWideDesktop,
  );

  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const media = window.matchMedia(WIDE_DESKTOP_MEDIA_QUERY);
    const update = () =>
      setIsWideDesktop((current) =>
        current === media.matches ? current : media.matches,
      );
    update();
    window.addEventListener('resize', update);
    if (typeof media.addEventListener === 'function') {
      media.addEventListener('change', update);
      return () => {
        media.removeEventListener('change', update);
        window.removeEventListener('resize', update);
      };
    }
    media.addListener(update);
    return () => {
      media.removeListener(update);
      window.removeEventListener('resize', update);
    };
  }, []);

  return isWideDesktop;
}

function formatTabCount(count: number): string {
  return count > 999 ? '999+' : String(count);
}

const OBJECT_URL_REVOKE_DELAY_MS = 750;

const statusBannerConfig: Record<
  Exclude<SessionStatus, 'failed' | 'delete_failed'>,
  { text: string; className: string; dotClass: string }
> = {
  idle: {
    text: 'Ready for your next message.',
    className: 'border-border bg-muted/40 text-muted-foreground',
    dotClass: 'bg-success',
  },
  queued: {
    text: 'Queued — waiting for a free generation slot.',
    className: 'border-warning/30 bg-warning/10 text-foreground',
    dotClass: 'bg-warning',
  },
  generating: {
    text: 'Generating — Aether is building your site.',
    className: 'border-info/30 bg-info/10 text-foreground',
    dotClass: 'bg-info',
  },
  awaiting_plan: {
    text: 'Plan ready — approve the plan to start implementation. Approve the plan first before publishing.',
    className: 'border-primary/30 bg-primary/5 text-foreground',
    dotClass: 'bg-primary',
  },
  publishing: {
    text: 'Publishing — building and uploading your site.',
    className: 'border-primary/20 bg-primary/5 text-foreground',
    dotClass: 'bg-primary',
  },
  deleting: {
    text: 'Deleting — taking the site offline and cleaning up files.',
    className: 'border-warning/30 bg-warning/10 text-foreground',
    dotClass: 'bg-warning',
  },
  delete_ready: {
    text: 'Cleanup complete — ready for final deletion.',
    className: 'border-success/30 bg-success/5 text-foreground',
    dotClass: 'bg-success',
  },
};

interface TurnRenderGroup {
  key: string;
  turnId: string | null;
  anchorIndex: number;
  order: number;
  userMessages: Message[];
  assistantMessages: Message[];
  progressCards: ProgressCardModel[];
  plan: Plan | null;
  activity: TurnActivity | null;
  streamingText: string;
}

type PendingMediaEditorState =
  | {
      id: number;
      kind: 'single';
      sessionId: string;
      source: 'assets' | 'composer';
      file: File;
    }
  | {
      id: number;
      kind: 'batch';
      sessionId: string;
      source: 'assets' | 'composer';
      files: File[];
    };

function LoadingChat({ titleFallback }: { titleFallback?: string }) {
  return (
    <section
      aria-busy="true"
      aria-label="Session chat"
      className="flex min-h-0 flex-1 flex-col"
    >
      <header className="flex items-center justify-between gap-2 border-b border-border px-4 py-3 sm:px-6">
        <div className="flex min-w-0 items-center gap-2">
          {titleFallback ? (
            <h1 className="truncate text-base font-semibold">
              {titleFallback}
            </h1>
          ) : (
            <Skeleton className="h-5 w-40" />
          )}
          <Skeleton className="h-5 w-14 rounded-full" />
        </div>
        <Skeleton className="h-5 w-20" />
      </header>
      <div
        aria-live="polite"
        className="relative min-h-0 flex-1 overflow-y-auto overscroll-y-contain px-4 py-6 sm:px-6"
        role="status"
      >
        <span className="sr-only">Loading session…</span>
        <div className="mx-auto flex max-w-3xl flex-col gap-4">
          <Skeleton className="h-12 w-2/3 self-end rounded-2xl" />
          <Skeleton className="h-24 w-3/4 rounded-2xl" />
          <Skeleton className="h-12 w-1/2 self-end rounded-2xl" />
        </div>
      </div>
    </section>
  );
}

export function ChatView({
  sessionId,
  titleFallback,
  creating = false,
  deletionResetToken = 0,
  initialState = null,
  onStateChange,
  onSessionSnapshot,
  onStatus,
  onPublished,
  onDeleteProgress,
  onSessionDeleted,
  onDeleteSession,
  onNewSession,
  onTurnFinished,
  initialPrompt = null,
  onInitialPromptConsumed,
  activeTab,
  onTabChange,
}: ChatViewProps) {
  const assetCallbacksRef = useRef<{
    onAssetUpdated?: (incomingSessionId: string, asset: MediaAsset) => void;
    onAssetDeleted?: (incomingSessionId: string, assetId: string) => void;
    onSocketReady?: (incomingSessionId: string, isReconnect: boolean) => void;
  }>({});

  const {
    state,
    streamingText,
    composerDisabled,
    cancelDisabled,
    isTurnActive,
    showPublish,
    publishDisabled,
    approvePlan,
    sendMessage,
    cancelTurn,
    publish,
    retry,
    clearActionError,
    toggleActivityPanel,
    toggleActivityItem,
  } = useSessionChat({
    deletionResetToken,
    initialState,
    onAssetDeleted: useCallback((incomingId: string, assetId: string) => {
      assetCallbacksRef.current.onAssetDeleted?.(incomingId, assetId);
    }, []),
    onAssetUpdated: useCallback((incomingId: string, asset: MediaAsset) => {
      assetCallbacksRef.current.onAssetUpdated?.(incomingId, asset);
    }, []),
    onDeleteProgress,
    onPublished,
    onSessionDeleted,
    onSessionSnapshot,
    onSocketReady: useCallback((incomingId: string, isReconnect: boolean) => {
      assetCallbacksRef.current.onSocketReady?.(incomingId, isReconnect);
    }, []),
    onStateChange,
    onStatus,
    onTurnFinished,
    sessionId,
  });

  const sessionReady =
    state.session !== null &&
    !state.sessionDeleted &&
    state.fatalError === null;
  const sessionInDeletion = isDeletionStatus(state.session?.status);

  const sessionAssets = useSessionAssets({
    sessionId,
    enabled: sessionReady,
    disabled: sessionInDeletion,
  });

  useEffect(() => {
    assetCallbacksRef.current = {
      onAssetUpdated: sessionAssets.handleAssetUpdated,
      onAssetDeleted: sessionAssets.handleAssetDeleted,
      onSocketReady: sessionAssets.handleSocketReady,
    };
  }, [
    sessionAssets.handleAssetDeleted,
    sessionAssets.handleAssetUpdated,
    sessionAssets.handleSocketReady,
  ]);

  const [showTechnicalDetails, setShowTechnicalDetails] = useState(
    readTechnicalDetailsPreference,
  );
  const toggleTechnicalDetails = useCallback(() => {
    setShowTechnicalDetails((current) => {
      const next = !current;
      writeTechnicalDetailsPreference(next);
      return next;
    });
  }, []);

  const [modifyHint, setModifyHint] = useState(false);
  const [composerDraft, setComposerDraft] = useState('');
  const [attachedAssets, setAttachedAssets] = useState<MediaAsset[]>([]);
  const [chatPreviewAssetId, setChatPreviewAssetId] = useState<string | null>(
    null,
  );
  const [dataCountState, setDataCountState] = useState<{
    sessionId: string;
    count: number;
  } | null>(null);
  const [pendingFocusComposer, setPendingFocusComposer] = useState(false);
  const [composerProcessingIds, setComposerProcessingIds] = useState<
    ComposerProcessingAttachment[]
  >([]);
  const [pendingMediaEditor, setPendingMediaEditor] =
    useState<PendingMediaEditorState | null>(null);
  const mediaIntakeGenerationRef = useRef(0);
  const mediaEditorSeqRef = useRef(0);
  const sessionStatusRef = useRef<SessionStatus | undefined>(
    state.session?.status,
  );
  const [dataCollection, setDataCollection] = useState<string | null>(null);
  const [dataExpandedRecords, setDataExpandedRecords] = useState<Set<string>>(
    () => new Set(),
  );
  const isWideDesktop = useIsWideDesktop();
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewReloadNonce, setPreviewReloadNonce] = useState(1);
  const [routeConfig, setRouteConfig] = useState<SessionRouteConfig | null>(
    null,
  );
  const previewUserCollapsedRef = useRef(false);
  const prevPublishSeqRef = useRef(state.publishSeq);
  const composerTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const chatTabRef = useRef<HTMLButtonElement | null>(null);
  const assetsTabRef = useRef<HTMLButtonElement | null>(null);
  const dataTabRef = useRef<HTMLButtonElement | null>(null);
  const siteConfigTabRef = useRef<HTMLButtonElement | null>(null);
  const previewTabRef = useRef<HTMLButtonElement | null>(null);

  const [renaming, setRenaming] = useState(false);
  const [titleDraft, setTitleDraft] = useState('');
  const [renamePending, setRenamePending] = useState(false);
  const [renameError, setRenameError] = useState<string | null>(null);
  const [titleOverride, setTitleOverride] = useState<{
    sessionId: string;
    baseTitle: string;
    title: string;
  } | null>(null);
  const [exportingTranscript, setExportingTranscript] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [shouldFocusRename, setShouldFocusRename] = useState(false);
  const titleInputId = useId();
  const renameInputRef = useRef<HTMLInputElement | null>(null);
  const renameButtonRef = useRef<HTMLButtonElement | null>(null);
  const renameAbortRef = useRef<AbortController | null>(null);
  const renamePendingRef = useRef(false);
  const exportAbortRef = useRef<AbortController | null>(null);
  const exportPendingRef = useRef(false);
  const mountedRef = useRef(true);
  const pendingUrlsRef = useRef<Map<ReturnType<typeof setTimeout>, string>>(
    new Map(),
  );
  const lastSessionIdRef = useRef(sessionId);

  const revokePendingUrls = useCallback(() => {
    for (const [timer, objectUrl] of pendingUrlsRef.current) {
      clearTimeout(timer);
      try {
        URL.revokeObjectURL(objectUrl);
      } catch {
        // Ignore environments without object URL support.
      }
    }
    pendingUrlsRef.current.clear();
  }, []);

  const triggerDownload = useCallback((blob: Blob, filename: string) => {
    const objectUrl = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.rel = 'noopener';
    anchor.style.display = 'none';
    let clicked = false;
    document.body.appendChild(anchor);
    try {
      anchor.click();
      clicked = true;
    } finally {
      anchor.remove();
      if (!clicked) {
        try {
          URL.revokeObjectURL(objectUrl);
        } catch {
          // Ignore environments without object URL support.
        }
      }
    }
    if (clicked) {
      const timer = setTimeout(() => {
        pendingUrlsRef.current.delete(timer);
        try {
          URL.revokeObjectURL(objectUrl);
        } catch {
          // Ignore environments without object URL support.
        }
      }, OBJECT_URL_REVOKE_DELAY_MS);
      pendingUrlsRef.current.set(timer, objectUrl);
    }
  }, []);

  const handleTabKeyDown = useCallback(
    (event: ReactKeyboardEvent<HTMLButtonElement>, current: ConsoleTab) => {
      const tabOrder = isWideDesktop
        ? DESKTOP_CONSOLE_TAB_ORDER
        : MOBILE_CONSOLE_TAB_ORDER;
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        onTabChange(current);
        return;
      }
      let next: ConsoleTab | null = null;
      if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
        const currentIndex = tabOrder.indexOf(current);
        const delta = event.key === 'ArrowRight' ? 1 : -1;
        const nextIndex =
          (currentIndex + delta + tabOrder.length) % tabOrder.length;
        next = tabOrder[nextIndex] ?? null;
      } else if (event.key === 'Home') {
        next = tabOrder[0] ?? 'chat';
      } else if (event.key === 'End') {
        next = tabOrder[tabOrder.length - 1] ?? 'site-config';
      }
      if (next === null) return;
      event.preventDefault();
      onTabChange(next);
      const target =
        next === 'chat'
          ? chatTabRef.current
          : next === 'assets'
            ? assetsTabRef.current
            : next === 'data'
              ? dataTabRef.current
              : next === 'site-config'
                ? siteConfigTabRef.current
                : previewTabRef.current;
      target?.focus();
    },
    [isWideDesktop, onTabChange],
  );
  const session = state.session;
  const status = session?.status;

  useEffect(() => {
    sessionStatusRef.current = status;
  }, [status]);
  const sessionTitle = session
    ? titleOverride?.sessionId === session.id &&
      session.title === titleOverride.baseTitle
      ? titleOverride.title
      : session.title
    : '';
  const messageCount = state.messages.length;
  const progressCards = progressCardsForState(state);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      renameAbortRef.current?.abort();
      renameAbortRef.current = null;
      renamePendingRef.current = false;
      exportAbortRef.current?.abort();
      exportAbortRef.current = null;
      exportPendingRef.current = false;
      revokePendingUrls();
    };
  }, [revokePendingUrls]);

  useEffect(() => {
    if (lastSessionIdRef.current === sessionId) return;
    lastSessionIdRef.current = sessionId;
    renameAbortRef.current?.abort();
    renameAbortRef.current = null;
    renamePendingRef.current = false;
    exportAbortRef.current?.abort();
    exportAbortRef.current = null;
    exportPendingRef.current = false;
    setRenaming(false);
    setTitleDraft('');
    setRenamePending(false);
    setRenameError(null);
    setTitleOverride(null);
    setExportingTranscript(false);
    setExportError(null);
    setShouldFocusRename(false);
    setComposerDraft('');
    setAttachedAssets([]);
    setChatPreviewAssetId(null);
    setDataCountState(null);
    setPendingFocusComposer(false);
    setComposerProcessingIds([]);
    mediaIntakeGenerationRef.current += 1;
    setPendingMediaEditor(null);
    setRouteConfig(null);
    setPreviewOpen(false);
    setPreviewReloadNonce(1);
    previewUserCollapsedRef.current = false;
    prevPublishSeqRef.current = state.publishSeq;
    revokePendingUrls();
  }, [sessionId, revokePendingUrls, state.publishSeq]);

  useEffect(() => {
    if (isWideDesktop && activeTab === 'preview') {
      onTabChange('chat');
      setPreviewOpen(true);
    }
  }, [activeTab, isWideDesktop, onTabChange]);

  useEffect(() => {
    if (state.publishSeq <= prevPublishSeqRef.current) return;
    prevPublishSeqRef.current = state.publishSeq;
    setPreviewReloadNonce((nonce) => nonce + 1);
    if (isWideDesktop && !previewUserCollapsedRef.current && !previewOpen) {
      setPreviewOpen(true);
    }
  }, [isWideDesktop, previewOpen, state.publishSeq]);

  const publishedUrlValue = session?.published_url ?? null;
  const publishedAtValue = session?.published_at ?? null;

  useEffect(() => {
    if (!sessionReady || sessionInDeletion) return;
    const targetSessionId = sessionId;
    const controller = new AbortController();
    void consoleApi
      .getSessionDataStats(targetSessionId, controller.signal)
      .then((stats) => {
        if (
          controller.signal.aborted ||
          !mountedRef.current ||
          lastSessionIdRef.current !== targetSessionId
        ) {
          return;
        }
        setDataCountState({
          sessionId: targetSessionId,
          count: stats.total_records,
        });
      })
      .catch(() => {
        // Best-effort badge count fetch; never blocks chat or shows error banners.
      });
    return () => {
      controller.abort();
    };
  }, [sessionId, sessionInDeletion, sessionReady]);

  const handleDataTotalRecordsChange = useCallback(
    (count: number) => {
      setDataCountState((current) =>
        current?.sessionId === sessionId && current.count === count
          ? current
          : { sessionId, count },
      );
    },
    [sessionId],
  );
  // biome-ignore lint/correctness/useExhaustiveDependencies: re-fetch route config whenever a publish finishes (publishedAtValue changes)
  useEffect(() => {
    if (!sessionReady || publishedUrlValue === null || sessionInDeletion) {
      setRouteConfig(null);
      return;
    }
    const controller = new AbortController();
    void consoleApi
      .getSessionConfig(sessionId, controller.signal)
      .then((fetched) => {
        if (controller.signal.aborted || !mountedRef.current) return;
        setRouteConfig(limitRouteConfig(fetched).config);
      })
      .catch(() => {
        // Best-effort custom slug resolution: fall back cleanly to session.published_url.
      });
    return () => {
      controller.abort();
    };
  }, [
    publishedAtValue,
    publishedUrlValue,
    sessionId,
    sessionInDeletion,
    sessionReady,
  ]);

  const handleTogglePreview = useCallback(() => {
    setPreviewOpen((open) => {
      const next = !open;
      previewUserCollapsedRef.current = !next;
      return next;
    });
  }, []);

  const handleClosePreview = useCallback(() => {
    previewUserCollapsedRef.current = true;
    setPreviewOpen(false);
  }, []);

  const handlePreviewPublish = useCallback(() => {
    void publish();
  }, [publish]);

  const hasUnpublishedChanges = useMemo(
    () =>
      hasUnpublishedSiteChanges({
        session: state.session,
        messages: state.messages,
        turnMeta: state.turnMeta,
        completedTurnAfterPublish: state.completedTurnAfterPublish,
      }),
    [
      state.completedTurnAfterPublish,
      state.messages,
      state.session,
      state.turnMeta,
    ],
  );

  const hasBuildableSite = useMemo(
    () =>
      state.session?.published_url !== null ||
      state.messages.some((message) => message.role === 'assistant'),
    [state.messages, state.session?.published_url],
  );

  useEffect(() => {
    if (!renaming) return;
    const input = renameInputRef.current;
    if (!input) return;
    input.focus();
    const end = input.value.length;
    try {
      input.setSelectionRange(end, end);
    } catch {
      // setSelectionRange may be unavailable in minimal environments.
    }
  }, [renaming]);

  useEffect(() => {
    if (!titleOverride) return;
    if (
      session?.id !== titleOverride.sessionId ||
      session.title !== titleOverride.baseTitle
    ) {
      setTitleOverride(null);
    }
  }, [session, titleOverride]);

  useEffect(() => {
    if (isDeletionStatus(status)) {
      renameAbortRef.current?.abort();
      renameAbortRef.current = null;
      renamePendingRef.current = false;
      setRenaming(false);
      setRenamePending(false);
      setRenameError(null);
      setTitleDraft('');
      mediaIntakeGenerationRef.current += 1;
      setPendingMediaEditor(null);
    }
  }, [status]);

  useEffect(() => {
    if (renaming || !shouldFocusRename) return;
    setShouldFocusRename(false);
    renameButtonRef.current?.focus();
  }, [renaming, shouldFocusRename]);

  const activityScrollKey = Object.values(state.activitiesByTurn)
    .map(
      (activity) =>
        `${activity.turnId}:${activity.finished ? 1 : 0}:${
          activity.truncated ? 1 : 0
        }:${activity.items
          .map((item) =>
            item.kind === 'thinking'
              ? `t${item.step}:${item.status}:${item.text.length}`
              : `u${item.id}:${item.status}:${item.arguments.length}:${item.summary.length}`,
          )
          .join(',')}`,
    )
    .join('|');
  const planScrollKey = Object.values(state.turnMeta)
    .map(
      (meta) =>
        `${meta.plan?.plan_id ?? ''}:${meta.plan?.status ?? ''}:${
          meta.status ?? ''
        }`,
    )
    .join('|');
  const progressScrollKey = progressCards
    .map((card) =>
      card.progress
        ? `${card.key}:${card.progress.status}:${card.progress.stage}:${card.progress.title}:${card.progress.detail ?? ''}:${card.progress.plan
            .map((item) => `${item.id}:${item.status}:${item.label}`)
            .join(',')}`
        : `${card.key}:${card.placeholder ?? ''}`,
    )
    .join('|');

  // biome-ignore lint/correctness/useExhaustiveDependencies: scroll to the newest message when history, status, streaming, activity, plan or progress changes
  useEffect(() => {
    const element = scrollRef.current;
    if (!element) return;
    element.scrollTop = element.scrollHeight;
  }, [
    messageCount,
    status,
    streamingText,
    activityScrollKey,
    planScrollKey,
    progressScrollKey,
    state.planApprovePending,
  ]);

  useEffect(() => {
    if (status !== 'awaiting_plan') setModifyHint(false);
  }, [status]);

  useEffect(() => {
    if (
      initialPrompt === null ||
      initialPrompt === undefined ||
      initialPrompt.trim() === ''
    ) {
      return;
    }
    if (
      isTurnActive ||
      state.pendingSend ||
      isDeletionStatus(status) ||
      state.messages.length > 0
    ) {
      onInitialPromptConsumed?.(sessionId);
      return;
    }
    setComposerDraft(initialPrompt);
    setPendingFocusComposer(true);
    onInitialPromptConsumed?.(sessionId);
  }, [
    initialPrompt,
    isTurnActive,
    onInitialPromptConsumed,
    sessionId,
    state.messages.length,
    state.pendingSend,
    status,
  ]);

  useEffect(() => {
    if (!pendingFocusComposer || activeTab !== 'chat') return;
    if (!session || composerDisabled) return;
    const element = composerTextareaRef.current;
    if (!element || element.disabled) return;
    setPendingFocusComposer(false);
    element.focus();
    const end = element.value.length;
    try {
      element.setSelectionRange(end, end);
      element.scrollIntoView({ block: 'center' });
    } catch {
      // Minimal environments may omit selection/scroll APIs.
    }
  }, [activeTab, composerDisabled, pendingFocusComposer, session]);

  useEffect(() => {
    if (composerProcessingIds.length === 0) return;
    setComposerProcessingIds((current) =>
      current.filter((item) => {
        const asset = sessionAssets.assets.find((a) => a.id === item.assetId);
        return asset !== undefined && asset.status === 'processing';
      }),
    );
  }, [composerProcessingIds.length, sessionAssets.assets]);

  const currentSessionAssets = useMemo(
    () =>
      sessionAssets.assets.filter(
        (asset) =>
          asset.session_id === sessionId &&
          asset.status !== 'deleted' &&
          asset.status !== 'deleting',
      ),
    [sessionAssets.assets, sessionId],
  );

  const assetsById = useMemo(
    () => new Map(currentSessionAssets.map((asset) => [asset.id, asset])),
    [currentSessionAssets],
  );

  const resolvedAttachedAssets = useMemo(
    () =>
      attachedAssets
        .filter((item) => item.session_id === sessionId)
        .map((item) => assetsById.get(item.id) ?? item)
        .filter((item) => item.status === 'ready'),
    [assetsById, attachedAssets, sessionId],
  );

  const assetsCount = currentSessionAssets.length;
  const dataCount =
    dataCountState?.sessionId === sessionId ? dataCountState.count : 0;

  const chatPreviewAsset = useMemo(() => {
    if (chatPreviewAssetId === null) return null;
    const found = assetsById.get(chatPreviewAssetId);
    return found && found.status === 'ready' ? found : null;
  }, [assetsById, chatPreviewAssetId]);

  const handlePreviewChatAsset = useCallback((asset: MediaAsset) => {
    if (asset.status !== 'ready') return;
    setChatPreviewAssetId(asset.id);
  }, []);

  const handleCloseChatPreview = useCallback(() => {
    setChatPreviewAssetId(null);
  }, []);

  const pruneDeletedAsset = useCallback((assetId: string) => {
    setAttachedAssets((current) =>
      current.filter((item) => item.id !== assetId),
    );
    setChatPreviewAssetId((current) => (current === assetId ? null : current));
  }, []);

  useEffect(() => {
    if (attachedAssets.length === 0) return;
    const activeIds = new Set(currentSessionAssets.map((asset) => asset.id));
    if (sessionAssets.loading) return;
    setAttachedAssets((current) => {
      const next = current.filter((item) => {
        if (item.session_id !== sessionId) return false;
        const live = assetsById.get(item.id);
        if (live) return live.status === 'ready';
        return activeIds.has(item.id);
      });
      return next.length === current.length ? current : next;
    });
  }, [
    assetsById,
    attachedAssets.length,
    currentSessionAssets,
    sessionAssets.loading,
    sessionId,
  ]);

  const attachAssetToComposer = useCallback((asset: MediaAsset) => {
    if (
      asset.status !== 'ready' ||
      asset.session_id !== lastSessionIdRef.current
    ) {
      return;
    }
    setAttachedAssets((current) =>
      current.some((item) => item.id === asset.id)
        ? current
        : [...current, asset],
    );
  }, []);

  const handleToggleComposerAsset = useCallback((asset: MediaAsset) => {
    if (
      asset.status !== 'ready' ||
      asset.session_id !== lastSessionIdRef.current
    ) {
      return;
    }
    setAttachedAssets((current) =>
      current.some((item) => item.id === asset.id)
        ? current.filter((item) => item.id !== asset.id)
        : [...current, asset],
    );
  }, []);

  const handleRemoveComposerAsset = useCallback((assetId: string) => {
    setAttachedAssets((current) =>
      current.filter((item) => item.id !== assetId),
    );
  }, []);

  const handleDeleteAsset = useCallback(
    async (assetId: string) => {
      const result = await sessionAssets.deleteAsset(assetId);
      pruneDeletedAsset(assetId);
      return result;
    },
    [pruneDeletedAsset, sessionAssets],
  );

  const handleUseAssetInChat = useCallback(
    (asset: MediaAsset) => {
      attachAssetToComposer(asset);
      if (activeTab !== 'chat') {
        onTabChange('chat');
      }
      setPendingFocusComposer(true);
    },
    [activeTab, attachAssetToComposer, onTabChange],
  );

  const uploadPreparedFiles = useCallback(
    (files: readonly File[], source: 'assets' | 'composer') => {
      if (files.length === 0 || isDeletionStatus(sessionStatusRef.current)) {
        return;
      }
      if (source === 'assets') {
        void sessionAssets.uploadFiles(files, { source: 'assets' });
        return;
      }
      void sessionAssets
        .uploadFiles(files, {
          source: 'composer',
          onAssetReady: (asset) => {
            setComposerProcessingIds((current) =>
              current.filter((item) => item.assetId !== asset.id),
            );
            attachAssetToComposer(asset);
            setPendingFocusComposer(true);
          },
        })
        .then((uploaded) => {
          const processing = uploaded
            .filter((asset) => asset.status === 'processing')
            .map((asset) => ({
              assetId: asset.id,
              filename: asset.display_name || asset.original_filename,
            }));
          if (processing.length > 0) {
            setComposerProcessingIds((current) => [
              ...current,
              ...processing.filter(
                (next) => !current.some((c) => c.assetId === next.assetId),
              ),
            ]);
          }
        });
    },
    [attachAssetToComposer, sessionAssets],
  );

  const handleMediaFilesSelected = useCallback(
    (rawFiles: readonly File[] | FileList, source: 'assets' | 'composer') => {
      if (isDeletionStatus(sessionStatusRef.current)) return;
      const list = Array.from(rawFiles);
      if (list.length === 0) return;

      const startedSessionId = sessionId;
      const generation = mediaIntakeGenerationRef.current + 1;
      mediaIntakeGenerationRef.current = generation;

      void Promise.all(
        list.map(async (file) => ({
          file,
          intake: await classifyMediaFileForIntake(file),
        })),
      ).then((results) => {
        if (
          !mountedRef.current ||
          mediaIntakeGenerationRef.current !== generation ||
          lastSessionIdRef.current !== startedSessionId ||
          isDeletionStatus(sessionStatusRef.current)
        ) {
          return;
        }

        const passthroughFiles: File[] = [];
        const editorFiles: File[] = [];

        for (const entry of results) {
          if (entry.intake.action === 'reject') {
            sessionAssets.reportUploadError(
              entry.file.name,
              entry.intake.message,
              source,
            );
          } else if (entry.intake.action === 'passthrough') {
            passthroughFiles.push(entry.file);
          } else {
            editorFiles.push(entry.file);
          }
        }

        if (passthroughFiles.length > 0) {
          uploadPreparedFiles(passthroughFiles, source);
        }

        if (editorFiles.length === 1 && editorFiles[0]) {
          mediaEditorSeqRef.current += 1;
          setPendingMediaEditor({
            id: mediaEditorSeqRef.current,
            kind: 'single',
            sessionId: startedSessionId,
            source,
            file: editorFiles[0],
          });
        } else if (editorFiles.length > 1) {
          mediaEditorSeqRef.current += 1;
          setPendingMediaEditor({
            id: mediaEditorSeqRef.current,
            kind: 'batch',
            sessionId: startedSessionId,
            source,
            files: editorFiles,
          });
        }
      });
    },
    [sessionAssets, sessionId, uploadPreparedFiles],
  );

  const handleComposerAttachFiles = useCallback(
    (files: readonly File[] | FileList) => {
      handleMediaFilesSelected(files, 'composer');
    },
    [handleMediaFilesSelected],
  );

  const handleAssetsUploadFiles = useCallback(
    (files: readonly File[] | FileList) => {
      handleMediaFilesSelected(files, 'assets');
    },
    [handleMediaFilesSelected],
  );

  const handleCloseMediaEditor = useCallback(() => {
    setPendingMediaEditor(null);
  }, []);

  const handleModifyPlan = useCallback(() => {
    setModifyHint(true);
    const element = composerTextareaRef.current;
    if (!element) return;
    element.focus();
    try {
      element.scrollIntoView({ block: 'center' });
    } catch {
      // scrollIntoView may be unavailable in minimal environments
    }
  }, []);

  const handleSelectStarterTemplate = useCallback(
    (template: StarterTemplate) => {
      if (
        composerDisabled ||
        isTurnActive ||
        state.pendingSend ||
        isDeletionStatus(sessionStatusRef.current)
      ) {
        return;
      }
      setComposerDraft(template.prompt);
      setPendingFocusComposer(true);
    },
    [composerDisabled, isTurnActive, state.pendingSend],
  );

  const handleSend = useCallback(
    (text: string): boolean => {
      const sent = sendMessage(text);
      if (sent) {
        setModifyHint(false);
        setAttachedAssets([]);
      }
      return sent;
    },
    [sendMessage],
  );

  const startRename = useCallback(() => {
    if (!session || isDeletionStatus(session.status)) return;
    setTitleDraft(sessionTitle);
    setRenameError(null);
    setRenamePending(false);
    setRenaming(true);
  }, [session, sessionTitle]);

  const cancelRename = useCallback(() => {
    if (renamePendingRef.current) return;
    renameAbortRef.current?.abort();
    renameAbortRef.current = null;
    setRenameError(null);
    setRenaming(false);
    setTitleDraft('');
    setShouldFocusRename(true);
  }, []);

  const submitRename = useCallback(async () => {
    if (renamePendingRef.current) return;
    const current = state.session;
    if (!current || isDeletionStatus(current.status)) return;
    const trimmed = titleDraft.trim();
    if (trimmed === '' || trimmed.length > 200 || trimmed === sessionTitle) {
      return;
    }
    const controller = new AbortController();
    renameAbortRef.current = controller;
    renamePendingRef.current = true;
    setRenamePending(true);
    setRenameError(null);
    try {
      const updated = await consoleApi.renameSession(
        current.id,
        trimmed,
        controller.signal,
      );
      if (!mountedRef.current || controller.signal.aborted) return;
      if (renameAbortRef.current === controller) renameAbortRef.current = null;
      renamePendingRef.current = false;
      setRenamePending(false);
      setRenaming(false);
      setRenameError(null);
      setTitleDraft('');
      setTitleOverride({
        sessionId: current.id,
        baseTitle: current.title,
        title: updated.title,
      });
      setShouldFocusRename(true);
      onSessionSnapshot(updated);
    } catch (error) {
      if (renameAbortRef.current === controller) renameAbortRef.current = null;
      renamePendingRef.current = false;
      if (!mountedRef.current) return;
      setRenamePending(false);
      if (isAbortError(error)) return;
      setRenameError(describeConsoleError(error));
    }
  }, [state.session, titleDraft, sessionTitle, onSessionSnapshot]);

  const handleExportTranscript = useCallback(async () => {
    const current = state.session;
    if (!current || exportPendingRef.current) return;
    const controller = new AbortController();
    exportAbortRef.current = controller;
    exportPendingRef.current = true;
    setExportingTranscript(true);
    setExportError(null);
    try {
      const result = await consoleApi.exportSessionTranscript(
        current.id,
        controller.signal,
      );
      if (!mountedRef.current || controller.signal.aborted) return;
      if (exportAbortRef.current === controller) exportAbortRef.current = null;
      exportPendingRef.current = false;
      setExportingTranscript(false);
      triggerDownload(result.blob, result.filename);
    } catch (error) {
      if (exportAbortRef.current === controller) exportAbortRef.current = null;
      exportPendingRef.current = false;
      if (!mountedRef.current) return;
      setExportingTranscript(false);
      if (isAbortError(error) || isUnauthorizedError(error)) return;
      setExportError(describeConsoleError(error));
    }
  }, [state.session, triggerDownload]);

  const turnGroups = useMemo(() => {
    if (!session) return null;
    const messages = state.messages;
    const messageIndexById = new Map<string, number>();
    for (const [index, message] of messages.entries()) {
      messageIndexById.set(message.id, index);
    }
    const messageById = new Map(
      messages.map((message) => [message.id, message]),
    );
    const turnIdForMessage = (message: Message): string | null =>
      messageTurnId(message) ??
      state.messageTurnByMessageId[message.id] ??
      null;

    const turnIds: string[] = [];
    const seen = new Set<string>();
    const addTurnId = (turnId: string | null | undefined) => {
      if (!turnId || seen.has(turnId)) return;
      seen.add(turnId);
      turnIds.push(turnId);
    };
    for (const turnId of state.turnOrder) addTurnId(turnId);
    for (const message of messages) addTurnId(turnIdForMessage(message));
    for (const card of progressCards) addTurnId(card.turnId);
    for (const turnId of Object.keys(state.turnMeta)) addTurnId(turnId);
    for (const turnId of Object.keys(state.activitiesByTurn)) addTurnId(turnId);
    if (state.activeTurnId) addTurnId(state.activeTurnId);

    const cardsByTurn = new Map<string, ProgressCardModel[]>();
    const orphanCards: ProgressCardModel[] = [];
    for (const card of progressCards) {
      const messageTurn = card.userMessageId
        ? (() => {
            const message = messageById.get(card.userMessageId);
            return message ? turnIdForMessage(message) : null;
          })()
        : null;
      const turnId = card.turnId ?? messageTurn;
      if (!turnId) {
        orphanCards.push(card);
        continue;
      }
      const bucket = cardsByTurn.get(turnId);
      if (bucket) bucket.push(card);
      else cardsByTurn.set(turnId, [card]);
    }

    const consumed = new Set<string>();
    const groups: TurnRenderGroup[] = [];
    const turnOrderIndex = new Map(turnIds.map((id, index) => [id, index]));

    for (const turnId of turnIds) {
      const progressEntry = state.progressByTurn[turnId];
      const cards = cardsByTurn.get(turnId) ?? [];
      const userMessages: Message[] = [];
      const assistantMessages: Message[] = [];
      for (const message of messages) {
        if (turnIdForMessage(message) !== turnId) continue;
        if (message.role === 'user') userMessages.push(message);
        else assistantMessages.push(message);
      }
      if (userMessages.length === 0) {
        const candidates = new Set<string>();
        if (progressEntry?.userMessageId) {
          candidates.add(progressEntry.userMessageId);
        }
        for (const card of cards) {
          if (card.userMessageId) candidates.add(card.userMessageId);
        }
        for (const messageId of candidates) {
          const message = messageById.get(messageId);
          if (
            message?.role === 'user' &&
            // Legacy fallback only claims unassigned legacy messages that no
            // other turn already owns/rendered.
            turnIdForMessage(message) === null &&
            !consumed.has(message.id) &&
            !userMessages.some((m) => m.id === message.id)
          ) {
            userMessages.push(message);
          }
        }
        userMessages.sort((a, b) => {
          const indexA = messages.findIndex((m) => m.id === a.id);
          const indexB = messages.findIndex((m) => m.id === b.id);
          return indexA - indexB;
        });
      }
      const meta = state.turnMeta[turnId];
      const plan = meta?.plan ?? null;
      const activity =
        state.activitiesByTurn[turnId] ??
        (state.activity?.turnId === turnId ? state.activity : null);
      const streaming = state.activeTurnId === turnId ? streamingText : '';
      const hasActivityItems = activity !== null && activity.items.length > 0;
      if (
        userMessages.length === 0 &&
        assistantMessages.length === 0 &&
        cards.length === 0 &&
        plan === null &&
        !hasActivityItems &&
        streaming === ''
      ) {
        continue;
      }
      const anchorMessage = userMessages[0] ?? assistantMessages[0] ?? null;
      const anchorIndex = anchorMessage
        ? (messageIndexById.get(anchorMessage.id) ?? messages.length)
        : messages.length;
      for (const message of [...userMessages, ...assistantMessages]) {
        consumed.add(message.id);
      }
      groups.push({
        key: `turn:${turnId}`,
        turnId,
        anchorIndex,
        order: turnOrderIndex.get(turnId) ?? groups.length,
        userMessages,
        assistantMessages,
        progressCards: cards,
        plan,
        activity: hasActivityItems ? activity : null,
        streamingText: streaming,
      });
    }

    if (orphanCards.length > 0) {
      let fallbackIndex = messages.length;
      for (let index = messages.length - 1; index >= 0; index -= 1) {
        if (messages[index]?.role === 'user') {
          fallbackIndex = index;
          break;
        }
      }
      groups.push({
        key: `legacy-cards:${orphanCards.map((card) => card.key).join(',')}`,
        turnId: null,
        anchorIndex: fallbackIndex,
        order: groups.length,
        userMessages: [],
        assistantMessages: [],
        progressCards: orphanCards,
        plan: null,
        activity: null,
        streamingText: '',
      });
    }

    groups.sort((a, b) => a.anchorIndex - b.anchorIndex || a.order - b.order);
    return { groups, consumed, messages };
  }, [session, state, progressCards, streamingText]);

  if (state.sessionDeleted) return null;

  if (state.loading && !session) {
    return <LoadingChat titleFallback={titleFallback} />;
  }

  if (state.fatalError) {
    return (
      <section
        aria-label="Session unavailable"
        className="flex min-h-0 flex-1 items-center justify-center px-6 py-10"
      >
        <div className="flex w-full max-w-md flex-col items-start gap-4">
          <Alert variant="destructive">
            <AlertTitle>Session unavailable</AlertTitle>
            <AlertDescription>{state.fatalError}</AlertDescription>
          </Alert>
          {onNewSession && (
            <Button
              disabled={creating}
              onClick={onNewSession}
              type="button"
              variant="outline"
            >
              {creating ? 'Creating…' : 'Start a new session'}
            </Button>
          )}
        </div>
      </section>
    );
  }

  if (!session || !turnGroups) {
    return (
      <section
        aria-label="Session chat"
        className="flex min-h-0 flex-1 items-center justify-center px-6 py-10"
      >
        <div className="flex w-full max-w-md flex-col items-start gap-4">
          <Alert variant="destructive">
            <AlertTitle>Could not load this session</AlertTitle>
            <AlertDescription>
              {state.loadError ?? 'Please try again.'}
            </AlertDescription>
          </Alert>
          <Button onClick={retry} type="button" variant="outline">
            <RetryIcon className="size-4" />
            Retry
          </Button>
        </div>
      </section>
    );
  }

  const currentStatus = session.status;
  const renameDisabled = isDeletionStatus(currentStatus);
  const trimmedDraftTitle = titleDraft.trim();
  const canSaveRename =
    !renamePending &&
    trimmedDraftTitle.length > 0 &&
    trimmedDraftTitle.length <= 200 &&
    trimmedDraftTitle !== sessionTitle;
  const visibleActionError =
    state.actionError && state.actionError !== session.last_error
      ? state.actionError
      : null;
  const currentPendingPlan = pendingPlan(state);

  let composerHint = 'Enter to send · Shift+Enter for a new line';
  if (state.connection === 'reconnecting') {
    composerHint = 'Reconnecting to the session…';
  } else if (state.connection === 'connecting') {
    composerHint = 'Connecting to the session…';
  } else if (state.connection === 'disconnected') {
    composerHint = 'Disconnected from the session.';
  } else if (currentStatus === 'publishing') {
    composerHint = 'Wait for publishing to finish.';
  } else if (currentStatus === 'deleting') {
    composerHint = 'Deletion cleanup is in progress.';
  } else if (currentStatus === 'delete_ready') {
    composerHint =
      'Cleanup complete — confirm final deletion to remove this session.';
  } else if (currentStatus === 'delete_failed') {
    composerHint =
      'Deletion cleanup failed. Retry cleanup from the delete dialog.';
  } else if (isTurnActive) {
    composerHint = 'Cancel the active turn to send another message.';
  } else if (state.pendingSend) {
    composerHint = 'Sending your message…';
  } else if (state.planApprovePending !== null) {
    composerHint = 'Starting implementation…';
  } else if (currentStatus === 'awaiting_plan') {
    composerHint = modifyHint
      ? 'Describe changes to the plan…'
      : 'Approve the plan or describe changes to revise it.';
  }

  const showModifyPlaceholder = modifyHint && currentStatus === 'awaiting_plan';
  const composerPlaceholder = showModifyPlaceholder
    ? 'Describe changes to the plan…'
    : 'Describe the site you want to build…';

  const { groups, consumed, messages } = turnGroups;
  const anchorGroups = new Map<number, TurnRenderGroup[]>();
  for (const group of groups) {
    const bucket = anchorGroups.get(group.anchorIndex);
    if (bucket) bucket.push(group);
    else anchorGroups.set(group.anchorIndex, [group]);
  }
  const hasChatContent =
    messages.length > 0 ||
    streamingText !== '' ||
    isTurnActive ||
    progressCards.length > 0 ||
    groups.length > 0;

  const renderGroup = (group: TurnRenderGroup) => (
    <Fragment key={group.key}>
      {group.userMessages.map((message) => (
        <ChatMessage
          assetsById={assetsById}
          assetsLoaded={!sessionAssets.loading}
          key={message.id}
          message={message}
          onPreviewAsset={handlePreviewChatAsset}
        />
      ))}
      {group.progressCards.map((card) => (
        <ProgressCard
          key={card.key}
          placeholder={card.placeholder}
          progress={card.progress}
          startedAt={card.startedAt}
        />
      ))}
      {group.plan !== null && (
        <PlanCard
          approvePending={state.planApprovePending === group.plan.plan_id}
          canApprove={
            group.plan.status === 'pending' &&
            currentStatus === 'awaiting_plan' &&
            !isDeletionStatus(currentStatus) &&
            !isTurnActive &&
            currentPendingPlan?.plan_id === group.plan.plan_id
          }
          onApprove={(planId) => {
            void approvePlan(planId);
          }}
          onModify={handleModifyPlan}
          plan={group.plan}
        />
      )}
      {showTechnicalDetails && group.activity !== null && (
        <ActivityPanel
          activity={group.activity}
          onToggleItem={(itemId) =>
            toggleActivityItem(itemId, group.turnId ?? undefined)
          }
          onTogglePanel={() => toggleActivityPanel(group.turnId ?? undefined)}
        />
      )}
      {group.assistantMessages.map((message) => (
        <ChatMessage key={message.id} message={message} />
      ))}
      {group.streamingText !== '' && (
        <StreamingMessage text={group.streamingText} />
      )}
    </Fragment>
  );

  return (
    <section
      aria-label="Session chat"
      className="flex min-h-0 min-w-0 flex-1 flex-col"
    >
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3 sm:px-6">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          {renaming ? (
            <form
              className="flex min-w-0 flex-1 flex-wrap items-center gap-2"
              onKeyDown={(event) => {
                if (event.nativeEvent.isComposing) return;
                if (event.key === 'Escape') {
                  event.preventDefault();
                  cancelRename();
                }
              }}
              onSubmit={(event) => {
                event.preventDefault();
                void submitRename();
              }}
            >
              <label className="sr-only" htmlFor={titleInputId}>
                Session title
              </label>
              <input
                className="h-8 min-w-32 flex-1 rounded-md border border-input bg-background px-2.5 text-sm font-semibold transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:opacity-50 sm:max-w-xs"
                disabled={renamePending}
                id={titleInputId}
                maxLength={200}
                onChange={(event) => setTitleDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.nativeEvent.isComposing) return;
                  if (event.key === 'Enter') {
                    event.preventDefault();
                    if (canSaveRename) void submitRename();
                  }
                }}
                ref={renameInputRef}
                type="text"
                value={titleDraft}
              />
              <Button disabled={!canSaveRename} size="sm" type="submit">
                {renamePending ? 'Saving…' : 'Save'}
              </Button>
              <Button
                disabled={renamePending}
                onClick={cancelRename}
                size="sm"
                type="button"
                variant="outline"
              >
                Cancel
              </Button>
            </form>
          ) : (
            <>
              <h1
                className="truncate text-base font-semibold"
                title={sessionTitle}
              >
                {sessionTitle}
              </h1>
              <Button
                aria-label="Rename session"
                disabled={renameDisabled}
                onClick={startRename}
                ref={renameButtonRef}
                size="sm"
                title={
                  renameDisabled
                    ? 'Renaming is disabled while the session is being deleted.'
                    : undefined
                }
                type="button"
                variant="outline"
              >
                Rename
              </Button>
            </>
          )}
          <SessionStatusBadge status={currentStatus} />
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-2 sm:gap-3">
          <ConnectionBadge connection={state.connection} />
          <TechnicalDetailsSwitch
            checked={showTechnicalDetails}
            onToggle={toggleTechnicalDetails}
          />
          {isWideDesktop && (
            <Button
              aria-controls={previewOpen ? 'console-preview-pane' : undefined}
              aria-pressed={previewOpen}
              onClick={handleTogglePreview}
              size="sm"
              type="button"
              variant={previewOpen ? 'secondary' : 'outline'}
            >
              <EyeIcon className="size-3.5" />
              Preview
            </Button>
          )}
          {showPublish && (
            <Button
              disabled={publishDisabled}
              onClick={() => {
                void publish();
              }}
              size="sm"
              title={
                currentStatus === 'awaiting_plan'
                  ? 'Approve the plan first before publishing.'
                  : undefined
              }
              type="button"
            >
              <UploadIcon className="size-3.5" />
              {state.publishPending ? 'Publishing…' : 'Publish'}
            </Button>
          )}
          <Button
            aria-busy={exportingTranscript}
            aria-label={
              exportingTranscript ? 'Exporting transcript' : 'Export transcript'
            }
            disabled={exportingTranscript}
            onClick={() => {
              void handleExportTranscript();
            }}
            size="sm"
            type="button"
            variant="outline"
          >
            <DownloadIcon className="size-3.5" />
            {exportingTranscript ? 'Exporting…' : 'Export'}
          </Button>
          <Button
            aria-label={`Delete session ${sessionTitle}`}
            onClick={() => onDeleteSession(session)}
            size="sm"
            type="button"
            variant="outline"
          >
            <TrashIcon className="size-3.5" />
            Delete
          </Button>
        </div>
      </header>

      <div className="flex min-h-0 min-w-0 flex-1 flex-row">
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          {(renameError || exportError) && (
            <div className="flex flex-col gap-2 px-4 pt-3 sm:px-6">
              {renameError && (
                <Alert variant="destructive">
                  <AlertTitle>Could not rename session</AlertTitle>
                  <AlertDescription>{renameError}</AlertDescription>
                </Alert>
              )}
              {exportError && (
                <Alert variant="destructive">
                  <AlertTitle>Could not export transcript</AlertTitle>
                  <AlertDescription>{exportError}</AlertDescription>
                </Alert>
              )}
            </div>
          )}

          <div
            aria-label="Console views"
            className="flex min-w-0 items-center gap-0.5 border-b border-border px-2 sm:gap-1 sm:px-6"
            role="tablist"
          >
            <button
              aria-controls="console-panel-chat"
              aria-selected={activeTab === 'chat'}
              className={cn(
                'inline-flex h-9 shrink-0 items-center gap-1 border-b-2 px-1.5 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/50 sm:gap-1.5 sm:px-3 sm:text-sm',
                activeTab === 'chat'
                  ? 'border-primary text-foreground'
                  : 'border-transparent text-muted-foreground hover:text-foreground',
              )}
              id="console-tab-chat"
              onClick={() => onTabChange('chat')}
              onKeyDown={(event) => handleTabKeyDown(event, 'chat')}
              ref={chatTabRef}
              role="tab"
              tabIndex={activeTab === 'chat' ? 0 : -1}
              type="button"
            >
              <ChatIcon className="hidden size-4 sm:block" />
              Chat
            </button>
            <button
              aria-controls="console-panel-assets"
              aria-description={
                assetsCount > 0
                  ? `${assetsCount} ${assetsCount === 1 ? 'asset' : 'assets'}`
                  : undefined
              }
              aria-selected={activeTab === 'assets'}
              className={cn(
                'inline-flex h-9 shrink-0 items-center gap-1 border-b-2 px-1.5 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/50 sm:gap-1.5 sm:px-3 sm:text-sm',
                activeTab === 'assets'
                  ? 'border-primary text-foreground'
                  : 'border-transparent text-muted-foreground hover:text-foreground',
              )}
              id="console-tab-assets"
              onClick={() => onTabChange('assets')}
              onKeyDown={(event) => handleTabKeyDown(event, 'assets')}
              ref={assetsTabRef}
              role="tab"
              tabIndex={activeTab === 'assets' ? 0 : -1}
              type="button"
            >
              <ImageIcon className="hidden size-4 sm:block" />
              Assets
              {assetsCount > 0 && (
                <span
                  aria-hidden="true"
                  className={cn(
                    'inline-flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-[10px] leading-none font-semibold tabular-nums',
                    activeTab === 'assets'
                      ? 'bg-primary/15 text-primary'
                      : 'bg-muted text-muted-foreground',
                  )}
                  data-tab-count="assets"
                >
                  {formatTabCount(assetsCount)}
                </span>
              )}
            </button>
            <button
              aria-controls="console-panel-data"
              aria-description={
                dataCount > 0
                  ? `${dataCount} ${dataCount === 1 ? 'record' : 'records'}`
                  : undefined
              }
              aria-selected={activeTab === 'data'}
              className={cn(
                'inline-flex h-9 shrink-0 items-center gap-1 border-b-2 px-1.5 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/50 sm:gap-1.5 sm:px-3 sm:text-sm',
                activeTab === 'data'
                  ? 'border-primary text-foreground'
                  : 'border-transparent text-muted-foreground hover:text-foreground',
              )}
              id="console-tab-data"
              onClick={() => onTabChange('data')}
              onKeyDown={(event) => handleTabKeyDown(event, 'data')}
              ref={dataTabRef}
              role="tab"
              tabIndex={activeTab === 'data' ? 0 : -1}
              type="button"
            >
              <DatabaseIcon className="hidden size-4 sm:block" />
              Data
              {dataCount > 0 && (
                <span
                  aria-hidden="true"
                  className={cn(
                    'inline-flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-[10px] leading-none font-semibold tabular-nums',
                    activeTab === 'data'
                      ? 'bg-primary/15 text-primary'
                      : 'bg-muted text-muted-foreground',
                  )}
                  data-tab-count="data"
                >
                  {formatTabCount(dataCount)}
                </span>
              )}
            </button>
            <button
              aria-controls="console-panel-site-config"
              aria-selected={activeTab === 'site-config'}
              className={cn(
                'inline-flex h-9 shrink-0 items-center gap-1 border-b-2 px-1.5 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/50 sm:gap-1.5 sm:px-3 sm:text-sm',
                activeTab === 'site-config'
                  ? 'border-primary text-foreground'
                  : 'border-transparent text-muted-foreground hover:text-foreground',
              )}
              id="console-tab-site-config"
              onClick={() => onTabChange('site-config')}
              onKeyDown={(event) => handleTabKeyDown(event, 'site-config')}
              ref={siteConfigTabRef}
              role="tab"
              tabIndex={activeTab === 'site-config' ? 0 : -1}
              type="button"
            >
              <GlobeIcon className="hidden size-4 sm:block" />
              Site config
            </button>
            {!isWideDesktop && (
              <button
                aria-controls="console-panel-preview"
                aria-selected={activeTab === 'preview'}
                className={cn(
                  'inline-flex h-9 shrink-0 items-center gap-1 border-b-2 px-1.5 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/50 sm:gap-1.5 sm:px-3 sm:text-sm',
                  activeTab === 'preview'
                    ? 'border-primary text-foreground'
                    : 'border-transparent text-muted-foreground hover:text-foreground',
                )}
                id="console-tab-preview"
                onClick={() => onTabChange('preview')}
                onKeyDown={(event) => handleTabKeyDown(event, 'preview')}
                ref={previewTabRef}
                role="tab"
                tabIndex={activeTab === 'preview' ? 0 : -1}
                type="button"
              >
                <EyeIcon className="hidden size-4 sm:block" />
                Preview
              </button>
            )}
          </div>

          <div
            aria-labelledby="console-tab-chat"
            className={cn(
              'min-h-0 min-w-0 flex-1 flex-col outline-none',
              activeTab === 'chat' ? 'flex' : 'hidden',
            )}
            hidden={activeTab !== 'chat'}
            id="console-panel-chat"
            role="tabpanel"
          >
            {currentStatus === 'failed' || currentStatus === 'delete_failed' ? (
              <div className="px-4 pt-3 sm:px-6">
                <Alert variant="destructive">
                  <AlertTitle>
                    {currentStatus === 'delete_failed'
                      ? 'Deletion failed'
                      : 'Last action failed'}
                  </AlertTitle>
                  <AlertDescription>
                    {currentStatus === 'delete_failed'
                      ? (session.last_error ??
                        'The deletion cleanup failed. Retry cleanup from the delete dialog.')
                      : (session.last_error ??
                        'The last turn or publish failed. You can send another message or publish again.')}
                  </AlertDescription>
                </Alert>
              </div>
            ) : (
              <div className="px-4 pt-3 sm:px-6">
                <div
                  aria-live="polite"
                  className={cn(
                    'flex items-center gap-2 rounded-lg border px-3 py-2 text-sm',
                    statusBannerConfig[currentStatus].className,
                  )}
                  role="status"
                >
                  <span
                    aria-hidden="true"
                    className={cn(
                      'size-1.5 shrink-0 rounded-full',
                      statusBannerConfig[currentStatus].dotClass,
                      (currentStatus === 'queued' ||
                        currentStatus === 'generating' ||
                        currentStatus === 'publishing' ||
                        currentStatus === 'deleting') &&
                        'motion-safe:animate-pulse',
                    )}
                  />
                  {statusBannerConfig[currentStatus].text}
                </div>
              </div>
            )}

            {visibleActionError && (
              <div className="px-4 pt-3 sm:px-6">
                <Alert variant="destructive">
                  <AlertTitle>Something went wrong</AlertTitle>
                  <AlertDescription>{visibleActionError}</AlertDescription>
                  <AlertAction>
                    <Button
                      aria-label="Dismiss error"
                      onClick={clearActionError}
                      size="icon-xs"
                      type="button"
                      variant="ghost"
                    >
                      <CloseIcon className="size-3" />
                    </Button>
                  </AlertAction>
                </Alert>
              </div>
            )}

            {state.publishError && (
              <div className="px-4 pt-3 sm:px-6">
                <Alert variant="destructive">
                  <AlertTitle>Publish failed</AlertTitle>
                  <AlertDescription>{state.publishError}</AlertDescription>
                </Alert>
              </div>
            )}

            {session.published_url && (
              <PublishPanel
                publishedAt={session.published_at}
                routeConfig={routeConfig}
                sessionId={session.id}
                sessionTitle={sessionTitle}
                status={session.status}
                url={session.published_url}
              />
            )}

            <div
              className="relative min-h-0 flex-1 overflow-y-auto overscroll-y-contain px-4 py-5 sm:px-6"
              ref={scrollRef}
            >
              {!hasChatContent ? (
                <div className="mx-auto flex min-h-full w-full max-w-2xl min-w-0 flex-col items-center justify-center gap-6 py-4">
                  <Empty className="flex-none border-0 p-0">
                    <EmptyHeader className="gap-2">
                      <EmptyMedia className="mb-0" variant="icon">
                        <SparkleIcon className="size-5" />
                      </EmptyMedia>
                      <EmptyTitle>Start building with Aether</EmptyTitle>
                      <EmptyDescription>
                        Describe the site you want to build below, or pick a
                        starter template to pre-fill the composer.
                      </EmptyDescription>
                    </EmptyHeader>
                  </Empty>
                  <StarterTemplateGrid
                    disabled={
                      composerDisabled ||
                      isTurnActive ||
                      state.pendingSend ||
                      isDeletionStatus(currentStatus)
                    }
                    onSelect={handleSelectStarterTemplate}
                    variant="chat"
                  />
                </div>
              ) : (
                <div className="mx-auto flex max-w-3xl flex-col gap-4">
                  {messages.map((message, index) => (
                    <Fragment key={message.id}>
                      {anchorGroups.get(index)?.map(renderGroup)}
                      {!consumed.has(message.id) && (
                        <ChatMessage
                          assetsById={assetsById}
                          assetsLoaded={!sessionAssets.loading}
                          message={message}
                          onPreviewAsset={handlePreviewChatAsset}
                        />
                      )}
                    </Fragment>
                  ))}
                  {anchorGroups.get(messages.length)?.map(renderGroup)}
                </div>
              )}
            </div>

            <Composer
              activeUploads={sessionAssets.activeUploads.filter(
                (upload) => upload.source === 'composer',
              )}
              attachedAssets={resolvedAttachedAssets}
              availableAssets={currentSessionAssets}
              cancelDisabled={cancelDisabled}
              cancelRequested={state.cancelRequested}
              disabled={composerDisabled}
              hint={composerHint}
              isTurnActive={isTurnActive}
              mediaDisabled={isDeletionStatus(currentStatus)}
              onAttachFiles={handleComposerAttachFiles}
              onCancel={cancelTurn}
              onCancelUpload={sessionAssets.cancelUpload}
              onDismissUploadError={sessionAssets.dismissUploadError}
              onRemoveAttachedAsset={handleRemoveComposerAsset}
              onSend={handleSend}
              onToggleAsset={handleToggleComposerAsset}
              onValueChange={setComposerDraft}
              placeholder={composerPlaceholder}
              processingAttachments={composerProcessingIds}
              sessionId={sessionId}
              textareaRef={composerTextareaRef}
              uploadErrors={sessionAssets.uploadErrors.filter(
                (item) => item.source === 'composer',
              )}
              value={composerDraft}
            />
          </div>

          <div
            aria-labelledby="console-tab-assets"
            className={cn(
              'min-h-0 min-w-0 flex-1 flex-col outline-none',
              activeTab === 'assets' ? 'flex' : 'hidden',
            )}
            hidden={activeTab !== 'assets'}
            id="console-panel-assets"
            role="tabpanel"
          >
            {activeTab === 'assets' && (
              <AssetsPanel
                activeUploads={sessionAssets.activeUploads}
                assets={sessionAssets.assets}
                error={sessionAssets.error}
                loading={sessionAssets.loading}
                onCancelUpload={sessionAssets.cancelUpload}
                onClearPublishedDeleteNotice={
                  sessionAssets.clearPublishedDeleteNotice
                }
                onDeleteAsset={handleDeleteAsset}
                onDismissUploadError={sessionAssets.dismissUploadError}
                onRefresh={() => {
                  void sessionAssets.refresh();
                }}
                onUpdateAsset={sessionAssets.updateAsset}
                onUploadFiles={handleAssetsUploadFiles}
                onUseInChat={handleUseAssetInChat}
                publishedDeleteNotice={sessionAssets.publishedDeleteNotice}
                quota={sessionAssets.quota}
                refreshing={sessionAssets.refreshing}
                sessionStatus={session.status}
                uploadErrors={sessionAssets.uploadErrors}
              />
            )}
          </div>

          <div
            aria-labelledby="console-tab-data"
            className={cn(
              'min-h-0 min-w-0 flex-1 flex-col outline-none',
              activeTab === 'data' ? 'flex' : 'hidden',
            )}
            hidden={activeTab !== 'data'}
            id="console-panel-data"
            role="tabpanel"
          >
            {activeTab === 'data' && (
              <DataPanel
                initialCollection={dataCollection}
                initialExpandedRecords={dataExpandedRecords}
                onCollectionChange={setDataCollection}
                onExpandedRecordsChange={setDataExpandedRecords}
                onSessionDeleted={onSessionDeleted}
                onTotalRecordsChange={handleDataTotalRecordsChange}
                sessionId={sessionId}
                sessionStatus={session.status}
              />
            )}
          </div>

          <div
            aria-labelledby="console-tab-site-config"
            className={cn(
              'min-h-0 min-w-0 flex-1 flex-col outline-none',
              activeTab === 'site-config' ? 'flex' : 'hidden',
            )}
            hidden={activeTab !== 'site-config'}
            id="console-panel-site-config"
            role="tabpanel"
          >
            {activeTab === 'site-config' && (
              <SiteConfigPanel
                onBackToChat={() => onTabChange('chat')}
                onConfigSaved={setRouteConfig}
                session={session}
                sessionId={sessionId}
              />
            )}
          </div>

          {!isWideDesktop && (
            <div
              aria-labelledby="console-tab-preview"
              className={cn(
                'min-h-0 min-w-0 flex-1 flex-col outline-none',
                activeTab === 'preview' ? 'flex' : 'hidden',
              )}
              hidden={activeTab !== 'preview'}
              id="console-panel-preview"
              role="tabpanel"
            >
              {activeTab === 'preview' && (
                <SitePreviewPane
                  canPublish={showPublish}
                  hasBuildableSite={hasBuildableSite}
                  hasUnpublishedChanges={hasUnpublishedChanges}
                  mode="tab"
                  onPublish={handlePreviewPublish}
                  publishDisabled={publishDisabled}
                  publishDisabledReason={
                    currentStatus === 'awaiting_plan'
                      ? 'Approve the plan first before publishing.'
                      : isTurnActive
                        ? 'Wait for the active turn to finish before publishing.'
                        : isDeletionStatus(currentStatus)
                          ? 'Publishing is disabled while the session is being deleted.'
                          : undefined
                  }
                  publishPending={state.publishPending}
                  publishedAt={session.published_at}
                  publishedUrl={session.published_url}
                  reloadNonce={previewReloadNonce}
                  routeConfig={routeConfig}
                  sessionId={session.id}
                  sessionTitle={sessionTitle}
                  status={session.status}
                />
              )}
            </div>
          )}
        </div>

        {isWideDesktop && previewOpen && (
          <aside
            aria-label="Live site preview"
            className="flex min-h-0 w-1/2 min-w-0 shrink-0 flex-col border-l border-border bg-background"
            id="console-preview-pane"
          >
            <SitePreviewPane
              canPublish={showPublish}
              hasBuildableSite={hasBuildableSite}
              hasUnpublishedChanges={hasUnpublishedChanges}
              mode="split"
              onClose={handleClosePreview}
              onPublish={handlePreviewPublish}
              publishDisabled={publishDisabled}
              publishDisabledReason={
                currentStatus === 'awaiting_plan'
                  ? 'Approve the plan first before publishing.'
                  : isTurnActive
                    ? 'Wait for the active turn to finish before publishing.'
                    : isDeletionStatus(currentStatus)
                      ? 'Publishing is disabled while the session is being deleted.'
                      : undefined
              }
              publishPending={state.publishPending}
              publishedAt={session.published_at}
              publishedUrl={session.published_url}
              reloadNonce={previewReloadNonce}
              routeConfig={routeConfig}
              sessionId={session.id}
              sessionTitle={sessionTitle}
              status={session.status}
            />
          </aside>
        )}
      </div>

      {chatPreviewAsset && (
        <AssetPreviewModal
          asset={chatPreviewAsset}
          disabled={isDeletionStatus(currentStatus)}
          onClose={handleCloseChatPreview}
          onUseInChat={handleUseAssetInChat}
        />
      )}

      {pendingMediaEditor &&
        pendingMediaEditor.sessionId === sessionId &&
        !isDeletionStatus(currentStatus) &&
        (pendingMediaEditor.kind === 'single' ? (
          <ImageCropResizeModal
            disabled={isDeletionStatus(currentStatus)}
            file={pendingMediaEditor.file}
            key={pendingMediaEditor.id}
            onCancel={handleCloseMediaEditor}
            onConfirm={(result) => {
              const source = pendingMediaEditor.source;
              setPendingMediaEditor(null);
              uploadPreparedFiles([result.file], source);
            }}
          />
        ) : (
          <ImageBatchQueueModal
            disabled={isDeletionStatus(currentStatus)}
            files={pendingMediaEditor.files}
            key={pendingMediaEditor.id}
            onCancel={handleCloseMediaEditor}
            onConfirm={(result) => {
              const source = pendingMediaEditor.source;
              setPendingMediaEditor(null);
              for (const err of result.errors) {
                sessionAssets.reportUploadError(
                  err.filename,
                  err.message,
                  source,
                );
              }
              if (result.files.length > 0) {
                uploadPreparedFiles(result.files, source);
              }
            }}
          />
        ))}
    </section>
  );
}
