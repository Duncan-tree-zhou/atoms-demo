import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  ASSET_ID,
  assetUploadsUrl,
  connectSocket,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeAssetUpdatedFrame,
  makeHistory,
  makeMediaAsset,
  makeSession,
  OTHER_SESSION_ID,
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

async function createRealImageFile(
  name: string,
  width: number,
  height: number,
  mimeType: 'image/png' | 'image/jpeg' = 'image/png',
): Promise<File> {
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('Canvas 2D unavailable');
  ctx.fillStyle = '#3b82f6';
  ctx.fillRect(0, 0, width, height);
  ctx.fillStyle = '#f97316';
  ctx.fillRect(0, 0, Math.round(width / 2), Math.round(height / 2));
  const blob = await new Promise<Blob>((resolve, reject) => {
    canvas.toBlob(
      (result) =>
        result ? resolve(result) : reject(new Error('toBlob failed')),
      mimeType,
      0.9,
    );
  });
  canvas.width = 0;
  canvas.height = 0;
  return new File([blob], name, { type: mimeType });
}

function buildAnimatedGifFile(name: string): File {
  const bytes = new Uint8Array([
    // GIF89a + 1x1 logical screen with 2-entry GCT
    0x47, 0x49, 0x46, 0x38, 0x39, 0x61, 0x01, 0x00, 0x01, 0x00, 0x80, 0x00,
    0x00, 0x00, 0x00, 0x00, 0xff, 0xff, 0xff,
    // Frame 1
    0x21, 0xf9, 0x04, 0x00, 0x0a, 0x00, 0x00, 0x00, 0x2c, 0x00, 0x00, 0x00,
    0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x02, 0x02, 0x4c, 0x01, 0x00,
    // Frame 2
    0x21, 0xf9, 0x04, 0x00, 0x0a, 0x00, 0x00, 0x00, 0x2c, 0x00, 0x00, 0x00,
    0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x02, 0x02, 0x4c, 0x01, 0x00,
    // Trailer
    0x3b,
  ]);
  return new File([bytes], name, { type: 'image/gif' });
}

function buildAnimatedWebpFile(name: string): File {
  // RIFF....WEBP + VP8X (anim flag 0x02) + ANIM chunk
  const bytes = new Uint8Array([
    0x52, 0x49, 0x46, 0x46, 0x26, 0x00, 0x00, 0x00, 0x57, 0x45, 0x42, 0x50,
    0x56, 0x50, 0x38, 0x58, 0x0a, 0x00, 0x00, 0x00, 0x02, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x41, 0x4e, 0x49, 0x4d, 0x06, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
  ]);
  return new File([bytes], name, { type: 'image/webp' });
}

