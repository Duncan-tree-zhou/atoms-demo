/**
 * Small, dependency-free Markdown parser for assistant chat messages.
 *
 * The parser only produces a plain data AST; `MarkdownContent.tsx` turns that
 * AST into React elements. Raw HTML is never interpreted: every `<tag>` stays
 * plain text and is escaped by React when rendered. Links are classified before
 * rendering and unsafe/malformed URLs never become anchors.
 */

export type MarkdownHeadingLevel = 1 | 2 | 3 | 4 | 5 | 6;

export type InlineNode =
  | { type: 'text'; text: string }
  | { type: 'code'; text: string }
  | { type: 'strong'; children: InlineNode[] }
  | { type: 'em'; children: InlineNode[] }
  | {
      type: 'link';
      kind: 'external' | 'relative' | 'mailto';
      href: string;
      children: InlineNode[];
    };

export type MarkdownListItem = { blocks: MarkdownBlock[] };

export type MarkdownBlock =
  | { type: 'heading'; level: MarkdownHeadingLevel; source: string }
  | { type: 'paragraph'; source: string }
  | {
      type: 'list';
      ordered: boolean;
      start: number;
      items: MarkdownListItem[];
    }
  | { type: 'code'; language: string | null; code: string };

export type LinkKind = 'external' | 'relative' | 'mailto';

export interface MarkdownLinkTarget {
  kind: LinkKind;
  href: string;
}

export const MARKDOWN_LIMITS = {
  inputLength: 200_000,
  lines: 5000,
  blocks: 500,
  listItems: 500,
  languageLabel: 32,
  inlineNodes: 20_000,
  inlineScanBudget: 400_000,
} as const;

export interface MarkdownInlineBudget {
  remaining: number;
  nodes: number;
}

interface InlineParseOptions {
  allowLinks: boolean;
  depth: number;
  budget: MarkdownInlineBudget;
}

interface BlockBudget {
  blocks: number;
  listItems: number;
  truncated: boolean;
}

interface ParsedLink {
  label: string;
  target: MarkdownLinkTarget | null;
  next: number;
}

interface FenceOpen {
  char: '`' | '~';
  length: number;
  language: string | null;
}

interface ParsedListItem {
  indent: number;
  ordered: boolean;
  start: number;
  contentIndent: number;
  content: string;
}

interface ClosingMatch {
  closeEnd: number;
  closeStart: number;
}

const MAX_INLINE_DEPTH = 8;
const MAX_BLOCK_DEPTH = 8;
const MAX_LINK_LABEL_LENGTH = 500;
const MAX_LINK_DESTINATION_LENGTH = 2048;
const MAX_LINK_LENGTH = 2048;
const MAX_ENTITY_DECODE_PASSES = 8;
const TRUNCATION_MARKER = '…[truncated]';
const LEFTOVER_NUMERIC_ENTITY_REGEX = /&#(?:[xX][0-9a-fA-F]*|[0-9a-fA-F]+);?/;

const NAMED_ENTITIES: Record<string, string> = {
  amp: '&',
  lt: '<',
  gt: '>',
  quot: '"',
  apos: "'",
  colon: ':',
  tab: '\t',
  newline: '\n',
  sol: '/',
  bsol: '\\',
  num: '#',
  quest: '?',
  percnt: '%',
  lpar: '(',
  rpar: ')',
  period: '.',
  comma: ',',
  semi: ';',
  excl: '!',
  ast: '*',
  plus: '+',
  equals: '=',
  commat: '@',
  lowbar: '_',
  hyphen: '-',
  grave: '`',
  lcub: '{',
  rcub: '}',
  lsqb: '[',
  rsqb: ']',
  vert: '|',
  dollar: '$',
  nbsp: '\u00a0',
};

