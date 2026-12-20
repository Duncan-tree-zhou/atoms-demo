// Trusted, always-available Atoms plan proposal control tool.
// It has no filesystem, network, or secret access. Raw model input is
// validated synchronously; a valid planning-turn call emits one internal
// JSON-RPC notification and returns a normal non-error JSON tool result.

export const name = 'atoms-propose-plan';
export const inject = ['tools'];

const STEP_ID_RE = /^[a-z0-9][a-z0-9_-]{0,23}$/;
const MAX_TITLE = 120;
const MAX_SUMMARY = 400;
const MAX_STEPS = 8;
const MAX_STEP_TITLE = 80;
const MAX_STEP_DETAIL = 240;

const PLAN_EXAMPLE =
  'propose_plan({"title":"Cozy tea shop landing page",' +
  '"summary":"A single responsive page with a hero, tea menu, hours, and a simple story section.",' +
  '"steps":[{"id":"inspect","title":"Review the starter and requirements","detail":null},' +
  '{"id":"design","title":"Design the page structure and visual direction","detail":"Warm palette, hero, menu, hours."},' +
  '{"id":"build","title":"Build the page","detail":null}]})';

const GUIDANCE_TEXT =
  '### Proposing a plan before implementation (mandatory in planning mode)\n' +
  'You are in read-only planning mode. Inspect the requirements and starter briefly using only ' +
  'read-only tools (read, glob, grep, read_image), then before attempting any implementation call ' +
  '`propose_plan` with a concise overall plan tailored to the request: title (1-120 chars), ' +
  '1-2 sentence summary (1-400 chars), and 3-8 concrete steps (each unique id, title, optional detail). ' +
  'Write in the user\'s language, plain non-technical text; never include commands, file paths, ' +
  'raw chain-of-thought, internal errors, or secrets. Never claim implementation is done. ' +
  'After proposing, end your turn briefly and wait for the user to approve the plan or request changes. ' +
  'A second call in the same planning turn replaces the earlier plan. ' +
  'Write plan titles, summaries, step titles, and details with plain characters (&, <, >, ", \'): ' +
  'use "Chapter & Chat" instead of "Chapter &amp; Chat" or "&lt;"; ' +
  'never emit HTML entities or HTML markup.\n' +
  'Example: ' + PLAN_EXAMPLE;

const TOOL_DESCRIPTION =
  'Propose an implementation plan for user approval during a planning turn. ' +
  'Use it after a brief read-only inspection and before any implementation: provide a concise ' +
  'title (1-120 chars), a 1-2 sentence summary (1-400 chars), and 3-8 concrete steps with unique ' +
  'ids, short titles, and optional details, in the user\'s language as plain non-technical text ' +
  'without commands, file paths, internal errors, raw chain-of-thought, or secrets. After proposing, ' +
  'end the turn briefly and wait for approval. Use plain characters (&, <, >, ", \') in titles, ' +
  'summaries, and steps (write "Chapter & Chat" not "Chapter &amp; Chat" or "&lt;"); never emit ' +
  'HTML entities or HTML markup. In execution turns this tool returns ' +
  'plan_not_allowed_in_execution. Example: ' + PLAN_EXAMPLE;

function isPlainObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function normalizeText(value) {
  return value.replace(/\s+/gu, ' ').trim();
}

function charLength(value) {
  return Array.from(value).length;
}

function hasUnpairedSurrogate(value) {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code >= 0xd800 && code <= 0xdbff) {
      if (index + 1 >= value.length) return true;
      const next = value.charCodeAt(index + 1);
      if (next < 0xdc00 || next > 0xdfff) return true;
      index += 1;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      return true;
    }
  }
  return false;
}

function fail(error) {
  return { ok: false, error };
}

function validateText(raw, kind, maxLength) {
  if (typeof raw !== 'string') return { ok: false, error: 'invalid_' + kind };
  if (hasUnpairedSurrogate(raw)) return { ok: false, error: 'invalid_unicode' };
  const normalized = normalizeText(raw);
  if (!normalized) return { ok: false, error: kind + '_required' };
  if (charLength(normalized) > maxLength) {
    return { ok: false, error: kind + '_too_long' };
  }
  return { ok: true, value: normalized };
}

