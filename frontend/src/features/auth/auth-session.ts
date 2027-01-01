type AuthEventListener = () => void;

const unauthorizedListeners = new Set<AuthEventListener>();
const forbiddenListeners = new Set<AuthEventListener>();
let authEpoch = 0;
let activeAuthRotations = 0;
let authRotationPromise: Promise<void> | null = null;
let resolveAuthRotation: (() => void) | null = null;

export function currentAuthEpoch(): number {
  return authEpoch;
}

export function bumpAuthEpoch(): void {
  authEpoch += 1;
}

/**
 * Run an auth-rotating request (such as POST /api/auth/change-password).
 * Registers an in-flight rotation promise so concurrent REST 401 handlers and
 * WebSocket reconnect auth checks wait until the rotation settles.
 * Calls `bumpAuthEpoch()` on success BEFORE resolving the rotation promise so
 * stale pre-rotation 401s are suppressed. On failure, `authEpoch` is not
 * bumped so genuine `401 not_authenticated` responses still log out cleanly.
 */
export async function runAuthRotation<T>(work: () => Promise<T>): Promise<T> {
  if (activeAuthRotations === 0) {
    authRotationPromise = new Promise<void>((resolve) => {
      resolveAuthRotation = resolve;
    });
  }
  activeAuthRotations += 1;
  try {
    const result = await work();
    bumpAuthEpoch();
    return result;
  } finally {
    activeAuthRotations -= 1;
    if (activeAuthRotations === 0) {
      const finish = resolveAuthRotation;
      authRotationPromise = null;
      resolveAuthRotation = null;
      finish?.();
    }
  }
}

export function hasInFlightAuthRotation(): boolean {
  return authRotationPromise !== null;
}

/**
 * Wait for any in-flight auth-rotation request (e.g. password change cookie
 * rotation) to settle before deciding whether a 401 or WebSocket close means
 * session expiry.
 */
export async function waitForAuthRotation(): Promise<void> {
  while (authRotationPromise !== null) {
    await authRotationPromise;
  }
}

/**
 * Register a callback invoked when a protected console API call receives a
 * 401 for the current auth epoch. Returns an unregister function.
 */
export function setUnauthorizedHandler(
  listener: AuthEventListener,
): () => void {
  unauthorizedListeners.add(listener);
  return () => {
    unauthorizedListeners.delete(listener);
  };
}

export function notifyUnauthorized(epoch: number = authEpoch): void {
  // Ignore 401s from a request that started before a newer sign-in/sign-out.
  if (epoch !== authEpoch) return;
  for (const listener of [...unauthorizedListeners]) {
    listener();
  }
}

/**
 * Register a callback invoked when an admin API call receives a 403 forbidden
 * response for the current auth epoch, allowing AuthProvider to re-check
 * GET /api/auth/me and transition cleanly to 403 Unauthorized or /login.
 */
export function setForbiddenHandler(listener: AuthEventListener): () => void {
  forbiddenListeners.add(listener);
  return () => {
    forbiddenListeners.delete(listener);
  };
}

export function notifyForbidden(epoch: number = authEpoch): void {
  if (epoch !== authEpoch) return;
  for (const listener of [...forbiddenListeners]) {
    listener();
  }
}
