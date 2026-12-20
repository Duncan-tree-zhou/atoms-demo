import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { seedMockSession } from '@/mocks/handlers';
import {
  dataExportCsvUrl,
  makeSession,
  makeSiteDataCollection,
  makeSiteDataRecord,
  SESSION_ID,
  worker,
} from '@/test/console-test-utils';
import { DataPanel, type DataPanelProps } from './DataPanel';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const session = makeSession({ id: SESSION_ID, title: 'CSV export app' });

function seedExportSession() {
  seedMockSession({
    session,
    data: {
      collections: [
        makeSiteDataCollection({
          name: 'contact',
          record_count: 1,
          size_bytes: 64,
        }),
        makeSiteDataCollection({
          name: 'submissions',
          record_count: 1,
          size_bytes: 96,
        }),
      ],
      records: [
        makeSiteDataRecord({
          collection: 'submissions',
          line: 1,
          id: 'row-1',
          submitted_at: '2026-12-19T08:00:00Z',
          data: { name: 'Ada', email: 'ada@example.com' },
        }),
        makeSiteDataRecord({
          collection: 'contact',
          line: 1,
          id: 'row-2',
          submitted_at: '2026-12-19T07:00:00Z',
          data: { name: 'Grace' },
        }),
      ],
    },
  });
}

const csvText =
  '\uFEFFcollection,id,submitted_at,name\r\nsubmissions,row-1,2026-12-19T08:00:00Z,Ada\r\n';

function csvResponse(
  filename: string | null = 'aether-11111111-all.csv',
): Response {
  const headers: Record<string, string> = {
    'Content-Type': 'text/csv; charset=utf-8',
  };
  if (filename !== null) {
    headers['Content-Disposition'] = `attachment; filename="${filename}"`;
  }
  return new HttpResponse(new TextEncoder().encode(csvText), {
    status: 200,
    headers,
  });
}

function spyDownloads() {
  const clicks: { download: string; href: string }[] = [];
  const createSpy = vi
    .spyOn(URL, 'createObjectURL')
    .mockReturnValue('blob:test-download');
  const revokeSpy = vi
    .spyOn(URL, 'revokeObjectURL')
    .mockImplementation(() => undefined);
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    clicks.push({
      download: this.download,
      href: this.getAttribute('href') ?? '',
    });
  });
  return { clicks, createSpy, revokeSpy };
}

function renderPanel(props: Partial<DataPanelProps> = {}) {
  return render(
    <div style={{ display: 'flex', height: '800px', width: '1000px' }}>
      <DataPanel sessionId={SESSION_ID} {...props} />
    </div>,
  );
}

