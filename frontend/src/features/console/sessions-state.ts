import { deleteFailureMessage } from './deletion';
import type { DeleteProgress, Session, SessionStatus } from './types';

export function sessionEquals(a: Session, b: Session): boolean {
  return (
    a.id === b.id &&
    a.title === b.title &&
    a.status === b.status &&
    a.published_url === b.published_url &&
    a.published_at === b.published_at &&
    a.last_error === b.last_error &&
    a.created_at === b.created_at &&
    a.updated_at === b.updated_at
  );
}

function compareUpdatedAtDesc(a: Session, b: Session): number {
  const aTime = Date.parse(a.updated_at);
  const bTime = Date.parse(b.updated_at);
  if (!Number.isNaN(aTime) && !Number.isNaN(bTime) && aTime !== bTime) {
    return bTime - aTime;
  }
  if (Number.isNaN(aTime) || Number.isNaN(bTime)) {
    return b.updated_at.localeCompare(a.updated_at);
  }
  return 0;
}

export function sortSessionsByUpdatedAt(sessions: Session[]): Session[] {
  return sessions.slice().sort(compareUpdatedAtDesc);
}

export function isOlderSessionSnapshot(
  current: Session,
  incoming: Session,
): boolean {
  if (current.id !== incoming.id) return false;
  const currentTime = Date.parse(current.updated_at);
  const incomingTime = Date.parse(incoming.updated_at);
  if (!Number.isNaN(currentTime) && !Number.isNaN(incomingTime)) {
    return incomingTime < currentTime;
  }
  return incoming.updated_at < current.updated_at;
}

export function upsertSession(
  sessions: Session[],
  session: Session,
): Session[] {
  const index = sessions.findIndex((item) => item.id === session.id);
  if (index === -1) {
    return sortSessionsByUpdatedAt([session, ...sessions]);
  }
  const current = sessions[index];
  if (!current) return sessions;
  if (isOlderSessionSnapshot(current, session)) return sessions;
  if (sessionEquals(current, session)) return sessions;
  const next = sessions.slice();
  next[index] = session;
  return sortSessionsByUpdatedAt(next);
}

function isLocalAtLeastAsNew(local: Session, server: Session): boolean {
  const localTime = Date.parse(local.updated_at);
  const serverTime = Date.parse(server.updated_at);
  if (!Number.isNaN(localTime) && !Number.isNaN(serverTime)) {
    return localTime >= serverTime;
  }
  return local.updated_at >= server.updated_at;
}

/**
 * Merge a server list response into the current list without regressing
 * newer local WebSocket patches. Sessions missing from either side are kept,
 * and the result is ordered by `updated_at` descending like the server list.
 */
export function mergeSessionLists(
  local: Session[],
  server: Session[],
): Session[] {
  const localById = new Map(local.map((session) => [session.id, session]));
  const seen = new Set<string>();
  const merged: Session[] = [];
  for (const serverSession of server) {
    seen.add(serverSession.id);
    const localSession = localById.get(serverSession.id);
    if (localSession && isLocalAtLeastAsNew(localSession, serverSession)) {
      merged.push(localSession);
    } else {
      merged.push(serverSession);
    }
  }
  for (const localSession of local) {
    if (!seen.has(localSession.id)) merged.push(localSession);
  }
  return sortSessionsByUpdatedAt(merged);
}

export function patchSessionStatus(
  sessions: Session[],
  sessionId: string,
  status: SessionStatus,
): Session[] {
  const index = sessions.findIndex((item) => item.id === sessionId);
  if (index === -1) return sessions;
  const current = sessions[index];
  if (!current || current.status === status) return sessions;
  const next = sessions.slice();
  next[index] = { ...current, status };
  return next;
}

export function removeSessionFromList(
  sessions: Session[],
  sessionId: string,
): Session[] {
  const next = sessions.filter((session) => session.id !== sessionId);
  return next.length === sessions.length ? sessions : next;
}

/**
 * Apply a transient delete_progress snapshot to one session: the snapshot
 * drives the session status (and the failure message for delete_failed).
 * Publication fields stay untouched until the session snapshot clears them.
 */
export function applyDeleteProgressToSession(
  session: Session,
  progress: DeleteProgress,
): Session {
  const lastError =
    progress.status === 'delete_failed'
      ? (deleteFailureMessage(session, progress) ?? session.last_error)
      : progress.status === 'deleting' || progress.status === 'delete_ready'
        ? null
        : session.last_error;
  if (session.status === progress.status && session.last_error === lastError) {
    return session;
  }
  return { ...session, status: progress.status, last_error: lastError };
}

export function applyDeleteProgressToSessions(
  sessions: Session[],
  sessionId: string,
  progress: DeleteProgress,
): Session[] {
  const index = sessions.findIndex((item) => item.id === sessionId);
  if (index === -1) return sessions;
  const current = sessions[index];
  if (!current) return sessions;
  const updated = applyDeleteProgressToSession(current, progress);
  if (updated === current) return sessions;
  const next = sessions.slice();
  next[index] = updated;
  return next;
}

export function patchSessionPublished(
  sessions: Session[],
  sessionId: string,
  publishedUrl: string,
  publishedAt: string,
): Session[] {
  const index = sessions.findIndex((item) => item.id === sessionId);
  if (index === -1) return sessions;
  const current = sessions[index];
  if (
    !current ||
    (current.published_url === publishedUrl &&
      current.published_at === publishedAt)
  ) {
    return sessions;
  }
  const next = sessions.slice();
  next[index] = {
    ...current,
    published_url: publishedUrl,
    published_at: publishedAt,
  };
  return next;
}
