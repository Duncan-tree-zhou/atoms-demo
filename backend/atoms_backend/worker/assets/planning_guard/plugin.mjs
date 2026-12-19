// Trusted, mandatory read-only planning guard (worker/harness level).
// Installed for every planning turn via a read-only Cordis patch. It enforces
// the exact planning allowlist before tool dispatch and fails closed if the
// tool guard capability or turn configuration is unavailable.

export const name = 'atoms-planning-guard';
export const inject = ['tools'];

const ALLOWLIST = [
  'read',
  'glob',
  'grep',
  'read_image',
  'propose_plan',
  'report_progress',
];
const ALLOWED = new Set(ALLOWLIST);

function blocked(name) {
  const label =
    typeof name === 'string' && name.length > 0
      ? name.slice(0, 80)
      : 'unknown';
  return {
    reason:
      'Tool "' +
      label +
      '" is not allowed in planning mode. No implementation or mutation is ' +
      'permitted yet: inspect read-only with read/glob/grep/read_image, then ' +
      'call propose_plan and wait for the user to approve the plan before ' +
      'making any changes.',
    info: { code: 'PLANNING_TOOL_FORBIDDEN' },
  };
}

export function apply(ctx) {
  if (!ctx || !ctx.tools || typeof ctx.tools.guard !== 'function') {
    throw new Error('planning guard: tools.guard() is unavailable');
  }
  if (ctx.tools.guard.length > 1) {
    throw new Error('planning guard: unexpected tools.guard() signature');
  }
  const mode = process.env.ATOMS_TURN_MODE;
  const nonce = process.env.ATOMS_PLANNING_GUARD_NONCE;
  if (mode !== 'planning' || typeof nonce !== 'string' || nonce.length === 0) {
    throw new Error('planning guard: planning mode configuration is missing');
  }
  ctx.tools.guard((exec) => {
    try {
      if (!exec || typeof exec.name !== 'string' || !ALLOWED.has(exec.name)) {
        return blocked(exec && exec.name);
      }
      return undefined;
    } catch {
      return blocked(exec && exec.name);
    }
  });
  process.stdout.write(
    JSON.stringify({
      jsonrpc: '2.0',
      method: 'atoms.planning_guard',
      params: {
        nonce,
        allowlist: ALLOWLIST,
        version: 1,
      },
    }) + '\n',
  );
}
