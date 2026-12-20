import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import type { SessionRouteConfig } from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  configUrl,
  makeSession,
  makeSessionRouteConfig,
  OTHER_SESSION_ID,
  publishedUrl,
  SESSION_ID,
  sessionUrl,
  stubClipboard,
  worker,
} from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';
import SessionRouteConfigPage from './SessionRouteConfigPage';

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

function seedSession(
  overrides: Parameters<typeof makeSession>[0] = {},
  routeNames: string[] = [],
) {
  const session = makeSession({
    title: 'Shop app',
    ...overrides,
  });
  seedMockSession({ session, routeNames });
  return session;
}

function renderConfigRoute(sessionId = SESSION_ID) {
  return renderRoutes(createRoutes, {
    route: `/admin/sessions/${sessionId}`,
  });
}

function configPageWithApi(api: ConsoleApi) {
  return renderRoutes(
    () => [
      {
        path: '/admin/sessions/:sessionId',
        element: <SessionRouteConfigPage api={api} />,
      },
    ],
    { route: `/admin/sessions/${SESSION_ID}` },
  );
}

function rowFor(label: string): HTMLElement {
  const input = screen.getByLabelText(label);
  const row = input.closest('li');
  if (!row) throw new Error(`No row for ${label}`);
  return row;
}

