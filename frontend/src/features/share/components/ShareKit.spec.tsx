import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { useCallback, useState } from 'react';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import type { ConsoleApi } from '@/features/console/api';
import type { SessionStatus } from '@/features/console/types';
import type { MockShareSeed } from '@/mocks/handlers';
import { seedMockSession } from '@/mocks/handlers';
import {
  makeSession,
  makeSiteShareKit,
  publishedUrl,
  SESSION_ID,
  shareQrUrl,
  shareUrl,
  stubClipboard,
  worker,
} from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';
import type { SiteShareKit } from '../share';
import { ShareKitDialog } from './ShareKitDialog';

vi.mock('@/features/console/timing', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/features/console/timing')>();
  return {
    ...actual,
    timing: { ...actual.timing, copiedFeedbackMs: 150 },
  };
});

const PNG_BASE64 =
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
const PNG_BYTES = Uint8Array.from(atob(PNG_BASE64), (character) =>
  character.charCodeAt(0),
);
const SVG_TEXT =
  '<?xml version="1.0" encoding="UTF-8"?><svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512"><rect width="512" height="512" fill="#fff"/></svg>';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function seedPublished(
  share: MockShareSeed = {},
  routeNames: string[] = ['petal-pine'],
) {
  return seedMockSession({
    session: makeSession({
      id: SESSION_ID,
      title: 'Petal & Pine',
      published_url: publishedUrl(SESSION_ID),
      published_at: '2026-12-20T12:00:00Z',
    }),
    routeNames,
    share: {
      title: 'Petal & Pine',
      description: 'Hand-poured candles and seasonal gifts.',
      image_url: null,
      favicon_url: null,
      published_at: '2026-12-20T12:00:00Z',
      ...share,
    },
  });
}

function ShareKitHarness({
  sessionId = SESSION_ID,
  sessionTitle = 'Petal & Pine',
  sessionStatus = null,
  api,
  refreshKey,
  initialOpen = true,
}: {
  sessionId?: string;
  sessionTitle?: string;
  sessionStatus?: SessionStatus | null;
  api?: ConsoleApi;
  refreshKey?: string | number;
  initialOpen?: boolean;
}) {
  const [open, setOpen] = useState(initialOpen);
  const close = useCallback(() => setOpen(false), []);
  const openDialog = useCallback(() => setOpen(true), []);
  return (
    <div className="min-h-dvh min-w-0 bg-background p-4 text-foreground">
      <button data-share-kit-trigger="true" onClick={openDialog} type="button">
        Share &amp; QR
      </button>
      {open && (
        <ShareKitDialog
          api={api}
          onClose={close}
          refreshKey={refreshKey}
          sessionId={sessionId}
          sessionStatus={sessionStatus}
          sessionTitle={sessionTitle}
        />
      )}
    </div>
  );
}

function sectionByHeading(name: string): HTMLElement {
  const heading = screen.getByRole('heading', { name });
  const section = heading.closest('section');
  if (!section) throw new Error(`No section for heading ${name}`);
  return section;
}

const qrImageErrorResponse = () =>
  HttpResponse.json(
    {
      error: {
        code: 'share_unavailable',
        message: 'The published site or selected route is not available.',
      },
    },
    { status: 409 },
  );

beforeEach(async () => {
  await page.viewport(1280, 900);
});

