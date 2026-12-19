import { HttpResponse, http } from 'msw';
import {
  DATA_LIMIT_DEFAULT,
  isDataCollectionSlug,
  isValidDataLimit,
} from '@/features/console/data';
import { sessionLimitReachedMessage } from '@/features/console/errors';
import {
  type Message,
  type Plan,
  SESSION_LIMIT_DEFAULT,
  type Session,
  type SiteDataCollection,
  type SiteDataRecord,
  type TurnRecord,
} from '@/features/console/types';
import { env } from '@/shared/config/env';
import { requireMockAuth } from './auth';

export interface MockSessionDataSeed {
  collections?: SiteDataCollection[];
  records?: SiteDataRecord[];
}

interface MockSessionData {
  collections: SiteDataCollection[];
  records: SiteDataRecord[];
}

interface MockSessionRecord {
  session: Session;
  messages: Message[];
  turns: TurnRecord[];
  data: MockSessionData;
}

export interface MockSessionSeed {
  session: Session;
  messages?: Message[];
  turns?: TurnRecord[];
  data?: MockSessionDataSeed;
}

export interface MockSessionsConfig {
  /** Enforced retained-session limit for GET and POST. */
  limit?: number;
  /** Override only the `limit` field returned by GET (e.g. a stale value). */
  responseLimit?: number | null;
  /** Return `{sessions}` without `limit` to simulate an older cached response. */
  includeLimit?: boolean;
  /** Force POST /api/sessions to return 409 session_limit_reached. */
  forceLimitReached?: boolean;
}

const store = new Map<string, MockSessionRecord>();
let idCounter = 0;
let sessionLimit = SESSION_LIMIT_DEFAULT;
let sessionResponseLimit: number | undefined;
let includeSessionLimit = true;
let forceSessionLimitReached = false;

export function configureMockSessions(config: MockSessionsConfig = {}) {
  if (config.limit !== undefined) {
    sessionLimit = config.limit;
  }
  if (config.responseLimit !== undefined) {
    sessionResponseLimit = config.responseLimit ?? undefined;
  }
  if (config.includeLimit !== undefined) {
    includeSessionLimit = config.includeLimit;
  }
  if (config.forceLimitReached !== undefined) {
    forceSessionLimitReached = config.forceLimitReached;
  }
}

export function resetMockStore() {
  store.clear();
  idCounter = 0;
  sessionLimit = SESSION_LIMIT_DEFAULT;
  sessionResponseLimit = undefined;
  includeSessionLimit = true;
  forceSessionLimitReached = false;
}

function cloneSiteDataCollection(
  collection: SiteDataCollection,
): SiteDataCollection {
  return { ...collection };
}

function cloneSiteDataRecord(record: SiteDataRecord): SiteDataRecord {
  return { ...record };
}

function normalizeMockData(seed?: MockSessionDataSeed): MockSessionData {
  const records = (seed?.records ?? []).map(cloneSiteDataRecord);
  let collections: SiteDataCollection[];
  if (seed?.collections) {
    collections = seed.collections.map(cloneSiteDataCollection);
  } else {
    const byCollection = new Map<
      string,
      { count: number; size: number; updatedAt: string | null }
    >();
    for (const record of records) {
      const current = byCollection.get(record.collection) ?? {
        count: 0,
        size: 0,
        updatedAt: null,
      };
      current.count += 1;
      current.size += new TextEncoder().encode(JSON.stringify(record)).length;
      if (
        current.updatedAt === null ||
        record.submitted_at.localeCompare(current.updatedAt) > 0
      ) {
        current.updatedAt = record.submitted_at;
      }
      byCollection.set(record.collection, current);
    }
    collections = [...byCollection.entries()].map(([name, summary]) => ({
      name,
      file: `${name}.jsonl`,
      record_count: summary.count,
      size_bytes: summary.size,
      updated_at: summary.updatedAt,
    }));
  }
  collections.sort((a, b) => a.name.localeCompare(b.name));
  return { collections, records };
}

