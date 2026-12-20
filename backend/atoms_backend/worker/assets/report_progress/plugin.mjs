// Trusted, always-available Atoms progress reporting control tool.
// This plugin has no filesystem, network, or secret access. It validates raw
// model input synchronously, returns a normal non-error JSON tool result, and
// emits one internal JSON-RPC notification with the accepted raw fields.

export const name = 'atoms-report-progress';
export const inject = ['tools'];

const STAGES = ['analyzing', 'planning', 'building', 'checking', 'wrapping_up'];
const PLAN_STATUSES = ['pending', 'in_progress', 'done'];
const PLAN_ID_RE = /^[a-z0-9][a-z0-9_-]{0,23}$/;
const MAX_TITLE = 80;
const MAX_DETAIL = 240;
const MAX_LABEL = 60;
const MAX_PLAN_ITEMS = 6;

const PROGRESS_EXAMPLE =
  'report_progress({"stage":"planning","title":"Planning the tea shop site",' +
  '"plan":[{"id":"understand","label":"Understand the request","status":"in_progress"},' +
  '{"id":"build","label":"Build the site","status":"pending"},' +
  '{"id":"check","label":"Check the result","status":"pending"}]})';

const GUIDANCE_TEXT =
  '### Reporting user-friendly progress (mandatory)\n' +
  'Before using any other tool or writing any answer on every user request, you MUST call `report_progress` once ' +
  'with a short user-facing title and a 3-5 step plan tailored to this request. ' +
  'Then call it again at each meaningful milestone or stage change and immediately before your final answer. ' +
  'Typical turn: 3-6 calls; never skip the initial call and do not report every tool call.\n' +
  'Example first call: ' + PROGRESS_EXAMPLE + '\n' +
  "Write titles, details, and plan labels in the user's language, concise and non-technical plain text. " +
  'Never include commands, file paths, internal errors, raw chain-of-thought, or secrets. ' +
  'Describe what is happening or next honestly; never claim a build or publish is done or published before the work is actually complete ' +
  'and server-verified (publishing is user-triggered). ' +
  'Write titles, details, and plan labels with plain characters (&, <, >, ", \'): ' +
  'use "Chapter & Chat" instead of "Chapter &amp; Chat" or "&lt;"; ' +
  'never emit HTML entities or HTML markup.';

const TOOL_DESCRIPTION =
  'Report a short user-facing progress update for the current turn. ' +
  'MANDATORY first action on every user request: before using any other tool or writing any answer, ' +
  'call `report_progress` once with a short user-facing title and a 3-5 step plan tailored to the request. ' +
  'Then call it again at each meaningful milestone or stage change and immediately before the final answer ' +
  '(typically 3-6 calls; never skip the initial call and do not spam every tool call). ' +
  'Example first call: ' + PROGRESS_EXAMPLE + ' ' +
  "Use the user's language and concise, non-technical plain text; do not include commands, file paths, internal errors, raw chain-of-thought, or secrets. " +
  'Never claim a build or publish is done or published before the task is complete and server-verified; publishing is user-triggered. ' +
  'Write titles, details, and plan labels with plain characters (&, <, >, ", \'), ' +
  'for example "Chapter & Chat" not "Chapter &amp; Chat" or "&lt;"; ' +
  'never emit HTML entities or HTML markup.';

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

