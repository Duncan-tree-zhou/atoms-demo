import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@/UI/Layout/global.css';
import {
  makeSessionNotifications,
  makeSiteDataCollection,
  makeSiteDataRecord,
  makeSiteDataResponse,
  makeSiteDataStatsCollection,
  makeSiteDataStatsResponse,
  OTHER_SESSION_ID,
  SESSION_ID,
} from '@/test/console-test-utils';
import { type ConsoleApi, consoleApi } from '../api';
import { ConsoleApiError } from '../errors';
import type { SiteDataResponse, SiteDataStatsResponse } from '../types';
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

const sampleData = makeSiteDataResponse({
  collections: [
    makeSiteDataCollection({
      name: 'submissions',
      record_count: 2,
      size_bytes: 2048,
    }),
    makeSiteDataCollection({
      name: 'contact',
      record_count: 1,
      size_bytes: 512,
    }),
  ],
  records: [
    makeSiteDataRecord({
      id: 'record-home',
      line: 2,
      submitted_at: '2026-12-19T08:02:00Z',
      data: { name: 'Ada' },
    }),
    makeSiteDataRecord({
      id: 'record-contact',
      collection: 'contact',
      line: 1,
      submitted_at: '2026-12-19T08:01:00Z',
      data: { name: 'Grace' },
    }),
  ],
  total_records: 2,
  truncated: false,
});

const sampleStats = makeSiteDataStatsResponse({
  session_id: SESSION_ID,
  total_records: 12,
  total_last_24h: 3,
  total_last_7d: 10,
  last_submitted_at: '2026-12-20T11:59:00Z',
  collections: [
    makeSiteDataStatsCollection({
      name: 'contact',
      record_count: 5,
      size_bytes: 1024,
      last_submitted_at: '2026-12-19T09:00:00Z',
      last_24h: 0,
      last_7d: 4,
    }),
    makeSiteDataStatsCollection({
      name: 'submissions',
      record_count: 7,
      size_bytes: 2048,
      last_submitted_at: '2026-12-20T11:59:00Z',
      last_24h: 3,
      last_7d: 6,
    }),
  ],
});

function mockApi(overrides: Partial<ConsoleApi> = {}): ConsoleApi {
  return {
    ...consoleApi,
    getSessionData: vi.fn(async () => sampleData),
    getSessionDataStats: vi.fn(async () => sampleStats),
    getSessionNotifications: vi.fn(async () =>
      makeSessionNotifications({ session_id: SESSION_ID }),
    ),
    ...overrides,
  };
}

function renderPanel(props: Partial<DataPanelProps> = {}) {
  const onSessionDeleted = props.onSessionDeleted ?? vi.fn();
  const result = render(
    <div style={{ display: 'flex', height: '800px', width: '1000px' }}>
      <DataPanel
        sessionId={SESSION_ID}
        {...props}
        onSessionDeleted={onSessionDeleted}
      />
    </div>,
  );
  return { ...result, onSessionDeleted };
}

function setDocumentVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', {
    configurable: true,
    get: () => state,
  });
  document.dispatchEvent(new Event('visibilitychange'));
}

const originalVisibility = Object.getOwnPropertyDescriptor(
  Document.prototype,
  'visibilityState',
);

beforeEach(() => {
  vi.stubGlobal(
    'matchMedia',
    vi.fn(() => ({
      matches: true,
      media: '(min-width: 768px)',
      onchange: null,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      addListener: () => undefined,
      removeListener: () => undefined,
      dispatchEvent: () => true,
    })),
  );
});

afterEach(() => {
  vi.useRealTimers();
  if (originalVisibility) {
    Object.defineProperty(document, 'visibilityState', originalVisibility);
  } else {
    Reflect.deleteProperty(document, 'visibilityState');
  }
});

