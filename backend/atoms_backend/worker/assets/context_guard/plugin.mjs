// Trusted, always-available Aether context guard (worker/harness level).
// Loaded for planning and execution turns via a read-only Cordis patch. It
// refuses direct access to internal/cache/state paths (including symlink and
// traversal escapes), rejects giant inline write/apply_patch/edit payloads,
// and transforms model-visible tool results: glob/grep listings exclude
// internal/cache paths and are capped with a concise summary, read and other
// tool results are byte/line capped, and no oversized listing spill file is
// produced. Guard/handler errors never crash a turn: path checks fail open to
// the tool sandbox and result transforms fall back to the original output.

import { lstatSync, readlinkSync, realpathSync } from 'node:fs';
import { basename, dirname, isAbsolute, relative, resolve as resolvePath, sep } from 'node:path';

export const name = 'atoms-context-guard';
export const inject = ['tools'];

const MAX_GLOB_PATHS = 100;
const MAX_GLOB_BYTES = 12_000;
const MAX_GREP_MATCHES = 80;
const MAX_GREP_BYTES = 12_000;
const MAX_READ_BYTES = 16_384;
const MAX_READ_LINES = 800;
const MAX_RESULT_BYTES = 16_384;
const MAX_LINE_CHARS = 2_000;
const MAX_WRITE_BYTES = 65_536;
const MAX_PATCH_BYTES = 65_536;
const MAX_EDIT_BYTES = 32_768;
const SUMMARY_RESERVE_BYTES = 512;
const MAX_SYMLINK_HOPS = 128;

const EXCLUDED_DIRS = new Set([
  '.dsh-home',
  '.git',
  '.svn',
  '.hg',
  '.bzr',
  '.jj',
  '.sl',
  'node_modules',
  'bower_components',
  'dist',
  'build',
  'out',
  'coverage',
  'target',
  '.cache',
  '.vite',
  '.next',
  '.nuxt',
  '.output',
  '.turbo',
  '.parcel-cache',
  '.pnpm-store',
  '.npm',
  '.yarn',
  '__pycache__',
  '.pytest_cache',
  '.mypy_cache',
  '.ruff_cache',
]);
const ROOT_EXCLUDED_DIRS = new Set(['logs']);
const SPILL_DIR_RE = /^dsh-spill-[A-Za-z0-9_-]+$/u;

const WORKSPACE_ROOT = (() => {
  try {
    return realpathSync(process.cwd());
  } catch {
    return resolvePath(process.cwd());
  }
})();

function byteLength(value) {
  try {
    return Buffer.byteLength(value, 'utf8');
  } catch {
    return value.length;
  }
}

function pathParts(raw) {
  if (typeof raw !== 'string') return [];
  return raw
    .replace(/\\/gu, '/')
    .split('/')
    .filter((part) => part.length > 0 && part !== '.');
}

function hasParentTraversal(raw) {
  if (typeof raw !== 'string') return false;
  return raw
    .replace(/\\/gu, '/')
    .split('/')
    .some((part) => part === '..');
}

function relativeToWorkspace(absPath) {
  const rel = relative(WORKSPACE_ROOT, absPath);
  if (rel === '') return '';
  if (rel === '..' || rel.startsWith(`..${sep}`) || isAbsolute(rel)) return null;
  return rel.replace(/\\/gu, '/');
}

function isExcludedRelative(relPath) {
  if (relPath === null) return true;
  const parts = relPath.split('/').filter((part) => part.length > 0);
  if (parts.length === 0) return false;
  if (ROOT_EXCLUDED_DIRS.has(parts[0])) return true;
  return parts.some((part) => EXCLUDED_DIRS.has(part));
}

function isExcludedPath(raw) {
  return isExcludedRelative(pathParts(raw).join('/'));
}