afterEach(async () => {
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('ShareKit dialog states and content', () => {
  test('Should show loading, then published share kit with default route initially selected and all urls in order', async () => {
    seedPublished({}, ['petal-pine']);
    const pending = deferred<SiteShareKit>();
    worker.use(
      http.get(shareUrl(SESSION_ID), async () => {
        const share = await pending.promise;
        return HttpResponse.json(share);
      }),
    );
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);

    expect(screen.getByText('Loading share kit…')).toBeInTheDocument();
    expect(screen.getByRole('dialog', { name: 'Share & QR' })).toHaveAttribute(
      'aria-modal',
      'true',
    );

    await act(async () => {
      pending.resolve(
        makeSiteShareKit({
          session_id: SESSION_ID,
          image_url: null,
          favicon_url: null,
          urls: [
            {
              name: 'petal-pine',
              url: 'https://atoms.treezh.com/p/petal-pine/',
              is_default: false,
            },
            {
              name: SESSION_ID,
              url: publishedUrl(SESSION_ID),
              is_default: true,
            },
          ],
        }),
      );
    });

    expect(
      await screen.findByRole('heading', { name: 'Share link' }),
    ).toBeInTheDocument();
    const select = screen.getByLabelText(
      'Share link route',
    ) as HTMLSelectElement;
    expect(Array.from(select.options).map((option) => option.value)).toEqual([
      'petal-pine',
      SESSION_ID,
    ]);
    expect(
      Array.from(select.options).map((option) => option.textContent),
    ).toEqual(['petal-pine (custom alias)', 'Default route (11111111…)']);
    expect(select.value).toBe(SESSION_ID);
    expect(select).toHaveAttribute('title', `${SESSION_ID} (default route)`);
    expect(select.options[1]).toHaveAttribute(
      'title',
      `${SESSION_ID} (default route)`,
    );

    const linkSection = sectionByHeading('Share link');
    expect(
      within(linkSection).getByText(publishedUrl(SESSION_ID)),
    ).toBeInTheDocument();
    expect(
      within(linkSection).getByRole('button', { name: 'Copy link' }),
    ).toBeEnabled();
    expect(
      within(linkSection).getByRole('button', { name: 'Copy share text' }),
    ).toBeEnabled();
    expect(within(linkSection).getByRole('status')).toBeInTheDocument();

    const qrSection = sectionByHeading('QR code');
    expect(
      await within(qrSection).findByRole('img', {
        name: `QR code for default route ${SESSION_ID} (${publishedUrl(SESSION_ID)})`,
      }),
    ).toBeInTheDocument();
    expect(
      within(qrSection).getByRole('button', { name: 'Download PNG' }),
    ).toBeEnabled();
    expect(
      within(qrSection).getByRole('button', { name: 'Download SVG' }),
    ).toBeEnabled();

    const card = screen.getByRole('article', { name: 'Share card preview' });
    expect(within(card).getByText('Petal & Pine')).toBeInTheDocument();
    expect(
      within(card).getByText('Hand-poured candles and seasonal gifts.'),
    ).toBeInTheDocument();
    expect(
      within(card).getByText(publishedUrl(SESSION_ID)),
    ).toBeInTheDocument();
    expect(within(card).getByText('No share image')).toBeInTheDocument();

    const seoSection = sectionByHeading('SEO & metadata');
    expect(within(seoSection).getByText('Petal & Pine')).toBeInTheDocument();
    expect(
      within(seoSection).getByText('Hand-poured candles and seasonal gifts.'),
    ).toBeInTheDocument();
    expect(within(seoSection).getByText('Default favicon')).toBeInTheDocument();
    expect(
      within(seoSection).getByText(
        /These values come from the published page\. Ask your agent to change them, then Publish again\./,
      ),
    ).toBeInTheDocument();
  });

  test('Should keep only the first custom alias from legacy multi-alias share responses', async () => {
    seedPublished({}, ['petal-pine', 'landing']);
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);
    const select = (await screen.findByLabelText(
      'Share link route',
    )) as HTMLSelectElement;
    expect(Array.from(select.options).map((option) => option.value)).toEqual([
      'petal-pine',
      SESSION_ID,
    ]);
    expect(select.value).toBe(SESSION_ID);
    expect(
      await screen.findByRole('img', {
        name: new RegExp(`QR code for default route ${SESSION_ID}`),
      }),
    ).toBeInTheDocument();
  });

  test('Should show the Publish your site first state for unpublished sessions without aliases or controls', async () => {
    seedMockSession({
      session: makeSession({
        id: SESSION_ID,
        title: 'Draft site',
        published_url: null,
      }),
      routeNames: ['draft-alias'],
    });
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);

    expect(
      await screen.findByRole('heading', { name: 'Publish your site first' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Copy link' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Copy share text' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Download PNG' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Download SVG' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Share link route')).not.toBeInTheDocument();
    expect(screen.queryByText('draft-alias')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('img', { name: /QR code/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Refresh share kit' }),
    ).toBeEnabled();
  });

  test('Should show unavailable states for deletion statuses, 404 and session-level errors with Retry', async () => {
    seedPublished();
    const deletionView = renderRoutes(() => [
      {
        path: '*',
        element: <ShareKitHarness sessionStatus="deleting" />,
      },
    ]);
    expect(
      await screen.findByRole('heading', { name: 'Share kit unavailable' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        'Share links and QR codes are unavailable while this session is in deletion.',
      ),
    ).toBeInTheDocument();
    expect(screen.queryByLabelText('Share link route')).not.toBeInTheDocument();
    deletionView.unmount();

    for (const status of ['delete_ready', 'delete_failed'] as const) {
      const view = renderRoutes(() => [
        { path: '*', element: <ShareKitHarness sessionStatus={status} /> },
      ]);
      expect(
        await screen.findByRole('heading', { name: 'Share kit unavailable' }),
      ).toBeInTheDocument();
      view.unmount();
    }

    worker.use(
      http.get(shareUrl(SESSION_ID), () =>
        HttpResponse.json(
          {
            error: { code: 'session_not_found', message: 'Session not found.' },
          },
          { status: 404 },
        ),
      ),
    );
    const notFoundView = renderRoutes(() => [
      { path: '*', element: <ShareKitHarness /> },
    ]);
    expect(
      await screen.findByRole('heading', { name: 'Share kit unavailable' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        'This session could not be found or is no longer available.',
      ),
    ).toBeInTheDocument();
    notFoundView.unmount();

    let attempts = 0;
    worker.use(
      http.get(shareUrl(SESSION_ID), () => {
        attempts += 1;
        if (attempts === 1) {
          return HttpResponse.json(
            {
              error: {
                code: 'internal_error',
                message: 'The Aether server hit an unexpected error.',
              },
            },
            { status: 500 },
          );
        }
        return HttpResponse.json(
          makeSiteShareKit({
            session_id: SESSION_ID,
            image_url: null,
            favicon_url: null,
          }),
        );
      }),
    );
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);
    expect(await screen.findByRole('alert')).toMatchTextContent(
      /Could not load share kit/,
    );
    const user = userEvent.setup();
    await user.click(
      screen.getByRole('button', { name: 'Retry loading share kit' }),
    );
    expect(
      await screen.findByRole('heading', { name: 'Share link' }),
    ).toBeInTheDocument();
    expect(attempts).toBe(2);
  });
});

describe('ShareKit route selection, copy, QR preview and downloads', () => {
  test('Should update URL, copy actions, QR src/alt, share text and share card when selecting an alias', async () => {
    seedPublished();
    const qrRequests: string[] = [];
    worker.use(
      http.get(shareQrUrl(SESSION_ID), ({ request }) => {
        qrRequests.push(request.url);
        return new HttpResponse(PNG_BYTES, {
          status: 200,
          headers: { 'Content-Type': 'image/png' },
        });
      }),
    );
    const user = userEvent.setup();
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockResolvedValue();
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);
    const select = (await screen.findByLabelText(
      'Share link route',
    )) as HTMLSelectElement;
    const qrSection = sectionByHeading('QR code');
    await within(qrSection).findByRole('img', {
      name: new RegExp(`QR code for default route ${SESSION_ID}`),
    });
    expect(qrRequests[0]).toContain(`route=${SESSION_ID}`);
    expect(qrRequests[0]).toContain('format=png');
    expect(qrRequests[0]).toContain('size=512');

    await user.selectOptions(select, 'petal-pine');

    const linkSection = sectionByHeading('Share link');
    expect(
      within(linkSection).getByText('https://atoms.treezh.com/p/petal-pine/'),
    ).toBeInTheDocument();
    expect(select.value).toBe('petal-pine');
    expect(select).toHaveAttribute('title', 'petal-pine (custom alias)');
    expect(
      Array.from(select.options).map((option) => option.textContent),
    ).toEqual(['petal-pine (custom alias)', 'Default route (11111111…)']);
    await waitFor(() => expect(qrRequests.length).toBeGreaterThanOrEqual(2));
    expect(qrRequests.some((url) => url.includes('route=petal-pine'))).toBe(
      true,
    );
    const aliasQr = await within(qrSection).findByRole('img', {
      name: 'QR code for route petal-pine (https://atoms.treezh.com/p/petal-pine/)',
    });
    expect(aliasQr.getAttribute('src')).toMatch(/^blob:/);

    const card = screen.getByRole('article', { name: 'Share card preview' });
    expect(
      within(card).getByText('https://atoms.treezh.com/p/petal-pine/'),
    ).toBeInTheDocument();

    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy link' }),
    );
    expect(writeText).toHaveBeenNthCalledWith(
      1,
      'https://atoms.treezh.com/p/petal-pine/',
    );
    expect(within(linkSection).getByRole('status')).toHaveTextContent(
      'Link copied to clipboard.',
    );

    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy share text' }),
    );
    expect(writeText).toHaveBeenNthCalledWith(
      2,
      'Petal & Pine\nhttps://atoms.treezh.com/p/petal-pine/',
    );
    expect(within(linkSection).getByRole('status')).toHaveTextContent(
      'Share text copied to clipboard.',
    );

    const seoSection = sectionByHeading('SEO & metadata');
    expect(
      within(seoSection).getByText('Hand-poured candles and seasonal gifts.'),
    ).toBeInTheDocument();
  });

  test('Should report clipboard failures in the polite status region without breaking the panel', async () => {
    seedPublished();
    const user = userEvent.setup();
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockRejectedValue(new Error('Clipboard denied'));
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);
    await screen.findByRole('heading', { name: 'Share link' });
    const linkSection = sectionByHeading('Share link');
    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy link' }),
    );
    expect(within(linkSection).getByRole('status')).toHaveTextContent(
      "Couldn't copy the link automatically. Select the link and copy it manually.",
    );
    expect(within(linkSection).queryByRole('alert')).not.toBeInTheDocument();

    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy share text' }),
    );
    expect(within(linkSection).getByRole('status')).toHaveTextContent(
      "Couldn't copy the share text automatically. Copy the title and link manually.",
    );
    expect(screen.getByLabelText('Share link route')).toBeEnabled();
  });

  test('Should keep QR preview errors independent with Retry while copy, share card and SEO stay usable', async () => {
    seedPublished();
    let qrAttempts = 0;
    worker.use(
      http.get(shareQrUrl(SESSION_ID), () => {
        qrAttempts += 1;
        if (qrAttempts === 1) return qrImageErrorResponse();
        return new HttpResponse(PNG_BYTES, {
          status: 200,
          headers: { 'Content-Type': 'image/png' },
        });
      }),
    );
    const user = userEvent.setup();
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockResolvedValue();
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);
    await screen.findByRole('heading', { name: 'Share link' });
    const qrSection = sectionByHeading('QR code');
    expect(await within(qrSection).findByRole('alert')).toMatchTextContent(
      /The published site or selected route is not available\./,
    );
    expect(
      screen.getByRole('article', { name: 'Share card preview' }),
    ).toMatchTextContent(/Petal & Pine/);
    expect(
      screen.getByRole('heading', { name: 'SEO & metadata' }),
    ).toBeInTheDocument();
    const linkSection = sectionByHeading('Share link');
    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy link' }),
    );
    expect(writeText).toHaveBeenCalledWith(publishedUrl(SESSION_ID));
    expect(within(linkSection).getByRole('status')).toHaveTextContent(
      'Link copied to clipboard.',
    );

    await user.click(
      within(qrSection).getByRole('button', { name: 'Retry QR code' }),
    );
    expect(
      await within(qrSection).findByRole('img', {
        name: /QR code for default route/,
      }),
    ).toBeInTheDocument();
    expect(qrAttempts).toBe(2);
  });

  test('Should download PNG and SVG via authenticated blob fetch with filenames, busy state and object URL cleanup', async () => {
    seedPublished();
    const qrRequests: string[] = [];
    const downloadRelease = deferred<void>();
    let holdNextPngRequest = false;
    let pngRequestCount = 0;
    worker.use(
      http.get(shareQrUrl(SESSION_ID), async ({ request }) => {
        qrRequests.push(request.url);
        const url = new URL(request.url);
        const format = url.searchParams.get('format');
        if (format === 'svg') {
          return new HttpResponse(SVG_TEXT, {
            status: 200,
            headers: { 'Content-Type': 'image/svg+xml; charset=utf-8' },
          });
        }
        pngRequestCount += 1;
        if (holdNextPngRequest) {
          holdNextPngRequest = false;
          await downloadRelease.promise;
        }
        return new HttpResponse(PNG_BYTES, {
          status: 200,
          headers: { 'Content-Type': 'image/png' },
        });
      }),
    );
    const createSpy = vi.spyOn(URL, 'createObjectURL');
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL');
    const clicks: { download: string; href: string }[] = [];
    const clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function (this: HTMLAnchorElement) {
        clicks.push({ download: this.download, href: this.href });
      });
    onTestFinished(() => {
      clickSpy.mockRestore();
    });

    const user = userEvent.setup();
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);
    const select = (await screen.findByLabelText(
      'Share link route',
    )) as HTMLSelectElement;
    await user.selectOptions(select, 'petal-pine');
    const qrSection = sectionByHeading('QR code');
    await within(qrSection).findByRole('img', {
      name: /QR code for route petal-pine/,
    });

    const downloadPng = within(qrSection).getByRole('button', {
      name: 'Download PNG',
    });
    const pngRequestsBeforeDownload = pngRequestCount;
    holdNextPngRequest = true;
    await user.click(downloadPng);
    await waitFor(() =>
      expect(pngRequestCount).toBe(pngRequestsBeforeDownload + 1),
    );
    expect(
      within(qrSection).getByRole('button', { name: 'Downloading PNG…' }),
    ).toBeDisabled();
    expect(
      within(qrSection).getByRole('button', { name: 'Download SVG' }),
    ).toBeDisabled();

    await act(async () => {
      downloadRelease.resolve();
    });
    await waitFor(() => expect(clicks).toHaveLength(1));
    expect(clicks[0]?.download).toBe('qr-petal-pine.png');
    await waitFor(() =>
      expect(
        within(qrSection).getByRole('button', { name: 'Download PNG' }),
      ).toBeEnabled(),
    );
    const pngDownloadUrl = clicks[0]?.href;
    expect(revokeSpy).not.toHaveBeenCalledWith(pngDownloadUrl);
    await waitFor(
      () => expect(revokeSpy).toHaveBeenCalledWith(pngDownloadUrl),
      {
        timeout: 3000,
      },
    );

    await user.click(
      within(qrSection).getByRole('button', { name: 'Download SVG' }),
    );
    await waitFor(() => expect(clicks).toHaveLength(2));
    expect(clicks[1]?.download).toBe('qr-petal-pine.svg');
    expect(createSpy).toHaveBeenCalled();
    expect(revokeSpy).not.toHaveBeenCalledWith(clicks[1]?.href);
    await waitFor(
      () => expect(revokeSpy).toHaveBeenCalledWith(clicks[1]?.href),
      {
        timeout: 3000,
      },
    );
    expect(qrRequests.filter((url) => url.includes('format=svg'))[0]).toContain(
      'route=petal-pine',
    );
    expect(qrRequests.filter((url) => url.includes('format=svg'))[0]).toContain(
      'size=512',
    );
    expect(
      qrRequests.filter((url) => url.includes('format=png')).length,
    ).toBeGreaterThanOrEqual(2);
  });

  test('Should show an independent download error with Retry and clean up the preview object URL on unmount', async () => {
    seedPublished();
    let pngAttempts = 0;
    worker.use(
      http.get(shareQrUrl(SESSION_ID), ({ request }) => {
        const url = new URL(request.url);
        if (url.searchParams.get('format') === 'svg') {
          return new HttpResponse(SVG_TEXT, {
            status: 200,
            headers: { 'Content-Type': 'image/svg+xml' },
          });
        }
        pngAttempts += 1;
        if (pngAttempts === 2) {
          return HttpResponse.json(
            {
              error: {
                code: 'share_unavailable',
                message:
                  'The published site or selected route is not available.',
              },
            },
            { status: 409 },
          );
        }
        return new HttpResponse(PNG_BYTES, {
          status: 200,
          headers: { 'Content-Type': 'image/png' },
        });
      }),
    );
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL');
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    const user = userEvent.setup();
    const view = renderRoutes(() => [
      { path: '*', element: <ShareKitHarness /> },
    ]);
    await screen.findByRole('heading', { name: 'Share link' });
    const qrSection = sectionByHeading('QR code');
    const preview = await within(qrSection).findByRole('img', {
      name: /QR code for default route/,
    });
    const previewUrl = preview.getAttribute('src');
    expect(previewUrl).toMatch(/^blob:/);

    await user.click(
      within(qrSection).getByRole('button', { name: 'Download PNG' }),
    );
    expect(
      await within(qrSection).findByRole('button', {
        name: 'Retry PNG download',
      }),
    ).toBeInTheDocument();
    expect(within(qrSection).getByRole('alert')).toMatchTextContent(
      /The published site or selected route is not available\./,
    );
    expect(
      within(qrSection).getByRole('img', {
        name: /QR code for default route/,
      }),
    ).toBeInTheDocument();
    expect(
      within(qrSection).getByRole('button', { name: 'Download SVG' }),
    ).toBeEnabled();

    await user.click(
      within(qrSection).getByRole('button', { name: 'Retry PNG download' }),
    );
    await waitFor(() => expect(pngAttempts).toBe(3));
    await waitFor(() =>
      expect(
        within(qrSection).queryByRole('button', { name: 'Retry PNG download' }),
      ).not.toBeInTheDocument(),
    );

    view.unmount();
    await waitFor(() => expect(revokeSpy).toHaveBeenCalledWith(previewUrl));
  });

  test('Should show placeholders for missing and broken share image and favicon', async () => {
    seedPublished({
      image_url: 'https://cdn.example.test/broken-card.png',
      favicon_url: 'https://cdn.example.test/broken-favicon.svg',
    });
    worker.use(
      http.get('https://cdn.example.test/broken-card.png', () =>
        HttpResponse.text('not found', { status: 404 }),
      ),
      http.get('https://cdn.example.test/broken-favicon.svg', () =>
        HttpResponse.text('not found', { status: 404 }),
      ),
    );
    const view = renderRoutes(() => [
      { path: '*', element: <ShareKitHarness /> },
    ]);
    const card = await screen.findByRole('article', {
      name: 'Share card preview',
    });
    expect(
      await within(card).findByText('Share image unavailable'),
    ).toBeInTheDocument();
    const seoSection = sectionByHeading('SEO & metadata');
    expect(
      await within(seoSection).findByText('Default favicon'),
    ).toBeInTheDocument();
    view.unmount();
    worker.resetHandlers();

    seedPublished({ image_url: null, favicon_url: null });
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);
    const missingCard = await screen.findByRole('article', {
      name: 'Share card preview',
    });
    expect(within(missingCard).getByText('No share image')).toBeInTheDocument();
    expect(within(missingCard).queryByRole('img')).not.toBeInTheDocument();
    expect(
      within(sectionByHeading('SEO & metadata')).getByText('Default favicon'),
    ).toBeInTheDocument();
  });

  test('Should clear a failed share image marker on Refresh and retry the image', async () => {
    const imageUrl = 'https://cdn.example.test/flaky-card.png';
    let attempts = 0;
    worker.use(
      http.get(imageUrl, () => {
        attempts += 1;
        if (attempts <= 2) {
          return HttpResponse.text('not found', {
            status: 404,
            headers: { 'Cache-Control': 'no-store' },
          });
        }
        return new HttpResponse(PNG_BYTES, {
          status: 200,
          headers: {
            'Cache-Control': 'no-store',
            'Content-Type': 'image/png',
          },
        });
      }),
    );
    seedPublished({ image_url: imageUrl, favicon_url: null });
    const user = userEvent.setup();
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);
    const card = await screen.findByRole('article', {
      name: 'Share card preview',
    });
    expect(
      await within(card).findByText('Share image unavailable'),
    ).toBeInTheDocument();
    expect(attempts).toBe(1);

    const refresh = screen.getByRole('button', { name: 'Refresh share kit' });
    await user.click(refresh);
    await waitFor(() => expect(attempts).toBe(2));
    await waitFor(() => expect(refresh).toBeEnabled());
    expect(
      await within(card).findByText('Share image unavailable'),
    ).toBeInTheDocument();

    await user.click(refresh);
    await waitFor(() => expect(attempts).toBe(3));
    expect(
      await within(card).findByRole('img', {
        name: 'Share preview for Petal & Pine',
      }),
    ).toBeInTheDocument();
    expect(
      within(card).queryByText('Share image unavailable'),
    ).not.toBeInTheDocument();
  });

  test('Should clear a failed favicon marker on Refresh and retry the favicon', async () => {
    const faviconUrl = 'https://cdn.example.test/flaky-favicon.svg';
    let attempts = 0;
    worker.use(
      http.get(faviconUrl, () => {
        attempts += 1;
        if (attempts === 1) {
          return HttpResponse.text('not found', {
            status: 404,
            headers: { 'Cache-Control': 'no-store' },
          });
        }
        return new HttpResponse(SVG_TEXT, {
          status: 200,
          headers: {
            'Cache-Control': 'no-store',
            'Content-Type': 'image/svg+xml',
          },
        });
      }),
    );
    seedPublished({ image_url: null, favicon_url: faviconUrl });
    const user = userEvent.setup();
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);
    await screen.findByRole('heading', { name: 'Share link' });
    const seoSection = sectionByHeading('SEO & metadata');
    expect(
      await within(seoSection).findByText('Default favicon'),
    ).toBeInTheDocument();
    expect(attempts).toBe(1);
    expect(within(seoSection).queryByRole('img')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Refresh share kit' }));
    await waitFor(() => expect(attempts).toBe(2));
    expect(
      await within(seoSection).findByRole('img', {
        name: 'Favicon for Petal & Pine',
      }),
    ).toBeInTheDocument();
    expect(within(seoSection).getByText('Custom favicon')).toBeInTheDocument();
    expect(
      within(seoSection).queryByText('Default favicon'),
    ).not.toBeInTheDocument();
  });

  test('Should render a present safe share image and favicon thumbnail', async () => {
    seedPublished({
      image_url: 'https://cdn.example.test/share-card.png',
      favicon_url: 'https://cdn.example.test/favicon.svg',
    });
    worker.use(
      http.get(
        'https://cdn.example.test/share-card.png',
        () =>
          new HttpResponse(PNG_BYTES, {
            status: 200,
            headers: { 'Content-Type': 'image/png' },
          }),
      ),
      http.get(
        'https://cdn.example.test/favicon.svg',
        () =>
          new HttpResponse(SVG_TEXT, {
            status: 200,
            headers: { 'Content-Type': 'image/svg+xml' },
          }),
      ),
    );
    renderRoutes(() => [{ path: '*', element: <ShareKitHarness /> }]);
    const card = await screen.findByRole('article', {
      name: 'Share card preview',
    });
    expect(
      await within(card).findByRole('img', {
        name: 'Share preview for Petal & Pine',
      }),
    ).toBeInTheDocument();
    const seoSection = sectionByHeading('SEO & metadata');
    expect(
      await within(seoSection).findByRole('img', {
        name: 'Favicon for Petal & Pine',
      }),
    ).toBeInTheDocument();
    expect(within(seoSection).getByText('Custom favicon')).toBeInTheDocument();
  });
});