function validateArgs(input) {
  if (!isPlainObject(input)) return fail('invalid_input');
  const stage = input.stage;
  if (typeof stage !== 'string' || !STAGES.includes(stage)) return fail('invalid_stage');

  const rawTitle = input.title;
  if (typeof rawTitle !== 'string') return fail('invalid_title');
  if (hasUnpairedSurrogate(rawTitle)) return fail('invalid_unicode');
  const title = normalizeText(rawTitle);
  if (!title) return fail('title_required');
  if (charLength(title) > MAX_TITLE) return fail('title_too_long');

  let detail = null;
  const rawDetail = input.detail;
  if (rawDetail !== undefined && rawDetail !== null) {
    if (typeof rawDetail !== 'string') return fail('invalid_detail');
    if (hasUnpairedSurrogate(rawDetail)) return fail('invalid_unicode');
    const normalizedDetail = normalizeText(rawDetail);
    if (normalizedDetail) {
      if (charLength(normalizedDetail) > MAX_DETAIL) return fail('detail_too_long');
      detail = normalizedDetail;
    }
  }

  const plan = [];
  const rawPlan = input.plan;
  if (rawPlan !== undefined && rawPlan !== null) {
    if (!Array.isArray(rawPlan)) return fail('invalid_plan');
    if (rawPlan.length > MAX_PLAN_ITEMS) return fail('plan_too_long');
    const seenIds = new Set();
    let inProgressCount = 0;
    for (const entry of rawPlan) {
      if (!isPlainObject(entry)) return fail('invalid_plan_item');
      const id = entry.id;
      if (typeof id !== 'string' || !PLAN_ID_RE.test(id)) return fail('invalid_plan_id');
      if (seenIds.has(id)) return fail('duplicate_plan_id');
      const rawLabel = entry.label;
      if (typeof rawLabel !== 'string') return fail('invalid_plan_label');
      if (hasUnpairedSurrogate(rawLabel)) return fail('invalid_unicode');
      const label = normalizeText(rawLabel);
      if (!label) return fail('plan_label_required');
      if (charLength(label) > MAX_LABEL) return fail('plan_label_too_long');
      const status = entry.status;
      if (typeof status !== 'string' || !PLAN_STATUSES.includes(status)) {
        return fail('invalid_plan_status');
      }
      if (status === 'in_progress') {
        inProgressCount += 1;
        if (inProgressCount > 1) return fail('too_many_in_progress');
      }
      seenIds.add(id);
      plan.push({ id, label, status });
    }
  }
  return { ok: true, value: { stage, title, detail, plan } };
}

export function apply(ctx) {
  ctx.tools.register({
    name: 'report_progress',
    description: TOOL_DESCRIPTION,
    parameters: {
      type: 'object',
      properties: {
        stage: {
          type: 'string',
          enum: STAGES,
          description:
            'Current milestone stage: analyzing, planning, building, checking, or wrapping_up.',
        },
        title: {
          type: 'string',
          description:
            'Short user-facing progress title, 1-80 characters after whitespace normalization; use plain characters (write & not &amp;), never HTML entities or markup.',
        },
        detail: {
          type: ['string', 'null'],
          description:
            'Optional concise user-facing detail, up to 240 characters; null or empty means no detail; use plain characters, never HTML entities or markup.',
        },
        plan: {
          type: 'array',
          maxItems: MAX_PLAN_ITEMS,
          description:
            'Optional checklist of up to 6 steps; each {id, label, status} has a unique id matching ^[a-z0-9][a-z0-9_-]{0,23}$, a 1-60 character label, and status pending, in_progress, or done (at most one in_progress).',
          items: {
            type: 'object',
            properties: {
              id: {
                type: 'string',
                pattern: '^[a-z0-9][a-z0-9_-]{0,23}$',
                description: 'Short stable lowercase step id.',
              },
              label: {
                type: 'string',
                description:
                  'Short user-facing step label, 1-60 characters; use plain characters (write & not &amp;), never HTML entities or markup.',
              },
              status: {
                type: 'string',
                enum: PLAN_STATUSES,
                description: 'Step state; at most one item may be in_progress.',
              },
            },
            required: ['id', 'label', 'status'],
            additionalProperties: true,
          },
        },
      },
      required: ['stage', 'title'],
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
    guidance: {
      order: 'TOOL_REPORT',
      text: GUIDANCE_TEXT,
      retirement:
        'The report_progress tool is no longer available; its progress reporting guidance no longer applies.',
    },
    async execute(args, exec) {
      try {
        const validated = validateArgs(args);
        if (!validated.ok) return validated;
        const agentId =
          exec && exec.agent && typeof exec.agent.id === 'string' ? exec.agent.id : undefined;
        if (typeof agentId === 'string' && agentId.length > 0) {
          try {
            const notification = {
              jsonrpc: '2.0',
              method: 'atoms.progress',
              params: {
                sessionId: agentId,
                stage: validated.value.stage,
                title: validated.value.title,
                detail: validated.value.detail,
                plan: validated.value.plan,
              },
            };
            process.stdout.write(JSON.stringify(notification) + '\n');
          } catch {
            // Progress reporting must never fail the model tool call or turn.
          }
        }
        return { ok: true };
      } catch {
        return fail('internal_error');
      }
    },
  });
}
