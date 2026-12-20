import type {
  ProviderUsage,
  SessionRoute,
  SessionRouteConfig,
  SessionUsage,
  UsageSessionsResponse,
} from '@/features/console/admin-types';
import type {
  ActivityItem,
  DeleteProgress,
  JsonValue,
  Message,
  NotificationAvailability,
  NotificationEmailSettings,
  NotificationTelegramSettings,
  NotificationWebhook,
  Plan,
  ProgressSnapshot,
  ServerFrame,
  Session,
  SessionNotifications,
  SiteDataCollection,
  SiteDataRecord,
  SiteDataResponse,
  SiteDataStatsCollection,
  SiteDataStatsResponse,
  TurnRecord,
} from '@/features/console/types';
import type { SiteShareKit, SiteShareUrl } from '@/features/share/share';

export const SESSION_ID = '11111111-1111-4111-8111-111111111111';
export const OTHER_SESSION_ID = '22222222-2222-4222-8222-222222222222';
export const PLAN_ID = '5c2d9a2e-6f14-4c3b-9d1a-2b7e8f0a1c23';

export function makeSession(overrides: Partial<Session> = {}): Session {
  return {
    id: SESSION_ID,
    title: 'New session',
    status: 'idle',
    published_url: null,
    published_at: null,
    last_error: null,
    created_at: '2026-12-18T12:00:00Z',
    updated_at: '2026-12-18T12:00:00Z',
    ...overrides,
  };
}

export function makeMessage(
  id: string,
  role: 'user' | 'assistant',
  content: string,
  created_at = '2026-12-18T12:01:00Z',
  turn_id?: string | null,
): Message {
  return {
    id,
    role,
    content,
    ...(turn_id !== undefined ? { turn_id } : {}),
    created_at,
  };
}

export function makePlan(overrides: Partial<Plan> = {}): Plan {
  const status = overrides.status ?? 'pending';
  const decidedAt =
    overrides.decided_at !== undefined
      ? overrides.decided_at
      : status === 'pending'
        ? null
        : '2026-12-19T04:01:00Z';
  return {
    plan_id: PLAN_ID,
    turn_id: 't1',
    title: 'Cozy tea shop landing page',
    summary:
      'A single responsive page with hero, tea menu, hours, and a story section.',
    steps: [
      {
        id: 'inspect',
        title: 'Review the starter template and requirements',
        detail: null,
      },
      {
        id: 'design',
        title: 'Design the page structure and visual direction',
        detail: 'Warm palette, hero, menu, hours.',
      },
      {
        id: 'build',
        title: 'Build the page',
        detail: null,
      },
    ],
    status,
    created_at: '2026-12-19T04:00:00Z',
    decided_at: decidedAt,
    ...overrides,
  };
}

export function makePlanFrame(
  overrides: {
    session_id?: string;
    turn_id?: string;
    plan?: Partial<Plan>;
  } = {},
): Extract<ServerFrame, { type: 'plan' }> {
  const turnId = overrides.turn_id ?? overrides.plan?.turn_id ?? 't1';
  const plan = makePlan({ ...overrides.plan, turn_id: turnId });
  return {
    type: 'plan',
    session_id: overrides.session_id ?? SESSION_ID,
    turn_id: turnId,
    plan,
  };
}

export function makePersistedThinking(
  step: number,
  text: string,
): Extract<ActivityItem, { kind: 'thinking' }> {
  return { kind: 'thinking', step, text };
}

export function makePersistedToolCall(
  overrides: Partial<Extract<ActivityItem, { kind: 'tool_call' }>> = {},
): Extract<ActivityItem, { kind: 'tool_call' }> {
  return {
    kind: 'tool_call',
    step: 1,
    call_id: 'call-1',
    name: 'read_file',
    arguments: '{"path":"src/App.tsx"}',
    ...overrides,
  };
}

export function makePersistedToolResult(
  overrides: Partial<Extract<ActivityItem, { kind: 'tool_result' }>> = {},
): Extract<ActivityItem, { kind: 'tool_result' }> {
  return {
    kind: 'tool_result',
    step: 1,
    call_id: 'call-1',
    name: 'read_file',
    is_error: false,
    summary: 'Read src/App.tsx',
    ...overrides,
  };
}