function canonicalPath(absPath) {
  let currentParts;
  let pending;
  if (isAbsolute(absPath)) {
    currentParts = [];
    pending = absPath.split('/');
  } else {
    currentParts = WORKSPACE_ROOT.split('/').filter((part) => part.length > 0);
    pending = absPath.split('/');
  }
  let hops = 0;
  while (pending.length > 0) {
    const part = pending.shift();
    if (part === undefined || part === '' || part === '.') continue;
    if (part === '..') {
      if (currentParts.length > 0) currentParts.pop();
      continue;
    }
    const candidateParts = [...currentParts, part];
    const candidate = `/${candidateParts.join('/')}`;
    let info = null;
    try {
      info = lstatSync(candidate);
    } catch {
      info = null;
    }
    if (info === null) {
      currentParts.push(part);
      continue;
    }
    if (info.isSymbolicLink()) {
      hops += 1;
      if (hops > MAX_SYMLINK_HOPS) return null;
      let link;
      try {
        link = readlinkSync(candidate);
      } catch {
        return null;
      }
      const linkParts = link.split('/');
      if (isAbsolute(link)) {
        currentParts = [];
      }
      pending = [...linkParts, ...pending];
      continue;
    }
    currentParts.push(part);
  }
  const joined = currentParts.join('/');
  return joined.length > 0 ? `/${joined}` : '/';
}

function isSpillCanonical(canonical) {
  const rel = relativeToWorkspace(canonical);
  if (rel === null) return false;
  const parts = rel.split('/').filter((part) => part.length > 0);
  return (
    parts.length >= 3 &&
    parts[0] === '.dsh-home' &&
    parts[1] === 'tmp' &&
    SPILL_DIR_RE.test(parts[2]) &&
    parts.slice(3).every((part) => part.length > 0 && part !== '.' && part !== '..')
  );
}

function assessToolPath(raw, { allowSpill = false } = {}) {
  if (typeof raw !== 'string' || raw.length === 0) {
    return { ok: true, canonical: null, rel: null, spill: false };
  }
  if (hasParentTraversal(raw)) {
    return { ok: false, reason: 'traversal', canonical: null, rel: null };
  }
  const absolute = isAbsolute(raw) ? raw : `${WORKSPACE_ROOT}/${raw}`;
  const canonical = canonicalPath(absolute);
  if (canonical === null) {
    return { ok: false, reason: 'unresolved', canonical: null, rel: null };
  }
  const rel = relativeToWorkspace(canonical);
  if (rel === null) {
    return { ok: false, reason: 'outside', canonical, rel };
  }
  if (allowSpill && isSpillCanonical(canonical)) {
    return { ok: true, canonical, rel, spill: true };
  }
  if (isExcludedRelative(rel)) {
    return { ok: false, reason: 'excluded', canonical, rel };
  }
  return { ok: true, canonical, rel, spill: false };
}

function isResultPathExcluded(raw) {
  if (typeof raw !== 'string' || raw.length === 0) return true;
  if (hasParentTraversal(raw) || isExcludedPath(raw)) return true;
  return !assessToolPath(raw).ok;
}

function patternTouchesExcluded(raw) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  return pathParts(raw).some(
    (part) => part !== '*' && part !== '**' && (EXCLUDED_DIRS.has(part) || ROOT_EXCLUDED_DIRS.has(part)),
  );
}

function shortPath(raw) {
  if (typeof raw !== 'string') return 'path';
  return raw.length > 120 ? `${raw.slice(0, 117)}...` : raw;
}

function refusal(message) {
  return { reason: message, info: { code: 'CONTEXT_GUARD_BLOCKED' } };
}

function assessFailure(raw, assessment, label) {
  if (assessment.reason === 'traversal') {
    return refusal(
      `Refused: ${label} "${shortPath(raw)}" contains a ".." path traversal component. Use paths under app/ and requirements.md instead.`,
    );
  }
  if (assessment.reason === 'unresolved') {
    return refusal(
      `Refused: ${label} "${shortPath(raw)}" could not be resolved safely (symlink loop or unreadable path). Use paths under app/ and requirements.md.`,
    );
  }
  if (assessment.reason === 'outside') {
    return refusal(
      `Refused: ${label} "${shortPath(raw)}" resolves outside the session workspace. Keep tool paths under app/ and requirements.md.`,
    );
  }
  return refusal(
    `Refused: ${label} "${shortPath(raw)}" is inside an excluded internal or cache path. Use app/ source paths, requirements.md, or the session's own .dsh-home/tmp/dsh-spill-* recovery files (without "..") instead.`,
  );
}

