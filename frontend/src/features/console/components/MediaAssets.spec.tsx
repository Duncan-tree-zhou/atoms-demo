import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  ASSET_ID,
  assetContentUrl,
  assetsUrl,
  assetUploadCompleteUrl,
  assetUploadPartUrl,
  assetUploadsUrl,
  assetUploadUrl,
  assetUrl,
  closeSocketFromServer,
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeAssetDeletedFrame,
  makeAssetUpdatedFrame,
  makeHistory,
  makeMediaAsset,
  makeSession,
  OTHER_SESSION_ID,
  SAMPLE_SHA256,
  SESSION_ID,
  VIDEO_ASSET_ID,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';

vi.mock('@/features/console/timing', () => ({
  timing: {
    pollIntervalMs: 30,
    reconnectBaseMs: 15,
    reconnectMaxMs: 30,
    copiedFeedbackMs: 30,
  },
  reconnectDelay: (attempt: number) =>
    Math.min(15 * 2 ** Math.max(0, attempt), 30),
}));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeFile(
  name: string,
  sizeBytes: number,
  type: string,
  content?: Uint8Array,
): File {
  const bytes = content ?? new Uint8Array(Math.min(sizeBytes, 32)).fill(0x89);
  const file = new File([bytes.slice().buffer], name, { type });
  if (sizeBytes !== bytes.byteLength) {
    Object.defineProperty(file, 'size', { value: sizeBytes });
  }
  return file;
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

describe('Session Media Assets tab, chunked upload, Composer attach & WS sync', () => {
  test('Should show quota meter, format hints, multi-part upload progress and cancel via DELETE /uploads/{upload_id}', async () => {
    const session = makeSession({ title: 'Bakery assets app' });
    seedMockSession({
      session,
      messages: makeHistory(),
      assets: { partSizeBytes: 8 },
    });

    const part2Gate = deferred<void>();
    let abortCalled = false;
    let initCalls = 0;

    worker.use(
      http.post(assetUploadsUrl(session.id), () => {
        initCalls += 1;
        return HttpResponse.json(
          {
            upload_id: 'up-cancel-test',
            asset_id: 'asset-uploading-1',
            part_size_bytes: 8,
            max_parts: 3,
            expires_at: '2026-12-30T11:00:00Z',
          },
          { status: 201 },
        );
      }),
      http.put(assetUploadPartUrl('up-cancel-test', 1, session.id), () =>
        HttpResponse.json({
          part_no: 1,
          size_bytes: 8,
          sha256: SAMPLE_SHA256,
        }),
      ),
      http.put(
        assetUploadPartUrl('up-cancel-test', 2, session.id),
        async ({ request }) => {
          await new Promise<void>((resolve) => {
            request.signal.addEventListener('abort', () => resolve(), {
              once: true,
            });
            void part2Gate.promise.then(resolve);
          });
          return HttpResponse.json({
            part_no: 2,
            size_bytes: 8,
            sha256: SAMPLE_SHA256,
          });
        },
      ),
      http.delete(assetUploadUrl('up-cancel-test', session.id), () => {
        abortCalled = true;
        return new HttpResponse(null, { status: 204 });
      }),
    );

    const user = userEvent.setup();
    await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Assets' }));

    const assetsRegion = await screen.findByRole('region', {
      name: 'Session assets',
    });
    expect(within(assetsRegion).getByText('0 B / 300 MiB')).toBeInTheDocument();
    expect(within(assetsRegion).getByText('0 / 100')).toBeInTheDocument();
    expect(
      within(assetsRegion).getAllByText(/JPEG \/ PNG \/ WebP \/ GIF ≤ 15 MiB/)
        .length,
    ).toBeGreaterThan(0);

    const fileInput = within(assetsRegion).getByLabelText(
      'Upload media files',
    ) as HTMLInputElement;
    const file = makeFile(
      'cake-hero.jpg',
      20,
      'image/jpeg',
      new Uint8Array(20),
    );
    fireEvent.change(fileInput, { target: { files: [file] } });
    const cropDialog = await screen.findByRole('dialog', {
      name: 'Crop & optimize image',
    });
    await user.click(
      within(cropDialog).getByRole('button', { name: 'Confirm & Upload' }),
    );

    expect(
      await within(assetsRegion).findByText('cake-hero.jpg'),
    ).toBeInTheDocument();
    const progressBar = await within(assetsRegion).findByRole('progressbar', {
      name: 'Upload progress for cake-hero.jpg',
    });
    await waitFor(() =>
      expect(progressBar).toHaveAttribute('aria-valuenow', '40'),
    );
    expect(initCalls).toBe(1);

    await user.click(
      within(assetsRegion).getByRole('button', {
        name: 'Cancel upload cake-hero.jpg',
      }),
    );
    await waitFor(() => expect(abortCalled).toBe(true));
    expect(
      within(assetsRegion).queryByText('cake-hero.jpg'),
    ).not.toBeInTheDocument();
    part2Gate.resolve();
  });

  test('Should immediately reject SVG and oversized files client-side without hitting network, and surface server errors', async () => {
    const session = makeSession({ title: 'Validation app' });
    seedMockSession({
      session,
      assets: { initFailure: 'insufficient_storage' },
    });

    let uploadRequests = 0;
    worker.use(
      http.post(assetUploadsUrl(session.id), () => {
        uploadRequests += 1;
        return HttpResponse.json(
          {
            error: {
              code: 'insufficient_storage',
              message:
                'Server media storage is temporarily full. Please try again later.',
            },
          },
          { status: 507 },
        );
      }),
    );

    const user = userEvent.setup();
    await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Assets' }));
    const assetsRegion = await screen.findByRole('region', {
      name: 'Session assets',
    });
    const fileInput = within(assetsRegion).getByLabelText(
      'Upload media files',
    ) as HTMLInputElement;

    const svgFile = makeFile('logo.svg', 120, 'image/svg+xml');
    fireEvent.change(fileInput, { target: { files: [svgFile] } });
    expect(
      await within(assetsRegion).findByText(/SVG files are not supported/i),
    ).toBeInTheDocument();
    expect(uploadRequests).toBe(0);

    const hugeImage = makeFile('huge.png', 41 * 1024 * 1024, 'image/png');
    fireEvent.change(fileInput, { target: { files: [hugeImage] } });
    expect(
      await within(assetsRegion).findByText(
        /exceeds the 40 MiB pre-upload limit/i,
      ),
    ).toBeInTheDocument();
    expect(uploadRequests).toBe(0);

    const hugeVideo = makeFile('huge.mp4', 101 * 1024 * 1024, 'video/mp4');
    fireEvent.change(fileInput, { target: { files: [hugeVideo] } });
    expect(
      await within(assetsRegion).findByText(/exceeds the 100 MiB limit/i),
    ).toBeInTheDocument();
    expect(uploadRequests).toBe(0);

    const validImage = makeFile(
      'ok.png',
      128,
      'image/png',
      new Uint8Array(128),
    );
    fireEvent.change(fileInput, { target: { files: [validImage] } });
    const cropDialog = await screen.findByRole('dialog', {
      name: 'Crop & optimize image',
    });
    await user.click(
      within(cropDialog).getByRole('button', { name: 'Confirm & Upload' }),
    );
    expect(
      await within(assetsRegion).findByText(
        /Server media storage is temporarily full/i,
      ),
    ).toBeInTheDocument();
    expect(uploadRequests).toBe(1);
  });

  test('Should filter Images/Videos, edit metadata with IME safety & Escape, preview image & video poster, and insert into chat', async () => {
    const session = makeSession({ title: 'Cafe media app' });
    const imageAsset = makeMediaAsset({
      id: ASSET_ID,
      session_id: session.id,
      kind: 'image',
      display_name: 'Hero Coffee Pour',
      created_at: '2026-12-30T10:02:00Z',
    });
    const videoAsset = makeMediaAsset({
      id: VIDEO_ASSET_ID,
      session_id: session.id,
      kind: 'video',
      display_name: 'Storefront Promo',
      duration_ms: 95_000,
      created_at: '2026-12-30T10:01:00Z',
    });
    seedMockSession({
      session,
      messages: makeHistory(),
      assets: { assets: [imageAsset, videoAsset] },
    });

    const user = userEvent.setup();
    await openSession(user, session);

    // Pre-type a draft to verify "Use in chat" works cleanly for rebuild prompts too.
    const messageBox = screen.getByRole('textbox', { name: 'Message' });
    await user.type(messageBox, 'Update the hero section.');

    await user.click(screen.getByRole('tab', { name: 'Assets' }));
    const assetsRegion = await screen.findByRole('region', {
      name: 'Session assets',
    });

    expect(
      await within(assetsRegion).findByText('Hero Coffee Pour'),
    ).toBeInTheDocument();
    expect(
      within(assetsRegion).getByText('Storefront Promo'),
    ).toBeInTheDocument();
    expect(within(assetsRegion).getByText('2 / 100')).toBeInTheDocument();
    expect(within(assetsRegion).getAllByText('01:35').length).toBeGreaterThan(
      0,
    );
    expect(within(assetsRegion).getByText(/2400×1600/)).toBeInTheDocument();

    // Filter pills
    await user.click(
      within(assetsRegion).getByRole('button', { name: 'Videos (1)' }),
    );
    expect(
      within(assetsRegion).queryByText('Hero Coffee Pour'),
    ).not.toBeInTheDocument();
    expect(
      within(assetsRegion).getByText('Storefront Promo'),
    ).toBeInTheDocument();

    await user.click(
      within(assetsRegion).getByRole('button', { name: 'Images (1)' }),
    );
    expect(
      within(assetsRegion).getByText('Hero Coffee Pour'),
    ).toBeInTheDocument();
    expect(
      within(assetsRegion).queryByText('Storefront Promo'),
    ).not.toBeInTheDocument();

    await user.click(
      within(assetsRegion).getByRole('button', { name: 'All (2)' }),
    );

    // Video preview modal with poster, controls, preload="metadata", playsInline
    await user.click(
      within(assetsRegion).getByRole('button', {
        name: 'Preview Storefront Promo',
      }),
    );
    const videoDialog = await screen.findByRole('dialog', {
      name: 'Storefront Promo',
    });
    const videoEl = videoDialog.querySelector('video');
    expect(videoEl).not.toBeNull();
    expect(videoEl).toHaveAttribute('controls');
    expect(videoEl).toHaveAttribute('preload', 'metadata');
    expect(videoEl).toHaveAttribute('playsinline');
    expect(videoEl?.getAttribute('poster')).toContain(
      `/assets/${VIDEO_ASSET_ID}/content?variant=poster`,
    );
    expect(videoEl?.getAttribute('src')).toContain(
      `/assets/${VIDEO_ASSET_ID}/content?variant=source`,
    );

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    // Inline metadata edit with IME guard + Escape cancel + Enter save
    await user.click(
      within(assetsRegion).getByRole('button', {
        name: 'Edit Hero Coffee Pour',
      }),
    );
    const nameInput = within(assetsRegion).getByLabelText('Display name');
    expect(nameInput).toHaveValue('Hero Coffee Pour');

    // IME composing Enter & Escape (including WebKit keyCode 229 / Process) must be ignored
    fireEvent.keyDown(nameInput, { key: 'Enter', isComposing: true });
    fireEvent.keyDown(nameInput, { key: 'Escape', isComposing: true });
    fireEvent.keyDown(nameInput, { key: 'Process', keyCode: 229 });
    expect(
      within(assetsRegion).getByLabelText('Display name'),
    ).toBeInTheDocument();
    // Save button stays disabled when metadata is unchanged
    expect(
      within(assetsRegion).getByRole('button', { name: 'Save' }),
    ).toBeDisabled();

    // Non-composing Escape cancels edit
    await user.keyboard('{Escape}');
    expect(
      within(assetsRegion).queryByLabelText('Display name'),
    ).not.toBeInTheDocument();

    // Re-open edit and save via Enter
    await user.click(
      within(assetsRegion).getByRole('button', {
        name: 'Edit Hero Coffee Pour',
      }),
    );
    const editName = within(assetsRegion).getByLabelText('Display name');
    const editAlt = within(assetsRegion).getByLabelText('Alt text');
    const editTags = within(assetsRegion).getByLabelText('Tags');
    await user.clear(editName);
    await user.type(editName, '  Latte Art Banner  ');
    await user.clear(editAlt);
    await user.type(editAlt, 'Close-up latte pour');
    await user.clear(editTags);
    await user.type(editTags, 'Hero, hero, banner{Enter}');

    expect(
      await within(assetsRegion).findByText('Latte Art Banner'),
    ).toBeInTheDocument();
    expect(
      within(assetsRegion).getByText('Close-up latte pour'),
    ).toBeInTheDocument();

    // Use in chat switches to Chat tab, attaches visual chip (no raw UUID in textarea), and focuses composer
    const imageCard = within(assetsRegion).getByRole('article', {
      name: 'Media asset Latte Art Banner',
    });
    await user.click(
      within(imageCard).getByRole('button', { name: 'Use in chat' }),
    );
    expect(screen.getByRole('tab', { name: 'Chat' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    const focusedComposer = screen.getByRole('textbox', { name: 'Message' });
    await waitFor(() => expect(document.activeElement).toBe(focusedComposer));
    expect(focusedComposer).toHaveValue('Update the hero section.');
    const attachedList = screen.getByRole('list', { name: 'Attached assets' });
    const chip = attachedList.querySelector<HTMLElement>(
      `[data-composer-asset-chip="${ASSET_ID}"]`,
    );
    expect(chip).not.toBeNull();
    expect(chip?.textContent).toContain('Latte Art Banner');
    expect(chip?.textContent).not.toContain(ASSET_ID);
  });

  test('Should support Composer quick attach, drag-drop, paste and async processing -> WS ready auto-insert', async () => {
    const session = makeSession({ title: 'Composer attach app' });
    seedMockSession({
      session,
      messages: [],
      assets: { completeMode: 'processing' },
    });

    const user = userEvent.setup();
    const socket = await openSession(user, session);

    const composerAttachInput = screen.getByLabelText(
      'Attach media files',
    ) as HTMLInputElement;
    const pngFile = makeFile('hero.png', 16, 'image/png', new Uint8Array(16));
    fireEvent.change(composerAttachInput, { target: { files: [pngFile] } });
    const cropDialog = await screen.findByRole('dialog', {
      name: 'Crop & optimize image',
    });
    await user.click(
      within(cropDialog).getByRole('button', { name: 'Confirm & Upload' }),
    );

    expect(await screen.findByText('Processing…')).toBeInTheDocument();

    // Simulate WS asset_updated transitioning from processing -> ready
    const readyAsset = makeMediaAsset({
      id: 'asset-0000-4000-8000-000000000002',
      session_id: session.id,
      display_name: 'hero',
      original_filename: 'hero.png',
      mime_type: 'image/png',
      status: 'ready',
    });
    await emitFrame(socket, makeAssetUpdatedFrame(readyAsset));

    const composer = screen.getByRole('textbox', { name: 'Message' });
    await waitFor(() => {
      const chip = document.querySelector<HTMLElement>(
        `[data-composer-asset-chip="${readyAsset.id}"]`,
      );
      expect(chip).not.toBeNull();
      expect(chip?.textContent).toContain('hero');
    });
    expect(composer).toHaveValue('');

    // Paste SVG rejected cleanly inline in Composer (real DataTransfer in Chromium)
    const svgFile = makeFile('bad.svg', 24, 'image/svg+xml');
    const pasteTransfer = new DataTransfer();
    pasteTransfer.items.add(svgFile);
    const pasteEvent = new Event('paste', { bubbles: true, cancelable: true });
    Object.defineProperty(pasteEvent, 'clipboardData', {
      value: pasteTransfer,
    });
    fireEvent(composer, pasteEvent);
    expect(
      await screen.findByText(/bad\.svg: SVG files are not supported/i),
    ).toBeInTheDocument();

    // Switch mock session to sync ready for drop upload
    worker.use(
      http.post(assetUploadsUrl(session.id), () =>
        HttpResponse.json(
          {
            upload_id: 'up-drop',
            asset_id: 'asset-drop-1',
            part_size_bytes: 4_194_304,
            max_parts: 1,
            expires_at: '2026-12-30T11:00:00Z',
          },
          { status: 201 },
        ),
      ),
      http.put(assetUploadPartUrl('up-drop', 1, session.id), () =>
        HttpResponse.json({
          part_no: 1,
          size_bytes: 16,
          sha256: SAMPLE_SHA256,
        }),
      ),
      http.post(assetUploadCompleteUrl('up-drop', session.id), () =>
        HttpResponse.json(
          makeMediaAsset({
            id: 'asset-drop-1',
            session_id: session.id,
            kind: 'video',
            display_name: 'Clip Drop',
            original_filename: 'clip-drop.mp4',
            mime_type: 'video/mp4',
            status: 'ready',
          }),
          { status: 201 },
        ),
      ),
    );
    const dropzone = document.querySelector<HTMLElement>(
      '[data-composer-dropzone="true"]',
    );
    expect(dropzone).not.toBeNull();
    const mp4File = makeFile(
      'clip-drop.mp4',
      16,
      'video/mp4',
      new Uint8Array(16),
    );
    if (dropzone) {
      const dropTransfer = new DataTransfer();
      dropTransfer.items.add(mp4File);
      const dropEvent = new Event('drop', { bubbles: true, cancelable: true });
      Object.defineProperty(dropEvent, 'dataTransfer', { value: dropTransfer });
      fireEvent(dropzone, dropEvent);
    }
    await waitFor(() => {
      const heroChip = document.querySelector<HTMLElement>(
        `[data-composer-asset-chip="${readyAsset.id}"]`,
      );
      const dropChip = document.querySelector<HTMLElement>(
        '[data-composer-asset-chip="asset-drop-1"]',
      );
      expect(heroChip).not.toBeNull();
      expect(dropChip).not.toBeNull();
      expect(dropChip?.textContent).toContain('Clip Drop');
    });
    expect(composer).toHaveValue('');
  });

  test('Should confirm Delete, show published-site notice when still_used_by_published is true, sync WS frames & reconnect hydrate', async () => {
    const session = makeSession({ title: 'Live sync app' });
    const publishedAsset = makeMediaAsset({
      id: ASSET_ID,
      session_id: session.id,
      display_name: 'Published Banner',
    });
    seedMockSession({
      session,
      messages: [],
      assets: {
        assets: [publishedAsset],
        publishedAssetIds: [ASSET_ID],
      },
    });

    const user = userEvent.setup();
    const socket = await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Assets' }));
    const assetsRegion = await screen.findByRole('region', {
      name: 'Session assets',
    });
    expect(
      await within(assetsRegion).findByText('Published Banner'),
    ).toBeInTheDocument();

    // Delete with confirmation -> still_used_by_published notice
    await user.click(
      within(assetsRegion).getByRole('button', {
        name: 'Delete Published Banner',
      }),
    );
    await user.click(
      within(assetsRegion).getByRole('button', { name: 'Confirm delete' }),
    );
    expect(
      await within(assetsRegion).findByText(
        /currently published site will keep working until your next Publish/i,
      ),
    ).toBeInTheDocument();
    expect(
      within(assetsRegion).queryByText('Published Banner'),
    ).not.toBeInTheDocument();

    // WS live asset_updated: processing -> failed with error detail + Dismiss
    const processingAsset = makeMediaAsset({
      id: 'asset-live-1',
      session_id: session.id,
      status: 'processing',
      display_name: 'Live Clip',
      variants: [],
    });
    await emitFrame(socket, makeAssetUpdatedFrame(processingAsset));
    expect(
      await within(assetsRegion).findByText('Live Clip'),
    ).toBeInTheDocument();
    expect(within(assetsRegion).getByText('Processing')).toBeInTheDocument();

    const failedAsset = makeMediaAsset({
      id: 'asset-live-1',
      session_id: session.id,
      status: 'failed',
      display_name: 'Live Clip',
      size_bytes: 0,
      error_code: 'media_validation_failed',
      error_message: 'Video exceeds 5 minute limit.',
      variants: [],
    });
    await emitFrame(socket, makeAssetUpdatedFrame(failedAsset));
    expect(
      await within(assetsRegion).findByText('Video exceeds 5 minute limit.'),
    ).toBeInTheDocument();

    // WS asset_deleted removes the card immediately
    await emitFrame(socket, makeAssetDeletedFrame('asset-live-1', session.id));
    expect(
      within(assetsRegion).queryByText('Live Clip'),
    ).not.toBeInTheDocument();

    // WS reconnect re-hydrates via GET /api/sessions/{id}/assets
    let assetFetches = 0;
    const recovered = makeMediaAsset({
      id: 'asset-reconnected',
      session_id: session.id,
      display_name: 'Recovered After Reconnect',
    });
    worker.use(
      http.get(assetsUrl(session.id), () => {
        assetFetches += 1;
        return HttpResponse.json({
          assets: [recovered],
          quota: {
            used_bytes: recovered.size_bytes,
            limit_bytes: 314_572_800,
            asset_count: 1,
            max_assets: 100,
          },
        });
      }),
    );

    await closeSocketFromServer(socket);
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2), {
      timeout: 1500,
    });
    const reconnectedSocket = latestSocket();
    await connectSocket(reconnectedSocket, session);
    await waitFor(() => expect(assetFetches).toBeGreaterThanOrEqual(1));
    expect(
      await within(assetsRegion).findByText('Recovered After Reconnect'),
    ).toBeInTheDocument();
  });

  test('Should disable upload, edit, delete and composer attach controls in every deletion status', async () => {
    for (const status of [
      'deleting',
      'delete_ready',
      'delete_failed',
    ] as const) {
      const session = makeSession({
        id: status === 'deleting' ? SESSION_ID : OTHER_SESSION_ID,
        title: `Deleting ${status}`,
        status,
      });
      const asset = makeMediaAsset({
        id: ASSET_ID,
        session_id: session.id,
        display_name: 'Locked Asset',
      });
      seedMockSession({ session, assets: { assets: [asset] } });

      const user = userEvent.setup();
      const beforeSockets = MockWebSocket.instances.length;
      const view = renderRoutes(createRoutes, { route: '/' });
      await user.click(
        await screen.findByRole('button', {
          name: new RegExp(`^Deleting ${status}`),
        }),
      );
      await waitFor(() =>
        expect(MockWebSocket.instances).toHaveLength(beforeSockets + 1),
      );
      await connectSocket(latestSocket(), session);
      expect(await screen.findByText('Connected')).toBeInTheDocument();

      expect(
        screen.getByRole('button', { name: 'Attach media' }),
      ).toBeDisabled();
      expect(screen.getByRole('button', { name: 'Library' })).toBeDisabled();

      await user.click(screen.getByRole('tab', { name: 'Assets' }));
      const assetsRegion = await screen.findByRole('region', {
        name: 'Session assets',
      });
      expect(
        await within(assetsRegion).findByText(/This session is in deletion/i),
      ).toBeInTheDocument();
      expect(
        within(assetsRegion).getByRole('button', { name: 'Choose files' }),
      ).toBeDisabled();
      expect(
        within(assetsRegion).getByRole('button', { name: 'Edit Locked Asset' }),
      ).toBeDisabled();
      expect(
        within(assetsRegion).getByRole('button', {
          name: 'Delete Locked Asset',
        }),
      ).toBeDisabled();
      expect(
        within(assetsRegion).getByRole('button', { name: 'Use in chat' }),
      ).toBeDisabled();

      view.unmount();
    }
  });

  test('Should render cleanly with zero horizontal overflow at desktop (1280x900) and mobile (390x844)', async () => {
    const session = makeSession({ title: 'Responsive media app' });
    const assets = [
      makeMediaAsset({
        id: ASSET_ID,
        session_id: session.id,
        display_name:
          'Very Long Responsive Asset Display Name For Overflow Testing',
        tags: ['hero', 'featured', 'responsive'],
      }),
      makeMediaAsset({
        id: VIDEO_ASSET_ID,
        session_id: session.id,
        kind: 'video',
        display_name: 'Storefront Walkthrough Video',
      }),
    ];
    seedMockSession({ session, messages: makeHistory(), assets: { assets } });

    const user = userEvent.setup();
    await page.viewport(1280, 900);
    await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Assets' }));
    await screen.findByText(
      'Very Long Responsive Asset Display Name For Overflow Testing',
    );
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );

    await act(async () => {
      await page.viewport(390, 844);
    });
    const tabs = screen.getByRole('tablist', { name: 'Console views' });
    expect(tabs.scrollWidth).toBeLessThanOrEqual(tabs.clientWidth + 1);
    const assetsPanel = screen.getByRole('region', { name: 'Session assets' });
    expect(assetsPanel.scrollWidth).toBeLessThanOrEqual(
      assetsPanel.clientWidth + 1,
    );
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should match docs/API_CONTRACT.md in MSW handlers (chunked upload, disguised SVG 415, Range 206/416, security headers)', async () => {
    const session = makeSession({ title: 'MSW contract parity app' });
    const existing = makeMediaAsset({
      id: ASSET_ID,
      session_id: session.id,
      kind: 'video',
    });
    seedMockSession({
      session,
      assets: { assets: [existing], partSizeBytes: 6 },
    });

    // Disguised SVG bytes renamed as .png -> 415 on complete
    const svgBytes = new TextEncoder().encode(
      '<svg xmlns="http://www.w3.org/2000/svg"/>',
    );
    const initRes = await fetch(assetUploadsUrl(session.id), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        filename: 'fake.png',
        size_bytes: svgBytes.byteLength,
        declared_mime: 'image/png',
      }),
    });
    expect(initRes.status).toBe(201);
    expect(initRes.headers.get('Cache-Control')).toBe('no-store');
    expect(initRes.headers.get('X-Content-Type-Options')).toBe('nosniff');
    const init = (await initRes.json()) as {
      upload_id: string;
      part_size_bytes: number;
    };

    let partNo = 1;
    for (
      let offset = 0;
      offset < svgBytes.byteLength;
      offset += init.part_size_bytes
    ) {
      const chunk = svgBytes.slice(offset, offset + init.part_size_bytes);
      const putRes = await fetch(
        assetUploadPartUrl(init.upload_id, partNo, session.id),
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/octet-stream' },
          body: chunk,
        },
      );
      expect(putRes.status).toBe(200);
      partNo += 1;
    }

    const completeRes = await fetch(
      assetUploadCompleteUrl(init.upload_id, session.id),
      { method: 'POST' },
    );
    expect(completeRes.status).toBe(415);
    expect(await completeRes.json()).toMatchObject({
      error: { code: 'unsupported_media_type' },
    });

    // Content delivery headers + HTTP Range 206 + invalid Range 416
    const fullRes = await fetch(
      `${assetContentUrl(ASSET_ID, session.id)}?variant=source`,
    );
    expect(fullRes.status).toBe(200);
    expect(fullRes.headers.get('Cache-Control')).toBe('private, no-store');
    expect(fullRes.headers.get('X-Content-Type-Options')).toBe('nosniff');
    expect(fullRes.headers.get('Content-Security-Policy')).toBe(
      "default-src 'none'; sandbox",
    );
    expect(fullRes.headers.get('Accept-Ranges')).toBe('bytes');

    const rangeRes = await fetch(
      `${assetContentUrl(ASSET_ID, session.id)}?variant=source`,
      { headers: { Range: 'bytes=0-7' } },
    );
    expect(rangeRes.status).toBe(206);
    expect(rangeRes.headers.get('Content-Range')).toMatch(/^bytes 0-7\/\d+$/);

    const badRangeRes = await fetch(
      `${assetContentUrl(ASSET_ID, session.id)}?variant=source`,
      { headers: { Range: 'bytes=0-3, 5-7' } },
    );
    expect(badRangeRes.status).toBe(416);
    expect(await badRangeRes.json()).toMatchObject({
      error: { code: 'range_not_satisfiable' },
    });

    // Direct asset fetch & 404 on unknown
    const getRes = await fetch(assetUrl(ASSET_ID, session.id));
    expect(getRes.status).toBe(200);
    const missingRes = await fetch(assetUrl('missing-asset', session.id));
    expect(missingRes.status).toBe(404);

    // Contract step 6 precedence: invalid parts / sha256 types on /complete -> 400 invalid_request
    const badInitRes = await fetch(assetUploadsUrl(session.id), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        filename: 'check.png',
        size_bytes: 4,
        declared_mime: 'image/png',
      }),
    });
    const badInit = (await badInitRes.json()) as { upload_id: string };
    const badPartsRes = await fetch(
      assetUploadCompleteUrl(badInit.upload_id, session.id),
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ parts: 'not-an-array' }),
      },
    );
    expect(badPartsRes.status).toBe(400);
    expect(await badPartsRes.json()).toMatchObject({
      error: { code: 'invalid_request' },
    });
    const badShaRes = await fetch(
      assetUploadCompleteUrl(badInit.upload_id, session.id),
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sha256: 'not-hex' }),
      },
    );
    expect(badShaRes.status).toBe(400);
    expect(await badShaRes.json()).toMatchObject({
      error: { code: 'invalid_request' },
    });

    // Option 1A parity: completed static image upload normalizes source & web variants to shared image/webp
    const jpegBytes = new Uint8Array([0xff, 0xd8, 0xff, 0xe0]);
    const putOkRes = await fetch(
      assetUploadPartUrl(badInit.upload_id, 1, session.id),
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: jpegBytes,
      },
    );
    expect(putOkRes.status).toBe(200);
    const completedRes = await fetch(
      assetUploadCompleteUrl(badInit.upload_id, session.id),
      { method: 'POST' },
    );
    expect(completedRes.status).toBe(201);
    const completedAsset = (await completedRes.json()) as {
      mime_type: string;
      variants: { name: string; mime_type: string; size_bytes: number }[];
    };
    expect(completedAsset.mime_type).toBe('image/webp');
    const webVariant = completedAsset.variants.find((v) => v.name === 'web');
    const sourceVariant = completedAsset.variants.find(
      (v) => v.name === 'source',
    );
    expect(webVariant?.mime_type).toBe('image/webp');
    expect(sourceVariant?.mime_type).toBe('image/webp');
    expect(sourceVariant?.size_bytes).toBe(webVariant?.size_bytes);
  });

  test('Should hydrate assets cleanly on session switch and zoom image in preview lightbox', async () => {
    const first = makeSession({
      id: SESSION_ID,
      title: 'Alpha Studio',
      updated_at: '2026-12-30T10:10:00Z',
    });
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Beta Studio',
      updated_at: '2026-12-30T10:09:00Z',
    });
    seedMockSession({
      session: first,
      assets: {
        assets: [
          makeMediaAsset({
            id: ASSET_ID,
            session_id: first.id,
            display_name: 'Alpha Hero Photo',
          }),
        ],
      },
    });
    seedMockSession({
      session: second,
      assets: {
        assets: [
          makeMediaAsset({
            id: VIDEO_ASSET_ID,
            session_id: second.id,
            kind: 'image',
            display_name: 'Beta Gallery Shot',
          }),
        ],
      },
    });

    const user = userEvent.setup();
    await openSession(user, first);
    await user.click(screen.getByRole('tab', { name: 'Assets' }));
    expect(await screen.findByText('Alpha Hero Photo')).toBeInTheDocument();

    // Open image lightbox, toggle zoom, and close with Escape
    await user.click(
      screen.getByRole('button', { name: 'Preview Alpha Hero Photo' }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Alpha Hero Photo',
    });
    const zoomBtn = within(dialog).getByRole('button', { name: 'Zoom in' });
    await user.click(zoomBtn);
    expect(
      within(dialog).getByRole('button', { name: 'Reset zoom' }),
    ).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    // Switch session and verify Beta assets hydrate while Alpha assets clear
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    await user.click(
      within(sidebar).getByRole('button', { name: /^Beta Studio/ }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    await connectSocket(latestSocket(), second);

    expect(await screen.findByText('Beta Gallery Shot')).toBeInTheDocument();
    expect(screen.queryByText('Alpha Hero Photo')).not.toBeInTheDocument();
  });

  test('Should stop queued multi-file uploads when session switches or enters deletion status', async () => {
    const first = makeSession({
      id: SESSION_ID,
      title: 'Batch Session A',
      updated_at: '2026-12-30T10:10:00Z',
    });
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Batch Session B',
      updated_at: '2026-12-30T10:09:00Z',
    });
    seedMockSession({ session: first });
    seedMockSession({ session: second });

    const uploadedNames: string[] = [];
    const part1Gate = deferred<void>();
    worker.use(
      http.post(assetUploadsUrl(first.id), async ({ request }) => {
        const body = (await request.json()) as { filename: string };
        uploadedNames.push(body.filename);
        return HttpResponse.json(
          {
            upload_id: `up-${uploadedNames.length}`,
            asset_id: `asset-${uploadedNames.length}`,
            part_size_bytes: 16,
            max_parts: 1,
            expires_at: '2026-12-30T11:00:00Z',
          },
          { status: 201 },
        );
      }),
      http.post(assetUploadsUrl(second.id), async ({ request }) => {
        const body = (await request.json()) as { filename: string };
        uploadedNames.push(`SECOND:${body.filename}`);
        return HttpResponse.json(
          {
            upload_id: 'up-wrong',
            asset_id: 'asset-wrong',
            part_size_bytes: 16,
            max_parts: 1,
            expires_at: '2026-12-30T11:00:00Z',
          },
          { status: 201 },
        );
      }),
      http.put(assetUploadPartUrl('up-1', 1, first.id), async ({ request }) => {
        await new Promise<void>((resolve) => {
          request.signal.addEventListener('abort', () => resolve(), {
            once: true,
          });
          void part1Gate.promise.then(resolve);
        });
        return HttpResponse.json({
          part_no: 1,
          size_bytes: 8,
          sha256: SAMPLE_SHA256,
        });
      }),
      http.delete(
        assetUploadUrl('up-1', first.id),
        () => new HttpResponse(null, { status: 204 }),
      ),
    );

    const user = userEvent.setup();
    await openSession(user, first);
    await user.click(screen.getByRole('tab', { name: 'Assets' }));
    const assetsRegion = await screen.findByRole('region', {
      name: 'Session assets',
    });
    const fileInput = within(assetsRegion).getByLabelText(
      'Upload media files',
    ) as HTMLInputElement;

    const files = [
      makeFile('first.png', 8, 'image/png', new Uint8Array(8)),
      makeFile('second.png', 8, 'image/png', new Uint8Array(8)),
      makeFile('third.png', 8, 'image/png', new Uint8Array(8)),
    ];
    fireEvent.change(fileInput, { target: { files } });
    const batchDialog = await screen.findByRole('dialog', {
      name: 'Optimize & upload images (3)',
    });
    await user.click(
      within(batchDialog).getByRole('button', {
        name: 'Optimize & Upload All (3)',
      }),
    );

    await waitFor(() => expect(uploadedNames).toEqual(['first.png']));

    // Switch to Session B while first.png is in flight
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    await user.click(
      within(sidebar).getByRole('button', { name: /^Batch Session B/ }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
    await connectSocket(latestSocket(), second);

    part1Gate.resolve();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 60));
    });

    // Neither second.png nor third.png may be uploaded to Session A or Session B
    expect(uploadedNames).toEqual(['first.png']);
  });

  test('Should handle WS ready arriving before 202 complete settles and GET single-asset fallback polling', async () => {
    const session = makeSession({ title: 'Async race app' });
    seedMockSession({ session });

    const completeGate = deferred<void>();
    const raceAssetId = 'asset-race-ready';
    const readyAsset = makeMediaAsset({
      id: raceAssetId,
      session_id: session.id,
      display_name: 'Fast Worker Shot',
      original_filename: 'fast-worker.png',
      mime_type: 'image/png',
      status: 'ready',
      updated_at: '2026-12-30T10:05:00Z',
    });
    const staleProcessing = makeMediaAsset({
      id: raceAssetId,
      session_id: session.id,
      display_name: 'Fast Worker Shot',
      original_filename: 'fast-worker.png',
      mime_type: 'image/png',
      status: 'processing',
      variants: [],
      updated_at: '2026-12-30T10:04:59Z',
    });

    worker.use(
      http.post(assetUploadsUrl(session.id), () =>
        HttpResponse.json(
          {
            upload_id: 'up-race',
            asset_id: raceAssetId,
            part_size_bytes: 16,
            max_parts: 1,
            expires_at: '2026-12-30T11:00:00Z',
          },
          { status: 201 },
        ),
      ),
      http.put(assetUploadPartUrl('up-race', 1, session.id), () =>
        HttpResponse.json({
          part_no: 1,
          size_bytes: 8,
          sha256: SAMPLE_SHA256,
        }),
      ),
      http.post(assetUploadCompleteUrl('up-race', session.id), async () => {
        await completeGate.promise;
        return HttpResponse.json(staleProcessing, { status: 202 });
      }),
    );

    const user = userEvent.setup();
    const socket = await openSession(user, session);

    const composerAttachInput = screen.getByLabelText(
      'Attach media files',
    ) as HTMLInputElement;
    fireEvent.change(composerAttachInput, {
      target: {
        files: [makeFile('fast-worker.png', 8, 'image/png', new Uint8Array(8))],
      },
    });
    const cropDialog = await screen.findByRole('dialog', {
      name: 'Crop & optimize image',
    });
    await user.click(
      within(cropDialog).getByRole('button', { name: 'Confirm & Upload' }),
    );

    // Wait for upload to reach completing phase (after onInit registered callback)
    await screen.findByText('Finalizing…');

    // WS `asset_updated(ready)` arrives BEFORE HTTP 202 complete resolves!
    await emitFrame(socket, makeAssetUpdatedFrame(readyAsset));

    const composer = screen.getByRole('textbox', { name: 'Message' });
    await waitFor(() => {
      const chip = document.querySelector<HTMLElement>(
        `[data-composer-asset-chip="${raceAssetId}"]`,
      );
      expect(chip).not.toBeNull();
      expect(chip?.textContent).toContain('Fast Worker Shot');
    });
    expect(composer).toHaveValue('');

    // Now HTTP 202 processing settles — must NOT regress card or add Processing chip!
    await act(async () => {
      completeGate.resolve();
      await new Promise((resolve) => setTimeout(resolve, 40));
    });
    expect(screen.queryByText('Processing…')).not.toBeInTheDocument();

    await user.click(screen.getByRole('tab', { name: 'Assets' }));
    const assetsRegion = await screen.findByRole('region', {
      name: 'Session assets',
    });
    const card = await within(assetsRegion).findByRole('article', {
      name: 'Media asset Fast Worker Shot',
    });
    expect(card).toHaveAttribute('data-asset-status', 'ready');

    // Also verify bounded GET /api/sessions/{id}/assets/{asset_id} fallback
    // transitions a processing asset when no WS frame arrives
    const fallbackAssetId = 'asset-poll-fallback';
    const processingOnly = makeMediaAsset({
      id: fallbackAssetId,
      session_id: session.id,
      display_name: 'Fallback Polled Image',
      status: 'processing',
      variants: [],
      updated_at: '2026-12-30T10:06:00Z',
    });
    const fallbackReady = makeMediaAsset({
      id: fallbackAssetId,
      session_id: session.id,
      display_name: 'Fallback Polled Image',
      status: 'ready',
      updated_at: '2026-12-30T10:06:05Z',
    });
    let singleAssetPolls = 0;
    worker.use(
      http.get(assetUrl(fallbackAssetId, session.id), () => {
        singleAssetPolls += 1;
        return HttpResponse.json(fallbackReady);
      }),
    );

    await emitFrame(socket, makeAssetUpdatedFrame(processingOnly));
    expect(
      await within(assetsRegion).findByRole('article', {
        name: 'Media asset Fallback Polled Image',
      }),
    ).toHaveAttribute('data-asset-status', 'processing');

    await waitFor(
      () => {
        expect(singleAssetPolls).toBeGreaterThanOrEqual(1);
        expect(
          within(assetsRegion).getByRole('article', {
            name: 'Media asset Fallback Polled Image',
          }),
        ).toHaveAttribute('data-asset-status', 'ready');
      },
      { timeout: 4000 },
    );
  });

  test('Should preserve focus inside AssetPreviewModal when parent re-renders from live WS frames', async () => {
    const session = makeSession({ title: 'Modal focus app' });
    const asset = makeMediaAsset({
      id: ASSET_ID,
      session_id: session.id,
      display_name: 'Focus Stable Image',
    });
    seedMockSession({ session, assets: { assets: [asset] } });

    const user = userEvent.setup();
    const socket = await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Assets' }));
    await screen.findByText('Focus Stable Image');

    await user.click(
      screen.getByRole('button', { name: 'Preview Focus Stable Image' }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Focus Stable Image',
    });
    const zoomBtn = within(dialog).getByRole('button', { name: 'Zoom in' });
    zoomBtn.focus();
    expect(document.activeElement).toBe(zoomBtn);

    // Emit a live WS frame that triggers parent ChatView & AssetsPanel re-render
    await emitFrame(
      socket,
      makeAssetUpdatedFrame(
        makeMediaAsset({
          id: VIDEO_ASSET_ID,
          session_id: session.id,
          kind: 'video',
          display_name: 'Background Arrived Video',
        }),
      ),
    );
    expect(
      await screen.findByText('Background Arrived Video'),
    ).toBeInTheDocument();

    // Focus must remain on Zoom in — not stolen back to Close preview!
    expect(document.activeElement).toBe(zoomBtn);
  });
});