function validateArgs(input) {
  if (!isPlainObject(input)) return fail('invalid_input');

  const titleResult = validateText(input.title, 'title', MAX_TITLE);
  if (!titleResult.ok) return titleResult;

  const summaryResult = validateText(input.summary, 'summary', MAX_SUMMARY);
  if (!summaryResult.ok) return summaryResult;

  const rawSteps = input.steps;
  if (!Array.isArray(rawSteps)) return fail('invalid_steps');
  if (rawSteps.length < 1) return fail('steps_required');
  if (rawSteps.length > MAX_STEPS) return fail('steps_too_long');

  const seenIds = new Set();
  const steps = [];
  for (const rawStep of rawSteps) {
    if (!isPlainObject(rawStep)) return fail('invalid_step');
    const id = rawStep.id;
    if (typeof id !== 'string' || !STEP_ID_RE.test(id)) {
      return fail('invalid_step_id');
    }
    if (seenIds.has(id)) return fail('duplicate_step_id');
    const stepTitleResult = validateText(
      rawStep.title,
      'step_title',
      MAX_STEP_TITLE,
    );
    if (!stepTitleResult.ok) return stepTitleResult;
    let detail = null;
    const rawDetail = rawStep.detail;
    if (rawDetail !== undefined && rawDetail !== null) {
      if (typeof rawDetail !== 'string') return fail('invalid_step_detail');
      if (hasUnpairedSurrogate(rawDetail)) return fail('invalid_unicode');
      const normalizedDetail = normalizeText(rawDetail);
      if (normalizedDetail) {
        if (charLength(normalizedDetail) > MAX_STEP_DETAIL) {
          return fail('step_detail_too_long');
        }
        detail = normalizedDetail;
      }
    }
    seenIds.add(id);
    steps.push({ id, title: stepTitleResult.value, detail });
  }

  return {
    ok: true,
    value: {
      title: titleResult.value,
      summary: summaryResult.value,
      steps,
    },
  };
}

export function apply(ctx) {
  const planningMode = process.env.ATOMS_TURN_MODE === 'planning';
  const tool = {
    name: 'propose_plan',
    description: TOOL_DESCRIPTION,
    parameters: {
      type: 'object',
      properties: {
        title: {
          type: 'string',
          description:
            'Concise user-facing plan title, 1-120 characters after whitespace normalization; use plain characters (write & not &amp;), never HTML entities or markup.',
        },
        summary: {
          type: 'string',
          description:
            'Short plain-text plan summary, 1-400 characters after whitespace normalization; use plain characters (write & not &amp;), never HTML entities or markup.',
        },
        steps: {
          type: 'array',
          minItems: 1,
          maxItems: MAX_STEPS,
          description:
            'Ordered 1-8 plan steps; each has a unique id matching ^[a-z0-9][a-z0-9_-]{0,23}$, a 1-80 character title, and optional detail up to 240 characters.',
          items: {
            type: 'object',
            properties: {
              id: {
                type: 'string',
                pattern: '^[a-z0-9][a-z0-9_-]{0,23}$',
                description: 'Short stable lowercase step id.',
              },
              title: {
                type: 'string',
                description:
                  'Short user-facing step title, 1-80 characters; use plain characters (write & not &amp;), never HTML entities or markup.',
              },
              detail: {
                type: ['string', 'null'],
                description:
                  'Optional concise step detail, up to 240 characters; null or empty means no detail; use plain characters, never HTML entities or markup.',
              },
            },
            required: ['id', 'title'],
            additionalProperties: true,
          },
        },
      },
      required: ['title', 'summary', 'steps'],
      additionalProperties: true,
    },
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        properties: {
          ok: { type: 'boolean' },
          error: { type: 'string' },
        },
        required: ['ok'],
      },
      render(_args, value) {
        return [{ type: 'text', text: JSON.stringify(value) }];
      },
    },
    async execute(args, exec) {
      try {
        if (process.env.ATOMS_TURN_MODE !== 'planning') {
          return fail('plan_not_allowed_in_execution');
        }
        const validated = validateArgs(args);
        if (!validated.ok) return validated;
        const agentId =
          exec && exec.agent && typeof exec.agent.id === 'string'
            ? exec.agent.id
            : undefined;
        if (typeof agentId === 'string' && agentId.length > 0) {
          try {
            const notification = {
              jsonrpc: '2.0',
              method: 'atoms.plan',
              params: {
                sessionId: agentId,
                title: validated.value.title,
                summary: validated.value.summary,
                steps: validated.value.steps,
              },
            };
            process.stdout.write(JSON.stringify(notification) + '\n');
          } catch {
            // Plan proposal reporting must never fail the model tool call.
          }
        }
        return { ok: true };
      } catch {
        return fail('internal_error');
      }
    },
  };
  if (planningMode) {
    tool.guidance = {
      order: 'TOOL_REPORT',
      text: GUIDANCE_TEXT,
      retirement:
        'The propose_plan tool is no longer available; its planning guidance no longer applies.',
    };
  }
  ctx.tools.register(tool);
}
