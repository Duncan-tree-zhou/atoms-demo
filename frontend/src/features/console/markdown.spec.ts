import {
  classifyLinkTarget,
  createMarkdownInlineBudget,
  type InlineNode,
  inlinePlainText,
  MARKDOWN_LIMITS,
  parseInlineMarkdown,
  parseMarkdown,
} from './markdown';

function collectInlineTypes(nodes: InlineNode[]): string[] {
  const types: string[] = [];
  for (const node of nodes) {
    types.push(node.type);
    if (node.type === 'strong' || node.type === 'em' || node.type === 'link') {
      types.push(...collectInlineTypes(node.children));
    }
  }
  return types;
}

function findInlineNode<T extends InlineNode['type']>(
  nodes: InlineNode[],
  type: T,
): Extract<InlineNode, { type: T }> | null {
  for (const node of nodes) {
    if (node.type === type) return node as Extract<InlineNode, { type: T }>;
    if (node.type === 'strong' || node.type === 'em' || node.type === 'link') {
      const nested = findInlineNode(node.children, type);
      if (nested !== null) return nested;
    }
  }
  return null;
}

describe('Markdown block parser', () => {
  test('Should parse headings from level 1 through 6 and leave non-headings as paragraphs', () => {
    const blocks = parseMarkdown(
      '# One\n\n## Two\n\n##### Five\n\n###### Six\n\n#hashtag\n\n## Closed ##',
    );
    expect(blocks[0]).toEqual({ type: 'heading', level: 1, source: 'One' });
    expect(blocks[1]).toEqual({ type: 'heading', level: 2, source: 'Two' });
    expect(blocks[2]).toEqual({ type: 'heading', level: 5, source: 'Five' });
    expect(blocks[3]).toEqual({ type: 'heading', level: 6, source: 'Six' });
    expect(blocks[4]).toEqual({ type: 'paragraph', source: '#hashtag' });
    expect(blocks[5]).toEqual({ type: 'heading', level: 2, source: 'Closed' });
  });

  test('Should preserve simple paragraphs, blank lines and soft line breaks', () => {
    expect(parseMarkdown('I built a coffee shop page.')).toEqual([
      { type: 'paragraph', source: 'I built a coffee shop page.' },
    ]);
    expect(parseMarkdown('Line one\nLine two\n\nSecond paragraph')).toEqual([
      { type: 'paragraph', source: 'Line one\nLine two' },
      { type: 'paragraph', source: 'Second paragraph' },
    ]);
    expect(parseMarkdown('')).toEqual([]);
    expect(parseMarkdown('\n\n  \n')).toEqual([]);
  });

  test('Should parse unordered, ordered and nested lists with item blocks', () => {
    const unordered = parseMarkdown('- one\n* two\n+ three');
    expect(unordered).toHaveLength(1);
    const list = unordered[0];
    expect(list?.type).toBe('list');
    if (list?.type !== 'list') return;
    expect(list.ordered).toBe(false);
    expect(list.items).toHaveLength(3);
    expect(list.items[0]?.blocks[0]).toEqual({
      type: 'paragraph',
      source: 'one',
    });
    expect(list.items[2]?.blocks[0]).toEqual({
      type: 'paragraph',
      source: 'three',
    });

    const nested = parseMarkdown(
      '- parent\n  - child\n    1. grandchild\n- sibling',
    );
    expect(nested).toHaveLength(1);
    const nestedList = nested[0];
    expect(nestedList?.type).toBe('list');
    if (nestedList?.type !== 'list') return;
    expect(nestedList.items).toHaveLength(2);
    const firstItem = nestedList.items[0];
    expect(firstItem?.blocks[0]).toEqual({
      type: 'paragraph',
      source: 'parent',
    });
    expect(firstItem?.blocks[1]?.type).toBe('list');
    const childList = firstItem?.blocks[1];
    if (childList?.type !== 'list') return;
    expect(childList.items[0]?.blocks[1]?.type).toBe('list');
    const grandchildList = childList.items[0]?.blocks[1];
    if (grandchildList?.type !== 'list') return;
    expect(grandchildList.ordered).toBe(true);
    expect(grandchildList.items[0]?.blocks[0]).toEqual({
      type: 'paragraph',
      source: 'grandchild',
    });

    const ordered = parseMarkdown('1. first\n2. second\n3. third');
    const orderedBlock = ordered[0];
    expect(orderedBlock?.type).toBe('list');
    if (orderedBlock?.type !== 'list') return;
    expect(orderedBlock.ordered).toBe(true);
    expect(orderedBlock.start).toBe(1);
    expect(orderedBlock.items).toHaveLength(3);

    const started = parseMarkdown('4. fourth\n5. fifth');
    const startedBlock = started[0];
    expect(startedBlock?.type).toBe('list');
    if (startedBlock?.type !== 'list') return;
    expect(startedBlock.start).toBe(4);
    expect(startedBlock.items).toHaveLength(2);
  });

  test('Should parse list continuation lines and loose list items safely', () => {
    const blocks = parseMarkdown(
      '- first line\n  second line\n\n- next item\n\nAfter list',
    );
    expect(blocks).toHaveLength(2);
    const list = blocks[0];
    expect(list?.type).toBe('list');
    if (list?.type !== 'list') return;
    expect(list.items).toHaveLength(2);
    expect(list.items[0]?.blocks[0]).toEqual({
      type: 'paragraph',
      source: 'first line\nsecond line',
    });
    expect(blocks[1]).toEqual({ type: 'paragraph', source: 'After list' });
  });

  test('Should parse fenced code blocks with optional language labels and unclosed fences', () => {
    const blocks = parseMarkdown('```ts\nconst x = 1;\nconst y = 2;\n```');
    expect(blocks).toEqual([
      {
        type: 'code',
        language: 'ts',
        code: 'const x = 1;\nconst y = 2;',
      },
    ]);

    expect(parseMarkdown('```\nplain code\n```')).toEqual([
      { type: 'code', language: null, code: 'plain code' },
    ]);

    expect(parseMarkdown('~~~js\nlet a = 1;\n~~~')).toEqual([
      { type: 'code', language: 'js', code: 'let a = 1;' },
    ]);

    expect(parseMarkdown('```html\n<b>literal</b>\n')).toEqual([
      { type: 'code', language: 'html', code: '<b>literal</b>\n' },
    ]);

    const dangerousLanguage = parseMarkdown(
      '```<script>alert(1)</script>\ncode\n```',
    );
    expect(dangerousLanguage[0]).toEqual({
      type: 'code',
      language: '<script>alert(1)</script>',
      code: 'code',
    });
  });

  test('Should keep raw HTML as literal paragraph text and never throw on malformed or long input', () => {
    const raw = '<script>alert(1)</script><img src=x onerror=alert(1)>';
    expect(parseMarkdown(raw)).toEqual([{ type: 'paragraph', source: raw }]);

    const malformed = [
      '**unclosed',
      '__unclosed',
      '[label](https://example.com',
      '[label](',
      '```unclosed\ncode',
      '`unclosed',
      '***',
      '[]()',
      '((((',
      '&'.repeat(100),
    ];
    for (const input of malformed) {
      expect(() => parseMarkdown(input)).not.toThrow();
    }

    expect(() => parseMarkdown('*'.repeat(20_000))).not.toThrow();
    expect(() => parseMarkdown('['.repeat(5000))).not.toThrow();
    expect(() => parseMarkdown(`${'**a '.repeat(4000)}\n- item`)).not.toThrow();
    expect(() =>
      parseMarkdown(`${'  '.repeat(30)}- deeply indented`),
    ).not.toThrow();
  });
});

