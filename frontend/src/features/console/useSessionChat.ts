import { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import { authApi, isUnauthenticatedAuthError } from '@/features/auth/auth-api';
import {
  currentAuthEpoch,
  notifyUnauthorized,
  waitForAuthRotation,
} from '@/features/auth/auth-session';
import { env } from '@/shared/config/env';
import { type ConsoleApi, consoleApi } from './api';
import {
  activeStreamingText,
  type ChatState,
  chatReducer,
  createInitialChatState,
} from './chat-state';
import { deleteProgressFromFrame } from './deletion';
import {
  describeConsoleError,
  isAbortError,
  isSessionNotFoundError,
  isUnauthorizedError,
  isUserTokenLimitReachedError,
  USER_TOKEN_LIMIT_REACHED_CODE,
} from './errors';
import { parseServerFrame } from './frames';
import { reconnectDelay } from './timing';
import {
  type ClientFrame,
  type DeleteProgress,
  isDeletionStatus,
  isTurnStatus,
  type MediaAsset,
  type Session,
  type SessionStatus,
} from './types';
import { buildWsUrl } from './urls';

export interface SessionChatCallbacks {
  onSessionSnapshot?: (session: Session) => void;
  onStatus?: (sessionId: string, status: SessionStatus) => void;
  onPublished?: (
    sessionId: string,
    publishedUrl: string,
    publishedAt: string,
  ) => void;
  onDeleteProgress?: (
    sessionId: string,
    progress: DeleteProgress | null,
  ) => void;
  onSessionDeleted?: (sessionId: string) => void;
  onAssetUpdated?: (sessionId: string, asset: MediaAsset) => void;
  onAssetDeleted?: (sessionId: string, assetId: string) => void;
  onSocketReady?: (sessionId: string, isReconnect: boolean) => void;
  onTurnFinished?: (sessionId: string) => void;
  onStateChange?: (sessionId: string, state: ChatState) => void;
}

export interface UseSessionChatParams extends SessionChatCallbacks {
  sessionId: string;
  api?: ConsoleApi;
  deletionResetToken?: number;
  initialState?: ChatState | null;
}

export interface UseSessionChatResult {
  state: ChatState;
  streamingText: string;
  composerDisabled: boolean;
  cancelDisabled: boolean;
  isTurnActive: boolean;
  showPublish: boolean;
  publishDisabled: boolean;
  approvePlan: (planId: string) => Promise<void>;
  sendMessage: (text: string) => boolean;
  cancelTurn: () => void;
  publish: () => Promise<void>;
  retry: () => void;
  clearActionError: () => void;
  toggleActivityPanel: (turnId?: string) => void;
  toggleActivityItem: (itemId: string, turnId?: string) => void;
}

export function useSessionChat({
  sessionId,
  onSessionSnapshot,
  onStatus,
  onPublished,
  onDeleteProgress,
  onSessionDeleted,
  onAssetUpdated,
  onAssetDeleted,
  onSocketReady,
  onTurnFinished,
  onStateChange,
  deletionResetToken = 0,
  initialState = null,
  api = consoleApi,
}: UseSessionChatParams): UseSessionChatResult {
  const [state, dispatch] = useReducer(
    chatReducer,
    initialState,
    (cached) => cached ?? createInitialChatState(),
  );
  const [retryToken, setRetryToken] = useState(0);
  const socketRef = useRef<WebSocket | null>(null);
  const mountedRef = useRef(true);
  const publishAbortRef = useRef<AbortController | null>(null);
  const approveAbortRef = useRef<AbortController | null>(null);
  const deleteSnapshotRef = useRef<DeleteProgress | null>(null);
  const lastDeletionResetTokenRef = useRef(deletionResetToken);
  const stateRef = useRef(state);
  const refreshRef = useRef<(() => Promise<void>) | null>(null);
  const onStateChangeRef = useRef(onStateChange);
  // Bumped for every WS frame that can change Session state. Async REST
  // snapshots (reconnect refetch, publish 202) only apply when no newer WS
  // state arrived after the request started.
  const wsEpochRef = useRef(0);
  const callbacksRef = useRef<SessionChatCallbacks>({
    onSessionSnapshot,
    onStatus,
    onPublished,
    onDeleteProgress,
    onSessionDeleted,
    onAssetUpdated,
    onAssetDeleted,
    onSocketReady,
    onTurnFinished,
    onStateChange,
  });

  useEffect(() => {
    stateRef.current = state;
  }, [state]);

  useEffect(() => {
    onStateChangeRef.current = onStateChange;
  }, [onStateChange]);

  useEffect(() => {
    if (state.sessionDeleted) return;
    onStateChangeRef.current?.(sessionId, state);
  }, [sessionId, state]);

  useEffect(() => {
    callbacksRef.current = {
      onSessionSnapshot,
      onStatus,
      onPublished,
      onDeleteProgress,
      onSessionDeleted,
      onAssetUpdated,
      onAssetDeleted,
      onSocketReady,
      onTurnFinished,
      onStateChange,
    };
  }, [
    onSessionSnapshot,
    onStatus,
    onPublished,
    onDeleteProgress,
    onSessionDeleted,
    onAssetUpdated,
    onAssetDeleted,
    onSocketReady,
    onTurnFinished,
    onStateChange,
  ]);

  // Clearing/retrying staged cleanup starts a new attempt: drop the previous
  // transient snapshot so the status fallback applies until fresh frames land.
  useEffect(() => {
    if (lastDeletionResetTokenRef.current === deletionResetToken) return;
    lastDeletionResetTokenRef.current = deletionResetToken;
    deleteSnapshotRef.current = null;
    callbacksRef.current.onDeleteProgress?.(sessionId, null);
    dispatch({ type: 'clear_deletion' });
  }, [deletionResetToken, sessionId]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      publishAbortRef.current?.abort();
      approveAbortRef.current?.abort();
    };
  }, []);

  // Refresh selected-session state/history on window focus or tab visibility
  // return without needing a second background WebSocket.
  useEffect(() => {
    const refreshIfActiveSelection = () => {
      const current = stateRef.current;
      if (
        current.loading ||
        current.session === null ||
        current.fatalError !== null ||
        current.sessionDeleted
      ) {
        return;
      }
      void refreshRef.current?.();
    };
    const handleFocus = () => refreshIfActiveSelection();
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') refreshIfActiveSelection();
    };
    window.addEventListener('focus', handleFocus);
    document.addEventListener('visibilitychange', handleVisibility);
    return () => {
      window.removeEventListener('focus', handleFocus);
      document.removeEventListener('visibilitychange', handleVisibility);
    };
  }, []);

  // biome-ignore lint/correctness/useExhaustiveDependencies: retryToken restarts the session load/connection effect
  useEffect(() => {
    let disposed = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let reconnectAttempt = 0;
    let hasOpenedBefore = false;
    let needsRefreshOnReady = false;
    let sessionGone = false;
    let activeController: AbortController | null = null;
    let refreshGeneration = 0;
    let authCheckController: AbortController | null = null;
    let authExpired = false;
    wsEpochRef.current = 0;
    deleteSnapshotRef.current = null;

    dispatch({ type: 'load_started' });

    function clearDeletionSnapshot(notify: boolean) {
      const hadSnapshot = deleteSnapshotRef.current !== null;
      deleteSnapshotRef.current = null;
      if (notify && hadSnapshot) {
        callbacksRef.current.onDeleteProgress?.(sessionId, null);
      }
    }

    function clearReconnectTimer() {
      if (reconnectTimer !== null) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    }

    function closeSocket() {
      const current = socketRef.current;
      socketRef.current = null;
      if (!current) return;
      current.onmessage = null;
      current.onclose = null;
      current.onerror = null;
      current.onopen = null;
      try {
        current.close();
      } catch {
        // The socket is already closed
      }
    }

    function stopReconnectForAuthExpiry() {
      authExpired = true;
      clearReconnectTimer();
      authCheckController?.abort();
      authCheckController = null;
      closeSocket();
      dispatch({ type: 'connection_changed', connection: 'disconnected' });
    }

    async function checkAuthBeforeReconnect() {
      if (disposed || sessionGone || authExpired) return;
      authCheckController?.abort();
      const controller = new AbortController();
      authCheckController = controller;
      await waitForAuthRotation();
      if (disposed || sessionGone || authExpired || controller.signal.aborted) {
        return;
      }
      const checkEpoch = currentAuthEpoch();
      try {
        await authApi.me(controller.signal);
      } catch (error) {
        if (
          disposed ||
          sessionGone ||
          authExpired ||
          controller.signal.aborted
        ) {
          return;
        }
        if (isAbortError(error)) return;
        if (isUnauthenticatedAuthError(error)) {
          await waitForAuthRotation();
          if (
            disposed ||
            sessionGone ||
            authExpired ||
            controller.signal.aborted
          ) {
            return;
          }
          if (checkEpoch !== currentAuthEpoch()) {
            if (authCheckController === controller) {
              authCheckController = null;
            }
            scheduleReconnect();
            return;
          }
          if (authCheckController === controller) {
            authCheckController = null;
          }
          stopReconnectForAuthExpiry();
          notifyUnauthorized(checkEpoch);
          return;
        }
        // A non-401 /me failure leaves the existing bounded-backoff reconnect
        // in charge; a later reconnect fetch still reports 401 if the session
        // really expired.
      }
      if (authCheckController === controller) authCheckController = null;
      if (disposed || sessionGone || authExpired || controller.signal.aborted) {
        return;
      }
      scheduleReconnect();
    }

    // A 404 on load/reconnect/refresh means the session was removed (final
    // deletion or cleanup race): clear local state/cache and route through the
    // same removal path as session_deleted/final DELETE.
    function handleSessionGone() {
      if (sessionGone) return;
      sessionGone = true;
      needsRefreshOnReady = false;
      clearReconnectTimer();
      wsEpochRef.current += 1;
      deleteSnapshotRef.current = null;
      closeSocket();
      dispatch({
        type: 'server_frame',
        frame: { type: 'session_deleted', session_id: sessionId },
      });
      callbacksRef.current.onSessionDeleted?.(sessionId);
    }

    async function refreshData() {
      if (disposed || sessionGone) return;
      const generation = refreshGeneration + 1;
      refreshGeneration = generation;
      const controller = new AbortController();
      activeController = controller;
      const startedEpoch = wsEpochRef.current;
      const startedFrameEpoch = stateRef.current.frameEpoch;
      try {
        const [session, messages, turns] = await Promise.all([
          api.getSession(sessionId, controller.signal),
          api.getMessages(sessionId, controller.signal),
          api.getTurns(sessionId, controller.signal),
        ]);
        // A newer refresh (e.g. visibility after focus) superseded this one:
        // never let an older out-of-order response overwrite newer history.
        if (disposed || sessionGone || generation !== refreshGeneration) {
          return;
        }
        dispatch({ type: 'messages_refreshed', messages });
        dispatch({
          type: 'turns_refreshed',
          turns,
          startedEpoch: startedFrameEpoch,
        });
        // A turn/publish may have advanced over WS while this request was in
        // flight: keep the newer WS state and only merge recovered history.
        if (wsEpochRef.current === startedEpoch) {
          dispatch({ type: 'session_refreshed', session });
          callbacksRef.current.onSessionSnapshot?.(session);
        }
      } catch (error) {
        if (disposed || isAbortError(error) || isUnauthorizedError(error)) {
          return;
        }
        if (generation !== refreshGeneration) return;
        if (isSessionNotFoundError(error)) {
          handleSessionGone();
          return;
        }
        dispatch({
          type: 'action_error',
          message: describeConsoleError(error),
        });
      }
    }
    refreshRef.current = refreshData;

    async function attemptReconnect() {
      if (disposed || sessionGone) return;
      const controller = new AbortController();
      activeController = controller;
      const startedEpoch = wsEpochRef.current;
      try {
        const session = await api.getSession(sessionId, controller.signal);
        if (disposed) return;
        if (wsEpochRef.current === startedEpoch) {
          dispatch({ type: 'session_refreshed', session });
          callbacksRef.current.onSessionSnapshot?.(session);
        }
      } catch (error) {
        if (disposed || isAbortError(error)) return;
        if (isUnauthorizedError(error)) return;
        if (isSessionNotFoundError(error)) {
          handleSessionGone();
          return;
        }
        scheduleReconnect();
        return;
      }
      if (disposed || sessionGone) return;
      connectSocket();
    }

    function scheduleReconnect() {
      if (disposed || sessionGone || reconnectTimer !== null) return;
      const delay = reconnectDelay(reconnectAttempt);
      reconnectAttempt += 1;
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        void attemptReconnect();
      }, delay);
    }

    function connectSocket() {
      if (disposed || sessionGone) return;
      dispatch({
        type: 'connection_changed',
        connection:
          hasOpenedBefore || reconnectAttempt > 0
            ? 'reconnecting'
            : 'connecting',
      });

      let nextSocket: WebSocket;
      try {
        const url = buildWsUrl(env.API_URL, sessionId, {
          protocol: globalThis.location.protocol,
          host: globalThis.location.host,
        });
        nextSocket = new WebSocket(url);
      } catch {
        scheduleReconnect();
        return;
      }
      socketRef.current = nextSocket;

      nextSocket.onmessage = (event) => {
        if (disposed || socketRef.current !== nextSocket) return;
        if (typeof event.data !== 'string') return;
        const frame = parseServerFrame(event.data);
        if (!frame) return;

        if (
          (frame.type === 'status' ||
            frame.type === 'published' ||
            frame.type === 'delete_progress' ||
            frame.type === 'progress' ||
            frame.type === 'plan' ||
            frame.type === 'activity_snapshot' ||
            frame.type === 'session_deleted' ||
            frame.type === 'asset_updated' ||
            frame.type === 'asset_deleted') &&
          frame.session_id !== sessionId
        ) {
          return;
        }
        if (
          (frame.type === 'ready' || frame.type === 'session') &&
          frame.session.id !== sessionId
        ) {
          return;
        }

        if (frame.type === 'session_deleted') {
          sessionGone = true;
          needsRefreshOnReady = false;
          clearReconnectTimer();
          wsEpochRef.current += 1;
          deleteSnapshotRef.current = null;
          closeSocket();
          dispatch({ type: 'server_frame', frame });
          callbacksRef.current.onSessionDeleted?.(frame.session_id);
          return;
        }

        if (
          frame.type === 'ready' ||
          frame.type === 'session' ||
          frame.type === 'status' ||
          frame.type === 'published' ||
          frame.type === 'delete_progress' ||
          frame.type === 'turn_finished'
        ) {
          wsEpochRef.current += 1;
        }

        if (frame.type === 'ready') {
          const shouldRefresh = needsRefreshOnReady;
          needsRefreshOnReady = false;
          hasOpenedBefore = true;
          reconnectAttempt = 0;
          deleteSnapshotRef.current = null;
          dispatch({ type: 'server_frame', frame });
          callbacksRef.current.onDeleteProgress?.(sessionId, null);
          callbacksRef.current.onSessionSnapshot?.(frame.session);
          callbacksRef.current.onSocketReady?.(sessionId, shouldRefresh);
          if (shouldRefresh) void refreshData();
          return;
        }

        if (frame.type === 'asset_updated') {
          callbacksRef.current.onAssetUpdated?.(frame.session_id, frame.asset);
          return;
        }

        if (frame.type === 'asset_deleted') {
          callbacksRef.current.onAssetDeleted?.(
            frame.session_id,
            frame.asset_id,
          );
          return;
        }

        // A new cleanup attempt can announce its status before a fresh
        // delete_progress snapshot; drop a previous attempt's snapshot.
        if (frame.type === 'session' || frame.type === 'status') {
          const nextStatus =
            frame.type === 'session' ? frame.session.status : frame.status;
          if (
            nextStatus === 'deleting' &&
            deleteSnapshotRef.current !== null &&
            deleteSnapshotRef.current.status !== 'deleting'
          ) {
            clearDeletionSnapshot(true);
          }
        }

        dispatch({ type: 'server_frame', frame });
        switch (frame.type) {
          case 'session':
            callbacksRef.current.onSessionSnapshot?.(frame.session);
            break;
          case 'status':
            callbacksRef.current.onStatus?.(frame.session_id, frame.status);
            break;
          case 'published':
            callbacksRef.current.onPublished?.(
              frame.session_id,
              frame.published_url,
              frame.published_at,
            );
            break;
          case 'delete_progress': {
            const snapshot = deleteProgressFromFrame(frame);
            deleteSnapshotRef.current = snapshot;
            callbacksRef.current.onDeleteProgress?.(sessionId, snapshot);
            break;
          }
          case 'turn_finished':
            callbacksRef.current.onTurnFinished?.(sessionId);
            break;
          case 'error':
            if (frame.code === USER_TOKEN_LIMIT_REACHED_CODE) {
              callbacksRef.current.onTurnFinished?.(sessionId);
            }
            break;
          default:
            break;
        }
      };

      nextSocket.onclose = () => {
        if (disposed || socketRef.current !== nextSocket) return;
        socketRef.current = null;
        if (sessionGone || authExpired) return;
        needsRefreshOnReady = true;
        clearDeletionSnapshot(true);
        dispatch({ type: 'connection_changed', connection: 'reconnecting' });
        void checkAuthBeforeReconnect();
      };

      nextSocket.onerror = () => {
        // Browsers fire close after error; reconnect is handled on close
      };
    }

    async function loadInitial() {
      const controller = new AbortController();
      activeController = controller;
      try {
        const [session, messages, turns] = await Promise.all([
          api.getSession(sessionId, controller.signal),
          api.getMessages(sessionId, controller.signal),
          api.getTurns(sessionId, controller.signal),
        ]);
        if (disposed) return;
        dispatch({ type: 'load_succeeded', session, messages, turns });
        callbacksRef.current.onSessionSnapshot?.(session);
        connectSocket();
      } catch (error) {
        if (disposed || isAbortError(error) || isUnauthorizedError(error)) {
          return;
        }
        if (isSessionNotFoundError(error)) {
          handleSessionGone();
          return;
        }
        dispatch({
          type: 'load_failed',
          message: describeConsoleError(error),
        });
      }
    }

    void loadInitial();

    return () => {
      disposed = true;
      clearReconnectTimer();
      activeController?.abort();
      authCheckController?.abort();
      authCheckController = null;
      closeSocket();
      clearDeletionSnapshot(true);
      if (refreshRef.current === refreshData) {
        refreshRef.current = null;
      }
    };
  }, [api, retryToken, sessionId]);

  const sendMessage = useCallback(
    (rawText: string): boolean => {
      const text = rawText.trim();
      if (text === '') return false;
      const status = state.session?.status;
      const socket = socketRef.current;
      if (
        state.connection !== 'connected' ||
        state.loading ||
        state.fatalError !== null ||
        state.pendingSend ||
        state.planApprovePending !== null ||
        state.activeTurnId !== null ||
        isTurnStatus(status) ||
        status === 'publishing' ||
        isDeletionStatus(status) ||
        !socket ||
        socket.readyState !== WebSocket.OPEN
      ) {
        return false;
      }
      const frame: ClientFrame = { type: 'user_message', text };
      try {
        socket.send(JSON.stringify(frame));
      } catch {
        dispatch({
          type: 'send_failed',
          message:
            'Could not send the message. Check the connection and try again.',
        });
        return false;
      }
      dispatch({ type: 'message_sent' });
      return true;
    },
    [state],
  );

  const cancelTurn = useCallback(() => {
    const socket = socketRef.current;
    if (!socket || socket.readyState !== WebSocket.OPEN) return;
    const frame: ClientFrame = { type: 'cancel' };
    try {
      socket.send(JSON.stringify(frame));
    } catch {
      return;
    }
    dispatch({ type: 'cancel_requested' });
  }, []);

  const approvePlan = useCallback(
    async (planId: string): Promise<void> => {
      const current = stateRef.current;
      const session = current.session;
      if (!session || current.fatalError !== null || current.sessionDeleted) {
        return;
      }
      if (current.planApprovePending !== null) return;
      if (session.status !== 'awaiting_plan') return;
      const targetPlan = Object.values(current.turnMeta).find(
        (meta) => meta.plan?.plan_id === planId,
      )?.plan;
      if (targetPlan?.status !== 'pending') return;

      dispatch({ type: 'approve_started', planId });
      const startedEpoch = wsEpochRef.current;
      const controller = new AbortController();
      approveAbortRef.current = controller;
      try {
        const updated = await api.approvePlan(
          session.id,
          planId,
          controller.signal,
        );
        if (!mountedRef.current) return;
        if (wsEpochRef.current === startedEpoch) {
          dispatch({ type: 'approve_succeeded', session: updated });
          callbacksRef.current.onSessionSnapshot?.(updated);
        } else {
          dispatch({ type: 'approve_settled' });
        }
        void refreshRef.current?.();
      } catch (error) {
        if (
          !mountedRef.current ||
          isAbortError(error) ||
          isUnauthorizedError(error)
        ) {
          return;
        }
        const message = describeConsoleError(error);
        if (isUserTokenLimitReachedError(error)) {
          callbacksRef.current.onTurnFinished?.(session.id);
        }
        // Keep the approve buttons pending/disabled while the post-error
        // refresh is in flight so stale actions cannot be clicked.
        dispatch({ type: 'approve_failed', message, keepPending: true });
        try {
          await refreshRef.current?.();
        } finally {
          if (mountedRef.current) {
            dispatch({ type: 'approve_failed', message });
          }
        }
      } finally {
        if (approveAbortRef.current === controller) {
          approveAbortRef.current = null;
        }
      }
    },
    [api],
  );

  const publish = useCallback(async () => {
    const session = state.session;
    if (!session || state.publishPending || state.fatalError !== null) return;
    if (
      session.status !== 'idle' &&
      session.status !== 'failed' &&
      session.status !== 'awaiting_plan'
    ) {
      return;
    }
    if (session.status === 'awaiting_plan') return;

    dispatch({ type: 'publish_started' });
    const startedEpoch = wsEpochRef.current;
    const controller = new AbortController();
    publishAbortRef.current = controller;
    try {
      const updated = await api.publishSession(session.id, controller.signal);
      if (mountedRef.current) {
        if (wsEpochRef.current === startedEpoch) {
          dispatch({ type: 'publish_succeeded', session: updated });
          callbacksRef.current.onSessionSnapshot?.(updated);
        } else {
          // Newer publish/status WS frames already arrived while the 202
          // response was pending; settle the request without regressing state.
          dispatch({ type: 'publish_settled' });
        }
      }
    } catch (error) {
      if (
        mountedRef.current &&
        !isAbortError(error) &&
        !isUnauthorizedError(error)
      ) {
        dispatch({
          type: 'publish_failed',
          message: describeConsoleError(error),
        });
      }
    }
    if (publishAbortRef.current === controller) {
      publishAbortRef.current = null;
    }
  }, [api, state.fatalError, state.publishPending, state.session]);

  const retry = useCallback(() => setRetryToken((token) => token + 1), []);
  const clearActionError = useCallback(
    () => dispatch({ type: 'clear_action_error' }),
    [],
  );
  const toggleActivityPanel = useCallback(
    (turnId?: string) => dispatch({ type: 'toggle_activity_panel', turnId }),
    [],
  );
  const toggleActivityItem = useCallback(
    (itemId: string, turnId?: string) =>
      dispatch({ type: 'toggle_activity_item', itemId, turnId }),
    [],
  );

  const status = state.session?.status;
  const streamingText = activeStreamingText(state);
  const isTurnActive = isTurnStatus(status) || state.activeTurnId !== null;
  const composerDisabled =
    state.loading ||
    state.fatalError !== null ||
    state.session === null ||
    state.connection !== 'connected' ||
    isTurnActive ||
    status === 'publishing' ||
    isDeletionStatus(status) ||
    state.pendingSend ||
    state.planApprovePending !== null;
  const showPublish =
    status === 'idle' || status === 'failed' || status === 'awaiting_plan';
  const publishDisabled =
    state.publishPending ||
    state.fatalError !== null ||
    status === 'awaiting_plan';
  const cancelDisabled =
    state.connection !== 'connected' || state.cancelRequested;

  return {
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
  };
}
