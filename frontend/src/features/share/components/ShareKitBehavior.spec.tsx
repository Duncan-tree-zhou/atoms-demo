import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useCallback, useState } from 'react';
import '@/UI/Layout/global.css';
import type { ConsoleApi } from '@/features/console/api';
import { consoleApi } from '@/features/console/api';
import {
  makeSiteShareKit,
  OTHER_SESSION_ID,
  publishedUrl,
  SESSION_ID,
  stubClipboard,
} from '@/test/console-test-utils';
import {
  SHARE_DOWNLOAD_URL_REVOKE_DELAY_MS,
  type SiteShareKit,
} from '../share';
import { ShareKitDialog } from './ShareKitDialog';

vi.mock('@/features/console/timing', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/features/console/timing')>();
  return {
    ...actual,
    timing: { ...actual.timing, copiedFeedbackMs: 1000 },
  };
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const PNG_BYTES = Uint8Array.from(
  atob(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
  ),
  (character) => character.charCodeAt(0),
);

function pngBlob() {
  return new Blob([PNG_BYTES], { type: 'image/png' });
}

function shareApi(
  getSessionShare: ConsoleApi['getSessionShare'],
  getSessionShareQr?: ConsoleApi['getSessionShareQr'],
): ConsoleApi {
  return {
    ...consoleApi,
    getSessionShare,
    getSessionShareQr:
      getSessionShareQr ??
      vi.fn<ConsoleApi['getSessionShareQr']>().mockResolvedValue(pngBlob()),
  };
}

function ShareKitHarness({
  sessionId = SESSION_ID,
  api,
  initialOpen = true,
}: {
  sessionId?: string;
  api: ConsoleApi;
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
          sessionId={sessionId}
          sessionTitle="Petal & Pine"
        />
      )}
    </div>
  );
}

function kit(overrides: Partial<SiteShareKit> = {}): SiteShareKit {
  const sessionId = overrides.session_id ?? SESSION_ID;
  return makeSiteShareKit({
    session_id: sessionId,
    image_url: null,
    favicon_url: null,
    urls: [
      {
        name: 'petal-pine',
        url: 'https://atoms.treezh.com/p/petal-pine/',
        is_default: false,
      },
      {
        name: sessionId,
        url: publishedUrl(sessionId),
        is_default: true,
      },
    ],
    ...overrides,
  });
}

function sectionByHeading(name: string): HTMLElement {
  const heading = screen.getByRole('heading', { name });
  const section = heading.closest('section');
  if (!section) throw new Error(`No section for heading ${name}`);
  return section;
}