describe('ShareKit safe rendering, accessibility and mobile layout', () => {
  test('Should render injected strings as plain text and avoid horizontal overflow on mobile', async () => {
    await page.viewport(390, 844);
    const injectionTitle =
      "<img src=x onerror=alert(1)> <script>alert('title')</script>";
    const injectionDescription =
      "<script>alert('description')</script> <b>not bold</b>";
    const longWord = 'A'.repeat(140);
    seedPublished({
      title: `${injectionTitle} ${longWord}`,
      description: `${injectionDescription} ${'word '.repeat(40)}`,
      image_url: null,
      favicon_url: null,
    });
    const user = userEvent.setup();
    const view = renderRoutes(() => [
      { path: '*', element: <ShareKitHarness /> },
    ]);
    await screen.findByRole('heading', { name: 'Share link' });
    const dialog = screen.getByRole('dialog', { name: 'Share & QR' });

    expect(
      within(dialog).getByText((_content, element) => {
        return (
          element?.tagName === 'P' &&
          element.textContent?.includes(injectionTitle) === true
        );
      }),
    ).toBeInTheDocument();
    expect(
      within(dialog).getAllByText((_content, element) => {
        return (
          element?.tagName === 'P' &&
          element.textContent?.includes(injectionDescription) === true
        );
      }).length,
    ).toBeGreaterThan(0);
    expect(dialog.querySelector('img[src="x"], script, b')).toBeNull();
    expect(document.documentElement.scrollWidth <= window.innerWidth).toBe(
      true,
    );
    expect(dialog.scrollWidth <= dialog.clientWidth + 1).toBe(true);

    await user.selectOptions(
      screen.getByLabelText('Share link route'),
      'petal-pine',
    );
    expect(document.documentElement.scrollWidth <= window.innerWidth).toBe(
      true,
    );
    view.unmount();
  });

  test('Should show the share card preview above the fold on desktop and stack safely on mobile', async () => {
    seedPublished({ image_url: null, favicon_url: null });
    const view = renderRoutes(() => [
      { path: '*', element: <ShareKitHarness /> },
    ]);
    await screen.findByRole('heading', { name: 'Share link' });
    const dialog = screen.getByRole('dialog', { name: 'Share & QR' });
    const card = await screen.findByRole('article', {
      name: 'Share card preview',
    });
    const dialogRect = dialog.getBoundingClientRect();
    const cardRect = card.getBoundingClientRect();
    expect(cardRect.top).toBeGreaterThanOrEqual(dialogRect.top);
    expect(cardRect.top).toBeLessThan(window.innerHeight);
    expect(cardRect.bottom).toBeLessThanOrEqual(dialogRect.bottom + 1);
    expect(dialog.scrollWidth <= dialog.clientWidth + 1).toBe(true);
    view.unmount();

    await page.viewport(390, 844);
    const mobileView = renderRoutes(() => [
      { path: '*', element: <ShareKitHarness /> },
    ]);
    await screen.findByRole('heading', { name: 'Share link' });
    const mobileSelect = screen.getByLabelText(
      'Share link route',
    ) as HTMLSelectElement;
    expect(
      Array.from(mobileSelect.options).map((option) => option.value),
    ).toEqual(['petal-pine', SESSION_ID]);
    expect(
      Array.from(mobileSelect.options).map((option) => option.textContent),
    ).toEqual(['petal-pine (custom alias)', 'Default route (11111111…)']);
    expect(mobileSelect.value).toBe(SESSION_ID);
    const linkSection = sectionByHeading('Share link');
    expect(
      within(linkSection).getByText(publishedUrl(SESSION_ID)),
    ).toBeInTheDocument();
    const qrSection = sectionByHeading('QR code');
    const cardSection = sectionByHeading('Share card preview');
    expect(qrSection.getBoundingClientRect().top).toBeGreaterThanOrEqual(
      linkSection.getBoundingClientRect().top,
    );
    expect(cardSection.getBoundingClientRect().top).toBeGreaterThanOrEqual(
      qrSection.getBoundingClientRect().top,
    );
    expect(document.documentElement.scrollWidth <= window.innerWidth).toBe(
      true,
    );
    const mobileDialog = screen.getByRole('dialog', { name: 'Share & QR' });
    expect(mobileDialog.scrollWidth <= mobileDialog.clientWidth + 1).toBe(true);
    mobileView.unmount();
  });

  test('Should expose accessible dialog controls, trap focus and close on Escape restoring focus', async () => {
    seedPublished();
    const user = userEvent.setup();
    renderRoutes(() => [
      { path: '*', element: <ShareKitHarness initialOpen={false} /> },
    ]);
    const trigger = screen.getByRole('button', { name: 'Share & QR' });
    trigger.focus();
    await user.click(trigger);
    const dialog = await screen.findByRole('dialog', { name: 'Share & QR' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    const heading = screen.getByRole('heading', { name: 'Share & QR' });
    expect(heading).toHaveAttribute('tabindex', '-1');
    expect(heading).toHaveFocus();
    expect(
      screen.getByRole('button', { name: 'Close share dialog' }),
    ).not.toHaveFocus();
    await screen.findByLabelText('Share link route');

    await user.tab({ shift: true });
    expect(dialog.contains(document.activeElement)).toBe(true);
    expect(heading).not.toHaveFocus();
    for (let index = 0; index < 12; index += 1) {
      await user.tab();
      expect(dialog.contains(document.activeElement)).toBe(true);
    }

    await user.keyboard('{Escape}');
    expect(
      screen.queryByRole('dialog', { name: 'Share & QR' }),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(trigger).toHaveFocus());

    await user.click(trigger);
    await screen.findByRole('dialog', { name: 'Share & QR' });
    expect(screen.getByRole('heading', { name: 'Share & QR' })).toHaveFocus();
    await user.click(
      screen.getByRole('button', { name: 'Close share dialog' }),
    );
    expect(
      screen.queryByRole('dialog', { name: 'Share & QR' }),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(trigger).toHaveFocus());
  });
});
