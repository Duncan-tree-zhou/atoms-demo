import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  connectSocket,
  installMockWebSocket,
  latestSocket,
  makeSession,
  makeSiteDataCollection,
  makeSiteDataRecord,
  SESSION_ID,
} from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 800);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Chat | Data tabs mobile layout', () => {
  test('Should keep tabs reachable and Data cards within a 390px viewport without horizontal overflow', async () => {
    await page.viewport(390, 844);
    const user = userEvent.setup();
    const session = makeSession({
      id: SESSION_ID,
      title: 'Mobile data app',
    });
    seedMockSession({
      session,
      messages: [],
      turns: [],
      data: {
        collections: [
          makeSiteDataCollection({
            name: 'submissions',
            record_count: 1,
            size_bytes: 2048,
          }),
        ],
        records: [
          makeSiteDataRecord({
            id: 'mobile-record',
            collection: 'submissions',
            data: {
              name: 'Ada Lovelace',
              email: 'ada@example.com',
              notes: `${'LongValue'.repeat(20)} end`,
              profile: { city: 'Paris', tags: ['one', 'two'] },
            },
          }),
        ],
      },
    });
    renderRoutes(createRoutes, { route: '/' });
    const openSessions = await screen.findByRole('button', {
      name: 'Open sessions',
    });
    expect(openSessions).toBeVisible();
    await user.click(openSessions);
    const dialog = await screen.findByRole('dialog', { name: 'Sessions' });
    const sessionRow = await within(dialog).findByRole('button', {
      name: /^Mobile data app/,
    });
    await user.click(sessionRow);
    await waitFor(() => expect(latestSocket).not.toThrow());
    const socket = latestSocket();
    await connectSocket(socket, session);
    expect(await screen.findByText('Connected')).toBeInTheDocument();

    const tabs = screen.getByRole('tablist', { name: 'Console views' });
    expect(tabs.scrollWidth).toBeLessThanOrEqual(tabs.clientWidth + 1);
    expect(screen.getByRole('tab', { name: 'Chat' })).toBeVisible();
    expect(screen.getByRole('tab', { name: 'Data' })).toBeVisible();
    expect(screen.getByRole('tab', { name: 'Site config' })).toBeVisible();
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole('tab', { name: 'Data' }));
    expect(await screen.findByText('Ada Lovelace')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    const card = screen.getByRole('article', {
      name: 'Record from submissions',
    });
    expect(card).toBeVisible();
    expect(card).toMatchTextContent('ada@example.com');
    expect(card).toMatchTextContent('profile');

    const main = screen.getByRole('main');
    const panel = screen.getByRole('region', { name: 'Website data' });
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
    expect(main.scrollWidth).toBeLessThanOrEqual(main.clientWidth + 1);
    expect(panel.scrollWidth).toBeLessThanOrEqual(panel.clientWidth + 1);
    expect(card.scrollWidth).toBeLessThanOrEqual(card.clientWidth + 1);

    await user.click(
      within(card).getByRole('button', { name: /Show JSON details/i }),
    );
    expect(within(card).getByText(/"city": "Paris"/)).toBeInTheDocument();
    expect(panel.scrollWidth).toBeLessThanOrEqual(panel.clientWidth + 1);

    await user.click(screen.getByRole('tab', { name: 'Site config' }));
    expect(
      await screen.findByRole('heading', { name: 'Site configuration' }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    expect(screen.getByLabelText('Route name 1')).toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );

    await user.click(screen.getByRole('tab', { name: 'Chat' }));
    expect(
      screen.getByRole('textbox', { name: 'Message' }),
    ).toBeInTheDocument();
  });
});
