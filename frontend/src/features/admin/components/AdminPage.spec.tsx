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
import { USAGE_COLUMNS_STORAGE_KEY } from '@/features/admin/usage-columns';
import type { UsageSessionsResponse } from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import {
  configureMockAdmin,
  configureMockAuth,
  MOCK_ADMIN_USER,
  seedMockSession,
} from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  makeProviderUsage,
  makeSession,
  makeSessionUsage,
  makeUsageSessionsResponse,
  OTHER_SESSION_ID,
  publishedUrl,
  SESSION_ID,
  usageUrl,
  worker,
} from '@/test/console-test-utils';
import { renderRoutes, renderWithProviders } from '@/test/render';
import AdminPage from './AdminPage';

const DEFAULT_HEADERS = [
  'Session',
  'Owner',
  'Total tokens',
  'Input tokens',
  'Output tokens',
  'Requests',
  'Last used',
];

const mockOverviewPayload: Awaited<ReturnType<ConsoleApi['getAdminOverview']>> =
  {
    users: { total: 2, active: 2, admins: 1, active_admins: 1 },
    sessions: { total: 1, published: 0, deleting: 0, global_limit: 100 },
    runtime: {
      generating_turns: 0,
      queued_turns: 0,
      max_concurrent_turns: 3,
      publish_busy: false,
      publishing_session_id: null,
    },
    usage: {
      total_tokens: 100,
      input_tokens: 80,
      output_tokens: 20,
      cached_input_tokens: 0,
      request_count: 1,
      session_token_limit: 100_000_000,
    },
    storage: {
      host_disk_free_pct: 68.4,
      host_disk_free_bytes: 29_360_128_000,
      host_disk_total_bytes: 42_949_672_960,
      host_disk_min_free_pct: 20.0,
      media_backend: 'aliyun_oss',
      media_blob_count: 0,
      media_physical_bytes: 0,
      media_logical_bytes: 0,
      media_asset_count: 0,
    },
  };

const errorEnvelope = (status: number, code: string, message: string) =>
  HttpResponse.json(
    { error: { code, message } },
    { status, headers: { 'Cache-Control': 'no-store' } },
  );

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const originalVisibility = Object.getOwnPropertyDescriptor(
  Document.prototype,
  'visibilityState',
);

function setDocumentVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', {
    configurable: true,
    get: () => state,
  });
  document.dispatchEvent(new Event('visibilitychange'));
}

function restoreDocumentVisibility() {
  if (originalVisibility) {
    Object.defineProperty(document, 'visibilityState', originalVisibility);
  } else {
    Reflect.deleteProperty(document, 'visibilityState');
  }
}

function usageTable(): HTMLElement {
  return screen.getByRole('table', { name: 'Token usage by session' });
}

function usageHeaders(): string[] {
  return within(usageTable())
    .getAllByRole('columnheader')
    .map((header) => header.textContent?.trim() ?? '');
}

function usageRowFor(title: string): HTMLElement {
  const table = usageTable();
  const match = within(table).getByText(title);
  const row = match.closest('tr');
  if (!row) throw new Error(`No usage row for ${title}`);
  return row;
}

function providerRowFor(sessionId: string): HTMLElement | null {
  return document.querySelector<HTMLElement>(
    `[data-admin-provider-row="${sessionId}"]`,
  );
}

function expectNoSessionsManagementUi() {
  expect(
    screen.queryByRole('heading', { name: 'Sessions' }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole('table', { name: 'Retained sessions' }),
  ).not.toBeInTheDocument();
  expect(screen.queryByText('No sessions yet')).not.toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Session columns' }),
  ).not.toBeInTheDocument();
  expect(screen.queryByText('Manage routes')).not.toBeInTheDocument();
  expect(
    screen.queryByText('Manage retained sessions'),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText(/configure published-site routes/i),
  ).not.toBeInTheDocument();
  expect(document.querySelector('[data-admin-sessions-section]')).toBeNull();
  expect(document.querySelector('[data-admin-sessions-skeleton]')).toBeNull();
  expect(document.querySelector('[data-admin-sessions-table]')).toBeNull();
  expect(document.querySelector('[data-session-column]')).toBeNull();
}

beforeEach(async () => {
  configureMockAuth({ user: MOCK_ADMIN_USER });
  await page.viewport(1280, 900);
  setDocumentVisibility('visible');
});

afterEach(() => {
  vi.useRealTimers();
  restoreDocumentVisibility();
});

afterAll(async () => {
  restoreDocumentVisibility();
  await page.viewport(1280, 800);
});

