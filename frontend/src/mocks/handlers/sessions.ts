import { HttpResponse, http } from 'msw';
import type {
  Message,
  Plan,
  Session,
  TurnRecord,
} from '@/features/console/types';
import { env } from '@/shared/config/env';

interface MockSessionRecord {
  session: Session;
  messages: Message[];
  turns: TurnRecord[];
}

export interface MockSessionSeed {
  session: Session;
  messages?: Message[];
  turns?: TurnRecord[];
}

const store = new Map<string, MockSessionRecord>();
let idCounter = 0;

export function resetMockStore() {
  store.clear();
  idCounter = 0;
}

/** Seeds a session record so the default MSW handlers can serve its history. */
export function seedMockSession(seed: MockSessionSeed) {
  store.set(seed.session.id, {
    session: { ...seed.session },
    messages: (seed.messages ?? []).map((message) => ({ ...message })),
    turns: (seed.turns ?? []).map(cloneTurn),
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
    store.set(session.id, { session, messages: [], turns: [] });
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
      messages: record.messages.map(cloneMessage),
    });
  }),

  http.get(`${sessionsUrl}/:id/turns`, ({ params }) => {
    const record = findRecord(String(params.id));
    // Tests often override session/message routes without seeding the store;
    // the default turns response is always a valid empty history.
    if (!record) return HttpResponse.json({ turns: [] });
    return HttpResponse.json({ turns: record.turns.map(cloneTurn) });
  }),

  http.post(`${sessionsUrl}/:id/plans/:planId/approve`, ({ params }) => {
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