describe('Markdown inline parser', () => {
  test('Should parse bold, italic, bold+italic and nested emphasis', () => {
    const bold = parseInlineMarkdown('**bold**');
    expect(collectInlineTypes(bold)).toEqual(['strong', 'text']);
    expect(inlinePlainText(bold)).toBe('bold');

    const underscoreBold = parseInlineMarkdown('__bold__');
    expect(findInlineNode(underscoreBold, 'strong')).not.toBeNull();

    const italic = parseInlineMarkdown('*italic*');
    expect(collectInlineTypes(italic)).toEqual(['em', 'text']);

    const underscoreItalic = parseInlineMarkdown('_italic_');
    expect(findInlineNode(underscoreItalic, 'em')).not.toBeNull();

    const both = parseInlineMarkdown('***bold italic***');
    const strong = findInlineNode(both, 'strong');
    expect(strong).not.toBeNull();
    expect(strong?.children[0]?.type).toBe('em');
    expect(inlinePlainText(both)).toBe('bold italic');

    const strongWithItalic = parseInlineMarkdown('**bold and *italic***');
    const outerStrong = findInlineNode(strongWithItalic, 'strong');
    expect(outerStrong).not.toBeNull();
    expect(findInlineNode(strongWithItalic, 'em')).not.toBeNull();
    expect(inlinePlainText(strongWithItalic)).toBe('bold and italic');

    const italicWithStrong = parseInlineMarkdown('*italic and **bold***');
    expect(findInlineNode(italicWithStrong, 'em')).not.toBeNull();
    expect(findInlineNode(italicWithStrong, 'strong')).not.toBeNull();
    expect(inlinePlainText(italicWithStrong)).toBe('italic and bold');

    const mixedMarkers = parseInlineMarkdown('**a _b_ c** and *d*');
    expect(inlinePlainText(mixedMarkers)).toBe('a b c and d');
    expect(findInlineNode(mixedMarkers, 'strong')).not.toBeNull();
    expect(findInlineNode(mixedMarkers, 'em')).not.toBeNull();
  });

  test('Should keep intraword underscores, escapes, unmatched delimiters and plain text literal', () => {
    const intraword = parseInlineMarkdown('snake_case_name and foo_bar');
    expect(collectInlineTypes(intraword)).toEqual(['text']);
    expect(inlinePlainText(intraword)).toBe('snake_case_name and foo_bar');

    const escaped = parseInlineMarkdown('\\*not italic\\* and \\[x\\](y)');
    expect(collectInlineTypes(escaped)).toEqual(['text']);
    expect(inlinePlainText(escaped)).toBe('*not italic* and [x](y)');

    const unmatched = parseInlineMarkdown('**bold *italic ** and [x](');
    expect(inlinePlainText(unmatched)).toBe('**bold *italic ** and [x](');
    expect(findInlineNode(unmatched, 'strong')).toBeNull();

    const plain = parseInlineMarkdown('I built a coffee shop page.');
    expect(plain).toEqual([
      { type: 'text', text: 'I built a coffee shop page.' },
    ]);
  });

  test('Should parse inline code literally without parsing markdown inside it', () => {
    const nodes = parseInlineMarkdown(
      'Use `**not bold** [x](https://example.com) <b>raw</b>` now',
    );
    const code = findInlineNode(nodes, 'code');
    expect(code).not.toBeNull();
    expect(code?.text).toBe('**not bold** [x](https://example.com) <b>raw</b>');
    expect(findInlineNode(nodes, 'strong')).toBeNull();
    expect(findInlineNode(nodes, 'link')).toBeNull();
    expect(inlinePlainText(nodes)).toBe(
      'Use **not bold** [x](https://example.com) <b>raw</b> now',
    );

    const unmatched = parseInlineMarkdown('`unclosed **bold**');
    expect(inlinePlainText(unmatched)).toBe('`unclosed bold');
  });

  test('Should parse safe links and render unsafe links as plain labels', () => {
    const external = parseInlineMarkdown(
      'See [**Docs**](https://example.com/docs) now',
    );
    const externalLink = findInlineNode(external, 'link');
    expect(externalLink).not.toBeNull();
    expect(externalLink?.kind).toBe('external');
    expect(externalLink?.href).toBe('https://example.com/docs');
    expect(inlinePlainText(external)).toBe('See Docs now');

    const relative = parseInlineMarkdown('[Guide](/guide)');
    const relativeLink = findInlineNode(relative, 'link');
    expect(relativeLink?.kind).toBe('relative');
    expect(relativeLink?.href).toBe('/guide');

    for (const unsafe of [
      'javascript:alert(1)',
      'data:text/html,<script>alert(1)</script>',
      'vbscript:msgbox(1)',
      'file:///etc/passwd',
      '//evil.example/path',
      '&#106;avascript:alert(1)',
      '&#X6A;avascript:alert(1)',
      '&#X2F;&#X2F;evil.example',
      '&#X64;ata:text/html,<script>alert(1)</script>',
      'java&#115;cript:alert(1)',
      'java&#X73;cript:alert(1)',
      'javascript&colon;alert(1)',
      'java\tscript:alert(1)',
      '\u0000javascript:alert(1)',
      '',
    ]) {
      const nodes = parseInlineMarkdown(`[click here](${unsafe})`);
      expect(findInlineNode(nodes, 'link')).toBeNull();
      expect(inlinePlainText(nodes)).toBe('click here');
    }

    const malformed = parseInlineMarkdown('[label](https://example.com');
    expect(findInlineNode(malformed, 'link')).toBeNull();
    expect(inlinePlainText(malformed)).toBe('[label](https://example.com');
  });

  test('Should keep raw HTML and HTML entities as literal text', () => {
    const raw =
      '<script>alert(1)</script><img src=x onerror=alert(1)><svg onload=alert(1)><iframe src=x></iframe><style>body{}</style>';
    const nodes = parseInlineMarkdown(raw);
    expect(collectInlineTypes(nodes)).toEqual(['text']);
    expect(inlinePlainText(nodes)).toBe(raw);

    const entities = parseInlineMarkdown('Petal &amp; Pine and &lt;script&gt;');
    expect(collectInlineTypes(entities)).toEqual(['text']);
    expect(inlinePlainText(entities)).toBe(
      'Petal &amp; Pine and &lt;script&gt;',
    );
    expect(parseMarkdown('# Petal &amp; Pine\n\n- &lt;item&gt;')).toEqual([
      { type: 'heading', level: 1, source: 'Petal &amp; Pine' },
      {
        type: 'list',
        ordered: false,
        start: 1,
        items: [
          {
            blocks: [{ type: 'paragraph', source: '&lt;item&gt;' }],
          },
        ],
      },
    ]);
  });
});

