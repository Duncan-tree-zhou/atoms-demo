import { HttpResponse, http } from 'msw';
import type { Message, Session } from '@/features/console/types';
import { env } from '@/shared/config/env';

interface MockSessionRecord {
  session: Session;
  messages: Message[];
}

const store = new Map<string, MockSessionRecord>();
let idCounter = 0;

export function resetMockStore() {
  store.clear();
  idCounter = 0;
}

function nextUuid(prefix: string): string {
  idCounter += 1;
  return `${prefix}-0000-4000-8000-${String(idCounter).padStart(12, '0')}`;
}

function errorResponse(status: number, code: string, message: string) {
  return HttpResponse.json({ error: { code, message } }, { status });
}

function findRecord(id: string): MockSessionRecord | undefined {
  return store.get(id);
}

function sessionNotFound() {
  return errorResponse(404, 'session_not_found', 'Session not found.');
}

export const sessionsUrl = `${env.API_URL}/sessions`;

export const sessionsHandlers = [
  http.get(sessionsUrl, () => {
    const sessions = [...store.values()]
      .map((record) => ({ ...record.session }))
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
    return HttpResponse.json({ sessions });
  }),

  http.post(sessionsUrl, async ({ request }) => {
    let body: unknown = {};
    const text = await request.text();
    if (text !== '') {
      try {
        body = JSON.parse(text);
      } catch {
        return errorResponse(400, 'invalid_request', 'Malformed JSON body.');
      }
    }
    if (typeof body !== 'object' || body === null || Array.isArray(body)) {
      return errorResponse(400, 'invalid_request', 'Body must be an object.');
    }
    const rawTitle = (body as { title?: unknown }).title;
    let title = 'New session';
    if (rawTitle !== undefined) {
      if (typeof rawTitle !== 'string') {
        return errorResponse(400, 'invalid_request', 'Title must be a string.');
      }
      const trimmed = rawTitle.trim();
      if (trimmed.length > 200) {
        return errorResponse(
          400,
          'invalid_request',
          'Title must be at most 200 characters.',
        );
      }
      if (trimmed !== '') title = trimmed;
    }

    const timestamp = new Date().toISOString();
    const session: Session = {
      id: nextUuid('session'),
      title,
      status: 'idle',
      published_url: null,
      published_at: null,
      last_error: null,
      created_at: timestamp,
      updated_at: timestamp,
    };
    store.set(session.id, { session, messages: [] });
    return HttpResponse.json(session, { status: 201 });
  }),

  http.get(`${sessionsUrl}/:id`, ({ params }) => {
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    return HttpResponse.json({ ...record.session });
  }),

  http.get(`${sessionsUrl}/:id/messages`, ({ params }) => {
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    return HttpResponse.json({
      messages: record.messages.map((message) => ({ ...message })),
    });
  }),

  http.post(`${sessionsUrl}/:id/publish`, ({ params }) => {
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const { session } = record;
    if (session.status === 'queued' || session.status === 'generating') {
      return errorResponse(
        409,
        'turn_in_progress',
        'A turn is already in progress for this session.',
      );
    }
    if (session.status === 'publishing') {
      return errorResponse(
        409,
        'publish_in_progress',
        'This session is already publishing.',
      );
    }
    const anotherPublishing = [...store.values()].some(
      (item) =>
        item.session.id !== session.id && item.session.status === 'publishing',
    );
    if (anotherPublishing) {
      return errorResponse(
        409,
        'publish_busy',
        'Another publish build is currently running.',
      );
    }
    session.status = 'publishing';
    session.last_error = null;
    session.updated_at = new Date().toISOString();
    return HttpResponse.json({ ...session }, { status: 202 });
  }),

  http.post(`${sessionsUrl}/:id/delete`, ({ params }) => {
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const { session } = record;
    if (session.status === 'queued' || session.status === 'generating') {
      return errorResponse(
        409,
        'turn_in_progress',
        'A turn is already in progress for this session.',
      );
    }
    if (session.status === 'publishing') {
      return errorResponse(
        409,
        'publish_in_progress',
        'This session is already publishing.',
      );
    }
    if (session.status === 'deleting') {
      return errorResponse(
        409,
        'delete_in_progress',
        'Staged deletion cleanup is already running for this session.',
      );
    }
    if (session.status === 'delete_ready') {
      return errorResponse(
        409,
        'cleanup_already_complete',
        'Staged cleanup already completed; use DELETE /api/sessions/{id} to finalize.',
      );
    }
    session.status = 'deleting';
    session.last_error = null;
    session.updated_at = new Date().toISOString();
    return HttpResponse.json({ ...session }, { status: 202 });
  }),

  http.delete(`${sessionsUrl}/:id`, ({ params }) => {
    const id = String(params.id);
    const record = findRecord(id);
    if (!record) return sessionNotFound();
    const { session } = record;
    if (session.status === 'deleting') {
      return errorResponse(
        409,
        'delete_in_progress',
        'Staged deletion cleanup is still running for this session.',
      );
    }
    if (session.status !== 'delete_ready') {
      return errorResponse(
        409,
        'cleanup_required',
        'Staged cleanup has not completed for this session.',
      );
    }
    store.delete(id);
    return new HttpResponse(null, { status: 204 });
  }),
];