describe('Data tab submission statistics', () => {
  test('Should load data and stats together, then render summary values, collections and no live region', async () => {
    const dataRequest = deferred<SiteDataResponse>();
    const statsRequest = deferred<SiteDataStatsResponse>();
    const getSessionData = vi.fn<ConsoleApi['getSessionData']>(
      () => dataRequest.promise,
    );
    const getSessionDataStats = vi.fn<ConsoleApi['getSessionDataStats']>(
      () => statsRequest.promise,
    );
    renderPanel({ api: mockApi({ getSessionData, getSessionDataStats }) });

    expect(screen.getByText('Loading website data…')).toBeInTheDocument();
    expect(
      screen.getByText('Loading submission statistics…'),
    ).toBeInTheDocument();
    expect(getSessionData).toHaveBeenCalledTimes(1);
    expect(getSessionDataStats).toHaveBeenCalledTimes(1);
    expect(getSessionDataStats.mock.calls[0]?.[0]).toBe(SESSION_ID);
    expect(getSessionDataStats.mock.calls[0]?.[1]).toBeInstanceOf(AbortSignal);

    await act(async () => {
      dataRequest.resolve(sampleData);
    });
    expect(await screen.findByText('Ada')).toBeInTheDocument();
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(
      screen.getByText('Loading submission statistics…'),
    ).toBeInTheDocument();

    await act(async () => {
      statsRequest.resolve(sampleStats);
    });

    const statsRegion = await screen.findByRole('region', {
      name: 'Submission statistics',
    });
    expect(
      within(statsRegion).getByRole('heading', {
        name: 'Submission statistics',
      }),
    ).toBeInTheDocument();
    expect(
      within(statsRegion).getByText('Total submissions'),
    ).toBeInTheDocument();
    expect(within(statsRegion).getByText('12')).toBeInTheDocument();
    expect(within(statsRegion).getByText('Last 24 hours')).toBeInTheDocument();
    expect(within(statsRegion).getByText('Last 7 days')).toBeInTheDocument();
    expect(within(statsRegion).getByText('10')).toBeInTheDocument();
    expect(
      within(statsRegion).getAllByText('2026-12-20 11:59:00 UTC').length,
    ).toBeGreaterThanOrEqual(1);
    expect(
      within(statsRegion).getByRole('list', {
        name: 'Collection statistics',
      }),
    ).toBeInTheDocument();
    expect(within(statsRegion).getByText('contact')).toBeInTheDocument();
    expect(within(statsRegion).getByText('5 records')).toBeInTheDocument();
    expect(within(statsRegion).getByText('submissions')).toBeInTheDocument();
    expect(within(statsRegion).getByText('7 records')).toBeInTheDocument();
    expect(within(statsRegion).getByText('1.0 KB')).toBeInTheDocument();
    expect(within(statsRegion).getByText('2.0 KB')).toBeInTheDocument();
    expect(statsRegion.querySelector('[aria-live]')).toBeNull();
    expect(statsRegion).not.toHaveAttribute('aria-live');
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(
      screen.queryByText('Loading submission statistics…'),
    ).not.toBeInTheDocument();
  });

  test('Should render zeros and No submissions yet, update with manual refresh without stealing focus', async () => {
    const user = userEvent.setup();
    const zeros = makeSiteDataStatsResponse({
      session_id: SESSION_ID,
      total_records: 0,
      total_last_24h: 0,
      total_last_7d: 0,
      last_submitted_at: null,
      collections: [],
    });
    const getSessionData = vi.fn<ConsoleApi['getSessionData']>(
      async () => sampleData,
    );
    const getSessionDataStats = vi
      .fn<ConsoleApi['getSessionDataStats']>()
      .mockResolvedValueOnce(zeros)
      .mockResolvedValueOnce({
        ...sampleStats,
        last_submitted_at: null,
        collections: [
          makeSiteDataStatsCollection({
            name: 'empty',
            record_count: 0,
            size_bytes: 0,
            last_submitted_at: null,
            last_24h: 0,
            last_7d: 0,
          }),
          ...sampleStats.collections,
        ],
      });
    renderPanel({
      api: mockApi({ getSessionData, getSessionDataStats }),
    });

    const statsRegion = await screen.findByRole('region', {
      name: 'Submission statistics',
    });
    expect(
      within(statsRegion).getAllByText('Total submissions').length,
    ).toBeGreaterThan(0);
    expect(within(statsRegion).getAllByText('0').length).toBeGreaterThanOrEqual(
      3,
    );
    expect(
      within(statsRegion).getByText('No submissions yet'),
    ).toBeInTheDocument();
    expect(
      within(statsRegion).queryByRole('list', {
        name: 'Collection statistics',
      }),
    ).not.toBeInTheDocument();
    expect(statsRegion.textContent).not.toMatch(/NaN|Infinity|-\d/);

    const refresh = screen.getByRole('button', { name: 'Refresh' });
    refresh.focus();
    await user.click(refresh);
    await waitFor(() => expect(getSessionDataStats).toHaveBeenCalledTimes(2));
    expect(getSessionData).toHaveBeenCalledTimes(2);
    await waitFor(() =>
      expect(within(statsRegion).getByText('12')).toBeInTheDocument(),
    );
    expect(
      within(statsRegion).getAllByText('No submissions yet').length,
    ).toBeGreaterThanOrEqual(1);
    expect(within(statsRegion).getByText('empty')).toBeInTheDocument();
    expect(within(statsRegion).getByText('0 records')).toBeInTheDocument();
    expect(document.activeElement).toBe(refresh);
    expect(statsRegion.querySelector('[aria-live]')).toBeNull();
  });

  test('Should isolate stats failures, keep records visible and retry only stats', async () => {
    const user = userEvent.setup();
    const getSessionData = vi.fn<ConsoleApi['getSessionData']>(
      async () => sampleData,
    );
    const getSessionDataStats = vi
      .fn<ConsoleApi['getSessionDataStats']>()
      .mockRejectedValueOnce(
        new ConsoleApiError('internal_error', 'Stats server error.', 500),
      )
      .mockResolvedValueOnce(sampleStats);
    const { onSessionDeleted } = renderPanel({
      api: mockApi({ getSessionData, getSessionDataStats }),
    });

    expect(await screen.findByText('Ada')).toBeInTheDocument();
    const statsRegion = await screen.findByRole('region', {
      name: 'Submission statistics',
    });
    expect(
      await within(statsRegion).findByText('Submission statistics unavailable'),
    ).toBeInTheDocument();
    expect(
      within(statsRegion).getByText('Stats server error.'),
    ).toBeInTheDocument();
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(
      screen.queryByText('Could not load website data'),
    ).not.toBeInTheDocument();
    expect(onSessionDeleted).not.toHaveBeenCalled();

    await user.click(
      within(statsRegion).getByRole('button', {
        name: 'Retry submission statistics',
      }),
    );
    expect(
      await within(statsRegion).findByText('Total submissions'),
    ).toBeInTheDocument();
    expect(within(statsRegion).getByText('12')).toBeInTheDocument();
    expect(getSessionData).toHaveBeenCalledTimes(1);
    expect(getSessionDataStats).toHaveBeenCalledTimes(2);
    expect(within(statsRegion).queryByRole('alert')).not.toBeInTheDocument();
  });

  test('Should keep last good stats during a failed refresh with compact Retry and recover', async () => {
    const user = userEvent.setup();
    const getSessionData = vi.fn<ConsoleApi['getSessionData']>(
      async () => sampleData,
    );
    const getSessionDataStats = vi
      .fn<ConsoleApi['getSessionDataStats']>()
      .mockResolvedValueOnce(sampleStats)
      .mockRejectedValueOnce(
        new ConsoleApiError('internal_error', 'Refresh stats failed.', 500),
      )
      .mockResolvedValueOnce({
        ...sampleStats,
        total_records: 99,
        total_last_24h: 4,
      });
    renderPanel({
      api: mockApi({ getSessionData, getSessionDataStats }),
    });
    const statsRegion = await screen.findByRole('region', {
      name: 'Submission statistics',
    });
    expect(within(statsRegion).getByText('12')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(
      await within(statsRegion).findByText(
        'Could not refresh submission statistics',
      ),
    ).toBeInTheDocument();
    expect(
      within(statsRegion).getByText('Refresh stats failed.'),
    ).toBeInTheDocument();
    expect(within(statsRegion).getByText('12')).toBeInTheDocument();
    expect(screen.getByText('Ada')).toBeInTheDocument();

    const dataCallsAfterRefresh = getSessionData.mock.calls.length;
    await user.click(
      within(statsRegion).getByRole('button', {
        name: 'Retry submission statistics',
      }),
    );
    await waitFor(() =>
      expect(within(statsRegion).getByText('99')).toBeInTheDocument(),
    );
    expect(getSessionData).toHaveBeenCalledTimes(dataCallsAfterRefresh);
    expect(within(statsRegion).queryByRole('alert')).not.toBeInTheDocument();
  });

  test('Should treat a stats 404 as an isolated stats failure until data confirms deletion', async () => {
    const user = userEvent.setup();
    const userEvents = userEvent.setup();
    void user;
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockResolvedValueOnce(sampleData)
      .mockRejectedValueOnce(
        new ConsoleApiError(
          'session_not_found',
          'This session no longer exists. Start a new session to continue.',
          404,
        ),
      );
    const getSessionDataStats = vi
      .fn<ConsoleApi['getSessionDataStats']>()
      .mockRejectedValueOnce(
        new ConsoleApiError(
          'session_not_found',
          'This session no longer exists. Start a new session to continue.',
          404,
        ),
      )
      .mockResolvedValueOnce(sampleStats);
    const { onSessionDeleted } = renderPanel({
      api: mockApi({ getSessionData, getSessionDataStats }),
    });
    expect(await screen.findByText('Ada')).toBeInTheDocument();
    const statsRegion = await screen.findByRole('region', {
      name: 'Submission statistics',
    });
    expect(
      await within(statsRegion).findByText('Submission statistics unavailable'),
    ).toBeInTheDocument();
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(onSessionDeleted).not.toHaveBeenCalled();

    await userEvents.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByText('Session deleted')).toBeInTheDocument();
    expect(onSessionDeleted).toHaveBeenCalledWith(SESSION_ID);
    expect(
      screen.queryByRole('region', { name: 'Submission statistics' }),
    ).not.toBeInTheDocument();
  });

  test('Should auto-refresh data and stats every 5s, pause when hidden, resume visible and not announce ticks', async () => {
    vi.useFakeTimers({
      toFake: ['Date', 'setInterval', 'clearInterval'],
    });
    vi.setSystemTime(new Date('2026-12-19T08:15:00Z'));
    let dataCalls = 0;
    let statsCalls = 0;
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockImplementation(async () => {
        dataCalls += 1;
        return makeSiteDataResponse({
          collections: sampleData.collections,
          records: [
            makeSiteDataRecord({
              id: `poll-${dataCalls}`,
              submitted_at: '2026-12-19T08:15:00Z',
              data: { name: `Poll ${dataCalls}` },
            }),
          ],
          total_records: 1,
          truncated: false,
        });
      });
    const getSessionDataStats = vi
      .fn<ConsoleApi['getSessionDataStats']>()
      .mockImplementation(async () => {
        statsCalls += 1;
        return {
          ...sampleStats,
          total_records: statsCalls,
          total_last_24h: statsCalls,
          total_last_7d: statsCalls,
          last_submitted_at: '2026-12-19T08:15:00Z',
          collections: [
            makeSiteDataStatsCollection({
              name: 'submissions',
              record_count: statsCalls,
              last_submitted_at: '2026-12-19T08:15:00Z',
              last_24h: statsCalls,
              last_7d: statsCalls,
            }),
          ],
        };
      });
    renderPanel({ api: mockApi({ getSessionData, getSessionDataStats }) });
    expect(await screen.findByText('Poll 1')).toBeInTheDocument();
    const statsRegion = await screen.findByRole('region', {
      name: 'Submission statistics',
    });
    expect(within(statsRegion).getAllByText('1').length).toBeGreaterThanOrEqual(
      1,
    );

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Poll 2')).toBeInTheDocument();
    expect(dataCalls).toBe(2);
    expect(statsCalls).toBe(2);
    expect(within(statsRegion).getAllByText('2').length).toBeGreaterThanOrEqual(
      1,
    );

    await act(async () => {
      setDocumentVisibility('hidden');
    });
    expect(
      screen.getByText('Auto-refresh paused while hidden'),
    ).toBeInTheDocument();
    await act(async () => {
      vi.advanceTimersByTime(15_000);
    });
    expect(dataCalls).toBe(2);
    expect(statsCalls).toBe(2);

    await act(async () => {
      setDocumentVisibility('visible');
    });
    expect(await screen.findByText('Poll 3')).toBeInTheDocument();
    expect(dataCalls).toBe(3);
    expect(statsCalls).toBe(3);
    expect(screen.getByText('Refreshes every 5s')).toBeInTheDocument();
    expect(statsRegion.querySelector('[aria-live]')).toBeNull();
  });

  test('Should abort in-flight data/stats on session switch and unmount, ignoring stale stats', async () => {
    const user = userEvent.setup();
    const dataRequests: {
      id: string;
      signal?: AbortSignal;
      request: ReturnType<typeof deferred<SiteDataResponse>>;
    }[] = [];
    const statsRequests: {
      id: string;
      signal?: AbortSignal;
      request: ReturnType<typeof deferred<SiteDataStatsResponse>>;
    }[] = [];
    const getSessionData = vi.fn<ConsoleApi['getSessionData']>(
      (id, options) => {
        const request = deferred<SiteDataResponse>();
        dataRequests.push({ id, signal: options?.signal, request });
        return request.promise;
      },
    );
    const getSessionDataStats = vi.fn<ConsoleApi['getSessionDataStats']>(
      (id, signal) => {
        const request = deferred<SiteDataStatsResponse>();
        statsRequests.push({ id, signal, request });
        return request.promise;
      },
    );
    const api = mockApi({ getSessionData, getSessionDataStats });
    const { rerender, unmount } = renderPanel({ api });
    expect(dataRequests).toHaveLength(1);
    expect(statsRequests).toHaveLength(1);
    expect(statsRequests[0]?.signal?.aborted).toBe(false);

    rerender(
      <div style={{ display: 'flex', height: '800px', width: '1000px' }}>
        <DataPanel api={api} sessionId={OTHER_SESSION_ID} />
      </div>,
    );
    expect(dataRequests[0]?.signal?.aborted).toBe(true);
    expect(statsRequests[0]?.signal?.aborted).toBe(true);
    expect(dataRequests).toHaveLength(2);
    expect(statsRequests).toHaveLength(2);
    expect(dataRequests[1]?.id).toBe(OTHER_SESSION_ID);
    expect(statsRequests[1]?.id).toBe(OTHER_SESSION_ID);

    await act(async () => {
      dataRequests[1]?.request.resolve(sampleData);
      statsRequests[1]?.request.resolve({
        ...sampleStats,
        session_id: OTHER_SESSION_ID,
        total_records: 2,
      });
    });
    expect(await screen.findByText('Ada')).toBeInTheDocument();
    expect(
      await within(
        screen.getByRole('region', { name: 'Submission statistics' }),
      ).findByText('2'),
    ).toBeInTheDocument();

    // A late response from the previous session must be ignored.
    await act(async () => {
      dataRequests[0]?.request.resolve(sampleData);
      statsRequests[0]?.request.resolve({
        ...sampleStats,
        total_records: 777,
      });
    });
    expect(screen.queryByText('777')).not.toBeInTheDocument();
    expect(screen.getByText('2')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(dataRequests).toHaveLength(3);
    expect(statsRequests).toHaveLength(3);
    expect(dataRequests[2]?.signal?.aborted).toBe(false);
    expect(statsRequests[2]?.signal?.aborted).toBe(false);

    unmount();
    expect(dataRequests[2]?.signal?.aborted).toBe(true);
    expect(statsRequests[2]?.signal?.aborted).toBe(true);
  });

  test('Should stop auto-refresh, clear stats and notify deletion when data returns 404', async () => {
    vi.useFakeTimers({
      toFake: ['Date', 'setInterval', 'clearInterval'],
    });
    vi.setSystemTime(new Date('2026-12-19T08:25:00Z'));
    let dataCalls = 0;
    let statsCalls = 0;
    const onSessionDeleted = vi.fn();
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockImplementation(async () => {
        dataCalls += 1;
        if (dataCalls === 1) return sampleData;
        throw new ConsoleApiError(
          'session_not_found',
          'This session no longer exists. Start a new session to continue.',
          404,
        );
      });
    const getSessionDataStats = vi
      .fn<ConsoleApi['getSessionDataStats']>()
      .mockImplementation(async () => {
        statsCalls += 1;
        return sampleStats;
      });
    renderPanel({
      api: mockApi({ getSessionData, getSessionDataStats }),
      onSessionDeleted,
    });
    expect(await screen.findByText('Ada')).toBeInTheDocument();
    expect(
      await screen.findByRole('region', { name: 'Submission statistics' }),
    ).toBeInTheDocument();
    expect(statsCalls).toBe(1);

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Session deleted')).toBeInTheDocument();
    expect(
      screen.queryByRole('region', { name: 'Submission statistics' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Ada')).not.toBeInTheDocument();
    expect(screen.getByText('Auto-refresh stopped')).toBeInTheDocument();
    expect(onSessionDeleted).toHaveBeenCalledWith(SESSION_ID);
    expect(onSessionDeleted).toHaveBeenCalledTimes(1);

    const statsAfterDelete = statsCalls;
    await act(async () => {
      vi.advanceTimersByTime(20_000);
    });
    expect(dataCalls).toBe(2);
    expect(statsCalls).toBe(statsAfterDelete);
    expect(onSessionDeleted).toHaveBeenCalledTimes(1);
  });

  test('Should not abort or restart an in-flight slow stats request on 5s data auto-refresh ticks', async () => {
    vi.useFakeTimers({
      toFake: ['Date', 'setInterval', 'clearInterval'],
    });
    vi.setSystemTime(new Date('2026-12-19T08:30:00Z'));
    let dataCalls = 0;
    const statsRequests: ReturnType<typeof deferred<SiteDataStatsResponse>>[] =
      [];
    const statsSignals: (AbortSignal | undefined)[] = [];
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockImplementation(async () => {
        dataCalls += 1;
        return makeSiteDataResponse({
          collections: sampleData.collections,
          records: [
            makeSiteDataRecord({
              id: `slow-${dataCalls}`,
              submitted_at: '2026-12-19T08:30:00Z',
              data: { name: `Poll ${dataCalls}` },
            }),
          ],
          total_records: 1,
          truncated: false,
        });
      });
    const getSessionDataStats = vi.fn<ConsoleApi['getSessionDataStats']>(
      (_id, signal) => {
        statsSignals.push(signal);
        const request = deferred<SiteDataStatsResponse>();
        statsRequests.push(request);
        return request.promise;
      },
    );
    renderPanel({
      api: mockApi({ getSessionData, getSessionDataStats }),
    });

    expect(await screen.findByText('Poll 1')).toBeInTheDocument();
    expect(
      screen.getByText('Loading submission statistics…'),
    ).toBeInTheDocument();
    expect(getSessionDataStats).toHaveBeenCalledTimes(1);
    expect(statsRequests).toHaveLength(1);
    expect(statsSignals[0]?.aborted).toBe(false);

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Poll 2')).toBeInTheDocument();
    expect(dataCalls).toBe(2);
    expect(
      screen.getByText('Loading submission statistics…'),
    ).toBeInTheDocument();
    expect(getSessionDataStats).toHaveBeenCalledTimes(1);
    expect(statsRequests).toHaveLength(1);
    expect(statsSignals[0]?.aborted).toBe(false);

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Poll 3')).toBeInTheDocument();
    expect(dataCalls).toBe(3);
    expect(getSessionDataStats).toHaveBeenCalledTimes(1);
    expect(statsRequests).toHaveLength(1);
    expect(statsSignals[0]?.aborted).toBe(false);

    await act(async () => {
      statsRequests[0]?.resolve(sampleStats);
    });
    const statsRegion = await screen.findByRole('region', {
      name: 'Submission statistics',
    });
    expect(within(statsRegion).getByText('12')).toBeInTheDocument();
    expect(
      screen.queryByText('Loading submission statistics…'),
    ).not.toBeInTheDocument();

    // Once settled, the next auto tick refreshes both data and stats again.
    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Poll 4')).toBeInTheDocument();
    expect(dataCalls).toBe(4);
    expect(getSessionDataStats).toHaveBeenCalledTimes(2);
    expect(statsRequests).toHaveLength(2);
    expect(statsSignals[1]?.aborted).toBe(false);
  });

  test('Should still abort and restart in-flight stats when document visibility returns', async () => {
    const statsRequests: ReturnType<typeof deferred<SiteDataStatsResponse>>[] =
      [];
    const statsSignals: (AbortSignal | undefined)[] = [];
    const getSessionData = vi.fn<ConsoleApi['getSessionData']>(
      async () => sampleData,
    );
    const getSessionDataStats = vi.fn<ConsoleApi['getSessionDataStats']>(
      (_id, signal) => {
        statsSignals.push(signal);
        const request = deferred<SiteDataStatsResponse>();
        statsRequests.push(request);
        return request.promise;
      },
    );
    renderPanel({
      api: mockApi({ getSessionData, getSessionDataStats }),
    });
    expect(await screen.findByText('Ada')).toBeInTheDocument();
    expect(statsRequests).toHaveLength(1);
    expect(statsSignals[0]?.aborted).toBe(false);

    await act(async () => {
      setDocumentVisibility('hidden');
    });
    expect(statsSignals[0]?.aborted).toBe(false);
    await act(async () => {
      setDocumentVisibility('visible');
    });

    expect(statsRequests).toHaveLength(2);
    expect(statsSignals[0]?.aborted).toBe(true);
    expect(statsSignals[1]?.aborted).toBe(false);

    await act(async () => {
      statsRequests[0]?.resolve({ ...sampleStats, total_records: 777 });
    });
    expect(screen.queryByText('777')).not.toBeInTheDocument();

    await act(async () => {
      statsRequests[1]?.resolve(sampleStats);
    });
    const statsRegion = await screen.findByRole('region', {
      name: 'Submission statistics',
    });
    expect(within(statsRegion).getByText('12')).toBeInTheDocument();
  });
});