describe('Markdown link classification', () => {
  test('Should allow external http/https, safe relative paths and mailto links', () => {
    expect(classifyLinkTarget('https://example.com/docs?x=1#top')).toEqual({
      kind: 'external',
      href: 'https://example.com/docs?x=1#top',
    });
    expect(classifyLinkTarget('http://example.com')).toEqual({
      kind: 'external',
      href: 'http://example.com',
    });
    expect(classifyLinkTarget('HTTPS://EXAMPLE.COM/Path')).toEqual({
      kind: 'external',
      href: 'HTTPS://EXAMPLE.COM/Path',
    });
    expect(classifyLinkTarget('https://example.com/wiki/Foo_(bar)')).toEqual({
      kind: 'external',
      href: 'https://example.com/wiki/Foo_(bar)',
    });
    for (const relative of [
      '/docs/guide',
      './local',
      '../up',
      '#section',
      '?q=1',
      'page.html',
    ]) {
      expect(classifyLinkTarget(relative)).toEqual({
        kind: 'relative',
        href: relative,
      });
    }
    expect(classifyLinkTarget('mailto:hello@example.com')).toEqual({
      kind: 'mailto',
      href: 'mailto:hello@example.com',
    });
    // Safe entity-obfuscated/encoded destinations still classify normally.
    expect(classifyLinkTarget('&#X68;ttps://example.com/path')).toEqual({
      kind: 'external',
      href: 'https://example.com/path',
    });
    expect(classifyLinkTarget('https&colon;//example.com')).toEqual({
      kind: 'external',
      href: 'https://example.com',
    });
    expect(classifyLinkTarget('https://example.com/?a=1&amp;b=2')).toEqual({
      kind: 'external',
      href: 'https://example.com/?a=1&b=2',
    });
    expect(classifyLinkTarget('&#X2F;docs/guide')).toEqual({
      kind: 'relative',
      href: '/docs/guide',
    });
    expect(classifyLinkTarget('&#X23;section')).toEqual({
      kind: 'relative',
      href: '#section',
    });
    expect(classifyLinkTarget('&#X3F;q=1')).toEqual({
      kind: 'relative',
      href: '?q=1',
    });
  });

  test('Should reject unsafe schemes, protocol-relative, obfuscated and malformed URLs', () => {
    const unsafe = [
      'javascript:alert(1)',
      'JaVaScRiPt:alert(1)',
      ' javascript:alert(1)',
      'java\tscript:alert(1)',
      'java\nscript:alert(1)',
      'java\0script:alert(1)',
      'java script:alert(1)',
      'java\u00a0script:alert(1)',
      'data:text/html,<script>alert(1)</script>',
      'vbscript:msgbox(1)',
      'file:///etc/passwd',
      'blob:https://example.com/id',
      '//evil.example/path',
      '///evil.example/path',
      '\\\\evil.example\\share',
      '&#106;avascript:alert(1)',
      '&#x6a;avascript:alert(1)',
      '&#X6A;avascript:alert(1)',
      '&#X6A;avascript&colon;alert(1)',
      '&#X2F;&#X2F;evil.example',
      '&#X2F;&#x2F;evil.example',
      '&#X64;ata:text/html,<script>alert(1)</script>',
      '&#X56;bscript:msgbox(1)',
      'java&#115;cript:alert(1)',
      'java&#X73;cript:alert(1)',
      'javascript&colon;alert(1)',
      '&amp;#106;avascript:alert(1)',
      '&amp;#X6A;avascript:alert(1)',
      '&#38;#X6A;avascript:alert(1)',
      '&#X0A;javascript:alert(1)',
      '&#X0D;javascript:alert(1)',
      '&#X09;javascript:alert(1)',
      '&#X20;javascript:alert(1)',
      '&#X5C;evil.example',
      '&sol;&sol;evil.example',
      '&#X110000;evil.example',
      'https://example.com/&#x110000;',
      '\u0000javascript:alert(1)',
      'https://exa mple.com',
      'https://',
      'https://example.com/\nfoo',
      'http:/evil.example',
      'https:evil.example',
      '://missing',
      'mailto:not-an-email',
      'https://[::1',
      '',
      '   ',
      `https://example.com/${'a'.repeat(2100)}`,
    ];
    for (const url of unsafe) {
      expect(classifyLinkTarget(url), url).toBeNull();
    }
  });
});

