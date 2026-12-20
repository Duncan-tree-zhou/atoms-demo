import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { consoleApi } from '@/features/console/api';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  makeSession,
  publishedUrl,
  SESSION_ID,
} from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

function seedSession(
  overrides: Parameters<typeof makeSession>[0] = {},
  routeNames: string[] = [],
  share: {
    image_url?: string | null;
    favicon_url?: string | null;
  } = {},
) {
  const session = makeSession({
    id: SESSION_ID,
    title: 'Shop app',
    published_url: publishedUrl(SESSION_ID),
    published_at: '2026-12-20T12:00:00Z',
    ...overrides,
  });
  seedMockSession({
    session,
    routeNames,
    share: {
      title: 'Shop app',
      description: 'A shop built with Aether.',
      image_url: null,
      favicon_url: null,
      published_at: '2026-12-20T12:00:00Z',
      ...share,
    },
  });
  return session;
}

function renderConfigRoute() {
  return renderRoutes(createRoutes, {
    route: `/admin/sessions/${SESSION_ID}`,
  });
}

function shareSection(): HTMLElement {
  const heading = screen.getByRole('heading', { name: 'Share & QR' });
  const section = heading.closest('section');
  if (!section) throw new Error('Missing share kit section');
  return section;
}

beforeEach(async () => {
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Session route config page share kit integration', () => {
  test('Should expose the Share & QR section and open the reusable dialog for published sessions', async () => {
    seedSession({}, ['petal-pine']);
    const user = userEvent.setup();
    renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });

    const section = shareSection();
    const trigger = within(section).getByRole('button', { name: 'Share & QR' });
    expect(trigger).toHaveAttribute('aria-haspopup', 'dialog');
    await user.click(trigger);

    const dialog = await screen.findByRole('dialog', { name: 'Share & QR' });
    expect(dialog).toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: 'Share link' }),
    ).toBeInTheDocument();
    const select = screen.getByLabelText(
      'Share link route',
    ) as HTMLSelectElement;
    expect(Array.from(select.options).map((option) => option.value)).toEqual([
      'petal-pine',
      SESSION_ID,
    ]);
    expect(select.value).toBe(SESSION_ID);
    expect(
      within(dialog).getByRole('heading', { name: 'Share card preview' }),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByRole('heading', { name: 'SEO & metadata' }),
    ).toBeInTheDocument();

    await user.click(
      within(dialog).getByRole('button', { name: 'Close share dialog' }),
    );
    expect(
      screen.queryByRole('dialog', { name: 'Share & QR' }),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(trigger).toHaveFocus());
  });

  test('Should show Publish your site first for unpublished config sessions with no aliases or controls', async () => {
    seedSession({ published_url: null, published_at: null }, ['draft-alias']);
    const user = userEvent.setup();
    renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    const section = shareSection();
    await user.click(
      within(section).getByRole('button', { name: 'Share & QR' }),
    );

    expect(
      await screen.findByRole('heading', { name: 'Publish your site first' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Copy link' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Download PNG' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Share link route')).not.toBeInTheDocument();
    expect(screen.queryByText('draft-alias')).not.toBeInTheDocument();
  });

  test('Should show an unavailable note instead of the trigger for all deletion statuses', async () => {
    for (const status of [
      'deleting',
      'delete_ready',
      'delete_failed',
    ] as const) {
      seedSession({ status }, ['petal-pine']);
      const view = renderConfigRoute();
      await screen.findByRole('heading', { name: 'Default route' });
      const section = shareSection();
      expect(
        within(section).getByText(
          'Share kit is unavailable while this session is in deletion.',
        ),
      ).toBeInTheDocument();
      expect(
        within(section).queryByRole('button', { name: 'Share & QR' }),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByRole('dialog', { name: 'Share & QR' }),
      ).not.toBeInTheDocument();
      view.unmount();
    }
  });

  test('Should reflect saved aliases in the share kit after Save and re-fetch on reopen', async () => {
    seedSession({}, []);
    const shareSpy = vi.spyOn(consoleApi, 'getSessionShare');
    const user = userEvent.setup();
    renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    const section = shareSection();
    await user.click(
      within(section).getByRole('button', { name: 'Share & QR' }),
    );
    await screen.findByRole('heading', { name: 'Share link' });
    expect(shareSpy).toHaveBeenCalledTimes(1);
    const firstSelect = screen.getByLabelText(
      'Share link route',
    ) as HTMLSelectElement;
    expect(
      Array.from(firstSelect.options).map((option) => option.value),
    ).toEqual([SESSION_ID]);
    await user.click(
      screen.getByRole('button', { name: 'Close share dialog' }),
    );

    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), ' My-Shop ');
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(await screen.findByText('Route names saved.')).toBeInTheDocument();

    await user.click(
      within(section).getByRole('button', { name: 'Share & QR' }),
    );
    await screen.findByRole('heading', { name: 'Share link' });
    const secondSelect = screen.getByLabelText(
      'Share link route',
    ) as HTMLSelectElement;
    expect(
      Array.from(secondSelect.options).map((option) => option.value),
    ).toEqual(['my-shop', SESSION_ID]);
    expect(secondSelect.value).toBe(SESSION_ID);
    expect(shareSpy).toHaveBeenCalledTimes(2);
  });
});