const HEADING_REGEX = /^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$/;
const FENCE_OPEN_REGEX = /^ {0,3}(`{3,}|~{3,})[ \t]*(.*)$/;
const FENCE_CLOSE_REGEX = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;
const LIST_ITEM_REGEX = /^([ \t]*)([-*+]|\d{1,9}[.)])([ \t]+)(.*)$/;
const ESCHAPABLE = new Set([
  '\\',
  '`',
  '*',
  '_',
  '{',
  '}',
  '[',
  ']',
  '(',
  ')',
  '#',
  '+',
  '-',
  '.',
  '!',
  '>',
]);

function isWhitespaceChar(value: string): boolean {
  return value === ' ' || value === '\t' || value === '\n' || value === '\r';
}

function isWordChar(value: string): boolean {
  return /[A-Za-z0-9]/.test(value);
}

function isBlankLine(line: string): boolean {
  return line.trim() === '';
}

function decodeHtmlEntitiesOnce(value: string): {
  changed: boolean;
  value: string;
} {
  let changed = false;
  const decoded = value.replace(
    /&(?:#([xX][0-9a-fA-F]{1,6}|[0-9]{1,7});?|([a-zA-Z][a-zA-Z0-9]{1,31});)/g,
    (match, numeric: string | undefined, named: string | undefined): string => {
      if (numeric !== undefined) {
        const hex = numeric[0] === 'x' || numeric[0] === 'X';
        const codePoint = Number.parseInt(
          hex ? numeric.slice(1) : numeric,
          hex ? 16 : 10,
        );
        if (
          !Number.isFinite(codePoint) ||
          codePoint < 0 ||
          codePoint > 0x10_ff_ff ||
          (codePoint >= 0xd8_00 && codePoint <= 0xdf_ff)
        ) {
          return match;
        }
        changed = true;
        return String.fromCodePoint(codePoint);
      }
      if (named !== undefined) {
        const replacement = NAMED_ENTITIES[named.toLowerCase()];
        if (replacement === undefined) return match;
        changed = true;
        return replacement;
      }
      return match;
    },
  );
  return { changed, value: decoded };
}

function decodeHtmlEntitiesStable(value: string): string | null {
  let current = value;
  for (let pass = 0; pass < MAX_ENTITY_DECODE_PASSES; pass += 1) {
    const result = decodeHtmlEntitiesOnce(current);
    if (!result.changed || result.value === current) return current;
    current = result.value;
  }
  return decodeHtmlEntitiesOnce(current).changed ? null : current;
}

/**
 * Classify a Markdown link destination. Returns `null` for anything that must
 * not become an anchor (unsafe schemes, protocol-relative URLs, obfuscated or
 * malformed URLs).
 */
export function classifyLinkTarget(rawUrl: string): MarkdownLinkTarget | null {
  const trimmed = rawUrl.trim();
  if (trimmed.length === 0 || trimmed.length > MAX_LINK_LENGTH) return null;
  const decoded = decodeHtmlEntitiesStable(trimmed);
  if (decoded === null) return null;
  if (decoded.length === 0 || decoded.length > MAX_LINK_LENGTH) return null;
  // Reject any numeric character reference that could not be decoded (for
  // example invalid code points or malformed uppercase/lowercase forms) so
  // entity-obfuscated destinations never survive as anchors.
  if (LEFTOVER_NUMERIC_ENTITY_REGEX.test(decoded)) return null;
  // Reject ASCII controls/space, any Unicode whitespace, and backslashes; these
  // can be used to obfuscate schemes or confuse URL parsers.
  for (const char of decoded) {
    const code = char.codePointAt(0) ?? 0;
    if (code <= 0x20 || code === 0x7f) return null;
  }
  if (/\s/.test(decoded)) return null;
  if (decoded.includes('\\')) return null;
  if (decoded.startsWith('//')) return null;

  const schemeMatch = /^([a-zA-Z][a-zA-Z0-9+.-]*):/.exec(decoded);
  if (schemeMatch) {
    const scheme = (schemeMatch[1] ?? '').toLowerCase();
    if (scheme === 'http' || scheme === 'https') {
      if (!/^https?:\/\//i.test(decoded)) return null;
      try {
        const parsed = new URL(decoded);
        if (parsed.protocol !== `${scheme}:`) return null;
        if (parsed.hostname === '') return null;
      } catch {
        return null;
      }
      return { kind: 'external', href: decoded };
    }
    if (scheme === 'mailto') {
      const address = decoded.slice(schemeMatch[0].length);
      if (!/^[^@\s]+@[^@\s]+$/.test(address)) return null;
      return { kind: 'mailto', href: decoded };
    }
    return null;
  }

  if (decoded.startsWith(':')) return null;
  // Relative URLs must stay on the current origin (never protocol-relative).
  try {
    const parsed = new URL(decoded, 'https://markdown.invalid/');
    if (parsed.origin !== 'https://markdown.invalid') return null;
  } catch {
    return null;
  }
  return { kind: 'relative', href: decoded };
}

function appendText(
  nodes: InlineNode[],
  text: string,
  budget: MarkdownInlineBudget,
): void {
  if (text === '') return;
  const last = nodes[nodes.length - 1];
  if (last && last.type === 'text') {
    last.text += text;
    return;
  }
  budget.nodes += 1;
  nodes.push({ type: 'text', text });
}

function pushInlineNode(
  nodes: InlineNode[],
  node: InlineNode,
  budget: MarkdownInlineBudget,
): void {
  budget.nodes += 1;
  nodes.push(node);
}

function appendInlineNodes(
  nodes: InlineNode[],
  incoming: InlineNode[],
  budget: MarkdownInlineBudget,
): void {
  for (const node of incoming) {
    if (node.type === 'text') {
      appendText(nodes, node.text, budget);
    } else {
      pushInlineNode(nodes, node, budget);
    }
  }
}

function countRun(source: string, start: number, char: string): number {
  let end = start;
  while (end < source.length && source[end] === char) end += 1;
  return end - start;
}

function findBacktickClose(
  source: string,
  from: number,
  runLength: number,
  budget: MarkdownInlineBudget,
): number {
  let index = from;
  while (index < source.length) {
    if (budget.remaining <= 0) return -1;
    budget.remaining -= 1;
    if (source[index] === '`') {
      const closeRun = countRun(source, index, '`');
      budget.remaining -= closeRun;
      if (closeRun === runLength) return index;
      index += closeRun;
      continue;
    }
    index += 1;
  }
  return -1;
}

function skipLinkLike(
  source: string,
  start: number,
  budget: MarkdownInlineBudget,
): number {
  let depth = 1;
  let index = start + 1;
  const labelLimit = Math.min(source.length, start + MAX_LINK_LABEL_LENGTH + 2);
  while (index < labelLimit) {
    if (budget.remaining <= 0) return -1;
    budget.remaining -= 1;
    const char = source[index];
    if (char === '\\') {
      index += 2;
      continue;
    }
    if (char === '\n' || char === '\r') return -1;
    if (char === '[') depth += 1;
    else if (char === ']') {
      depth -= 1;
      if (depth === 0) break;
    }
    index += 1;
  }
  if (index >= labelLimit || source[index] !== ']') return -1;
  if (source[index + 1] !== '(') return -1;
  let parens = 1;
  let destinationIndex = index + 2;
  const destinationStart = destinationIndex;
  while (
    destinationIndex < source.length &&
    destinationIndex - destinationStart <= MAX_LINK_DESTINATION_LENGTH
  ) {
    if (budget.remaining <= 0) return -1;
    budget.remaining -= 1;
    const char = source[destinationIndex];
    if (char === '\n' || char === '\r') return -1;
    if (char === '\\') {
      destinationIndex += 2;
      continue;
    }
    if (char === '(') parens += 1;
    else if (char === ')') {
      parens -= 1;
      if (parens === 0) return destinationIndex + 1;
    }
    destinationIndex += 1;
  }
  return -1;
}

function findClosingEmphasis(
  source: string,
  from: number,
  marker: string,
  markerLength: number,
  budget: MarkdownInlineBudget,
): ClosingMatch | null {
  let index = from;
  while (index < source.length) {
    if (budget.remaining <= 0) return null;
    budget.remaining -= 1;
    const char = source[index];
    if (char === '\\') {
      index += 2;
      continue;
    }
    if (char === '`') {
      const run = countRun(source, index, '`');
      budget.remaining -= run;
      const close = findBacktickClose(source, index + run, run, budget);
      if (close !== -1) {
        index = close + run;
        continue;
      }
      index += run;
      continue;
    }
    if (char === '[') {
      const skipped = skipLinkLike(source, index, budget);
      if (skipped !== -1) {
        index = skipped;
        continue;
      }
      index += 1;
      continue;
    }
    if (char !== marker) {
      index += 1;
      continue;
    }
    const runStart = index;
    const runLength = countRun(source, runStart, marker);
    budget.remaining -= runLength;
    if (runLength >= markerLength) {
      const closeStart = runStart + runLength - markerLength;
      const closeEnd = runStart + runLength;
      if (closeStart > from) {
        const first = source[from] ?? '';
        const beforeRun =
          runStart > from
            ? (source[runStart - 1] ?? '')
            : (source[from - 1] ?? '');
        const after = closeEnd < source.length ? (source[closeEnd] ?? '') : '';
        const boundaryOk = marker !== '_' || after === '' || !isWordChar(after);
        if (
          !isWhitespaceChar(first) &&
          beforeRun !== '' &&
          !isWhitespaceChar(beforeRun) &&
          boundaryOk
        ) {
          return { closeStart, closeEnd };
        }
      }
    }
    index = runStart + runLength;
  }
  return null;
}

function tryParseLink(
  source: string,
  start: number,
  budget: MarkdownInlineBudget,
): ParsedLink | null {
  let depth = 1;
  let index = start + 1;
  let endBracket = -1;
  const labelLimit = Math.min(source.length, start + MAX_LINK_LABEL_LENGTH + 2);
  while (index < labelLimit) {
    if (budget.remaining <= 0) return null;
    budget.remaining -= 1;
    const char = source[index];
    if (char === '\\') {
      index += 2;
      continue;
    }
    if (char === '\n' || char === '\r') return null;
    if (char === '`') {
      const run = countRun(source, index, '`');
      budget.remaining -= run;
      const close = findBacktickClose(source, index + run, run, budget);
      if (close !== -1) {
        index = close + run;
        continue;
      }
      index += run;
      continue;
    }
    if (char === '[') depth += 1;
    else if (char === ']') {
      depth -= 1;
      if (depth === 0) {
        endBracket = index;
        break;
      }
    }
    index += 1;
  }
  if (endBracket === -1) return null;
  if (source[endBracket + 1] !== '(') return null;

  let cursor = endBracket + 2;
  while (
    cursor < source.length &&
    (source[cursor] === ' ' || source[cursor] === '\t')
  ) {
    if (budget.remaining <= 0) return null;
    budget.remaining -= 1;
    cursor += 1;
  }
  if (cursor >= source.length) return null;

  let destination = '';
  if (source[cursor] === '<') {
    const closeAngle = source.indexOf('>', cursor + 1);
    if (
      closeAngle === -1 ||
      closeAngle - cursor > MAX_LINK_DESTINATION_LENGTH
    ) {
      return null;
    }
    destination = source.slice(cursor + 1, closeAngle);
    cursor = closeAngle + 1;
    while (
      cursor < source.length &&
      (source[cursor] === ' ' || source[cursor] === '\t')
    ) {
      cursor += 1;
    }
    if (source[cursor] !== ')') return null;
    cursor += 1;
  } else {
    let parens = 1;
    const destinationStart = cursor;
    let endDestination = -1;
    while (cursor < source.length) {
      if (
        budget.remaining <= 0 ||
        cursor - destinationStart > MAX_LINK_DESTINATION_LENGTH
      ) {
        return null;
      }
      budget.remaining -= 1;
      const char = source[cursor];
      if (char === '\n' || char === '\r') return null;
      if (char === '\\' && cursor + 1 < source.length) {
        cursor += 2;
        continue;
      }
      if (char === '(') parens += 1;
      else if (char === ')') {
        parens -= 1;
        if (parens === 0) {
          endDestination = cursor;
          break;
        }
      }
      cursor += 1;
    }
    if (endDestination === -1) return null;
    destination = source.slice(destinationStart, endDestination);
    cursor = endDestination + 1;
  }

  return {
    label: source.slice(start + 1, endBracket),
    target: classifyLinkTarget(destination),
    next: cursor,
  };
}

function parseInline(
  source: string,
  options: InlineParseOptions,
): InlineNode[] {
  if (source === '') return [];
  const { budget } = options;
  if (options.depth > MAX_INLINE_DEPTH || budget.remaining <= 0) {
    return [{ type: 'text', text: source }];
  }
  const nodes: InlineNode[] = [];
  let text = '';
  let index = 0;

  const flush = () => {
    if (text === '') return;
    appendText(nodes, text, budget);
    text = '';
  };

  while (index < source.length) {
    if (budget.remaining <= 0 || budget.nodes >= MARKDOWN_LIMITS.inlineNodes) {
      text += source.slice(index);
      break;
    }
    budget.remaining -= 1;
    const char = source[index] ?? '';

    if (
      char === '\\' &&
      index + 1 < source.length &&
      ESCHAPABLE.has(source[index + 1] ?? '')
    ) {
      text += source[index + 1] ?? '';
      index += 2;
      continue;
    }

    if (char === '`') {
      const run = countRun(source, index, '`');
      budget.remaining -= run;
      const close = findBacktickClose(source, index + run, run, budget);
      if (close === -1) {
        text += '`'.repeat(run);
        index += run;
        continue;
      }
      let code = source.slice(index + run, close);
      if (
        code.length >= 2 &&
        code.startsWith(' ') &&
        code.endsWith(' ') &&
        code.trim() !== ''
      ) {
        code = code.slice(1, -1);
      }
      flush();
      pushInlineNode(nodes, { type: 'code', text: code }, budget);
      index = close + run;
      continue;
    }

    if (char === '[' && options.allowLinks) {
      const parsed = tryParseLink(source, index, budget);
      if (parsed !== null) {
        flush();
        const labelNodes = parseInline(parsed.label, {
          allowLinks: false,
          depth: options.depth + 1,
          budget,
        });
        if (parsed.target !== null) {
          pushInlineNode(
            nodes,
            {
              type: 'link',
              kind: parsed.target.kind,
              href: parsed.target.href,
              children: labelNodes,
            },
            budget,
          );
        } else {
          appendInlineNodes(nodes, labelNodes, budget);
        }
        index = parsed.next;
        continue;
      }
    }

    if (char === '*' || char === '_') {
      const run = countRun(source, index, char);
      budget.remaining -= run;
      const nextChar = source[index + run];
      const prevChar = index > 0 ? source[index - 1] : undefined;
      const canOpen =
        nextChar !== undefined &&
        !isWhitespaceChar(nextChar) &&
        (char !== '_' || prevChar === undefined || !isWordChar(prevChar));
      if (!canOpen) {
        text += char.repeat(run);
        index += run;
        continue;
      }

      type Candidate = {
        kind: 'strongEm' | 'strong' | 'em';
        markerLength: number;
      };
      const candidates: Candidate[] = [];
      if (run >= 3) {
        candidates.push({ kind: 'strongEm', markerLength: 3 });
      }
      if (run >= 2) {
        candidates.push({ kind: 'strong', markerLength: 2 });
      }
      candidates.push({ kind: 'em', markerLength: 1 });

      let matched = false;
      for (const candidate of candidates) {
        const from = index + candidate.markerLength;
        if (from >= source.length) continue;
        const close = findClosingEmphasis(
          source,
          from,
          char,
          candidate.markerLength,
          budget,
        );
        if (close === null) continue;
        const innerSource = source.slice(from, close.closeStart);
        if (innerSource === '') continue;
        const children = parseInline(innerSource, {
          allowLinks: options.allowLinks,
          depth: options.depth + 1,
          budget,
        });
        flush();
        if (candidate.kind === 'strongEm') {
          pushInlineNode(
            nodes,
            {
              type: 'strong',
              children: [{ type: 'em', children }],
            },
            budget,
          );
        } else if (candidate.kind === 'strong') {
          pushInlineNode(nodes, { type: 'strong', children }, budget);
        } else {
          pushInlineNode(nodes, { type: 'em', children }, budget);
        }
        index = close.closeEnd;
        matched = true;
        break;
      }
      if (matched) continue;

      text += char.repeat(run);
      index += run;
      continue;
    }

    text += char;
    index += 1;
  }

  flush();
  return nodes;
}

export function createMarkdownInlineBudget(): MarkdownInlineBudget {
  return {
    remaining: MARKDOWN_LIMITS.inlineScanBudget,
    nodes: 0,
  };
}

export function parseInlineMarkdown(
  source: string,
  allowLinks = true,
  budget: MarkdownInlineBudget = createMarkdownInlineBudget(),
): InlineNode[] {
  return parseInline(source, { allowLinks, depth: 0, budget });
}

export function inlinePlainText(nodes: InlineNode[]): string {
  let result = '';
  for (const node of nodes) {
    if (node.type === 'text' || node.type === 'code') {
      result += node.text;
    } else {
      result += inlinePlainText(node.children);
    }
  }
  return result;
}

function measureIndent(line: string): number {
  let columns = 0;
  let index = 0;
  while (index < line.length) {
    const char = line[index];
    if (char === ' ') {
      columns += 1;
      index += 1;
      continue;
    }
    if (char === '\t') {
      columns += 4;
      index += 1;
      continue;
    }
    break;
  }
  return columns;
}

function stripIndent(line: string, maxColumns: number): string {
  let columns = 0;
  let index = 0;
  while (index < line.length && columns < maxColumns) {
    const char = line[index];
    if (char === ' ') {
      columns += 1;
      index += 1;
      continue;
    }
    if (char === '\t') {
      columns += 4;
      index += 1;
      continue;
    }
    break;
  }
  return line.slice(index);
}

function sanitizeLanguageLabel(value: string): string | null {
  if (value === '') return null;
  const cleaned: string[] = [];
  const scanLimit = MARKDOWN_LIMITS.languageLabel * 4;
  let scanned = 0;
  let truncated = false;
  // Iterate lazily and stop early so a giant fence info token is never copied
  // into an array in full.
  for (const char of value) {
    if (scanned >= scanLimit) {
      truncated = true;
      break;
    }
    scanned += 1;
    const code = char.codePointAt(0) ?? 0;
    if (code <= 0x20 || code === 0x7f) continue;
    if (cleaned.length >= MARKDOWN_LIMITS.languageLabel) {
      truncated = true;
      break;
    }
    cleaned.push(char);
  }
  if (cleaned.length === 0) return null;
  if (truncated) {
    return `${cleaned.slice(0, MARKDOWN_LIMITS.languageLabel - 1).join('')}…`;
  }
  return cleaned.join('');
}

function parseFenceOpen(line: string): FenceOpen | null {
  const match = FENCE_OPEN_REGEX.exec(line);
  if (!match) return null;
  const fence = match[1] ?? '';
  const char = fence[0];
  if (char !== '`' && char !== '~') return null;
  const info = match[2] ?? '';
  if (char === '`' && info.includes('`')) return null;
  const tokenScanLimit = MARKDOWN_LIMITS.languageLabel * 4;
  let tokenEnd = 0;
  while (
    tokenEnd < info.length &&
    tokenEnd < tokenScanLimit &&
    !isWhitespaceChar(info[tokenEnd] ?? '')
  ) {
    tokenEnd += 1;
  }
  const firstToken = info.slice(0, tokenEnd);
  return {
    char,
    length: fence.length,
    language: sanitizeLanguageLabel(firstToken),
  };
}

function isFenceClose(
  line: string,
  char: '`' | '~',
  minLength: number,
): boolean {
  const match = FENCE_CLOSE_REGEX.exec(line);
  if (!match) return false;
  const fence = match[1] ?? '';
  return fence[0] === char && fence.length >= minLength;
}

function parseHeading(
  line: string,
): { level: MarkdownHeadingLevel; source: string } | null {
  const match = HEADING_REGEX.exec(line);
  if (!match) return null;
  const level = Math.min(6, Math.max(1, (match[1] ?? '').length));
  const source = (match[2] ?? '').replace(/[ \t]+#+[ \t]*$/, '');
  return { level: level as MarkdownHeadingLevel, source };
}

function parseListItem(line: string): ParsedListItem | null {
  const match = LIST_ITEM_REGEX.exec(line);
  if (!match) return null;
  const indentText = match[1] ?? '';
  const marker = match[2] ?? '';
  const spacing = match[3] ?? '';
  const content = match[4] ?? '';
  const indent = measureIndent(indentText);
  const ordered = /^\d/.test(marker);
  const parsedStart = ordered ? Number.parseInt(marker, 10) : 1;
  const spacingColumns = Math.min(measureIndent(spacing), 4);
  const markerColumns = ordered ? marker.length : 1;
  return {
    indent,
    ordered,
    start: Number.isFinite(parsedStart) ? parsedStart : 1,
    contentIndent: indent + markerColumns + Math.max(1, spacingColumns),
    content,
  };
}

function createBlockBudget(): BlockBudget {
  return { blocks: 0, listItems: 0, truncated: false };
}

function reserveBlock(budget: BlockBudget): boolean {
  if (budget.truncated || budget.blocks >= MARKDOWN_LIMITS.blocks) {
    budget.truncated = true;
    return false;
  }
  budget.blocks += 1;
  return true;
}

function reserveListItem(budget: BlockBudget): boolean {
  if (budget.truncated || budget.listItems >= MARKDOWN_LIMITS.listItems) {
    budget.truncated = true;
    return false;
  }
  budget.listItems += 1;
  return true;
}

function parseListBlocks(
  lines: string[],
  startIndex: number,
  depth: number,
  budget: BlockBudget,
): { block: MarkdownBlock; next: number } {
  const first = parseListItem(lines[startIndex] ?? '');
  if (first === null) {
    return {
      block: { type: 'paragraph', source: lines[startIndex] ?? '' },
      next: startIndex + 1,
    };
  }
  const baseIndent = first.indent;
  const ordered = first.ordered;
  const startNumber = first.start;
  const items: MarkdownListItem[] = [];
  let index = startIndex;

  while (index < lines.length && !budget.truncated) {
    if (isBlankLine(lines[index] ?? '')) {
      let nextIndex = index;
      while (nextIndex < lines.length && isBlankLine(lines[nextIndex] ?? '')) {
        nextIndex += 1;
      }
      if (nextIndex >= lines.length) {
        index = nextIndex;
        break;
      }
      const nextItem = parseListItem(lines[nextIndex] ?? '');
      if (
        nextItem !== null &&
        nextItem.indent === baseIndent &&
        nextItem.ordered === ordered
      ) {
        index = nextIndex;
        continue;
      }
      break;
    }

    const itemStart = parseListItem(lines[index] ?? '');
    if (
      itemStart === null ||
      itemStart.indent !== baseIndent ||
      itemStart.ordered !== ordered
    ) {
      break;
    }
    if (!reserveListItem(budget)) break;

    const contentIndent = itemStart.contentIndent;
    const itemLines: string[] = [itemStart.content];
    index += 1;

    while (index < lines.length && !budget.truncated) {
      const current = lines[index] ?? '';
      if (isBlankLine(current)) {
        let nextIndex = index;
        while (
          nextIndex < lines.length &&
          isBlankLine(lines[nextIndex] ?? '')
        ) {
          nextIndex += 1;
        }
        if (nextIndex >= lines.length) {
          index = nextIndex;
          break;
        }
        const nextLine = lines[nextIndex] ?? '';
        if (measureIndent(nextLine) > baseIndent) {
          itemLines.push('');
          index = nextIndex;
          continue;
        }
        index = nextIndex;
        break;
      }
      const currentIndent = measureIndent(current);
      if (currentIndent > baseIndent) {
        itemLines.push(stripIndent(current, contentIndent));
        index += 1;
        continue;
      }
      break;
    }

    items.push({ blocks: parseBlocks(itemLines, depth + 1, budget) });
    if (budget.truncated) break;
    if (index >= lines.length) break;
    const nextItem = parseListItem(lines[index] ?? '');
    if (
      nextItem === null ||
      nextItem.indent !== baseIndent ||
      nextItem.ordered !== ordered
    ) {
      break;
    }
  }

  return {
    block: { type: 'list', ordered, start: startNumber, items },
    next: index,
  };
}

function parseBlocks(
  lines: string[],
  depth: number,
  budget: BlockBudget,
): MarkdownBlock[] {
  if (budget.truncated) return [];
  if (depth > MAX_BLOCK_DEPTH) {
    const source = lines.join('\n');
    return source === '' ? [] : [{ type: 'paragraph', source }];
  }
  const blocks: MarkdownBlock[] = [];
  let index = 0;
  while (index < lines.length && !budget.truncated) {
    const line = lines[index] ?? '';
    if (isBlankLine(line)) {
      index += 1;
      continue;
    }
    if (!reserveBlock(budget)) break;

    const fence = parseFenceOpen(line);
    if (fence !== null) {
      const codeLines: string[] = [];
      let cursor = index + 1;
      while (cursor < lines.length) {
        const candidate = lines[cursor] ?? '';
        if (isFenceClose(candidate, fence.char, fence.length)) {
          cursor += 1;
          break;
        }
        codeLines.push(candidate);
        cursor += 1;
      }
      blocks.push({
        type: 'code',
        language: fence.language,
        code: codeLines.join('\n'),
      });
      index = cursor;
      continue;
    }

    const heading = parseHeading(line);
    if (heading !== null) {
      blocks.push({
        type: 'heading',
        level: heading.level,
        source: heading.source,
      });
      index += 1;
      continue;
    }

    if (parseListItem(line) !== null) {
      const result = parseListBlocks(lines, index, depth, budget);
      blocks.push(result.block);
      index = result.next;
      continue;
    }

    const paragraphLines: string[] = [line];
    index += 1;
    while (index < lines.length) {
      const current = lines[index] ?? '';
      if (isBlankLine(current)) break;
      if (
        parseFenceOpen(current) !== null ||
        parseHeading(current) !== null ||
        parseListItem(current) !== null
      ) {
        break;
      }
      paragraphLines.push(current);
      index += 1;
    }
    blocks.push({ type: 'paragraph', source: paragraphLines.join('\n') });
  }
  return blocks;
}

function limitMarkdownInput(content: string): {
  content: string;
  truncated: boolean;
} {
  if (content.length <= MARKDOWN_LIMITS.inputLength) {
    return { content, truncated: false };
  }
  let end = MARKDOWN_LIMITS.inputLength;
  const lastCode = content.charCodeAt(end - 1);
  if (lastCode >= 0xd8_00 && lastCode <= 0xdb_ff) end -= 1;
  return { content: content.slice(0, end), truncated: true };
}

export function parseMarkdown(content: string): MarkdownBlock[] {
  if (content === '') return [];
  const limited = limitMarkdownInput(content);
  const normalized = limited.content.replace(/\r\n?/g, '\n');
  let lines = normalized.split('\n');
  let truncated = limited.truncated;
  if (lines.length > MARKDOWN_LIMITS.lines) {
    lines = lines.slice(0, MARKDOWN_LIMITS.lines);
    truncated = true;
  }
  const budget = createBlockBudget();
  const blocks = parseBlocks(lines, 0, budget);
  if (truncated || budget.truncated) {
    blocks.push({ type: 'paragraph', source: TRUNCATION_MARKER });
  }
  return blocks;
}
