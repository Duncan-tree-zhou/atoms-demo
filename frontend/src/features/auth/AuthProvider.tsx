import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  AUTH_CHECK_ERROR_MESSAGE,
  type AuthApi,
  type AuthUser,
  authApi,
  isUnauthenticatedAuthError,
} from './auth-api';
import {
  bumpAuthEpoch,
  currentAuthEpoch,
  setForbiddenHandler,
  setUnauthorizedHandler,
  waitForAuthRotation,
} from './auth-session';

export type AuthStatus =
  'checking' | 'authenticated' | 'unauthenticated' | 'error';

export type UnauthenticatedReason = 'initial' | 'expired' | 'signed_out';

export interface AuthState {
  status: AuthStatus;
  user: AuthUser | null;
  reason: UnauthenticatedReason | null;
  errorMessage: string | null;
}

export interface AuthContextValue extends AuthState {
  retryCheck: () => void;
  refreshUser: () => Promise<AuthUser | null>;
  signInSucceeded: (user: AuthUser) => void;
  signOutSucceeded: () => void;
  clearSignedOutReason: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (context === null) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
}

const CHECKING_STATE: AuthState = {
  status: 'checking',
  user: null,
  reason: null,
  errorMessage: null,
};

function isAbortError(error: unknown): boolean {
  if (error instanceof DOMException && error.name === 'AbortError') return true;
  return (
    typeof error === 'object' &&
    error !== null &&
    'name' in error &&
    (error as { name?: unknown }).name === 'AbortError'
  );
}

function areAuthUsersEqual(a: AuthUser | null, b: AuthUser): boolean {
  if (a === null) return false;
  return (
    a.id === b.id &&
    a.username === b.username &&
    a.role === b.role &&
    a.lifetime_tokens_used === b.lifetime_tokens_used &&
    a.max_total_tokens === b.max_total_tokens
  );
}

export interface AuthProviderProps {
  children: ReactNode;
  /**
   * Optional deterministic starting state for tests. When omitted the
   * provider boots by calling `GET /api/auth/me` before anything protected
   * renders.
   */
  initialAuth?: AuthState;
  api?: AuthApi;
}

