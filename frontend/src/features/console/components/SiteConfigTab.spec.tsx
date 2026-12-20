import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import type { SessionRouteConfig } from '@/features/console/admin-types';
import { consoleApi } from '@/features/console/api';
import { resetMockStore, seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  configUrl,
  connectSocket,
  dataUrl,
  installMockWebSocket,
  latestSocket,
  makeSession,
  makeSessionDeletedFrame,
  makeSessionRouteConfig,
  makeSiteDataCollection,
  makeSiteDataRecord,
  OTHER_SESSION_ID,
  publishedUrl,
  SESSION_ID,
  sessionUrl,
  stubClipboard,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes, renderWithProviders } from '@/test/render';
import { SiteConfigPanel } from './SiteConfigPanel';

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

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: ReturnType<typeof makeSession>,
) {
  const beforeSockets = MockWebSocket.instances.length;
  const view = renderRoutes(createRoutes, { route: '/' });
  await user.click(
    await screen.findByRole('button', {
      name: new RegExp(`^${session.title}`),
    }),
  );
  await waitFor(() =>
    expect(MockWebSocket.instances.length).toBe(beforeSockets + 1),
  );
  const socket = latestSocket();
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return view;
}

async function openSiteConfig(
  user: ReturnType<typeof userEvent.setup>,
  session: ReturnType<typeof makeSession>,
) {
  await openSession(user, session);
  await user.click(screen.getByRole('tab', { name: 'Site config' }));
  expect(
    await screen.findByRole('heading', { name: 'Site configuration' }),
  ).toBeInTheDocument();
}

function rowFor(label: string): HTMLElement {
  const input = screen.getByLabelText(label);
  const row = input.closest('li');
  if (!row) throw new Error(`No row for ${label}`);
  return row;
}