function extractPatchTargets(input) {
  const targets = [];
  const lines = input.split(/\r?\n/u);
  if (lines.length === 0) return targets;
  let currentKind = '';
  const lastIndex = lines.length - 1;
  for (let index = 0; index < lines.length; index += 1) {
    const rawLine = lines[index];
    if (index === 0) continue;
    const trimmedEnd = rawLine.replace(/\r$/u, '').trimEnd();
    const header = currentKind === 'update' && index !== lastIndex ? trimmedEnd : trimmedEnd.trim();
    if (header === '*** End Patch') break;
    if (header.startsWith('*** Add File: ')) {
      const target = header.slice('*** Add File: '.length).trim();
      if (target) targets.push(target);
      currentKind = 'add';
      continue;
    }
    if (header.startsWith('*** Delete File: ')) {
      const target = header.slice('*** Delete File: '.length).trim();
      if (target) targets.push(target);
      currentKind = 'delete';
      continue;
    }
    if (header.startsWith('*** Update File: ')) {
      const target = header.slice('*** Update File: '.length).trim();
      if (target) targets.push(target);
      currentKind = 'update';
      continue;
    }
    if (currentKind === 'update') {
      const moveText = rawLine.replace(/\r$/u, '').trimEnd();
      if (moveText.startsWith('*** Move to: ')) {
        const target = moveText.slice('*** Move to: '.length).trim();
        if (target) targets.push(target);
      }
    }
  }
  return targets;
}

function checkGuard(exec) {
  try {
    if (!exec || typeof exec.name !== 'string') return undefined;
    const toolName = exec.name;
    const args =
      exec.arguments && typeof exec.arguments === 'object' ? exec.arguments : {};
    if (toolName === 'read' || toolName === 'read_image') {
      const target = args.file_path ?? args.path;
      const assessment = assessToolPath(target, { allowSpill: toolName === 'read' });
      if (!assessment.ok) {
        return assessFailure(target, assessment, 'reading');
      }
    }
    if (toolName === 'glob' || toolName === 'grep') {
      if (args.path !== undefined) {
        const assessment = assessToolPath(args.path);
        if (!assessment.ok) {
          return assessFailure(args.path, assessment, `${toolName} path`);
        }
      }
      if (toolName === 'glob') {
        if (patternTouchesExcluded(args.pattern) || hasParentTraversal(args.pattern)) {
          return refusal(
            'Refused: this glob pattern targets an excluded internal/cache directory or contains "..". Scope glob to app/ or a specific source path.',
          );
        }
      } else if (
        patternTouchesExcluded(args.include) ||
        hasParentTraversal(args.include)
      ) {
        return refusal(
          'Refused: this grep include filter targets an excluded internal/cache directory or contains "..". Scope grep to app/ or a specific source path.',
        );
      }
    }
    if (toolName === 'write' || toolName === 'edit' || toolName === 'apply_patch') {
      if (toolName !== 'apply_patch') {
        const assessment = assessToolPath(args.file_path);
        if (!assessment.ok) {
          return assessFailure(args.file_path, assessment, 'editing');
        }
      }
      if (toolName === 'apply_patch' && typeof args.input === 'string') {
        for (const target of extractPatchTargets(args.input)) {
          const assessment = assessToolPath(target);
          if (!assessment.ok) {
            return refusal(
              `Refused: patch target "${shortPath(target)}" resolves inside an excluded internal/cache path or outside the workspace. Keep changes under app/ and requirements.md.`,
            );
          }
        }
      }
      if (
        toolName === 'write' &&
        typeof args.content === 'string' &&
        byteLength(args.content) > MAX_WRITE_BYTES
      ) {
        return refusal(
          `Refused: write payload is ${byteLength(args.content)} bytes (limit ${MAX_WRITE_BYTES}). Write the file in smaller modular files or use shell heredoc/pnpm tooling when available; if shell is unavailable, split the file into smaller incremental writes.`,
        );
      }
      if (
        toolName === 'apply_patch' &&
        typeof args.input === 'string' &&
        byteLength(args.input) > MAX_PATCH_BYTES
      ) {
        return refusal(
          `Refused: apply_patch payload is ${byteLength(args.input)} bytes (limit ${MAX_PATCH_BYTES}). Split the patch into smaller focused patches or write smaller modular files incrementally.`,
        );
      }
      if (toolName === 'edit') {
        const oldText = typeof args.old_string === 'string' ? args.old_string : '';
        const newText = typeof args.new_string === 'string' ? args.new_string : '';
        const oldBytes = byteLength(oldText);
        const newBytes = byteLength(newText);
        const totalBytes = oldBytes + newBytes;
        if (totalBytes > MAX_EDIT_BYTES) {
          return refusal(
            `Refused: edit payload is ${totalBytes} bytes (old_string ${oldBytes} + new_string ${newBytes}; limit ${MAX_EDIT_BYTES}). Make smaller targeted edits or rewrite the file through modular files.`,
          );
        }
      }
    }
    return undefined;
  } catch {
    return undefined;
  }
}