describe('Admin console page', () => {
  test('Should render token usage only with updated copy, provider-aware compact counts, titles and safe links', async () => {
    const shop = makeSession({
      id: SESSION_ID,
      title: 'Shop app',
      status: 'idle',
      published_url: publishedUrl(SESSION_ID),
      updated_at: '2026-12-20T09:00:00Z',
    });
    const fresh = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Fresh app',
      status: 'delete_ready',
      published_url: null,
      updated_at: '2026-12-20T08:00:00Z',
    });
    configureMockAdmin({ providers: ['deepseek', 'future-provider'] });
    seedMockSession({
      session: shop,
      routeNames: ['my-shop'],
      usage: {
        by_provider: [
          makeProviderUsage({
            provider: 'deepseek',
            input_tokens: 1_250_000,
            output_tokens: 750_000,
            cached_input_tokens: 400_000,
            total_tokens: 2_000_000,
            request_count: 1234,
            last_used_at: '2026-12-20T08:00:00Z',
          }),
          makeProviderUsage({
            provider: 'future-provider',
            input_tokens: 50,
            output_tokens: 25,
            cached_input_tokens: 0,
            total_tokens: 75,
            request_count: 2,
            last_used_at: '2026-12-19T07:30:00Z',
          }),
        ],
      },
    });
    seedMockSession({ session: fresh });
    const user = userEvent.setup();

    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });

    expect(screen.getByText('Loading token usage…')).toBeInTheDocument();
    expect(screen.queryByText('Loading sessions…')).not.toBeInTheDocument();

    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    expect(document.title).toBe('Admin console | Aether');
    expect(
      screen.getByText(
        'Monitor platform health, capacity, and provider token usage across all accounts.',
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Token usage' }),
    ).toBeInTheDocument();
    expect(
      await screen.findByText(
        'Configured providers: DeepSeek, Future-provider',
      ),
    ).toBeInTheDocument();
    expectNoSessionsManagementUi();

    const table = await screen.findByRole('table', {
      name: 'Token usage by session',
    });
    expect(table).toBeInTheDocument();
    expect(usageHeaders()).toEqual(DEFAULT_HEADERS);
    expect(
      within(table).queryByRole('columnheader', {
        name: 'Cached input tokens',
      }),
    ).not.toBeInTheDocument();
    expect(
      within(table).queryByRole('columnheader', { name: 'Providers' }),
    ).not.toBeInTheDocument();

    const shopRow = await waitFor(() => usageRowFor('Shop app'));
    expect(within(shopRow).getByText('Shop app')).toHaveAttribute(
      'title',
      'Shop app',
    );
    expect(within(shopRow).getByText('11111111…')).toHaveAttribute(
      'title',
      SESSION_ID,
    );
    const totalValue = within(shopRow).getByText('2M');
    expect(totalValue).not.toHaveAttribute('title');
    expect(totalValue).toHaveAttribute('aria-label', '2M (2,000,075 tokens)');
    expect(totalValue).toHaveAttribute('tabindex', '0');
    expect(
      within(shopRow).getByText('Exact value: 2,000,075 tokens'),
    ).toHaveClass('sr-only');
    const inputValue = within(shopRow).getByText('1.3M');
    expect(inputValue).not.toHaveAttribute('title');
    expect(inputValue).toHaveAttribute('aria-label', '1.3M (1,250,050 tokens)');
    const outputValue = within(shopRow).getByText('750k');
    expect(outputValue).not.toHaveAttribute('title');
    expect(outputValue).toHaveAttribute('aria-label', '750k (750,025 tokens)');
    expect(within(shopRow).getByText('1,236')).toBeInTheDocument();
    expect(within(shopRow).queryByText('400k')).not.toBeInTheDocument();
    expect(
      within(shopRow).getByText('Dec 20, 2026, 8:00 AM UTC'),
    ).toBeInTheDocument();
    const totalCell = totalValue.closest('td');
    expect(totalCell).not.toBeNull();
    expect(totalCell?.getAttribute('data-usage-column')).toBe('total_tokens');
    expect(totalCell?.className).toContain('text-right');
    expect(totalCell?.className).toContain('tabular-nums');
    expect(
      within(table).getByRole('columnheader', { name: 'Total tokens' })
        .className,
    ).toContain('text-right');

    const freshRow = usageRowFor('Fresh app');
    expect(within(freshRow).getByText('Never')).toBeInTheDocument();
    expect(within(freshRow).getAllByText('0')).toHaveLength(4);
    const freshProvidersButton = within(freshRow).getByRole('button', {
      name: 'Show provider breakdown for Fresh app',
    });
    expect(freshProvidersButton).toHaveAttribute('aria-expanded', 'false');
    await user.click(freshProvidersButton);
    expect(
      within(usageRowFor('Fresh app')).getByRole('button', {
        name: 'Hide provider breakdown for Fresh app',
      }),
    ).toHaveAttribute('aria-expanded', 'true');
    const freshProviderRow = providerRowFor(OTHER_SESSION_ID);
    expect(freshProviderRow).not.toBeNull();
    if (!freshProviderRow) throw new Error('Missing fresh provider row');
    expect(
      within(freshProviderRow).getByText('No token usage yet'),
    ).toBeInTheDocument();

    const shopProvidersButton = within(usageRowFor('Shop app')).getByRole(
      'button',
      { name: 'Show provider breakdown for Shop app' },
    );
    await user.click(shopProvidersButton);
    const expandedShopProvidersButton = within(
      usageRowFor('Shop app'),
    ).getByRole('button', {
      name: 'Hide provider breakdown for Shop app',
    });
    expect(expandedShopProvidersButton).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    const controlsId =
      expandedShopProvidersButton.getAttribute('aria-controls');
    expect(controlsId).toBeTruthy();
    const shopProviderRow = providerRowFor(SESSION_ID);
    expect(shopProviderRow).not.toBeNull();
    expect(document.getElementById(controlsId ?? '')).toBe(shopProviderRow);

    const providerTable = screen.getByRole('table', {
      name: 'Token usage by provider for Shop app',
    });
    expect(within(providerTable).getAllByRole('row')).toHaveLength(3);
    const deepseekRow = within(providerTable)
      .getByText('DeepSeek')
      .closest('tr');
    expect(deepseekRow).not.toBeNull();
    if (!deepseekRow) throw new Error('Missing DeepSeek row');
    const providerTotal = within(deepseekRow).getByText('2M');
    expect(providerTotal).not.toHaveAttribute('title');
    expect(providerTotal).toHaveAttribute(
      'aria-label',
      '2M (2,000,000 tokens)',
    );
    expect(providerTotal).toHaveAttribute('tabindex', '0');
    expect(within(deepseekRow).getByText('1.3M')).not.toHaveAttribute('title');
    expect(within(deepseekRow).getByText('1.3M')).toHaveAttribute(
      'aria-label',
      '1.3M (1,250,000 tokens)',
    );
    expect(within(deepseekRow).getByText('750k')).not.toHaveAttribute('title');
    expect(within(deepseekRow).getByText('750k')).toHaveAttribute(
      'aria-label',
      '750k (750,000 tokens)',
    );
    expect(within(deepseekRow).getByText('400k')).not.toHaveAttribute('title');
    expect(within(deepseekRow).getByText('400k')).toHaveAttribute(
      'aria-label',
      '400k (400,000 tokens)',
    );
    expect(within(deepseekRow).getByText('1,234')).toBeInTheDocument();
    const futureRow = within(providerTable)
      .getByText('Future-provider')
      .closest('tr');
    expect(futureRow).not.toBeNull();
    if (!futureRow) throw new Error('Missing future-provider row');
    expect(within(futureRow).getByText('75')).toBeInTheDocument();
    expect(
      within(providerTable).getByText('Dec 20, 2026, 8:00 AM UTC'),
    ).toBeInTheDocument();
    expect(
      within(providerTable).getByText('Dec 19, 2026, 7:30 AM UTC'),
    ).toBeInTheDocument();

    await user.click(expandedShopProvidersButton);
    expect(providerRowFor(SESSION_ID)).toBeNull();

    await user.click(
      screen.getByRole('button', { name: 'Token usage columns' }),
    );
    await user.click(screen.getByRole('checkbox', { name: 'Providers' }));
    expect(usageHeaders()).toEqual([...DEFAULT_HEADERS, 'Providers']);
    expect(
      within(usageRowFor('Fresh app')).getByText('None'),
    ).toBeInTheDocument();
    expect(
      within(usageRowFor('Shop app')).getByText('DeepSeek, Future-provider'),
    ).toBeInTheDocument();
    expect(localStorage.getItem('atoms.admin.session-columns.v1')).toBeNull();
    expect(localStorage.getItem('atoms.admin.session-columns')).toBeNull();
  });

  test('Should show compact token counts with exact hover values in optional Cached and Providers columns', async () => {
    const session = makeSession({
      id: SESSION_ID,
      title: 'Optional columns app',
    });
    seedMockSession({
      session,
      usage: {
        total_tokens: 999_950,
        input_tokens: 1_250_000,
        output_tokens: 133_624,
        cached_input_tokens: 1234,
        request_count: 999_950,
        last_used_at: '2026-12-20T08:00:00Z',
        by_provider: [
          makeProviderUsage({
            provider: 'deepseek',
            total_tokens: 999_950,
            input_tokens: 1_250_000,
            output_tokens: 133_624,
            cached_input_tokens: 1234,
            request_count: 2_000_000_000,
            last_used_at: '2026-12-20T08:00:00Z',
          }),
          makeProviderUsage({
            provider: 'future-provider',
            total_tokens: 0,
            input_tokens: 999,
            output_tokens: 0,
            cached_input_tokens: 0,
            request_count: 0,
            last_used_at: null,
          }),
        ],
      },
    });
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    expect(usageHeaders()).toEqual(DEFAULT_HEADERS);
    const row = await waitFor(() => usageRowFor('Optional columns app'));
    expect(within(row).getByText('1M')).not.toHaveAttribute('title');
    expect(within(row).getByText('1M')).toHaveAttribute(
      'aria-label',
      '1M (999,950 tokens)',
    );
    expect(within(row).getByText('1.3M')).not.toHaveAttribute('title');
    expect(within(row).getByText('1.3M')).toHaveAttribute(
      'aria-label',
      '1.3M (1,250,000 tokens)',
    );
    expect(within(row).getByText('133.6k')).not.toHaveAttribute('title');
    expect(within(row).getByText('133.6k')).toHaveAttribute(
      'aria-label',
      '133.6k (133,624 tokens)',
    );
    expect(within(row).getByText('999,950')).toBeInTheDocument();
    expect(within(row).queryByText('1.2k')).not.toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Token usage columns' }),
    );
    await user.click(
      screen.getByRole('checkbox', { name: 'Cached input tokens' }),
    );
    await user.click(screen.getByRole('checkbox', { name: 'Providers' }));
    expect(usageHeaders()).toEqual([
      'Session',
      'Owner',
      'Total tokens',
      'Input tokens',
      'Output tokens',
      'Cached input tokens',
      'Requests',
      'Last used',
      'Providers',
    ]);
    const rowWithOptionalColumns = usageRowFor('Optional columns app');
    const cached = within(rowWithOptionalColumns).getByText('1.2k');
    expect(cached).not.toHaveAttribute('title');
    expect(cached).toHaveAttribute('aria-label', '1.2k (1,234 tokens)');
    expect(cached).toHaveAttribute('tabindex', '0');
    expect(
      within(rowWithOptionalColumns).getByText('Exact value: 1,234 tokens'),
    ).toHaveClass('sr-only');
    const providersCell = within(rowWithOptionalColumns).getByText(
      'DeepSeek, Future-provider',
    );
    expect(providersCell).toHaveAttribute('title', 'DeepSeek, Future-provider');

    await user.hover(cached);
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      '1,234 tokens',
    );
    await user.unhover(cached);

    await user.click(
      within(rowWithOptionalColumns).getByRole('button', {
        name: 'Show provider breakdown for Optional columns app',
      }),
    );
    const providerTable = screen.getByRole('table', {
      name: 'Token usage by provider for Optional columns app',
    });
    const deepseekRow = within(providerTable)
      .getByText('DeepSeek')
      .closest('tr');
    if (!deepseekRow) throw new Error('Missing DeepSeek provider row');
    expect(within(deepseekRow).getByText('1M')).not.toHaveAttribute('title');
    expect(within(deepseekRow).getByText('1M')).toHaveAttribute(
      'aria-label',
      '1M (999,950 tokens)',
    );
    expect(within(deepseekRow).getByText('1.3M')).not.toHaveAttribute('title');
    expect(within(deepseekRow).getByText('1.3M')).toHaveAttribute(
      'aria-label',
      '1.3M (1,250,000 tokens)',
    );
    expect(within(deepseekRow).getByText('133.6k')).not.toHaveAttribute(
      'title',
    );
    expect(within(deepseekRow).getByText('133.6k')).toHaveAttribute(
      'aria-label',
      '133.6k (133,624 tokens)',
    );
    expect(within(deepseekRow).getByText('1.2k')).not.toHaveAttribute('title');
    expect(within(deepseekRow).getByText('1.2k')).toHaveAttribute(
      'aria-label',
      '1.2k (1,234 tokens)',
    );
    expect(within(deepseekRow).getByText('2,000,000,000')).toBeInTheDocument();
  });

  test('Should render huge finite token counts compactly with exact accessible values', async () => {
    const maxExact = new Intl.NumberFormat('en-US').format(Number.MAX_VALUE);
    const session = makeSession({ id: SESSION_ID, title: 'Huge tokens app' });
    seedMockSession({
      session,
      usage: {
        total_tokens: 1e21,
        input_tokens: 1e24,
        output_tokens: 1e30,
        cached_input_tokens: Number.MAX_VALUE,
        request_count: 1234,
        last_used_at: '2026-12-20T08:00:00Z',
        by_provider: [
          makeProviderUsage({
            provider: 'deepseek',
            total_tokens: Number.MAX_VALUE,
            input_tokens: 1e30,
            output_tokens: 1e21,
            cached_input_tokens: 1e24,
            request_count: 5,
            last_used_at: '2026-12-20T08:00:00Z',
          }),
        ],
      },
    });
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    const row = await waitFor(() => usageRowFor('Huge tokens app'));
    expect(row.textContent).not.toMatch(/[eE][+-]|Infinity|NaN/);

    const visibleHuge = within(row).getAllByText('1000000B+');
    expect(visibleHuge).toHaveLength(3);
    for (const cell of visibleHuge) {
      expect(cell).not.toHaveAttribute('title');
      expect(cell).toHaveAttribute('tabindex', '0');
      expect(cell.getAttribute('aria-label')).toMatch(
        /^1000000B\+ \(.+ tokens\)$/,
      );
    }
    const oneE21Exact = '1,000,000,000,000,000,000,000';
    const oneE21Trigger = within(row).getByRole('button', {
      name: `1000000B+ (${oneE21Exact} tokens)`,
    });
    expect(
      within(row).getByText(`Exact value: ${oneE21Exact} tokens`),
    ).toHaveClass('sr-only');
    await user.hover(oneE21Trigger);
    const tooltip = await screen.findByRole('tooltip');
    expect(tooltip).toHaveTextContent(`${oneE21Exact} tokens`);
    expect(document.querySelectorAll('[role="tooltip"]')).toHaveLength(1);
    await user.unhover(oneE21Trigger);
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Token usage columns' }),
    );
    await user.click(
      screen.getByRole('checkbox', { name: 'Cached input tokens' }),
    );
    await user.click(screen.getByRole('checkbox', { name: 'Providers' }));
    const rowWithOptionalColumns = usageRowFor('Huge tokens app');
    expect(rowWithOptionalColumns.textContent).not.toMatch(
      /[eE][+-]|Infinity|NaN/,
    );
    expect(
      within(rowWithOptionalColumns).getAllByText('1000000B+'),
    ).toHaveLength(4);
    expect(
      within(rowWithOptionalColumns).getByText('DeepSeek'),
    ).toBeInTheDocument();

    await user.click(
      within(rowWithOptionalColumns).getByRole('button', {
        name: 'Show provider breakdown for Huge tokens app',
      }),
    );
    const providerTable = screen.getByRole('table', {
      name: 'Token usage by provider for Huge tokens app',
    });
    const providerRow = within(providerTable)
      .getByText('DeepSeek')
      .closest('tr');
    if (!providerRow) throw new Error('Missing provider row');
    expect(providerTable.textContent).not.toMatch(/[eE][+-]|Infinity|NaN/);
    expect(within(providerRow).getAllByText('1000000B+')).toHaveLength(4);
    const maxTrigger = within(providerRow).getByRole('button', {
      name: `1000000B+ (${maxExact} tokens)`,
    });
    expect(maxTrigger).not.toHaveAttribute('title');
    expect(
      within(providerRow).getByText(`Exact value: ${maxExact} tokens`),
    ).toHaveClass('sr-only');
    await user.hover(maxTrigger);
    const maxTooltip = await screen.findByRole('tooltip');
    expect(maxTooltip).toHaveTextContent(`${maxExact} tokens`);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should render a compact semantic table with sticky header, truncated title and tabular numbers', async () => {
    const longTitle =
      'A very long session title that must truncate inside the compact token usage table without causing page overflow';
    const session = makeSession({ id: SESSION_ID, title: longTitle });
    seedMockSession({
      session,
      usage: {
        total_tokens: 1_234_567,
        input_tokens: 1_000_000,
        output_tokens: 234_567,
        cached_input_tokens: 99_999,
        request_count: 12_345,
        last_used_at: '2026-12-20T08:00:00Z',
        by_provider: [
          makeProviderUsage({ provider: 'deepseek' }),
          makeProviderUsage({ provider: 'future-provider' }),
        ],
      },
    });

    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    const table = await screen.findByRole('table', {
      name: 'Token usage by session',
    });
    expect(table.tagName).toBe('TABLE');
    expect(table.querySelector('caption')).toHaveTextContent(
      'Token usage by session',
    );
    expect(table.querySelector('thead')).not.toBeNull();
    expect(table.querySelector('tbody')).not.toBeNull();
    expect(table.querySelectorAll('th[scope="col"]').length).toBe(7);
    expect(usageHeaders()).toEqual(DEFAULT_HEADERS);
    const thead = table.querySelector('thead');
    expect(thead?.className).toContain('sticky');
    expect(thead?.className).toContain('top-0');

    const scrollContainer = table.closest('[data-admin-usage-scroll]');
    expect(scrollContainer).not.toBeNull();
    if (!scrollContainer) throw new Error('Missing usage scroll container');
    expect(scrollContainer.className).toContain('overflow-auto');
    expect(scrollContainer.className).toContain('max-h-80');
    expect(scrollContainer.className).toContain('min-w-0');

    const row = await waitFor(() => usageRowFor(longTitle));
    expect(within(row).getByRole('rowheader')).toBeInTheDocument();
    const titleSpan = within(row).getByText(longTitle);
    expect(titleSpan).toHaveAttribute('title', longTitle);
    expect(titleSpan.className).toContain('truncate');
    expect(titleSpan.className).toContain('max-w-56');
    const shortId = within(row).getByText('11111111…');
    expect(shortId.tagName).toBe('CODE');
    expect(shortId).toHaveAttribute('title', SESSION_ID);
    expect(within(row).getByText(`Full session ID: ${SESSION_ID}`)).toHaveClass(
      'sr-only',
    );

    const totalValue = within(row).getByText('1.2M');
    expect(totalValue).not.toHaveAttribute('title');
    expect(totalValue).toHaveAttribute('aria-label', '1.2M (1,234,567 tokens)');
    expect(totalValue).toHaveAttribute('tabindex', '0');
    const totalCell = totalValue.closest('td');
    expect(totalCell).not.toBeNull();
    expect(totalCell?.getAttribute('data-usage-column')).toBe('total_tokens');
    expect(totalCell?.className).toContain('text-right');
    expect(totalCell?.className).toContain('tabular-nums');
    expect(within(row).getByText('1M')).not.toHaveAttribute('title');
    expect(within(row).getByText('1M')).toHaveAttribute(
      'aria-label',
      '1M (1,000,000 tokens)',
    );
    expect(within(row).getByText('234.6k')).not.toHaveAttribute('title');
    expect(within(row).getByText('234.6k')).toHaveAttribute(
      'aria-label',
      '234.6k (234,567 tokens)',
    );
    expect(within(row).getByText('12,345')).toBeInTheDocument();
    expect(
      within(row).getByText('Dec 20, 2026, 8:00 AM UTC'),
    ).toBeInTheDocument();
    expect(within(row).queryByText('100k')).not.toBeInTheDocument();
    expect(
      within(table).getByRole('columnheader', { name: 'Requests' }).className,
    ).toContain('text-right');
    expect(
      within(table).getByRole('columnheader', { name: 'Session' }).className,
    ).toContain('text-left');

    const providerButton = within(row).getByRole('button', {
      name: `Show provider breakdown for ${longTitle}`,
    });
    expect(providerButton).toHaveTextContent('Providers (2)');
    expect(providerButton).toHaveAttribute('aria-expanded', 'false');
  });

  test('Should open Columns with keyboard, toggle columns live, lock Session, reset and close on Escape', async () => {
    const session = makeSession({ id: SESSION_ID, title: 'Columns app' });
    seedMockSession({
      session,
      usage: {
        total_tokens: 1000,
        input_tokens: 600,
        output_tokens: 400,
        cached_input_tokens: 250,
        request_count: 7,
        last_used_at: '2026-12-20T08:00:00Z',
        by_provider: [
          makeProviderUsage({ provider: 'deepseek' }),
          makeProviderUsage({ provider: 'future-provider' }),
        ],
      },
    });
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    const table = await screen.findByRole('table', {
      name: 'Token usage by session',
    });
    await waitFor(() => usageRowFor('Columns app'));
    const trigger = screen.getByRole('button', { name: 'Token usage columns' });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).toHaveAttribute('aria-haspopup', 'dialog');
    expect(trigger.className).toContain('focus-visible:ring');
    trigger.focus();
    expect(trigger).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    const dialog = await screen.findByRole('dialog', {
      name: 'Show token usage columns',
    });
    expect(trigger).toHaveAttribute('aria-controls', dialog.id);

    const sessionCheckbox = within(dialog).getByRole('checkbox', {
      name: /Session/,
    });
    expect(sessionCheckbox).toBeChecked();
    expect(sessionCheckbox).toBeDisabled();
    expect(
      within(dialog).getByText('Session cannot be hidden.'),
    ).toBeInTheDocument();
    expect(within(dialog).getByText('8 optional columns')).toBeInTheDocument();
    const ownerCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Owner',
    });
    const totalCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Total tokens',
    });
    const cachedCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Cached input tokens',
    });
    const providersCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Providers',
    });
    expect(ownerCheckbox).toBeChecked();
    expect(totalCheckbox).toBeChecked();
    expect(cachedCheckbox).not.toBeChecked();
    expect(providersCheckbox).not.toBeChecked();

    await user.tab();
    expect(ownerCheckbox).toHaveFocus();
    await user.tab();
    expect(totalCheckbox).toHaveFocus();
    await user.keyboard(' ');
    expect(totalCheckbox).not.toBeChecked();
    expect(
      within(table).queryByRole('columnheader', { name: 'Total tokens' }),
    ).not.toBeInTheDocument();
    expect(within(usageRowFor('Columns app')).queryByText('1k')).toBeNull();
    const storedAfterToggle = JSON.parse(
      localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY) ?? '{}',
    );
    expect(storedAfterToggle).toMatchObject({ version: 2 });
    expect(storedAfterToggle.visible).not.toContain('total_tokens');

    await user.click(totalCheckbox);
    expect(totalCheckbox).toBeChecked();
    expect(
      within(table).getByRole('columnheader', { name: 'Total tokens' }),
    ).toBeInTheDocument();
    const restoredTotal = within(usageRowFor('Columns app')).getByText('1k');
    expect(restoredTotal).not.toHaveAttribute('title');
    expect(restoredTotal).toHaveAttribute('aria-label', '1k (1,000 tokens)');
    expect(restoredTotal).toHaveAttribute('tabindex', '0');

    await user.click(cachedCheckbox);
    expect(
      within(table).getByRole('columnheader', { name: 'Cached input tokens' }),
    ).toBeInTheDocument();
    expect(
      within(usageRowFor('Columns app')).getByText('250'),
    ).toBeInTheDocument();

    fireEvent.click(sessionCheckbox);
    expect(sessionCheckbox).toBeChecked();
    expect(
      within(table).getByRole('columnheader', { name: 'Session' }),
    ).toBeInTheDocument();

    await user.click(providersCheckbox);
    expect(
      within(table).getByRole('columnheader', { name: 'Providers' }),
    ).toBeInTheDocument();
    const providersCell = within(usageRowFor('Columns app')).getByText(
      'DeepSeek, Future-provider',
    );
    expect(providersCell).toHaveAttribute('title', 'DeepSeek, Future-provider');

    cachedCheckbox.focus();
    expect(cachedCheckbox).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(
      screen.queryByRole('dialog', { name: 'Show token usage columns' }),
    ).not.toBeInTheDocument();
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).toHaveFocus();

    await user.keyboard(' ');
    expect(
      await screen.findByRole('dialog', { name: 'Show token usage columns' }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('heading', { name: 'Admin console' }));
    expect(
      screen.queryByRole('dialog', { name: 'Show token usage columns' }),
    ).not.toBeInTheDocument();

    await user.click(trigger);
    const reopenedDialog = screen.getByRole('dialog', {
      name: 'Show token usage columns',
    });
    expect(
      within(reopenedDialog).getByRole('checkbox', {
        name: 'Cached input tokens',
      }),
    ).toBeChecked();
    expect(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY)).not.toBeNull();
    await user.click(
      within(reopenedDialog).getByRole('button', {
        name: 'Reset to defaults',
      }),
    );
    expect(
      within(reopenedDialog).getByRole('checkbox', {
        name: 'Cached input tokens',
      }),
    ).not.toBeChecked();
    expect(
      within(reopenedDialog).getByRole('checkbox', { name: 'Providers' }),
    ).not.toBeChecked();
    expect(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY)).toBeNull();
    expect(usageHeaders()).toEqual(DEFAULT_HEADERS);
    expect(
      within(usageRowFor('Columns app')).queryByText('250'),
    ).not.toBeInTheDocument();
    expectNoSessionsManagementUi();
  });

  test('Should restore persisted columns after remount and fall back safely for invalid stored config', async () => {
    const session = makeSession({ id: SESSION_ID, title: 'Restore app' });
    seedMockSession({
      session,
      usage: {
        total_tokens: 1000,
        input_tokens: 600,
        output_tokens: 400,
        cached_input_tokens: 250,
        request_count: 7,
        by_provider: [makeProviderUsage({ provider: 'deepseek' })],
      },
    });
    localStorage.setItem(
      USAGE_COLUMNS_STORAGE_KEY,
      JSON.stringify({
        version: 2,
        visible: ['session', 'cached_input_tokens', 'providers'],
      }),
    );
    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    expect(usageHeaders()).toEqual([
      'Session',
      'Cached input tokens',
      'Providers',
    ]);
    const restoreRow = await waitFor(() => usageRowFor('Restore app'));
    expect(within(restoreRow).getByText('250')).toBeInTheDocument();
    expect(within(restoreRow).getByText('DeepSeek')).toBeInTheDocument();
    await user.click(
      screen.getByRole('button', { name: 'Token usage columns' }),
    );
    expect(
      screen.getByRole('checkbox', { name: 'Cached input tokens' }),
    ).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Providers' })).toBeChecked();
    expect(
      screen.getByRole('checkbox', { name: 'Total tokens' }),
    ).not.toBeChecked();
    view.unmount();

    for (const invalid of [
      '{not json',
      JSON.stringify({ version: 99, visible: ['session', 'providers'] }),
      JSON.stringify({ version: 2, visible: ['unknown', 'unknown'] }),
      JSON.stringify(['session', 'providers']),
    ]) {
      localStorage.setItem(USAGE_COLUMNS_STORAGE_KEY, invalid);
      const fallbackView = renderRoutes(createRoutes, {
        route: '/admin',
        auth: 'admin',
      });
      const fallbackTable = await screen.findByRole('table', {
        name: 'Token usage by session',
      });
      expect(usageHeaders(), invalid).toEqual(DEFAULT_HEADERS);
      expect(
        within(fallbackTable).queryByRole('columnheader', {
          name: 'Cached input tokens',
        }),
      ).not.toBeInTheDocument();
      fallbackView.unmount();
    }
  });

  test('Should keep column toggles working when localStorage access throws', async () => {
    const session = makeSession({ id: SESSION_ID, title: 'Storage app' });
    seedMockSession({
      session,
      usage: {
        total_tokens: 1000,
        input_tokens: 600,
        output_tokens: 400,
        cached_input_tokens: 250,
        request_count: 7,
        by_provider: [makeProviderUsage({ provider: 'deepseek' })],
      },
    });
    const getItemSpy = vi
      .spyOn(Storage.prototype, 'getItem')
      .mockImplementation(() => {
        throw new Error('denied');
      });
    const setItemSpy = vi
      .spyOn(Storage.prototype, 'setItem')
      .mockImplementation(() => {
        throw new Error('denied');
      });
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    expect(usageHeaders()).toEqual(DEFAULT_HEADERS);
    await user.click(
      screen.getByRole('button', { name: 'Token usage columns' }),
    );
    await user.click(
      screen.getByRole('checkbox', { name: 'Cached input tokens' }),
    );
    expect(usageHeaders()).toContain('Cached input tokens');
    const storageRow = await waitFor(() => usageRowFor('Storage app'));
    expect(within(storageRow).getByText('250')).toBeInTheDocument();
    getItemSpy.mockRestore();
    setItemSpy.mockRestore();
  });

  test('Should keep persisted usage column selection across auto and manual refresh', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
    vi.setSystemTime(new Date('2026-12-20T08:15:00Z'));
    const session = makeSession({
      id: SESSION_ID,
      title: 'Refresh columns app',
    });
    let usageCalls = 0;
    const listSessions = vi
      .fn<ConsoleApi['listSessions']>()
      .mockResolvedValue({ sessions: [session], limit: 10 });
    const getSessionConfig = vi
      .fn<ConsoleApi['getSessionConfig']>()
      .mockRejectedValue(new Error('should not fetch session configs'));
    const getUsageSessions = vi
      .fn<ConsoleApi['getUsageSessions']>()
      .mockImplementation(async () => {
        usageCalls += 1;
        return makeUsageSessionsResponse({
          providers: ['deepseek'],
          sessions: [
            makeSessionUsage({
              session_id: SESSION_ID,
              session_title: session.title,
              owner_id: MOCK_ADMIN_USER.id,
              owner_username: MOCK_ADMIN_USER.username,
              total_tokens: usageCalls * 1000,
              input_tokens: 50,
              output_tokens: 50,
              cached_input_tokens: 25,
              request_count: 2,
              last_used_at: '2026-12-20T08:00:00Z',
              by_provider: [makeProviderUsage({ provider: 'deepseek' })],
            }),
          ],
        });
      });
    const api: ConsoleApi = {
      ...consoleApi,
      listSessions,
      getSessionConfig,
      getAdminOverview: vi
        .fn<ConsoleApi['getAdminOverview']>()
        .mockResolvedValue(mockOverviewPayload),
      listAdminUsers: vi
        .fn<ConsoleApi['listAdminUsers']>()
        .mockResolvedValue({ users: [], total: 0 }),
      getUsageSessions,
    };
    renderWithProviders(<AdminPage api={api} />, { auth: 'admin' });
    expect((await screen.findAllByText('1k')).length).toBeGreaterThan(0);
    expect(
      within(usageRowFor('Refresh columns app')).getByText('1k'),
    ).not.toHaveAttribute('title');
    expect(
      within(usageRowFor('Refresh columns app')).getByText('1k'),
    ).toHaveAttribute('aria-label', '1k (1,000 tokens)');

    const trigger = screen.getByRole('button', { name: 'Token usage columns' });
    await act(async () => {
      fireEvent.click(trigger);
    });
    await act(async () => {
      fireEvent.click(
        screen.getByRole('checkbox', { name: 'Cached input tokens' }),
      );
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('checkbox', { name: 'Requests' }));
    });
    expect(usageHeaders()).toContain('Cached input tokens');
    expect(usageHeaders()).not.toContain('Requests');
    expect(
      within(usageRowFor('Refresh columns app')).getByText('25'),
    ).toBeInTheDocument();
    expect(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY)).toContain(
      'cached_input_tokens',
    );

    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect((await screen.findAllByText('2k')).length).toBeGreaterThan(0);
    expect(
      within(usageRowFor('Refresh columns app')).getByText('2k'),
    ).not.toHaveAttribute('title');
    expect(
      within(usageRowFor('Refresh columns app')).getByText('2k'),
    ).toHaveAttribute('aria-label', '2k (2,000 tokens)');
    expect(usageHeaders()).toContain('Cached input tokens');
    expect(usageHeaders()).not.toContain('Requests');

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    });
    expect((await screen.findAllByText('3k')).length).toBeGreaterThan(0);
    expect(
      within(usageRowFor('Refresh columns app')).getByText('3k'),
    ).not.toHaveAttribute('title');
    expect(
      within(usageRowFor('Refresh columns app')).getByText('3k'),
    ).toHaveAttribute('aria-label', '3k (3,000 tokens)');
    expect(usageHeaders()).toContain('Cached input tokens');
    expect(usageHeaders()).not.toContain('Requests');
    expect(getSessionConfig).not.toHaveBeenCalled();
    expect(listSessions).not.toHaveBeenCalled();
  });

  test('Should show empty states and render unsafe session titles as plain text without links', async () => {
    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    expect(await screen.findByText('No token usage yet')).toBeInTheDocument();
    expect(
      await screen.findByText('Configured providers: DeepSeek'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled();
    expectNoSessionsManagementUi();

    const unsafe = makeSession({
      id: SESSION_ID,
      title: '<img src=x onerror=alert(1)>',
      published_url: 'javascript:alert(1)',
    });
    seedMockSession({ session: unsafe });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(
      await screen.findByRole('table', { name: 'Token usage by session' }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        within(usageTable()).getByText('<img src=x onerror=alert(1)>'),
      ).toBeInTheDocument(),
    );
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('link', { name: /Open published/ }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Manage routes')).not.toBeInTheDocument();
  });

  test('Should show token usage error with Retry and keep session titles best-effort when the session list fails', async () => {
    const session = makeSession({ id: SESSION_ID, title: 'Retry app' });
    seedMockSession({
      session,
      usage: {
        by_provider: [makeProviderUsage({ provider: 'deepseek' })],
      },
    });
    let usageCalls = 0;
    worker.use(
      http.get(usageUrl, () => {
        usageCalls += 1;
        if (usageCalls === 1) {
          return errorEnvelope(500, 'internal_error', 'Usage failed.');
        }
        return HttpResponse.json(
          makeUsageSessionsResponse({
            sessions: [
              makeSessionUsage({
                session_id: session.id,
                session_title: session.title,
                owner_id: MOCK_ADMIN_USER.id,
                owner_username: MOCK_ADMIN_USER.username,
                by_provider: [makeProviderUsage({ provider: 'deepseek' })],
              }),
            ],
          }),
        );
      }),
    );
    const user = userEvent.setup();
    const firstView = renderRoutes(createRoutes, {
      route: '/admin',
      auth: 'admin',
    });
    expect(
      await screen.findByText('Could not load token usage'),
    ).toBeInTheDocument();
    expectNoSessionsManagementUi();
    await user.click(
      screen.getByRole('button', { name: 'Retry loading token usage' }),
    );
    expect(
      await screen.findByRole('table', { name: 'Token usage by session' }),
    ).toBeInTheDocument();
    expect(await waitFor(() => usageRowFor('Retry app'))).toBeInTheDocument();
    expect(
      screen.queryByText('Could not load token usage'),
    ).not.toBeInTheDocument();
    expect(usageCalls).toBe(2);
    firstView.unmount();

    let usersCalls = 0;
    const listAdminUsers = vi
      .fn<ConsoleApi['listAdminUsers']>()
      .mockImplementation(async () => {
        usersCalls += 1;
        if (usersCalls === 1) throw new Error('offline users');
        return { users: [], total: 0 };
      });
    let usageTitleCalls = 0;
    const getUsageSessions = vi
      .fn<ConsoleApi['getUsageSessions']>()
      .mockImplementation(async () => {
        usageTitleCalls += 1;
        return makeUsageSessionsResponse({
          sessions: [
            makeSessionUsage({
              session_id: SESSION_ID,
              ...(usageTitleCalls > 1
                ? { session_title: 'Recovered app' }
                : {}),
            }),
          ],
        });
      });
    const api: ConsoleApi = {
      ...consoleApi,
      listAdminUsers,
      getUsageSessions,
    };
    const view = renderWithProviders(<AdminPage api={api} />, {
      auth: 'admin',
    });
    expect(
      await screen.findByRole('table', { name: 'Token usage by session' }),
    ).toBeInTheDocument();
    expect(within(usageTable()).getByText(SESSION_ID)).toBeInTheDocument();
    expect(
      screen.queryByText('Could not load sessions'),
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(
      await waitFor(() => usageRowFor('Recovered app')),
    ).toBeInTheDocument();
    view.unmount();
  });

  test('Should auto-refresh every 10s while visible, avoid overlaps, pause hidden and resume', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
    vi.setSystemTime(new Date('2026-12-20T08:15:00Z'));
    const session = makeSession({ id: SESSION_ID, title: 'Poll app' });
    let usageCalls = 0;
    let listCalls = 0;
    const pendingSecond = deferred<UsageSessionsResponse>();
    const listSessions = vi
      .fn<ConsoleApi['listSessions']>()
      .mockImplementation(async () => {
        listCalls += 1;
        return { sessions: [session], limit: 10 };
      });
    const getUsageSessions = vi
      .fn<ConsoleApi['getUsageSessions']>()
      .mockImplementation(() => {
        usageCalls += 1;
        if (usageCalls === 1) {
          return Promise.resolve(
            makeUsageSessionsResponse({
              sessions: [
                makeSessionUsage({
                  session_id: SESSION_ID,
                  by_provider: [makeProviderUsage({ total_tokens: 100 })],
                  total_tokens: 100,
                }),
              ],
            }),
          );
        }
        if (usageCalls === 2) return pendingSecond.promise;
        return Promise.resolve(
          makeUsageSessionsResponse({
            sessions: [
              makeSessionUsage({
                session_id: SESSION_ID,
                by_provider: [makeProviderUsage({ total_tokens: 300 })],
                total_tokens: 300,
              }),
            ],
          }),
        );
      });
    const api: ConsoleApi = {
      ...consoleApi,
      listSessions,
      getAdminOverview: vi
        .fn<ConsoleApi['getAdminOverview']>()
        .mockResolvedValue(mockOverviewPayload),
      listAdminUsers: vi
        .fn<ConsoleApi['listAdminUsers']>()
        .mockResolvedValue({ users: [], total: 0 }),
      getUsageSessions,
    };
    renderWithProviders(<AdminPage api={api} />, { auth: 'admin' });

    expect((await screen.findAllByText('100')).length).toBeGreaterThan(0);
    expect(listCalls).toBe(0);
    expect(usageCalls).toBe(1);
    expect(
      await screen.findByText(/Last updated 08:15:00 UTC\./),
    ).toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(usageCalls).toBe(2);
    expect(screen.getByText('Refreshing…')).toBeInTheDocument();
    expect(screen.getAllByText('100').length).toBeGreaterThan(0);

    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(usageCalls).toBe(2);

    await act(async () => {
      pendingSecond.resolve(
        makeUsageSessionsResponse({
          sessions: [
            makeSessionUsage({
              session_id: SESSION_ID,
              by_provider: [makeProviderUsage({ total_tokens: 250 })],
              total_tokens: 250,
            }),
          ],
        }),
      );
    });
    expect((await screen.findAllByText('250')).length).toBeGreaterThan(0);
    expect(screen.queryByText('Refreshing…')).not.toBeInTheDocument();

    await act(async () => {
      setDocumentVisibility('hidden');
    });
    expect(
      screen.getByText(/Auto-refresh paused while hidden/),
    ).toBeInTheDocument();
    await act(async () => {
      vi.advanceTimersByTime(20_000);
    });
    expect(usageCalls).toBe(2);

    await act(async () => {
      setDocumentVisibility('visible');
    });
    expect((await screen.findAllByText('300')).length).toBeGreaterThan(0);
    expect(usageCalls).toBe(3);
    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(usageCalls).toBe(4);

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    });
    await waitFor(() => expect(usageCalls).toBe(5));
  });

  test('Should keep last good data and show a refresh warning when a refresh fails', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
    vi.setSystemTime(new Date('2026-12-20T08:15:00Z'));
    const session = makeSession({ id: SESSION_ID, title: 'Stale app' });
    let usageCalls = 0;
    const listSessions = vi
      .fn<ConsoleApi['listSessions']>()
      .mockResolvedValue({ sessions: [session], limit: 10 });
    const getUsageSessions = vi
      .fn<ConsoleApi['getUsageSessions']>()
      .mockImplementation(async () => {
        usageCalls += 1;
        if (usageCalls === 1) {
          return makeUsageSessionsResponse({
            sessions: [
              makeSessionUsage({
                session_id: SESSION_ID,
                by_provider: [makeProviderUsage({ total_tokens: 90 })],
                total_tokens: 90,
              }),
            ],
          });
        }
        if (usageCalls === 2) {
          throw new Error('offline refresh');
        }
        return makeUsageSessionsResponse({
          sessions: [
            makeSessionUsage({
              session_id: SESSION_ID,
              by_provider: [makeProviderUsage({ total_tokens: 200 })],
              total_tokens: 200,
            }),
          ],
        });
      });
    const api: ConsoleApi = {
      ...consoleApi,
      listSessions,
      getAdminOverview: vi
        .fn<ConsoleApi['getAdminOverview']>()
        .mockResolvedValue(mockOverviewPayload),
      listAdminUsers: vi
        .fn<ConsoleApi['listAdminUsers']>()
        .mockResolvedValue({ users: [], total: 0 }),
      getUsageSessions,
    };
    renderWithProviders(<AdminPage api={api} />, { auth: 'admin' });
    expect((await screen.findAllByText('90')).length).toBeGreaterThan(0);
    expect(
      await screen.findByText(/Last updated 08:15:00 UTC\./),
    ).toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(
      await screen.findByText('Could not refresh token usage'),
    ).toBeInTheDocument();
    expect(screen.getAllByText('90').length).toBeGreaterThan(0);
    expect(screen.queryByText('Refreshing…')).not.toBeInTheDocument();

    await act(async () => {
      fireEvent.click(
        screen.getByRole('button', { name: 'Retry refreshing token usage' }),
      );
    });
    expect((await screen.findAllByText('200')).length).toBeGreaterThan(0);
    expect(
      screen.queryByText('Could not refresh token usage'),
    ).not.toBeInTheDocument();
  });

  test('Should abort in-flight admin requests on unmount', async () => {
    const overviewSignal =
      deferred<Awaited<ReturnType<ConsoleApi['getAdminOverview']>>>();
    const usageSignal = deferred<UsageSessionsResponse>();
    const signals: AbortSignal[] = [];
    const api: ConsoleApi = {
      ...consoleApi,
      getAdminOverview: (signal?: AbortSignal) => {
        if (signal) signals.push(signal);
        return overviewSignal.promise;
      },
      getUsageSessions: (options) => {
        const signal =
          options !== undefined &&
          typeof options === 'object' &&
          'aborted' in options
            ? options
            : options?.signal;
        if (signal) signals.push(signal);
        return usageSignal.promise;
      },
    };
    const { unmount } = renderWithProviders(<AdminPage api={api} />, {
      auth: 'admin',
    });
    await waitFor(() => expect(signals.length).toBeGreaterThanOrEqual(2));
    unmount();
    expect(signals.every((signal) => signal.aborted)).toBe(true);
    await act(async () => {
      usageSignal.resolve(makeUsageSessionsResponse());
    });
  });

  test('Should expose accessible keyboard-operable navigation and no mobile overflow', async () => {
    await page.viewport(390, 844);
    const session = makeSession({
      id: SESSION_ID,
      title:
        'Very long session title that should wrap without horizontal overflow on small screens',
      published_url: publishedUrl(SESSION_ID),
    });
    seedMockSession({
      session,
      routeNames: ['long-route-alias-name'],
      usage: { by_provider: [makeProviderUsage({ provider: 'deepseek' })] },
    });
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    const table = await screen.findByRole('table', {
      name: 'Token usage by session',
    });
    const titleSpan = await waitFor(() =>
      within(table).getByText(session.title),
    );
    expect(titleSpan).toHaveAttribute('title', session.title);
    expect(titleSpan.className).toContain('truncate');
    const scrollContainer = table.closest('[data-admin-usage-scroll]');
    expect(scrollContainer).not.toBeNull();
    if (!scrollContainer) throw new Error('Missing usage scroll container');
    expect(scrollContainer.className).toContain('overflow-auto');
    expect(scrollContainer.className).toContain('max-h-80');
    expect(scrollContainer.scrollWidth).toBeGreaterThan(
      scrollContainer.clientWidth,
    );
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    expectNoSessionsManagementUi();

    const columnsTrigger = screen.getByRole('button', {
      name: 'Token usage columns',
    });
    await user.click(columnsTrigger);
    expect(
      screen.getByRole('dialog', { name: 'Show token usage columns' }),
    ).toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    await user.keyboard('{Escape}');
    expect(columnsTrigger).toHaveFocus();

    const builderLink = screen.getByRole('link', { name: 'Switch to Builder' });
    expect(builderLink.className).toContain('focus-visible:ring');
    builderLink.focus();
    expect(builderLink).toHaveFocus();
    await user.click(builderLink);
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();

    await user.click(
      await screen.findByRole('link', { name: 'Admin console' }),
    );
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    expect(
      await screen.findByText(
        'Monitor platform health, capacity, and provider token usage across all accounts.',
      ),
    ).toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should show the fixed read-only token limit note and Limit reached indicator only at or above the limit', async () => {
    const atLimit = makeSession({
      id: SESSION_ID,
      title: 'At limit app',
      updated_at: '2026-12-20T09:00:00Z',
    });
    const overLimit = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Over limit app',
      updated_at: '2026-12-20T08:00:00Z',
    });
    const belowId = '33333333-3333-4333-8333-333333333333';
    const belowLimit = makeSession({
      id: belowId,
      title: 'Below limit app',
      updated_at: '2026-12-20T07:00:00Z',
    });
    const seed = (
      session: ReturnType<typeof makeSession>,
      totalTokens: number,
    ) => {
      seedMockSession({
        session,
        usage: {
          total_tokens: totalTokens,
          input_tokens: totalTokens,
          output_tokens: 0,
          cached_input_tokens: 0,
          request_count: 1,
          last_used_at: '2026-12-20T08:00:00Z',
          by_provider: [
            makeProviderUsage({
              provider: 'deepseek',
              input_tokens: totalTokens,
              output_tokens: 0,
              cached_input_tokens: 0,
              total_tokens: totalTokens,
              request_count: 1,
            }),
          ],
        },
      });
    };
    seed(atLimit, 100_000_000);
    seed(overLimit, 160_000_000);
    seed(belowLimit, 99_999_999);
    const user = userEvent.setup();

    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    await screen.findByRole('table', { name: 'Token usage by session' });

    const note = await screen.findByText(
      'Fixed limit: 100M tokens per session',
    );
    expect(note).toBeVisible();
    expect(note).toHaveAttribute('data-admin-fixed-token-limit', 'true');
    expect(note.tagName).toBe('P');
    expect(note.querySelector('input, button, select, textarea')).toBeNull();
    expect(document.querySelectorAll('input, textarea')).toHaveLength(0);
    const limitEditControls = screen
      .getAllByRole('button')
      .filter((button) =>
        /(edit|change|update|configure|save|apply).*(limit|cap)|(limit|cap).*(edit|change|update|configure|save|apply)/i.test(
          `${button.textContent ?? ''} ${button.getAttribute('aria-label') ?? ''}`,
        ),
      );
    expect(limitEditControls).toHaveLength(0);
    expect(
      document.querySelectorAll('[data-usage-limit-reached="true"]'),
    ).toHaveLength(2);

    const atRow = usageRowFor('At limit app');
    const overRow = usageRowFor('Over limit app');
    const belowRow = usageRowFor('Below limit app');
    expect(within(atRow).getByText('Limit reached')).toBeVisible();
    expect(within(overRow).getByText('Limit reached')).toBeVisible();
    expect(
      within(belowRow).queryByText('Limit reached'),
    ).not.toBeInTheDocument();
    expect(
      within(belowRow).queryByText('Limit reached'),
    ).not.toBeInTheDocument();

    // Existing compact table controls remain intact and read-only.
    await user.click(
      within(atRow).getByRole('button', {
        name: 'Show provider breakdown for At limit app',
      }),
    );
    expect(
      await screen.findByRole('table', {
        name: 'Token usage by provider for At limit app',
      }),
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole('button', { name: 'Token usage columns' }),
    );
    await user.click(screen.getByRole('checkbox', { name: 'Providers' }));
    expect(usageHeaders()).toContain('Providers');
    await user.keyboard('{Escape}');
    const refresh = screen.getByRole('button', { name: 'Refresh' });
    expect(refresh).toBeVisible();
    expect(refresh).toBeEnabled();
    expect(
      screen.getByText('Fixed limit: 100M tokens per session'),
    ).toBeVisible();
    expect(
      within(usageRowFor('At limit app')).getByText('Limit reached'),
    ).toBeVisible();
    expectNoSessionsManagementUi();
  });

  test('Should hide the fixed limit note and reached indicators when an older response omits session_token_limit', async () => {
    configureMockAdmin({ sessionTokenLimit: null });
    const session = makeSession({
      id: SESSION_ID,
      title: 'Legacy usage app',
      updated_at: '2026-12-20T09:00:00Z',
    });
    seedMockSession({
      session,
      usage: {
        total_tokens: 150_000_000,
        input_tokens: 150_000_000,
        output_tokens: 0,
        cached_input_tokens: 0,
        request_count: 2,
        last_used_at: '2026-12-20T08:00:00Z',
        by_provider: [
          makeProviderUsage({
            provider: 'deepseek',
            input_tokens: 150_000_000,
            output_tokens: 0,
            cached_input_tokens: 0,
            total_tokens: 150_000_000,
            request_count: 2,
          }),
        ],
      },
    });
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    await waitFor(() => usageRowFor('Legacy usage app'));

    expect(screen.queryByText(/Fixed limit:/)).not.toBeInTheDocument();
    expect(screen.queryByText('Limit reached')).not.toBeInTheDocument();
    expect(
      document.querySelector('[data-admin-fixed-token-limit="true"]'),
    ).toBeNull();
    expect(
      document.querySelectorAll('[data-usage-limit-reached="true"]'),
    ).toHaveLength(0);

    await user.click(
      within(usageRowFor('Legacy usage app')).getByRole('button', {
        name: 'Show provider breakdown for Legacy usage app',
      }),
    );
    expect(
      await screen.findByRole('table', {
        name: 'Token usage by provider for Legacy usage app',
      }),
    ).toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should keep the fixed limit note and reached indicator inside the mobile layout with local table scroll', async () => {
    await page.viewport(390, 844);
    const session = makeSession({
      id: SESSION_ID,
      title: 'Mobile limit app',
      updated_at: '2026-12-20T09:00:00Z',
    });
    seedMockSession({
      session,
      usage: {
        total_tokens: 100_000_000,
        input_tokens: 100_000_000,
        output_tokens: 0,
        cached_input_tokens: 0,
        request_count: 1,
        last_used_at: '2026-12-20T08:00:00Z',
        by_provider: [
          makeProviderUsage({
            provider: 'deepseek',
            input_tokens: 100_000_000,
            output_tokens: 0,
            cached_input_tokens: 0,
            total_tokens: 100_000_000,
            request_count: 1,
          }),
        ],
      },
    });
    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    const table = await screen.findByRole('table', {
      name: 'Token usage by session',
    });
    const note = await screen.findByText(
      'Fixed limit: 100M tokens per session',
    );
    expect(note).toBeVisible();
    expect(
      within(usageRowFor('Mobile limit app')).getByText('Limit reached'),
    ).toBeVisible();
    const noteRect = note.getBoundingClientRect();
    expect(noteRect.left).toBeGreaterThanOrEqual(0);
    expect(noteRect.right).toBeLessThanOrEqual(390);
    const scrollContainer = table.closest<HTMLElement>(
      '[data-admin-usage-scroll="true"]',
    );
    expect(scrollContainer).not.toBeNull();
    if (!scrollContainer) throw new Error('Missing usage scroll container');
    expect(scrollContainer.className).toContain('overflow-auto');
    expect(scrollContainer.scrollWidth).toBeGreaterThan(
      scrollContainer.clientWidth,
    );
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    expect(
      screen.getByRole('button', { name: 'Token usage columns' }),
    ).toBeVisible();
  });

  test('Should redirect to login with the admin path when admin requests return 401', async () => {
    worker.use(
      http.get(usageUrl, () =>
        errorEnvelope(401, 'not_authenticated', 'Authentication required.'),
      ),
    );
    const { router } = renderRoutes(createRoutes, {
      route: '/admin?view=usage',
      auth: 'admin',
    });
    expect(
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2Fadmin%3Fview%3Dusage');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(
      screen.queryByText('Could not load token usage'),
    ).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('not_authenticated');
  });
});