beforeEach(async () => {
  installMockWebSocket();
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Console Site config tab', () => {
  test('Should show loading, then the read-only default route, editable row, previews and saved routes', async () => {
    const session = seedSession({ id: SESSION_ID, title: 'Shop app' }, [
      'my-shop',
    ]);
    const pending = deferred<SessionRouteConfig>();
    worker.use(
      http.get(configUrl(SESSION_ID), async () => {
        const config = await pending.promise;
        return HttpResponse.json(config);
      }),
    );
    const user = userEvent.setup();
    await openSession(user, session);

    await user.click(screen.getByRole('tab', { name: 'Site config' }));
    expect(
      screen.getByRole('heading', { name: 'Site configuration' }),
    ).toBeInTheDocument();
    const panel = document.getElementById('console-panel-site-config');
    expect(panel).not.toHaveAttribute('hidden');
    expect(panel).toHaveAttribute('aria-labelledby', 'console-tab-site-config');
    expect(
      screen.getByText('Loading route configuration…'),
    ).toBeInTheDocument();

    await act(async () => {
      pending.resolve(
        makeSessionRouteConfig({
          session_id: SESSION_ID,
          route_names: ['my-shop'],
        }),
      );
    });

    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    const sessionRegion = screen.getByRole('region', { name: 'Session chat' });
    expect(
      within(sessionRegion).getByRole('heading', {
        level: 1,
        name: 'Shop app',
      }),
    ).toBeInTheDocument();
    expect(within(sessionRegion).getAllByText('Idle').length).toBeGreaterThan(
      0,
    );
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
    expect(input1.value).toBe('my-shop');
    expect(screen.queryByLabelText('Route name 2')).not.toBeInTheDocument();
    const row1 = rowFor('Route name 1');
    expect(within(row1).getByText('/p/my-shop/')).toBeInTheDocument();
    expect(
      within(row1).getByText('https://atoms.treezh.com/p/my-shop/'),
    ).toBeInTheDocument();
    expect(screen.getByText('1 of 1 used')).toBeInTheDocument();
    expect(
      screen.getByText('Maximum of 1 custom route name reached.'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Add route name' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/This session is in deletion/),
    ).not.toBeInTheDocument();

    const savedSection = screen
      .getByRole('heading', { name: 'Saved routes' })
      .closest('section');
    expect(savedSection).not.toBeNull();
    if (!savedSection) throw new Error('Missing saved routes section');
    expect(within(savedSection).getByText('/p/my-shop/')).toBeInTheDocument();
    expect(
      within(savedSection).queryByText('/p/landing/'),
    ).not.toBeInTheDocument();
    expect(
      within(savedSection).getByText(`/p/${SESSION_ID}/`),
    ).toBeInTheDocument();
    expect(within(savedSection).getAllByText('Custom')).toHaveLength(1);
    expect(within(savedSection).getByText('Default')).toBeInTheDocument();

    const save = screen.getByRole('button', { name: 'Save route names' });
    expect(save).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
  });

  test('Should show a clear not-found state with a Back to Chat action on 404', async () => {
    const session = seedSession({ title: 'Missing config app' });
    worker.use(
      http.get(configUrl(SESSION_ID), () =>
        errorEnvelope(404, 'session_not_found', 'Session not found.'),
      ),
    );
    const user = userEvent.setup();
    await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Site config' }));

    expect(
      await screen.findByRole('heading', { name: 'Session not found' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/does not exist or may have been permanently deleted/),
    ).toBeInTheDocument();
    expect(screen.getByText(SESSION_ID)).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: /Retry/ }),
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Back to Chat' }));
    expect(screen.getByRole('tab', { name: 'Chat' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(
      screen.getByRole('textbox', { name: 'Message' }),
    ).toBeInTheDocument();
  });

  test('Should show a load error with Retry and ignore a non-blocking session metadata failure', async () => {
    const session = seedSession();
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
    const user = userEvent.setup();
    const consoleView = await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Site config' }));
    expect(
      await screen.findByText('Could not load route configuration'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Retry loading route configuration' }),
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole('button', { name: 'Retry loading route configuration' }),
    );
    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    expect(configCalls).toBe(2);
    consoleView.unmount();

    worker.resetHandlers();
    worker.use(
      http.get(sessionUrl(SESSION_ID), () =>
        errorEnvelope(500, 'internal_error', 'Session metadata failed.'),
      ),
    );
    const view = renderWithProviders(
      <SiteConfigPanel sessionId={SESSION_ID} />,
    );
    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Site configuration' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();
    expect(
      screen.queryByText('Could not load route configuration'),
    ).not.toBeInTheDocument();
    view.unmount();
  });

  test('Should validate 0/1 rows, add/remove, previews, UUID, pattern and trim/lowercase', async () => {
    const session = seedSession({}, []);
    const user = userEvent.setup();
    await openSiteConfig(user, session);
    await screen.findByRole('heading', { name: 'Default route' });
    expect(screen.getByText('0 of 1 used')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Add route name' }),
    ).toBeVisible();
    expect(screen.getByText(/No custom route names yet/)).toBeInTheDocument();
    expect(
      screen.getByText(
        /Add a friendly path under \/p\/<route-name>\/ beside the default route\. Up to 1 friendly path; names are compared after trimming whitespace and lowercasing\./,
      ),
    ).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    const input = screen.getByLabelText('Route name 1');
    expect(input).toHaveValue('');
    expect(screen.getByText('1 of 1 used')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Add route name' }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText('Maximum of 1 custom route name reached.'),
    ).toBeInTheDocument();
    expect(screen.queryByLabelText('Route name 2')).not.toBeInTheDocument();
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
      screen.getByRole('button', { name: 'Remove route name 1' }),
    );
    expect(screen.queryByLabelText('Route name 1')).not.toBeInTheDocument();
    expect(screen.getByText('0 of 1 used')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Add route name' }),
    ).toBeVisible();
    expect(
      screen.queryByText('Maximum of 1 custom route name reached.'),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    const newInput = screen.getByLabelText('Route name 1');
    await user.type(newInput, '  Landing  ');
    expect(
      within(rowFor('Route name 1')).getByText('/p/landing/'),
    ).toBeInTheDocument();
    expect(
      within(rowFor('Route name 1')).getByText(
        'https://atoms.treezh.com/p/landing/',
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();

    await user.clear(newInput);
    await user.type(newInput, '8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f');
    expect(
      within(rowFor('Route name 1')).getByText(/UUID/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeDisabled();

    await user.clear(newInput);
    await user.type(newInput, 'Bad_Name');
    expect(
      within(rowFor('Route name 1')).getByText(/1-64 lowercase letters/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeDisabled();

    await user.clear(newInput);
    await user.type(newInput, 'landing');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();
  });

  test('Should enforce the one-route maximum with a clear message and hide Add at max', async () => {
    const session = seedSession({}, []);
    const user = userEvent.setup();
    await openSiteConfig(user, session);
    await screen.findByRole('heading', { name: 'Default route' });
    expect(screen.getByText('0 of 1 used')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Add route name' }),
    ).toBeVisible();
    expect(
      screen.queryByText('Maximum of 1 custom route name reached.'),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    expect(screen.getByText('1 of 1 used')).toBeInTheDocument();
    expect(
      screen.getByText('Maximum of 1 custom route name reached.'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Add route name' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Route name 2')).not.toBeInTheDocument();
    expect(screen.getAllByLabelText(/^Route name \d+/)).toHaveLength(1);

    await user.click(
      screen.getByRole('button', { name: 'Remove route name 1' }),
    );
    expect(screen.getByText('0 of 1 used')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Add route name' }),
    ).toBeVisible();
    expect(
      screen.queryByText('Maximum of 1 custom route name reached.'),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    expect(screen.getByText('1 of 1 used')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Add route name' }),
    ).not.toBeInTheDocument();
  });

  test('Should disable Save while pending, send the normalized single name and update from the response', async () => {
    const session = seedSession({ title: 'Save app' }, []);
    const savePending = deferred<SessionRouteConfig>();
    let submittedBody: unknown = null;
    worker.use(
      http.put(configUrl(SESSION_ID), async ({ request }) => {
        submittedBody = await request.json();
        return HttpResponse.json(await savePending.promise);
      }),
    );
    const user = userEvent.setup();
    await openSiteConfig(user, session);
    await screen.findByRole('heading', { name: 'Default route' });

    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), ' My-Shop ');
    expect(
      screen.queryByRole('button', { name: 'Add route name' }),
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Save route names' }));

    const saveButton = screen.getByRole('button', { name: 'Saving…' });
    expect(saveButton).toBeDisabled();
    expect(screen.getByLabelText('Route name 1')).toBeDisabled();
    expect(
      screen.queryByRole('button', { name: 'Add route name' }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Remove route name 1' }),
    ).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
    expect(submittedBody).toEqual({ route_names: ['my-shop'] });

    await act(async () => {
      savePending.resolve(
        makeSessionRouteConfig({
          session_id: SESSION_ID,
          route_names: ['my-shop'],
        }),
      );
    });

    expect(await screen.findByText('Route names saved.')).toBeInTheDocument();
    expect(screen.getByText('Route names saved.')).toHaveAttribute(
      'role',
      'status',
    );
    expect(screen.getByLabelText('Route name 1')).toHaveValue('my-shop');
    expect(screen.getByText('1 of 1 used')).toBeInTheDocument();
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
    expect(
      within(savedSection).queryByText('/p/landing/'),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  test('Should allow removing all aliases to clear custom routes while keeping the default route', async () => {
    const session = seedSession({ title: 'Clear app' }, ['my-shop']);
    const putSpy = vi.spyOn(consoleApi, 'updateSessionConfig');
    const user = userEvent.setup();
    await openSiteConfig(user, session);
    await screen.findByRole('heading', { name: 'Default route' });
    await user.click(
      screen.getByRole('button', { name: 'Remove route name 1' }),
    );
    expect(screen.getByText('0 of 1 used')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Add route name' }),
    ).toBeVisible();
    expect(screen.getByText(/No custom route names yet/)).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(await screen.findByText('Route names saved.')).toBeInTheDocument();
    expect(putSpy).toHaveBeenCalledTimes(1);
    expect(putSpy.mock.calls[0]?.[1]).toEqual([]);
    const savedSection = screen
      .getByRole('heading', { name: 'Saved routes' })
      .closest('section');
    expect(savedSection).not.toBeNull();
    if (!savedSection) throw new Error('Missing saved routes section');
    expect(
      within(savedSection).queryByText('/p/my-shop/'),
    ).not.toBeInTheDocument();
    expect(
      within(savedSection).getByText(`/p/${SESSION_ID}/`),
    ).toBeInTheDocument();
  });

  test('Should show the exact conflict message, preserve edits and let Cancel revert', async () => {
    const session = seedSession({ title: 'Conflict app' }, []);
    seedMockSession({
      session: makeSession({
        id: OTHER_SESSION_ID,
        title: 'Other app',
        updated_at: '2026-12-20T07:00:00Z',
      }),
      routeNames: ['my-shop'],
    });
    const user = userEvent.setup();
    await openSiteConfig(user, session);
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

  test('Should show the server max-1 400 message and fallback while preserving edits', async () => {
    const session = seedSession({}, []);
    let message = 'At most 1 custom route name is allowed.';
    worker.use(
      http.put(configUrl(SESSION_ID), () =>
        errorEnvelope(400, 'invalid_request', message),
      ),
    );
    const user = userEvent.setup();
    await openSiteConfig(user, session);
    await screen.findByRole('heading', { name: 'Default route' });
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), 'new-name');
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'At most 1 custom route name is allowed.',
    );
    expect(screen.getByLabelText('Route name 1')).toHaveValue('new-name');
    expect(screen.getByText('1 of 1 used')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Add route name' }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeEnabled();
    const savedSection = screen
      .getByRole('heading', { name: 'Saved routes' })
      .closest('section');
    expect(savedSection).not.toBeNull();
    if (!savedSection) throw new Error('Missing saved routes section');
    expect(
      within(savedSection).queryByText('/p/new-name/'),
    ).not.toBeInTheDocument();

    message = '   ';
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The route name was rejected as invalid. Check the route name and try again.',
    );
    expect(screen.getByLabelText('Route name 1')).toHaveValue('new-name');
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeEnabled();
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.getByText(/No custom route names yet/)).toBeInTheDocument();
    expect(screen.getByText('0 of 1 used')).toBeInTheDocument();
  });

  test('Should reject more than one route name in the mock PUT endpoint without mutating saved routes', async () => {
    seedSession({ title: 'Mock limit app' }, ['my-shop']);
    const response = await fetch(configUrl(SESSION_ID), {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ route_names: ['second-shop', 'third-shop'] }),
    });
    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({
      error: {
        code: 'invalid_request',
        message: 'At most 1 custom route name is allowed.',
      },
    });
    const getResponse = await fetch(configUrl(SESSION_ID));
    expect(getResponse.status).toBe(200);
    expect(await getResponse.json()).toMatchObject({
      route_names: ['my-shop'],
    });
  });

  test('Should trim legacy >1 GET route names to the first alias with a notice and never PUT more than one', async () => {
    const session = seedSession({ title: 'Legacy config app' }, [
      'my-shop',
      'landing',
    ]);
    const putSpy = vi.spyOn(consoleApi, 'updateSessionConfig');
    const user = userEvent.setup();
    await openSiteConfig(user, session);
    await screen.findByRole('heading', { name: 'Default route' });
    expect(screen.getByText('1 of 1 used')).toBeInTheDocument();
    expect(screen.getByLabelText('Route name 1')).toHaveValue('my-shop');
    expect(screen.queryByLabelText('Route name 2')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Add route name' }),
    ).not.toBeInTheDocument();
    const legacyNotice = screen.getByRole('note');
    expect(legacyNotice).toHaveAttribute('data-route-legacy-notice', 'true');
    expect(legacyNotice).toHaveTextContent(
      'Only 1 custom route name is supported. Showing the first saved route name; save to keep only this name, or remove it to clear custom routes.',
    );
    expect(
      screen
        .getByLabelText('Route name 1')
        .closest('fieldset')
        ?.getAttribute('aria-describedby'),
    ).toContain(legacyNotice.id);
    const savedSection = screen
      .getByRole('heading', { name: 'Saved routes' })
      .closest('section');
    expect(savedSection).not.toBeNull();
    if (!savedSection) throw new Error('Missing saved routes section');
    expect(within(savedSection).getByText('/p/my-shop/')).toBeInTheDocument();
    expect(
      within(savedSection).queryByText('/p/landing/'),
    ).not.toBeInTheDocument();
    expect(within(savedSection).getAllByText('Custom')).toHaveLength(1);
    expect(
      within(savedSection).getByText(`/p/${SESSION_ID}/`),
    ).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(await screen.findByText('Route names saved.')).toBeInTheDocument();
    expect(putSpy).toHaveBeenCalledTimes(1);
    expect(putSpy.mock.calls[0]?.[1]).toEqual(['my-shop']);
    expect(
      screen.queryByText(
        'Only 1 custom route name is supported. Showing the first saved route name; save to keep only this name, or remove it to clear custom routes.',
      ),
    ).not.toBeInTheDocument();
    expect(screen.getByText('1 of 1 used')).toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Remove route name 1' }),
    );
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(2));
    expect(putSpy.mock.calls[1]?.[1]).toEqual([]);
    expect(screen.getByText('0 of 1 used')).toBeInTheDocument();
    for (const call of putSpy.mock.calls) {
      expect(call[1].length).toBeLessThanOrEqual(1);
    }
  });

  test('Should handle PUT 404 session_not_found and 409 session_deleting while preserving edits', async () => {
    const session = seedSession({}, []);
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
    await openSiteConfig(user, session);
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
  });

  test('Should handle network errors, preserve edits and allow retrying Save', async () => {
    const session = seedSession({}, []);
    worker.use(http.put(configUrl(SESSION_ID), () => HttpResponse.error()));
    const user = userEvent.setup();
    await openSiteConfig(user, session);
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
      const seeded = seedSession(
        { title: `Deletion ${item.status}`, status: item.status },
        ['my-shop'],
      );
      const user = userEvent.setup();
      const view = await openSession(user, seeded);
      await user.click(screen.getByRole('tab', { name: 'Site config' }));
      expect(
        await screen.findByRole('heading', { name: 'Default route' }),
      ).toBeInTheDocument();
      expect(
        within(screen.getByRole('region', { name: 'Session chat' })).getByText(
          item.label,
        ),
      ).toBeInTheDocument();
      const note = screen.getByRole('note');
      expect(note.textContent).toContain('This session is in deletion.');
      expect(note.textContent).toContain(`Current status: ${item.label}.`);
      expect(screen.getByLabelText('Route name 1')).toBeDisabled();
      expect(
        screen.queryByRole('button', { name: 'Add route name' }),
      ).not.toBeInTheDocument();
      expect(
        screen.getByText('Maximum of 1 custom route name reached.'),
      ).toBeInTheDocument();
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
      const shareSection = screen
        .getByRole('heading', { name: 'Share & QR' })
        .closest('section');
      expect(shareSection).not.toBeNull();
      if (!shareSection) throw new Error('Missing share section');
      expect(
        within(shareSection).getByText(
          'Share kit is unavailable while this session is in deletion.',
        ),
      ).toBeInTheDocument();
      view.unmount();
    }
  });

  test('Should show a read-only note and disabled Add when a deleting session has no custom routes', async () => {
    const session = seedSession(
      { title: 'Deletion empty app', status: 'deleting' },
      [],
    );
    const user = userEvent.setup();
    const view = await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Site config' }));
    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    expect(screen.getByText('0 of 1 used')).toBeInTheDocument();
    expect(screen.getByText(/No custom route names yet/)).toBeInTheDocument();
    expect(screen.getByRole('note').textContent).toContain(
      'This session is in deletion.',
    );
    expect(
      screen.getByRole('button', { name: 'Add route name' }),
    ).toBeDisabled();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
    view.unmount();
  });

  test('Should not submit or navigate when Enter is pressed in route inputs', async () => {
    const session = seedSession({}, ['my-shop']);
    let putCalls = 0;
    worker.use(
      http.put(configUrl(SESSION_ID), () => {
        putCalls += 1;
        return errorEnvelope(500, 'internal_error', 'Should not be called.');
      }),
    );
    const user = userEvent.setup();
    const view = await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Site config' }));
    await screen.findByRole('heading', { name: 'Default route' });
    const input = screen.getByLabelText('Route name 1');
    await user.click(input);
    await user.keyboard('{Enter}');
    expect(putCalls).toBe(0);
    expect(view.router.state.location.pathname).toBe('/');
    expect(screen.queryByText('Route names saved.')).not.toBeInTheDocument();
  });

  test('Should copy the default URL and report clipboard failures gracefully', async () => {
    const session = seedSession({}, []);
    const user = userEvent.setup();
    await openSiteConfig(user, session);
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
      expect(screen.getByText('Copied default URL.')).toHaveAttribute(
        'role',
        'status',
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
      route: `/?session=${SESSION_ID}&tab=site-config`,
    });
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(getView.router.state.location.pathname).toBe('/login');
    expect(getView.router.state.location.search).toBe(
      `?next=${encodeURIComponent(`/?session=${SESSION_ID}&tab=site-config`)}`,
    );
    expect(getView.router.state.historyAction).toBe('REPLACE');
    expect(
      screen.queryByText('Could not load route configuration'),
    ).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('not_authenticated');
    getView.unmount();

    worker.resetHandlers();
    const putSession = seedSession({ title: 'Save auth app' }, []);
    const user = userEvent.setup();
    const putView = await openSession(user, putSession);
    await user.click(screen.getByRole('tab', { name: 'Site config' }));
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
    expect(putView.router.state.location.search).toBe('?next=%2F');
    expect(putView.router.state.historyAction).toBe('REPLACE');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('not_authenticated');
  });

  test('Should switch sessions, update Site config content, keep the selected tab and ignore stale responses', async () => {
    const first = seedSession(
      {
        id: SESSION_ID,
        title: 'First config app',
        updated_at: '2026-12-19T08:10:00Z',
      },
      ['first-shop'],
    );
    const second = seedSession(
      {
        id: OTHER_SESSION_ID,
        title: 'Second config app',
        updated_at: '2026-12-19T08:09:00Z',
      },
      ['second-shop'],
    );
    const firstConfig = deferred<SessionRouteConfig>();
    worker.use(
      http.get(configUrl(first.id), async () => {
        const config = await firstConfig.promise;
        return HttpResponse.json(config);
      }),
    );
    const user = userEvent.setup();
    await openSession(user, first);
    await user.click(screen.getByRole('tab', { name: 'Site config' }));
    expect(
      await screen.findByText('Loading route configuration…'),
    ).toBeInTheDocument();

    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    const socketsBeforeSwitch = MockWebSocket.instances.length;
    await user.click(
      within(sidebar).getByRole('button', { name: /^Second config app/ }),
    );
    await waitFor(() =>
      expect(MockWebSocket.instances.length).toBe(socketsBeforeSwitch + 1),
    );
    const secondSocket = latestSocket();
    await connectSocket(secondSocket, second);
    expect(screen.getByRole('tab', { name: 'Site config' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(await screen.findByLabelText('Route name 1')).toHaveValue(
      'second-shop',
    );

    await act(async () => {
      firstConfig.resolve(
        makeSessionRouteConfig({
          session_id: SESSION_ID,
          route_names: ['first-shop'],
        }),
      );
    });
    expect(screen.getByLabelText('Route name 1')).toHaveValue('second-shop');
    expect(screen.queryByDisplayValue('first-shop')).not.toBeInTheDocument();
  });

  test('Should deep-link to a selected session Site config tab and fall back on invalid tabs/sessions', async () => {
    const session = seedSession({ title: 'Deep link app' }, ['deep-shop']);
    const view = renderRoutes(createRoutes, {
      route: `/?session=${SESSION_ID}&tab=site-config`,
    });
    await waitFor(() =>
      expect(MockWebSocket.instances.length).toBeGreaterThan(0),
    );
    await connectSocket(latestSocket(), session);
    expect(
      await screen.findByRole('heading', { name: 'Deep link app' }),
    ).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Site config' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(await screen.findByLabelText('Route name 1')).toHaveValue(
      'deep-shop',
    );
    view.unmount();

    worker.resetHandlers();
    resetMockStore();
    const fallback = renderRoutes(createRoutes, {
      route: '/?session=missing-session&tab=site-config',
    });
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('tablist', { name: 'Console views' }),
    ).not.toBeInTheDocument();
    fallback.unmount();
  });

  test('Should reset to Chat and the surviving session when the selected session is deleted while on Site config', async () => {
    const first = seedSession(
      {
        id: SESSION_ID,
        title: 'Deleted config app',
        updated_at: '2026-12-19T08:10:00Z',
      },
      ['my-shop'],
    );
    seedMockSession({
      session: makeSession({
        id: OTHER_SESSION_ID,
        title: 'Survivor config app',
        updated_at: '2026-12-19T08:09:00Z',
      }),
    });
    const user = userEvent.setup();
    const view = await openSession(user, first);
    const socket = latestSocket();
    await user.click(screen.getByRole('tab', { name: 'Site config' }));
    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();

    await act(async () => {
      socket.emitAndServerClose(makeSessionDeletedFrame(first.id));
    });

    expect(await screen.findByRole('tab', { name: 'Chat' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(
      screen.getByRole('heading', {
        level: 1,
        name: 'Survivor config app',
      }),
    ).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Site config' })).toHaveAttribute(
      'aria-selected',
      'false',
    );
    expect(
      screen.queryByRole('region', { name: 'Site configuration' }),
    ).not.toBeInTheDocument();
    expect(socket.closedByClient).toBe(true);
    view.unmount();
  });

  test('Should not disturb Data records, collection state or fire data requests while saving Site config', async () => {
    const session = seedSession({ title: 'Data isolation app' }, []);
    seedMockSession({
      session,
      routeNames: [],
      data: {
        collections: [
          makeSiteDataCollection({
            name: 'contact',
            record_count: 1,
            size_bytes: 100,
          }),
          makeSiteDataCollection({
            name: 'submissions',
            record_count: 1,
            size_bytes: 100,
          }),
        ],
        records: [
          makeSiteDataRecord({
            id: 'iso-contact',
            collection: 'contact',
            data: { name: 'Iso Contact' },
          }),
          makeSiteDataRecord({
            id: 'iso-sub',
            collection: 'submissions',
            data: { name: 'Iso Sub' },
          }),
        ],
      },
    });
    let dataRequests = 0;
    worker.use(
      http.get(dataUrl(SESSION_ID), ({ request }) => {
        dataRequests += 1;
        const collection = new URL(request.url).searchParams.get('collection');
        const records =
          collection === null
            ? [
                makeSiteDataRecord({
                  id: 'iso-contact',
                  collection: 'contact',
                  data: { name: 'Iso Contact' },
                }),
                makeSiteDataRecord({
                  id: 'iso-sub',
                  collection: 'submissions',
                  data: { name: 'Iso Sub' },
                }),
              ]
            : [
                makeSiteDataRecord({
                  id: 'iso-contact',
                  collection: 'contact',
                  data: { name: 'Iso Contact' },
                }),
              ];
        return HttpResponse.json({
          collections: [
            makeSiteDataCollection({ name: 'contact', record_count: 1 }),
            makeSiteDataCollection({ name: 'submissions', record_count: 1 }),
          ],
          records,
          total_records: records.length,
          truncated: false,
        });
      }),
    );
    const user = userEvent.setup();
    const view = await openSession(user, session);
    await user.click(screen.getByRole('tab', { name: 'Data' }));
    expect(await screen.findByText('Iso Sub')).toBeInTheDocument();
    expect(dataRequests).toBe(1);
    await user.selectOptions(screen.getByLabelText('Collection'), 'contact');
    expect(
      await screen.findByText('1 matching record in contact'),
    ).toBeInTheDocument();
    expect(dataRequests).toBe(2);

    await user.click(screen.getByRole('tab', { name: 'Site config' }));
    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), 'data-shop');
    await user.click(screen.getByRole('button', { name: 'Save route names' }));
    expect(await screen.findByText('Route names saved.')).toBeInTheDocument();
    expect(dataRequests).toBe(2);
    expect(
      screen.queryByRole('region', { name: 'Website data' }),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole('tab', { name: 'Data' }));
    expect(
      await screen.findByText('1 matching record in contact'),
    ).toBeInTheDocument();
    expect(await screen.findByText('Iso Contact')).toBeInTheDocument();
    expect(screen.getByLabelText('Collection')).toHaveValue('contact');
    expect(dataRequests).toBe(3);
    view.unmount();
  });

  test('Should be usable without horizontal overflow at 390px', async () => {
    await page.viewport(390, 844);
    const session = seedSession(
      {
        title:
          'A long session title for mobile route configuration without horizontal overflow',
      },
      ['my-shop'],
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', { name: 'Open sessions' }),
    );
    const drawer = await screen.findByRole('dialog', { name: 'Sessions' });
    await user.click(
      await within(drawer).findByRole('button', {
        name: new RegExp(`^${session.title}`),
      }),
    );
    await waitFor(() =>
      expect(MockWebSocket.instances.length).toBeGreaterThan(0),
    );
    await connectSocket(latestSocket(), session);
    await user.click(screen.getByRole('tab', { name: 'Site config' }));
    expect(
      await screen.findByRole('heading', { name: 'Default route' }),
    ).toBeInTheDocument();
    expect(screen.getByText('1 of 1 used')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Add route name' }),
    ).not.toBeInTheDocument();
    expect(screen.getByLabelText('Route name 1')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Copy URL' })).toBeVisible();
    expect(
      screen.getByRole('button', { name: 'Save route names' }),
    ).toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );

    await user.click(
      screen.getByRole('button', { name: 'Remove route name 1' }),
    );
    expect(screen.getByText('0 of 1 used')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Add route name' }),
    ).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Add route name' }));
    await user.type(screen.getByLabelText('Route name 1'), 'a'.repeat(64));
    expect(screen.getByText('1 of 1 used')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Add route name' }),
    ).not.toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });
});
