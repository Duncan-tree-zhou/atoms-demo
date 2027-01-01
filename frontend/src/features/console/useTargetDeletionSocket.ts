import { useEffect, useRef, useState } from 'react';
import { authApi, isUnauthenticatedAuthError } from '@/features/auth/auth-api';
import {
  currentAuthEpoch,
  notifyUnauthorized,
  waitForAuthRotation,
} from '@/features/auth/auth-session';
import { env } from '@/shared/config/env';
import { type ConsoleApi, consoleApi } from './api';
import type { ConnectionState } from './chat-state';
import {
  deleteProgressFromFrame,
  isConsistentDeleteProgress,
} from './deletion';
import {
  isAbortError,
  isSessionNotFoundError,
  isUnauthorizedError,
} from './errors';
import { parseServerFrame } from './frames';
import { reconnectDelay } from './timing';
import type { DeleteProgress, Session, SessionStatus } from './types';
import { buildWsUrl } from './urls';

export interface TargetDeletionSocketCallbacks {
  onSessionSnapshot?: (session: Session) => void;
  onStatus?: (sessionId: string, status: SessionStatus) => void;
  onDeleteProgress?: (
    sessionId: string,
    progress: DeleteProgress | null,
  ) => void;
  onSessionDeleted?: (sessionId: string) => void;
}

export interface UseTargetDeletionSocketParams
  extends TargetDeletionSocketCallbacks {
  targetId: string | null;
  api?: ConsoleApi;
}

/**
 * Lightweight WebSocket subscription for the session targeted by the delete
 * dialog when it is not the currently selected chat session. Mirrors the
 * contract handling of `useSessionChat` for deletion frames: transient
 * `delete_progress` is cleared on `ready`/reconnect, `session_deleted` closes
 * without reconnecting, and reconnect uses bounded backoff with a session
 * refresh first.
 */
export function useTargetDeletionSocket({
  targetId,
  api = consoleApi,
  onSessionSnapshot,
  onStatus,
  onDeleteProgress,
  onSessionDeleted,
}: UseTargetDeletionSocketParams): ConnectionState {
  const [connection, setConnection] = useState<ConnectionState>('idle');
  const callbacksRef = useRef<TargetDeletionSocketCallbacks>({
    onSessionSnapshot,
    onStatus,
    onDeleteProgress,
    onSessionDeleted,
  });

  useEffect(() => {
    callbacksRef.current = {
      onSessionSnapshot,
      onStatus,
      onDeleteProgress,
      onSessionDeleted,
    };
  }, [onDeleteProgress, onSessionDeleted, onSessionSnapshot, onStatus]);

  useEffect(() => {
    if (!targetId) {
      setConnection('idle');
      return;
    }
    const sessionId = targetId;

    let disposed = false;
    let sessionGone = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let reconnectAttempt = 0;
    let hasOpenedBefore = false;
    let activeController: AbortController | null = null;
    let authCheckController: AbortController | null = null;
    let authExpired = false;
    let epoch = 0;
    let snapshotRef: DeleteProgress | null = null;
    let activeSocket: WebSocket | null = null;

    function clearReconnectTimer() {
      if (reconnectTimer !== null) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    }

    function closeSocket() {
      const current = activeSocket;
      activeSocket = null;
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

    function clearSnapshot() {
      if (snapshotRef === null) return;
      snapshotRef = null;
      callbacksRef.current.onDeleteProgress?.(sessionId, null);
    }

    function handleSessionGone() {
      if (sessionGone) return;
      sessionGone = true;
      clearReconnectTimer();
      closeSocket();
      snapshotRef = null;
      callbacksRef.current.onDeleteProgress?.(sessionId, null);
      callbacksRef.current.onSessionDeleted?.(sessionId);
    }

    function stopReconnectForAuthExpiry() {
      authExpired = true;
      clearReconnectTimer();
      authCheckController?.abort();
      authCheckController = null;
      closeSocket();
      setConnection('disconnected');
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
        // Non-401 /me failure keeps the existing bounded-backoff reconnect.
      }
      if (authCheckController === controller) authCheckController = null;
      if (disposed || sessionGone || authExpired || controller.signal.aborted) {
        return;
      }
      scheduleReconnect();
    }

    async function attemptReconnect() {
      if (disposed || sessionGone) return;
      const controller = new AbortController();
      activeController = controller;
      const startedEpoch = epoch;
      try {
        const session = await api.getSession(sessionId, controller.signal);
        if (disposed || sessionGone) return;
        if (epoch === startedEpoch) {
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
      setConnection(
        hasOpenedBefore || reconnectAttempt > 0 ? 'reconnecting' : 'connecting',
      );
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
      activeSocket = nextSocket;

      nextSocket.onmessage = (event) => {
        if (disposed || activeSocket !== nextSocket) return;
        if (typeof event.data !== 'string') return;
        const frame = parseServerFrame(event.data);
        if (!frame) return;

        if (
          (frame.type === 'status' ||
            frame.type === 'published' ||
            frame.type === 'delete_progress' ||
            frame.type === 'session_deleted') &&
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
          epoch += 1;
          handleSessionGone();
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
          epoch += 1;
        }

        if (frame.type === 'ready') {
          hasOpenedBefore = true;
          reconnectAttempt = 0;
          snapshotRef = null;
          callbacksRef.current.onDeleteProgress?.(sessionId, null);
          callbacksRef.current.onSessionSnapshot?.(frame.session);
          setConnection('connected');
          return;
        }

        if (frame.type === 'session' || frame.type === 'status') {
          const nextStatus =
            frame.type === 'session' ? frame.session.status : frame.status;
          if (
            nextStatus === 'deleting' &&
            snapshotRef !== null &&
            snapshotRef.status !== 'deleting'
          ) {
            snapshotRef = null;
            callbacksRef.current.onDeleteProgress?.(sessionId, null);
          }
          if (frame.type === 'session') {
            callbacksRef.current.onSessionSnapshot?.(frame.session);
          } else {
            callbacksRef.current.onStatus?.(sessionId, frame.status);
          }
          return;
        }

        if (frame.type === 'delete_progress') {
          const snapshot = deleteProgressFromFrame(frame);
          if (!isConsistentDeleteProgress(snapshot)) return;
          snapshotRef = snapshot;
          callbacksRef.current.onDeleteProgress?.(sessionId, snapshot);
        }
      };

      nextSocket.onclose = () => {
        if (disposed || activeSocket !== nextSocket) return;
        activeSocket = null;
        if (sessionGone || authExpired) return;
        clearSnapshot();
        setConnection('reconnecting');
        void checkAuthBeforeReconnect();
      };

      nextSocket.onerror = () => {
        // Browsers fire close after error; reconnect is handled on close
      };
    }

    connectSocket();

    return () => {
      disposed = true;
      clearReconnectTimer();
      activeController?.abort();
      authCheckController?.abort();
      authCheckController = null;
      closeSocket();
      if (snapshotRef !== null) {
        snapshotRef = null;
        callbacksRef.current.onDeleteProgress?.(sessionId, null);
      }
    };
  }, [api, targetId]);

  return connection;
}
