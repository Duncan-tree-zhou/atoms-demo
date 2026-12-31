import {
  isMessage,
  isPlan,
  isSession,
  isTurnRecord,
  parseServerFrame,
  parseServerFrameObject,
  readActivityItems,
  readPlan,
  readTurnRecord,
} from './frames';
import type {
  Message,
  Plan,
  ProgressSnapshot,
  Session,
  TurnRecord,
} from './types';

const session: Session = {
  id: 's1',
  title: 'New session',
  status: 'idle',
  published_url: null,
  published_at: null,
  last_error: null,
  created_at: '2026-12-18T12:00:00Z',
  updated_at: '2026-12-18T12:00:00Z',
};

const message: Message = {
  id: 'm1',
  role: 'user',
  content: 'Hello',
  created_at: '2026-12-18T12:01:00Z',
};

describe('Contract frame parsing', () => {
  test('Should validate Session and Message shapes', () => {
    expect(isSession(session)).toBe(true);
    expect(isSession({ ...session, status: 'unknown' })).toBe(false);
    expect(isSession({ ...session, published_url: 1 })).toBe(false);
    expect(isSession(null)).toBe(false);
    expect(isMessage(message)).toBe(true);
    expect(isMessage({ ...message, role: 'system' })).toBe(false);
    expect(isMessage({ ...message, content: 1 })).toBe(false);
  });

  test('Should parse every server frame type', () => {
    const frames = [
      { type: 'ready', session },
      { type: 'user_message', turn_id: 't1', message, client_message_id: 'c1' },
      { type: 'session', session },
      { type: 'status', session_id: 's1', status: 'generating' },
      { type: 'assistant_delta', turn_id: 't1', text: 'Hel' },
      {
        type: 'assistant_message',
        turn_id: 't1',
        message: { ...message, role: 'assistant', content: 'Hello!' },
      },
      {
        type: 'turn_finished',
        turn_id: 't1',
        finish_reason: 'error',
        error: { code: 'model_error', message: 'Model failed' },
      },
      {
        type: 'published',
        session_id: 's1',
        published_url: 'https://atoms.treezh.com/p/s1/',
        published_at: '2026-12-18T12:05:00Z',
      },
      { type: 'error', code: 'internal_error', message: 'Boom' },
    ];
    for (const frame of frames) {
      expect(parseServerFrame(JSON.stringify(frame))).toEqual(frame);
    }
  });

  test('Should handle optional fields and malformed frames', () => {
    expect(
      parseServerFrameObject({
        type: 'user_message',
        turn_id: 't1',
        message,
      }),
    ).toEqual({ type: 'user_message', turn_id: 't1', message });
    expect(
      parseServerFrameObject({
        type: 'turn_finished',
        turn_id: 't1',
        finish_reason: 'completed',
        error: 'ignored',
      }),
    ).toEqual({
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
    });
    expect(
      parseServerFrameObject({ type: 'error', code: 'internal_error' }),
    ).toEqual({ type: 'error', code: 'internal_error', message: '' });

    expect(parseServerFrame('{bad json')).toBeNull();
    expect(parseServerFrame('[]')).toBeNull();
    expect(parseServerFrameObject({ type: 'mystery' })).toBeNull();
    expect(
      parseServerFrameObject({ type: 'status', session_id: 's1', status: 'x' }),
    ).toBeNull();
    expect(
      parseServerFrameObject({ type: 'assistant_delta', turn_id: 't1' }),
    ).toBeNull();
    expect(
      parseServerFrameObject({ type: 'published', session_id: 's1' }),
    ).toBeNull();
    expect(parseServerFrameObject({ type: 'ready', session: {} })).toBeNull();
  });

  test('Should parse live thinking and tool activity frames', () => {
    const frames = [
      { type: 'thinking_delta', turn_id: 't1', step: 1, text: 'Plan ' },
      { type: 'thinking_end', turn_id: 't1', step: 1 },
      {
        type: 'tool_call',
        turn_id: 't1',
        step: 2,
        call_id: 'call-1',
        name: 'read_file',
        // Deliberately truncated raw JSON: arguments is opaque text.
        arguments: '{"path":"src/App.tsx","content":"…[truncated]',
      },
      {
        type: 'tool_result',
        turn_id: 't1',
        step: 2,
        call_id: 'call-1',
        name: 'read_file',
        is_error: false,
        summary: 'Read 42 lines from src/App.tsx',
      },
      {
        type: 'tool_result',
        turn_id: 't1',
        step: 3,
        call_id: 'call-2',
        name: 'build',
        is_error: true,
        summary: 'Command failed with exit code 1',
      },
    ];
    for (const frame of frames) {
      expect(parseServerFrame(JSON.stringify(frame))).toEqual(frame);
    }
  });

  test('Should ignore malformed activity frames', () => {
    // thinking_delta
    expect(
      parseServerFrameObject({
        type: 'thinking_delta',
        turn_id: 't1',
        step: 1,
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_delta',
        turn_id: 't1',
        step: 1,
        text: 42,
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_delta',
        turn_id: 1,
        step: 1,
        text: 'x',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_delta',
        turn_id: 't1',
        step: 1.5,
        text: 'x',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_delta',
        turn_id: 't1',
        step: '1',
        text: 'x',
      }),
    ).toBeNull();

    // thinking_end
    expect(
      parseServerFrameObject({ type: 'thinking_end', turn_id: 't1' }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_end',
        turn_id: 't1',
        step: '1',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'thinking_end',
        turn_id: 't1',
        step: Number.NaN,
      }),
    ).toBeNull();

    // tool_call
    expect(
      parseServerFrameObject({
        type: 'tool_call',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_call',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
        arguments: { path: 'src/App.tsx' },
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_call',
        turn_id: 't1',
        step: 1,
        call_id: 7,
        name: 'read_file',
        arguments: '{}',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_call',
        turn_id: 't1',
        step: '1',
        call_id: 'c1',
        name: 'read_file',
        arguments: '{}',
      }),
    ).toBeNull();

    // tool_result
    expect(
      parseServerFrameObject({
        type: 'tool_result',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
        is_error: 'false',
        summary: 'ok',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_result',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
        is_error: 0,
        summary: 'ok',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_result',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
        is_error: false,
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_result',
        turn_id: 't1',
        step: 1,
        call_id: 'c1',
        name: 'read_file',
        summary: 'ok',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_result',
        turn_id: 't1',
        step: 1.2,
        call_id: 'c1',
        name: 'read_file',
        is_error: false,
        summary: 'ok',
      }),
    ).toBeNull();

    // unknown activity-like types stay ignored
    expect(
      parseServerFrameObject({
        type: 'thinking',
        turn_id: 't1',
        step: 1,
        text: 'x',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'tool_progress',
        turn_id: 't1',
        step: 1,
      }),
    ).toBeNull();
  });

  test('Should parse valid progress frames and normalize bounded plain text', () => {
    const minimal = {
      type: 'progress',
      session_id: 's1',
      turn_id: 't1',
      seq: 1,
      progress: {
        stage: 'analyzing',
        title: 'Working on your request',
        status: 'running',
        source: 'derived',
        updated_at: '2026-12-18T12:00:00Z',
      },
    };
    expect(parseServerFrame(JSON.stringify(minimal))).toEqual({
      ...minimal,
      progress: { ...minimal.progress, detail: null, plan: [] },
    });

    const full = {
      type: 'progress',
      session_id: 's1',
      turn_id: 't1',
      seq: 3,
      progress: {
        stage: 'building',
        title: 'Building your site',
        detail: 'Writing pages and components',
        plan: [
          { id: 'analyze', label: 'Understand request', status: 'done' },
          { id: 'build_1', label: 'Generate pages', status: 'in_progress' },
          { id: 'wrap', label: 'Check the result', status: 'pending' },
        ],
        status: 'running',
        source: 'model',
        updated_at: '2026-12-18T12:00:03Z',
      },
    };
    expect(parseServerFrame(JSON.stringify(full))).toEqual(full);
    expect(
      parseServerFrameObject({
        ...minimal,
        progress: { ...minimal.progress, detail: null, plan: null },
      }),
    ).toEqual({
      ...minimal,
      progress: { ...minimal.progress, detail: null, plan: [] },
    });

    for (const status of ['done', 'error', 'cancelled']) {
      expect(
        parseServerFrameObject({
          ...minimal,
          progress: { ...minimal.progress, status },
        }),
      ).not.toBeNull();
    }

    const spaced = {
      ...minimal,
      progress: {
        ...minimal.progress,
        title: '  Plan \n the\t site  ',
        detail: '  First line\n\nsecond\tline  ',
        plan: [
          {
            id: 'step-1',
            label: '  Read   requirements \n now  ',
            status: 'done',
          },
        ],
      },
    };
    expect(parseServerFrameObject(spaced)).toEqual({
      ...minimal,
      progress: {
        ...minimal.progress,
        title: 'Plan the site',
        detail: 'First line second line',
        plan: [
          { id: 'step-1', label: 'Read requirements now', status: 'done' },
        ],
      },
    });

    const ignored = {
      ...minimal,
      extra: 'ignored',
      progress: {
        ...minimal.progress,
        extra: 1,
        plan: [{ id: 'a1', label: 'Step', status: 'pending', extra: true }],
      },
    };
    expect(parseServerFrameObject(ignored)).toEqual({
      ...minimal,
      progress: {
        ...minimal.progress,
        detail: null,
        plan: [{ id: 'a1', label: 'Step', status: 'pending' }],
      },
    });
  });

  test('Should enforce Unicode code point bounds and plan id rules on progress frames', () => {
    const base = {
      type: 'progress',
      session_id: 's1',
      turn_id: 't1',
      seq: 1,
      progress: {
        stage: 'analyzing',
        title: 'Title',
        detail: null,
        plan: [],
        status: 'running',
        source: 'derived',
        updated_at: '2026-12-18T12:00:00Z',
      },
    };
    const withProgress = (patch: Record<string, unknown>) => ({
      ...base,
      progress: { ...base.progress, ...patch },
    });
    const withPlanItem = (item: Record<string, unknown>) =>
      withProgress({
        plan: [{ id: 'step', label: 'Label', status: 'pending', ...item }],
      });

    // Emoji each count as one Unicode code point even though they are two
    // UTF-16 code units; leading/trailing whitespace is trimmed first.
    expect(
      parseServerFrameObject(
        withProgress({ title: '🚀'.repeat(80), detail: '✨'.repeat(240) }),
      ),
    ).not.toBeNull();
    expect(
      parseServerFrameObject(withProgress({ title: ` ${'🚀'.repeat(80)} ` })),
    ).not.toBeNull();
    expect(
      parseServerFrameObject(withProgress({ title: '🚀'.repeat(81) })),
    ).toBeNull();
    expect(
      parseServerFrameObject(withProgress({ detail: '✨'.repeat(241) })),
    ).toBeNull();
    expect(
      parseServerFrameObject(withPlanItem({ label: '🚀'.repeat(60) })),
    ).not.toBeNull();
    expect(
      parseServerFrameObject(withPlanItem({ label: '🚀'.repeat(61) })),
    ).toBeNull();
    expect(
      parseServerFrameObject(withPlanItem({ id: 'a'.repeat(24) })),
    ).not.toBeNull();
    expect(
      parseServerFrameObject(withPlanItem({ id: 'a'.repeat(25) })),
    ).toBeNull();
    expect(
      parseServerFrameObject(withPlanItem({ id: '0_ok-id' })),
    ).not.toBeNull();
    expect(parseServerFrameObject(withPlanItem({ id: '-bad' }))).toBeNull();
    expect(parseServerFrameObject(withPlanItem({ id: '_bad' }))).toBeNull();
    expect(parseServerFrameObject(withPlanItem({ id: 'Bad' }))).toBeNull();
    expect(
      parseServerFrameObject({
        ...base,
        progress: {
          ...base.progress,
          plan: [
            { id: 'a', label: 'One', status: 'in_progress' },
            { id: 'b', label: 'Two', status: 'in_progress' },
          ],
        },
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        ...base,
        progress: {
          ...base.progress,
          plan: Array.from({ length: 6 }, (_, index) => ({
            id: `s${index}`,
            label: `Step ${index}`,
            status: 'pending',
          })),
        },
      }),
    ).not.toBeNull();
    expect(
      parseServerFrameObject({
        ...base,
        progress: {
          ...base.progress,
          plan: Array.from({ length: 7 }, (_, index) => ({
            id: `s${index}`,
            label: `Step ${index}`,
            status: 'pending',
          })),
        },
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        ...base,
        progress: {
          ...base.progress,
          plan: [
            { id: 'dup', label: 'One', status: 'pending' },
            { id: 'dup', label: 'Two', status: 'done' },
          ],
        },
      }),
    ).toBeNull();
  });

  test('Should ignore malformed progress frames', () => {
    const base = {
      type: 'progress',
      session_id: 's1',
      turn_id: 't1',
      seq: 1,
      progress: {
        stage: 'analyzing',
        title: 'Title',
        detail: null,
        plan: [],
        status: 'running',
        source: 'derived',
        updated_at: '2026-12-18T12:00:00Z',
      },
    };
    const withFrame = (patch: Record<string, unknown>) => ({
      ...base,
      ...patch,
    });
    const withProgress = (patch: Record<string, unknown>) => ({
      ...base,
      progress: { ...base.progress, ...patch },
    });
    const withPlan = (plan: unknown) => withProgress({ plan });

    const malformed = [
      null,
      [],
      withFrame({ session_id: '' }),
      withFrame({ session_id: '   ' }),
      withFrame({ session_id: 1 }),
      withFrame({ session_id: null }),
      withFrame({ turn_id: '' }),
      withFrame({ turn_id: '  ' }),
      withFrame({ turn_id: 1 }),
      withFrame({ turn_id: undefined }),
      withFrame({ seq: 0 }),
      withFrame({ seq: -1 }),
      withFrame({ seq: 1.5 }),
      withFrame({ seq: '1' }),
      withFrame({ seq: true }),
      withFrame({ seq: Number.NaN }),
      withFrame({ seq: undefined }),
      withFrame({ progress: null }),
      withFrame({ progress: [] }),
      withFrame({ progress: 'progress' }),
      withProgress({ stage: 'unknown' }),
      withProgress({ stage: undefined }),
      withProgress({ title: '' }),
      withProgress({ title: '   ' }),
      withProgress({ title: 42 }),
      withProgress({ title: undefined }),
      withProgress({ detail: 42 }),
      withProgress({ detail: true }),
      withProgress({ detail: {} }),
      withPlan('not-an-array'),
      withPlan({ length: 1 }),
      withPlan([null]),
      withPlan(['item']),
      withPlan([[{ id: 'a', label: 'A', status: 'pending' }]]),
      withPlan([{ id: '', label: 'A', status: 'pending' }]),
      withPlan([{ id: 'a', label: '', status: 'pending' }]),
      withPlan([{ id: 'a', label: '   ', status: 'pending' }]),
      withPlan([{ id: 'a', label: 42, status: 'pending' }]),
      withPlan([{ id: 'a', label: 'A', status: 'active' }]),
      withPlan([{ id: 'a', label: 'A' }]),
      withPlan([{ id: 1, label: 'A', status: 'pending' }]),
      withPlan([{ label: 'A', status: 'pending' }]),
      withProgress({ status: 'pending' }),
      withProgress({ status: 'failed' }),
      withProgress({ status: undefined }),
      withProgress({ source: 'human' }),
      withProgress({ source: undefined }),
      withProgress({ updated_at: '' }),
      withProgress({ updated_at: '   ' }),
      withProgress({ updated_at: 1 }),
      withProgress({ updated_at: 'not-a-timestamp' }),
      withProgress({ updated_at: '2026-12-18' }),
      withProgress({ updated_at: '2026-12-18T12:00:00' }),
      withProgress({ updated_at: undefined }),
    ];
    for (const frame of malformed) {
      expect(parseServerFrameObject(frame)).toBeNull();
    }
    expect(
      parseServerFrameObject({
        ...base,
        progress: withProgress({ stage: 'planning' }).progress,
      }),
    ).not.toBeNull();
  });

  test('Should validate new deletion statuses on Session objects', () => {
    for (const status of ['deleting', 'delete_ready', 'delete_failed']) {
      expect(isSession({ ...session, status })).toBe(true);
    }
  });

  test('Should parse valid delete_progress and session_deleted frames', () => {
    const steps = [
      {
        id: 'take_site_offline',
        label: 'Take website offline',
        status: 'active',
      },
      {
        id: 'clean_files',
        label: 'Clean session files',
        status: 'pending',
      },
      {
        id: 'remove_config',
        label: 'Remove publication config',
        status: 'pending',
      },
    ];
    const deleting = {
      type: 'delete_progress',
      session_id: 's1',
      status: 'deleting',
      steps,
      current_step: 'take_site_offline',
    };
    expect(parseServerFrame(JSON.stringify(deleting))).toEqual(deleting);

    const customLabels = {
      ...deleting,
      steps: [
        { ...steps[0], label: 'Server label: offline' },
        steps[1],
        steps[2],
      ],
    };
    expect(parseServerFrameObject(customLabels)).toEqual(customLabels);

    const ready = {
      type: 'delete_progress',
      session_id: 's1',
      status: 'delete_ready',
      steps: [
        {
          id: 'take_site_offline',
          label: 'Take website offline',
          status: 'done',
        },
        { id: 'clean_files', label: 'Clean session files', status: 'done' },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'done',
        },
      ],
      current_step: null,
    };
    expect(parseServerFrame(JSON.stringify(ready))).toEqual(ready);

    const failed = {
      type: 'delete_progress',
      session_id: 's1',
      status: 'delete_failed',
      steps: [
        {
          id: 'take_site_offline',
          label: 'Take website offline',
          status: 'done',
        },
        {
          id: 'clean_files',
          label: 'Clean session files',
          status: 'error',
          error: 'Workspace files are busy',
        },
        {
          id: 'remove_config',
          label: 'Remove publication config',
          status: 'pending',
        },
      ],
      current_step: 'clean_files',
      error: { step: 'clean_files', message: 'Workspace files are busy' },
    };
    expect(parseServerFrame(JSON.stringify(failed))).toEqual(failed);

    const deleted = { type: 'session_deleted', session_id: 's1' };
    expect(parseServerFrame(JSON.stringify(deleted))).toEqual(deleted);
  });

  test('Should ignore malformed delete_progress and session_deleted frames', () => {
    const steps = [
      {
        id: 'take_site_offline',
        label: 'Take website offline',
        status: 'done',
      },
      {
        id: 'clean_files',
        label: 'Clean session files',
        status: 'active',
      },
      {
        id: 'remove_config',
        label: 'Remove publication config',
        status: 'pending',
      },
    ];
    const base = {
      type: 'delete_progress',
      session_id: 's1',
      status: 'deleting',
      steps,
      current_step: 'clean_files',
    };
    expect(parseServerFrameObject(base)).toEqual(base);

    const malformed = [
      { ...base, session_id: 1 },
      { ...base, session_id: undefined },
      { ...base, status: 'deleted' },
      { ...base, status: 'idle' },
      { ...base, steps: 'not-an-array' },
      { ...base, steps: steps.slice(0, 2) },
      {
        ...base,
        steps: [{ ...steps[0], id: 'remove_config' }, steps[1], steps[2]],
      },
      {
        ...base,
        steps: [steps[0], { ...steps[1], id: 'unknown_step' }, steps[2]],
      },
      {
        ...base,
        steps: [steps[0], { ...steps[1], status: 'running' }, steps[2]],
      },
      {
        ...base,
        steps: [steps[0], { ...steps[1], label: 42 }, steps[2]],
      },
      {
        ...base,
        steps: [steps[0], { ...steps[1], error: 7 }, steps[2]],
      },
      { ...base, error: 'bad error' },
      { ...base, error: null },
      { ...base, error: { step: 'clean_files' } },
      { ...base, error: { step: 'unknown', message: 'Boom' } },
      { ...base, error: { step: 'clean_files', message: 5 } },
      { ...base, current_step: 'unknown' },
      { ...base, current_step: 2 },
      {
        type: 'delete_progress',
        session_id: 's1',
        status: 'deleting',
        steps,
      },
    ];
    for (const frame of malformed) {
      expect(parseServerFrameObject(frame)).toBeNull();
    }
    expect(parseServerFrame('{"type":"delete_progress"')).toBeNull();

    expect(parseServerFrameObject({ type: 'session_deleted' })).toBeNull();
    expect(
      parseServerFrameObject({ type: 'session_deleted', session_id: 1 }),
    ).toBeNull();
    expect(
      parseServerFrameObject({ type: 'session_deleted', session_id: null }),
    ).toBeNull();
  });

  test('Should ignore delete_progress frames with contradictory status, step or error fields', () => {
    const doneSteps = [
      {
        id: 'take_site_offline',
        label: 'Take website offline',
        status: 'done',
      },
      { id: 'clean_files', label: 'Clean session files', status: 'done' },
      {
        id: 'remove_config',
        label: 'Remove publication config',
        status: 'done',
      },
    ];
    const pendingSteps = [
      {
        id: 'take_site_offline',
        label: 'Take website offline',
        status: 'pending',
      },
      { id: 'clean_files', label: 'Clean session files', status: 'pending' },
      {
        id: 'remove_config',
        label: 'Remove publication config',
        status: 'pending',
      },
    ];
    const activeSteps = [
      {
        id: 'take_site_offline',
        label: 'Take website offline',
        status: 'active',
      },
      { id: 'clean_files', label: 'Clean session files', status: 'pending' },
      {
        id: 'remove_config',
        label: 'Remove publication config',
        status: 'pending',
      },
    ];
    const failedSteps = [
      {
        id: 'take_site_offline',
        label: 'Take website offline',
        status: 'done',
      },
      {
        id: 'clean_files',
        label: 'Clean session files',
        status: 'error',
        error: 'Permission denied',
      },
      {
        id: 'remove_config',
        label: 'Remove publication config',
        status: 'pending',
      },
    ];
    const baseReady = {
      type: 'delete_progress',
      session_id: 's1',
      status: 'delete_ready',
      steps: doneSteps,
      current_step: null,
    };
    const baseDeleting = {
      type: 'delete_progress',
      session_id: 's1',
      status: 'deleting',
      steps: activeSteps,
      current_step: 'take_site_offline',
    };
    const baseFailed = {
      type: 'delete_progress',
      session_id: 's1',
      status: 'delete_failed',
      steps: failedSteps,
      current_step: 'clean_files',
      error: { step: 'clean_files', message: 'Permission denied' },
    };
    expect(parseServerFrameObject(baseReady)).toEqual(baseReady);
    expect(parseServerFrameObject(baseDeleting)).toEqual(baseDeleting);
    expect(parseServerFrameObject(baseFailed)).toEqual(baseFailed);

    const inconsistent = [
      // delete_ready must be all done with null current_step and no error.
      { ...baseReady, steps: pendingSteps },
      { ...baseReady, steps: activeSteps },
      { ...baseReady, current_step: 'take_site_offline' },
      { ...baseReady, error: { step: 'take_site_offline', message: 'Boom' } },
      {
        ...baseReady,
        steps: [
          doneSteps[0],
          doneSteps[1],
          { ...doneSteps[2], status: 'error', error: 'Boom' },
        ],
      },
      // deleting must have exactly one matching active step, ordered progress
      // and no error fields.
      { ...baseDeleting, steps: pendingSteps, current_step: null },
      { ...baseDeleting, steps: pendingSteps },
      { ...baseDeleting, current_step: 'clean_files' },
      { ...baseDeleting, current_step: null },
      {
        ...baseDeleting,
        steps: [activeSteps[0], activeSteps[0], activeSteps[2]],
        current_step: 'take_site_offline',
      },
      {
        ...baseDeleting,
        steps: [
          { ...activeSteps[0], status: 'pending' },
          { ...activeSteps[1], status: 'active' },
          activeSteps[2],
        ],
        current_step: 'clean_files',
      },
      {
        ...baseDeleting,
        steps: [activeSteps[0], doneSteps[1], activeSteps[2]],
      },
      {
        ...baseDeleting,
        error: { step: 'take_site_offline', message: 'Boom' },
      },
      {
        ...baseDeleting,
        steps: [
          activeSteps[0],
          { ...activeSteps[1], status: 'error', error: 'Boom' },
          activeSteps[2],
        ],
      },
      {
        ...baseDeleting,
        steps: [
          activeSteps[0],
          { ...activeSteps[1], error: 'Unexpected error field' },
          activeSteps[2],
        ],
      },
      // delete_failed must carry a matching failing step and top-level error.
      {
        type: 'delete_progress',
        session_id: 's1',
        status: 'delete_failed',
        steps: failedSteps,
        current_step: 'clean_files',
      },
      { ...baseFailed, error: undefined },
      { ...baseFailed, current_step: null },
      { ...baseFailed, current_step: 'take_site_offline' },
      {
        ...baseFailed,
        error: { step: 'take_site_offline', message: 'Permission denied' },
      },
      {
        ...baseFailed,
        error: { step: 'clean_files', message: '   ' },
      },
      {
        ...baseFailed,
        steps: [
          failedSteps[0],
          { ...failedSteps[1], error: undefined },
          failedSteps[2],
        ],
      },
      {
        ...baseFailed,
        steps: [
          failedSteps[0],
          { ...failedSteps[1], error: '   ' },
          failedSteps[2],
        ],
      },
      {
        ...baseFailed,
        steps: [
          { ...failedSteps[0], status: 'pending' },
          failedSteps[1],
          failedSteps[2],
        ],
      },
      {
        ...baseFailed,
        steps: [
          failedSteps[0],
          failedSteps[1],
          { ...failedSteps[2], status: 'done' },
        ],
      },
      {
        ...baseFailed,
        steps: [
          {
            id: 'take_site_offline',
            label: 'Take website offline',
            status: 'error',
            error: 'Permission denied',
          },
          failedSteps[1],
          failedSteps[2],
        ],
      },
      {
        ...baseFailed,
        steps: [
          failedSteps[0],
          { ...failedSteps[1], status: 'pending' },
          failedSteps[2],
        ],
      },
    ];
    for (const frame of inconsistent) {
      expect(parseServerFrameObject(frame)).toBeNull();
    }
  });

  test('Should validate Message.turn_id and optional turn_kind fields', () => {
    expect(isMessage(message)).toBe(true);
    expect(isMessage({ ...message, turn_id: null })).toBe(true);
    expect(isMessage({ ...message, turn_id: 't1' })).toBe(true);
    expect(isMessage({ ...message, turn_id: '' })).toBe(false);
    expect(isMessage({ ...message, turn_id: '   ' })).toBe(false);
    expect(isMessage({ ...message, turn_id: 7 })).toBe(false);

    expect(
      parseServerFrameObject({
        type: 'user_message',
        turn_id: 't1',
        turn_kind: 'planning',
        message: { ...message, turn_id: 't1' },
      }),
    ).toEqual({
      type: 'user_message',
      turn_id: 't1',
      turn_kind: 'planning',
      message: { ...message, turn_id: 't1' },
    });
    expect(
      parseServerFrameObject({
        type: 'user_message',
        turn_id: 't1',
        turn_kind: 'execution',
        message,
      }),
    ).toMatchObject({ turn_kind: 'execution' });
    expect(
      parseServerFrameObject({
        type: 'user_message',
        turn_id: 't1',
        turn_kind: 'mystery',
        message,
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        type: 'turn_finished',
        turn_id: 't1',
        finish_reason: 'completed',
        turn_kind: 'planning',
      }),
    ).toEqual({
      type: 'turn_finished',
      turn_id: 't1',
      finish_reason: 'completed',
      turn_kind: 'planning',
    });
    expect(
      parseServerFrameObject({
        type: 'turn_finished',
        turn_id: 't1',
        finish_reason: 'completed',
        turn_kind: 'other',
      }),
    ).toBeNull();
  });

  test('Should validate Plan bounds, unique steps, enums and timestamps', () => {
    const plan: Plan = {
      plan_id: 'plan-1',
      turn_id: 't1',
      title: '  Cozy \n tea  shop  ',
      summary: ' A single responsive page. ',
      steps: [
        { id: 'inspect', title: ' Review  template ', detail: null },
        {
          id: 'build',
          title: 'Build page',
          detail: '  Warm \t palette  ',
        },
      ],
      status: 'pending',
      created_at: '2026-12-19T04:00:00Z',
      decided_at: null,
    };
    expect(isPlan(plan)).toBe(true);
    expect(readPlan(plan)).toEqual({
      ...plan,
      title: 'Cozy tea shop',
      summary: 'A single responsive page.',
      steps: [
        { id: 'inspect', title: 'Review template', detail: null },
        { id: 'build', title: 'Build page', detail: 'Warm palette' },
      ],
    });
    // Omitted detail and unknown extra fields are tolerated/ignored.
    expect(
      readPlan({
        ...plan,
        extra: true,
        steps: [
          { id: 'a', title: 'Step', extra: 1 },
          { id: 'b', title: 'Step 2', detail: undefined },
        ],
      }),
    ).toMatchObject({
      steps: [
        { id: 'a', title: 'Step', detail: null },
        { id: 'b', title: 'Step 2', detail: null },
      ],
    });

    for (const status of ['approved', 'superseded'] as const) {
      const decided = {
        ...plan,
        status,
        decided_at: '2026-12-19T04:05:00Z',
      };
      expect(readPlan(decided)?.status).toBe(status);
      expect(readPlan({ ...decided, decided_at: null })).toBeNull();
    }
    expect(
      readPlan({
        ...plan,
        status: 'pending',
        decided_at: '2026-12-19T04:05:00Z',
      }),
    ).toBeNull();
    expect(
      readPlan({ ...plan, status: 'pending', decided_at: 'x' }),
    ).toBeNull();
    expect(readPlan({ ...plan, status: 'unknown' })).toBeNull();
    expect(readPlan({ ...plan, created_at: 'not-a-date' })).toBeNull();

    // Title/summary/step bounds use Unicode code points.
    expect(readPlan({ ...plan, title: '😀'.repeat(120) })).not.toBeNull();
    expect(readPlan({ ...plan, title: '😀'.repeat(121) })).toBeNull();
    expect(readPlan({ ...plan, summary: 's'.repeat(400) })).not.toBeNull();
    expect(readPlan({ ...plan, summary: 's'.repeat(401) })).toBeNull();
    expect(readPlan({ ...plan, summary: '   ' })).toBeNull();
    expect(readPlan({ ...plan, title: '  ' })).toBeNull();

    // Steps count/id rules.
    expect(readPlan({ ...plan, steps: [] })).toBeNull();
    expect(
      readPlan({
        ...plan,
        steps: Array.from({ length: 9 }, (_, index) => ({
          id: `s${index}`,
          title: 'Step',
          detail: null,
        })),
      }),
    ).toBeNull();
    expect(
      readPlan({
        ...plan,
        steps: Array.from({ length: 8 }, (_, index) => ({
          id: `s${index}`,
          title: 'Step',
          detail: null,
        })),
      }),
    ).not.toBeNull();
    expect(
      readPlan({
        ...plan,
        steps: [
          { id: 'same', title: 'One', detail: null },
          { id: 'same', title: 'Two', detail: null },
        ],
      }),
    ).toBeNull();
    for (const id of ['Upper', '-bad', 'a'.repeat(25), 'has space', '']) {
      expect(
        readPlan({
          ...plan,
          steps: [{ id, title: 'Step', detail: null }],
        }),
      ).toBeNull();
    }
    expect(
      readPlan({
        ...plan,
        steps: [{ id: 'a-1_b', title: 'Step', detail: null }],
      }),
    ).not.toBeNull();
    expect(
      readPlan({
        ...plan,
        steps: [{ id: 'a', title: 't'.repeat(81), detail: null }],
      }),
    ).toBeNull();
    expect(
      readPlan({
        ...plan,
        steps: [{ id: 'a', title: 'Step', detail: 'd'.repeat(241) }],
      }),
    ).toBeNull();
    expect(
      readPlan({
        ...plan,
        steps: [{ id: 'a', title: 'Step', detail: 'd'.repeat(240) }],
      }),
    ).not.toBeNull();
    expect(
      readPlan({
        ...plan,
        steps: [{ id: 'a', title: 'Step', detail: 123 }],
      }),
    ).toBeNull();
    expect(readPlan({ ...plan, plan_id: '' })).toBeNull();
    expect(readPlan({ ...plan, turn_id: '' })).toBeNull();
    expect(readPlan(null)).toBeNull();
  });

  test('Should parse and validate plan frames strictly', () => {
    const plan: Plan = {
      plan_id: 'plan-1',
      turn_id: 't1',
      title: 'Plan title',
      summary: 'Plan summary',
      steps: [{ id: 'a', title: 'Step A', detail: null }],
      status: 'pending',
      created_at: '2026-12-19T04:00:00Z',
      decided_at: null,
    };
    const frame = {
      type: 'plan',
      session_id: 's1',
      turn_id: 't1',
      plan,
    };
    expect(parseServerFrame(JSON.stringify(frame))).toEqual(frame);
    expect(
      parseServerFrameObject({
        ...frame,
        plan: {
          ...plan,
          status: 'approved',
          decided_at: '2026-12-19T04:01:00Z',
        },
      }),
    ).toMatchObject({ type: 'plan', turn_id: 't1' });
    // Mismatched turn ids and malformed fields are ignored.
    expect(
      parseServerFrameObject({
        ...frame,
        turn_id: 'other',
      }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        ...frame,
        session_id: '',
      }),
    ).toBeNull();
    expect(parseServerFrameObject({ ...frame, plan: {} })).toBeNull();
    expect(
      parseServerFrameObject({ ...frame, plan: { ...plan, steps: [] } }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        ...frame,
        plan: { ...plan, title: 'x'.repeat(121) },
      }),
    ).toBeNull();
  });

  test('Should validate persisted activity items and activity_snapshot frames', () => {
    const items = [
      { kind: 'thinking', step: 1, text: 'Thinking text' },
      {
        kind: 'tool_call',
        step: 2,
        call_id: 'call-1',
        name: 'read',
        arguments: '{"path":"a.ts"}',
      },
      {
        kind: 'tool_result',
        step: 2,
        call_id: 'call-1',
        name: 'read',
        is_error: false,
        summary: 'ok',
      },
      {
        kind: 'tool_result',
        step: 3,
        call_id: 'orphan',
        name: 'unknown',
        is_error: true,
        summary: 'failed',
      },
    ];
    expect(readActivityItems(items)).toEqual(items);
    expect(readActivityItems([])).toEqual([]);
    expect(
      readActivityItems(Array.from({ length: 200 }, () => items[0])),
    ).toHaveLength(200);
    expect(
      readActivityItems(Array.from({ length: 201 }, () => items[0])),
    ).toBeNull();
    expect(readActivityItems('x')).toBeNull();

    const malformed = [
      null,
      {},
      { kind: 'mystery', step: 1, text: 'x' },
      { kind: 'thinking', step: 1.5, text: 'x' },
      { kind: 'thinking', step: '1', text: 'x' },
      { kind: 'thinking', step: 1, text: 1 },
      { kind: 'thinking', step: 1, text: 'x'.repeat(8001) },
      {
        kind: 'tool_call',
        step: 1,
        call_id: '',
        name: 'read',
        arguments: '',
      },
      {
        kind: 'tool_call',
        step: 1,
        call_id: 'c',
        name: 'n'.repeat(201),
        arguments: '',
      },
      {
        kind: 'tool_call',
        step: 1,
        call_id: 'c',
        name: 'read',
        arguments: 'a'.repeat(4001),
      },
      {
        kind: 'tool_call',
        step: 1,
        call_id: 'c',
        name: 'read',
        arguments: 12,
      },
      {
        kind: 'tool_result',
        step: 1,
        call_id: 'c',
        name: 'read',
        is_error: 'false',
        summary: 'ok',
      },
      {
        kind: 'tool_result',
        step: 1,
        call_id: 'c',
        name: 'read',
        is_error: false,
        summary: 's'.repeat(1001),
      },
      {
        kind: 'tool_result',
        step: 1,
        call_id: 'c',
        name: 'read',
        is_error: false,
      },
    ];
    for (const item of malformed) {
      expect(readActivityItems([item])).toBeNull();
    }
    expect(
      readActivityItems([
        { kind: 'thinking', step: 1, text: 'x'.repeat(8000) },
        {
          kind: 'tool_call',
          step: 1,
          call_id: 'c',
          name: 'read',
          arguments: 'a'.repeat(4000),
        },
        {
          kind: 'tool_result',
          step: 1,
          call_id: 'c',
          name: 'read',
          is_error: false,
          summary: 's'.repeat(1000),
        },
      ]),
    ).toHaveLength(3);

    // Extra fields are ignored in normalized items/frames.
    expect(
      readActivityItems([
        { kind: 'thinking', step: 1, text: 'x', extra: true },
      ]),
    ).toEqual([{ kind: 'thinking', step: 1, text: 'x' }]);

    // Empty/whitespace persisted tool names normalize to "unknown", matching
    // the live frame/orphan fallback instead of rejecting the whole row.
    expect(
      readActivityItems([
        {
          kind: 'tool_call',
          step: 1,
          call_id: 'c',
          name: '',
          arguments: '{}',
        },
        {
          kind: 'tool_result',
          step: 1,
          call_id: 'c',
          name: '   ',
          is_error: false,
          summary: 'ok',
        },
      ]),
    ).toEqual([
      {
        kind: 'tool_call',
        step: 1,
        call_id: 'c',
        name: 'unknown',
        arguments: '{}',
      },
      {
        kind: 'tool_result',
        step: 1,
        call_id: 'c',
        name: 'unknown',
        is_error: false,
        summary: 'ok',
      },
    ]);

    const snapshot = {
      type: 'activity_snapshot',
      session_id: 's1',
      turn_id: 't1',
      activity: items,
      truncated: true,
    };
    expect(parseServerFrameObject(snapshot)).toEqual(snapshot);
    expect(
      parseServerFrameObject({ ...snapshot, activity: [], truncated: false }),
    ).toEqual({ ...snapshot, activity: [], truncated: false });
    expect(
      parseServerFrameObject({
        ...snapshot,
        activity: [
          {
            kind: 'tool_result',
            step: 1,
            call_id: 'c',
            name: '',
            is_error: true,
            summary: 'failed',
          },
        ],
        truncated: false,
      }),
    ).toMatchObject({
      activity: [{ kind: 'tool_result', name: 'unknown', is_error: true }],
    });
    expect(
      parseServerFrameObject({ ...snapshot, truncated: 'true' }),
    ).toBeNull();
    expect(
      parseServerFrameObject({ ...snapshot, truncated: undefined }),
    ).toBeNull();
    expect(parseServerFrameObject({ ...snapshot, activity: 'x' })).toBeNull();
    expect(
      parseServerFrameObject({ ...snapshot, activity: [null] }),
    ).toBeNull();
    expect(
      parseServerFrameObject({
        ...snapshot,
        activity: Array.from({ length: 201 }, () => items[0]),
      }),
    ).toBeNull();
    expect(parseServerFrameObject({ ...snapshot, turn_id: '' })).toBeNull();
    expect(parseServerFrameObject({ ...snapshot, session_id: '' })).toBeNull();
  });

  test('Should validate Turn records including plan/progress/activity consistency', () => {
    const plan: Plan = {
      plan_id: 'plan-1',
      turn_id: 't1',
      title: 'Plan title',
      summary: 'Plan summary',
      steps: [{ id: 'a', title: 'Step A', detail: 'Detail' }],
      status: 'approved',
      created_at: '2026-12-19T04:00:00Z',
      decided_at: '2026-12-19T04:01:00Z',
    };
    const progress: ProgressSnapshot = {
      stage: 'analyzing',
      title: 'Planning',
      detail: null,
      plan: [],
      status: 'done',
      source: 'derived',
      updated_at: '2026-12-19T04:00:08Z',
    };
    const turn: TurnRecord = {
      turn_id: 't1',
      kind: 'planning',
      status: 'completed',
      plan,
      progress,
      activity: [
        { kind: 'thinking', step: 1, text: 'Thought' },
        {
          kind: 'tool_call',
          step: 1,
          call_id: 'c1',
          name: 'read',
          arguments: '{}',
        },
      ],
      truncated: true,
      created_at: '2026-12-19T04:00:00Z',
      updated_at: '2026-12-19T04:00:08Z',
    };
    expect(isTurnRecord(turn)).toBe(true);
    expect(readTurnRecord(turn)).toEqual(turn);
    expect(
      readTurnRecord({
        ...turn,
        kind: 'execution',
        plan: null,
      }),
    ).toMatchObject({ kind: 'execution', plan: null });
    expect(
      readTurnRecord({
        ...turn,
        progress: null,
        plan: null,
        activity: [],
        truncated: false,
      }),
    ).toMatchObject({ progress: null, plan: null, activity: [] });

    for (const malformed of [
      null,
      {},
      { ...turn, turn_id: '' },
      { ...turn, kind: 'unknown' },
      { ...turn, status: 'paused' },
      { ...turn, truncated: 'false' },
      { ...turn, created_at: 'yesterday' },
      { ...turn, updated_at: 'yesterday' },
      { ...turn, plan: { ...plan, turn_id: 'other' } },
      { ...turn, kind: 'execution', plan },
      { ...turn, kind: 'execution', plan: null, activity: [{ kind: 'bad' }] },
      { ...turn, progress: { ...progress, stage: 'unknown' } },
      { ...turn, activity: 'nope' },
      {
        ...turn,
        activity: Array.from({ length: 201 }, () => turn.activity[0]),
      },
    ]) {
      expect(readTurnRecord(malformed)).toBeNull();
    }
    expect(
      readTurnRecord({
        ...turn,
        plan: { ...plan, status: 'pending', decided_at: null },
        progress: null,
      }),
    ).not.toBeNull();
  });

  test('Should parse valid asset_updated and asset_deleted frames and reject malformed ones', () => {
    const asset = {
      id: '4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d',
      session_id: 's1',
      kind: 'image',
      status: 'ready',
      display_name: 'Hero Coffee Pour',
      original_filename: 'hero-coffee.jpg',
      mime_type: 'image/jpeg',
      size_bytes: 1_398_400,
      sha256:
        'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
      width: 2400,
      height: 1600,
      duration_ms: null,
      alt_text: 'Barista pouring latte art',
      tags: ['hero', 'coffee'],
      error_code: null,
      error_message: null,
      variants: [
        {
          name: 'thumb',
          mime_type: 'image/webp',
          size_bytes: 24_510,
          width: 480,
          height: 320,
          duration_ms: null,
          content_url:
            '/api/sessions/s1/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=thumb',
        },
      ],
      created_at: '2026-12-30T10:00:00Z',
      updated_at: '2026-12-30T10:00:03Z',
    };

    const updated = { type: 'asset_updated', session_id: 's1', asset };
    expect(parseServerFrame(JSON.stringify(updated))).toEqual(updated);

    const deleted = {
      type: 'asset_deleted',
      session_id: 's1',
      asset_id: asset.id,
    };
    expect(parseServerFrame(JSON.stringify(deleted))).toEqual(deleted);

    for (const bad of [
      { type: 'asset_updated', session_id: 's1', asset: null },
      {
        type: 'asset_updated',
        session_id: 's2',
        asset,
      },
      {
        type: 'asset_updated',
        session_id: 's1',
        asset: { ...asset, kind: 'audio' },
      },
      {
        type: 'asset_updated',
        session_id: 's1',
        asset: { ...asset, sha256: 'not-a-hex-sha' },
      },
      { type: 'asset_deleted', session_id: '', asset_id: asset.id },
      { type: 'asset_deleted', session_id: 's1', asset_id: '' },
      { type: 'asset_deleted', session_id: 's1' },
    ]) {
      expect(parseServerFrameObject(bad)).toBeNull();
    }
  });
});