beforeEach(async () => {
  await page.viewport(1280, 800);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Data tab CSV export', () => {
  test('Should export all collections or the selected collection with authenticated fetch, parsed filename, download and no navigation', async () => {
    seedExportSession();
    const requests: {
      url: string;
      credentials: RequestCredentials;
      accept: string | null;
    }[] = [];
    worker.use(
      http.get(dataExportCsvUrl(SESSION_ID), ({ request }) => {
        const url = new URL(request.url);
        const collection = url.searchParams.get('collection');
        const requestUrl = new URL(request.url);
        requests.push({
          url: `${requestUrl.pathname}${requestUrl.search}`,
          credentials: request.credentials,
          accept: request.headers.get('accept'),
        });
        return csvResponse(
          collection === null
            ? 'aether-11111111-all.csv'
            : `aether-11111111-${collection}.csv`,
        );
      }),
    );
    const { clicks, createSpy, revokeSpy } = spyDownloads();
    const user = userEvent.setup();
    const beforeLocation = `${window.location.pathname}${window.location.search}`;
    renderPanel();

    expect(await screen.findByText('Ada')).toBeInTheDocument();
    const exportButton = screen.getByRole('button', { name: 'Export CSV' });
    expect(exportButton).toBeEnabled();
    await user.click(exportButton);

    await waitFor(() => expect(clicks).toHaveLength(1));
    expect(requests).toHaveLength(1);
    expect(requests[0]?.url).toBe(dataExportCsvUrl(SESSION_ID));
    expect(requests[0]?.credentials).toBe('same-origin');
    expect(requests[0]?.accept).toBe('text/csv');
    expect(clicks[0]).toEqual({
      download: 'aether-11111111-all.csv',
      href: 'blob:test-download',
    });
    expect(createSpy).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll('a[download]')).toHaveLength(0);
    expect(`${window.location.pathname}${window.location.search}`).toBe(
      beforeLocation,
    );
    await waitFor(
      () => expect(revokeSpy).toHaveBeenCalledWith('blob:test-download'),
      { timeout: 2000 },
    );

    await user.selectOptions(
      screen.getByLabelText('Collection'),
      'submissions',
    );
    await waitFor(() =>
      expect(screen.getByLabelText('Collection')).toHaveValue('submissions'),
    );
    await waitFor(() =>
      expect(
        screen.getByText('1 matching record in submissions'),
      ).toBeInTheDocument(),
    );
    await user.click(screen.getByRole('button', { name: 'Export CSV' }));
    await waitFor(() => expect(clicks).toHaveLength(2));
    expect(requests).toHaveLength(2);
    expect(requests[1]?.url).toBe(
      `${dataExportCsvUrl(SESSION_ID)}?collection=submissions`,
    );
    expect(clicks[1]?.download).toBe('aether-11111111-submissions.csv');
    expect(`${window.location.pathname}${window.location.search}`).toBe(
      beforeLocation,
    );
  });

  test('Should parse filename*, sanitize unsafe filenames and fall back to the contract filename', async () => {
    seedExportSession();
    const headers: ((string | null) | null)[] = [
      "attachment; filename*=UTF-8''custom%20report.csv",
      'ATTACHMENT; FILENAME="../../evil path.csv"',
      null,
      'attachment',
    ];
    let call = 0;
    worker.use(
      http.get(dataExportCsvUrl(SESSION_ID), () => {
        const header = headers[call] ?? null;
        call += 1;
        if (header === null) return csvResponse(null);
        if (header === 'attachment') {
          return new HttpResponse(new TextEncoder().encode(csvText), {
            status: 200,
            headers: {
              'Content-Type': 'text/csv; charset=utf-8',
              'Content-Disposition': 'attachment',
            },
          });
        }
        return new HttpResponse(new TextEncoder().encode(csvText), {
          status: 200,
          headers: {
            'Content-Type': 'text/csv; charset=utf-8',
            'Content-Disposition': header,
          },
        });
      }),
    );
    const { clicks } = spyDownloads();
    const user = userEvent.setup();
    renderPanel();
    await screen.findByText('Ada');

    for (const expected of [
      'custom-report.csv',
      'evil-path.csv',
      'aether-11111111-all.csv',
      'aether-11111111-all.csv',
    ]) {
      const previous = clicks.length;
      await user.click(screen.getByRole('button', { name: 'Export CSV' }));
      await waitFor(() => expect(clicks).toHaveLength(previous + 1));
      expect(clicks[previous]?.download).toBe(expected);
      expect(clicks[previous]?.download).not.toContain('/');
      expect(clicks[previous]?.download).not.toContain('..');
    }

    await user.selectOptions(screen.getByLabelText('Collection'), 'contact');
    await waitFor(() =>
      expect(
        screen.getByText('1 matching record in contact'),
      ).toBeInTheDocument(),
    );
    const previous = clicks.length;
    await user.click(screen.getByRole('button', { name: 'Export CSV' }));
    await waitFor(() => expect(clicks).toHaveLength(previous + 1));
    expect(clicks[previous]?.download).toBe('aether-11111111-contact.csv');
  });

  test('Should show busy/disabled state and prevent duplicate clicks while downloading', async () => {
    seedExportSession();
    const release = deferred<Response>();
    let calls = 0;
    worker.use(
      http.get(dataExportCsvUrl(SESSION_ID), () => {
        calls += 1;
        return release.promise;
      }),
    );
    const { clicks } = spyDownloads();
    const user = userEvent.setup();
    renderPanel();
    await screen.findByText('Ada');

    await user.click(screen.getByRole('button', { name: 'Export CSV' }));
    const busyButton = screen.getByRole('button', { name: 'Exporting…' });
    expect(busyButton).toBeDisabled();
    expect(busyButton).toHaveAttribute('aria-busy', 'true');
    await waitFor(() => expect(calls).toBe(1));
    expect(clicks).toHaveLength(0);

    busyButton.click();
    busyButton.click();
    expect(calls).toBe(1);
    expect(clicks).toHaveLength(0);

    release.resolve(csvResponse('aether-11111111-all.csv'));
    expect(
      await screen.findByRole('button', { name: 'Export CSV' }),
    ).toBeEnabled();
    await waitFor(() => expect(clicks).toHaveLength(1));
    expect(calls).toBe(1);
  });

  test('Should show an inline alert with Retry that preserves the selected collection after a 500', async () => {
    seedExportSession();
    const urls: string[] = [];
    let call = 0;
    worker.use(
      http.get(dataExportCsvUrl(SESSION_ID), ({ request }) => {
        call += 1;
        const requestUrl = new URL(request.url);
        urls.push(`${requestUrl.pathname}${requestUrl.search}`);
        if (call === 1) {
          return HttpResponse.json(
            {
              error: {
                code: 'internal_error',
                message: 'Export failed.',
              },
            },
            { status: 500 },
          );
        }
        return csvResponse('aether-11111111-contact.csv');
      }),
    );
    const { clicks } = spyDownloads();
    const user = userEvent.setup();
    renderPanel();
    await screen.findByText('Ada');
    await user.selectOptions(screen.getByLabelText('Collection'), 'contact');
    await waitFor(() =>
      expect(
        screen.getByText('1 matching record in contact'),
      ).toBeInTheDocument(),
    );

    await user.click(screen.getByRole('button', { name: 'Export CSV' }));
    expect(await screen.findByText('Could not export CSV')).toBeInTheDocument();
    const alert = screen.getByRole('alert');
    expect(
      within(alert).getByText(
        'The Aether server hit an unexpected error. Please try again.',
      ),
    ).toBeInTheDocument();
    expect(clicks).toHaveLength(0);
    expect(screen.getByLabelText('Collection')).toHaveValue('contact');

    await user.click(screen.getByRole('button', { name: 'Retry CSV export' }));
    await waitFor(() => expect(clicks).toHaveLength(1));
    expect(urls).toHaveLength(2);
    expect(urls[0]).toBe(`${dataExportCsvUrl(SESSION_ID)}?collection=contact`);
    expect(urls[1]).toBe(`${dataExportCsvUrl(SESSION_ID)}?collection=contact`);
    expect(clicks[0]?.download).toBe('aether-11111111-contact.csv');
    expect(screen.queryByText('Could not export CSV')).not.toBeInTheDocument();
  });

  test('Should surface 400, 404 and network failures with Retry and ignore 401 without error text', async () => {
    seedExportSession();
    const cases: {
      response: () => Response;
      expectedMessage: string;
    }[] = [
      {
        response: () =>
          HttpResponse.json(
            { error: { code: 'invalid_request', message: 'Bad request.' } },
            { status: 400 },
          ),
        expectedMessage:
          'The request was not valid. Check your input and try again.',
      },
      {
        response: () =>
          HttpResponse.json(
            {
              error: { code: 'session_not_found', message: 'Not found.' },
            },
            { status: 404 },
          ),
        expectedMessage:
          'This session no longer exists. Start a new session to continue.',
      },
      {
        response: () => HttpResponse.error(),
        expectedMessage:
          'Could not reach the Aether server. Check your connection and try again.',
      },
    ];
    const user = userEvent.setup();
    for (const testCase of cases) {
      worker.use(
        http.get(dataExportCsvUrl(SESSION_ID), () => testCase.response()),
      );
      const { unmount } = renderPanel();
      await screen.findByText('Ada');
      const exportButton = screen.getByRole('button', { name: 'Export CSV' });
      await user.click(exportButton);
      expect(
        await screen.findByText('Could not export CSV'),
      ).toBeInTheDocument();
      expect(screen.getByText(testCase.expectedMessage)).toBeInTheDocument();
      expect(
        screen.getByRole('button', { name: 'Retry CSV export' }),
      ).toBeEnabled();
      expect(screen.getByRole('table')).toBeInTheDocument();
      unmount();
    }

    worker.use(
      http.get(dataExportCsvUrl(SESSION_ID), () =>
        HttpResponse.json(
          {
            error: {
              code: 'not_authenticated',
              message: 'Authentication required.',
            },
          },
          { status: 401 },
        ),
      ),
    );
    const { clicks } = spyDownloads();
    const { unmount } = renderPanel();
    await screen.findByText('Ada');
    await user.click(screen.getByRole('button', { name: 'Export CSV' }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Export CSV' })).toBeEnabled(),
    );
    expect(screen.queryByText('Could not export CSV')).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    expect(clicks).toHaveLength(0);
    unmount();
  });

  test('Should clear the CSV export error and Retry when the collection filter changes', async () => {
    seedExportSession();
    worker.use(
      http.get(dataExportCsvUrl(SESSION_ID), () =>
        HttpResponse.json(
          {
            error: { code: 'internal_error', message: 'Export failed.' },
          },
          { status: 500 },
        ),
      ),
    );
    spyDownloads();
    const user = userEvent.setup();
    renderPanel();
    await screen.findByText('Ada');
    await user.selectOptions(screen.getByLabelText('Collection'), 'contact');
    await waitFor(() =>
      expect(
        screen.getByText('1 matching record in contact'),
      ).toBeInTheDocument(),
    );
    await user.click(screen.getByRole('button', { name: 'Export CSV' }));
    expect(await screen.findByText('Could not export CSV')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Retry CSV export' }),
    ).toBeInTheDocument();

    await user.selectOptions(
      screen.getByLabelText('Collection'),
      'submissions',
    );
    await waitFor(() =>
      expect(
        screen.queryByText('Could not export CSV'),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByRole('button', { name: 'Retry CSV export' }),
    ).not.toBeInTheDocument();
    expect(screen.getByLabelText('Collection')).toHaveValue('submissions');
  });

  test('Should revoke the download object URL after a short delay or on unmount cleanup', async () => {
    seedExportSession();
    worker.use(
      http.get(dataExportCsvUrl(SESSION_ID), () =>
        csvResponse('aether-11111111-all.csv'),
      ),
    );
    const { clicks, revokeSpy } = spyDownloads();
    const user = userEvent.setup();
    const { unmount } = renderPanel();
    await screen.findByText('Ada');
    await user.click(screen.getByRole('button', { name: 'Export CSV' }));
    await waitFor(() => expect(clicks).toHaveLength(1));
    expect(revokeSpy).not.toHaveBeenCalled();

    unmount();
    expect(revokeSpy).toHaveBeenCalledWith('blob:test-download');
    await new Promise((resolve) => setTimeout(resolve, 850));
    expect(revokeSpy).toHaveBeenCalledTimes(1);
  });

  test('Should remain usable at mobile width without horizontal page overflow', async () => {
    await page.viewport(390, 844);
    seedExportSession();
    const { clicks } = spyDownloads();
    const user = userEvent.setup();
    render(
      <div style={{ display: 'flex', height: '800px', width: '100%' }}>
        <DataPanel sessionId={SESSION_ID} />
      </div>,
    );
    expect(await screen.findByText('Ada')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    const exportButton = screen.getByRole('button', { name: 'Export CSV' });
    expect(exportButton).toBeVisible();
    const panel = screen.getByRole('region', { name: 'Website data' });
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    expect(panel.scrollWidth).toBeLessThanOrEqual(panel.clientWidth + 1);

    await user.click(exportButton);
    await waitFor(() => expect(clicks).toHaveLength(1));
    expect(clicks[0]?.download).toBe('aether-11111111-all.csv');
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });
});