/** Seeds a session record so the default MSW handlers can serve its history. */
export function seedMockSession(seed: MockSessionSeed) {
  store.set(seed.session.id, {
    session: { ...seed.session },
    messages: (seed.messages ?? []).map((message) => ({ ...message })),
    turns: (seed.turns ?? []).map(cloneTurn),
    data: normalizeMockData(seed.data),
  });
}

function nextUuid(prefix: string): string {
  idCounter += 1;
  return `${prefix}-0000-4000-8000-${String(idCounter).padStart(12, '0')}`;
}

function nextTimestamp(previous?: string): string {
  const previousMs = previous ? Date.parse(previous) : Number.NaN;
  const now = Date.now();
  const next = Number.isFinite(previousMs)
    ? Math.max(now, previousMs + 1000)
    : now;
  return new Date(next).toISOString();
}

function clonePlan(plan: Plan): Plan {
  return {
    ...plan,
    steps: plan.steps.map((step) => ({ ...step })),
  };
}

function cloneTurn(turn: TurnRecord): TurnRecord {
  return {
    ...turn,
    plan: turn.plan ? clonePlan(turn.plan) : null,
    progress: turn.progress
      ? {
          ...turn.progress,
          plan: turn.progress.plan.map((item) => ({ ...item })),
        }
      : null,
    activity: turn.activity.map((item) => ({ ...item })),
  };
}

