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
import { SESSION_COLUMNS_STORAGE_KEY } from '@/features/admin/session-columns';
import { USAGE_COLUMNS_STORAGE_KEY } from '@/features/admin/usage-columns';
import type { UsageSessionsResponse } from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import { configureMockAdmin, seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  configUrl,
  makeProviderUsage,
  makeSession,
  makeSessionRouteConfig,
  makeSessionUsage,
  makeUsageSessionsResponse,
  OTHER_SESSION_ID,
  publishedUrl,
  SESSION_ID,
  sessionsUrl,
  usageUrl,
  worker,
} from '@/test/console-test-utils';
import { renderRoutes, renderWithProviders } from '@/test/render';
import AdminPage from './AdminPage';

const SESSION_DEFAULT_HEADERS = [
  'Session',
  'Status',
  'Published site',
  'Custom routes',
  'Updated',
  'Manage',
];

const DEFAULT_HEADERS = [
  'Session',
  'Total tokens',
  'Input tokens',
  'Output tokens',
  'Requests',
  'Last used',
];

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

function sessionsTable(): HTMLElement {
  return screen.getByRole('table', { name: 'Retained sessions' });
}

function sessionHeaders(): string[] {
  return within(sessionsTable())
    .getAllByRole('columnheader')
    .map((header) => header.textContent?.trim() ?? '');
}

