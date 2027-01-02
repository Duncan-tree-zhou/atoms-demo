import '@/UI/Layout/global.css';
import {
  act,
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeHistory,
  makeMessage,
  makeSession,
  makeSessionRouteConfig,
  OTHER_SESSION_ID,
  publishedUrl,
  publishUrl,
  SESSION_ID,
  stubClipboard,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';
import { PublishPanel } from './PublishPanel';
import { SitePreviewPane } from './SitePreviewPane';

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 900);
});

afterEach(async () => {
  cleanup();
  window.scrollTo(0, 0);
  await page.viewport(1280, 800);
});

function expectNoHorizontalOverflow() {
  const doc = document.documentElement;
  expect(doc.scrollWidth).toBeLessThanOrEqual(doc.clientWidth + 1);
}

async function openSeededSession(
  user: ReturnType<typeof userEvent.setup>,
  session: ReturnType<typeof makeSession>,
) {
  const beforeSockets = MockWebSocket.instances.length;
  renderRoutes(createRoutes, { route: '/' });
  await user.click(
    await screen.findByRole('button', {
      name: new RegExp(`^${session.title}`),
    }),
  );
  await waitFor(() =>
    expect(MockWebSocket.instances.length).toBe(beforeSockets + 1),
  );
  const socket = latestSocket();
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return socket;
}