export function makeActivitySnapshotFrame(
  overrides: Partial<Extract<ServerFrame, { type: 'activity_snapshot' }>> = {},
): Extract<ServerFrame, { type: 'activity_snapshot' }> {
  return {
    type: 'activity_snapshot',
    session_id: SESSION_ID,
    turn_id: 't1',
    activity: [],
    truncated: false,
    ...overrides,
  };
}

export function makeTurnRecord(
  overrides: Partial<TurnRecord> = {},
): TurnRecord {
  return {
    turn_id: 't1',
    kind: 'planning',
    status: 'completed',
    plan: null,
    progress: null,
    activity: [],
    truncated: false,
    created_at: '2026-12-19T04:00:00Z',
    updated_at: '2026-12-19T04:00:08Z',
    ...overrides,
  };
}

export const publishedUrl = (id = SESSION_ID) =>
  `https://atoms.treezh.com/p/${id}/`;

export const makeThinkingDelta = (
  overrides: Partial<Extract<ServerFrame, { type: 'thinking_delta' }>> = {},
): Extract<ServerFrame, { type: 'thinking_delta' }> => ({
  type: 'thinking_delta',
  turn_id: 't1',
  step: 1,
  text: '',
  ...overrides,
});

export const makeThinkingEnd = (
  overrides: Partial<Extract<ServerFrame, { type: 'thinking_end' }>> = {},
): Extract<ServerFrame, { type: 'thinking_end' }> => ({
  type: 'thinking_end',
  turn_id: 't1',
  step: 1,
  ...overrides,
});

export const makeToolCall = (
  overrides: Partial<Extract<ServerFrame, { type: 'tool_call' }>> = {},
): Extract<ServerFrame, { type: 'tool_call' }> => ({
  type: 'tool_call',
  turn_id: 't1',
  step: 1,
  call_id: 'call-1',
  name: 'read_file',
  arguments: '{"path":"src/App.tsx"}',
  ...overrides,
});

export const makeToolResult = (
  overrides: Partial<Extract<ServerFrame, { type: 'tool_result' }>> = {},
): Extract<ServerFrame, { type: 'tool_result' }> => ({
  type: 'tool_result',
  turn_id: 't1',
  step: 1,
  call_id: 'call-1',
  name: 'read_file',
  is_error: false,
  summary: 'Read src/App.tsx',
  ...overrides,
});

export const DELETE_STEP_DEFAULTS = [
  {
    id: 'take_site_offline' as const,
    label: 'Take website offline',
    status: 'pending' as const,
  },
  {
    id: 'clean_files' as const,
    label: 'Clean session files',
    status: 'pending' as const,
  },
  {
    id: 'remove_config' as const,
    label: 'Remove publication config',
    status: 'pending' as const,
  },
];

export function makeDeleteProgress(
  overrides: Partial<DeleteProgress> = {},
): DeleteProgress {
  return {
    status: 'deleting',
    steps: DELETE_STEP_DEFAULTS.map((step, index) => ({
      ...step,
      status: index === 0 ? ('active' as const) : step.status,
    })),
    current_step: 'take_site_offline',
    ...overrides,
  };
}

export function makeDeleteProgressFrame(
  overrides: Partial<Extract<ServerFrame, { type: 'delete_progress' }>> = {},
): Extract<ServerFrame, { type: 'delete_progress' }> {
  return {
    type: 'delete_progress',
    session_id: SESSION_ID,
    ...makeDeleteProgress(),
    ...overrides,
  };
}

export function makeSessionDeletedFrame(
  sessionId = SESSION_ID,
): Extract<ServerFrame, { type: 'session_deleted' }> {
  return { type: 'session_deleted', session_id: sessionId };
}

export function makeProgress(
  overrides: Partial<ProgressSnapshot> = {},
): ProgressSnapshot {
  return {
    stage: 'analyzing',
    title: 'Working on your request',
    detail: null,
    plan: [],
    status: 'running',
    source: 'derived',
    updated_at: '2026-12-18T12:01:00Z',
    ...overrides,
  };
}

