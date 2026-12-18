export const timing = {
  pollIntervalMs: 3000,
  reconnectBaseMs: 1000,
  reconnectMaxMs: 4000,
  copiedFeedbackMs: 2000,
};

export function reconnectDelay(attempt: number): number {
  const safeAttempt = Math.max(0, attempt);
  return Math.min(
    timing.reconnectBaseMs * 2 ** safeAttempt,
    timing.reconnectMaxMs,
  );
}
