import { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import { env } from '@/shared/config/env';
import { type ConsoleApi, consoleApi } from './api';
import {
  activeStreamingText,
  type ChatState,
  chatReducer,
  createInitialChatState,
} from './chat-state';
import {
  describeConsoleError,
  isAbortError,
  isSessionNotFoundError,
} from './errors';
import { parseServerFrame } from './frames';
import { reconnectDelay } from './timing';
import {
  type ClientFrame,
  isTurnStatus,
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
}

export interface UseSessionChatParams extends SessionChatCallbacks {
  sessionId: string;
  api?: ConsoleApi;
}

export interface UseSessionChatResult {
  state: ChatState;
  streamingText: string;
  composerDisabled: boolean;
  cancelDisabled: boolean;
  isTurnActive: boolean;
  showPublish: boolean;
  publishDisabled: boolean;
  sendMessage: (text: string) => boolean;
  cancelTurn: () => void;
  publish: () => Promise<void>;
  retry: () => void;
  clearActionError: () => void;
  toggleActivityPanel: () => void;
  toggleActivityItem: (itemId: string) => void;
}

export function useSessionChat({
  sessionId,
  onSessionSnapshot,
  onStatus,
  onPublished,
  api = consoleApi,
}: UseSessionChatParams): UseSessionChatResult {
  const [state, dispatch] = useReducer(
    chatReducer,
    undefined,
    createInitialChatState,
  );
  const [retryToken, setRetryToken] = useState(0);
  const socketRef = useRef<WebSocket | null>(null);
  const mountedRef = useRef(true);
  const publishAbortRef = useRef<AbortController | null>(null);
  // Bumped for every WS frame that can change Session state. Async REST
  // snapshots (reconnect refetch, publish 202) only apply when no newer WS
  // state arrived after the request started.
  const wsEpochRef = useRef(0);
  const callbacksRef = useRef<SessionChatCallbacks>({
    onSessionSnapshot,
    onStatus,
    onPublished,
  });

  useEffect(() => {
    callbacksRef.current = { onSessionSnapshot, onStatus, onPublished };
  }, [onSessionSnapshot, onStatus, onPublished]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      publishAbortRef.current?.abort();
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
    wsEpochRef.current = 0;

    dispatch({ type: 'load_started' });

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

    async function refreshData() {
      const controller = new AbortController();
      activeController = controller;
      const startedEpoch = wsEpochRef.current;
      try {
        const [session, messages] = await Promise.all([
          api.getSession(sessionId, controller.signal),
          api.getMessages(sessionId, controller.signal),
        ]);
        if (disposed) return;
        dispatch({ type: 'messages_refreshed', messages });
        // A turn/publish may have advanced over WS while this request was in
        // flight: keep the newer WS state and only merge recovered messages.
        if (wsEpochRef.current === startedEpoch) {
          dispatch({ type: 'session_refreshed', session });
          callbacksRef.current.onSessionSnapshot?.(session);
        }
      } catch (error) {
        if (disposed || isAbortError(error)) return;
        if (isSessionNotFoundError(error)) {
          sessionGone = true;
          clearReconnectTimer();
          closeSocket();
          dispatch({
            type: 'fatal_error',
            message: describeConsoleError(error),
          });
          return;
        }
        dispatch({
          type: 'action_error',
          message: describeConsoleError(error),
        });
      }
    }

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
        if (isSessionNotFoundError(error)) {
          sessionGone = true;
          dispatch({
            type: 'fatal_error',
            message: describeConsoleError(error),
          });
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
          (frame.type === 'status' || frame.type === 'published') &&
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

        if (
          frame.type === 'ready' ||
          frame.type === 'session' ||
          frame.type === 'status' ||
          frame.type === 'published' ||
          frame.type === 'turn_finished'
        ) {
          wsEpochRef.current += 1;
        }

        if (frame.type === 'ready') {
          const shouldRefresh = needsRefreshOnReady;
          needsRefreshOnReady = false;
          hasOpenedBefore = true;
          reconnectAttempt = 0;
          dispatch({ type: 'server_frame', frame });
          callbacksRef.current.onSessionSnapshot?.(frame.session);
          if (shouldRefresh) void refreshData();
          return;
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
          default:
            break;
        }
      };

      nextSocket.onclose = () => {
        if (disposed || socketRef.current !== nextSocket) return;
        socketRef.current = null;
        if (sessionGone) return;
        needsRefreshOnReady = true;
        dispatch({ type: 'connection_changed', connection: 'reconnecting' });
        scheduleReconnect();
      };

      nextSocket.onerror = () => {
        // Browsers fire close after error; reconnect is handled on close
      };
    }

    async function loadInitial() {
      const controller = new AbortController();
      activeController = controller;
      try {
        const [session, messages] = await Promise.all([
          api.getSession(sessionId, controller.signal),
          api.getMessages(sessionId, controller.signal),
        ]);
        if (disposed) return;
        dispatch({ type: 'load_succeeded', session, messages });
        callbacksRef.current.onSessionSnapshot?.(session);
        connectSocket();
      } catch (error) {
        if (disposed || isAbortError(error)) return;
        if (isSessionNotFoundError(error)) {
          sessionGone = true;
          dispatch({
            type: 'load_failed',
            message: describeConsoleError(error),
            fatal: true,
          });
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
      closeSocket();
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
        state.activeTurnId !== null ||
        isTurnStatus(status) ||
        status === 'publishing' ||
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

  const publish = useCallback(async () => {
    const session = state.session;
    if (!session || state.publishPending || state.fatalError !== null) return;
    if (session.status !== 'idle' && session.status !== 'failed') return;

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
      if (mountedRef.current && !isAbortError(error)) {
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
    () => dispatch({ type: 'toggle_activity_panel' }),
    [],
  );
  const toggleActivityItem = useCallback(
    (itemId: string) => dispatch({ type: 'toggle_activity_item', itemId }),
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
    state.pendingSend;
  const showPublish = status === 'idle' || status === 'failed';
  const publishDisabled = state.publishPending || state.fatalError !== null;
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
    sendMessage,
    cancelTurn,
    publish,
    retry,
    clearActionError,
    toggleActivityPanel,
    toggleActivityItem,
  };
}
