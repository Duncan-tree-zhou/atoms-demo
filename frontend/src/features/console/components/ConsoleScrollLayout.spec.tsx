import '@/UI/Layout/global.css';
import { cleanup, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { page } from 'vitest/browser';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  connectSocket,
  installMockWebSocket,
  latestSocket,
  makeMessage,
  makeProgress,
  makeSession,
  makeSiteDataCollection,
  makeSiteDataRecord,
  makeTurnRecord,
  SESSION_ID,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';

beforeEach(() => {
  installMockWebSocket();
});

afterEach(async () => {
  cleanup();
  window.scrollTo(0, 0);
  await page.viewport(1280, 800);
});

describe('Console scroll containment', () => {
  test('Should keep the document within the app shell when chat, Data and Site config contain long scrollable content with sr-only helpers', async () => {
    await page.viewport(1280, 720);
    const session = makeSession({
      id: SESSION_ID,
      title: 'Scroll layout app',
      published_url:
        'https://atoms.treezh.com/p/11111111-1111-4111-8111-111111111111/',
      published_at: '2026-12-19T07:00:00Z',
    });
    const messages = [];
    const turns = [];
    for (let index = 0; index < 10; index += 1) {
      const turnId = `layout-turn-${index}`;
      messages.push(
        makeMessage(
          `layout-user-${index}`,
          'user',
          `Prompt ${index} `.repeat(20),
          '2026-12-19T04:00:00Z',
          turnId,
        ),
        makeMessage(
          `layout-assistant-${index}`,
          'assistant',
          `Answer ${index} `.repeat(40),
          '2026-12-19T04:00:05Z',
          turnId,
        ),
      );
      turns.push(
        makeTurnRecord({
          turn_id: turnId,
          kind: 'execution',
          status: 'completed',
          progress: makeProgress({
            stage: 'building',
            title: `Building section ${index}`,
            detail:
              'Writing components, wiring data collection, and checking output.',
            plan: [
              { id: 'step1', label: 'Create components', status: 'done' },
              { id: 'step2', label: 'Wire data', status: 'done' },
            ],
            status: 'done',
            source: 'model',
            updated_at: '2026-12-19T04:00:04Z',
          }),
          updated_at: '2026-12-19T04:00:05Z',
        }),
      );
    }
    const records = Array.from({ length: 12 }, (_, index) =>
      makeSiteDataRecord({
        id: `record-${index}`,
        line: index + 1,
        submitted_at: '2026-12-19T08:00:00Z',
        data: {
          name: `Ada ${index}`,
          message: 'Long submission message '.repeat(20),
        },
      }),
    );
    seedMockSession({
      session,
      messages,
      turns,
      routeNames: ['layout-shop'],
      data: {
        collections: [
          makeSiteDataCollection({ name: 'submissions', record_count: 12 }),
        ],
        records,
      },
      notifications: {
        webhooks: Array.from({ length: 4 }, (_, index) => ({
          url: `https://hooks.example.com/${index}`,
          enabled: true,
        })),
      },
      share: { published: true },
    });
    const user = userEvent.setup();

    renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', { name: /^Scroll layout app/ }),
    );
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await connectSocket(latestSocket(), session);
    await screen.findByText('Connected', { exact: true });
    await waitFor(() =>
      expect(
        screen.getAllByRole('region', { name: /^Progress: Building section/ })
          .length,
      ).toBeGreaterThanOrEqual(10),
    );

    const doc = document.documentElement;
    const expectNoOuterOverflow = () => {
      expect(doc.scrollWidth).toBeLessThanOrEqual(doc.clientWidth + 1);
      expect(doc.scrollHeight).toBeLessThanOrEqual(window.innerHeight + 1);
      expect(window.scrollY).toBe(0);
    };
    const expectScrollContainer = (selector: string) => {
      const scroller = document.querySelector<HTMLElement>(selector);
      expect(scroller).not.toBeNull();
      if (!scroller) throw new Error(`Missing scroll container ${selector}`);
      // Absolute-positioned sr-only helpers must be contained/clipped by the
      // scroll container instead of expanding the document scroll height.
      expect(getComputedStyle(scroller).position).toBe('relative');
      expect(scroller.scrollHeight).toBeGreaterThan(scroller.clientHeight);
      return scroller;
    };

    // Chat: many Progress cards contain sr-only status/stage nodes.
    expectScrollContainer('#console-panel-chat .overflow-y-auto');
    expectNoOuterOverflow();

    // Data: long records + opened Notifications modal, zero outer overflow.
    await user.click(screen.getByRole('tab', { name: 'Data' }));
    await screen.findByRole('region', { name: 'Website data' });
    await user.click(screen.getByRole('button', { name: 'Notifications' }));
    await waitFor(() =>
      expect(
        document.querySelector('[data-notifications-form="true"]'),
      ).not.toBeNull(),
    );
    expectScrollContainer('#console-panel-data .overflow-y-auto');
    expectNoOuterOverflow();
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Notifications' }),
      ).not.toBeInTheDocument(),
    );

    // Site config: route form + Share & QR section inside the config scroller.
    await user.click(screen.getByRole('tab', { name: 'Site config' }));
    await screen.findByRole('heading', { name: 'Site configuration' });
    await screen.findByRole('heading', { name: 'Default route' });
    expectScrollContainer('#console-panel-site-config .overflow-y-auto');
    expectNoOuterOverflow();
  });
});