describe('Live Site Preview split-pane, short slug priority, unpublished banner & mobile Preview tab', () => {
  test('Should toggle desktop split-pane open/close, switch Desktop vs Mobile 390px frame, and keep zero horizontal overflow at 1280x900 and 1440x900', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      id: SESSION_ID,
      title: 'Spain Guide',
      published_url: publishedUrl(SESSION_ID),
      published_at: '2026-12-20T12:00:00Z',
    });
    seedMockSession({
      session,
      messages: makeHistory(),
      routeNames: ['spain-guide'],
      share: { published: true, image_url: null, favicon_url: null },
    });

    await openSeededSession(user, session);

    // Desktop tablist stays at the 4 workspace tabs; Preview is in the header toolbar.
    const tablist = screen.getByRole('tablist', { name: 'Console views' });
    expect(
      within(tablist)
        .getAllByRole('tab')
        .map((tab) => tab.textContent?.trim()),
    ).toEqual(['Chat', 'Assets', 'Data', 'Site config']);

    const toggleButton = screen.getByRole('button', { name: 'Preview' });
    expect(toggleButton).toHaveAttribute('aria-pressed', 'false');
    expect(
      screen.queryByRole('complementary', { name: 'Live site preview' }),
    ).not.toBeInTheDocument();

    // Open split-pane preview
    await user.click(toggleButton);
    expect(toggleButton).toHaveAttribute('aria-pressed', 'true');
    const previewPane = await screen.findByRole('complementary', {
      name: 'Live site preview',
    });

    const desktopBtn = within(previewPane).getByRole('button', {
      name: 'Desktop viewport',
    });
    const mobileBtn = within(previewPane).getByRole('button', {
      name: 'Mobile 390px viewport',
    });
    expect(desktopBtn).toHaveAttribute('aria-pressed', 'true');
    expect(mobileBtn).toHaveAttribute('aria-pressed', 'false');

    const iframe = previewPane.querySelector<HTMLIFrameElement>(
      '[data-preview-iframe="true"]',
    );
    expect(iframe).not.toBeNull();
    expect(iframe).toHaveAttribute('title', 'Live preview of Spain Guide');
    expect(iframe).toHaveAttribute('data-preview-viewport', 'desktop');
    expectNoHorizontalOverflow();

    // Switch to Mobile 390px mode at 1280x900
    await user.click(mobileBtn);
    expect(desktopBtn).toHaveAttribute('aria-pressed', 'false');
    expect(mobileBtn).toHaveAttribute('aria-pressed', 'true');
    const frame = previewPane.querySelector<HTMLElement>(
      '[data-preview-mobile-frame="true"]',
    );
    expect(frame).not.toBeNull();
    expect(Math.round(frame?.getBoundingClientRect().width ?? 0)).toBe(390);
    expect(
      previewPane.querySelector('[data-preview-iframe="true"]'),
    ).toHaveAttribute('data-preview-viewport', 'mobile');
    expectNoHorizontalOverflow();

    // Verify 1440x900 wide desktop layout also has zero horizontal overflow and exact 390px frame
    await page.viewport(1440, 900);
    await waitFor(() =>
      expect(Math.round(frame?.getBoundingClientRect().width ?? 0)).toBe(390),
    );
    expectNoHorizontalOverflow();

    // Close via pane Close button
    await user.click(
      within(previewPane).getByRole('button', { name: 'Close preview' }),
    );
    expect(
      screen.queryByRole('complementary', { name: 'Live site preview' }),
    ).not.toBeInTheDocument();
    expect(toggleButton).toHaveAttribute('aria-pressed', 'false');
  });

  test('Should prioritize custom short slug /p/<route-name>/ in both PublishPanel and SitePreviewPane, support Reload/Copy/Open/Share, and update immediately when Site config saves a new slug', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      id: SESSION_ID,
      title: 'Spain Guide',
      published_url: publishedUrl(SESSION_ID),
      published_at: '2026-12-20T12:00:00Z',
    });
    seedMockSession({
      session,
      messages: makeHistory(),
      routeNames: ['spain-guide'],
      share: { published: true, image_url: null, favicon_url: null },
    });

    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockResolvedValue();
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);

    await openSeededSession(user, session);

    const shortUrl = 'https://atoms.treezh.com/p/spain-guide/';

    // PublishPanel prioritizes /p/spain-guide/
    const publishPanel = await screen.findByRole('region', {
      name: 'Published site',
    });
    await waitFor(() =>
      expect(within(publishPanel).getByRole('link')).toHaveAttribute(
        'href',
        shortUrl,
      ),
    );
    expect(within(publishPanel).getByRole('link')).toHaveTextContent(shortUrl);
    await user.click(
      within(publishPanel).getByRole('button', { name: 'Copy published URL' }),
    );
    expect(writeText).toHaveBeenLastCalledWith(shortUrl);

    // SitePreviewPane prioritizes /p/spain-guide/
    await user.click(screen.getByRole('button', { name: 'Preview' }));
    const previewPane = await screen.findByRole('complementary', {
      name: 'Live site preview',
    });
    const urlInput = within(previewPane).getByLabelText('Published site URL');
    expect(urlInput).toHaveValue(shortUrl);
    expect(urlInput).toHaveAttribute('readonly');

    const iframe = previewPane.querySelector<HTMLIFrameElement>(
      '[data-preview-iframe="true"]',
    );
    expect(iframe).toHaveAttribute('src', '/p/spain-guide/?_preview=1');

    // Open in new tab link
    const openLink = within(previewPane).getByRole('link', {
      name: 'Open published site in new tab',
    });
    expect(openLink).toHaveAttribute('href', shortUrl);
    expect(openLink).toHaveAttribute('target', '_blank');
    expect(openLink).toHaveAttribute('rel', 'noopener noreferrer');

    // Copy preview URL
    await user.click(
      within(previewPane).getByRole('button', { name: 'Copy preview URL' }),
    );
    expect(writeText).toHaveBeenLastCalledWith(shortUrl);
    expect(
      within(previewPane).getByText('Preview URL copied to clipboard.'),
    ).toBeInTheDocument();

    // Reload bumps iframe nonce without mutating canonical URL bar
    await user.click(
      within(previewPane).getByRole('button', { name: 'Reload preview' }),
    );
    expect(iframe).toHaveAttribute('src', '/p/spain-guide/?_preview=2');
    expect(urlInput).toHaveValue(shortUrl);

    // Share & QR opens reusable dialog
    await user.click(
      within(previewPane).getByRole('button', { name: 'Share & QR' }),
    );
    expect(
      await screen.findByRole('dialog', { name: 'Share & QR' }),
    ).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Share & QR' }),
      ).not.toBeInTheDocument(),
    );

    // Updating custom route in Site config tab immediately updates preview & PublishPanel
    await user.click(screen.getByRole('tab', { name: 'Site config' }));
    const routeInput = await screen.findByLabelText('Route name 1');
    await user.clear(routeInput);
    await user.type(routeInput, 'madrid-trip');
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    await screen.findByText('Route names saved.');

    const updatedShortUrl = 'https://atoms.treezh.com/p/madrid-trip/';
    expect(urlInput).toHaveValue(updatedShortUrl);
    expect(iframe).toHaveAttribute('src', '/p/madrid-trip/?_preview=2');

    await user.click(screen.getByRole('tab', { name: 'Chat' }));
    expect(
      within(screen.getByRole('region', { name: 'Published site' })).getByRole(
        'link',
      ),
    ).toHaveAttribute('href', updatedShortUrl);
  });

  test('Should auto-open on first successful publish, auto-refresh iframe nonce on subsequent publish, and respect explicit collapse', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      id: SESSION_ID,
      title: 'Auto Refresh App',
      published_url: null,
      published_at: null,
    });
    seedMockSession({
      session,
      messages: makeHistory(),
      routeNames: ['fresh-site'],
    });
    worker.use(
      http.post(publishUrl(session.id), () =>
        HttpResponse.json(
          {
            ...session,
            status: 'publishing',
            updated_at: '2026-12-20T12:05:00Z',
          },
          { status: 202 },
        ),
      ),
    );

    const socket = await openSeededSession(user, session);
    expect(
      screen.queryByRole('complementary', { name: 'Live site preview' }),
    ).not.toBeInTheDocument();

    // First publish succeeds -> preview auto-opens with nonce=2 (1 initial + 1 publish bump)
    const defaultUrl = publishedUrl(SESSION_ID);
    await emitFrame(socket, {
      type: 'published',
      session_id: SESSION_ID,
      published_url: defaultUrl,
      published_at: '2026-12-20T12:06:00Z',
    });
    await emitFrame(socket, {
      type: 'session',
      session: {
        ...session,
        status: 'idle',
        published_url: defaultUrl,
        published_at: '2026-12-20T12:06:00Z',
        updated_at: '2026-12-20T12:06:00Z',
      },
    });

    const previewPane = await screen.findByRole('complementary', {
      name: 'Live site preview',
    });
    const iframe = previewPane.querySelector<HTMLIFrameElement>(
      '[data-preview-iframe="true"]',
    );
    await waitFor(() =>
      expect(iframe).toHaveAttribute('src', '/p/fresh-site/?_preview=2'),
    );

    // Second publish automatically bumps iframe src nonce to 3
    await emitFrame(socket, {
      type: 'published',
      session_id: SESSION_ID,
      published_url: defaultUrl,
      published_at: '2026-12-20T12:08:00Z',
    });
    await waitFor(() =>
      expect(iframe).toHaveAttribute('src', '/p/fresh-site/?_preview=3'),
    );

    // Explicitly collapsing Preview prevents auto-reopen on a third publish
    await user.click(
      within(previewPane).getByRole('button', { name: 'Close preview' }),
    );
    expect(
      screen.queryByRole('complementary', { name: 'Live site preview' }),
    ).not.toBeInTheDocument();

    await emitFrame(socket, {
      type: 'published',
      session_id: SESSION_ID,
      published_url: defaultUrl,
      published_at: '2026-12-20T12:10:00Z',
    });
    expect(
      screen.queryByRole('complementary', { name: 'Live site preview' }),
    ).not.toBeInTheDocument();
  });

  test('Should show Unpublished changes banner when an assistant turn finishes after published_at, show spinner while publishing, and clear banner + refresh iframe on Publish', async () => {
    const user = userEvent.setup();
    const defaultUrl = publishedUrl(SESSION_ID);
    const session = makeSession({
      id: SESSION_ID,
      title: 'Live Edit App',
      published_url: defaultUrl,
      published_at: '2026-12-20T12:00:00Z',
    });
    seedMockSession({
      session,
      messages: [
        makeMessage('u1', 'user', 'Build site', '2026-12-20T11:50:00Z'),
        makeMessage('a1', 'assistant', 'Built v1', '2026-12-20T11:55:00Z'),
      ],
      routeNames: ['live-edit'],
    });
    let publishCalls = 0;
    worker.use(
      http.post(publishUrl(session.id), () => {
        publishCalls += 1;
        return HttpResponse.json(
          {
            ...session,
            status: 'publishing',
            updated_at: '2026-12-20T12:06:00Z',
          },
          { status: 202 },
        );
      }),
    );

    const socket = await openSeededSession(user, session);
    await user.click(screen.getByRole('button', { name: 'Preview' }));
    const previewPane = await screen.findByRole('complementary', {
      name: 'Live site preview',
    });

    // Initially clean (assistant message was before published_at)
    expect(
      previewPane.querySelector('[data-unpublished-changes-banner="true"]'),
    ).toBeNull();
    const iframe = previewPane.querySelector<HTMLIFrameElement>(
      '[data-preview-iframe="true"]',
    );
    await waitFor(() =>
      expect(iframe).toHaveAttribute('src', '/p/live-edit/?_preview=1'),
    );

    // Assistant finishes a new edit turn after published_at
    await emitFrame(socket, {
      type: 'assistant_message',
      turn_id: 't-edit-2',
      message: makeMessage(
        'a2',
        'assistant',
        'Added pricing section',
        '2026-12-20T12:05:00Z',
        't-edit-2',
      ),
    });
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 't-edit-2',
      finish_reason: 'completed',
      turn_kind: 'execution',
    });

    const banner = previewPane.querySelector<HTMLElement>(
      '[data-unpublished-changes-banner="true"]',
    );
    expect(banner).not.toBeNull();
    if (!banner) throw new Error('Expected unpublished changes banner');
    expect(
      within(banner).getByText(
        'Unpublished changes — click Publish to update preview',
      ),
    ).toBeInTheDocument();

    // Click 1-click Publish in the banner
    const bannerPublishBtn = within(banner).getByRole('button', {
      name: 'Publish',
    });
    expect(bannerPublishBtn).toBeEnabled();
    await user.click(bannerPublishBtn);
    await waitFor(() => expect(publishCalls).toBe(1));

    // While publishing, banner button is disabled with spinner
    await waitFor(() => {
      const publishingBtn = within(banner).getByRole('button', {
        name: 'Publishing…',
      });
      expect(publishingBtn).toBeDisabled();
      expect(
        publishingBtn.querySelector('[data-publish-spinner="true"]'),
      ).not.toBeNull();
    });

    // Publish succeeds -> banner disappears immediately AND iframe reloads with incremented nonce
    await emitFrame(socket, {
      type: 'published',
      session_id: SESSION_ID,
      published_url: defaultUrl,
      published_at: '2026-12-20T12:07:00Z',
    });
    await emitFrame(socket, {
      type: 'session',
      session: {
        ...session,
        status: 'idle',
        published_url: defaultUrl,
        published_at: '2026-12-20T12:07:00Z',
        updated_at: '2026-12-20T12:07:00Z',
      },
    });

    await waitFor(() =>
      expect(
        previewPane.querySelector('[data-unpublished-changes-banner="true"]'),
      ).toBeNull(),
    );
    expect(iframe).toHaveAttribute('src', '/p/live-edit/?_preview=2');
  });

  test('Should render empty never-published state with Publish & preview CTA and respect disabled states', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      id: SESSION_ID,
      title: 'Unpublished App',
      published_url: null,
      published_at: null,
    });
    seedMockSession({
      session,
      messages: makeHistory(),
    });
    let publishCalls = 0;
    worker.use(
      http.post(publishUrl(session.id), () => {
        publishCalls += 1;
        return HttpResponse.json(
          {
            ...session,
            status: 'publishing',
            updated_at: '2026-12-20T12:05:00Z',
          },
          { status: 202 },
        );
      }),
    );

    const socket = await openSeededSession(user, session);
    await user.click(screen.getByRole('button', { name: 'Preview' }));
    const previewPane = await screen.findByRole('complementary', {
      name: 'Live site preview',
    });

    expect(
      within(previewPane).getByText("This site hasn't been published yet"),
    ).toBeInTheDocument();
    expect(
      previewPane.querySelector('[data-preview-iframe="true"]'),
    ).toBeNull();

    // While a turn is running, Publish & preview is disabled
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'generating',
    });
    expect(
      within(previewPane).getByRole('button', { name: 'Publish & preview' }),
    ).toBeDisabled();

    // Back to idle -> enabled, clicking triggers publish
    await emitFrame(socket, {
      type: 'status',
      session_id: SESSION_ID,
      status: 'idle',
    });
    const publishCta = within(previewPane).getByRole('button', {
      name: 'Publish & preview',
    });
    expect(publishCta).toBeEnabled();
    await user.click(publishCta);
    await waitFor(() => expect(publishCalls).toBe(1));
  });

  test('Should disable Publish & preview when a never-published session has no buildable assistant output yet', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      id: SESSION_ID,
      title: 'Brand New Empty App',
      published_url: null,
      published_at: null,
    });
    seedMockSession({ session, messages: [] });

    await openSeededSession(user, session);
    await user.click(screen.getByRole('button', { name: 'Preview' }));
    const previewPane = await screen.findByRole('complementary', {
      name: 'Live site preview',
    });

    expect(
      within(previewPane).getByRole('button', { name: 'Publish & preview' }),
    ).toBeDisabled();
    expect(
      within(previewPane).getByText(
        'Generate a site in Chat first before publishing.',
      ),
    ).toBeInTheDocument();
  });

  test('Should reset preview state cleanly when switching sessions without leaking URL, viewport, or banner', async () => {
    const user = userEvent.setup();
    const first = makeSession({
      id: SESSION_ID,
      title: 'First Published Site',
      published_url: publishedUrl(SESSION_ID),
      published_at: '2026-12-20T12:00:00Z',
      updated_at: '2026-12-20T12:10:00Z',
    });
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Second Draft Site',
      published_url: null,
      published_at: null,
      updated_at: '2026-12-20T12:09:00Z',
    });
    seedMockSession({
      session: first,
      messages: [
        makeMessage('a1', 'assistant', 'Newer edit', '2026-12-20T12:05:00Z'),
      ],
      routeNames: ['first-site'],
    });
    seedMockSession({
      session: second,
      messages: makeHistory(),
    });

    await openSeededSession(user, first);
    await user.click(screen.getByRole('button', { name: 'Preview' }));
    const firstPreview = await screen.findByRole('complementary', {
      name: 'Live site preview',
    });
    await waitFor(() =>
      expect(
        within(firstPreview).getByLabelText('Published site URL'),
      ).toHaveValue('https://atoms.treezh.com/p/first-site/'),
    );
    expect(
      firstPreview.querySelector('[data-unpublished-changes-banner="true"]'),
    ).not.toBeNull();
    await user.click(
      within(firstPreview).getByRole('button', {
        name: 'Mobile 390px viewport',
      }),
    );

    // Switch to Session B
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    const socketsBefore = MockWebSocket.instances.length;
    await user.click(
      within(sidebar).getByRole('button', { name: /^Second Draft Site/ }),
    );
    await waitFor(() =>
      expect(MockWebSocket.instances.length).toBe(socketsBefore + 1),
    );
    await connectSocket(latestSocket(), second);

    // Preview starts cleanly closed for Session B; opening it shows empty unpublished state with zero leaks
    expect(
      screen.queryByRole('complementary', { name: 'Live site preview' }),
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Preview' }));
    const secondPreview = await screen.findByRole('complementary', {
      name: 'Live site preview',
    });
    expect(
      within(secondPreview).getByText("This site hasn't been published yet"),
    ).toBeInTheDocument();
    expect(
      secondPreview.querySelector('[data-unpublished-changes-banner="true"]'),
    ).toBeNull();
    expect(
      within(secondPreview).getByRole('button', { name: 'Desktop viewport' }),
    ).toHaveAttribute('aria-pressed', 'true');
    expect(secondPreview.textContent).not.toContain('first-site');
  });

  test('Should reset internal viewport, reload nonce, and copy timers when SitePreviewPane sessionId prop changes directly', async () => {
    const user = userEvent.setup();
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockResolvedValue();
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);

    const { rerender, unmount } = render(
      <SitePreviewPane
        canPublish={true}
        hasUnpublishedChanges={false}
        onPublish={vi.fn()}
        publishDisabled={false}
        publishedAt="2026-12-20T12:00:00Z"
        publishedUrl={publishedUrl(SESSION_ID)}
        publishPending={false}
        routeConfig={makeSessionRouteConfig({
          session_id: SESSION_ID,
          route_names: ['alpha-site'],
        })}
        sessionId={SESSION_ID}
        sessionTitle="Alpha"
        status="idle"
      />,
    );

    await user.click(
      screen.getByRole('button', { name: 'Mobile 390px viewport' }),
    );
    await user.click(screen.getByRole('button', { name: 'Reload preview' }));
    await user.click(screen.getByRole('button', { name: 'Copy preview URL' }));
    expect(
      screen.getByText('Preview URL copied to clipboard.'),
    ).toBeInTheDocument();
    expect(
      document.querySelector('[data-preview-iframe="true"]'),
    ).toHaveAttribute('src', '/p/alpha-site/?_preview=2');

    // Switch sessionId prop directly without changing React key
    rerender(
      <SitePreviewPane
        canPublish={true}
        hasUnpublishedChanges={false}
        onPublish={vi.fn()}
        publishDisabled={false}
        publishedAt="2026-12-20T12:00:00Z"
        publishedUrl={publishedUrl(OTHER_SESSION_ID)}
        publishPending={false}
        routeConfig={makeSessionRouteConfig({
          session_id: OTHER_SESSION_ID,
          route_names: ['beta-site'],
        })}
        sessionId={OTHER_SESSION_ID}
        sessionTitle="Beta"
        status="idle"
      />,
    );

    expect(
      screen.getByRole('button', { name: 'Desktop viewport' }),
    ).toHaveAttribute('aria-pressed', 'true');
    expect(
      document.querySelector('[data-preview-iframe="true"]'),
    ).toHaveAttribute('src', '/p/beta-site/?_preview=1');
    expect(
      screen.queryByText('Preview URL copied to clipboard.'),
    ).not.toBeInTheDocument();

    // Unmount while a copy timer is active -> no unhandled timer errors
    await user.click(screen.getByRole('button', { name: 'Copy preview URL' }));
    unmount();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
  });

  test('Should prioritize custom short slug in standalone PublishPanel too', async () => {
    const user = userEvent.setup();
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockResolvedValue();
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);

    render(
      <PublishPanel
        customRouteName="tokyo-guide"
        publishedAt="2026-12-20T12:00:00Z"
        sessionId={SESSION_ID}
        sessionTitle="Tokyo Guide"
        status="idle"
        url={publishedUrl(SESSION_ID)}
      />,
    );

    const expected = 'https://atoms.treezh.com/p/tokyo-guide/';
    const link = screen.getByRole('link');
    expect(link).toHaveAttribute('href', expected);
    expect(link).toHaveTextContent(expected);

    await user.click(
      screen.getByRole('button', { name: 'Copy published URL' }),
    );
    expect(writeText).toHaveBeenCalledExactlyOnceWith(expected);
  });

  test('Should render Preview tab on mobile 390x844 viewport with published site and zero horizontal overflow', async () => {
    await page.viewport(390, 844);
    const user = userEvent.setup();
    const session = makeSession({
      id: SESSION_ID,
      title: 'Mobile Preview App',
      published_url: publishedUrl(SESSION_ID),
      published_at: '2026-12-20T12:00:00Z',
    });
    seedMockSession({
      session,
      messages: [
        makeMessage('a1', 'assistant', 'Updated hero', '2026-12-20T12:05:00Z'),
      ],
      routeNames: ['mobile-site'],
      share: { published: true, image_url: null, favicon_url: null },
    });

    const beforeSockets = MockWebSocket.instances.length;
    renderRoutes(createRoutes, { route: '/' });
    await user.click(screen.getByRole('button', { name: 'Open sessions' }));
    const drawer = await screen.findByRole('dialog', { name: 'Sessions' });
    await user.click(
      await within(drawer).findByRole('button', {
        name: /^Mobile Preview App/,
      }),
    );
    await waitFor(() =>
      expect(MockWebSocket.instances.length).toBe(beforeSockets + 1),
    );
    await connectSocket(latestSocket(), session);
    expect(await screen.findByText('Connected')).toBeInTheDocument();

    // Narrow viewport shows Preview in the tab bar (5 tabs) and no desktop header Preview toggle
    const tablist = screen.getByRole('tablist', { name: 'Console views' });
    expect(
      within(tablist)
        .getAllByRole('tab')
        .map((tab) => tab.textContent?.trim()),
    ).toEqual(['Chat', 'Assets', 'Data', 'Site config', 'Preview']);
    expect(tablist.scrollWidth).toBeLessThanOrEqual(tablist.clientWidth + 1);
    expectNoHorizontalOverflow();

    // Switch to Preview tab
    const previewTab = within(tablist).getByRole('tab', { name: 'Preview' });
    await user.click(previewTab);
    expect(previewTab).toHaveAttribute('aria-selected', 'true');

    const previewPanel = screen.getByRole('tabpanel', { name: 'Preview' });
    expect(previewPanel).toHaveAttribute('id', 'console-panel-preview');

    await waitFor(() =>
      expect(
        within(previewPanel).getByLabelText('Published site URL'),
      ).toHaveValue('https://atoms.treezh.com/p/mobile-site/'),
    );
    const iframe = previewPanel.querySelector<HTMLIFrameElement>(
      '[data-preview-iframe="true"]',
    );
    expect(iframe).toHaveAttribute('src', '/p/mobile-site/?_preview=1');
    expect(iframe).toHaveAttribute(
      'title',
      'Live preview of Mobile Preview App',
    );
    expect(
      previewPanel.querySelector('[data-unpublished-changes-banner="true"]'),
    ).not.toBeNull();
    expectNoHorizontalOverflow();
  });
});