function sessionRowFor(title: string): HTMLElement {
  const table = sessionsTable();
  const match = within(table).getByText(title);
  const row = match.closest('tr');
  if (!row) throw new Error(`No session row for ${title}`);
  return row;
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

beforeEach(async () => {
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
  test('Should render sessions, custom routes, provider-aware compact usage table and safe links', async () => {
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
      routeNames: ['my-shop', 'landing'],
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

    renderRoutes(createRoutes, { route: '/admin' });

    expect(screen.getByText('Loading sessions…')).toBeInTheDocument();
    expect(screen.getByText('Loading token usage…')).toBeInTheDocument();
    const sessionsSkeleton = document.querySelector(
      '[data-admin-sessions-skeleton]',
    );
    expect(sessionsSkeleton).not.toBeNull();
    expect(sessionsSkeleton?.className).toContain('rounded-lg');
    expect(sessionsSkeleton?.className).toContain('gap-2');

    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Sessions' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Token usage' }),
    ).toBeInTheDocument();
    const sessions = await screen.findByRole('table', {
      name: 'Retained sessions',
    });
    expect(sessionHeaders()).toEqual(SESSION_DEFAULT_HEADERS);
    expect(
      within(sessions).queryByRole('columnheader', { name: 'Created' }),
    ).not.toBeInTheDocument();
    expect(
      within(sessions).queryByRole('columnheader', { name: 'Last error' }),
    ).not.toBeInTheDocument();
    expect(within(sessions).getByText('Shop app')).toBeInTheDocument();
    expect(within(sessions).getByText('Fresh app')).toBeInTheDocument();
    expect(
      await screen.findByText(
        'Configured providers: DeepSeek, Future-provider',
      ),
    ).toBeInTheDocument();

    const shopCard = sessionRowFor('Shop app');
    expect(within(shopCard).getByText('11111111…')).toHaveAttribute(
      'title',
      SESSION_ID,
    );
    expect(
      within(shopCard).getByText(`Full session ID: ${SESSION_ID}`),
    ).toHaveClass('sr-only');
    expect(within(shopCard).getByText('Idle')).toBeInTheDocument();
    expect(
      within(shopCard).getByRole('link', {
        name: /Open published site for Shop app/,
      }),
    ).toHaveAttribute('href', publishedUrl(SESSION_ID));
    expect(
      await within(shopCard).findByText('2 custom routes'),
    ).toBeInTheDocument();
    expect(within(shopCard).getByText('/p/my-shop/')).toBeInTheDocument();
    expect(within(shopCard).getByText('/p/landing/')).toBeInTheDocument();
    expect(
      within(shopCard).getByText('Dec 20, 2026, 9:00 AM UTC'),
    ).toBeInTheDocument();
    expect(
      within(shopCard).getByRole('link', {
        name: 'Manage routes for Shop app',
      }),
    ).toHaveAttribute('href', `/admin/sessions/${SESSION_ID}`);
    expect(
      shopCard.querySelector('[data-session-column="created"]'),
    ).toBeNull();
    expect(
      shopCard.querySelector('[data-session-column="last_error"]'),
    ).toBeNull();

    const freshCard = sessionRowFor('Fresh app');
    expect(within(freshCard).getByText('Ready to delete')).toBeInTheDocument();
    expect(within(freshCard).getByText('Not published')).toBeInTheDocument();
    expect(
      await within(freshCard).findByText('0 custom routes'),
    ).toBeInTheDocument();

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

    const shopRow = usageRowFor('Shop app');
    expect(within(shopRow).getByText('Shop app')).toHaveAttribute(
      'title',
      'Shop app',
    );
    expect(within(shopRow).getByText('11111111…')).toHaveAttribute(
      'title',
      SESSION_ID,
    );
    const totalValue = within(shopRow).getByText('2M');
    expect(totalValue).toHaveAttribute('title', '2,000,075 tokens');
    expect(totalValue).toHaveAttribute('aria-label', '2M (2,000,075 tokens)');
    expect(totalValue).toHaveAttribute('tabindex', '0');
    expect(within(shopRow).getByText('2,000,075 tokens')).toHaveClass(
      'sr-only',
    );
    const inputValue = within(shopRow).getByText('1.3M');
    expect(inputValue).toHaveAttribute('title', '1,250,050 tokens');
    expect(within(shopRow).getByText('750k')).toHaveAttribute(
      'title',
      '750,025 tokens',
    );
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
    expect(providerTotal).toHaveAttribute('title', '2,000,000 tokens');
    expect(providerTotal).toHaveAttribute('tabindex', '0');
    expect(within(deepseekRow).getByText('1.3M')).toHaveAttribute(
      'title',
      '1,250,000 tokens',
    );
    expect(within(deepseekRow).getByText('750k')).toHaveAttribute(
      'title',
      '750,000 tokens',
    );
    expect(within(deepseekRow).getByText('400k')).toHaveAttribute(
      'title',
      '400,000 tokens',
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

    // Providers is also available as an optional configured column.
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
    renderRoutes(createRoutes, { route: '/admin' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    expect(usageHeaders()).toEqual(DEFAULT_HEADERS);
    const row = usageRowFor('Optional columns app');
    expect(within(row).getByText('1M')).toHaveAttribute(
      'title',
      '999,950 tokens',
    );
    expect(within(row).getByText('1.3M')).toHaveAttribute(
      'title',
      '1,250,000 tokens',
    );
    expect(within(row).getByText('133.6k')).toHaveAttribute(
      'title',
      '133,624 tokens',
    );
    // Requests stays a full grouped integer.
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
    expect(cached).toHaveAttribute('title', '1,234 tokens');
    expect(cached).toHaveAttribute('aria-label', '1.2k (1,234 tokens)');
    expect(cached).toHaveAttribute('tabindex', '0');
    expect(
      within(rowWithOptionalColumns).getByText('1,234 tokens'),
    ).toHaveClass('sr-only');
    // The Providers summary column keeps its provider labels/title unchanged.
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
    expect(within(deepseekRow).getByText('1M')).toHaveAttribute(
      'title',
      '999,950 tokens',
    );
    expect(within(deepseekRow).getByText('1.3M')).toHaveAttribute(
      'title',
      '1,250,000 tokens',
    );
    expect(within(deepseekRow).getByText('133.6k')).toHaveAttribute(
      'title',
      '133,624 tokens',
    );
    expect(within(deepseekRow).getByText('1.2k')).toHaveAttribute(
      'title',
      '1,234 tokens',
    );
    expect(within(deepseekRow).getByText('2,000,000,000')).toBeInTheDocument();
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

    renderRoutes(createRoutes, { route: '/admin' });
    const table = await screen.findByRole('table', {
      name: 'Token usage by session',
    });
    expect(table.tagName).toBe('TABLE');
    expect(table.querySelector('caption')).toHaveTextContent(
      'Token usage by session',
    );
    expect(table.querySelector('thead')).not.toBeNull();
    expect(table.querySelector('tbody')).not.toBeNull();
    expect(table.querySelectorAll('th[scope="col"]').length).toBe(6);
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

    const row = usageRowFor(longTitle);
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
    expect(totalValue).toHaveAttribute('title', '1,234,567 tokens');
    expect(totalValue).toHaveAttribute('aria-label', '1.2M (1,234,567 tokens)');
    expect(totalValue).toHaveAttribute('tabindex', '0');
    const totalCell = totalValue.closest('td');
    expect(totalCell).not.toBeNull();
    expect(totalCell?.getAttribute('data-usage-column')).toBe('total_tokens');
    expect(totalCell?.className).toContain('text-right');
    expect(totalCell?.className).toContain('tabular-nums');
    expect(within(row).getByText('1M')).toHaveAttribute(
      'title',
      '1,000,000 tokens',
    );
    expect(within(row).getByText('234.6k')).toHaveAttribute(
      'title',
      '234,567 tokens',
    );
    // Requests keeps full grouped formatting, not `k`/`M` abbreviation.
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
    renderRoutes(createRoutes, { route: '/admin' });
    const table = await screen.findByRole('table', {
      name: 'Token usage by session',
    });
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
    expect(within(dialog).getByText('7 optional columns')).toBeInTheDocument();
    const totalCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Total tokens',
    });
    const cachedCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Cached input tokens',
    });
    const providersCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Providers',
    });
    expect(totalCheckbox).toBeChecked();
    expect(cachedCheckbox).not.toBeChecked();
    expect(providersCheckbox).not.toBeChecked();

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
    expect(storedAfterToggle).toMatchObject({ version: 1 });
    expect(storedAfterToggle.visible).not.toContain('total_tokens');

    await user.click(totalCheckbox);
    expect(totalCheckbox).toBeChecked();
    expect(
      within(table).getByRole('columnheader', { name: 'Total tokens' }),
    ).toBeInTheDocument();
    const restoredTotal = within(usageRowFor('Columns app')).getByText('1k');
    expect(restoredTotal).toHaveAttribute('title', '1,000 tokens');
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
        version: 1,
        visible: ['session', 'cached_input_tokens', 'providers'],
      }),
    );
    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, { route: '/admin' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    expect(usageHeaders()).toEqual([
      'Session',
      'Cached input tokens',
      'Providers',
    ]);
    expect(
      within(usageRowFor('Restore app')).getByText('250'),
    ).toBeInTheDocument();
    expect(
      within(usageRowFor('Restore app')).getByText('DeepSeek'),
    ).toBeInTheDocument();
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
      JSON.stringify({ version: 1, visible: ['unknown', 'unknown'] }),
      JSON.stringify(['session', 'providers']),
    ]) {
      localStorage.setItem(USAGE_COLUMNS_STORAGE_KEY, invalid);
      const fallbackView = renderRoutes(createRoutes, { route: '/admin' });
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
    renderRoutes(createRoutes, { route: '/admin' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    expect(usageHeaders()).toEqual(DEFAULT_HEADERS);
    await user.click(
      screen.getByRole('button', { name: 'Token usage columns' }),
    );
    await user.click(
      screen.getByRole('checkbox', { name: 'Cached input tokens' }),
    );
    expect(usageHeaders()).toContain('Cached input tokens');
    expect(
      within(usageRowFor('Storage app')).getByText('250'),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Session columns' }));
    await user.click(screen.getByRole('checkbox', { name: 'Created' }));
    expect(sessionHeaders()).toContain('Created');
    getItemSpy.mockRestore();
    setItemSpy.mockRestore();
  });

  test('Should keep persisted column selection across manual and auto refresh', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
    vi.setSystemTime(new Date('2026-12-20T08:15:00Z'));
    const session = makeSession({
      id: SESSION_ID,
      title: 'Refresh columns app',
    });
    const config = makeSessionRouteConfig({ session_id: SESSION_ID });
    let usageCalls = 0;
    const listSessions = vi
      .fn<ConsoleApi['listSessions']>()
      .mockResolvedValue({ sessions: [session], limit: 10 });
    const getSessionConfig = vi
      .fn<ConsoleApi['getSessionConfig']>()
      .mockResolvedValue(config);
    const getUsageSessions = vi
      .fn<ConsoleApi['getUsageSessions']>()
      .mockImplementation(async () => {
        usageCalls += 1;
        return makeUsageSessionsResponse({
          providers: ['deepseek'],
          sessions: [
            makeSessionUsage({
              session_id: SESSION_ID,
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
      getUsageSessions,
    };
    renderWithProviders(<AdminPage api={api} />);
    expect((await screen.findAllByText('1k')).length).toBeGreaterThan(0);
    expect(
      within(usageRowFor('Refresh columns app')).getByText('1k'),
    ).toHaveAttribute('title', '1,000 tokens');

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
      fireEvent.click(trigger);
    });
    const sessionTrigger = screen.getByRole('button', {
      name: 'Session columns',
    });
    await act(async () => {
      fireEvent.click(sessionTrigger);
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('checkbox', { name: 'Created' }));
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('checkbox', { name: 'Published site' }));
    });
    const expectedSessionHeaders = [
      'Session',
      'Status',
      'Custom routes',
      'Updated',
      'Created',
      'Manage',
    ];
    expect(sessionHeaders()).toEqual(expectedSessionHeaders);
    expect(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY)).toContain(
      'created',
    );
    expect(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY)).not.toContain(
      'published',
    );

    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect((await screen.findAllByText('2k')).length).toBeGreaterThan(0);
    expect(
      within(usageRowFor('Refresh columns app')).getByText('2k'),
    ).toHaveAttribute('title', '2,000 tokens');
    expect(usageHeaders()).toContain('Cached input tokens');
    expect(usageHeaders()).not.toContain('Requests');
    expect(
      within(usageRowFor('Refresh columns app')).getByText('25'),
    ).toBeInTheDocument();
    expect(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY)).toContain(
      'cached_input_tokens',
    );
    expect(sessionHeaders()).toEqual(expectedSessionHeaders);
    expect(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY)).toContain(
      'created',
    );

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    });
    expect((await screen.findAllByText('3k')).length).toBeGreaterThan(0);
    expect(
      within(usageRowFor('Refresh columns app')).getByText('3k'),
    ).toHaveAttribute('title', '3,000 tokens');
    expect(usageHeaders()).toContain('Cached input tokens');
    expect(usageHeaders()).not.toContain('Requests');
    expect(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY)).toContain(
      'cached_input_tokens',
    );
    expect(sessionHeaders()).toEqual(expectedSessionHeaders);
    expect(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY)).toContain(
      'created',
    );
  });

  test('Should show empty states and keep unsafe URLs as plain text', async () => {
    renderRoutes(createRoutes, { route: '/admin' });
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(await screen.findByText('No token usage yet')).toBeInTheDocument();
    expect(
      await screen.findByText('Configured providers: DeepSeek'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled();

    const unsafe = makeSession({
      id: SESSION_ID,
      title: '<img src=x onerror=alert(1)>',
      published_url: 'javascript:alert(1)',
    });
    seedMockSession({ session: unsafe });
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    const unsafeSessions = await screen.findByRole('table', {
      name: 'Retained sessions',
    });
    expect(
      within(unsafeSessions).getByText('<img src=x onerror=alert(1)>'),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole('table', { name: 'Token usage by session' }),
    ).toBeInTheDocument();
    expect(
      within(usageTable()).getByText('<img src=x onerror=alert(1)>'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('link', { name: /Open published/ }),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Not published')).toBeInTheDocument();
  });

  test('Should keep sessions and usage independent when each request fails and recover on Retry', async () => {
    const session = makeSession({ id: SESSION_ID, title: 'Retry app' });
    seedMockSession({
      session,
      usage: {
        by_provider: [makeProviderUsage({ provider: 'deepseek' })],
      },
    });
    let sessionCalls = 0;
    worker.use(
      http.get(sessionsUrl, () => {
        sessionCalls += 1;
        if (sessionCalls === 1) {
          return errorEnvelope(500, 'internal_error', 'Internal server error.');
        }
        return HttpResponse.json({ sessions: [session], limit: 10 });
      }),
    );
    const view = renderRoutes(createRoutes, { route: '/admin' });
    const initialTable = await screen.findByRole('table', {
      name: 'Token usage by session',
    });
    expect(within(initialTable).getByText(SESSION_ID)).toBeInTheDocument();
    expect(
      await screen.findByText('Could not load sessions'),
    ).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(
      screen.getByRole('button', { name: 'Retry loading sessions' }),
    );
    const retrySessions = await screen.findByRole('table', {
      name: 'Retained sessions',
    });
    expect(within(retrySessions).getByText('Retry app')).toBeInTheDocument();
    expect(within(usageTable()).getByText('Retry app')).toBeInTheDocument();
    expect(
      screen.queryByText('Could not load sessions'),
    ).not.toBeInTheDocument();
    expect(sessionCalls).toBe(2);
    view.unmount();

    worker.resetHandlers();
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
                by_provider: [makeProviderUsage({ provider: 'deepseek' })],
              }),
            ],
          }),
        );
      }),
    );
    const usageView = renderRoutes(createRoutes, { route: '/admin' });
    const usageFailureSessions = await screen.findByRole('table', {
      name: 'Retained sessions',
    });
    expect(
      within(usageFailureSessions).getByText('Retry app'),
    ).toBeInTheDocument();
    expect(
      await screen.findByText('Could not load token usage'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('table', { name: 'Token usage by session' }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('link', { name: 'Manage routes for Retry app' }),
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole('button', { name: 'Retry loading token usage' }),
    );
    expect(
      await screen.findByRole('table', { name: 'Token usage by session' }),
    ).toBeInTheDocument();
    expect(within(usageTable()).getByText('Retry app')).toBeInTheDocument();
    expect(
      screen.queryByText('Could not load token usage'),
    ).not.toBeInTheDocument();
    expect(usageCalls).toBe(2);
    usageView.unmount();
  });

  test('Should keep the page working when one session config fails', async () => {
    const first = makeSession({
      id: SESSION_ID,
      title: 'Config error app',
      updated_at: '2026-12-20T09:00:00Z',
    });
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Healthy config app',
      updated_at: '2026-12-20T08:00:00Z',
    });
    seedMockSession({
      session: first,
      usage: { by_provider: [makeProviderUsage({ provider: 'deepseek' })] },
    });
    seedMockSession({
      session: second,
      routeNames: ['healthy-shop'],
      usage: { by_provider: [makeProviderUsage({ provider: 'deepseek' })] },
    });
    worker.use(
      http.get(configUrl(SESSION_ID), () =>
        errorEnvelope(500, 'internal_error', 'Config failed.'),
      ),
    );
    renderRoutes(createRoutes, { route: '/admin' });

    const configSessions = await screen.findByRole('table', {
      name: 'Retained sessions',
    });
    expect(
      within(configSessions).getByText('Healthy config app'),
    ).toBeInTheDocument();
    expect(
      within(configSessions).getByText('Config error app'),
    ).toBeInTheDocument();
    expect(
      await screen.findByText('Could not load custom routes.'),
    ).toBeInTheDocument();
    expect(await screen.findByText('1 custom route')).toBeInTheDocument();
    expect(screen.getByText('/p/healthy-shop/')).toBeInTheDocument();
    expect(
      await screen.findByRole('table', { name: 'Token usage by session' }),
    ).toBeInTheDocument();
    expect(
      within(usageTable()).getByText('Config error app'),
    ).toBeInTheDocument();
    expect(
      within(usageTable()).getByText('Healthy config app'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('link', { name: 'Manage routes for Config error app' }),
    ).toHaveAttribute('href', `/admin/sessions/${SESSION_ID}`);
  });

  test('Should toggle optional session columns via the Session columns control with locked columns and keyboard support', async () => {
    const longError = `A very long last error message ${'that must truncate '.repeat(10)}end`;
    const shop = makeSession({
      id: SESSION_ID,
      title: 'Session columns app',
      status: 'idle',
      published_url: publishedUrl(SESSION_ID),
      created_at: '2026-12-18T12:00:00Z',
      updated_at: '2026-12-20T09:00:00Z',
      last_error: longError,
    });
    const fresh = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Fresh session columns app',
      status: 'failed',
      published_url: null,
      created_at: '2026-12-17T10:30:00Z',
      updated_at: '2026-12-19T11:45:00Z',
      last_error: null,
    });
    seedMockSession({
      session: shop,
      routeNames: ['my-shop', 'landing'],
      usage: { by_provider: [makeProviderUsage({ provider: 'deepseek' })] },
    });
    seedMockSession({
      session: fresh,
      usage: {
        by_provider: [makeProviderUsage({ provider: 'future-provider' })],
      },
    });
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/admin' });
    await screen.findByRole('table', { name: 'Retained sessions' });
    expect(sessionHeaders()).toEqual(SESSION_DEFAULT_HEADERS);

    const sessionTrigger = screen.getByRole('button', {
      name: 'Session columns',
    });
    const usageTrigger = screen.getByRole('button', {
      name: 'Token usage columns',
    });
    expect(sessionTrigger).not.toBe(usageTrigger);
    expect(sessionTrigger).toHaveAttribute('aria-haspopup', 'dialog');
    expect(sessionTrigger).toHaveAttribute('aria-expanded', 'false');
    expect(sessionTrigger.className).toContain('focus-visible:ring');
    sessionTrigger.focus();
    expect(sessionTrigger).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(sessionTrigger).toHaveAttribute('aria-expanded', 'true');
    const dialog = await screen.findByRole('dialog', {
      name: 'Show session columns',
    });
    expect(sessionTrigger).toHaveAttribute('aria-controls', dialog.id);
    expect(
      screen.queryByRole('dialog', { name: 'Show token usage columns' }),
    ).not.toBeInTheDocument();

    const lockedSession = within(dialog).getByRole('checkbox', {
      name: /Session/,
    });
    const lockedActions = within(dialog).getByRole('checkbox', {
      name: /Manage/,
    });
    expect(lockedSession).toBeChecked();
    expect(lockedSession).toBeDisabled();
    expect(lockedActions).toBeChecked();
    expect(lockedActions).toBeDisabled();
    expect(
      within(dialog).getByText('Session and Manage cannot be hidden.'),
    ).toBeInTheDocument();
    expect(within(dialog).getByText('6 optional columns')).toBeInTheDocument();

    const statusCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Status',
    });
    const publishedCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Published site',
    });
    const routesCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Custom routes',
    });
    const updatedCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Updated',
    });
    const createdCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Created',
    });
    const lastErrorCheckbox = within(dialog).getByRole('checkbox', {
      name: 'Last error',
    });
    expect(statusCheckbox).toBeChecked();
    expect(publishedCheckbox).toBeChecked();
    expect(routesCheckbox).toBeChecked();
    expect(updatedCheckbox).toBeChecked();
    expect(createdCheckbox).not.toBeChecked();
    expect(lastErrorCheckbox).not.toBeChecked();

    await user.tab();
    expect(statusCheckbox).toHaveFocus();
    await user.keyboard(' ');
    expect(statusCheckbox).not.toBeChecked();
    expect(sessionHeaders()).toEqual([
      'Session',
      'Published site',
      'Custom routes',
      'Updated',
      'Manage',
    ]);
    expect(
      sessionRowFor('Session columns app').querySelector(
        '[data-session-column="status"]',
      ),
    ).toBeNull();
    expect(
      sessionRowFor('Fresh session columns app').querySelector(
        '[data-session-column="status"]',
      ),
    ).toBeNull();

    await user.click(createdCheckbox);
    await user.click(lastErrorCheckbox);
    expect(sessionHeaders()).toEqual([
      'Session',
      'Published site',
      'Custom routes',
      'Updated',
      'Created',
      'Last error',
      'Manage',
    ]);
    const shopRow = sessionRowFor('Session columns app');
    expect(
      within(shopRow).getByText('Dec 20, 2026, 9:00 AM UTC'),
    ).toBeInTheDocument();
    expect(
      within(shopRow).getByText('Dec 18, 2026, 12:00 PM UTC').closest('td'),
    ).toHaveClass('tabular-nums');
    const errorSpan = within(shopRow).getByText(longError);
    expect(errorSpan).toHaveAttribute('title', longError);
    expect(errorSpan).toHaveAttribute('tabindex', '0');
    expect(errorSpan.className).toContain('truncate');
    const freshRow = sessionRowFor('Fresh session columns app');
    const placeholder = within(freshRow).getByText('—');
    expect(placeholder.parentElement?.className).toContain(
      'text-muted-foreground',
    );
    expect(within(freshRow).getByText('No last error')).toHaveClass('sr-only');

    fireEvent.click(lockedSession);
    fireEvent.click(lockedActions);
    expect(lockedSession).toBeChecked();
    expect(lockedActions).toBeChecked();
    expect(sessionHeaders()).toContain('Session');
    expect(sessionHeaders()).toContain('Manage');

    const stored = JSON.parse(
      localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY) ?? '{}',
    );
    expect(stored).toMatchObject({ version: 1 });
    expect(stored.visible).toEqual(
      expect.arrayContaining(['session', 'created', 'last_error', 'actions']),
    );
    expect(stored.visible).not.toContain('status');
    expect(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY)).toBeNull();
    expect(usageHeaders()).toEqual(DEFAULT_HEADERS);

    await user.click(screen.getByRole('heading', { name: 'Admin console' }));
    expect(
      screen.queryByRole('dialog', { name: 'Show session columns' }),
    ).not.toBeInTheDocument();

    await user.click(sessionTrigger);
    const reopenedDialog = await screen.findByRole('dialog', {
      name: 'Show session columns',
    });
    expect(
      within(reopenedDialog).getByRole('checkbox', { name: 'Created' }),
    ).toBeChecked();
    expect(
      within(reopenedDialog).getByRole('checkbox', { name: 'Last error' }),
    ).toBeChecked();
    expect(
      within(reopenedDialog).getByRole('checkbox', { name: 'Status' }),
    ).not.toBeChecked();
    const statusCheckboxReopened = within(reopenedDialog).getByRole(
      'checkbox',
      {
        name: 'Status',
      },
    );
    statusCheckboxReopened.focus();
    await user.keyboard('{Escape}');
    expect(
      screen.queryByRole('dialog', { name: 'Show session columns' }),
    ).not.toBeInTheDocument();
    expect(sessionTrigger).toHaveFocus();

    await user.click(usageTrigger);
    await user.click(
      await screen.findByRole('checkbox', { name: 'Providers' }),
    );
    expect(usageHeaders()).toContain('Providers');
    await user.keyboard('{Escape}');

    await user.click(sessionTrigger);
    const resetDialog = await screen.findByRole('dialog', {
      name: 'Show session columns',
    });
    await user.click(
      within(resetDialog).getByRole('button', { name: 'Reset to defaults' }),
    );
    expect(sessionHeaders()).toEqual(SESSION_DEFAULT_HEADERS);
    expect(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY)).toBeNull();
    expect(usageHeaders()).toContain('Providers');
    expect(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY)).toContain(
      'providers',
    );
  });

  test('Should persist session columns across remount, fall back safely for invalid stored config and isolate usage config', async () => {
    const session = makeSession({
      id: SESSION_ID,
      title: 'Persist columns app',
    });
    seedMockSession({
      session,
      usage: { by_provider: [makeProviderUsage({ provider: 'deepseek' })] },
    });
    localStorage.setItem(
      SESSION_COLUMNS_STORAGE_KEY,
      JSON.stringify({
        version: 1,
        visible: ['status', 'status', 'created'],
      }),
    );
    localStorage.setItem(
      USAGE_COLUMNS_STORAGE_KEY,
      JSON.stringify({
        version: 1,
        visible: ['session', 'cached_input_tokens', 'providers'],
      }),
    );
    const user = userEvent.setup();
    const view = renderRoutes(createRoutes, { route: '/admin' });
    await screen.findByRole('table', { name: 'Retained sessions' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    expect(sessionHeaders()).toEqual([
      'Session',
      'Status',
      'Created',
      'Manage',
    ]);
    expect(usageHeaders()).toEqual([
      'Session',
      'Cached input tokens',
      'Providers',
    ]);

    await user.click(screen.getByRole('button', { name: 'Session columns' }));
    const dialog = await screen.findByRole('dialog', {
      name: 'Show session columns',
    });
    expect(
      within(dialog).getByRole('checkbox', { name: 'Status' }),
    ).toBeChecked();
    expect(
      within(dialog).getByRole('checkbox', { name: 'Created' }),
    ).toBeChecked();
    expect(
      within(dialog).getByRole('checkbox', { name: 'Published site' }),
    ).not.toBeChecked();
    expect(
      within(dialog).getByRole('checkbox', { name: /Session/ }),
    ).toBeChecked();
    expect(
      within(dialog).getByRole('checkbox', { name: /Session/ }),
    ).toBeDisabled();
    expect(
      within(dialog).getByRole('checkbox', { name: /Manage/ }),
    ).toBeChecked();
    expect(
      within(dialog).getByRole('checkbox', { name: /Manage/ }),
    ).toBeDisabled();
    await user.click(
      within(dialog).getByRole('checkbox', { name: 'Last error' }),
    );
    expect(sessionHeaders()).toEqual([
      'Session',
      'Status',
      'Created',
      'Last error',
      'Manage',
    ]);
    expect(
      JSON.parse(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY) ?? '{}'),
    ).toEqual({
      version: 1,
      visible: ['session', 'status', 'created', 'last_error', 'actions'],
    });
    expect(
      JSON.parse(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY) ?? '{}'),
    ).toEqual({
      version: 1,
      visible: ['session', 'cached_input_tokens', 'providers'],
    });
    view.unmount();

    const remount = renderRoutes(createRoutes, { route: '/admin' });
    await screen.findByRole('table', { name: 'Retained sessions' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    expect(sessionHeaders()).toEqual([
      'Session',
      'Status',
      'Created',
      'Last error',
      'Manage',
    ]);
    expect(usageHeaders()).toEqual([
      'Session',
      'Cached input tokens',
      'Providers',
    ]);
    remount.unmount();

    for (const invalid of [
      '{not json',
      JSON.stringify({ version: 99, visible: ['session', 'created'] }),
      JSON.stringify(['session', 'created']),
      JSON.stringify({ version: 1, visible: ['unknown'] }),
      JSON.stringify({ version: 1, visible: [] }),
    ]) {
      localStorage.setItem(SESSION_COLUMNS_STORAGE_KEY, invalid);
      const fallbackView = renderRoutes(createRoutes, { route: '/admin' });
      await screen.findByRole('table', { name: 'Retained sessions' });
      await screen.findByRole('table', { name: 'Token usage by session' });
      expect(sessionHeaders(), invalid).toEqual(SESSION_DEFAULT_HEADERS);
      expect(usageHeaders()).toEqual([
        'Session',
        'Cached input tokens',
        'Providers',
      ]);
      fallbackView.unmount();
    }

    localStorage.setItem(
      SESSION_COLUMNS_STORAGE_KEY,
      JSON.stringify({ version: 1, visible: ['session', 'actions'] }),
    );
    const lockedView = renderRoutes(createRoutes, { route: '/admin' });
    await screen.findByRole('table', { name: 'Retained sessions' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    expect(sessionHeaders()).toEqual(['Session', 'Manage']);
    expect(usageHeaders()).toEqual([
      'Session',
      'Cached input tokens',
      'Providers',
    ]);
    lockedView.unmount();

    localStorage.setItem(
      SESSION_COLUMNS_STORAGE_KEY,
      JSON.stringify({
        version: 1,
        visible: ['session', 'created', 'actions'],
      }),
    );
    const isolationView = renderRoutes(createRoutes, { route: '/admin' });
    await screen.findByRole('table', { name: 'Retained sessions' });
    await screen.findByRole('table', { name: 'Token usage by session' });
    expect(sessionHeaders()).toEqual(['Session', 'Created', 'Manage']);
    await user.click(
      screen.getByRole('button', { name: 'Token usage columns' }),
    );
    const usageDialog = await screen.findByRole('dialog', {
      name: 'Show token usage columns',
    });
    await user.click(
      within(usageDialog).getByRole('button', { name: 'Reset to defaults' }),
    );
    expect(usageHeaders()).toEqual(DEFAULT_HEADERS);
    expect(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY)).toBeNull();
    expect(sessionHeaders()).toEqual(['Session', 'Created', 'Manage']);
    expect(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY)).not.toBeNull();
    await user.keyboard('{Escape}');

    await user.click(
      screen.getByRole('button', { name: 'Token usage columns' }),
    );
    await user.click(
      await screen.findByRole('checkbox', { name: 'Providers' }),
    );
    await user.keyboard('{Escape}');
    expect(usageHeaders()).toContain('Providers');
    await user.click(screen.getByRole('button', { name: 'Session columns' }));
    const sessionDialog = await screen.findByRole('dialog', {
      name: 'Show session columns',
    });
    await user.click(
      within(sessionDialog).getByRole('button', {
        name: 'Reset to defaults',
      }),
    );
    expect(sessionHeaders()).toEqual(SESSION_DEFAULT_HEADERS);
    expect(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY)).toBeNull();
    expect(localStorage.getItem(USAGE_COLUMNS_STORAGE_KEY)).not.toBeNull();
    expect(usageHeaders()).toContain('Providers');
    isolationView.unmount();
  });

  test('Should keep last good sessions and session columns when a sessions refresh fails, then recover on Retry', async () => {
    const session = makeSession({
      id: SESSION_ID,
      title: 'Session refresh app',
      created_at: '2026-12-18T12:00:00Z',
    });
    localStorage.setItem(
      SESSION_COLUMNS_STORAGE_KEY,
      JSON.stringify({
        version: 1,
        visible: ['session', 'created', 'actions'],
      }),
    );
    let listCalls = 0;
    const listSessions = vi
      .fn<ConsoleApi['listSessions']>()
      .mockImplementation(async () => {
        listCalls += 1;
        if (listCalls === 2) throw new Error('offline');
        return { sessions: [session], limit: 10 };
      });
    const getSessionConfig = vi
      .fn<ConsoleApi['getSessionConfig']>()
      .mockResolvedValue(makeSessionRouteConfig({ session_id: SESSION_ID }));
    const getUsageSessions = vi
      .fn<ConsoleApi['getUsageSessions']>()
      .mockResolvedValue(
        makeUsageSessionsResponse({
          sessions: [makeSessionUsage({ session_id: SESSION_ID })],
        }),
      );
    const api: ConsoleApi = {
      ...consoleApi,
      listSessions,
      getSessionConfig,
      getUsageSessions,
    };
    const user = userEvent.setup();
    renderWithProviders(<AdminPage api={api} />);
    await screen.findByRole('table', { name: 'Retained sessions' });
    expect(sessionHeaders()).toEqual(['Session', 'Created', 'Manage']);
    expect(
      within(sessionRowFor('Session refresh app')).getByText(
        'Dec 18, 2026, 12:00 PM UTC',
      ),
    ).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(
      await screen.findByText('Could not refresh sessions'),
    ).toBeInTheDocument();
    expect(
      within(sessionRowFor('Session refresh app')).getByText(
        'Dec 18, 2026, 12:00 PM UTC',
      ),
    ).toBeInTheDocument();
    expect(sessionHeaders()).toEqual(['Session', 'Created', 'Manage']);
    expect(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY)).not.toBeNull();

    await user.click(
      screen.getByRole('button', { name: 'Retry refreshing sessions' }),
    );
    await waitFor(() => expect(listCalls).toBe(3));
    expect(
      screen.queryByText('Could not refresh sessions'),
    ).not.toBeInTheDocument();
    expect(sessionHeaders()).toEqual(['Session', 'Created', 'Manage']);
    expect(localStorage.getItem(SESSION_COLUMNS_STORAGE_KEY)).not.toBeNull();
  });

  test('Should auto-refresh every 10s while visible, avoid overlaps, pause hidden and resume', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
    vi.setSystemTime(new Date('2026-12-20T08:15:00Z'));
    const session = makeSession({ id: SESSION_ID, title: 'Poll app' });
    const config = makeSessionRouteConfig({ session_id: SESSION_ID });
    let usageCalls = 0;
    let listCalls = 0;
    let configCalls = 0;
    const pendingSecond = deferred<UsageSessionsResponse>();
    const listSessions = vi
      .fn<ConsoleApi['listSessions']>()
      .mockImplementation(async () => {
        listCalls += 1;
        return { sessions: [session], limit: 10 };
      });
    const getSessionConfig = vi
      .fn<ConsoleApi['getSessionConfig']>()
      .mockImplementation(async () => {
        configCalls += 1;
        return config;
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
      getUsageSessions,
      getSessionConfig,
    };
    renderWithProviders(<AdminPage api={api} />);

    expect((await screen.findAllByText('100')).length).toBeGreaterThan(0);
    expect(listCalls).toBe(1);
    expect(usageCalls).toBe(1);
    expect(configCalls).toBe(1);
    expect(screen.getByText(/Last updated 08:15:00 UTC\./)).toBeInTheDocument();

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
    const config = makeSessionRouteConfig({ session_id: SESSION_ID });
    let usageCalls = 0;
    const listSessions = vi
      .fn<ConsoleApi['listSessions']>()
      .mockResolvedValue({ sessions: [session], limit: 10 });
    const getSessionConfig = vi
      .fn<ConsoleApi['getSessionConfig']>()
      .mockResolvedValue(config);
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
      getUsageSessions,
      getSessionConfig,
    };
    renderWithProviders(<AdminPage api={api} />);
    expect((await screen.findAllByText('90')).length).toBeGreaterThan(0);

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
    const session = makeSession({ id: SESSION_ID, title: 'Abort app' });
    const listSignal = deferred<{
      sessions: ReturnType<typeof makeSession>[];
      limit: number;
    }>();
    const usageSignal = deferred<UsageSessionsResponse>();
    const configSignal = deferred<ReturnType<typeof makeSessionRouteConfig>>();
    const signals: AbortSignal[] = [];
    let configStarted = false;
    const api: ConsoleApi = {
      ...consoleApi,
      listSessions: (signal?: AbortSignal) => {
        if (signal) signals.push(signal);
        return listSignal.promise;
      },
      getUsageSessions: (signal?: AbortSignal) => {
        if (signal) signals.push(signal);
        return usageSignal.promise;
      },
      getSessionConfig: (_id: string, signal?: AbortSignal) => {
        if (signal) signals.push(signal);
        configStarted = true;
        return configSignal.promise;
      },
    };
    const { unmount } = renderWithProviders(<AdminPage api={api} />);
    await act(async () => {
      listSignal.resolve({ sessions: [session], limit: 10 });
    });
    await waitFor(() => expect(configStarted).toBe(true));
    expect(signals.length).toBeGreaterThanOrEqual(3);
    unmount();
    expect(signals.every((signal) => signal.aborted)).toBe(true);
    await act(async () => {
      configSignal.resolve(makeSessionRouteConfig({ session_id: SESSION_ID }));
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
    renderRoutes(createRoutes, { route: '/admin' });
    const mobileSessions = await screen.findByRole('table', {
      name: 'Retained sessions',
    });
    const mobileSessionTitle = within(mobileSessions).getByText(session.title);
    expect(mobileSessionTitle).toHaveAttribute('title', session.title);
    expect(mobileSessionTitle.className).toContain('truncate');
    const sessionsScroll = mobileSessions.closest(
      '[data-admin-sessions-scroll]',
    );
    expect(sessionsScroll).not.toBeNull();
    if (!sessionsScroll) throw new Error('Missing sessions scroll container');
    expect(sessionsScroll.className).toContain('overflow-auto');
    expect(sessionsScroll.className).toContain('max-h-80');
    expect(sessionsScroll.scrollWidth).toBeGreaterThan(
      sessionsScroll.clientWidth,
    );
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    const table = await screen.findByRole('table', {
      name: 'Token usage by session',
    });
    const titleSpan = within(table).getByText(session.title);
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

    const sessionColumnsTrigger = screen.getByRole('button', {
      name: 'Session columns',
    });
    const columnsTrigger = screen.getByRole('button', {
      name: 'Token usage columns',
    });
    expect(sessionColumnsTrigger).not.toBe(columnsTrigger);
    await user.click(sessionColumnsTrigger);
    expect(
      screen.getByRole('dialog', { name: 'Show session columns' }),
    ).toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    await user.keyboard('{Escape}');
    expect(sessionColumnsTrigger).toHaveFocus();

    await user.click(columnsTrigger);
    expect(
      screen.getByRole('dialog', { name: 'Show token usage columns' }),
    ).toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    await user.keyboard('{Escape}');
    expect(columnsTrigger).toHaveFocus();

    const chatLink = screen.getByRole('link', { name: 'Chat console' });
    const adminLink = screen.getByRole('link', { name: 'Admin console' });
    expect(adminLink).toHaveAttribute('aria-current', 'page');
    expect(adminLink.className).toContain('focus-visible:ring');
    chatLink.focus();
    expect(chatLink).toHaveFocus();
    await user.click(chatLink);
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();

    await user.click(
      await screen.findByRole('link', { name: 'Admin console' }),
    );
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should redirect to login with the admin path when admin requests return 401', async () => {
    worker.use(
      http.get(sessionsUrl, () =>
        errorEnvelope(401, 'not_authenticated', 'Authentication required.'),
      ),
    );
    const { router } = renderRoutes(createRoutes, {
      route: '/admin?view=usage',
    });
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2Fadmin%3Fview%3Dusage');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(
      screen.queryByText('Could not load sessions'),
    ).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('not_authenticated');
  });
});
