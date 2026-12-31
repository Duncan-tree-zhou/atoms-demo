import '@/UI/Layout/global.css';
import { cleanup, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { page } from 'vitest/browser';
import {
  configureMockAdmin,
  configureMockAuth,
  MOCK_ADMIN_USER,
  seedMockSession,
} from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import { makeProviderUsage, makeSession } from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

afterEach(async () => {
  cleanup();
  window.scrollTo(0, 0);
  await page.viewport(1280, 800);
});

describe('Admin scroll containment', () => {
  test('Should keep the token usage document within its content bounds while preserving inner table and short-viewport page scrolling', async () => {
    configureMockAuth({ user: MOCK_ADMIN_USER });
    await page.viewport(1280, 900);
    configureMockAdmin({ providers: ['deepseek', 'future-provider'] });
    for (let index = 0; index < 10; index += 1) {
      const id = `11111111-1111-4111-8111-${String(index + 1).padStart(12, '0')}`;
      seedMockSession({
        session: makeSession({
          id,
          title: `Usage session ${index + 1}`,
          updated_at: '2026-12-20T08:00:00Z',
        }),
        usage: {
          total_tokens: 1_500_000 + index,
          input_tokens: 1_000_000 + index,
          output_tokens: 500_000,
          cached_input_tokens: 100_000,
          request_count: 100 + index,
          last_used_at: '2026-12-20T08:00:00Z',
          by_provider: [
            makeProviderUsage({ provider: 'deepseek' }),
            makeProviderUsage({
              provider: 'future-provider',
              input_tokens: 50,
              output_tokens: 25,
              total_tokens: 75,
              request_count: 2,
            }),
          ],
        },
      });
    }
    const user = userEvent.setup();

    renderRoutes(createRoutes, { route: '/admin', auth: 'admin' });
    await screen.findByRole('heading', { name: 'Admin console' });
    const table = await screen.findByRole('table', {
      name: 'Token usage by session',
    });
    // Expand provider breakdowns so the table's scrollable content extends
    // well below the viewport, pushing per-row sr-only helpers down with it.
    for (let index = 0; index < 4; index += 1) {
      const [button] = screen.getAllByRole('button', {
        name: /^Show provider breakdown for/,
      });
      if (!button) throw new Error('Missing provider breakdown trigger');
      await user.click(button);
    }
    const scrollContainer = table.closest<HTMLElement>(
      '[data-admin-usage-scroll="true"]',
    );
    expect(scrollContainer).not.toBeNull();
    if (!scrollContainer) throw new Error('Missing usage scroll container');
    expect(getComputedStyle(scrollContainer).position).toBe('relative');
    expect(scrollContainer.scrollHeight).toBeGreaterThan(
      scrollContainer.clientHeight,
    );

    const doc = document.documentElement;
    const shell = document.querySelector<HTMLElement>('main')?.parentElement;
    expect(shell).not.toBeNull();
    if (!shell) throw new Error('Missing admin shell');
    // Desktop: zero horizontal overflow and document height matches the shell
    // (no off-screen sr-only blank scroll area).
    expect(doc.scrollWidth).toBeLessThanOrEqual(doc.clientWidth + 1);
    expect(doc.scrollHeight).toBeLessThanOrEqual(
      Math.max(
        window.innerHeight,
        Math.ceil(shell.getBoundingClientRect().height),
      ) + 1,
    );

    // Mobile 390x844: zero horizontal overflow and document height matches shell.
    await page.viewport(390, 844);
    await waitFor(() =>
      expect(doc.scrollWidth).toBeLessThanOrEqual(doc.clientWidth + 1),
    );
    expect(doc.scrollHeight).toBeLessThanOrEqual(
      Math.max(
        window.innerHeight,
        Math.ceil(shell.getBoundingClientRect().height),
      ) + 1,
    );

    // A genuinely short viewport still scrolls the document to its real
    // content bottom (mobile page scrolling stays reachable).
    await page.viewport(390, 500);
    await waitFor(() =>
      expect(doc.scrollHeight).toBeGreaterThan(window.innerHeight),
    );
    expect(doc.scrollHeight).toBeLessThanOrEqual(
      Math.ceil(shell.getBoundingClientRect().height) + 1,
    );
    window.scrollTo(0, doc.scrollHeight);
    const section = document.querySelector<HTMLElement>(
      '[data-admin-usage-section="true"]',
    );
    expect(section).not.toBeNull();
    if (!section) throw new Error('Missing admin usage section');
    await waitFor(() =>
      expect(section.getBoundingClientRect().bottom).toBeLessThanOrEqual(
        window.innerHeight + 1,
      ),
    );
  });
});