function truncateToBytes(value, maxBytes) {
  if (maxBytes <= 0) return '';
  if (byteLength(value) <= maxBytes) return value;
  let used = 0;
  let result = '';
  for (const char of value) {
    const size = byteLength(char);
    if (used + size > maxBytes) break;
    result += char;
    used += size;
  }
  return result;
}

function textContent(content) {
  if (!Array.isArray(content)) return null;
  const texts = [];
  for (const block of content) {
    if (!block || typeof block !== 'object') return null;
    if (block.type !== 'text' || typeof block.text !== 'string') return null;
    texts.push(block.text);
  }
  return texts;
}

function truncatedDecision(decision, text, summary) {
  const contexts = decision && decision.additionalContexts;
  return {
    kind: 'accept',
    content: [{ type: 'text', text: `${text}\n\n(${summary})` }],
    ...(Array.isArray(contexts) && contexts.length > 0
      ? { additionalContexts: contexts }
      : {}),
  };
}

function capGenericDecision(decision, result) {
  if (!decision || decision.kind !== 'accept' || Object.hasOwn(decision, 'value')) {
    return decision;
  }
  const content = decision.content ?? (result && result.content);
  const texts = textContent(content);
  if (texts === null) return decision;
  const text = texts.join('');
  if (byteLength(text) <= MAX_RESULT_BYTES) return decision;
  const budget = MAX_RESULT_BYTES - SUMMARY_RESERVE_BYTES;
  const head = truncateToBytes(text, budget);
  return truncatedDecision(
    decision,
    head,
    `Output capped by context guard at ${MAX_RESULT_BYTES} bytes; narrow the command, search, or read to see more.`,
  );
}

