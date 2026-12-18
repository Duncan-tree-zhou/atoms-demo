import {
  isMessage,
  isSession,
  parseServerFrame,
  parseServerFrameObject,
} from './frames';
import type { Message, Session } from './types';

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
});