function cloneMessage(message: Message): Message {
  return { ...message };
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

function isDeletionStatus(status: Session['status']): boolean {
  return (
    status === 'deleting' ||
    status === 'delete_ready' ||
    status === 'delete_failed'
  );
}

export const sessionsUrl = `${env.API_URL}/sessions`;

export const sessionsHandlers = [
  http.get(sessionsUrl, () => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const sessions = [...store.values()]
      .map((record) => ({ ...record.session }))
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
    if (!includeSessionLimit) {
      return HttpResponse.json({ sessions });
    }
    return HttpResponse.json({
      sessions,
      limit: sessionResponseLimit ?? sessionLimit,
    });
  }),

  http.post(sessionsUrl, async ({ request }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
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

    if (forceSessionLimitReached || store.size >= sessionLimit) {
      return errorResponse(
        409,
        'session_limit_reached',
        sessionLimitReachedMessage(sessionLimit),
      );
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
    store.set(session.id, {
      session,
      messages: [],
      turns: [],
      data: { collections: [], records: [] },
    });
    return HttpResponse.json(session, { status: 201 });
  }),

  http.get(`${sessionsUrl}/:id`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    return HttpResponse.json({ ...record.session });
  }),

  http.get(`${sessionsUrl}/:id/messages`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    return HttpResponse.json({
      messages: record.messages.map(cloneMessage),
    });
  }),

  http.get(`${sessionsUrl}/:id/data`, ({ params, request }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const url = new URL(request.url);
    const collectionParam = url.searchParams.get('collection');
    if (collectionParam !== null && !isDataCollectionSlug(collectionParam)) {
      return errorResponse(
        400,
        'invalid_request',
        'Invalid collection filter.',
      );
    }
    const limitParam = url.searchParams.get('limit');
    let limit = DATA_LIMIT_DEFAULT;
    if (limitParam !== null) {
      const parsedLimit = /^\d+$/.test(limitParam)
        ? Number(limitParam)
        : Number.NaN;
      if (!isValidDataLimit(parsedLimit)) {
        return errorResponse(400, 'invalid_request', 'Invalid limit.');
      }
      limit = parsedLimit;
    }
    const matching = record.data.records.filter(
      (item) => collectionParam === null || item.collection === collectionParam,
    );
    const sorted = matching.slice().sort((a, b) => {
      const timeA = Date.parse(a.submitted_at);
      const timeB = Date.parse(b.submitted_at);
      if (Number.isFinite(timeA) && Number.isFinite(timeB) && timeA !== timeB) {
        return timeB - timeA;
      }
      if (a.submitted_at !== b.submitted_at) {
        return b.submitted_at.localeCompare(a.submitted_at);
      }
      const collectionOrder = b.collection.localeCompare(a.collection);
      if (collectionOrder !== 0) return collectionOrder;
      return b.line - a.line;
    });
    const records = sorted.slice(0, limit).map(cloneSiteDataRecord);
    return HttpResponse.json(
      {
        collections: record.data.collections.map(cloneSiteDataCollection),
        records,
        total_records: matching.length,
        truncated: matching.length > records.length,
      },
      { headers: { 'Cache-Control': 'no-store' } },
    );
  }),

  http.get(`${sessionsUrl}/:id/turns`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    // Tests often override session/message routes without seeding the store;
    // the default turns response is always a valid empty history.
    if (!record) return HttpResponse.json({ turns: [] });
    return HttpResponse.json({ turns: record.turns.map(cloneTurn) });
  }),

  http.post(`${sessionsUrl}/:id/plans/:planId/approve`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const { session } = record;
    if (isDeletionStatus(session.status)) {
      return errorResponse(
        409,
        'session_deleting',
        'Session is in deletion; approval is not allowed.',
      );
    }
    if (session.status === 'publishing') {
      return errorResponse(
        409,
        'publish_in_progress',
        'This session is already publishing.',
      );
    }
    if (session.status === 'queued' || session.status === 'generating') {
      return errorResponse(
        409,
        'turn_in_progress',
        'A turn is already in progress for this session.',
      );
    }
    const planId = String(params.planId);
    let planTurn: TurnRecord | undefined;
    for (const turn of record.turns) {
      if (turn.plan?.plan_id === planId) {
        planTurn = turn;
        break;
      }
    }
    const plan = planTurn?.plan;
    if (!planTurn || !plan) {
      return errorResponse(404, 'plan_not_found', 'Plan not found.');
    }
    const currentPending = record.turns.find(
      (turn) => turn.plan?.status === 'pending',
    )?.plan;
    if (
      session.status !== 'awaiting_plan' ||
      plan.status !== 'pending' ||
      currentPending?.plan_id !== plan.plan_id
    ) {
      return errorResponse(
        409,
        'plan_not_pending',
        'Plan is not the current pending plan.',
      );
    }
    const now = nextTimestamp(session.updated_at);
    const approvedPlan: Plan = { ...plan, status: 'approved', decided_at: now };
    planTurn.plan = approvedPlan;
    planTurn.updated_at = now;
    const executionTurnId = nextUuid('turn');
    const message: Message = {
      id: nextUuid('message'),
      role: 'user',
      content: `Approve plan: ${approvedPlan.title}`,
      turn_id: executionTurnId,
      created_at: now,
    };
    record.messages.push(message);
    record.turns.push({
      turn_id: executionTurnId,
      kind: 'execution',
      status: 'running',
      plan: null,
      progress: {
        stage: 'analyzing',
        title: 'Working on your request',
        detail: null,
        plan: [],
        status: 'running',
        source: 'derived',
        updated_at: now,
      },
      activity: [],
      truncated: false,
      created_at: now,
      updated_at: now,
    });
    record.session = {
      ...session,
      status: 'generating',
      last_error: null,
      updated_at: now,
    };
    return HttpResponse.json({ ...record.session }, { status: 202 });
  }),

  http.post(`${sessionsUrl}/:id/publish`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
    const record = findRecord(String(params.id));
    if (!record) return sessionNotFound();
    const { session } = record;
    if (isDeletionStatus(session.status)) {
      return errorResponse(
        409,
        'session_deleting',
        'Chat and publishing are disabled during deletion.',
      );
    }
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
    if (session.status === 'awaiting_plan') {
      return errorResponse(
        409,
        'plan_pending',
        'Approve the plan first before publishing.',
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
    session.updated_at = nextTimestamp(session.updated_at);
    return HttpResponse.json({ ...session }, { status: 202 });
  }),

  http.post(`${sessionsUrl}/:id/delete`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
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
    const now = nextTimestamp(session.updated_at);
    for (const turn of record.turns) {
      if (turn.plan?.status === 'pending') {
        turn.plan = { ...turn.plan, status: 'superseded', decided_at: now };
        turn.updated_at = now;
      }
    }
    session.status = 'deleting';
    session.last_error = null;
    session.updated_at = now;
    return HttpResponse.json({ ...session }, { status: 202 });
  }),

  http.delete(`${sessionsUrl}/:id`, ({ params }) => {
    const denied = requireMockAuth();
    if (denied) return denied;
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