describe('ShareKit refresh, session switch and abort behavior', () => {
  test('Should re-fetch on manual Refresh, preserve selection by route name and fall back to default when removed', async () => {
    const shares = [
      kit({ title: 'First title' }),
      kit({
        title: 'Second title',
      }),
      kit({
        title: 'Third title',
        urls: [
          {
            name: SESSION_ID,
            url: publishedUrl(SESSION_ID),
            is_default: true,
          },
        ],
      }),
    ];
    const getSessionShare = vi
      .fn<ConsoleApi['getSessionShare']>()
      .mockImplementation(() =>
        Promise.resolve(shares.shift() as SiteShareKit),
      );
    const api = shareApi(getSessionShare);
    const user = userEvent.setup();
    render(<ShareKitHarness api={api} />);

    const select = (await screen.findByLabelText(
      'Share link route',
    )) as HTMLSelectElement;
    expect(select.value).toBe(SESSION_ID);
    await user.selectOptions(select, 'petal-pine');
    expect(select.value).toBe('petal-pine');

    await user.click(screen.getByRole('button', { name: 'Refresh share kit' }));
    await waitFor(() =>
      expect(
        screen.getByRole('article', { name: 'Share card preview' }),
      ).toMatchTextContent(/Second title/),
    );
    expect(select.value).toBe('petal-pine');
    expect(
      within(screen.getByLabelText('Share link route')).getAllByRole('option'),
    ).toHaveLength(2);
    expect(getSessionShare).toHaveBeenCalledTimes(2);

    await user.click(screen.getByRole('button', { name: 'Refresh share kit' }));
    await waitFor(() =>
      expect(
        screen.getByRole('article', { name: 'Share card preview' }),
      ).toMatchTextContent(/Third title/),
    );
    expect(select.value).toBe(SESSION_ID);
    expect(getSessionShare).toHaveBeenCalledTimes(3);
  });

  test('Should show a refresh error with Retry that re-fetches and recovers', async () => {
    const getSessionShare = vi
      .fn<ConsoleApi['getSessionShare']>()
      .mockResolvedValueOnce(kit({ title: 'Stable title' }))
      .mockRejectedValueOnce(new Error('Network down'))
      .mockResolvedValueOnce(kit({ title: 'Recovered title' }));
    const api = shareApi(getSessionShare);
    const user = userEvent.setup();
    render(<ShareKitHarness api={api} />);
    await screen.findByRole('heading', { name: 'Share link' });
    await user.click(screen.getByRole('button', { name: 'Refresh share kit' }));
    expect(await screen.findByRole('alert')).toMatchTextContent(
      /Could not load share kit/,
    );
    await user.click(
      screen.getByRole('button', { name: 'Retry loading share kit' }),
    );
    expect(
      await waitFor(() =>
        expect(
          screen.getByRole('article', { name: 'Share card preview' }),
        ).toMatchTextContent(/Recovered title/),
      ),
    ).toBeTruthy();
  });

  test('Should abort and ignore stale responses when the session switches', async () => {
    const first = deferred<SiteShareKit>();
    const second = deferred<SiteShareKit>();
    const signals: (AbortSignal | undefined)[] = [];
    const getSessionShare = vi
      .fn<ConsoleApi['getSessionShare']>()
      .mockImplementation((id, options) => {
        signals.push(options?.signal);
        return id === SESSION_ID ? first.promise : second.promise;
      });
    const api = shareApi(getSessionShare);
    const view = render(<ShareKitHarness api={api} sessionId={SESSION_ID} />);
    expect(screen.getByText('Loading share kit…')).toBeInTheDocument();
    expect(getSessionShare).toHaveBeenCalledTimes(1);
    expect(getSessionShare.mock.calls[0]?.[0]).toBe(SESSION_ID);

    view.rerender(<ShareKitHarness api={api} sessionId={OTHER_SESSION_ID} />);
    expect(getSessionShare).toHaveBeenCalledTimes(2);
    expect(getSessionShare.mock.calls[1]?.[0]).toBe(OTHER_SESSION_ID);
    expect(signals[0]?.aborted).toBe(true);

    await act(async () => {
      second.resolve(
        kit({
          session_id: OTHER_SESSION_ID,
          title: 'Second session site',
          urls: [
            {
              name: OTHER_SESSION_ID,
              url: publishedUrl(OTHER_SESSION_ID),
              is_default: true,
            },
          ],
        }),
      );
    });
    await waitFor(() =>
      expect(
        screen.getByRole('article', { name: 'Share card preview' }),
      ).toMatchTextContent(/Second session site/),
    );

    await act(async () => {
      first.resolve(
        kit({
          title: 'Stale first session site',
          urls: [
            {
              name: 'stale-alias',
              url: 'https://atoms.treezh.com/p/stale-alias/',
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
    await act(async () => {
      await Promise.resolve();
    });
    expect(
      screen.getByRole('article', { name: 'Share card preview' }),
    ).toMatchTextContent(/Second session site/);
    expect(
      screen.queryByText('Stale first session site'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('stale-alias')).not.toBeInTheDocument();
    expect(
      (screen.getByLabelText('Share link route') as HTMLSelectElement).value,
    ).toBe(OTHER_SESSION_ID);
  });

  test('Should abort in-flight share loading on close and unmount and abort stale refreshes', async () => {
    const signals: (AbortSignal | undefined)[] = [];
    const pending = deferred<SiteShareKit>();
    const getSessionShare = vi
      .fn<ConsoleApi['getSessionShare']>()
      .mockImplementation((_id, options) => {
        signals.push(options?.signal);
        return pending.promise;
      });
    const api = shareApi(getSessionShare);
    const user = userEvent.setup();
    render(<ShareKitHarness api={api} />);
    expect(screen.getByText('Loading share kit…')).toBeInTheDocument();
    expect(signals[0]?.aborted).toBe(false);

    await user.click(
      screen.getByRole('button', { name: 'Close share dialog' }),
    );
    expect(signals[0]?.aborted).toBe(true);
    expect(
      screen.queryByRole('dialog', { name: 'Share & QR' }),
    ).not.toBeInTheDocument();

    // Reopening mounts fresh and issues a new request.
    await user.click(screen.getByRole('button', { name: 'Share & QR' }));
    expect(getSessionShare).toHaveBeenCalledTimes(2);
    expect(signals[1]?.aborted).toBe(false);
    expect(
      await screen.findByRole('dialog', { name: 'Share & QR' }),
    ).toBeInTheDocument();
  });

  test('Should abort an in-flight request on unmount', async () => {
    const signals: (AbortSignal | undefined)[] = [];
    const pending = deferred<SiteShareKit>();
    const getSessionShare = vi
      .fn<ConsoleApi['getSessionShare']>()
      .mockImplementation((_id, options) => {
        signals.push(options?.signal);
        return pending.promise;
      });
    const api = shareApi(getSessionShare);
    const view = render(<ShareKitHarness api={api} />);
    expect(screen.getByText('Loading share kit…')).toBeInTheDocument();
    expect(signals[0]?.aborted).toBe(false);
    view.unmount();
    expect(signals[0]?.aborted).toBe(true);
  });

  test('Should re-fetch on reopen and abandon an in-flight request when closing', async () => {
    const first = deferred<SiteShareKit>();
    const second = deferred<SiteShareKit>();
    const signals: (AbortSignal | undefined)[] = [];
    const getSessionShare = vi
      .fn<ConsoleApi['getSessionShare']>()
      .mockImplementation((_id, options) => {
        signals.push(options?.signal);
        return signals.length === 1 ? first.promise : second.promise;
      });
    const api = shareApi(getSessionShare);
    const user = userEvent.setup();
    render(<ShareKitHarness api={api} initialOpen={false} />);
    expect(getSessionShare).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Share & QR' }));
    expect(getSessionShare).toHaveBeenCalledTimes(1);
    await user.click(
      screen.getByRole('button', { name: 'Close share dialog' }),
    );
    expect(signals[0]?.aborted).toBe(true);

    await user.click(screen.getByRole('button', { name: 'Share & QR' }));
    expect(getSessionShare).toHaveBeenCalledTimes(2);
    expect(signals[1]?.aborted).toBe(false);
    await act(async () => {
      second.resolve(kit({ title: 'Reopened fresh title' }));
    });
    await waitFor(() =>
      expect(
        screen.getByRole('article', { name: 'Share card preview' }),
      ).toMatchTextContent(/Reopened fresh title/),
    );

    await act(async () => {
      first.resolve(kit({ title: 'Stale closed title' }));
    });
    expect(screen.queryByText('Stale closed title')).not.toBeInTheDocument();
  });
});

describe('ShareKit copy feedback timer cleanup', () => {
  test('Should clear copy feedback after the timer, on selection change and on unmount', async () => {
    const originalSetTimeout = globalThis.setTimeout;
    const originalClearTimeout = globalThis.clearTimeout;
    const copiedTimerIds = new Set<number>();
    const clearedIds = new Set<number>();
    vi.spyOn(globalThis, 'setTimeout').mockImplementation(((
      handler: TimerHandler,
      timeout?: number,
      ...args: unknown[]
    ) => {
      const id = originalSetTimeout(
        handler,
        timeout,
        ...args,
      ) as unknown as number;
      if (timeout === 1000) copiedTimerIds.add(id);
      return id;
    }) as typeof setTimeout);
    vi.spyOn(globalThis, 'clearTimeout').mockImplementation(((id?: number) => {
      if (typeof id === 'number') clearedIds.add(id);
      return originalClearTimeout(id);
    }) as typeof clearTimeout);

    const user = userEvent.setup();
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockResolvedValue();
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);
    const api = shareApi(
      vi.fn<ConsoleApi['getSessionShare']>().mockResolvedValue(kit()),
    );
    const view = render(<ShareKitHarness api={api} />);
    await screen.findByRole('heading', { name: 'Share link' });
    const linkSection = sectionByHeading('Share link');

    const beforeFirst = new Set(copiedTimerIds);
    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy link' }),
    );
    expect(within(linkSection).getByRole('status')).toHaveTextContent(
      'Link copied to clipboard.',
    );
    const firstTimerIds = [...copiedTimerIds].filter(
      (id) => !beforeFirst.has(id),
    );
    expect(firstTimerIds.length).toBeGreaterThan(0);
    expect(firstTimerIds.every((id) => !clearedIds.has(id))).toBe(true);
    await act(async () => {
      await new Promise((resolve) => originalSetTimeout(resolve, 1250));
    });
    expect(within(linkSection).getByRole('status')).toHaveTextContent('');

    const beforeSecond = new Set(copiedTimerIds);
    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy link' }),
    );
    expect(within(linkSection).getByRole('status')).toHaveTextContent(
      'Link copied to clipboard.',
    );
    const secondTimerIds = [...copiedTimerIds].filter(
      (id) => !beforeSecond.has(id),
    );
    expect(secondTimerIds.length).toBeGreaterThan(0);
    await user.selectOptions(
      screen.getByLabelText('Share link route'),
      'petal-pine',
    );
    expect(within(linkSection).getByRole('status')).toHaveTextContent('');
    for (const id of secondTimerIds) {
      expect(clearedIds.has(id)).toBe(true);
    }

    const beforeLast = new Set(copiedTimerIds);
    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy link' }),
    );
    const lastTimerIds = [...copiedTimerIds].filter(
      (id) => !beforeLast.has(id),
    );
    expect(lastTimerIds.length).toBeGreaterThan(0);
    view.unmount();
    for (const id of lastTimerIds) {
      expect(clearedIds.has(id)).toBe(true);
    }
  });

  test('Should ignore a pending clipboard write that resolves after the route changes', async () => {
    const user = userEvent.setup();
    const write = deferred<void>();
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockReturnValue(write.promise);
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);
    const api = shareApi(
      vi.fn<ConsoleApi['getSessionShare']>().mockResolvedValue(kit()),
    );
    render(<ShareKitHarness api={api} />);
    await screen.findByRole('heading', { name: 'Share link' });
    const linkSection = sectionByHeading('Share link');
    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy link' }),
    );
    expect(writeText).toHaveBeenCalledWith(publishedUrl(SESSION_ID));

    await user.selectOptions(
      screen.getByLabelText('Share link route'),
      'petal-pine',
    );
    expect(within(linkSection).getByRole('status')).toHaveTextContent('');
    await act(async () => {
      write.resolve();
    });
    expect(within(linkSection).getByRole('status')).toHaveTextContent('');
    expect(within(linkSection).queryByText(/copied/)).not.toBeInTheDocument();
  });

  test('Should ignore a pending clipboard write that rejects after the session changes', async () => {
    const user = userEvent.setup();
    const write = deferred<void>();
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockReturnValue(write.promise);
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);
    const getSessionShare = vi
      .fn<ConsoleApi['getSessionShare']>()
      .mockImplementation((id) => Promise.resolve(kit({ session_id: id })));
    const api = shareApi(getSessionShare);
    const view = render(<ShareKitHarness api={api} sessionId={SESSION_ID} />);
    await screen.findByRole('heading', { name: 'Share link' });
    const linkSection = sectionByHeading('Share link');
    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy link' }),
    );
    expect(writeText).toHaveBeenCalledWith(publishedUrl(SESSION_ID));

    view.rerender(<ShareKitHarness api={api} sessionId={OTHER_SESSION_ID} />);
    await waitFor(() =>
      expect(
        (screen.getByLabelText('Share link route') as HTMLSelectElement).value,
      ).toBe(OTHER_SESSION_ID),
    );
    expect(
      within(sectionByHeading('Share link')).getByRole('status'),
    ).toHaveTextContent('');
    await act(async () => {
      write.reject(new Error('Clipboard denied'));
    });
    const currentLinkSection = sectionByHeading('Share link');
    expect(within(currentLinkSection).getByRole('status')).toHaveTextContent(
      '',
    );
    expect(
      within(currentLinkSection).queryByText(/Couldn't copy/),
    ).not.toBeInTheDocument();
  });

  test('Should keep feedback for the newest copy and ignore an older pending resolve', async () => {
    const user = userEvent.setup();
    const first = deferred<void>();
    const second = deferred<void>();
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const restoreClipboard = stubClipboard(writeText);
    onTestFinished(restoreClipboard);
    const api = shareApi(
      vi.fn<ConsoleApi['getSessionShare']>().mockResolvedValue(kit()),
    );
    render(<ShareKitHarness api={api} />);
    await screen.findByRole('heading', { name: 'Share link' });
    const linkSection = sectionByHeading('Share link');
    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy link' }),
    );
    await user.click(
      within(linkSection).getByRole('button', { name: 'Copy share text' }),
    );
    expect(writeText).toHaveBeenCalledTimes(2);
    expect(writeText).toHaveBeenNthCalledWith(
      2,
      `Petal & Pine\n${publishedUrl(SESSION_ID)}`,
    );

    await act(async () => {
      second.resolve();
    });
    expect(within(linkSection).getByRole('status')).toHaveTextContent(
      'Share text copied to clipboard.',
    );
    await act(async () => {
      first.resolve();
    });
    expect(within(linkSection).getByRole('status')).toHaveTextContent(
      'Share text copied to clipboard.',
    );
    expect(
      within(linkSection).queryByText('Link copied to clipboard.'),
    ).not.toBeInTheDocument();
  });
});