describe('Markdown parser bounds', () => {
  test('Should bound giant fence labels, input length, lines, blocks, list items and shared inline nodes', () => {
    const giantLanguage = 'a'.repeat(60_000);
    const fenceBlocks = parseMarkdown(`\`\`\`${giantLanguage}\ncode\n\`\`\``);
    expect(fenceBlocks).toHaveLength(1);
    const fence = fenceBlocks[0];
    expect(fence?.type).toBe('code');
    if (fence?.type !== 'code') return;
    const languagePoints = Array.from(fence.language ?? '');
    expect(languagePoints.length).toBeLessThanOrEqual(
      MARKDOWN_LIMITS.languageLabel,
    );
    expect(languagePoints.at(-1)).toBe('…');
    expect(fence.code).toBe('code');

    const hugeInput = 'a'.repeat(MARKDOWN_LIMITS.inputLength + 5000);
    const inputBlocks = parseMarkdown(hugeInput);
    expect(inputBlocks.length).toBeLessThanOrEqual(2);
    expect(inputBlocks.at(-1)).toEqual({
      type: 'paragraph',
      source: '…[truncated]',
    });
    const inputText = inputBlocks
      .map((block) => (block.type === 'paragraph' ? block.source : ''))
      .join('\n');
    expect(inputText.length).toBeLessThanOrEqual(
      MARKDOWN_LIMITS.inputLength + 32,
    );

    const manyLines = 'line\n'.repeat(MARKDOWN_LIMITS.lines + 1000);
    const lineBlocks = parseMarkdown(manyLines);
    expect(lineBlocks.length).toBeLessThanOrEqual(2);
    expect(lineBlocks.at(-1)).toEqual({
      type: 'paragraph',
      source: '…[truncated]',
    });

    const manyBlocks = 'Paragraph\n\n'.repeat(MARKDOWN_LIMITS.blocks + 100);
    const blockList = parseMarkdown(manyBlocks);
    expect(blockList.length).toBeLessThanOrEqual(MARKDOWN_LIMITS.blocks + 1);
    expect(blockList.at(-1)).toEqual({
      type: 'paragraph',
      source: '…[truncated]',
    });

    const manyItems = '- item\n'.repeat(MARKDOWN_LIMITS.listItems + 100);
    const itemBlocks = parseMarkdown(manyItems);
    let itemCount = 0;
    for (const block of itemBlocks) {
      if (block.type === 'list') itemCount += block.items.length;
    }
    expect(itemCount).toBeLessThanOrEqual(MARKDOWN_LIMITS.listItems);
    expect(itemBlocks.at(-1)).toEqual({
      type: 'paragraph',
      source: '…[truncated]',
    });

    const budget = createMarkdownInlineBudget();
    const repeated = '*a* '.repeat(MARKDOWN_LIMITS.inlineNodes + 100);
    const inlineNodes = parseInlineMarkdown(repeated, true, budget);
    expect(budget.nodes).toBeLessThanOrEqual(MARKDOWN_LIMITS.inlineNodes + 1);
    expect(inlinePlainText(inlineNodes)).toContain('*a*');
    const afterBudget = parseInlineMarkdown('**tail**', true, budget);
    expect(afterBudget).toEqual([{ type: 'text', text: '**tail**' }]);
  });
});