function handleGlobResult(result) {
  const value = result && result.value;
  if (!value || !Array.isArray(value.paths)) return null;
  const all = value.paths.filter((item) => typeof item === 'string');
  const kept = [];
  let excluded = 0;
  for (const item of all) {
    if (isResultPathExcluded(item)) excluded += 1;
    else kept.push(item);
  }
  const originalText = kept.join('\n');
  if (
    excluded === 0 &&
    kept.length <= MAX_GLOB_PATHS &&
    byteLength(originalText) <= MAX_GLOB_BYTES
  ) {
    return null;
  }
  const lines = [];
  let used = 0;
  const budget = Math.max(0, MAX_GLOB_BYTES - SUMMARY_RESERVE_BYTES);
  for (const item of kept) {
    if (lines.length >= MAX_GLOB_PATHS) break;
    const lineBytes = byteLength(item) + (lines.length > 0 ? 1 : 0);
    if (used + lineBytes > budget) break;
    lines.push(item);
    used += lineBytes;
  }
  const summaryParts = [];
  if (lines.length < kept.length) {
    summaryParts.push(`${lines.length} of ${kept.length} paths shown; ${kept.length - lines.length} more paths omitted`);
  }
  if (excluded > 0) summaryParts.push(`${excluded} internal/cache paths excluded`);
  summaryParts.push('scope glob to app/ or a specific path such as app/src/');
  if (lines.length === 0) {
    return {
      kind: 'accept',
      content: [{ type: 'text', text: `No files found (${summaryParts.join('; ')}).` }],
    };
  }
  return {
    kind: 'accept',
    content: [
      {
        type: 'text',
        text: `${lines.join('\n')}\n\n(${summaryParts.join('; ')}.)`,
      },
    ],
  };
}

function matchNoun(count) {
  return count === 1 ? 'match' : 'matches';
}

function handleGrepResult(result) {
  const value = result && result.value;
  if (!value || !Array.isArray(value.matches)) return null;
  const kept = [];
  let excluded = 0;
  for (const match of value.matches) {
    if (!match || typeof match.path !== 'string') continue;
    if (isResultPathExcluded(match.path)) excluded += 1;
    else kept.push(match);
  }
  const groups = new Map();
  for (const match of kept) {
    const group = groups.get(match.path);
    const entry = {
      lineNumber: typeof match.lineNumber === 'number' ? match.lineNumber : 0,
      line: typeof match.line === 'string' ? match.line : '',
    };
    if (group) group.push(entry);
    else groups.set(match.path, [entry]);
  }
  let fullText = '';
  for (const [path, entries] of groups) {
    const rows = entries.map((entry) => {
      const line =
        entry.line.length > MAX_LINE_CHARS
          ? `${entry.line.slice(0, MAX_LINE_CHARS)}... (line truncated)`
          : entry.line;
      return `Line ${entry.lineNumber}: ${line}`;
    });
    const section = `${path}\n${rows.join('\n')}`;
    fullText += (fullText ? '\n\n' : '') + section;
  }
  if (
    excluded === 0 &&
    kept.length <= MAX_GREP_MATCHES &&
    byteLength(fullText) <= MAX_GREP_BYTES
  ) {
    return null;
  }
  const budget = Math.max(0, MAX_GREP_BYTES - SUMMARY_RESERVE_BYTES);
  const sections = [];
  let shown = 0;
  let used = 0;
  for (const [path, entries] of groups) {
    if (shown >= MAX_GREP_MATCHES) break;
    const rows = [];
    for (const entry of entries) {
      if (shown >= MAX_GREP_MATCHES) break;
      const line =
        entry.line.length > MAX_LINE_CHARS
          ? `${entry.line.slice(0, MAX_LINE_CHARS)}... (line truncated)`
          : entry.line;
      const row = `Line ${entry.lineNumber}: ${line}`;
      const extra = (rows.length > 0 ? 1 : 0) + byteLength(row);
      if (used + extra > budget) break;
      rows.push(row);
      used += extra;
      shown += 1;
    }
    if (rows.length > 0) {
      sections.push(`${path}\n${rows.join('\n')}`);
    }
    if (shown >= MAX_GREP_MATCHES) break;
  }
  const summaryParts = [];
  if (shown < kept.length) summaryParts.push(`${shown} of ${kept.length} matches shown; ${kept.length - shown} more matches omitted`);
  if (excluded > 0) summaryParts.push(`${excluded} internal/cache matches excluded`);
  summaryParts.push('narrow path/include or scope grep to app/');
  if (shown === 0) {
    return {
      kind: 'accept',
      content: [
        {
          type: 'text',
          text: `No matches found in searchable workspace paths (${summaryParts.join('; ')}).`,
        },
      ],
    };
  }
  const header =
    shown < kept.length
      ? `Found ${shown} of ${kept.length} ${matchNoun(kept.length)}`
      : `Found ${kept.length} ${matchNoun(kept.length)}`;
  return {
    kind: 'accept',
    content: [
      {
        type: 'text',
        text: `${header}\n\n${sections.join('\n\n')}\n\n(${summaryParts.join('; ')}.)`,
      },
    ],
  };
}