beforeEach(async () => {
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Session route configuration page', () => {
  test('Should show loading, then the read-only default route, editable rows, previews and saved routes', async () => {
    seedSession({ id: SESSION_ID, title: 'Shop app' });
    const pending = deferred<SessionRouteConfig>();
    worker.use(
      http.get(configUrl(SESSION_ID), async () => {
        const config = await pending.promise;
        return HttpResponse.json(config);
      }),
    );
    renderConfigRoute();

    expect(
      screen.getByRole('heading', { name: 'Route configuration' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText('Loading route configuration…'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('link', { name: 'Back to admin console' }),
    ).toHaveAttribute('href', '/admin');

    await act(async () => {
      pending.resolve(
        makeSessionRouteConfig({
          session_id: SESSION_ID,
          route_names: ['my-shop', 'landing'],
        }),
      );
    });

    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    expect(await screen.findByText('Shop app')).toBeInTheDocument();
    expect(screen.getByText('Idle')).toBeInTheDocument();
    const defaultInput = screen.getByLabelText(
      'Default route URL',
    ) as HTMLInputElement;
    expect(defaultInput.value).toBe(publishedUrl(SESSION_ID));
    expect(defaultInput).toHaveAttribute('readonly');
    expect(defaultInput).toHaveAttribute('aria-readonly', 'true');
    const defaultSection = screen
      .getByRole('heading', { name: 'Default route' })
      .closest('section');
    expect(defaultSection).not.toBeNull();
    if (!defaultSection) throw new Error('Missing default route section');
    expect(
      within(defaultSection).getByText(`/p/${SESSION_ID}/`),
    ).toBeInTheDocument();
    expect(
      within(defaultSection).getByRole('button', { name: 'Copy URL' }),
    ).toBeInTheDocument();

    const input1 = screen.getByLabelText('Route name 1') as HTMLInputElement;
    const input2 = screen.getByLabelText('Route name 2') as HTMLInputElement;
    expect(input1.value).toBe('my-shop');
    expect(input2.value).toBe('landing');
    const row1 = rowFor('Route name 1');
    const row2 = rowFor('Route name 2');
    expect(within(row1).getByText('/p/my-shop/')).toBeInTheDocument();
    expect(
      within(row1).getByText('https://atoms.treezh.com/p/my-shop/'),
    ).toBeInTheDocument();
    expect(within(row2).getByText('/p/landing/')).toBeInTheDocument();
    expect(
      within(row2).getByText('https://atoms.treezh.com/p/landing/'),
    ).toBeInTheDocument();
    expect(screen.getByText('2 of 5 used')).toBeInTheDocument();
    expect(
      screen.queryByText(/This session is in deletion/),
    ).not.toBeInTheDocument();

    const savedSection = screen
      .getByRole('heading', { name: 'Saved routes' })
      .closest('section');
    expect(savedSection).not.toBeNull();
    if (!savedSection) throw new Error('Missing saved routes section');
    expect(within(savedSection).getByText('/p/my-shop/')).toBeInTheDocument();
    expect(within(savedSection).getByText('/p/landing/')).toBeInTheDocument();
    expect(
      within(savedSection).getByText(`/p/${SESSION_ID}/`),
    ).toBeInTheDocument();
    expect(within(savedSection).getAllByText('Custom')).toHaveLength(2);
    expect(within(savedSection).getByText('Default')).toBeInTheDocument();

    const save = screen.getByRole('button', { name: 'Save route names' });
    expect(save).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
  });

  test('Should show a clear not-found state with a link back to admin on 404', async () => {
    renderConfigRoute();
    expect(
      await screen.findByRole('heading', { name: 'Session not found' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/does not exist or may have been permanently deleted/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('link', { name: 'View all sessions' }),
    ).toHaveAttribute('href', '/admin');
    expect(
      screen.getByRole('link', { name: 'Back to admin console' }),
    ).toHaveAttribute('href', '/admin');
    expect(
      screen.queryByRole('button', { name: /Retry/ }),
    ).not.toBeInTheDocument();
  });

  test('Should show a load error with Retry and ignore a non-blocking session metadata failure', async () => {
    seedSession();
    let configCalls = 0;
    worker.use(
      http.get(configUrl(SESSION_ID), () => {
        configCalls += 1;
        if (configCalls === 1) {
          return errorEnvelope(500, 'internal_error', 'Config failed.');
        }
        return HttpResponse.json(
          makeSessionRouteConfig({ session_id: SESSION_ID }),
        );
      }),
    );
    const view = renderConfigRoute();
    expect(
      await screen.findByText('Could not load route configuration'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Retry loading route configuration' }),
    ).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(
      screen.getByRole('button', { name: 'Retry loading route configuration' }),
    );
    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    expect(configCalls).toBe(2);
    view.unmount();

    worker.resetHandlers();
    worker.use(
      http.get(sessionUrl(SESSION_ID), () =>
        errorEnvelope(500, 'internal_error', 'Session metadata failed.'),
      ),
    );
    renderConfigRoute();
    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Route configuration' }),
    ).toBeInTheDocument();
    expect(screen.getByText(SESSION_ID)).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();
    expect(
      screen.queryByText('Could not load route configuration'),
    ).not.toBeInTheDocument();
  });

  test('Should validate add/edit/remove, previews, duplicates, UUIDs, pattern and trim/lowercase', async () => {
    seedSession({}, ['my-shop']);
    const user = userEvent.setup();
    renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    expect(screen.getByLabelText('Route name 1')).toHaveValue('my-shop');

    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    const input2 = screen.getByLabelText('Route name 2');
    expect(input2).toHaveValue('');
    expect(
      screen.getByText('Enter a route name to preview its URL.'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Enter a route name or remove this row.',
    );

    await user.click(
      screen.getByRole('button', { name: 'Remove route name 2' }),
    );
    expect(screen.queryByLabelText('Route name 2')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    const newInput2 = screen.getByLabelText('Route name 2');
    await user.type(newInput2, '  Landing  ');
    expect(
      within(rowFor('Route name 2')).getByText('/p/landing/'),
    ).toBeInTheDocument();
    expect(
      within(rowFor('Route name 2')).getByText(
        'https://atoms.treezh.com/p/landing/',
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();

    await user.clear(newInput2);
    await user.type(newInput2, ' My-Shop ');
    const duplicateRow = rowFor('Route name 2');
    expect(
      within(duplicateRow).getByText(
        'Duplicate route name. Each route name must be unique.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Duplicate route name. Each route name must be unique.',
    );
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeDisabled();

    await user.clear(newInput2);
    await user.type(newInput2, '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f');
    expect(
      within(rowFor('Route name 2')).getByText(/UUID/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeDisabled();

    await user.clear(newInput2);
    await user.type(newInput2, 'Bad_Name');
    expect(
      within(rowFor('Route name 2')).getByText(/1-64 lowercase letters/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeDisabled();

    await user.clear(newInput2);
    await user.type(newInput2, 'landing');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();

    await user.click(
      screen.getByRole('button', { name: 'Remove route name 1' }),
    );
    expect(screen.getByLabelText('Route name 1')).toHaveValue('landing');
    expect(screen.getByText('1 of 5 used')).toBeInTheDocument();
  });

  test('Should enforce the five-route maximum with a clear message', async () => {
    seedSession({}, []);
    const user = userEvent.setup();
    renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    expect(screen.getByText(/No custom route names yet/)).toBeInTheDocument();
    for (let index = 0; index < 5; index += 1) {
      await user.click(screen.getByRole('button', { name: 'Add route name' }));
    }
    expect(screen.getByText('5 of 5 used')).toBeInTheDocument();
    expect(
      screen.getByText('Maximum of 5 custom route names reached.'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Add route name' }),
    ).toBeDisabled();
    await user.click(
      screen.getByRole('button', { name: 'Remove route name 5' }),
    );
    expect(
      screen.getByRole('button', { name: 'Add route name' }),
    ).toBeEnabled();
    expect(
      screen.queryByText('Maximum of 5 custom route names reached.'),
    ).not.toBeInTheDocument();
  });

  test('Should disable Save while pending, send normalized names in order and update from the response', async () => {
    const session = makeSession({ title: 'Save app' });
    const initialConfig = makeSessionRouteConfig({
      session_id: SESSION_ID,
      route_names: [],
    });
    const savePending = deferred<SessionRouteConfig>();
    let submittedNames: string[] | null = null;
    const updateSessionConfig = vi
      .fn<ConsoleApi['updateSessionConfig']>()
      .mockImplementation((_id, names) => {
        submittedNames = names;
        return savePending.promise;
      });
    const api: ConsoleApi = {
      ...consoleApi,
      getSession: vi.fn().mockResolvedValue(session),
      getSessionConfig: vi.fn().mockResolvedValue(initialConfig),
      updateSessionConfig,
    };
    const user = userEvent.setup();
    configPageWithApi(api);
    await screen.findByRole('heading', { name: 'Default route' });

    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), ' My-Shop ');
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 2'), 'LANDING');
    await user.click(screen.getByRole('button', { name: 'Save route names' }));

    const saveButton = screen.getByRole('button', { name: 'Saving…' });
    expect(saveButton).toBeDisabled();
    expect(screen.getByLabelText('Route name 1')).toBeDisabled();
    expect(screen.getByLabelText('Route name 2')).toBeDisabled();
    expect(
      screen.getByRole('button', { name: 'Add route name' }),
    ).toBeDisabled();
    expect(
      screen.getByRole('button', { name: 'Remove route name 1' }),
    ).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
    expect(updateSessionConfig).toHaveBeenCalledTimes(1);
    expect(submittedNames).toEqual(['my-shop', 'landing']);

    await act(async () => {
      savePending.resolve(
        makeSessionRouteConfig({
          session_id: SESSION_ID,
          route_names: ['my-shop', 'landing'],
        }),
      );
    });

    expect(await screen.findByText('Route names saved.')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Route names saved.');
    expect(screen.getByLabelText('Route name 1')).toHaveValue('my-shop');
    expect(screen.getByLabelText('Route name 2')).toHaveValue('landing');
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
    const savedSection = screen
      .getByRole('heading', { name: 'Saved routes' })
      .closest('section');
    expect(savedSection).not.toBeNull();
    if (!savedSection) throw new Error('Missing saved routes section');
    expect(within(savedSection).getByText('/p/my-shop/')).toBeInTheDocument();
    expect(within(savedSection).getByText('/p/landing/')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  test('Should save through the contract PUT, show polite status, and reflect aliases after navigating back to admin', async () => {
    seedSession({ title: 'Saved app' }, []);
    const user = userEvent.setup();
    const { router } = renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), ' My-Shop ');
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 2'), 'landing');
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(await screen.findByText('Route names saved.')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Route names saved.');
    expect(screen.getByLabelText('Route name 1')).toHaveValue('my-shop');
    expect(router.state.location.pathname).toBe(
      `/admin/sessions/${SESSION_ID}`,
    );

    await user.click(
      screen.getByRole('link', { name: 'Back to admin console' }),
    );
    expect(
      await screen.findByRole('heading', { name: 'Admin console' }),
    ).toBeInTheDocument();
    const sessionsTable = await screen.findByRole('table', {
      name: 'Retained sessions',
    });
    const sessionRow = within(sessionsTable)
      .getByText('Saved app')
      .closest('tr');
    expect(sessionRow).not.toBeNull();
    if (!sessionRow) throw new Error('Missing session row');
    expect(
      await within(sessionRow).findByText('2 custom routes'),
    ).toBeInTheDocument();
    expect(within(sessionRow).getByText('/p/my-shop/')).toBeInTheDocument();
    expect(within(sessionRow).getByText('/p/landing/')).toBeInTheDocument();
  });

  test('Should allow removing all aliases to clear custom routes and reflect zero on admin', async () => {
    seedSession({ title: 'Clear app' }, ['my-shop']);
    const user = userEvent.setup();
    renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    await user.click(
      screen.getByRole('button', { name: 'Remove route name 1' }),
    );
    expect(screen.getByText(/No custom route names yet/)).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(await screen.findByText('Route names saved.')).toBeInTheDocument();
    const savedSection = screen
      .getByRole('heading', { name: 'Saved routes' })
      .closest('section');
    expect(savedSection).not.toBeNull();
    if (!savedSection) throw new Error('Missing saved routes section');
    expect(
      within(savedSection).queryByText('/p/my-shop/'),
    ).not.toBeInTheDocument();

    await user.click(
      screen.getByRole('link', { name: 'Back to admin console' }),
    );
    const sessionsTable = await screen.findByRole('table', {
      name: 'Retained sessions',
    });
    const sessionRow = within(sessionsTable)
      .getByText('Clear app')
      .closest('tr');
    expect(sessionRow).not.toBeNull();
    if (!sessionRow) throw new Error('Missing session row');
    expect(
      await within(sessionRow).findByText('0 custom routes'),
    ).toBeInTheDocument();
    expect(
      within(sessionRow).queryByText('/p/my-shop/'),
    ).not.toBeInTheDocument();
  });

  test('Should show the exact conflict message, preserve edits and let Cancel revert', async () => {
    seedSession({ title: 'Conflict app' }, []);
    seedMockSession({
      session: makeSession({
        id: OTHER_SESSION_ID,
        title: 'Other app',
        updated_at: '2026-12-20T07:00:00Z',
      }),
      routeNames: ['my-shop'],
    });
    const user = userEvent.setup();
    renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), 'My-Shop');
    await user.click(screen.getByRole('button', { name: 'Save route names' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Route name is already in use.');
    expect(screen.getByLabelText('Route name 1')).toHaveValue('My-Shop');
    const savedSection = screen
      .getByRole('heading', { name: 'Saved routes' })
      .closest('section');
    expect(savedSection).not.toBeNull();
    if (!savedSection) throw new Error('Missing saved routes section');
    expect(
      within(savedSection).queryByText('/p/my-shop/'),
    ).not.toBeInTheDocument();

    const cancel = screen.getByRole('button', { name: 'Cancel' });
    expect(cancel).toBeEnabled();
    await user.click(cancel);
    expect(screen.getByText(/No custom route names yet/)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
  });

  test('Should show the server field-level 400 message and preserve edits', async () => {
    seedSession({}, []);
    worker.use(
      http.put(configUrl(SESSION_ID), () =>
        errorEnvelope(
          400,
          'invalid_request',
          'Route name "new-name" is not allowed by policy.',
        ),
      ),
    );
    const user = userEvent.setup();
    renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), 'new-name');
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(
      'Route name "new-name" is not allowed by policy.',
    );
    expect(screen.getByLabelText('Route name 1')).toHaveValue('new-name');
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();
  });

  test('Should handle PUT 404 session_not_found and 409 session_deleting while preserving edits', async () => {
    seedSession({}, []);
    let putMode: 'not_found' | 'deleting' = 'not_found';
    worker.use(
      http.put(configUrl(SESSION_ID), () =>
        putMode === 'not_found'
          ? errorEnvelope(404, 'session_not_found', 'Session not found.')
          : errorEnvelope(
              409,
              'session_deleting',
              'Session is in deletion; route configuration cannot be changed.',
            ),
      ),
    );
    const user = userEvent.setup();
    const view = renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), 'pending-shop');
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'This session is no longer available.',
    );
    expect(screen.getByLabelText('Route name 1')).toHaveValue('pending-shop');

    putMode = 'deleting';
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    const deletionNote = await screen.findByRole('note');
    expect(deletionNote.textContent).toContain('This session is in deletion.');
    expect(screen.getByRole('alert').textContent).toContain(
      'This session is in deletion. Route names cannot be changed until cleanup finishes or is finalized.',
    );
    expect(screen.getByLabelText('Route name 1')).toBeDisabled();
    expect(screen.getByLabelText('Route name 1')).toHaveValue('pending-shop');
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
    expect(
      screen.getByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Saved routes' }),
    ).toBeInTheDocument();
    view.unmount();
  });

  test('Should handle network errors, preserve edits and allow retrying Save', async () => {
    seedSession({}, []);
    worker.use(http.put(configUrl(SESSION_ID), () => HttpResponse.error()));
    const user = userEvent.setup();
    renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), 'retry-shop');
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Could not reach the Aether server. Check your connection and try again. Your edits are still here.',
    );
    expect(screen.getByLabelText('Route name 1')).toHaveValue('retry-shop');
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeEnabled();

    worker.resetHandlers();
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(await screen.findByText('Route names saved.')).toBeInTheDocument();
    expect(screen.getByLabelText('Route name 1')).toHaveValue('retry-shop');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  test('Should disable editing with an explanatory note in every deletion status', async () => {
    const cases = [
      { status: 'deleting' as const, label: 'Deleting' },
      { status: 'delete_ready' as const, label: 'Ready to delete' },
      { status: 'delete_failed' as const, label: 'Delete failed' },
    ];
    for (const item of cases) {
      seedSession({ title: `Deletion ${item.status}`, status: item.status }, [
        'my-shop',
      ]);
      const view = renderConfigRoute();
      expect(
        await screen.findByRole('heading', { name: 'Default route' }),
      ).toBeInTheDocument();
      expect(await screen.findByText(item.label)).toBeInTheDocument();
      const note = screen.getByRole('note');
      expect(note.textContent).toContain('This session is in deletion.');
      expect(note.textContent).toContain(`Current status: ${item.label}.`);
      expect(screen.getByLabelText('Route name 1')).toBeDisabled();
      expect(
        screen.getByRole('button', { name: 'Add route name' }),
      ).toBeDisabled();
      expect(
        screen.getByRole('button', { name: 'Save route names' }),
      ).toBeDisabled();
      expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
      expect(screen.getByLabelText('Default route URL')).toHaveValue(
        publishedUrl(SESSION_ID),
      );
      expect(
        screen.getByRole('heading', { name: 'Saved routes' }),
      ).toBeInTheDocument();
      view.unmount();
    }
  });

  test('Should not submit or navigate when Enter is pressed in route inputs', async () => {
    seedSession({}, ['my-shop']);
    let putCalls = 0;
    worker.use(
      http.put(configUrl(SESSION_ID), () => {
        putCalls += 1;
        return errorEnvelope(500, 'internal_error', 'Should not be called.');
      }),
    );
    const user = userEvent.setup();
    const { router } = renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    const input = screen.getByLabelText('Route name 1');
    await user.click(input);
    await user.keyboard('{Enter}');
    expect(putCalls).toBe(0);
    expect(router.state.location.pathname).toBe(
      `/admin/sessions/${SESSION_ID}`,
    );
    expect(screen.queryByText('Route names saved.')).not.toBeInTheDocument();
  });

  test('Should copy the default URL and report clipboard failures gracefully', async () => {
    seedSession({}, []);
    const user = userEvent.setup();
    renderConfigRoute();
    await screen.findByRole('heading', { name: 'Default route' });
    const copied: string[] = [];
    const restore = stubClipboard(async (text) => {
      copied.push(text);
    });
    try {
      await user.click(screen.getByRole('button', { name: 'Copy URL' }));
      expect(copied).toEqual([publishedUrl(SESSION_ID)]);
      expect(
        await screen.findByText('Copied default URL.'),
      ).toBeInTheDocument();
      expect(screen.getByRole('status')).toHaveTextContent(
        'Copied default URL.',
      );
    } finally {
      restore();
    }
    const restoreFailure = stubClipboard(async () => {
      throw new Error('denied');
    });
    try {
      await user.click(screen.getByRole('button', { name: 'Copy URL' }));
      expect(await screen.findByRole('alert')).toHaveTextContent(
        'Could not copy the URL. Select the URL field and copy it manually.',
      );
    } finally {
      restoreFailure();
    }
  });

  test('Should handle runtime 401 on config load and config save with next redirect', async () => {
    seedSession({}, []);
    worker.use(
      http.get(configUrl(SESSION_ID), () =>
        errorEnvelope(401, 'not_authenticated', 'Authentication required.'),
      ),
    );
    const getView = renderRoutes(createRoutes, {
      route: `/admin/sessions/${SESSION_ID}?tab=routes`,
    });
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(getView.router.state.location.pathname).toBe('/login');
    expect(getView.router.state.location.search).toBe(
      `?next=${encodeURIComponent(`/admin/sessions/${SESSION_ID}?tab=routes`)}`,
    );
    expect(getView.router.state.historyAction).toBe('REPLACE');
    expect(
      screen.queryByText('Could not load route configuration'),
    ).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('not_authenticated');
    getView.unmount();

    worker.resetHandlers();
    seedSession({}, []);
    const user = userEvent.setup();
    const putView = renderRoutes(createRoutes, {
      route: `/admin/sessions/${SESSION_ID}`,
    });
    await screen.findByRole('heading', { name: 'Default route' });
    worker.use(
      http.put(configUrl(SESSION_ID), () =>
        errorEnvelope(401, 'not_authenticated', 'Authentication required.'),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), 'new-shop');
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(putView.router.state.location.pathname).toBe('/login');
    expect(putView.router.state.location.search).toBe(
      `?next=${encodeURIComponent(`/admin/sessions/${SESSION_ID}`)}`,
    );
    expect(putView.router.state.historyAction).toBe('REPLACE');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('not_authenticated');
    await waitFor(() =>
      expect(putView.router.state.location.pathname).toBe('/login'),
    );
  });

  test('Should be usable without horizontal overflow at 390px', async () => {
    await page.viewport(390, 844);
    seedSession(
      {
        title:
          'A long session title for mobile route configuration without horizontal overflow',
      },
      ['my-shop', 'landing'],
    );
    const user = userEvent.setup();
    renderConfigRoute();
    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('Route name 1')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Copy URL' })).toBeVisible();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    expect(screen.getByLabelText('Route name 3')).toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });
});