export function makeProgressFrame(
  overrides: Partial<
    Omit<Extract<ServerFrame, { type: 'progress' }>, 'progress'>
  > & { progress?: Partial<ProgressSnapshot> } = {},
): Extract<ServerFrame, { type: 'progress' }> {
  const { progress, ...frame } = overrides;
  return {
    type: 'progress',
    session_id: SESSION_ID,
    turn_id: 't1',
    seq: 1,
    ...frame,
    progress: makeProgress(progress),
  };
}

export function makeSiteDataCollection(
  overrides: Partial<SiteDataCollection> = {},
): SiteDataCollection {
  const name = overrides.name ?? 'submissions';
  return {
    name,
    file: `${name}.jsonl`,
    record_count: 1,
    size_bytes: 128,
    updated_at: '2026-12-19T08:00:00Z',
    ...overrides,
  };
}

export function makeSiteDataRecord(
  overrides: Partial<SiteDataRecord> = {},
): SiteDataRecord {
  const collection = overrides.collection ?? 'submissions';
  return {
    collection,
    file: `${collection}.jsonl`,
    line: 1,
    id: '7c1e8a52-9d3b-4f0a-8c2e-1a5b6c7d8e9f',
    submitted_at: '2026-12-19T08:00:00Z',
    data: { name: 'Ada', email: 'ada@example.com' } satisfies JsonValue,
    ...overrides,
  };
}

export function makeSiteDataResponse(
  overrides: Partial<SiteDataResponse> = {},
): SiteDataResponse {
  return {
    collections: [],
    records: [],
    total_records: 0,
    truncated: false,
    ...overrides,
  };
}

export function makeSiteDataStatsCollection(
  overrides: Partial<SiteDataStatsCollection> = {},
): SiteDataStatsCollection {
  const name = overrides.name ?? 'submissions';
  const recordCount = overrides.record_count ?? 1;
  return {
    name,
    record_count: recordCount,
    size_bytes: overrides.size_bytes ?? 128,
    last_submitted_at:
      overrides.last_submitted_at !== undefined
        ? overrides.last_submitted_at
        : '2026-12-19T08:00:00Z',
    last_24h: overrides.last_24h ?? 1,
    last_7d: overrides.last_7d ?? 1,
    ...overrides,
  };
}

export function makeSiteDataStatsResponse(
  overrides: Partial<SiteDataStatsResponse> = {},
): SiteDataStatsResponse {
  return {
    session_id: SESSION_ID,
    total_records: 0,
    total_last_24h: 0,
    total_last_7d: 0,
    last_submitted_at: null,
    collections: [],
    ...overrides,
  };
}

export function makeNotificationWebhook(
  overrides: Partial<NotificationWebhook> = {},
): NotificationWebhook {
  return {
    url: 'https://hooks.example.com/aether-submissions',
    enabled: true,
    ...overrides,
  };
}

export function makeNotificationEmail(
  overrides: Partial<NotificationEmailSettings> = {},
): NotificationEmailSettings {
  return {
    enabled: false,
    recipients: [],
    ...overrides,
  };
}

export function makeNotificationTelegram(
  overrides: Partial<NotificationTelegramSettings> = {},
): NotificationTelegramSettings {
  return {
    enabled: false,
    chat_ids: [],
    ...overrides,
  };
}

export function makeNotificationAvailability(
  overrides: Partial<NotificationAvailability> = {},
): NotificationAvailability {
  return {
    webhook: true,
    email: false,
    telegram: false,
    ...overrides,
  };
}

export function makeSessionNotifications(
  overrides: Partial<SessionNotifications> = {},
): SessionNotifications {
  const sessionId = overrides.session_id ?? SESSION_ID;
  return {
    session_id: sessionId,
    webhooks: overrides.webhooks ?? [],
    email: overrides.email ?? makeNotificationEmail(),
    telegram: overrides.telegram ?? makeNotificationTelegram(),
    available: overrides.available ?? makeNotificationAvailability(),
  };
}