describe('ShareKit download object URL cleanup timing', () => {
  test('Should revoke downloaded blob URLs only after the safe delay and clean pending timers on unmount', async () => {
    const api = shareApi(
      vi.fn<ConsoleApi['getSessionShare']>().mockResolvedValue(kit()),
    );
    const clicks: { download: string; href: string }[] = [];
    const clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function (this: HTMLAnchorElement) {
        clicks.push({ download: this.download, href: this.href });
      });
    onTestFinished(() => {
      clickSpy.mockRestore();
    });
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL');
    const view = render(<ShareKitHarness api={api} />);
    await screen.findByRole('heading', { name: 'Share link' });
    await screen.findByRole('img', { name: /QR code for default route/ });

    vi.useFakeTimers();
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Download PNG' }));
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(clicks).toHaveLength(1);
      expect(clicks[0]?.download).toBe(`qr-${SESSION_ID}.png`);
      const pngUrl = clicks[0]?.href;
      expect(revokeSpy).not.toHaveBeenCalledWith(pngUrl);
      act(() => {
        vi.advanceTimersByTime(SHARE_DOWNLOAD_URL_REVOKE_DELAY_MS - 1);
      });
      expect(revokeSpy).not.toHaveBeenCalledWith(pngUrl);
      act(() => {
        vi.advanceTimersByTime(1);
      });
      expect(revokeSpy).toHaveBeenCalledWith(pngUrl);

      fireEvent.click(screen.getByRole('button', { name: 'Download SVG' }));
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(clicks).toHaveLength(2);
      expect(clicks[1]?.download).toBe(`qr-${SESSION_ID}.svg`);
      const svgUrl = clicks[1]?.href;
      expect(revokeSpy).not.toHaveBeenCalledWith(svgUrl);

      view.unmount();
      expect(revokeSpy).toHaveBeenCalledWith(svgUrl);
      const revocationsAtUnmount = revokeSpy.mock.calls.filter(
        ([url]) => url === svgUrl,
      ).length;
      expect(revocationsAtUnmount).toBe(1);
      act(() => {
        vi.advanceTimersByTime(SHARE_DOWNLOAD_URL_REVOKE_DELAY_MS + 100);
      });
      expect(
        revokeSpy.mock.calls.filter(([url]) => url === svgUrl).length,
      ).toBe(1);
    } finally {
      vi.useRealTimers();
    }
  });
});
