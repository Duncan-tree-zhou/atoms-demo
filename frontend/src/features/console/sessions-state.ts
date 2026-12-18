import type { Session, SessionStatus } from './types';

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

export function upsertSession(
  sessions: Session[],
  session: Session,
): Session[] {
  const index = sessions.findIndex((item) => item.id === session.id);
  if (index === -1) return [session, ...sessions];
  const current = sessions[index];
  if (!current || sessionEquals(current, session)) return sessions;
  const next = sessions.slice();
  next[index] = session;
  return next;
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
