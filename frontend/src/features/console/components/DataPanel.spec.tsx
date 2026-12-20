import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@/UI/Layout/global.css';
import { seedMockSession } from '@/mocks/handlers';
import {
  makeSession,
  makeSiteDataCollection,
  makeSiteDataRecord,
  makeSiteDataResponse,
  makeSiteDataStatsResponse,
  SESSION_ID,
} from '@/test/console-test-utils';
import { type ConsoleApi, consoleApi } from '../api';
import { ConsoleApiError } from '../errors';
import type { SiteDataResponse } from '../types';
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

function mockApi(
  getSessionData: ConsoleApi['getSessionData'],
  overrides: Partial<ConsoleApi> = {},
): ConsoleApi {
  return {
    ...consoleApi,
    getSessionData,
    getSessionDataStats: vi.fn(async () =>
      makeSiteDataStatsResponse({ session_id: SESSION_ID }),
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

function stubMatchMedia(initialMatches: boolean) {
  const listeners = new Set<() => void>();
  let matches = initialMatches;
  const mediaQueryList = {
    get matches() {
      return matches;
    },
    media: '(min-width: 768px)',
    onchange: null,
    addEventListener: (_type: string, listener: () => void) => {
      listeners.add(listener);
    },
    removeEventListener: (_type: string, listener: () => void) => {
      listeners.delete(listener);
    },
    addListener: (listener: () => void) => {
      listeners.add(listener);
    },
    removeListener: (listener: () => void) => {
      listeners.delete(listener);
    },
    dispatchEvent: () => true,
  };
  vi.stubGlobal(
    'matchMedia',
    vi.fn((_query: string) => mediaQueryList),
  );
  return (next: boolean) => {
    matches = next;
    for (const listener of [...listeners]) listener();
  };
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
  stubMatchMedia(true);
});

afterEach(() => {
  vi.useRealTimers();
  if (originalVisibility) {
    Object.defineProperty(document, 'visibilityState', originalVisibility);
  } else {
    Reflect.deleteProperty(document, 'visibilityState');
  }
});

const collections = [
  makeSiteDataCollection({
    name: 'submissions',
    record_count: 2,
    size_bytes: 2048,
    updated_at: '2026-12-19T08:00:00Z',
  }),
  makeSiteDataCollection({
    name: 'contact',
    record_count: 1,
    size_bytes: 512,
    updated_at: '2026-12-19T08:01:00Z',
  }),
];

const homeRecord = makeSiteDataRecord({
  collection: 'submissions',
  line: 3,
  id: 'record-home',
  submitted_at: '2026-12-19T08:02:00Z',
  data: {
    name: 'Ada',
    email: 'ada@example.com',
    message: 'Hello there',
    profile: { city: 'Paris', tags: ['a', 'b'] },
    source: 'landing',
    region: 'EU',
    plan: 'pro',
    notes: 'short note',
    extra9: 'ninth key',
  },
});

const contactRecord = makeSiteDataRecord({
  collection: 'contact',
  line: 1,
  id: 'record-contact',
  submitted_at: '2026-12-19T08:01:00Z',
  data: { name: 'Grace', email: 'grace@example.com', topic: 'sales' },
});

const sampleData = makeSiteDataResponse({
  collections,
  records: [homeRecord, contactRecord],
  total_records: 2,
  truncated: false,
});

describe('Data panel', () => {
  test('Should show a loading skeleton, then records, collections and auto-refresh hint', async () => {
    const request = deferred<SiteDataResponse>();
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockReturnValue(request.promise);
    const api = mockApi(getSessionData);
    renderPanel({ api });

    expect(screen.getByText('Loading website data…')).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Website data' }),
    ).toBeInTheDocument();

    await act(async () => {
      request.resolve(sampleData);
    });

    expect(
      await screen.findByText('2 matching records across all collections'),
    ).toBeInTheDocument();
    expect(screen.getByText(/2 collections/)).toBeInTheDocument();
    expect(screen.getByText('Refreshes every 5s')).toBeInTheDocument();
    expect(
      screen.getByText(/Last updated \d{2}:\d{2}:\d{2}/),
    ).toBeInTheDocument();
    expect(getSessionData).toHaveBeenCalledTimes(1);
    expect(getSessionData.mock.calls[0]?.[0]).toBe(SESSION_ID);
    expect(getSessionData.mock.calls[0]?.[1]?.collection).toBeUndefined();
    expect(getSessionData.mock.calls[0]?.[1]?.signal).toBeInstanceOf(
      AbortSignal,
    );

    const collectionSelect = screen.getByLabelText('Collection');
    expect(collectionSelect).toHaveValue('');
    expect(
      within(collectionSelect).getByRole('option', {
        name: 'All collections',
      }),
    ).toBeInTheDocument();
    expect(
      within(collectionSelect).getByRole('option', {
        name: 'submissions (2 records, 2.0 KB)',
      }),
    ).toBeInTheDocument();
    expect(
      within(collectionSelect).getByRole('option', {
        name: 'contact (1 record, 512 B)',
      }),
    ).toBeInTheDocument();

    const table = screen.getByRole('table');
    expect(
      within(table).getByRole('columnheader', { name: 'name' }),
    ).toHaveAttribute('scope', 'col');
    expect(within(table).getAllByRole('row')).toHaveLength(3);
    expect(within(table).getByText('Ada')).toBeInTheDocument();
    expect(within(table).getByText('Grace')).toBeInTheDocument();
    expect(within(table).getByText('submissions')).toBeInTheDocument();
    expect(within(table).getByText('contact')).toBeInTheDocument();
    expect(
      within(table).getByText('2026-12-19 08:02:00 UTC'),
    ).toBeInTheDocument();
    expect(within(table).queryByText('record-home')).not.toBeInTheDocument();
    expect(
      within(table).queryByText('submissions.jsonl'),
    ).not.toBeInTheDocument();
  });

  test('Should distinguish filtered matching count from the all-collections summary', async () => {
    const user = userEvent.setup();
    const allCollections = [
      makeSiteDataCollection({
        name: 'submissions',
        record_count: 12,
        size_bytes: 3456,
      }),
      makeSiteDataCollection({
        name: 'contact',
        record_count: 22,
        size_bytes: 1024,
      }),
    ];
    const allRecords = [
      ...Array.from({ length: 12 }, (_, index) =>
        makeSiteDataRecord({
          collection: 'submissions',
          line: index + 1,
          id: `sub-${index}`,
          submitted_at: `2026-12-19T08:${String(index).padStart(2, '0')}:00Z`,
          data: { name: `Sub ${index}` },
        }),
      ),
      ...Array.from({ length: 22 }, (_, index) =>
        makeSiteDataRecord({
          collection: 'contact',
          line: index + 1,
          id: `contact-${index}`,
          submitted_at: `2026-12-19T07:${String(index).padStart(2, '0')}:00Z`,
          data: { name: `Contact ${index}` },
        }),
      ),
    ];
    const urls: string[] = [];
    const getSessionData: ConsoleApi['getSessionData'] = async (
      id,
      options,
    ) => {
      urls.push(`${id}:${options?.collection ?? 'all'}`);
      if (options?.collection === 'submissions') {
        return makeSiteDataResponse({
          collections: allCollections,
          records: allRecords.filter(
            (record) => record.collection === 'submissions',
          ),
          total_records: 12,
          truncated: false,
        });
      }
      return makeSiteDataResponse({
        collections: allCollections,
        records: allRecords,
        total_records: 34,
        truncated: false,
      });
    };
    renderPanel({ api: mockApi(getSessionData) });

    expect(
      await screen.findByText('34 matching records across all collections'),
    ).toBeInTheDocument();
    expect(screen.getByText(/2 collections/)).toBeInTheDocument();
    expect(
      screen.queryByText(/total across all collections/),
    ).not.toBeInTheDocument();

    await user.selectOptions(
      screen.getByLabelText('Collection'),
      'submissions',
    );

    expect(
      await screen.findByText('12 matching records in submissions'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('34 total across all collections'),
    ).toBeInTheDocument();
    expect(urls).toEqual([`${SESSION_ID}:all`, `${SESSION_ID}:submissions`]);
    expect(screen.getByLabelText('Collection')).toHaveValue('submissions');
    expect(screen.queryByText('Contact 0')).not.toBeInTheDocument();
  });

  test('Should reset the collection filter to All on session switch', async () => {
    const user = userEvent.setup();
    const secondId = '22222222-2222-4222-8222-222222222222';
    const calls: { id: string; collection?: string }[] = [];
    const getSessionData: ConsoleApi['getSessionData'] = async (
      id,
      options,
    ) => {
      calls.push({
        id,
        ...(options?.collection ? { collection: options.collection } : {}),
      });
      if (options?.collection) {
        return makeSiteDataResponse({
          collections,
          records: [homeRecord],
          total_records: 1,
          truncated: false,
        });
      }
      return makeSiteDataResponse({
        collections,
        records: id === SESSION_ID ? [homeRecord] : [contactRecord],
        total_records: 1,
        truncated: false,
      });
    };
    const api = mockApi(getSessionData);
    const { rerender, onSessionDeleted } = renderPanel({ api });
    await screen.findByText('Ada');
    await user.selectOptions(screen.getByLabelText('Collection'), 'contact');
    expect(
      await screen.findByText('1 matching record in contact'),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('Collection')).toHaveValue('contact');
    expect(
      screen.getByText('3 total across all collections'),
    ).toBeInTheDocument();

    rerender(
      <div style={{ display: 'flex', height: '800px', width: '1000px' }}>
        <DataPanel
          api={api}
          onSessionDeleted={onSessionDeleted}
          sessionId={secondId}
        />
      </div>,
    );

    expect(await screen.findByText('Grace')).toBeInTheDocument();
    expect(screen.getByLabelText('Collection')).toHaveValue('');
    expect(calls.at(-1)).toEqual({ id: secondId });
    expect(screen.queryByText('Ada')).not.toBeInTheDocument();
  });

  test('Should fall back to All safely when the selected collection disappears after refresh', async () => {
    const user = userEvent.setup();
    const remainingCollections = [
      collections[0] as (typeof collections)[number],
    ];
    const urls: string[] = [];
    const getSessionData: ConsoleApi['getSessionData'] = async (
      _id,
      options,
    ) => {
      urls.push(options?.collection ?? 'all');
      if (options?.collection === 'contact') {
        return makeSiteDataResponse({
          collections: remainingCollections,
          records: [],
          total_records: 0,
          truncated: false,
        });
      }
      if (urls.length === 1) {
        return sampleData;
      }
      return makeSiteDataResponse({
        collections: remainingCollections,
        records: [homeRecord],
        total_records: 1,
        truncated: false,
      });
    };
    renderPanel({ api: mockApi(getSessionData) });
    await screen.findByText('Grace');
    await user.selectOptions(screen.getByLabelText('Collection'), 'contact');

    await waitFor(() => expect(urls).toEqual(['all', 'contact', 'all']));
    expect(screen.getByLabelText('Collection')).toHaveValue('');
    expect(
      await screen.findByText('1 matching record across all collections'),
    ).toBeInTheDocument();
    expect(screen.getByText('Ada')).toBeInTheDocument();
  });

  test('Should render deterministic first-8 columns, submitted_at, collection labels and preserve server order', async () => {
    const records = [
      makeSiteDataRecord({
        collection: 'submissions',
        line: 2,
        id: 'newest',
        submitted_at: '2026-12-19T08:05:00Z',
        data: {
          zeta: 'first',
          alpha: 'second',
          beta: 'third',
          gamma: 'fourth',
          delta: 'fifth',
          epsilon: 'sixth',
          eta: 'seventh',
          theta: 'eighth',
          ninth: 'hidden-extra',
        },
      }),
      makeSiteDataRecord({
        collection: 'contact',
        line: 1,
        id: 'older',
        submitted_at: '2026-12-19T08:01:00Z',
        data: { alpha: 'older-alpha', iota: 'beyond-eight' },
      }),
    ];
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockResolvedValue(
        makeSiteDataResponse({
          collections,
          records,
          total_records: 2,
          truncated: false,
        }),
      );
    renderPanel({ api: mockApi(getSessionData) });

    const table = await screen.findByRole('table');
    const headers = within(table)
      .getAllByRole('columnheader')
      .map((header) => header.textContent);
    expect(headers).toEqual([
      'zeta',
      'alpha',
      'beta',
      'gamma',
      'delta',
      'epsilon',
      'eta',
      'theta',
      'Submitted',
      'Collection',
      'Details',
    ]);
    for (const header of within(table).getAllByRole('columnheader')) {
      expect(header).toHaveAttribute('scope', 'col');
    }
    const rows = within(table).getAllByRole('row');
    const newestCells = within(rows[1] as HTMLElement).getAllByRole('cell');
    const olderCells = within(rows[2] as HTMLElement).getAllByRole('cell');
    expect(newestCells[0]).toMatchTextContent('first');
    expect(newestCells[1]).toMatchTextContent('second');
    expect(olderCells[1]).toMatchTextContent('older-alpha');
    expect(newestCells[9]).toMatchTextContent('submissions');
    expect(olderCells[9]).toMatchTextContent('contact');
    expect(rows[1]).toMatchTextContent('2026-12-19 08:05:00 UTC');
    expect(rows[2]).toMatchTextContent('2026-12-19 08:01:00 UTC');
    expect(
      within(table).queryByRole('columnheader', { name: 'ninth' }),
    ).not.toBeInTheDocument();
    expect(
      within(table).queryByRole('columnheader', { name: 'iota' }),
    ).not.toBeInTheDocument();
  });

  test('Should render untrusted values as safe plain text without HTML injection', async () => {
    const xss =
      '<img src=x onerror="alert(1)"> <b>bold</b> <script>alert(2)</script>';
    const record = makeSiteDataRecord({
      id: 'xss-record',
      data: {
        name: xss,
        profile: { bio: '<script>alert(3)</script>', tags: ['<b>tag</b>'] },
        extra1: '1',
        extra2: '2',
        extra3: '3',
        extra4: '4',
        extra5: '5',
        extra6: '6',
        extra7: '7',
        extra8: '8',
        extra9: '<img src=y>',
      },
    });
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockResolvedValue(
        makeSiteDataResponse({
          collections: [collections[0] as (typeof collections)[number]],
          records: [record],
          total_records: 1,
          truncated: false,
        }),
      );
    const { container } = renderPanel({ api: mockApi(getSessionData) });

    const panel = await screen.findByRole('region', { name: 'Website data' });
    const preview = within(panel).getByText(
      /^<img src=x onerror="alert\(1\)">/,
    );
    expect(preview).toBeInTheDocument();
    expect(preview).toHaveAttribute('title', xss);
    expect(panel.querySelector('img')).toBeNull();
    expect(panel.querySelector('b')).toBeNull();
    expect(panel.querySelector('script')).toBeNull();
    expect(container.querySelector('img')).toBeNull();

    const user = userEvent.setup();
    await user.click(
      within(panel).getByRole('button', { name: 'Show full value for name' }),
    );
    expect(within(panel).getByText(xss)).toBeInTheDocument();
    expect(panel.querySelector('img')).toBeNull();
    expect(panel.querySelector('script')).toBeNull();
    await user.click(
      within(panel).getByRole('button', {
        name: /Show JSON details for submissions record xss-record/i,
      }),
    );
    const pre = panel.querySelector('pre');
    expect(pre).not.toBeNull();
    expect(pre?.textContent).toContain('<script>alert(3)</script>');
    expect(pre?.textContent).toContain('<img src=y>');
    expect(panel.querySelector('script')).toBeNull();
    expect(panel.querySelector('img')).toBeNull();
  });

  test('Should ellipsize long values and expand them accessibly', async () => {
    const user = userEvent.setup();
    const longValue = `${'L'.repeat(120)}-end`;
    const record = makeSiteDataRecord({
      id: 'long-record',
      data: { notes: longValue, name: 'Ada' },
    });
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockResolvedValue(
        makeSiteDataResponse({
          collections: [collections[0] as (typeof collections)[number]],
          records: [record],
          total_records: 1,
          truncated: false,
        }),
      );
    renderPanel({ api: mockApi(getSessionData) });

    await screen.findByRole('table');
    expect(screen.queryByText(longValue)).not.toBeInTheDocument();
    const preview = screen.getByText(/^L{31}…$/);
    expect(preview).toBeInTheDocument();
    const previewStyle = getComputedStyle(preview);
    expect(previewStyle.whiteSpace).toBe('nowrap');
    expect(previewStyle.overflow).toBe('hidden');
    expect(previewStyle.textOverflow).toBe('ellipsis');
    expect(previewStyle.overflowWrap).not.toBe('anywhere');
    expect(previewStyle.wordBreak).not.toBe('break-all');
    const expand = screen.getByRole('button', {
      name: 'Show full value for notes',
    });
    expect(expand).toHaveAttribute('aria-expanded', 'false');
    await user.click(expand);
    const full = screen.getByText(longValue);
    expect(full).toBeInTheDocument();
    const fullStyle = getComputedStyle(full);
    expect(fullStyle.whiteSpace).toBe('pre-wrap');
    expect(fullStyle.overflowWrap).not.toBe('anywhere');
    expect(expand).toHaveAttribute('aria-expanded', 'true');
    expect(expand).toHaveAccessibleName('Show less for notes');
    await user.click(expand);
    expect(screen.queryByText(longValue)).not.toBeInTheDocument();
  });

  test('Should expand nested objects and extra keys as formatted plain-text JSON', async () => {
    const user = userEvent.setup();
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockResolvedValue(sampleData);
    renderPanel({ api: mockApi(getSessionData) });

    const table = await screen.findByRole('table');
    const detailsButton = within(table).getByRole('button', {
      name: 'Show JSON details for submissions record record-home',
    });
    expect(detailsButton).toHaveAttribute('aria-expanded', 'false');
    expect(table.querySelector('pre')).toBeNull();
    await user.click(detailsButton);
    expect(detailsButton).toHaveAttribute('aria-expanded', 'true');
    expect(detailsButton).toMatchTextContent('Hide details');
    const pre = table.querySelector('pre');
    expect(pre).not.toBeNull();
    expect(pre?.textContent).toContain('"profile": {');
    expect(pre?.textContent).toContain('"city": "Paris"');
    expect(pre?.textContent).toContain('"extra9": "ninth key"');
    const controlsId = detailsButton.getAttribute('aria-controls');
    expect(controlsId).toBeTruthy();
    expect(document.getElementById(controlsId ?? '')).toBe(pre);
    await user.click(detailsButton);
    expect(table.querySelector('pre')).toBeNull();
  });

  test('Should render mobile stacked cards with all fields and expandable JSON', async () => {
    const user = userEvent.setup();
    stubMatchMedia(false);
    const longValue = `${'M'.repeat(100)}-end`;
    const record = makeSiteDataRecord({
      id: 'mobile-record',
      collection: 'submissions',
      data: {
        name: 'Ada',
        notes: longValue,
        profile: { city: 'Paris', tags: ['one', 'two'] },
        a: '1',
        b: '2',
        c: '3',
        d: '4',
        e: '5',
        f: '6',
        extra9: 'ninth',
      },
    });
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockResolvedValue(
        makeSiteDataResponse({
          collections,
          records: [record, contactRecord],
          total_records: 2,
          truncated: false,
        }),
      );
    const { container } = renderPanel({ api: mockApi(getSessionData) });

    const panel = await screen.findByRole('region', { name: 'Website data' });
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(within(panel).getAllByRole('article')).toHaveLength(2);
    const card = within(panel).getByRole('article', {
      name: 'Record from submissions',
    });
    expect(card).toMatchTextContent('submissions');
    expect(card).toMatchTextContent('2026-12-19 08:00:00 UTC');
    expect(card).toMatchTextContent('Ada');
    expect(card).toMatchTextContent('extra9');
    expect(card).toMatchTextContent('ninth');
    expect(card).toMatchTextContent('profile');
    expect(within(card).getByText(/^M{71}…$/)).toBeInTheDocument();
    expect(container.querySelector('table')).toBeNull();

    await user.click(
      within(card).getByRole('button', {
        name: 'Show full value for notes',
      }),
    );
    expect(within(card).getByText(longValue)).toBeInTheDocument();

    await user.click(
      within(card).getByRole('button', {
        name: /Show JSON details for submissions record mobile-record/i,
      }),
    );
    const pre = card.querySelector('pre');
    expect(pre).not.toBeNull();
    expect(pre?.textContent).toContain('"profile": {');
    expect(pre?.textContent).toContain('"extra9": "ninth"');

    const panelElement = panel as HTMLElement;
    expect(panelElement.scrollWidth).toBeLessThanOrEqual(
      panelElement.clientWidth + 1,
    );
  });

  test('Should fall back to the table when matchMedia is unavailable', async () => {
    vi.stubGlobal('matchMedia', undefined);
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockResolvedValue(sampleData);
    renderPanel({ api: mockApi(getSessionData) });
    await screen.findByText('Ada');
    expect(screen.getByRole('table')).toBeInTheDocument();
  });

  test('Should keep the desktop table readable with a horizontal scroll container, nowrap headers and single-line value previews without page overflow', async () => {
    const user = userEvent.setup();
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockResolvedValue(sampleData);
    render(
      <div style={{ display: 'flex', height: '800px', width: '100%' }}>
        <DataPanel api={mockApi(getSessionData)} sessionId={SESSION_ID} />
      </div>,
    );

    const table = await screen.findByRole('table');
    const scroller = table.parentElement as HTMLElement;
    expect(scroller).toHaveAttribute('data-data-table-scroll', 'true');
    const scrollerStyle = getComputedStyle(scroller);
    expect(scrollerStyle.overflowX).toBe('auto');
    expect(scroller.scrollWidth).toBeGreaterThan(scroller.clientWidth);
    expect(table.scrollWidth).toBeGreaterThan(scroller.clientWidth);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );

    const headers = within(table).getAllByRole('columnheader');
    for (const header of headers) {
      const style = getComputedStyle(header);
      expect(style.whiteSpace).toBe('nowrap');
      expect(style.overflowWrap).not.toBe('anywhere');
      expect(style.wordBreak).not.toBe('break-all');
    }
    for (const element of table.querySelectorAll('th, tbody td, tbody td *')) {
      const style = getComputedStyle(element);
      expect(style.overflowWrap).not.toBe('anywhere');
      expect(style.wordBreak).not.toBe('break-all');
    }

    const rows = within(table).getAllByRole('row');
    const adaRow = rows[1] as HTMLElement;
    for (const text of ['ada@example.com', 'landing', 'EU']) {
      const value = within(adaRow).getByText(text);
      const style = getComputedStyle(value);
      expect(style.whiteSpace).toBe('nowrap');
      expect(style.overflow).toBe('hidden');
      expect(style.textOverflow).toBe('ellipsis');
      expect(style.overflowWrap).not.toBe('anywhere');
      expect(value).toHaveAttribute('title', text);
    }
    const collectionBadge = within(adaRow).getByText('submissions');
    expect(getComputedStyle(collectionBadge).whiteSpace).toBe('nowrap');
    expect(getComputedStyle(collectionBadge).wordBreak).not.toBe('break-all');

    scroller.scrollLeft = scroller.scrollWidth;
    expect(scroller.scrollLeft).toBeGreaterThan(0);

    const detailsButton = within(table).getByRole('button', {
      name: 'Show JSON details for submissions record record-home',
    });
    await user.click(detailsButton);
    const pre = table.querySelector('pre');
    expect(pre).not.toBeNull();
    expect(getComputedStyle(pre as HTMLElement).overflowWrap).not.toBe(
      'anywhere',
    );
    expect(pre?.textContent).toContain('"profile": {');
    expect(pre?.textContent).toContain('"extra9": "ninth key"');
  });

  test('Should show the empty state with guidance when there is no data', async () => {
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockResolvedValue(
        makeSiteDataResponse({
          collections: [],
          records: [],
          total_records: 0,
          truncated: false,
        }),
      );
    renderPanel({ api: mockApi(getSessionData) });
    expect(await screen.findByText('No data yet')).toBeInTheDocument();
    expect(
      screen.getByText(
        "Submissions from your published site's forms will appear here.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText('0 matching records across all collections'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
  });

  test('Should show an initial error with Retry and recover', async () => {
    const user = userEvent.setup();
    let calls = 0;
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockImplementation(async () => {
        calls += 1;
        if (calls === 1) {
          throw new ConsoleApiError(
            'internal_error',
            'The Aether server hit an unexpected error. Please try again.',
            500,
          );
        }
        return sampleData;
      });
    renderPanel({ api: mockApi(getSessionData) });

    expect(
      await screen.findByText('Could not load website data'),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        'The Aether server hit an unexpected error. Please try again.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled();
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(
      await screen.findByText('2 matching records across all collections'),
    ).toBeInTheDocument();
    expect(calls).toBe(2);
  });

  test('Should keep last good data during manual refresh and surface refresh errors with Retry', async () => {
    const user = userEvent.setup();
    let calls = 0;
    let releaseSecond: (() => void) | undefined;
    const refreshedRecord = makeSiteDataRecord({
      collection: 'submissions',
      line: 4,
      id: 'record-new',
      submitted_at: '2026-12-19T08:10:00Z',
      data: { name: 'Newcomer' },
    });
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockImplementation(async () => {
        calls += 1;
        if (calls === 1) return sampleData;
        if (calls === 2) {
          await new Promise<void>((resolve) => {
            releaseSecond = resolve;
          });
          return makeSiteDataResponse({
            collections,
            records: [refreshedRecord, homeRecord, contactRecord],
            total_records: 3,
            truncated: false,
          });
        }
        if (calls === 3) {
          throw new Error('refresh failed');
        }
        return sampleData;
      });
    renderPanel({ api: mockApi(getSessionData) });
    await screen.findByText('Ada');

    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(screen.getByRole('button', { name: 'Refreshing…' })).toBeDisabled();
    expect(screen.getByText('Ada')).toBeInTheDocument();
    expect(screen.queryByText('Loading website data…')).not.toBeInTheDocument();
    await act(async () => {
      releaseSecond?.();
    });
    expect(await screen.findByText('Newcomer')).toBeInTheDocument();
    expect(
      screen.getByText('3 matching records across all collections'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled();

    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(
      await screen.findByText('Could not refresh website data'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('Something went wrong. Please try again.'),
    ).toBeInTheDocument();
    expect(screen.getByText('Newcomer')).toBeInTheDocument();
    expect(screen.getByText('Ada')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(calls).toBe(4));
  });

  test('Should show truncated notes for all records and filtered matching records', async () => {
    const user = userEvent.setup();
    const allCollections = [collections[0] as (typeof collections)[number]];
    const getSessionData: ConsoleApi['getSessionData'] = async (
      _id,
      options,
    ) => {
      if (options?.collection) {
        return makeSiteDataResponse({
          collections: allCollections,
          records: [homeRecord],
          total_records: 5,
          truncated: true,
        });
      }
      return makeSiteDataResponse({
        collections: allCollections,
        records: [homeRecord, contactRecord],
        total_records: 40,
        truncated: true,
      });
    };
    renderPanel({ api: mockApi(getSessionData) });

    expect(
      await screen.findByText('Showing latest 2 of 40 records'),
    ).toBeInTheDocument();
    await user.selectOptions(
      screen.getByLabelText('Collection'),
      'submissions',
    );
    expect(
      await screen.findByText('Showing latest 1 of 5 matching records'),
    ).toBeInTheDocument();
  });

  test('Should auto-refresh every 5s only while document is visible, pause when hidden, and resume on return', async () => {
    vi.useFakeTimers({
      toFake: ['Date', 'setInterval', 'clearInterval'],
    });
    vi.setSystemTime(new Date('2026-12-19T08:15:00Z'));
    let calls = 0;
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockImplementation(async () => {
        calls += 1;
        return makeSiteDataResponse({
          collections,
          records: [
            makeSiteDataRecord({
              id: `poll-${calls}`,
              submitted_at: `2026-12-19T08:1${Math.min(calls, 9)}:00Z`,
              data: { name: `Poll ${calls}` },
            }),
          ],
          total_records: 1,
          truncated: false,
        });
      });
    renderPanel({ api: mockApi(getSessionData) });
    expect(await screen.findByText('Poll 1')).toBeInTheDocument();
    expect(calls).toBe(1);

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Poll 2')).toBeInTheDocument();
    expect(calls).toBe(2);

    await act(async () => {
      setDocumentVisibility('hidden');
    });
    expect(
      screen.getByText('Auto-refresh paused while hidden'),
    ).toBeInTheDocument();
    await act(async () => {
      vi.advanceTimersByTime(15_000);
    });
    expect(calls).toBe(2);

    await act(async () => {
      setDocumentVisibility('visible');
    });
    expect(await screen.findByText('Poll 3')).toBeInTheDocument();
    expect(calls).toBe(3);
    expect(screen.getByText('Refreshes every 5s')).toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Poll 4')).toBeInTheDocument();
    expect(calls).toBe(4);
  });

  test('Should not overlap auto-refresh requests or let stale responses overwrite newer data', async () => {
    vi.useFakeTimers({
      toFake: ['Date', 'setInterval', 'clearInterval'],
    });
    vi.setSystemTime(new Date('2026-12-19T08:20:00Z'));
    const pending: ReturnType<typeof deferred<SiteDataResponse>>[] = [];
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockImplementation(() => {
        const request = deferred<SiteDataResponse>();
        pending.push(request);
        return request.promise;
      });
    renderPanel({ api: mockApi(getSessionData) });
    expect(pending).toHaveLength(1);
    await act(async () => {
      pending[0]?.resolve(sampleData);
    });
    expect(await screen.findByText('Ada')).toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(pending).toHaveLength(2);
    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(pending).toHaveLength(2);

    await act(async () => {
      pending[1]?.resolve(
        makeSiteDataResponse({
          collections,
          records: [homeRecord],
          total_records: 1,
          truncated: false,
        }),
      );
    });
    expect(
      await screen.findByText('1 matching record across all collections'),
    ).toBeInTheDocument();
    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(pending).toHaveLength(3);
  });

  test('Should abort in-flight requests on filter changes/unmount and ignore late responses', async () => {
    const user = userEvent.setup();
    const pending: ReturnType<typeof deferred<SiteDataResponse>>[] = [];
    const signals: AbortSignal[] = [];
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockImplementation((_id, options) => {
        if (options?.signal) signals.push(options.signal);
        const request = deferred<SiteDataResponse>();
        pending.push(request);
        return request.promise;
      });
    const { unmount } = renderPanel({ api: mockApi(getSessionData) });
    await act(async () => {
      pending[0]?.resolve(sampleData);
    });
    await screen.findByText('Ada');

    await user.selectOptions(screen.getByLabelText('Collection'), 'contact');
    expect(pending).toHaveLength(2);
    expect(signals[0]?.aborted).toBe(false);
    await user.selectOptions(screen.getByLabelText('Collection'), '');

    expect(pending).toHaveLength(3);
    expect(signals[1]?.aborted).toBe(true);
    expect(signals[2]?.aborted).toBe(false);

    await act(async () => {
      pending[1]?.resolve(
        makeSiteDataResponse({
          collections,
          records: [contactRecord],
          total_records: 1,
          truncated: false,
        }),
      );
      pending[2]?.resolve(
        makeSiteDataResponse({
          collections,
          records: [homeRecord],
          total_records: 1,
          truncated: false,
        }),
      );
    });
    expect(await screen.findByText('Ada')).toBeInTheDocument();
    expect(screen.queryByText('Grace')).not.toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText('Collection'), 'contact');
    expect(pending).toHaveLength(4);
    expect(signals[3]?.aborted).toBe(false);
    unmount();
    expect(signals[3]?.aborted).toBe(true);
    await act(async () => {
      pending[3]?.resolve(sampleData);
    });
  });

  test('Should stop auto-refresh on a 404 session_not_found, clear data and notify deletion cleanup', async () => {
    vi.useFakeTimers({
      toFake: ['Date', 'setInterval', 'clearInterval'],
    });
    vi.setSystemTime(new Date('2026-12-19T08:25:00Z'));
    let calls = 0;
    const onSessionDeleted = vi.fn();
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockImplementation(async () => {
        calls += 1;
        if (calls === 1) return sampleData;
        throw new ConsoleApiError(
          'session_not_found',
          'This session no longer exists. Start a new session to continue.',
          404,
        );
      });
    renderPanel({ api: mockApi(getSessionData), onSessionDeleted });
    expect(await screen.findByText('Ada')).toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Session deleted')).toBeInTheDocument();
    expect(
      screen.getByText(
        'This session was deleted. Website data is no longer available.',
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText('Ada')).not.toBeInTheDocument();
    expect(screen.getByText('Auto-refresh stopped')).toBeInTheDocument();
    expect(onSessionDeleted).toHaveBeenCalledWith(SESSION_ID);
    expect(calls).toBe(2);

    await act(async () => {
      vi.advanceTimersByTime(20_000);
    });
    expect(calls).toBe(2);
    expect(onSessionDeleted).toHaveBeenCalledTimes(1);
  });

  test('Should keep the data view read-only with no record edit or delete controls', async () => {
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockResolvedValue(sampleData);
    renderPanel({ api: mockApi(getSessionData) });
    const panel = await screen.findByRole('region', { name: 'Website data' });
    await within(panel).findByText('Ada');
    expect(
      within(panel).queryByRole('button', { name: /edit|delete/i }),
    ).not.toBeInTheDocument();
    expect(within(panel).queryByRole('textbox')).not.toBeInTheDocument();
    const buttonNames = within(panel)
      .getAllByRole('button')
      .map((button) => button.textContent);
    expect(buttonNames).toEqual([
      'Refresh',
      'Export CSV',
      'Notifications',
      'Details',
      'Details',
    ]);
  });

  test('Should consume the default MSW data handler seeded through seedMockSession', async () => {
    const session = makeSession({ title: 'Seeded data session' });
    seedMockSession({
      session,
      data: {
        collections: [
          makeSiteDataCollection({
            name: 'submissions',
            record_count: 2,
            size_bytes: 300,
          }),
        ],
        records: [
          makeSiteDataRecord({
            id: 'seeded-2',
            line: 2,
            submitted_at: '2026-12-19T09:02:00Z',
            data: { name: 'Newest seeded', message: 'second' },
          }),
          makeSiteDataRecord({
            id: 'seeded-1',
            line: 1,
            submitted_at: '2026-12-19T09:01:00Z',
            data: { name: 'Older seeded', message: 'first' },
          }),
        ],
      },
    });
    renderPanel();
    expect(await screen.findByText('Newest seeded')).toBeInTheDocument();
    expect(screen.getByText('Older seeded')).toBeInTheDocument();
    expect(
      screen.getByText('2 matching records across all collections'),
    ).toBeInTheDocument();
  });
});