function handleReadResult(result) {
  const value = result && result.value;
  if (!value || !Array.isArray(value.lines)) return null;
  const lines = value.lines.filter(
    (line) => line && typeof line.text === 'string' && typeof line.number === 'number',
  );
  const originalByteLength = byteLength(
    lines.map((line) => `${line.number}: ${line.text}`).join('\n'),
  );
  if (
    lines.length <= MAX_READ_LINES &&
    originalByteLength <= MAX_READ_BYTES - SUMMARY_RESERVE_BYTES
  ) {
    return null;
  }
  const budget = Math.max(0, MAX_READ_BYTES - SUMMARY_RESERVE_BYTES);
  const keptLines = [];
  let used = 0;
  for (const line of lines) {
    if (keptLines.length >= MAX_READ_LINES) break;
    const text =
      line.text.length > MAX_LINE_CHARS
        ? `${line.text.slice(0, MAX_LINE_CHARS)}... (line truncated)`
        : line.text;
    const row = `${line.number}: ${text}`;
    const rowBytes = byteLength(row) + (keptLines.length > 0 ? 1 : 0);
    if (used + rowBytes > budget) break;
    keptLines.push(row);
    used += rowBytes;
  }
  const first = keptLines.length > 0 ? lines[0].number : value.offset;
  const last = keptLines.length > 0 ? lines[keptLines.length - 1].number : value.offset;
  const total = typeof value.totalLines === 'number' ? value.totalLines : lines.length;
  const footer = `(Output capped by context guard: showing lines ${first}-${last} of ${total}. Use offset and limit to read narrower ranges.)`;
  const displayPath = typeof value.path === 'string' ? value.path : 'file';
  const body = keptLines.length > 0 ? `${keptLines.join('\n')}\n\n${footer}` : footer;
  return {
    kind: 'accept',
    content: [
      {
        type: 'text',
        text: `<path>${displayPath}</path>\n<type>file</type>\n<content>\n${body}\n</content>`,
      },
    ],
  };
}

async function transform(exec, result, safeNext) {
  const toolName = exec && typeof exec.name === 'string' ? exec.name : '';
  if (result && result.isError === false) {
    if (toolName === 'glob') {
      const decision = handleGlobResult(result);
      if (decision) return decision;
    } else if (toolName === 'grep') {
      const decision = handleGrepResult(result);
      if (decision) return decision;
    } else if (toolName === 'read') {
      const decision = handleReadResult(result);
      if (decision) return decision;
    }
  }
  const decision = await safeNext();
  return capGenericDecision(decision, result);
}

export function apply(ctx) {
  if (!ctx || !ctx.tools || typeof ctx.tools.guard !== 'function') {
    throw new Error('context guard: tools.guard() is unavailable');
  }
  if (ctx.tools.guard.length > 1) {
    throw new Error('context guard: unexpected tools.guard() signature');
  }
  if (typeof ctx.on !== 'function') {
    throw new Error('context guard: ctx.on() is unavailable');
  }
  ctx.tools.guard((exec) => {
    try {
      return checkGuard(exec);
    } catch {
      return undefined;
    }
  });
  ctx.on(
    'tools/post-execute',
    async (exec, result, next) => {
      let calledNext = false;
      const safeNext = async () => {
        calledNext = true;
        return next();
      };
      try {
        return await transform(exec, result, safeNext);
      } catch {
        if (calledNext) return { kind: 'accept' };
        try {
          return await next();
        } catch {
          return { kind: 'accept' };
        }
      }
    },
    { prepend: true },
  );
}
