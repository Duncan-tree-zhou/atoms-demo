import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  ASSET_ID,
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeAssetDeletedFrame,
  makeMediaAsset,
  makeMessage,
  makeSession,
  makeSiteDataCollection,
  makeSiteDataRecord,
  OTHER_SESSION_ID,
  SESSION_ID,
  VIDEO_ASSET_ID,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';

const THIRD_SESSION_ID = '33333333-3333-4333-8333-333333333333';
const DELETED_ASSET_ID = '44444444-4444-4444-8444-444444444444';

function expectNoHorizontalOverflow() {
  expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
    document.documentElement.clientWidth + 1,
  );
  const main = screen.getByRole('main');
  expect(main.scrollWidth).toBeLessThanOrEqual(main.clientWidth + 1);
  const tablist = screen.getByRole('tablist', { name: 'Console views' });
  expect(tablist.scrollWidth).toBeLessThanOrEqual(tablist.clientWidth + 1);
}

function expectPopoverInsideViewport(popover: HTMLElement) {
  const rect = popover.getBoundingClientRect();
  expect(rect.width).toBeGreaterThan(0);
  expect(rect.height).toBeGreaterThan(0);
  expect(rect.left).toBeGreaterThanOrEqual(0);
  expect(rect.top).toBeGreaterThanOrEqual(0);
  expect(rect.right).toBeLessThanOrEqual(window.innerWidth + 1);
  expect(rect.bottom).toBeLessThanOrEqual(window.innerHeight + 1);
}

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: ReturnType<typeof makeSession>,
  expectedSocketCount = 1,
) {
  renderRoutes(createRoutes, { route: '/' });
  const sidebarButton = await screen.findByRole('button', {
    name: new RegExp(`^${session.title}`),
  });
  await user.click(sidebarButton);
  await waitFor(() =>
    expect(MockWebSocket.instances).toHaveLength(expectedSocketCount),
  );
  const socket = latestSocket();
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return socket;
}

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Composer Library picker, visual thumbnail chips, ChatMessage cards & tab count badges', () => {
  test('Should show clean empty state in Library popover when session has 0 ready assets and close on Escape / click-outside', async () => {
    const session = makeSession({ title: 'Empty Library App' });
    const processingOnly = makeMediaAsset({
      id: ASSET_ID,
      session_id: session.id,
      status: 'processing',
      display_name: 'Still Processing Shot',
      variants: [],
    });
    seedMockSession({
      session,
      messages: [],
      assets: { assets: [processingOnly] },
    });

    const user = userEvent.setup();
    await openSession(user, session);

    const libraryButton = screen.getByRole('button', { name: 'Library' });
    expect(libraryButton).toHaveAttribute('aria-expanded', 'false');
    await user.click(libraryButton);

    const dialog = await screen.findByRole('dialog', { name: 'Asset library' });
    expect(dialog).toBeVisible();
    expect(libraryButton).toHaveAttribute('aria-expanded', 'true');
    expect(
      within(dialog).getByText(
        'No uploaded assets yet — use Attach or the Assets tab',
      ),
    ).toBeInTheDocument();
    expect(
      within(dialog).queryByText('Still Processing Shot'),
    ).not.toBeInTheDocument();
    expectPopoverInsideViewport(dialog);

    // Escape closes popover and restores focus to Library button
    await user.keyboard('{Escape}');
    expect(
      screen.queryByRole('dialog', { name: 'Asset library' }),
    ).not.toBeInTheDocument();
    expect(document.activeElement).toBe(libraryButton);

    // Re-open and close via click outside
    await user.click(libraryButton);
    expect(
      await screen.findByRole('dialog', { name: 'Asset library' }),
    ).toBeVisible();
    await user.click(
      screen.getByRole('heading', { level: 1, name: 'Empty Library App' }),
    );
    expect(
      screen.queryByRole('dialog', { name: 'Asset library' }),
    ).not.toBeInTheDocument();
  });

  test('Should attach chips via Library & Assets Use in chat (deduped, removable), serialize identically on chips-only and chips+text send, and open AssetPreviewModal from chat bubbles', async () => {
    const session = makeSession({ title: 'Multimodal Studio' });
    const heroImage = makeMediaAsset({
      id: ASSET_ID,
      session_id: session.id,
      kind: 'image',
      display_name: 'Hero <script>alert(1)</script> Latte',
      created_at: '2026-12-30T10:02:00Z',
    });
    const promoVideo = makeMediaAsset({
      id: VIDEO_ASSET_ID,
      session_id: session.id,
      kind: 'video',
      display_name: 'Cafe Tour Clip',
      duration_ms: 65_000,
      created_at: '2026-12-30T10:01:00Z',
    });
    const historyUserMsg = makeMessage(
      'u-history',
      'user',
      [
        'Use the hydrated assets below.',
        `Use uploaded image "Hero <script>alert(1)</script> Latte" (asset_id: ${ASSET_ID})`,
        `Use uploaded image "Old Deleted Banner" (asset_id: ${DELETED_ASSET_ID})`,
      ].join('\n'),
      '2026-12-30T10:03:00Z',
      'turn-history',
    );
    seedMockSession({
      session,
      messages: [historyUserMsg],
      assets: { assets: [heroImage, promoVideo] },
    });

    const user = userEvent.setup();
    const socket = await openSession(user, session);

    // 1. Pre-existing hydrated user message renders visual cards (live + deleted fallback) with zero raw UUIDs or XSS
    const historyBubble = await screen.findByRole('article', {
      name: 'Your message',
    });
    await waitFor(() =>
      expect(
        within(historyBubble).getByRole('button', {
          name: 'Preview Hero <script>alert(1)</script> Latte',
        }),
      ).toBeVisible(),
    );
    expect(historyBubble.querySelector('script')).toBeNull();
    expect(historyBubble.textContent).not.toContain(ASSET_ID);
    expect(historyBubble.textContent).not.toContain(DELETED_ASSET_ID);
    expect(historyBubble.textContent).not.toContain('asset_id:');
    expect(historyBubble.textContent).toContain(
      'Use the hydrated assets below.',
    );
    const missingCard = historyBubble.querySelector<HTMLElement>(
      `[data-message-asset-card="${DELETED_ASSET_ID}"]`,
    );
    expect(missingCard).toHaveAttribute('data-asset-missing', 'true');
    expect(missingCard?.textContent).toContain('Old Deleted Banner');
    expect(missingCard?.textContent).toContain('Image · Removed');

    // Clicking live card in chat bubble opens AssetPreviewModal
    await user.click(
      within(historyBubble).getByRole('button', {
        name: 'Preview Hero <script>alert(1)</script> Latte',
      }),
    );
    const previewModal = await screen.findByRole('dialog', {
      name: 'Hero <script>alert(1)</script> Latte',
    });
    expect(previewModal).toBeVisible();
    // Clicking "Use in chat" inside modal attaches chip without dumping UUID into textarea
    await user.click(
      within(previewModal).getByRole('button', { name: 'Use in chat' }),
    );
    expect(
      screen.queryByRole('dialog', {
        name: 'Hero <script>alert(1)</script> Latte',
      }),
    ).not.toBeInTheDocument();

    const composer = screen.getByRole('textbox', { name: 'Message' });
    expect(composer).toHaveValue('');
    const attachedList = screen.getByRole('list', { name: 'Attached assets' });
    expect(
      attachedList.querySelector(`[data-composer-asset-chip="${ASSET_ID}"]`),
    ).not.toBeNull();

    // 2. Open Library popover: Hero is already selected with checkmark; toggle Video in; click Hero to toggle off & back on
    await user.click(screen.getByRole('button', { name: 'Library' }));
    const libraryDialog = await screen.findByRole('dialog', {
      name: 'Asset library',
    });
    expectPopoverInsideViewport(libraryDialog);
    expect(libraryDialog.querySelector('script')).toBeNull();

    const heroTile = libraryDialog.querySelector<HTMLButtonElement>(
      `[data-library-asset-id="${ASSET_ID}"]`,
    );
    const videoTile = libraryDialog.querySelector<HTMLButtonElement>(
      `[data-library-asset-id="${VIDEO_ASSET_ID}"]`,
    );
    expect(heroTile).toHaveAttribute('aria-pressed', 'true');
    expect(
      heroTile?.querySelector('[data-library-selected-check="true"]'),
    ).not.toBeNull();
    expect(videoTile).toHaveAttribute('aria-pressed', 'false');

    // Toggle video ON
    if (videoTile) await user.click(videoTile);
    expect(videoTile).toHaveAttribute('aria-pressed', 'true');
    expect(within(libraryDialog).getByText('2 selected')).toBeInTheDocument();

    // Toggle hero OFF from Library
    if (heroTile) await user.click(heroTile);
    expect(heroTile).toHaveAttribute('aria-pressed', 'false');
    expect(
      document.querySelector(`[data-composer-asset-chip="${ASSET_ID}"]`),
    ).toBeNull();
    await user.keyboard('{Escape}');

    // 3. Send chips-only message (empty textarea!) -> Send button is enabled & sends exact backend-compatible reference
    const sendButton = screen.getByRole('button', { name: 'Send' });
    expect(sendButton).toBeEnabled();
    await user.click(sendButton);

    await waitFor(() => expect(socket.sent).toHaveLength(1));
    expect(JSON.parse(socket.sent[0] ?? '')).toEqual({
      type: 'user_message',
      text: `Use uploaded video "Cafe Tour Clip" (asset_id: ${VIDEO_ASSET_ID})`,
    });
    // Chips cleared after successful send
    expect(
      screen.queryByRole('list', { name: 'Attached assets' }),
    ).not.toBeInTheDocument();

    // Server echoes the sent user_message and finishes the turn so we can send again
    await emitFrame(socket, {
      type: 'user_message',
      turn_id: 'turn-chips-only',
      message: makeMessage(
        'u-chips-only',
        'user',
        `Use uploaded video "Cafe Tour Clip" (asset_id: ${VIDEO_ASSET_ID})`,
        '2026-12-30T10:04:00Z',
        'turn-chips-only',
      ),
    });
    await emitFrame(socket, {
      type: 'turn_finished',
      turn_id: 'turn-chips-only',
      finish_reason: 'completed',
    });
    await emitFrame(socket, {
      type: 'status',
      session_id: session.id,
      status: 'idle',
    });

    // Newly sent message renders clickable Video card with zero raw UUID
    const allUserBubbles = screen.getAllByRole('article', {
      name: 'Your message',
    });
    const chipsOnlyBubble = allUserBubbles[allUserBubbles.length - 1];
    expect(chipsOnlyBubble).toBeDefined();
    expect(chipsOnlyBubble?.textContent).not.toContain(VIDEO_ASSET_ID);
    const videoCardBtn = within(chipsOnlyBubble as HTMLElement).getByRole(
      'button',
      { name: 'Preview Cafe Tour Clip' },
    );
    await user.click(videoCardBtn);
    const videoPreviewModal = await screen.findByRole('dialog', {
      name: 'Cafe Tour Clip',
    });
    expect(videoPreviewModal.querySelector('video')).not.toBeNull();
    await user.keyboard('{Escape}');

    // 4. Assets tab "Use in chat" deduplicates and supports chip removal via × before sending chips + text
    await user.click(screen.getByRole('tab', { name: 'Assets' }));
    const assetsRegion = await screen.findByRole('region', {
      name: 'Session assets',
    });
    const heroCard = within(assetsRegion).getByRole('article', {
      name: 'Media asset Hero <script>alert(1)</script> Latte',
    });
    await user.click(
      within(heroCard).getByRole('button', { name: 'Use in chat' }),
    );
    // Click Use in chat on the same asset again -> deduplicated (still 1 chip)
    await user.click(screen.getByRole('tab', { name: 'Assets' }));
    const heroCardAgain = within(
      await screen.findByRole('region', { name: 'Session assets' }),
    ).getByRole('article', {
      name: 'Media asset Hero <script>alert(1)</script> Latte',
    });
    await user.click(
      within(heroCardAgain).getByRole('button', { name: 'Use in chat' }),
    );
    expect(document.querySelectorAll('[data-composer-asset-chip]').length).toBe(
      1,
    );

    // Also attach video via Library, then remove hero via chip × button
    await user.click(screen.getByRole('button', { name: 'Library' }));
    const lib2 = await screen.findByRole('dialog', { name: 'Asset library' });
    const vTile2 = lib2.querySelector<HTMLButtonElement>(
      `[data-library-asset-id="${VIDEO_ASSET_ID}"]`,
    );
    if (vTile2) await user.click(vTile2);
    await user.keyboard('{Escape}');
    expect(document.querySelectorAll('[data-composer-asset-chip]').length).toBe(
      2,
    );

    await user.click(
      screen.getByRole('button', {
        name: 'Remove Hero <script>alert(1)</script> Latte',
      }),
    );
    expect(document.querySelectorAll('[data-composer-asset-chip]').length).toBe(
      1,
    );

    // Type user prompt text + send -> serializes prompt + attached chip identically
    await user.type(
      screen.getByRole('textbox', { name: 'Message' }),
      'Feature this clip above the fold.',
    );
    await user.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(socket.sent).toHaveLength(2));
    expect(JSON.parse(socket.sent[1] ?? '')).toEqual({
      type: 'user_message',
      text: `Feature this clip above the fold.\nUse uploaded video "Cafe Tour Clip" (asset_id: ${VIDEO_ASSET_ID})`,
    });
  });

  test('Should show Assets & Data tab count badges and isolate chips, open Library popover, and counts across session switches', async () => {
    const sessionA = makeSession({
      id: SESSION_ID,
      title: 'Session Alpha',
      updated_at: '2026-12-30T10:10:00Z',
    });
    const sessionB = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Session Empty',
      updated_at: '2026-12-30T10:09:00Z',
    });
    const sessionC = makeSession({
      id: THIRD_SESSION_ID,
      title: 'Session Gamma',
      updated_at: '2026-12-30T10:08:00Z',
    });

    seedMockSession({
      session: sessionA,
      assets: {
        assets: [
          makeMediaAsset({
            id: ASSET_ID,
            session_id: sessionA.id,
            display_name: 'Alpha Photo 1',
          }),
          makeMediaAsset({
            id: VIDEO_ASSET_ID,
            session_id: sessionA.id,
            kind: 'video',
            display_name: 'Alpha Video 2',
          }),
        ],
      },
      data: {
        collections: [
          makeSiteDataCollection({
            name: 'leads',
            record_count: 3,
            size_bytes: 300,
          }),
        ],
        records: [
          makeSiteDataRecord({ id: 'a-1', collection: 'leads', line: 1 }),
          makeSiteDataRecord({ id: 'a-2', collection: 'leads', line: 2 }),
          makeSiteDataRecord({ id: 'a-3', collection: 'leads', line: 3 }),
        ],
      },
    });
    seedMockSession({ session: sessionB });
    seedMockSession({
      session: sessionC,
      assets: {
        assets: [
          makeMediaAsset({
            id: 'gamma-asset-1',
            session_id: sessionC.id,
            display_name: 'Gamma Banner',
          }),
        ],
      },
      data: {
        collections: [
          makeSiteDataCollection({
            name: 'orders',
            record_count: 4,
            size_bytes: 400,
          }),
        ],
        records: [
          makeSiteDataRecord({ id: 'c-1', collection: 'orders', line: 1 }),
          makeSiteDataRecord({ id: 'c-2', collection: 'orders', line: 2 }),
          makeSiteDataRecord({ id: 'c-3', collection: 'orders', line: 3 }),
          makeSiteDataRecord({ id: 'c-4', collection: 'orders', line: 4 }),
        ],
      },
    });

    const user = userEvent.setup();
    const socketA = await openSession(user, sessionA);

    const assetsTab = screen.getByRole('tab', { name: 'Assets' });
    const dataTab = screen.getByRole('tab', { name: 'Data' });

    await waitFor(() => {
      expect(
        assetsTab.querySelector('[data-tab-count="assets"]')?.textContent,
      ).toBe('2');
      expect(
        dataTab.querySelector('[data-tab-count="data"]')?.textContent,
      ).toBe('3');
    });

    // Attach Alpha Photo 1 via Library and keep Library popover OPEN before switching session
    await user.click(screen.getByRole('button', { name: 'Library' }));
    const libA = await screen.findByRole('dialog', { name: 'Asset library' });
    const alphaTile = libA.querySelector<HTMLButtonElement>(
      `[data-library-asset-id="${ASSET_ID}"]`,
    );
    if (alphaTile) await user.click(alphaTile);
    expect(
      document.querySelector(`[data-composer-asset-chip="${ASSET_ID}"]`),
    ).not.toBeNull();

    // Deleting an attached asset via WS updates both the Assets badge (2 -> 1) and prunes its chip
    await emitFrame(socketA, makeAssetDeletedFrame(ASSET_ID, sessionA.id));
    await waitFor(() => {
      expect(
        assetsTab.querySelector('[data-tab-count="assets"]')?.textContent,
      ).toBe('1');
      expect(
        document.querySelector(`[data-composer-asset-chip="${ASSET_ID}"]`),
      ).toBeNull();
    });

    // Re-attach remaining video and leave Library open, then switch to empty Session B
    const alphaVideoTile = libA.querySelector<HTMLButtonElement>(
      `[data-library-asset-id="${VIDEO_ASSET_ID}"]`,
    );
    if (alphaVideoTile) await user.click(alphaVideoTile);
    expect(
      document.querySelector(`[data-composer-asset-chip="${VIDEO_ASSET_ID}"]`),
    ).not.toBeNull();

    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    await user.click(
      within(sidebar).getByRole('button', { name: /^Session Empty/ }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    await connectSocket(latestSocket(), sessionB);

    // Library popover closed, chips cleared, and both Assets & Data badges gone (0 bleed!)
    expect(
      screen.queryByRole('dialog', { name: 'Asset library' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('list', { name: 'Attached assets' }),
    ).not.toBeInTheDocument();
    await waitFor(() => {
      expect(
        screen
          .getByRole('tab', { name: 'Assets' })
          .querySelector('[data-tab-count="assets"]'),
      ).toBeNull();
      expect(
        screen
          .getByRole('tab', { name: 'Data' })
          .querySelector('[data-tab-count="data"]'),
      ).toBeNull();
    });

    // Switch to Session C (1 asset, 4 records)
    await user.click(
      within(sidebar).getByRole('button', { name: /^Session Gamma/ }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(3));
    await connectSocket(latestSocket(), sessionC);

    await waitFor(() => {
      expect(
        screen
          .getByRole('tab', { name: 'Assets' })
          .querySelector('[data-tab-count="assets"]')?.textContent,
      ).toBe('1');
      expect(
        screen
          .getByRole('tab', { name: 'Data' })
          .querySelector('[data-tab-count="data"]')?.textContent,
      ).toBe('4');
    });
  });

  test('Should render cleanly with zero horizontal overflow and zero popover clipping at 1280x900, 1440x900, and 390x844 mobile', async () => {
    const session = makeSession({ title: 'Responsive Chips App' });
    const imgAsset = makeMediaAsset({
      id: ASSET_ID,
      session_id: session.id,
      display_name:
        'Ultra Long Responsive Hero Photograph Display Name For Mobile Overflow Check',
    });
    const vidAsset = makeMediaAsset({
      id: VIDEO_ASSET_ID,
      session_id: session.id,
      kind: 'video',
      display_name: 'Walkthrough Demo Reel',
      duration_ms: 88_000,
    });
    seedMockSession({
      session,
      messages: [
        makeMessage(
          'u-resp',
          'user',
          [
            'Make the hero responsive.',
            `Use uploaded image "Ultra Long Responsive Hero Photograph Display Name For Mobile Overflow Check" (asset_id: ${ASSET_ID})`,
            `Use uploaded video "Walkthrough Demo Reel" (asset_id: ${VIDEO_ASSET_ID})`,
          ].join('\n'),
        ),
      ],
      assets: { assets: [imgAsset, vidAsset] },
      data: {
        collections: [
          makeSiteDataCollection({
            name: 'contacts',
            record_count: 12,
            size_bytes: 1200,
          }),
        ],
        records: Array.from({ length: 12 }, (_, index) =>
          makeSiteDataRecord({
            id: `rec-${index + 1}`,
            collection: 'contacts',
            line: index + 1,
          }),
        ),
      },
    });

    const user = userEvent.setup();
    await page.viewport(1280, 900);
    await openSession(user, session);

    await waitFor(() => {
      expect(
        screen
          .getByRole('tab', { name: 'Assets' })
          .querySelector('[data-tab-count="assets"]')?.textContent,
      ).toBe('2');
      expect(
        screen
          .getByRole('tab', { name: 'Data' })
          .querySelector('[data-tab-count="data"]')?.textContent,
      ).toBe('12');
    });

    // Open Library, select both assets, verify zero clipping at 1280x900
    await user.click(screen.getByRole('button', { name: 'Library' }));
    const popoverDesktop = await screen.findByRole('dialog', {
      name: 'Asset library',
    });
    for (const id of [ASSET_ID, VIDEO_ASSET_ID]) {
      const tile = popoverDesktop.querySelector<HTMLButtonElement>(
        `[data-library-asset-id="${id}"]`,
      );
      if (tile) await user.click(tile);
    }
    expectPopoverInsideViewport(popoverDesktop);
    expectNoHorizontalOverflow();

    // Verify at 1440x900
    await act(async () => {
      await page.viewport(1440, 900);
    });
    expectPopoverInsideViewport(
      screen.getByRole('dialog', { name: 'Asset library' }),
    );
    expectNoHorizontalOverflow();

    // Verify at 390x844 mobile (with 5 tabs including Preview, both badges, chips, chat cards, and open Library popover)
    await act(async () => {
      await page.viewport(390, 844);
    });
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: 'Preview' })).toBeVisible(),
    );
    expectPopoverInsideViewport(
      screen.getByRole('dialog', { name: 'Asset library' }),
    );
    expectNoHorizontalOverflow();
  });
});