export function makeProviderUsage(
  overrides: Partial<ProviderUsage> = {},
): ProviderUsage {
  const input = overrides.input_tokens ?? 1000;
  const output = overrides.output_tokens ?? 250;
  return {
    provider: 'deepseek',
    input_tokens: input,
    output_tokens: output,
    cached_input_tokens: overrides.cached_input_tokens ?? 400,
    total_tokens: overrides.total_tokens ?? input + output,
    request_count: overrides.request_count ?? 3,
    last_used_at: overrides.last_used_at ?? '2026-12-20T08:00:00Z',
    ...overrides,
  };
}

export function makeSessionUsage(
  overrides: Partial<SessionUsage> = {},
): SessionUsage {
  const byProvider = overrides.by_provider ?? [];
  const sum = (pick: (item: ProviderUsage) => number): number =>
    byProvider.reduce((total, item) => total + pick(item), 0);
  const lastUsed = byProvider
    .map((item) => item.last_used_at)
    .filter((value): value is string => typeof value === 'string')
    .sort((a, b) => b.localeCompare(a))[0];
  return {
    session_id: SESSION_ID,
    input_tokens: sum((item) => item.input_tokens),
    output_tokens: sum((item) => item.output_tokens),
    cached_input_tokens: sum((item) => item.cached_input_tokens),
    total_tokens: sum((item) => item.total_tokens),
    request_count: sum((item) => item.request_count),
    last_used_at: lastUsed ?? null,
    by_provider: byProvider,
    ...overrides,
  };
}

export function makeUsageSessionsResponse(
  overrides: Partial<UsageSessionsResponse> = {},
): UsageSessionsResponse {
  return {
    providers: ['deepseek'],
    sessions: [],
    ...overrides,
  };
}

function routeOrigin(defaultUrl: string): string {
  try {
    return new URL(defaultUrl).origin;
  } catch {
    return 'https://atoms.treezh.com';
  }
}

export function makeSessionRouteConfig(
  overrides: Partial<SessionRouteConfig> = {},
): SessionRouteConfig {
  const sessionId = overrides.session_id ?? SESSION_ID;
  const defaultUrl = overrides.default_url ?? publishedUrl(sessionId);
  const routeNames = overrides.route_names ?? [];
  const origin = routeOrigin(defaultUrl);
  const routes: SessionRoute[] = overrides.routes ?? [
    ...routeNames.map((name) => ({
      name,
      url: `${origin}/p/${name}/`,
      is_default: false,
    })),
    { name: sessionId, url: defaultUrl, is_default: true },
  ];
  return {
    session_id: sessionId,
    route_names: routeNames,
    default_route_name: sessionId,
    default_url: defaultUrl,
    routes,
    ...overrides,
  };
}

export function makeSiteShareUrl(
  overrides: Partial<SiteShareUrl> = {},
): SiteShareUrl {
  return {
    name: 'petal-pine',
    url: 'https://atoms.treezh.com/p/petal-pine/',
    is_default: false,
    ...overrides,
  };
}

export function makeSiteShareKit(
  overrides: Partial<SiteShareKit> = {},
): SiteShareKit {
  const sessionId = overrides.session_id ?? SESSION_ID;
  const published = overrides.published ?? true;
  const defaultUrl = publishedUrl(sessionId);
  const title = overrides.title ?? 'Petal & Pine';
  return {
    session_id: sessionId,
    published,
    title,
    description: published
      ? overrides.description !== undefined
        ? overrides.description
        : 'Hand-poured candles and seasonal gifts.'
      : null,
    image_url: published
      ? overrides.image_url !== undefined
        ? overrides.image_url
        : `${defaultUrl}share-card.png`
      : null,
    favicon_url: published
      ? overrides.favicon_url !== undefined
        ? overrides.favicon_url
        : `${defaultUrl}favicon.svg`
      : null,
    published_at: published
      ? overrides.published_at !== undefined
        ? overrides.published_at
        : '2026-12-20T12:00:00Z'
      : null,
    urls: published
      ? (overrides.urls ?? [
          {
            name: 'petal-pine',
            url: 'https://atoms.treezh.com/p/petal-pine/',
            is_default: false,
          },
          {
            name: sessionId,
            url: defaultUrl,
            is_default: true,
          },
        ])
      : (overrides.urls ?? []),
  };
}
