import { render, screen, within } from '@testing-library/react';
import { makeMessage } from '@/test/fixtures';
import { ChatMessage, StreamingMessage } from './ChatMessage';

describe('ChatMessage Markdown rendering', () => {
  test('Should render assistant messages as Markdown and keep user messages as plain text', () => {
    const assistantMarkdown = [
      '# Build summary',
      '',
      'A **bold** answer with *italic* text and `inline code`.',
      '',
      '- First item',
      '- Second item',
      '',
      'Open the [docs](https://example.com/docs) or the [guide](/guide).',
      '',
      '<script>window.__chat_message_xss = 1</script>',
    ].join('\n');
    const { unmount } = render(
      <ChatMessage
        message={makeMessage('a1', 'assistant', assistantMarkdown)}
      />,
    );
    const assistant = screen.getByRole('article', { name: 'Aether message' });
    expect(
      within(assistant).getByRole('heading', {
        level: 2,
        name: 'Build summary',
      }),
    ).toBeInTheDocument();
    expect(assistant.querySelector('strong')?.textContent).toBe('bold');
    expect(assistant.querySelector('em')?.textContent).toBe('italic');
    expect(assistant.querySelector('p code')?.textContent).toBe('inline code');
    expect(within(assistant).getAllByRole('listitem')).toHaveLength(2);
    const external = within(assistant).getByRole('link', {
      name: /docs \(opens in a new tab\)/,
    });
    expect(external).toHaveAttribute('href', 'https://example.com/docs');
    expect(external).toHaveAttribute('target', '_blank');
    expect(external).toHaveAttribute('rel', 'noopener noreferrer');
    const relative = within(assistant).getByRole('link', { name: 'guide' });
    expect(relative).toHaveAttribute('href', '/guide');
    expect(relative).not.toHaveAttribute('target');
    expect(assistant.querySelector('script')).toBeNull();
    expect(assistant.textContent).toContain(
      '<script>window.__chat_message_xss = 1</script>',
    );
    unmount();

    const userContent =
      'Approve plan: **Cozy shop** [site](https://example.com) <script>alert(1)</script>';
    const { container } = render(
      <ChatMessage message={makeMessage('u1', 'user', userContent)} />,
    );
    const user = screen.getByRole('article', { name: 'Your message' });
    expect(user.textContent).toContain(userContent);
    expect(user.querySelector('strong, em, a, ul, ol, h2, script')).toBeNull();
    expect(container.querySelector('a')).toBeNull();
  });

  test('Should safely render partial streaming Markdown and update to complete formatting', () => {
    const { rerender, container } = render(
      <StreamingMessage text={'## Streaming title\n\n- **Item'} />,
    );
    const streaming = screen.getByRole('article', {
      name: 'Aether is responding',
    });
    expect(streaming.querySelector('h3')?.textContent).toBe('Streaming title');
    expect(streaming.querySelectorAll('li')).toHaveLength(1);
    expect(streaming.textContent).toContain('**Item');
    expect(streaming.querySelector('strong')).toBeNull();
    expect(streaming.querySelector('[aria-hidden="true"]')).not.toBeNull();
    expect(container.querySelector('script')).toBeNull();

    rerender(
      <StreamingMessage
        text={
          '## Streaming title\n\n- **Item one**\n\nDone with [docs](/docs).'
        }
      />,
    );
    expect(streaming.querySelector('li strong')?.textContent).toBe('Item one');
    expect(
      within(streaming).getByRole('link', { name: 'docs' }),
    ).toHaveAttribute('href', '/docs');
    expect(streaming.textContent).toContain('Done with docs.');
    expect(streaming.textContent).not.toContain('**');
  });
});
