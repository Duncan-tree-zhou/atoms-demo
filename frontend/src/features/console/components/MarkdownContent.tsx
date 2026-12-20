import { cn } from 'cn';
import { type ReactNode, useMemo } from 'react';
import {
  createMarkdownInlineBudget,
  type InlineNode,
  inlinePlainText,
  type MarkdownBlock,
  type MarkdownInlineBudget,
  parseInlineMarkdown,
  parseMarkdown,
} from '../markdown';

const HEADING_TAGS = {
  2: 'h2',
  3: 'h3',
  4: 'h4',
  5: 'h5',
  6: 'h6',
} as const;

type HeadingTag = (typeof HEADING_TAGS)[keyof typeof HEADING_TAGS];

function headingLevelFor(markdownLevel: number): 2 | 3 | 4 | 5 | 6 {
  switch (markdownLevel) {
    case 1:
      return 2;
    case 2:
      return 3;
    case 3:
      return 4;
    case 4:
      return 5;
    default:
      return 6;
  }
}

function headingClassName(tag: HeadingTag): string {
  switch (tag) {
    case 'h2':
      return 'm-0 text-base leading-snug font-semibold';
    case 'h3':
      return 'm-0 text-sm leading-snug font-semibold';
    default:
      return 'm-0 text-xs leading-snug font-semibold tracking-wide uppercase';
  }
}

function renderInlineNodes(
  nodes: InlineNode[],
  keyPrefix: string,
): ReactNode[] {
  return nodes.map((node, index) => {
    const key = `${keyPrefix}-${index}`;
    switch (node.type) {
      case 'text':
        return node.text;
      case 'code':
        return (
          <code
            className="rounded-sm bg-muted px-1 py-0.5 font-mono text-[0.85em] wrap-break-word"
            key={key}
          >
            {node.text}
          </code>
        );
      case 'strong':
        return (
          <strong className="font-semibold" key={key}>
            {renderInlineNodes(node.children, key)}
          </strong>
        );
      case 'em':
        return (
          <em className="italic" key={key}>
            {renderInlineNodes(node.children, key)}
          </em>
        );
      case 'link': {
        const external = node.kind === 'external';
        const labelText = inlinePlainText(node.children).trim();
        const ariaLabel = external
          ? labelText === ''
            ? 'Opens in a new tab'
            : `${labelText} (opens in a new tab)`
          : undefined;
        return (
          <a
            aria-label={ariaLabel}
            className="font-medium wrap-break-word text-primary underline underline-offset-2 hover:text-primary/80 focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none"
            href={node.href}
            key={key}
            rel="noopener noreferrer"
            target={external ? '_blank' : undefined}
            title={external ? 'Opens in a new tab' : undefined}
          >
            {renderInlineNodes(node.children, key)}
          </a>
        );
      }
      default:
        return null;
    }
  });
}

function renderListItemContent(
  blocks: MarkdownBlock[],
  keyPrefix: string,
  inlineBudget: MarkdownInlineBudget,
): ReactNode {
  if (blocks.length === 0) return null;
  if (blocks.length === 1 && blocks[0]?.type === 'paragraph') {
    const paragraph = blocks[0];
    return (
      <div className="space-y-1">
        <p className="m-0 leading-relaxed wrap-break-word">
          {renderInlineNodes(
            parseInlineMarkdown(paragraph.source, true, inlineBudget),
            `${keyPrefix}-p`,
          )}
        </p>
      </div>
    );
  }
  return (
    <div className="space-y-1">
      {renderBlocks(blocks, keyPrefix, inlineBudget)}
    </div>
  );
}

function renderBlocks(
  blocks: MarkdownBlock[],
  keyPrefix: string,
  inlineBudget: MarkdownInlineBudget,
  trailing?: ReactNode,
): ReactNode[] {
  return blocks.map((block, index) => {
    const key = `${keyPrefix}-b${index}`;
    const isLast = index === blocks.length - 1;
    const nodeTrailing = isLast ? trailing : undefined;
    switch (block.type) {
      case 'heading': {
        const level = headingLevelFor(block.level);
        const Tag = HEADING_TAGS[level];
        return (
          <Tag className={headingClassName(Tag)} key={key}>
            {renderInlineNodes(
              parseInlineMarkdown(block.source, true, inlineBudget),
              `${key}-h`,
            )}
            {nodeTrailing}
          </Tag>
        );
      }
      case 'paragraph':
        return (
          <p className="m-0 leading-relaxed wrap-break-word" key={key}>
            {renderInlineNodes(
              parseInlineMarkdown(block.source, true, inlineBudget),
              `${key}-p`,
            )}
            {nodeTrailing}
          </p>
        );
      case 'list': {
        const items = block.items.map((item, itemIndex) => {
          const itemKey = `${key}-li${itemIndex}`;
          const trailingForItem =
            isLast && itemIndex === block.items.length - 1
              ? nodeTrailing
              : undefined;
          return (
            <li className="min-w-0 wrap-break-word" key={itemKey}>
              {renderListItemContent(item.blocks, `${itemKey}-c`, inlineBudget)}
              {trailingForItem}
            </li>
          );
        });
        if (block.ordered) {
          return (
            <ol
              className="m-0 list-decimal space-y-1 pl-5 marker:text-muted-foreground"
              key={key}
              start={block.start === 1 ? undefined : block.start}
            >
              {items}
            </ol>
          );
        }
        return (
          <ul
            className="m-0 list-disc space-y-1 pl-5 marker:text-muted-foreground"
            key={key}
          >
            {items}
          </ul>
        );
      }
      case 'code':
        return (
          <div
            className="max-w-full min-w-0 overflow-hidden rounded-md border border-border bg-muted/50"
            data-markdown-code-block="true"
            data-language={block.language ?? undefined}
            key={key}
          >
            {block.language !== null && (
              <div className="border-b border-border/70 px-3 py-1 text-[11px] leading-snug font-medium text-muted-foreground">
                {block.language}
              </div>
            )}
            <pre className="m-0 max-w-full overflow-x-auto p-3 font-mono text-xs leading-relaxed whitespace-pre">
              <code className="font-mono whitespace-pre">{block.code}</code>
            </pre>
          </div>
        );
      default:
        return null;
    }
  });
}

export function MarkdownContent({
  className,
  content,
  trailing,
}: {
  className?: string;
  content: string;
  trailing?: ReactNode;
}) {
  const blocks = useMemo(() => parseMarkdown(content), [content]);
  const inlineBudget = createMarkdownInlineBudget();
  const lastBlock = blocks[blocks.length - 1];
  const hostsTrailing =
    trailing !== undefined &&
    lastBlock !== undefined &&
    (lastBlock.type === 'paragraph' ||
      lastBlock.type === 'heading' ||
      lastBlock.type === 'list');
  return (
    <div
      className={cn(
        'max-w-full min-w-0 space-y-2 leading-relaxed wrap-break-word whitespace-pre-wrap',
        className,
      )}
    >
      {renderBlocks(
        blocks,
        'md',
        inlineBudget,
        hostsTrailing ? trailing : undefined,
      )}
      {!hostsTrailing ? trailing : null}
    </div>
  );
}