function makeDummyFile(name: string, sizeBytes: number, type: string): File {
  const bytes = new Uint8Array(Math.min(sizeBytes, 32)).fill(0x41);
  const file = new File([bytes], name, { type });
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

describe('Unified Image Crop & 2560px Resize Modal + Batch Queue', () => {
  test('Should open crop modal in Assets tab with Free + 2560px defaults, support aspect/edge/rotate/reset, Enter confirm, Skip crop & optimize, and Esc cancel with 0 requests', async () => {
    const session = makeSession({ title: 'Crop Assets Studio' });
    seedMockSession({ session, messages: makeHistory() });

    const uploadedPayloads: {
      filename: string;
      declared_mime: string;
      size_bytes: number;
    }[] = [];

    worker.use(
      http.post(assetUploadsUrl(session.id), async ({ request }) => {
        const clone = request.clone();
        const body = (await clone.json()) as {
          filename: string;
          declared_mime: string;
          size_bytes: number;
        };
        uploadedPayloads.push(body);
        // Forward to the default MSW handler by returning passthrough? No, return 201 directly?
        // Instead inspect via our own response or let default handler run? Let's keep it clean:
        return undefined;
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

    // 1. Select a 3200x2000 static PNG -> modal opens with Free + 2560px selected, live 3200x2000 -> 2560x1600
    const largeImage = await createRealImageFile('hero-wide.png', 3200, 2000);
    fireEvent.change(fileInput, { target: { files: [largeImage] } });

    const dialog = await screen.findByRole('dialog', {
      name: 'Crop & optimize image',
    });
    expect(
      within(dialog).getByRole('button', { name: 'Free' }),
    ).toHaveAttribute('aria-pressed', 'true');
    expect(
      within(dialog).getByRole('button', { name: '2560px' }),
    ).toHaveAttribute('aria-pressed', 'true');
    const metricsBar = dialog.querySelector<HTMLElement>(
      '[data-crop-metrics="true"]',
    );
    expect(metricsBar).not.toBeNull();
    if (!metricsBar) return;
    expect(
      await within(metricsBar).findByText(/3200×2000/),
    ).toBeInTheDocument();
    expect(within(metricsBar).getByText(/2560×1600/)).toBeInTheDocument();
    expect(
      within(metricsBar).queryByText(/Original size kept \(not upscaled\)/),
    ).not.toBeInTheDocument();

    // IME-composing Enter & Esc must be ignored
    fireEvent.keyDown(dialog, { key: 'Enter', isComposing: true });
    fireEvent.keyDown(dialog, { key: 'Escape', isComposing: true });
    fireEvent.keyDown(dialog, { key: 'Process', keyCode: 229 });
    expect(
      screen.getByRole('dialog', { name: 'Crop & optimize image' }),
    ).toBeInTheDocument();

    // Rotate right 90° swaps dimensions to 1600x2560
    await user.click(
      within(dialog).getByRole('button', { name: 'Rotate right 90°' }),
    );
    expect(await within(dialog).findByText(/1600×2560/)).toBeInTheDocument();

    // Switch max edge to 1024px -> 640x1024
    await user.click(within(dialog).getByRole('button', { name: '1024px' }));
    expect(await within(dialog).findByText(/640×1024/)).toBeInTheDocument();

    // Reset restores Free + 2560px + 0° -> 2560x1600
    await user.click(within(dialog).getByRole('button', { name: 'Reset' }));
    expect(await within(dialog).findByText(/2560×1600/)).toBeInTheDocument();

    // Esc cancels with 0 network requests
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    expect(uploadedPayloads).toHaveLength(0);

    // 2. Re-open with a smaller 800x600 image -> shows "Original size kept (not upscaled)" badge, Enter confirms & uploads WebP
    const smallImage = await createRealImageFile('card-thumb.png', 800, 600);
    fireEvent.change(fileInput, { target: { files: [smallImage] } });
    const smallDialog = await screen.findByRole('dialog', {
      name: 'Crop & optimize image',
    });
    expect(
      await within(smallDialog).findByText(
        /Original size kept \(not upscaled\)/,
      ),
    ).toBeInTheDocument();

    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    await waitFor(() => expect(uploadedPayloads).toHaveLength(1));
    expect(uploadedPayloads[0]).toMatchObject({
      filename: 'card-thumb.webp',
      declared_mime: 'image/webp',
    });
    expect(
      await within(assetsRegion).findByText('card-thumb'),
    ).toBeInTheDocument();

    // 3. Re-open with large image, pick 1:1 + 1024px, then click "Skip crop & optimize" -> uploads full-frame <= 2560px WebP
    fireEvent.change(fileInput, { target: { files: [largeImage] } });
    const skipDialog = await screen.findByRole('dialog', {
      name: 'Crop & optimize image',
    });
    const skipMetrics = skipDialog.querySelector<HTMLElement>(
      '[data-crop-metrics="true"]',
    );
    expect(skipMetrics).not.toBeNull();
    if (skipMetrics) {
      await within(skipMetrics).findByText(/3200×2000/);
    }
    await user.click(within(skipDialog).getByRole('button', { name: '1:1' }));
    await user.click(
      within(skipDialog).getByRole('button', { name: 'Skip crop & optimize' }),
    );
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    await waitFor(() => expect(uploadedPayloads).toHaveLength(2));
    expect(uploadedPayloads[1]).toMatchObject({
      filename: 'hero-wide.webp',
      declared_mime: 'image/webp',
    });
  });

  test('Should open crop modal from Composer attach and clipboard paste, upload WebP on Enter, and auto-insert asset reference', async () => {
    const session = makeSession({ title: 'Composer Crop Studio' });
    seedMockSession({ session, messages: [] });

    const user = userEvent.setup();
    await openSession(user, session);

    // 1. Composer attach button opens modal -> Enter uploads WebP and inserts reference
    const attachInput = screen.getByLabelText(
      'Attach media files',
    ) as HTMLInputElement;
    const attachImg = await createRealImageFile('latte-hero.png', 1600, 1000);
    fireEvent.change(attachInput, { target: { files: [attachImg] } });

    const attachDialog = await screen.findByRole('dialog', {
      name: 'Crop & optimize image',
    });
    const attachMetrics = attachDialog.querySelector<HTMLElement>(
      '[data-crop-metrics="true"]',
    );
    expect(attachMetrics).not.toBeNull();
    if (attachMetrics) {
      expect(
        await within(attachMetrics).findAllByText(/1600×1000/),
      ).toHaveLength(2);
    }
    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );

    const composer = screen.getByRole('textbox', { name: 'Message' });
    await waitFor(() => {
      const attached = screen.getByRole('list', { name: 'Attached assets' });
      expect(attached.textContent).toContain('latte-hero');
    });
    expect(composer).toHaveValue('');

    // 2. Clipboard paste of a static image opens modal -> Esc cancels without changing composer
    const pastedImg = await createRealImageFile('pasted-shot.png', 1200, 800);
    const pasteTransfer = new DataTransfer();
    pasteTransfer.items.add(pastedImg);
    const pasteEvent = new Event('paste', { bubbles: true, cancelable: true });
    Object.defineProperty(pasteEvent, 'clipboardData', {
      value: pasteTransfer,
    });
    fireEvent(composer, pasteEvent);

    const pasteDialog = await screen.findByRole('dialog', {
      name: 'Crop & optimize image',
    });
    expect(
      within(pasteDialog).getByText(/pasted-shot\.png/),
    ).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );

    // 3. Re-paste and confirm with Enter -> appends second reference cleanly
    const pasteTransfer2 = new DataTransfer();
    pasteTransfer2.items.add(pastedImg);
    const pasteEvent2 = new Event('paste', { bubbles: true, cancelable: true });
    Object.defineProperty(pasteEvent2, 'clipboardData', {
      value: pasteTransfer2,
    });
    fireEvent(composer, pasteEvent2);

    await screen.findByRole('dialog', { name: 'Crop & optimize image' });
    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    await waitFor(() => {
      const attached = screen.getByRole('list', { name: 'Attached assets' });
      expect(attached.textContent).toContain('pasted-shot');
    });
    expect(composer).toHaveValue('');
  });

  test('Should open compact batch optimization queue for multiple static images (never sequential modals), allow per-image crop refinement, and upload all cleanly', async () => {
    const session = makeSession({ title: 'Batch Gallery Studio' });
    seedMockSession({ session, messages: [] });

    const uploadedFilenames: string[] = [];
    worker.use(
      http.post(assetUploadsUrl(session.id), async ({ request }) => {
        const body = (await request.clone().json()) as { filename: string };
        uploadedFilenames.push(body.filename);
        return undefined;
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

    const img1 = await createRealImageFile('gallery-one.png', 3000, 2000);
    const img2 = await createRealImageFile('gallery-two.png', 1200, 900);
    const img3 = await createRealImageFile('gallery-three.png', 1600, 1200);
    fireEvent.change(fileInput, { target: { files: [img1, img2, img3] } });

    // Opens compact batch queue, NOT single-image crop modal
    const batchDialog = await screen.findByRole('dialog', {
      name: 'Optimize & upload images (3)',
    });
    expect(
      screen.queryByRole('dialog', { name: 'Crop & optimize image' }),
    ).not.toBeInTheDocument();
    expect(
      within(batchDialog).getByRole('button', { name: '2560px' }),
    ).toHaveAttribute('aria-pressed', 'true');
    expect(
      await within(batchDialog).findByText(/3000×2000 → 2560×1707/),
    ).toBeInTheDocument();

    // Shared max-edge preset updates all non-overridden items
    await user.click(
      within(batchDialog).getByRole('button', { name: '1920px' }),
    );
    expect(
      await within(batchDialog).findByText(/3000×2000 → 1920×1280/),
    ).toBeInTheDocument();

    // Per-thumbnail optional "Crop" opens child crop editor and saves back to queue
    await user.click(
      within(batchDialog).getByRole('button', { name: 'Crop gallery-one.png' }),
    );
    const itemCropDialog = await screen.findByRole('dialog', {
      name: 'Crop image',
    });
    await user.click(
      within(itemCropDialog).getByRole('button', { name: '1:1' }),
    );
    await user.click(
      within(itemCropDialog).getByRole('button', { name: 'Apply crop' }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Crop image' }),
      ).not.toBeInTheDocument(),
    );
    expect(within(batchDialog).getByText('Cropped')).toBeInTheDocument();
    // Still 0 network requests before clicking Optimize & Upload All
    expect(uploadedFilenames).toHaveLength(0);

    // Remove third image
    await user.click(
      within(batchDialog).getByRole('button', {
        name: 'Remove gallery-three.png',
      }),
    );
    expect(
      within(batchDialog).queryByText('gallery-three.png'),
    ).not.toBeInTheDocument();

    // One-click Optimize & Upload All uploads remaining 2 images as WebP
    await user.click(
      within(batchDialog).getByRole('button', {
        name: 'Optimize & Upload All (2)',
      }),
    );
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
    await waitFor(() => expect(uploadedFilenames).toHaveLength(2));
    expect(uploadedFilenames).toEqual(['gallery-one.webp', 'gallery-two.webp']);
  });

  test('Should bypass crop modal for animated GIF, animated WebP, and MP4 while rejecting SVG and >40 MiB static images immediately', async () => {
    const session = makeSession({ title: 'Passthrough Media Studio' });
    seedMockSession({ session, messages: [] });

    const uploadedMimes: { filename: string; declared_mime: string }[] = [];
    worker.use(
      http.post(assetUploadsUrl(session.id), async ({ request }) => {
        const body = (await request.clone().json()) as {
          filename: string;
          declared_mime: string;
        };
        uploadedMimes.push({
          filename: body.filename,
          declared_mime: body.declared_mime,
        });
        return undefined;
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

    // Animated GIF bypasses modal and uploads directly as image/gif
    const animGif = buildAnimatedGifFile('party.gif');
    fireEvent.change(fileInput, { target: { files: [animGif] } });
    await waitFor(() => expect(uploadedMimes).toHaveLength(1));
    expect(uploadedMimes[0]).toEqual({
      filename: 'party.gif',
      declared_mime: 'image/gif',
    });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    // Animated WebP bypasses modal and uploads directly as image/webp
    const animWebp = buildAnimatedWebpFile('loop-sticker.webp');
    fireEvent.change(fileInput, { target: { files: [animWebp] } });
    await waitFor(() => expect(uploadedMimes).toHaveLength(2));
    expect(uploadedMimes[1]).toEqual({
      filename: 'loop-sticker.webp',
      declared_mime: 'image/webp',
    });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    // MP4 bypasses modal and uploads directly as video/mp4
    const mp4 = makeDummyFile('promo.mp4', 32, 'video/mp4');
    fireEvent.change(fileInput, { target: { files: [mp4] } });
    await waitFor(() => expect(uploadedMimes).toHaveLength(3));
    expect(uploadedMimes[2]).toEqual({
      filename: 'promo.mp4',
      declared_mime: 'video/mp4',
    });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    // SVG and >40 MiB static image rejected immediately with 0 additional requests
    const svg = makeDummyFile('vector.svg', 64, 'image/svg+xml');
    const hugeStatic = makeDummyFile(
      'raw-41m.png',
      41 * 1024 * 1024,
      'image/png',
    );
    fireEvent.change(fileInput, { target: { files: [svg, hugeStatic] } });
    expect(
      await within(assetsRegion).findByText(/SVG files are not supported/i),
    ).toBeInTheDocument();
    expect(
      await within(assetsRegion).findByText(
        /exceeds the 40 MiB pre-upload limit/i,
      ),
    ).toBeInTheDocument();
    expect(uploadedMimes).toHaveLength(3);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    // Mixed batch: 2 static PNGs + 1 animated GIF + 1 MP4 + 1 SVG in one selection
    // -> SVG rejected, animated GIF & MP4 bypass directly, 2 static PNGs enter compact batch queue
    const staticA = await createRealImageFile('mix-a.png', 1000, 800);
    const staticB = await createRealImageFile('mix-b.png', 1000, 800);
    const mixGif = buildAnimatedGifFile('mix-anim.gif');
    const mixMp4 = makeDummyFile('mix-clip.mp4', 32, 'video/mp4');
    const mixSvg = makeDummyFile('mix-bad.svg', 64, 'image/svg+xml');
    fireEvent.change(fileInput, {
      target: { files: [staticA, staticB, mixGif, mixMp4, mixSvg] },
    });

    const mixBatchDialog = await screen.findByRole('dialog', {
      name: 'Optimize & upload images (2)',
    });
    await waitFor(() => expect(uploadedMimes).toHaveLength(5));
    expect(uploadedMimes.slice(3)).toEqual([
      { filename: 'mix-anim.gif', declared_mime: 'image/gif' },
      { filename: 'mix-clip.mp4', declared_mime: 'video/mp4' },
    ]);
    await user.click(
      within(mixBatchDialog).getByRole('button', { name: 'Cancel' }),
    );
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );

    // 16 MiB un-decodable static PNG is allowed into modal (<= 40 MiB), but Canvas decode failure blocks upload (> 15 MiB raw cap) with 0 network requests
    const undecodable16M = makeDummyFile(
      'corrupt-16m.png',
      16 * 1024 * 1024,
      'image/png',
    );
    fireEvent.change(fileInput, { target: { files: [undecodable16M] } });
    const fallbackErrorDialog = await screen.findByRole('dialog', {
      name: 'Crop & optimize image',
    });
    const fallbackAlert = await within(fallbackErrorDialog).findByRole('alert');
    expect(fallbackAlert.textContent).toMatch(
      /exceeds the 15 MiB upload limit/i,
    );
    expect(
      within(fallbackErrorDialog).getByRole('button', {
        name: 'Confirm & Upload',
      }),
    ).toBeDisabled();
    expect(uploadedMimes).toHaveLength(5);
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
    );
  });

  test('Should preserve focus on parent WS re-render, close cleanly on session switch with object URL revocation, and have zero horizontal overflow on desktop (1280x900) & mobile (390x844)', async () => {
    const first = makeSession({
      id: SESSION_ID,
      title: 'Responsive Session One',
      updated_at: '2026-12-30T10:10:00Z',
    });
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Responsive Session Two',
      updated_at: '2026-12-30T10:09:00Z',
    });
    seedMockSession({ session: first });
    seedMockSession({ session: second });

    const createdUrls: string[] = [];
    const revokedUrls: string[] = [];
    const origCreate = URL.createObjectURL.bind(URL);
    const origRevoke = URL.revokeObjectURL.bind(URL);
    const createSpy = vi
      .spyOn(URL, 'createObjectURL')
      .mockImplementation((obj: Blob | MediaSource) => {
        const url = origCreate(obj);
        createdUrls.push(url);
        return url;
      });
    const revokeSpy = vi
      .spyOn(URL, 'revokeObjectURL')
      .mockImplementation((url: string) => {
        revokedUrls.push(url);
        origRevoke(url);
      });

    try {
      const user = userEvent.setup();
      await page.viewport(1280, 900);
      const socket = await openSession(user, first);
      await user.click(screen.getByRole('tab', { name: 'Assets' }));
      const assetsRegion = await screen.findByRole('region', {
        name: 'Session assets',
      });
      const fileInput = within(assetsRegion).getByLabelText(
        'Upload media files',
      ) as HTMLInputElement;

      // Desktop single crop modal overflow & focus stability on WS re-render
      const img = await createRealImageFile(
        'very-long-responsive-crop-filename-check.png',
        2000,
        1200,
      );
      fireEvent.change(fileInput, { target: { files: [img] } });
      const cropDialog = await screen.findByRole('dialog', {
        name: 'Crop & optimize image',
      });
      const cropMetrics = cropDialog.querySelector<HTMLElement>(
        '[data-crop-metrics="true"]',
      );
      expect(cropMetrics).not.toBeNull();
      if (cropMetrics) {
        expect(
          await within(cropMetrics).findAllByText(/2000×1200/),
        ).toHaveLength(2);
      }

      expect(cropDialog.scrollWidth).toBeLessThanOrEqual(
        cropDialog.clientWidth + 1,
      );
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        document.documentElement.clientWidth + 1,
      );

      // Focus stability: focus 16:9 button, emit live WS frame -> focus must NOT be stolen
      const ratioBtn = within(cropDialog).getByRole('button', { name: '16:9' });
      ratioBtn.focus();
      expect(document.activeElement).toBe(ratioBtn);
      await emitFrame(
        socket,
        makeAssetUpdatedFrame(
          makeMediaAsset({
            id: VIDEO_ASSET_ID,
            session_id: first.id,
            kind: 'video',
            display_name: 'Background WS Video',
          }),
        ),
      );
      expect(
        await within(assetsRegion).findByText('Background WS Video'),
      ).toBeInTheDocument();
      expect(document.activeElement).toBe(ratioBtn);

      // Mobile 390x844 single crop modal zero horizontal overflow
      await act(async () => {
        await page.viewport(390, 844);
      });
      expect(cropDialog.scrollWidth).toBeLessThanOrEqual(
        cropDialog.clientWidth + 1,
      );
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        document.documentElement.clientWidth + 1,
      );

      await user.keyboard('{Escape}');
      await waitFor(() =>
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
      );

      // Mobile 390x844 batch queue modal zero horizontal overflow
      const imgA = await createRealImageFile(
        'batch-alpha-long-name.png',
        1600,
        900,
      );
      const imgB = await createRealImageFile(
        'batch-beta-long-name.png',
        900,
        1600,
      );
      fireEvent.change(fileInput, { target: { files: [imgA, imgB] } });
      const batchDialog = await screen.findByRole('dialog', {
        name: 'Optimize & upload images (2)',
      });
      expect(batchDialog.scrollWidth).toBeLessThanOrEqual(
        batchDialog.clientWidth + 1,
      );
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        document.documentElement.clientWidth + 1,
      );

      // Switch to Desktop & switch session mid-modal -> modal closes cleanly & revokes every object URL
      await act(async () => {
        await page.viewport(1280, 900);
      });
      // Close batch dialog via session switch on sidebar
      const sidebar = screen.getByRole('complementary', {
        name: 'Session sidebar',
      });
      fireEvent.click(
        within(sidebar).getByRole('button', {
          name: /^Responsive Session Two/,
        }),
      );
      await waitFor(() =>
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
      );
      await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2));
      await connectSocket(latestSocket(), second);

      expect(createdUrls.length).toBeGreaterThan(0);
      for (const url of createdUrls) {
        expect(revokedUrls).toContain(url);
      }

      // Also verify session entering deleting status closes open crop modal immediately
      fireEvent.change(
        within(
          await screen.findByRole('region', { name: 'Session assets' }),
        ).getByLabelText('Upload media files'),
        { target: { files: [img] } },
      );
      await screen.findByRole('dialog', { name: 'Crop & optimize image' });
      await emitFrame(latestSocket(), {
        type: 'session',
        session: { ...second, status: 'deleting' },
      });
      await waitFor(() =>
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
      );
      expect(
        await screen.findByText(/This session is in deletion/i),
      ).toBeInTheDocument();
      expect(ASSET_ID).toBeTruthy();
    } finally {
      createSpy.mockRestore();
      revokeSpy.mockRestore();
    }
  });
});
