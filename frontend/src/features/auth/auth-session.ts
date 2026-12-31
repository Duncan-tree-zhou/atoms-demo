type AuthEventListener = () => void;

const unauthorizedListeners = new Set<AuthEventListener>();
const forbiddenListeners = new Set<AuthEventListener>();
let authEpoch = 0;

export function currentAuthEpoch(): number {
  return authEpoch;
}

export function bumpAuthEpoch(): void {
  authEpoch += 1;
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
