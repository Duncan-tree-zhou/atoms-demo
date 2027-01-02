import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  ASSET_ID,
  makeMediaAsset,
  makeMessage,
  VIDEO_ASSET_ID,
} from '@/test/fixtures';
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

  test('Should render user asset references as clickable thumbnail cards without raw UUIDs, handle deleted fallbacks, and escape XSS filenames', async () => {
    const user = userEvent.setup();
    const imageAsset = makeMediaAsset({
      id: ASSET_ID,
      kind: 'image',
      display_name: 'Hero Latte Shot',
    });
    const videoAsset = makeMediaAsset({
      id: VIDEO_ASSET_ID,
      kind: 'video',
      display_name: 'Promo Reel',
      duration_ms: 42_000,
    });
    const deletedId = '11111111-2222-4333-8444-555555555555';
    const xssFilename = '<script>window.__xss_card=1</script>hero.png';
    const onPreviewAsset = vi.fn();

    const content = [
      'Build a warm cafe hero with these assets.',
      `Use uploaded image "Hero Latte Shot" (asset_id: ${ASSET_ID})`,
      `Use uploaded video "Promo Reel" (asset_id: ${VIDEO_ASSET_ID})`,
      `Use uploaded image "${xssFilename}" (asset_id: ${deletedId})`,
    ].join('\n');

    render(
      <ChatMessage
        assetsById={
          new Map([
            [imageAsset.id, imageAsset],
            [videoAsset.id, videoAsset],
          ])
        }
        message={makeMessage('u-media', 'user', content)}
        onPreviewAsset={onPreviewAsset}
      />,
    );

    const article = screen.getByRole('article', { name: 'Your message' });
    // Raw 36-char UUIDs must never appear in visible text
    expect(article.textContent).not.toContain(ASSET_ID);
    expect(article.textContent).not.toContain(VIDEO_ASSET_ID);
    expect(article.textContent).not.toContain(deletedId);
    expect(article.textContent).not.toContain('asset_id:');
    expect(article.textContent).toContain(
      'Build a warm cafe hero with these assets.',
    );

    // Live image and video cards are clickable preview buttons with real thumbnails
    const imageCardBtn = within(article).getByRole('button', {
      name: 'Preview Hero Latte Shot',
    });
    expect(imageCardBtn.querySelector('img')?.getAttribute('src')).toContain(
      `/assets/${ASSET_ID}/content?variant=thumb`,
    );
    await user.click(imageCardBtn);
    expect(onPreviewAsset).toHaveBeenCalledWith(imageAsset);

    const videoCardBtn = within(article).getByRole('button', {
      name: 'Preview Promo Reel',
    });
    expect(videoCardBtn.textContent).toContain('Video · 00:42');
    await user.click(videoCardBtn);
    expect(onPreviewAsset).toHaveBeenCalledWith(videoAsset);

    // Deleted asset renders a non-clickable fallback card with XSS-safe plain text filename
    expect(article.querySelector('script')).toBeNull();
    const missingCard = article.querySelector<HTMLElement>(
      `[data-message-asset-card="${deletedId}"]`,
    );
    expect(missingCard).not.toBeNull();
    expect(missingCard).toHaveAttribute('data-asset-missing', 'true');
    expect(missingCard?.tagName).toBe('DIV');
    expect(missingCard?.textContent).toContain(xssFilename);
    expect(missingCard?.textContent).toContain('Image · Removed');
  });
});
