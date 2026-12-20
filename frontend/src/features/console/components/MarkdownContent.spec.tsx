import { render, screen } from '@testing-library/react';
import { MarkdownContent } from './MarkdownContent';

describe('MarkdownContent', () => {
  test('Should render headings, paragraphs and inline emphasis as semantic elements', () => {
    render(
      <MarkdownContent
        content={
          '# Main title\n\n## Section title\n\n### Subsection\n\n#### Minor\n\n##### Smaller\n\n###### Smallest'
        }
      />,
    );

    // Markdown # maps to h2 to avoid clashing with the page-level h1 title.
    const level2 = screen.getByRole('heading', {
      level: 2,
      name: 'Main title',
    });
    expect(level2.tagName).toBe('H2');
    expect(level2.className).toContain('text-base');
    expect(
      screen.getByRole('heading', { level: 3, name: 'Section title' }).tagName,
    ).toBe('H3');
    expect(
      screen.getByRole('heading', { level: 4, name: 'Subsection' }).tagName,
    ).toBe('H4');
    expect(
      screen.getByRole('heading', { level: 5, name: 'Minor' }).tagName,
    ).toBe('H5');
    expect(
      screen.getByRole('heading', { level: 6, name: 'Smaller' }).tagName,
    ).toBe('H6');
    expect(
      screen.getByRole('heading', { level: 6, name: 'Smallest' }).tagName,
    ).toBe('H6');

    const { container: emphasis } = render(
      <MarkdownContent
        content={
          'Plain **bold** __also bold__ *italic* _also italic_ ***both*** **bold and *italic*** with `code`'
        }
      />,
    );
    const strongs = emphasis.querySelectorAll('strong');
    const italics = emphasis.querySelectorAll('em');
    const codes = emphasis.querySelectorAll('code');
    expect(strongs.length).toBeGreaterThanOrEqual(4);
    expect(italics.length).toBeGreaterThanOrEqual(3);
    expect(codes).toHaveLength(1);
    expect(codes[0]?.textContent).toBe('code');
    expect(emphasis.textContent).toContain('bold and italic');
    expect(emphasis.textContent).not.toContain('**');
    expect(emphasis.textContent).not.toContain('__');
  });

  test('Should render unordered, ordered and nested lists with proper list semantics', () => {
    const { container } = render(
      <MarkdownContent
        content={
          '- First item\n- Second **item**\n  - Nested child\n\n1. Step one\n2. Step two'
        }
      />,
    );
    const unordered = container.querySelector('ul');
    const ordered = container.querySelector('ol');
    expect(unordered).not.toBeNull();
    expect(ordered).not.toBeNull();
    expect(unordered?.className).toContain('list-disc');
    expect(ordered?.className).toContain('list-decimal');
    expect(screen.getAllByRole('listitem')).toHaveLength(5);
    expect(screen.getByText('Nested child').closest('ul')).toBe(
      screen.getAllByRole('list')[1],
    );
    expect(withinList(container, 'Second item')).not.toBeNull();
    expect(screen.getByText('Step two')).toBeInTheDocument();
  });

  test('Should render inline code and fenced code blocks without parsing markdown inside', () => {
    const language = '<script>alert(1)</script>';
    const code =
      'const html = "<img src=x onerror=alert(1)>";\nconst bold = "**not bold**";';
    const { container } = render(
      <MarkdownContent
        content={`Inline \`**not bold** [x](https://example.com) <b>raw</b>\` code.\n\n\`\`\`${language}\n${code}\n\`\`\``}
      />,
    );

    const inlineCode = container.querySelector('p code');
    expect(inlineCode?.textContent).toBe(
      '**not bold** [x](https://example.com) <b>raw</b>',
    );
    // Markdown inside inline code is literal text.
    expect(container.querySelector('p strong')).toBeNull();
    expect(container.querySelector('p a')).toBeNull();

    const pre = container.querySelector('pre');
    const blockCode = pre?.querySelector('code');
    expect(pre).not.toBeNull();
    expect(blockCode?.textContent).toBe(code);
    expect(pre?.className).toContain('overflow-x-auto');
    expect(pre?.className).toContain('max-w-full');
    expect(pre?.className).toContain('whitespace-pre');
    const wrapper = container.querySelector(
      '[data-markdown-code-block="true"]',
    );
    expect(wrapper?.className).toContain('min-w-0');
    expect(wrapper?.className).toContain('max-w-full');
    expect(wrapper?.className).toContain('overflow-hidden');
    // The language label is plain text; raw HTML in it is escaped.
    expect(wrapper?.textContent).toContain(language);
    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('pre strong')).toBeNull();
    expect(container.querySelector('pre a')).toBeNull();
  });

  test('Should render safe external, relative and mailto links with safe attributes', () => {
    const { container } = render(
      <MarkdownContent
        content={
          '[External](https://example.com/docs) [Secure](http://example.com/a) [Guide](/guide) [Local](./local) [Up](../up) [Anchor](#section) [Query](?q=1) [Email](mailto:hey@example.com) [**Bold link**](https://example.com/bold)'
        }
      />,
    );
    const links = screen.getAllByRole('link');
    expect(links).toHaveLength(9);

    const external = screen.getByRole('link', {
      name: /External \(opens in a new tab\)/,
    });
    expect(external).toHaveAttribute('href', 'https://example.com/docs');
    expect(external).toHaveAttribute('target', '_blank');
    expect(external).toHaveAttribute('rel', 'noopener noreferrer');
    expect(external).toHaveAttribute('title', 'Opens in a new tab');
    expect(external.className).toContain('wrap-break-word');

    const secure = screen.getByRole('link', { name: /Secure/ });
    expect(secure).toHaveAttribute('href', 'http://example.com/a');
    expect(secure).toHaveAttribute('target', '_blank');
    expect(secure).toHaveAttribute('rel', 'noopener noreferrer');

    for (const name of ['Guide', 'Local', 'Up', 'Anchor', 'Query']) {
      const link = screen.getByRole('link', { name });
      expect(link).not.toHaveAttribute('target');
      expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    }
    expect(screen.getByRole('link', { name: 'Guide' })).toHaveAttribute(
      'href',
      '/guide',
    );
    expect(screen.getByRole('link', { name: 'Anchor' })).toHaveAttribute(
      'href',
      '#section',
    );
    expect(screen.getByRole('link', { name: 'Query' })).toHaveAttribute(
      'href',
      '?q=1',
    );

    const email = screen.getByRole('link', { name: 'Email' });
    expect(email).toHaveAttribute('href', 'mailto:hey@example.com');
    expect(email).not.toHaveAttribute('target');
    expect(email).toHaveAttribute('rel', 'noopener noreferrer');

    const boldLink = screen.getByRole('link', {
      name: /Bold link \(opens in a new tab\)/,
    });
    expect(boldLink.querySelector('strong')?.textContent).toBe('Bold link');
    expect(container.querySelectorAll('a')).toHaveLength(9);
  });

  test('Should render unsafe links as inert plain labels and never emit an unsafe href', () => {
    const cases = [
      '[js](javascript:alert(1))',
      '[data](data:text/html,<script>alert(1)</script>)',
      '[vb](vbscript:msgbox(1))',
      '[file](file:///etc/passwd)',
      '[blob](blob:https://example.com/id)',
      '[proto](//evil.example/path)',
      '[obf](&#106;avascript:alert(1))',
      '[entity](java&#115;cript:alert(1))',
      '[colon](javascript&colon;alert(1))',
      '[ctrl](java\tscript:alert(1))',
      '[space](java script:alert(1))',
      '[malformed](https://example.com',
      '[empty]()',
    ];
    for (const markdown of cases) {
      const { container, unmount } = render(
        <MarkdownContent content={markdown} />,
      );
      expect(container.querySelectorAll('a'), markdown).toHaveLength(0);
      expect(container.innerHTML, markdown).not.toContain('href=');
      expect(container.innerHTML, markdown).not.toContain('javascript:');
      expect(container.textContent?.trim(), markdown).not.toBe('');
      unmount();
    }
  });

  test('Should render raw HTML and script payloads as literal text without executing them', () => {
    const payload =
      '<script>window.__markdown_xss = "script"</script>\n\n<img src=x onerror="window.__markdown_xss = \'img\'">\n\n<svg onload="window.__markdown_xss = \'svg\'"></svg>\n\n<iframe src="https://evil.example"></iframe>\n\n<style>body { display: none; }</style>';
    const { container } = render(<MarkdownContent content={payload} />);

    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('svg')).toBeNull();
    expect(container.querySelector('iframe')).toBeNull();
    expect(container.querySelector('style')).toBeNull();
    expect(
      (globalThis as { __markdown_xss?: string }).__markdown_xss,
    ).toBeUndefined();
    expect(container.textContent).toContain(
      '<script>window.__markdown_xss = "script"</script>',
    );
    expect(container.textContent).toContain('<img src=x onerror=');
    expect(container.textContent).toContain('<svg onload=');
    expect(container.textContent).toContain('<iframe src=');
    expect(container.textContent).toContain('<style>');
  });

  test('Should not crash or log console errors on malformed or partial streaming markdown', () => {
    const errorSpy = vi.spyOn(console, 'error');
    const partials = [
      '## Streaming title\n\n- first **item',
      'Text with [link](https://example.com',
      '```ts\nconst x = 1;',
      'Unclosed `code and **bold',
      '[label](javascript:alert(1)',
      '*'.repeat(100),
      '['.repeat(100),
    ];
    for (const partial of partials) {
      expect(() => render(<MarkdownContent content={partial} />)).not.toThrow();
    }
    expect(errorSpy).not.toHaveBeenCalled();
    errorSpy.mockRestore();
  });

  test('Should preserve plain text content once without hidden or duplicated text', () => {
    const { container, rerender } = render(
      <MarkdownContent content="I built a coffee shop page." />,
    );
    expect(container.textContent).toBe('I built a coffee shop page.');
    expect(container.querySelectorAll('p')).toHaveLength(1);

    rerender(<MarkdownContent content="" />);
    expect(container.textContent).toBe('');
    expect(container.querySelectorAll('p')).toHaveLength(0);
    expect(container.querySelector('[aria-hidden="true"]')).toBeNull();

    rerender(
      <MarkdownContent
        content={'Line one\nLine two\n\n**Bold** and *italic*'}
      />,
    );
    expect(container.textContent).toBe('Line one\nLine twoBold and italic');
    expect(container.querySelectorAll('strong')).toHaveLength(1);
    expect(container.querySelectorAll('em')).toHaveLength(1);
  });
});

function withinList(container: HTMLElement, text: string): HTMLElement | null {
  for (const item of container.querySelectorAll('li')) {
    if (item.textContent?.includes(text)) return item;
  }
  return null;
}