export function AuthProvider({
  children,
  initialAuth,
  api = authApi,
}: AuthProviderProps) {
  const hasInitialAuthRef = useRef(initialAuth !== undefined);
  const [state, setState] = useState<AuthState>(
    () => initialAuth ?? CHECKING_STATE,
  );
  const stateRef = useRef(state);
  const mountedRef = useRef(true);
  const checkGenerationRef = useRef(0);
  const checkAbortRef = useRef<AbortController | null>(null);
  const silentRefreshAbortRef = useRef<AbortController | null>(null);
  const forbiddenAbortRef = useRef<AbortController | null>(null);
  const forbiddenRecheckInFlightRef = useRef(false);

  const cancelSilentRefresh = useCallback(() => {
    silentRefreshAbortRef.current?.abort();
    silentRefreshAbortRef.current = null;
  }, []);

  const cancelForbiddenRecheck = useCallback(() => {
    forbiddenAbortRef.current?.abort();
    forbiddenAbortRef.current = null;
    forbiddenRecheckInFlightRef.current = false;
  }, []);

  const updateState = useCallback((next: AuthState) => {
    stateRef.current = next;
    setState(next);
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      cancelSilentRefresh();
    };
  }, [cancelSilentRefresh]);

  // Boot (and retry) the auth gate with GET /api/auth/me. No console/session
  // API is rendered or called until this resolves.
  const runAuthCheck = useCallback(() => {
    cancelSilentRefresh();
    cancelForbiddenRecheck();
    checkAbortRef.current?.abort();
    const controller = new AbortController();
    checkAbortRef.current = controller;
    const generation = checkGenerationRef.current + 1;
    checkGenerationRef.current = generation;
    stateRef.current = CHECKING_STATE;
    setState(CHECKING_STATE);

    void api.me(controller.signal).then(
      (user) => {
        if (generation !== checkGenerationRef.current || !mountedRef.current) {
          return;
        }
        checkAbortRef.current = null;
        bumpAuthEpoch();
        updateState({
          status: 'authenticated',
          user,
          reason: null,
          errorMessage: null,
        });
      },
      (error: unknown) => {
        if (
          generation !== checkGenerationRef.current ||
          !mountedRef.current ||
          isAbortError(error)
        ) {
          return;
        }
        checkAbortRef.current = null;
        if (isUnauthenticatedAuthError(error)) {
          updateState({
            status: 'unauthenticated',
            user: null,
            reason: 'initial',
            errorMessage: null,
          });
          return;
        }
        const message =
          error instanceof Error && error.message.trim() !== ''
            ? error.message
            : AUTH_CHECK_ERROR_MESSAGE;
        updateState({
          status: 'error',
          user: null,
          reason: null,
          errorMessage: message,
        });
      },
    );
  }, [api, cancelForbiddenRecheck, cancelSilentRefresh, updateState]);

  useEffect(() => {
    if (hasInitialAuthRef.current) return;
    runAuthCheck();
    return () => {
      checkGenerationRef.current += 1;
      checkAbortRef.current?.abort();
      checkAbortRef.current = null;
    };
  }, [runAuthCheck]);

  // Any protected API 401 (or WS close followed by /me 401) clears the
  // client auth state once; the route guard then redirects to /login.
  useEffect(() => {
    return setUnauthorizedHandler(() => {
      const current = stateRef.current;
      if (current.status !== 'authenticated') return;
      checkGenerationRef.current += 1;
      cancelSilentRefresh();
      cancelForbiddenRecheck();
      bumpAuthEpoch();
      updateState({
        status: 'unauthenticated',
        user: null,
        reason: 'expired',
        errorMessage: null,
      });
    });
  }, [cancelForbiddenRecheck, cancelSilentRefresh, updateState]);

  // Any runtime 403 forbidden from an Admin API call re-checks GET /api/auth/me
  // so a demoted account transitions cleanly to 403 Unauthorized (or /login on 401).
  // Deduplicate concurrent 403s while a re-check is already in flight.
  useEffect(() => {
    const unsubscribe = setForbiddenHandler(() => {
      const current = stateRef.current;
      if (
        current.status !== 'authenticated' ||
        forbiddenRecheckInFlightRef.current
      ) {
        return;
      }
      forbiddenRecheckInFlightRef.current = true;
      const controller = new AbortController();
      const generation = checkGenerationRef.current + 1;
      checkGenerationRef.current = generation;
      forbiddenAbortRef.current = controller;

      void api.me(controller.signal).then(
        (user) => {
          if (forbiddenAbortRef.current === controller) {
            forbiddenAbortRef.current = null;
            forbiddenRecheckInFlightRef.current = false;
          }
          if (
            generation !== checkGenerationRef.current ||
            !mountedRef.current
          ) {
            return;
          }
          updateState({
            status: 'authenticated',
            user,
            reason: null,
            errorMessage: null,
          });
        },
        (error: unknown) => {
          if (forbiddenAbortRef.current === controller) {
            forbiddenAbortRef.current = null;
            forbiddenRecheckInFlightRef.current = false;
          }
          if (
            generation !== checkGenerationRef.current ||
            !mountedRef.current ||
            isAbortError(error)
          ) {
            return;
          }
          if (isUnauthenticatedAuthError(error)) {
            bumpAuthEpoch();
            updateState({
              status: 'unauthenticated',
              user: null,
              reason: 'expired',
              errorMessage: null,
            });
          }
        },
      );
    });
    return () => {
      unsubscribe();
      checkGenerationRef.current += 1;
      cancelForbiddenRecheck();
    };
  }, [api, cancelForbiddenRecheck, updateState]);

  const retryCheck = useCallback(() => {
    if (hasInitialAuthRef.current) return;
    runAuthCheck();
  }, [runAuthCheck]);

  /**
   * Silent in-place refresh of `GET /api/auth/me` for an already-authenticated
   * session (e.g., after a turn finishes or on window focus). Never transitions
   * status back to `'checking'`, so `<RequireAuth>` children and active
   * WebSockets remain mounted and uninterrupted.
   */
  const refreshUser = useCallback(async (): Promise<AuthUser | null> => {
    if (stateRef.current.status !== 'authenticated') return null;
    silentRefreshAbortRef.current?.abort();
    const controller = new AbortController();
    silentRefreshAbortRef.current = controller;
    const generation = checkGenerationRef.current;

    await waitForAuthRotation();
    if (
      !mountedRef.current ||
      controller.signal.aborted ||
      generation !== checkGenerationRef.current ||
      stateRef.current.status !== 'authenticated'
    ) {
      return null;
    }

    const requestEpoch = currentAuthEpoch();
    try {
      const user = await api.me(controller.signal);
      if (silentRefreshAbortRef.current === controller) {
        silentRefreshAbortRef.current = null;
      }
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        generation !== checkGenerationRef.current ||
        stateRef.current.status !== 'authenticated'
      ) {
        return null;
      }
      if (!areAuthUsersEqual(stateRef.current.user, user)) {
        updateState({
          status: 'authenticated',
          user,
          reason: null,
          errorMessage: null,
        });
      }
      return user;
    } catch (error) {
      if (silentRefreshAbortRef.current === controller) {
        silentRefreshAbortRef.current = null;
      }
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        isAbortError(error) ||
        generation !== checkGenerationRef.current ||
        stateRef.current.status !== 'authenticated'
      ) {
        return null;
      }
      if (isUnauthenticatedAuthError(error)) {
        await waitForAuthRotation();
        if (
          !mountedRef.current ||
          generation !== checkGenerationRef.current ||
          requestEpoch !== currentAuthEpoch() ||
          stateRef.current.status !== 'authenticated'
        ) {
          return null;
        }
        checkGenerationRef.current += 1;
        cancelForbiddenRecheck();
        bumpAuthEpoch();
        updateState({
          status: 'unauthenticated',
          user: null,
          reason: 'expired',
          errorMessage: null,
        });
      }
      // Transient 5xx / network errors leave the authenticated user intact.
      return null;
    }
  }, [api, cancelForbiddenRecheck, updateState]);

  const signInSucceeded = useCallback(
    (user: AuthUser) => {
      checkGenerationRef.current += 1;
      cancelSilentRefresh();
      cancelForbiddenRecheck();
      bumpAuthEpoch();
      updateState({
        status: 'authenticated',
        user,
        reason: null,
        errorMessage: null,
      });
    },
    [cancelForbiddenRecheck, cancelSilentRefresh, updateState],
  );

  const signOutSucceeded = useCallback(() => {
    checkGenerationRef.current += 1;
    cancelSilentRefresh();
    cancelForbiddenRecheck();
    bumpAuthEpoch();
    updateState({
      status: 'unauthenticated',
      user: null,
      reason: 'signed_out',
      errorMessage: null,
    });
  }, [cancelForbiddenRecheck, cancelSilentRefresh, updateState]);

  const clearSignedOutReason = useCallback(() => {
    const current = stateRef.current;
    if (
      current.status !== 'unauthenticated' ||
      current.reason !== 'signed_out'
    ) {
      return;
    }
    updateState({
      status: 'unauthenticated',
      user: null,
      reason: 'initial',
      errorMessage: null,
    });
  }, [updateState]);

  const value = useMemo<AuthContextValue>(
    () => ({
      ...state,
      retryCheck,
      refreshUser,
      signInSucceeded,
      signOutSucceeded,
      clearSignedOutReason,
    }),
    [
      state,
      retryCheck,
      refreshUser,
      signInSucceeded,
      signOutSucceeded,
      clearSignedOutReason,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
