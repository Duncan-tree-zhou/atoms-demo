type UnauthorizedListener = () => void;

const listeners = new Set<UnauthorizedListener>();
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
  listener: UnauthorizedListener,
): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function notifyUnauthorized(epoch: number = authEpoch): void {
  // Ignore 401s from a request that started before a newer sign-in/sign-out.
  if (epoch !== authEpoch) return;
  for (const listener of [...listeners]) {
    listener();
  }
}
