import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import {
  makeProviderUsage,
  makeSession,
  makeSessionUsage,
  makeUsageSessionsResponse,
  SESSION_ID,
} from '@/test/console-test-utils';
import { renderWithProviders } from '@/test/render';
import { MISSING_COUNT_LABEL } from '../admin-utils';
import type { UsageColumnId } from '../usage-columns';
import { UsageTable } from './UsageTable';

const ALL_COLUMNS: readonly UsageColumnId[] = [
  'session',
  'total_tokens',
  'input_tokens',
  'output_tokens',
  'cached_input_tokens',
  'request_count',
  'last_used_at',
  'providers',
];

beforeEach(async () => {
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Token usage table token formatting', () => {
  test('Should compact k/M/B boundaries, preserve non-token counts and expose exact hover/keyboard values', async () => {
    const usage = makeUsageSessionsResponse({
      sessions: [
        makeSessionUsage({
          session_id: SESSION_ID,
          total_tokens: 999_950,
          input_tokens: 999_949,
          output_tokens: 999_950_000,
          cached_input_tokens: 1234,
          request_count: 999_950,
          last_used_at: '2026-12-20T08:00:00Z',
          by_provider: [
            makeProviderUsage({
              provider: 'deepseek',
              total_tokens: 999_950,
              input_tokens: 999_949,
              output_tokens: 999_950_000,
              cached_input_tokens: 1_234_567_890,
              request_count: 12_345,
              last_used_at: '2026-12-20T08:00:00Z',
            }),
            makeProviderUsage({
              provider: 'future-provider',
              total_tokens: 0,
              input_tokens: 999,
              output_tokens: 1_250_000,
              cached_input_tokens: 0,
              request_count: 2_000_000_000,
              last_used_at: '2026-12-19T07:30:00Z',
            }),
          ],
        }),
      ],
    });
    const session = makeSession({ id: SESSION_ID, title: 'Boundary app' });
    const user = userEvent.setup();
    renderWithProviders(
      <UsageTable
        sessionMap={new Map([[SESSION_ID, session]])}
        usage={usage}
        visibleColumns={ALL_COLUMNS}
      />,
    );

    const table = screen.getByRole('table', { name: 'Token usage by session' });
    const row = within(table).getByText('Boundary app').closest('tr');
    expect(row).not.toBeNull();
    if (!row) throw new Error('Missing row');

    const total = within(row).getByText('1M');
    expect(total).toHaveAttribute('title', '999,950 tokens');
    expect(total).toHaveAttribute('aria-label', '1M (999,950 tokens)');
    expect(total).toHaveAttribute('tabindex', '0');
    expect(within(row).getByText('999.9k')).toHaveAttribute(
      'title',
      '999,949 tokens',
    );
    expect(within(row).getByText('1B')).toHaveAttribute(
      'title',
      '999,950,000 tokens',
    );
    expect(within(row).getByText('1.2k')).toHaveAttribute(
      'title',
      '1,234 tokens',
    );
    // Requests, dates and provider labels stay unchanged/full.
    expect(within(row).getByText('999,950')).toBeInTheDocument();
    expect(within(row).getByText('999,950')).not.toHaveAttribute('title');
    expect(
      within(row).getByText('Dec 20, 2026, 8:00 AM UTC'),
    ).toBeInTheDocument();
    expect(
      within(row).getByText('DeepSeek, Future-provider'),
    ).toBeInTheDocument();

    // Hover reveals the exact grouped value in a viewport-clamped, portalled
    // tooltip without changing row layout or causing page overflow.
    const rowHeightBefore = row.getBoundingClientRect().height;
    await user.hover(total);
    const hoverTooltip = await screen.findByRole('tooltip');
    expect(hoverTooltip).toHaveTextContent('999,950 tokens');
    expect(hoverTooltip).toHaveAttribute(
      'id',
      total.getAttribute('aria-describedby') ?? '',
    );
    expect(hoverTooltip.className).toContain('fixed');
    const hoverRect = hoverTooltip.getBoundingClientRect();
    expect(hoverRect.left).toBeGreaterThanOrEqual(0);
    expect(hoverRect.top).toBeGreaterThanOrEqual(0);
    expect(hoverRect.right).toBeLessThanOrEqual(window.innerWidth);
    expect(hoverRect.bottom).toBeLessThanOrEqual(window.innerHeight);
    expect(row.getBoundingClientRect().height).toBe(rowHeightBefore);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    await user.unhover(total);
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();

    // Tab from the provider disclosure button reaches the first abbreviated
    // token cell (focusable) and exposes the exact value.
    const providerButton = within(row).getByRole('button', {
      name: 'Show provider breakdown for Boundary app',
    });
    providerButton.focus();
    await user.tab();
    expect(total).toHaveFocus();
    const focusTooltip = await screen.findByRole('tooltip');
    expect(focusTooltip).toHaveTextContent('999,950 tokens');
    expect(total).toHaveAttribute('aria-describedby', focusTooltip.id);
    expect(within(row).getByText('999,950 tokens')).toHaveClass('sr-only');

    // Escape closes the tooltip; focus/blur toggles it.
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    expect(total).toHaveFocus();
    fireEvent.blur(total);
    fireEvent.focus(total);
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      '999,950 tokens',
    );
    fireEvent.blur(total);
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();

    // Provider breakdown rows compact every token metric and keep Requests
    // as a full grouped integer.
    await user.click(providerButton);
    const providerTable = screen.getByRole('table', {
      name: 'Token usage by provider for Boundary app',
    });
    const deepseekRow = within(providerTable)
      .getByText('DeepSeek')
      .closest('tr');
    const futureRow = within(providerTable)
      .getByText('Future-provider')
      .closest('tr');
    expect(deepseekRow).not.toBeNull();
    expect(futureRow).not.toBeNull();
    if (!deepseekRow || !futureRow) throw new Error('Missing provider rows');

    const providerTotal = within(deepseekRow).getByText('1M');
    expect(providerTotal).toHaveAttribute('title', '999,950 tokens');
    expect(providerTotal).toHaveAttribute('tabindex', '0');
    expect(within(deepseekRow).getByText('999.9k')).toHaveAttribute(
      'title',
      '999,949 tokens',
    );
    expect(within(deepseekRow).getByText('1B')).toHaveAttribute(
      'title',
      '999,950,000 tokens',
    );
    expect(within(deepseekRow).getByText('1.2B')).toHaveAttribute(
      'title',
      '1,234,567,890 tokens',
    );
    expect(within(deepseekRow).getByText('12,345')).toBeInTheDocument();

    expect(within(futureRow).getAllByText('0')).toHaveLength(2);
    const plainInput = within(futureRow).getByText('999');
    expect(plainInput).not.toHaveAttribute('title');
    expect(plainInput).not.toHaveAttribute('tabindex');
    expect(within(futureRow).getByText('1.3M')).toHaveAttribute(
      'title',
      '1,250,000 tokens',
    );
    expect(within(futureRow).getByText('2,000,000,000')).toBeInTheDocument();

    // Nested provider tooltip also renders visibly and stays in the viewport.
    await user.hover(providerTotal);
    const providerTooltip = await screen.findByRole('tooltip');
    expect(providerTooltip).toHaveTextContent('999,950 tokens');
    const providerRect = providerTooltip.getBoundingClientRect();
    expect(providerRect.left).toBeGreaterThanOrEqual(0);
    expect(providerRect.right).toBeLessThanOrEqual(window.innerWidth);
    await user.unhover(providerTotal);
  });

  test('Should keep the exact tooltip inside a 390px viewport without page overflow', async () => {
    await page.viewport(390, 844);
    const usage = makeUsageSessionsResponse({
      sessions: [
        makeSessionUsage({
          session_id: SESSION_ID,
          total_tokens: 1_234_567_890,
          input_tokens: 1_250_000,
          output_tokens: 133_624,
          cached_input_tokens: 1000,
          request_count: 12_345,
          last_used_at: '2026-12-20T08:00:00Z',
          by_provider: [
            makeProviderUsage({
              provider: 'deepseek',
              total_tokens: 1_234_567_890,
            }),
          ],
        }),
      ],
    });
    const session = makeSession({ id: SESSION_ID, title: 'Mobile app' });
    const user = userEvent.setup();
    renderWithProviders(
      <UsageTable
        sessionMap={new Map([[SESSION_ID, session]])}
        usage={usage}
        visibleColumns={ALL_COLUMNS}
      />,
    );
    const table = screen.getByRole('table', { name: 'Token usage by session' });
    const row = within(table).getByText('Mobile app').closest('tr');
    if (!row) throw new Error('Missing row');
    const total = within(row).getByText('1.2B');
    await user.hover(total);
    const tooltip = await screen.findByRole('tooltip');
    expect(tooltip).toHaveTextContent('1,234,567,890 tokens');
    const rect = tooltip.getBoundingClientRect();
    expect(rect.left).toBeGreaterThanOrEqual(0);
    expect(rect.top).toBeGreaterThanOrEqual(0);
    expect(rect.right).toBeLessThanOrEqual(390);
    expect(rect.bottom).toBeLessThanOrEqual(844);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });

  test('Should render non-finite and missing token counts safely without NaN or Infinity', async () => {
    const usage = makeUsageSessionsResponse({
      sessions: [
        makeSessionUsage({
          session_id: SESSION_ID,
          total_tokens: Number.NaN,
          input_tokens: Number.POSITIVE_INFINITY,
          output_tokens: undefined as unknown as number,
          cached_input_tokens: Number.NEGATIVE_INFINITY,
          request_count: Number.NaN,
          last_used_at: null,
          by_provider: [
            makeProviderUsage({
              provider: 'deepseek',
              total_tokens: Number.NaN,
              input_tokens: Number.POSITIVE_INFINITY,
              output_tokens: undefined as unknown as number,
              cached_input_tokens: Number.NEGATIVE_INFINITY,
              request_count: Number.NaN,
              last_used_at: null,
            }),
          ],
        }),
      ],
    });
    const session = makeSession({ id: SESSION_ID, title: 'Missing data app' });
    const user = userEvent.setup();
    renderWithProviders(
      <UsageTable
        sessionMap={new Map([[SESSION_ID, session]])}
        usage={usage}
        visibleColumns={ALL_COLUMNS}
      />,
    );
    const table = screen.getByRole('table', { name: 'Token usage by session' });
    const row = within(table).getByText('Missing data app').closest('tr');
    if (!row) throw new Error('Missing row');
    expect(within(row).getAllByText(MISSING_COUNT_LABEL)).toHaveLength(5);
    expect(table.textContent).not.toMatch(/NaN|Infinity|undefined/);

    await user.click(
      within(row).getByRole('button', {
        name: 'Show provider breakdown for Missing data app',
      }),
    );
    const providerTable = screen.getByRole('table', {
      name: 'Token usage by provider for Missing data app',
    });
    const providerRow = within(providerTable)
      .getByText('DeepSeek')
      .closest('tr');
    if (!providerRow) throw new Error('Missing provider row');
    expect(within(providerRow).getAllByText(MISSING_COUNT_LABEL)).toHaveLength(
      5,
    );
    expect(table.textContent).not.toMatch(/NaN|Infinity|undefined/);
  });
});
