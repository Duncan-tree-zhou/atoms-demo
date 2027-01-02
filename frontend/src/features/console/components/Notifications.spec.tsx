import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { seedMockSession } from '@/mocks/handlers';
import {
  makeNotificationAvailability,
  makeNotificationEmail,
  makeNotificationWebhook,
  makeSession,
  makeSessionNotifications,
  makeSiteDataCollection,
  makeSiteDataRecord,
  makeSiteDataResponse,
  makeSiteDataStatsResponse,
  notificationsUrl,
  OTHER_SESSION_ID,
  SESSION_ID,
  worker,
} from '@/test/console-test-utils';
import { type ConsoleApi, consoleApi } from '../api';
import { ConsoleApiError } from '../errors';
import {
  EMAIL_UNAVAILABLE_HINT,
  NOTIFICATION_DELETING_MESSAGE,
  NOTIFICATION_SAVE_GENERIC_MESSAGE,
  NOTIFICATION_SAVE_NETWORK_MESSAGE,
  NOTIFICATION_SAVED_MESSAGE,
  NOTIFICATION_SESSION_UNAVAILABLE_MESSAGE,
} from '../notifications';
import type { SessionNotifications } from '../types';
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

const sampleData = makeSiteDataResponse({
  collections: [
    makeSiteDataCollection({
      name: 'submissions',
      record_count: 1,
      size_bytes: 64,
    }),
  ],
  records: [
    makeSiteDataRecord({
      id: 'record-1',
      submitted_at: '2026-12-19T08:00:00Z',
      data: { name: 'Ada' },
    }),
  ],
  total_records: 1,
  truncated: false,
});

const sampleStats = makeSiteDataStatsResponse({
  session_id: SESSION_ID,
  total_records: 1,
  total_last_24h: 0,
  total_last_7d: 1,
  last_submitted_at: '2026-12-19T08:00:00Z',
  collections: [],
});

const allAvailable = makeNotificationAvailability({
  webhook: true,
  email: true,
});

function savedNotifications(
  overrides: Partial<SessionNotifications> = {},
): SessionNotifications {
  return makeSessionNotifications({
    session_id: SESSION_ID,
    available: allAvailable,
    ...overrides,
  });
}

function mockApi(overrides: Partial<ConsoleApi> = {}): ConsoleApi {
  return {
    ...consoleApi,
    getSessionData: vi.fn(async () => sampleData),
    getSessionDataStats: vi.fn(async () => sampleStats),
    getSessionNotifications: vi.fn(async (id: string) =>
      savedNotifications({ session_id: id }),
    ),
    updateSessionNotifications: vi.fn(async (id, body) =>
      makeSessionNotifications({
        session_id: id,
        webhooks: body.webhooks,
        email: body.email,
        available: allAvailable,
      }),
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

async function openPanel(user: ReturnType<typeof userEvent.setup>) {
  const trigger = screen.getByRole('button', { name: 'Notifications' });
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  expect(trigger).toHaveAttribute('aria-haspopup', 'dialog');
  await user.click(trigger);
  expect(trigger).toHaveAttribute('aria-expanded', 'true');
  const dialog = screen.getByRole('dialog', { name: 'Notifications' });
  expect(dialog).toHaveAttribute('aria-modal', 'true');
  return dialog;
}

async function closePanel(user: ReturnType<typeof userEvent.setup>) {
  await user.click(
    screen.getByRole('button', { name: 'Close notifications dialog' }),
  );
  await waitFor(() =>
    expect(
      screen.queryByRole('dialog', { name: 'Notifications' }),
    ).not.toBeInTheDocument(),
  );
}

async function waitForForm(panel: HTMLElement) {
  await waitFor(() =>
    expect(
      panel.querySelector('[data-notifications-form="true"]'),
    ).not.toBeNull(),
  );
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

beforeEach(async () => {
  vi.stubGlobal(
    'matchMedia',
    vi.fn(() => ({
      matches: true,
      media: '(min-width: 768px)',
      onchange: null,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      addListener: () => undefined,
      removeListener: () => undefined,
      dispatchEvent: () => true,
    })),
  );
  await page.viewport(1280, 800);
});

afterEach(() => {
  vi.useRealTimers();
  if (originalVisibility) {
    Object.defineProperty(document, 'visibilityState', originalVisibility);
  } else {
    Reflect.deleteProperty(document, 'visibilityState');
  }
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('Notification settings modal', () => {
  test('Should load initial status on mount, show saved values in modal, preserve edits across close/reopen and data refresh', async () => {
    const user = userEvent.setup();
    const request = deferred<SessionNotifications>();
    const getSessionNotifications = vi.fn<
      ConsoleApi['getSessionNotifications']
    >(() => request.promise);
    const getSessionData = vi.fn<ConsoleApi['getSessionData']>(
      async () => sampleData,
    );
    const getSessionDataStats = vi.fn<ConsoleApi['getSessionDataStats']>(
      async () => sampleStats,
    );
    renderPanel({
      api: mockApi({
        getSessionData,
        getSessionDataStats,
        getSessionNotifications,
      }),
    });
    await screen.findByText('Ada');
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);
    expect(getSessionNotifications.mock.calls[0]?.[0]).toBe(SESSION_ID);
    expect(getSessionNotifications.mock.calls[0]?.[1]).toBeInstanceOf(
      AbortSignal,
    );

    const trigger = screen.getByRole('button', { name: 'Notifications' });
    expect(trigger).toHaveAttribute('aria-haspopup', 'dialog');
    expect(trigger).not.toHaveAttribute('aria-controls');
    expect(trigger.className).toContain('focus-visible:ring');
    const panel = await openPanel(user);
    expect(trigger.getAttribute('aria-controls')).toBe(panel.id);
    expect(panel).toBeVisible();
    expect(panel.querySelector('h2')?.textContent).toBe('Notifications');
    expect(
      within(panel).getByText('Loading notification settings…'),
    ).toBeInTheDocument();
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);

    await act(async () => {
      request.resolve(
        savedNotifications({
          webhooks: [
            makeNotificationWebhook({
              url: 'https://hooks.example.com/aether',
              enabled: true,
            }),
          ],
          email: makeNotificationEmail({
            enabled: false,
            recipients: ['owner@example.com'],
          }),
        }),
      );
    });
    await waitForForm(panel);
    expect(
      trigger.querySelector('[data-notifications-active-indicator="true"]'),
    ).not.toBeNull();

    const webhookInput = within(panel).getByLabelText('Webhook URL 1');
    expect(webhookInput).toHaveValue('https://hooks.example.com/aether');
    expect(
      within(panel).getByRole('checkbox', { name: 'Enable webhook 1' }),
    ).toBeChecked();
    const recipientInput = within(panel).getByLabelText('Recipient 1');
    expect(recipientInput).toHaveValue('owner@example.com');
    expect(
      within(panel).getByRole('checkbox', {
        name: 'Enable email notifications',
      }),
    ).not.toBeChecked();
    expect(panel.textContent).not.toMatch(/telegram/i);
    expect(
      within(panel).queryByRole('checkbox', { name: /telegram/i }),
    ).not.toBeInTheDocument();
    expect(
      within(panel).queryByRole('heading', { name: /telegram/i }),
    ).not.toBeInTheDocument();
    expect(
      panel.querySelector('[data-notifications-unavailable="telegram"]'),
    ).toBeNull();
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeDisabled();
    expect(
      within(panel).getByRole('button', { name: 'Cancel' }),
    ).toBeDisabled();

    // Edits enable Save/Cancel, and restoring the saved value clears dirty.
    await user.type(recipientInput, 'x');
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeEnabled();
    expect(within(panel).getByRole('button', { name: 'Cancel' })).toBeEnabled();
    await user.clear(recipientInput);
    await user.type(recipientInput, 'owner@example.com');
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeDisabled();

    await user.clear(webhookInput);
    await user.type(webhookInput, 'https://hooks.example.com/edited');
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeEnabled();
    expect(within(panel).getByRole('button', { name: 'Cancel' })).toBeEnabled();

    await closePanel(user);
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).toHaveFocus();
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(getSessionData).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(getSessionDataStats).toHaveBeenCalledTimes(2));
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);

    const reopened = await openPanel(user);
    expect(within(reopened).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/edited',
    );
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);
  });

  test('Should show loading errors with Retry, map 404 unavailable and ignore unauthorized errors', async () => {
    const user = userEvent.setup();
    const getSessionNotifications = vi
      .fn<ConsoleApi['getSessionNotifications']>()
      .mockRejectedValueOnce(
        new ConsoleApiError('internal_error', 'Load failed on server.', 500),
      )
      .mockResolvedValueOnce(savedNotifications());
    const first = renderPanel({ api: mockApi({ getSessionNotifications }) });
    const panel = await openPanel(user);
    expect(
      await within(panel).findByText('Could not load notification settings'),
    ).toBeInTheDocument();
    expect(
      within(panel).getByText('Load failed on server.'),
    ).toBeInTheDocument();
    await user.click(
      within(panel).getByRole('button', {
        name: 'Retry loading notification settings',
      }),
    );
    await waitForForm(panel);
    expect(getSessionNotifications).toHaveBeenCalledTimes(2);
    first.unmount();

    const notFoundApi = mockApi({
      getSessionNotifications: vi
        .fn<ConsoleApi['getSessionNotifications']>()
        .mockRejectedValue(
          new ConsoleApiError('session_not_found', 'Session not found.', 404),
        ),
    });
    const notFoundRender = renderPanel({ api: notFoundApi });
    const notFoundPanel = await openPanel(user);
    expect(
      await within(notFoundPanel).findByText('Notifications unavailable'),
    ).toBeInTheDocument();
    expect(
      within(notFoundPanel).getByText('This session is no longer available.'),
    ).toBeInTheDocument();
    expect(
      notFoundPanel.querySelector('[data-notifications-form="true"]'),
    ).toBeNull();
    notFoundRender.unmount();

    const unauthorizedApi = mockApi({
      getSessionNotifications: vi
        .fn<ConsoleApi['getSessionNotifications']>()
        .mockRejectedValue(
          new ConsoleApiError(
            'not_authenticated',
            'Authentication required.',
            401,
          ),
        ),
    });
    const unauthorizedRender = renderPanel({ api: unauthorizedApi });
    const unauthorizedPanel = await openPanel(user);
    await waitFor(() =>
      expect(unauthorizedApi.getSessionNotifications).toHaveBeenCalledTimes(1),
    );
    expect(
      within(unauthorizedPanel).queryByRole('alert'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    unauthorizedRender.unmount();
  });

  test('Should abort and reset notification state on session switch/unmount and ignore stale responses', async () => {
    const user = userEvent.setup();
    const pending: {
      id: string;
      signal?: AbortSignal;
      request: ReturnType<typeof deferred<SessionNotifications>>;
    }[] = [];
    const getSessionNotifications = vi.fn<
      ConsoleApi['getSessionNotifications']
    >((id, signal) => {
      const request = deferred<SessionNotifications>();
      pending.push({ id, signal, request });
      return request.promise;
    });
    const getSessionData = vi.fn<ConsoleApi['getSessionData']>(
      async () => sampleData,
    );
    const getSessionDataStats = vi.fn<ConsoleApi['getSessionDataStats']>(
      async () => sampleStats,
    );
    const api = mockApi({
      getSessionData,
      getSessionDataStats,
      getSessionNotifications,
    });
    const { rerender, unmount } = renderPanel({ api });
    await openPanel(user);
    expect(pending).toHaveLength(1);
    expect(pending[0]?.id).toBe(SESSION_ID);
    expect(pending[0]?.signal?.aborted).toBe(false);

    rerender(
      <div style={{ display: 'flex', height: '800px', width: '1000px' }}>
        <DataPanel api={api} sessionId={OTHER_SESSION_ID} />
      </div>,
    );
    expect(pending[0]?.signal?.aborted).toBe(true);
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Notifications' }),
      ).not.toBeInTheDocument(),
    );
    await waitFor(() => expect(pending).toHaveLength(2));
    expect(pending[1]?.id).toBe(OTHER_SESSION_ID);
    expect(pending[1]?.signal?.aborted).toBe(false);

    await act(async () => {
      pending[0]?.request.resolve(
        savedNotifications({
          session_id: SESSION_ID,
          webhooks: [
            makeNotificationWebhook({
              url: 'https://stale.example.com/hook',
              enabled: true,
            }),
          ],
        }),
      );
    });
    const triggerAfterSwitch = screen.getByRole('button', {
      name: 'Notifications',
    });
    expect(
      triggerAfterSwitch.querySelector(
        '[data-notifications-active-indicator="true"]',
      ),
    ).toBeNull();

    await act(async () => {
      pending[1]?.request.resolve(
        savedNotifications({
          session_id: OTHER_SESSION_ID,
          webhooks: [
            makeNotificationWebhook({
              url: 'https://fresh.example.com/hook',
              enabled: true,
            }),
          ],
        }),
      );
    });
    await waitFor(() =>
      expect(
        triggerAfterSwitch.querySelector(
          '[data-notifications-active-indicator="true"]',
        ),
      ).not.toBeNull(),
    );

    const otherDialog = await openPanel(user);
    await waitFor(() =>
      expect(
        within(otherDialog).getByDisplayValue('https://fresh.example.com/hook'),
      ).toBeInTheDocument(),
    );
    expect(
      within(otherDialog).queryByDisplayValue('https://stale.example.com/hook'),
    ).not.toBeInTheDocument();

    rerender(
      <div style={{ display: 'flex', height: '800px', width: '1000px' }}>
        <DataPanel api={api} sessionId={SESSION_ID} />
      </div>,
    );
    await waitFor(() => expect(pending).toHaveLength(3));
    expect(pending[2]?.signal?.aborted).toBe(false);
    unmount();
    expect(pending[2]?.signal?.aborted).toBe(true);
  });

  test('Should never refetch or reset notification edits on 5s data auto-refresh ticks or manual Refresh', async () => {
    vi.useFakeTimers({
      toFake: ['Date', 'setInterval', 'clearInterval'],
    });
    vi.setSystemTime(new Date('2026-12-19T08:15:00Z'));
    const user = userEvent.setup({
      advanceTimers: vi.advanceTimersByTime,
    });
    let dataCalls = 0;
    let statsCalls = 0;
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockImplementation(async () => {
        dataCalls += 1;
        return makeSiteDataResponse({
          collections: sampleData.collections,
          records: [
            makeSiteDataRecord({
              id: `poll-${dataCalls}`,
              data: { name: `Poll ${dataCalls}` },
            }),
          ],
          total_records: 1,
          truncated: false,
        });
      });
    const getSessionDataStats = vi
      .fn<ConsoleApi['getSessionDataStats']>()
      .mockImplementation(async () => {
        statsCalls += 1;
        return { ...sampleStats, total_records: statsCalls };
      });
    const getSessionNotifications = vi
      .fn<ConsoleApi['getSessionNotifications']>()
      .mockResolvedValue(
        savedNotifications({
          webhooks: [
            makeNotificationWebhook({
              url: 'https://hooks.example.com/aether',
              enabled: true,
            }),
          ],
          email: makeNotificationEmail({
            enabled: true,
            recipients: ['owner@example.com'],
          }),
        }),
      );
    renderPanel({
      api: mockApi({
        getSessionData,
        getSessionDataStats,
        getSessionNotifications,
      }),
    });
    expect(await screen.findByText('Poll 1')).toBeInTheDocument();
    const panel = await openPanel(user);
    await waitForForm(panel);
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);

    const webhookInput = within(panel).getByLabelText('Webhook URL 1');
    await user.clear(webhookInput);
    await user.type(webhookInput, 'https://hooks.example.com/unsaved');
    const recipientInput = within(panel).getByLabelText('Recipient 1');
    await user.clear(recipientInput);
    await user.type(recipientInput, 'new@example.com');

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Poll 2')).toBeInTheDocument();
    expect(dataCalls).toBe(2);
    expect(statsCalls).toBe(2);
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);
    expect(webhookInput).toHaveValue('https://hooks.example.com/unsaved');
    expect(recipientInput).toHaveValue('new@example.com');
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeEnabled();

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Poll 3')).toBeInTheDocument();
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);
    expect(webhookInput).toHaveValue('https://hooks.example.com/unsaved');

    await closePanel(user);
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(dataCalls).toBe(4));
    expect(statsCalls).toBe(4);
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);
    const reopened = await openPanel(user);
    expect(within(reopened).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/unsaved',
    );
    expect(within(reopened).getByLabelText('Recipient 1')).toHaveValue(
      'new@example.com',
    );
    await act(async () => {
      setDocumentVisibility('hidden');
    });
    await act(async () => {
      vi.advanceTimersByTime(15_000);
    });
    expect(dataCalls).toBe(4);
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);
    expect(within(reopened).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/unsaved',
    );
  });

  test('Should show unavailable hints, disable unavailable toggles and still display saved disabled-channel values', async () => {
    const user = userEvent.setup();
    const updateSessionNotifications = vi.fn<
      ConsoleApi['updateSessionNotifications']
    >(async (id, body) =>
      makeSessionNotifications({
        session_id: id,
        webhooks: body.webhooks,
        email: body.email,
        available: makeNotificationAvailability({
          webhook: true,
          email: false,
        }),
      }),
    );
    renderPanel({
      api: mockApi({
        getSessionNotifications: vi.fn(async () =>
          savedNotifications({
            available: makeNotificationAvailability({
              webhook: true,
              email: false,
            }),
            webhooks: [
              makeNotificationWebhook({
                url: 'https://hooks.example.com/a',
                enabled: false,
              }),
            ],
            email: makeNotificationEmail({
              enabled: true,
              recipients: ['kept@example.com'],
            }),
          }),
        ),
        updateSessionNotifications,
      }),
    });
    const panel = await openPanel(user);
    await waitForForm(panel);

    const emailToggle = within(panel).getByRole('checkbox', {
      name: 'Enable email notifications',
    });
    expect(emailToggle).toBeDisabled();
    expect(emailToggle).not.toBeChecked();
    expect(within(panel).getByText(EMAIL_UNAVAILABLE_HINT)).toBeInTheDocument();
    expect(within(panel).getByLabelText('Recipient 1')).toHaveValue(
      'kept@example.com',
    );
    expect(
      panel.querySelector('[data-notifications-saved-unavailable="email"]'),
    ).not.toBeNull();
    expect(
      panel.querySelector('[data-notifications-saved-unavailable="telegram"]'),
    ).toBeNull();
    expect(panel.textContent).not.toMatch(/telegram/i);
    expect(emailToggle).toHaveAccessibleDescription(
      new RegExp(EMAIL_UNAVAILABLE_HINT),
    );

    const webhookInput = within(panel).getByLabelText('Webhook URL 1');
    await user.clear(webhookInput);
    await user.type(webhookInput, 'https://hooks.example.com/b');
    await user.click(within(panel).getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(updateSessionNotifications).toHaveBeenCalledTimes(1),
    );
    const body = updateSessionNotifications.mock.calls[0]?.[1];
    expect(body).toEqual({
      webhooks: [{ url: 'https://hooks.example.com/b', enabled: false }],
      email: { enabled: false, recipients: ['kept@example.com'] },
    });
    expect(Object.keys(body ?? {}).sort()).toEqual(['email', 'webhooks']);
    expect(body).not.toHaveProperty('available');
    expect(body).not.toHaveProperty('session_id');
    expect(body).not.toHaveProperty('telegram');
  });

  test('Should validate and manage webhooks: add/remove, max cap, blank/insecure/credentials/duplicates and exact Save body', async () => {
    const user = userEvent.setup();
    const updateSessionNotifications = vi.fn<
      ConsoleApi['updateSessionNotifications']
    >(async (id, body) =>
      makeSessionNotifications({
        session_id: id,
        webhooks: body.webhooks,
        email: body.email,
        available: allAvailable,
      }),
    );
    renderPanel({ api: mockApi({ updateSessionNotifications }) });
    const panel = await openPanel(user);
    await waitForForm(panel);

    await user.click(
      within(panel).getByRole('button', { name: 'Add webhook' }),
    );
    const firstInput = within(panel).getByLabelText('Webhook URL 1');
    expect(firstInput).toHaveAttribute('aria-invalid', 'true');
    const describedBy = firstInput.getAttribute('aria-describedby');
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy ?? '')?.textContent).toContain(
      'Enter a webhook URL or remove this row.',
    );
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeDisabled();

    await user.type(firstInput, 'http://hooks.example.com/a');
    expect(
      within(panel).getByText(/absolute https:\/\/ URL/i),
    ).toBeInTheDocument();
    await user.clear(firstInput);
    await user.type(firstInput, 'https://user:pass@hooks.example.com/a');
    expect(
      within(panel).getByText(/must not include a username or password/i),
    ).toBeInTheDocument();
    await user.clear(firstInput);
    await user.type(firstInput, `https://hooks.example.com/${'a'.repeat(520)}`);
    expect(
      within(panel).getByText(/at most 512 characters/i),
    ).toBeInTheDocument();

    await user.clear(firstInput);
    await user.type(firstInput, '  https://hooks.example.com/shared  ');
    await user.click(
      within(panel).getByRole('button', { name: 'Add webhook' }),
    );
    const secondInput = within(panel).getByLabelText('Webhook URL 2');
    await user.type(secondInput, 'https://hooks.example.com/shared');
    expect(within(panel).getAllByText(/Duplicate webhook URL/i).length).toBe(2);
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeDisabled();

    await user.click(
      within(panel).getByRole('button', { name: 'Remove webhook 2' }),
    );
    expect(
      within(panel).queryByText(/Duplicate webhook URL/i),
    ).not.toBeInTheDocument();
    expect(
      within(panel).getByRole('checkbox', { name: 'Enable webhook 1' }),
    ).toBeChecked();
    await user.click(
      within(panel).getByRole('checkbox', { name: 'Enable webhook 1' }),
    );
    expect(
      within(panel).getByRole('checkbox', { name: 'Enable webhook 1' }),
    ).not.toBeChecked();

    await user.click(
      within(panel).getByRole('button', { name: 'Add webhook' }),
    );
    await user.type(
      within(panel).getByLabelText('Webhook URL 2'),
      'https://hooks.example.com/second',
    );
    await user.click(
      within(panel).getByRole('button', { name: 'Add webhook' }),
    );
    await user.type(
      within(panel).getByLabelText('Webhook URL 3'),
      'https://hooks.example.com/third',
    );
    const addButton = within(panel).getByRole('button', {
      name: 'Add webhook',
    });
    expect(addButton).toBeDisabled();
    expect(
      within(panel).getByText('Maximum of 3 webhooks reached.'),
    ).toBeInTheDocument();
    expect(within(panel).getByText('3 of 3')).toBeInTheDocument();

    await user.click(within(panel).getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(updateSessionNotifications).toHaveBeenCalledTimes(1),
    );
    expect(updateSessionNotifications.mock.calls[0]?.[1]).toEqual({
      webhooks: [
        { url: 'https://hooks.example.com/shared', enabled: false },
        { url: 'https://hooks.example.com/second', enabled: true },
        { url: 'https://hooks.example.com/third', enabled: true },
      ],
      email: { enabled: false, recipients: [] },
    });
    expect(
      Object.keys(updateSessionNotifications.mock.calls[0]?.[1] ?? {}).sort(),
    ).toEqual(['email', 'webhooks']);
  });

  test('Should validate and manage email recipients: required enabled targets, format/max/duplicates, max cap and Save body', async () => {
    const user = userEvent.setup();
    const updateSessionNotifications = vi.fn<
      ConsoleApi['updateSessionNotifications']
    >(async (id, body) =>
      makeSessionNotifications({
        session_id: id,
        webhooks: body.webhooks,
        email: body.email,
        available: allAvailable,
      }),
    );
    renderPanel({ api: mockApi({ updateSessionNotifications }) });
    const panel = await openPanel(user);
    await waitForForm(panel);
    const emailToggle = within(panel).getByRole('checkbox', {
      name: 'Enable email notifications',
    });
    await user.click(emailToggle);
    expect(
      within(panel).getByText(
        'Add at least one recipient when email notifications are enabled.',
      ),
    ).toBeInTheDocument();
    expect(emailToggle).toHaveAttribute('aria-invalid', 'true');
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeDisabled();

    await user.click(
      within(panel).getByRole('button', { name: 'Add recipient' }),
    );
    const recipientInput = within(panel).getByLabelText('Recipient 1');
    expect(recipientInput).toHaveAttribute('aria-invalid', 'true');
    expect(
      within(panel).getByText('Enter a recipient email or remove this row.'),
    ).toBeInTheDocument();

    await user.click(emailToggle);
    expect(recipientInput).toHaveAttribute('aria-invalid', 'true');

    await user.type(recipientInput, 'not-an-email');
    expect(
      within(panel).getByText(/Enter a valid email address/i),
    ).toBeInTheDocument();
    await user.clear(recipientInput);
    await user.type(recipientInput, `${'a'.repeat(250)}@example.com`);
    expect(
      within(panel).getByText(/at most 254 characters/i),
    ).toBeInTheDocument();

    await user.clear(recipientInput);
    await user.type(recipientInput, '  Owner@Example.com ');
    await user.click(
      within(panel).getByRole('button', { name: 'Add recipient' }),
    );
    const secondInput = within(panel).getByLabelText('Recipient 2');
    await user.type(secondInput, 'owner@example.com');
    expect(within(panel).getAllByText(/Duplicate recipient/i).length).toBe(2);
    await user.click(
      within(panel).getByRole('button', { name: 'Remove recipient 2' }),
    );
    expect(
      within(panel).queryByText(/Duplicate recipient/i),
    ).not.toBeInTheDocument();

    await user.click(
      within(panel).getByRole('button', { name: 'Add recipient' }),
    );
    await user.type(
      within(panel).getByLabelText('Recipient 2'),
      ' second@example.com ',
    );
    await user.click(
      within(panel).getByRole('button', { name: 'Add recipient' }),
    );
    await user.type(
      within(panel).getByLabelText('Recipient 3'),
      'third@example.com',
    );
    const addButton = within(panel).getByRole('button', {
      name: 'Add recipient',
    });
    expect(addButton).toBeDisabled();
    expect(
      within(panel).getByText('Maximum of 3 recipients reached.'),
    ).toBeInTheDocument();
    expect(within(panel).getByText('3 of 3')).toBeInTheDocument();

    await user.click(emailToggle);
    expect(emailToggle).toBeChecked();
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeEnabled();
    await user.click(within(panel).getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(updateSessionNotifications).toHaveBeenCalledTimes(1),
    );
    expect(updateSessionNotifications.mock.calls[0]?.[1].email).toEqual({
      enabled: true,
      recipients: [
        'Owner@Example.com',
        'second@example.com',
        'third@example.com',
      ],
    });
    expect(
      Object.keys(updateSessionNotifications.mock.calls[0]?.[1] ?? {}).sort(),
    ).toEqual(['email', 'webhooks']);
  });

  test('Should Save the full PUT body, update from the response, announce politely, refetch and support Cancel/Revert', async () => {
    const user = userEvent.setup();
    const updateRequest = deferred<SessionNotifications>();
    const getSessionNotifications = vi
      .fn<ConsoleApi['getSessionNotifications']>()
      .mockResolvedValueOnce(
        savedNotifications({
          webhooks: [
            makeNotificationWebhook({
              url: 'https://hooks.example.com/old',
              enabled: true,
            }),
          ],
          email: makeNotificationEmail({
            enabled: false,
            recipients: ['old@example.com'],
          }),
        }),
      )
      .mockResolvedValue(
        savedNotifications({
          webhooks: [
            makeNotificationWebhook({
              url: 'https://hooks.example.com/saved',
              enabled: false,
            }),
          ],
          email: makeNotificationEmail({
            enabled: true,
            recipients: ['new@example.com'],
          }),
        }),
      );
    const updateSessionNotifications = vi.fn<
      ConsoleApi['updateSessionNotifications']
    >(() => updateRequest.promise);
    renderPanel({
      api: mockApi({ getSessionNotifications, updateSessionNotifications }),
    });
    const panel = await openPanel(user);
    await waitForForm(panel);

    const webhookInput = within(panel).getByLabelText('Webhook URL 1');
    await user.clear(webhookInput);
    await user.type(webhookInput, '  https://hooks.example.com/saved  ');
    const emailToggle = within(panel).getByRole('checkbox', {
      name: 'Enable email notifications',
    });
    await user.click(emailToggle);
    const recipientInput = within(panel).getByLabelText('Recipient 1');
    await user.clear(recipientInput);
    await user.type(recipientInput, ' new@example.com ');
    await user.click(
      within(panel).getByRole('checkbox', { name: 'Enable webhook 1' }),
    );

    const saveButton = within(panel).getByRole('button', { name: 'Save' });
    expect(saveButton).toBeEnabled();
    await user.click(saveButton);
    expect(
      within(panel).getByRole('button', { name: 'Saving…' }),
    ).toBeDisabled();
    expect(updateSessionNotifications).toHaveBeenCalledTimes(1);
    const [savedId, savedBody, signal] =
      updateSessionNotifications.mock.calls[0] ?? [];
    expect(savedId).toBe(SESSION_ID);
    expect(signal).toBeInstanceOf(AbortSignal);
    expect(savedBody).toEqual({
      webhooks: [{ url: 'https://hooks.example.com/saved', enabled: false }],
      email: { enabled: true, recipients: ['new@example.com'] },
    });
    expect(Object.keys(savedBody ?? {}).sort()).toEqual(['email', 'webhooks']);
    expect(savedBody).not.toHaveProperty('telegram');

    await act(async () => {
      updateRequest.resolve(
        savedNotifications({
          webhooks: [
            makeNotificationWebhook({
              url: 'https://hooks.example.com/saved',
              enabled: false,
            }),
          ],
          email: makeNotificationEmail({
            enabled: true,
            recipients: ['new@example.com'],
          }),
        }),
      );
    });

    const status = await within(panel).findByRole('status');
    expect(status).toHaveTextContent(NOTIFICATION_SAVED_MESSAGE);
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/saved',
    );
    expect(
      within(panel).getByRole('checkbox', { name: 'Enable webhook 1' }),
    ).not.toBeChecked();
    expect(within(panel).getByLabelText('Recipient 1')).toHaveValue(
      'new@example.com',
    );
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeDisabled();
    expect(
      within(panel).getByRole('button', { name: 'Cancel' }),
    ).toBeDisabled();
    await waitFor(() =>
      expect(getSessionNotifications).toHaveBeenCalledTimes(2),
    );

    const savedWebhook = within(panel).getByLabelText('Webhook URL 1');
    await user.clear(savedWebhook);
    await user.type(savedWebhook, 'https://hooks.example.com/temporary');
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeEnabled();
    expect(within(panel).queryByRole('status')).not.toBeInTheDocument();
    await user.click(within(panel).getByRole('button', { name: 'Cancel' }));
    expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/saved',
    );
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeDisabled();
    expect(
      within(panel).getByRole('button', { name: 'Cancel' }),
    ).toBeDisabled();
  });

  test('Should map server save errors, preserve unsaved edits and recover or disable editing correctly', async () => {
    const user = userEvent.setup();
    const cases: {
      error: ConsoleApiError;
      expected: string;
      deletion?: boolean;
    }[] = [
      {
        error: new ConsoleApiError(
          'notification_channel_unavailable',
          'Email notifications are not configured on this deployment.',
          409,
          'Email notifications are not configured on this deployment.',
        ),
        expected: 'Email notifications are not configured on this deployment.',
      },
      {
        error: new ConsoleApiError(
          'invalid_request',
          'Invalid request',
          400,
          'Recipient 1 is invalid.',
        ),
        expected: 'Recipient 1 is invalid.',
      },
      {
        error: new ConsoleApiError(
          'session_deleting',
          'Session is in deletion.',
          409,
          'Session is in deletion.',
        ),
        expected: NOTIFICATION_DELETING_MESSAGE,
        deletion: true,
      },
      {
        error: new ConsoleApiError(
          'session_not_found',
          'Session not found.',
          404,
          'Session not found.',
        ),
        expected: NOTIFICATION_SESSION_UNAVAILABLE_MESSAGE,
      },
      {
        error: new ConsoleApiError('network_error', 'Network', 0),
        expected: NOTIFICATION_SAVE_NETWORK_MESSAGE,
      },
      {
        error: new ConsoleApiError('internal_error', 'Server', 500, 'detail'),
        expected: NOTIFICATION_SAVE_GENERIC_MESSAGE,
      },
    ];
    for (const testCase of cases) {
      const updateSessionNotifications = vi
        .fn<ConsoleApi['updateSessionNotifications']>()
        .mockRejectedValue(testCase.error);
      const { unmount } = renderPanel({
        api: mockApi({
          getSessionNotifications: vi.fn(async () =>
            savedNotifications({
              webhooks: [
                makeNotificationWebhook({
                  url: 'https://hooks.example.com/original',
                  enabled: true,
                }),
              ],
            }),
          ),
          updateSessionNotifications,
        }),
      });
      const panel = await openPanel(user);
      await waitForForm(panel);
      const input = within(panel).getByLabelText('Webhook URL 1');
      await user.clear(input);
      await user.type(input, 'https://hooks.example.com/unsaved');
      await user.click(within(panel).getByRole('button', { name: 'Save' }));
      const alert = await within(panel).findByRole('alert');
      expect(alert).toHaveTextContent(testCase.expected);
      expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
        'https://hooks.example.com/unsaved',
      );
      if (testCase.deletion) {
        expect(
          panel.querySelector('[data-notifications-deletion-note="true"]'),
        ).not.toBeNull();
        expect(
          within(panel).getByRole('button', { name: 'Save' }),
        ).toBeDisabled();
        expect(
          within(panel).getByRole('button', { name: 'Cancel' }),
        ).toBeDisabled();
        expect(within(panel).getByLabelText('Webhook URL 1')).toBeDisabled();
      } else {
        expect(
          within(panel).getByRole('button', { name: 'Save' }),
        ).toBeEnabled();
        await user.click(within(panel).getByRole('button', { name: 'Cancel' }));
        expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
          'https://hooks.example.com/original',
        );
        expect(within(panel).queryByRole('alert')).not.toBeInTheDocument();
      }
      unmount();
    }

    const unauthorizedUpdate = vi
      .fn<ConsoleApi['updateSessionNotifications']>()
      .mockRejectedValue(
        new ConsoleApiError(
          'not_authenticated',
          'Authentication required.',
          401,
        ),
      );
    renderPanel({
      api: mockApi({
        updateSessionNotifications: unauthorizedUpdate,
        getSessionNotifications: vi.fn(async () =>
          savedNotifications({
            webhooks: [
              makeNotificationWebhook({
                url: 'https://hooks.example.com/original',
                enabled: true,
              }),
            ],
          }),
        ),
      }),
    });
    const panel = await openPanel(user);
    await waitForForm(panel);
    const input = within(panel).getByLabelText('Webhook URL 1');
    await user.clear(input);
    await user.type(input, 'https://hooks.example.com/unsaved');
    await user.click(within(panel).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(unauthorizedUpdate).toHaveBeenCalledTimes(1));
    expect(
      await within(panel).findByRole('button', { name: 'Save' }),
    ).toBeEnabled();
    expect(within(panel).queryByRole('alert')).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Authentication required/i),
    ).not.toBeInTheDocument();
    expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/unsaved',
    );
  });

  test('Should disable editing with an explanatory note for deletion statuses while still displaying saved values', async () => {
    const user = userEvent.setup();
    for (const [status, label] of [
      ['deleting', 'Deleting'],
      ['delete_ready', 'Ready to delete'],
      ['delete_failed', 'Delete failed'],
    ] as const) {
      const { unmount } = renderPanel({
        api: mockApi({
          getSessionNotifications: vi.fn(async () =>
            savedNotifications({
              webhooks: [
                makeNotificationWebhook({
                  url: 'https://hooks.example.com/saved',
                  enabled: true,
                }),
              ],
              email: makeNotificationEmail({
                enabled: false,
                recipients: ['saved@example.com'],
              }),
            }),
          ),
        }),
        sessionStatus: status,
      });
      const panel = await openPanel(user);
      await waitForForm(panel);
      expect(
        panel.querySelector('[data-notifications-deletion-note="true"]'),
      ).toHaveTextContent(
        `${NOTIFICATION_DELETING_MESSAGE} Current status: ${label}.`,
      );
      expect(within(panel).getByLabelText('Webhook URL 1')).toBeDisabled();
      expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
        'https://hooks.example.com/saved',
      );
      expect(within(panel).getByLabelText('Recipient 1')).toBeDisabled();
      expect(within(panel).getByLabelText('Recipient 1')).toHaveValue(
        'saved@example.com',
      );
      expect(
        within(panel).getByRole('checkbox', { name: 'Enable webhook 1' }),
      ).toBeDisabled();
      expect(
        within(panel).getByRole('button', { name: 'Add webhook' }),
      ).toBeDisabled();
      expect(
        within(panel).getByRole('button', { name: 'Remove webhook 1' }),
      ).toBeDisabled();
      expect(
        within(panel).getByRole('button', { name: 'Save' }),
      ).toBeDisabled();
      expect(
        within(panel).getByRole('button', { name: 'Cancel' }),
      ).toBeDisabled();
      unmount();
    }
  });

  test('Should clear and handle notifications when the session is deleted via 404', async () => {
    let dataCalls = 0;
    const getSessionData = vi
      .fn<ConsoleApi['getSessionData']>()
      .mockImplementation(async () => {
        dataCalls += 1;
        if (dataCalls === 1) return sampleData;
        throw new ConsoleApiError(
          'session_not_found',
          'This session no longer exists. Start a new session to continue.',
          404,
        );
      });
    const getSessionNotifications = vi.fn<
      ConsoleApi['getSessionNotifications']
    >(async () => savedNotifications());
    const user = userEvent.setup();
    const { onSessionDeleted } = renderPanel({
      api: mockApi({ getSessionData, getSessionNotifications }),
    });
    const panel = await openPanel(user);
    await waitForForm(panel);
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);
    await closePanel(user);
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByText('Session deleted')).toBeInTheDocument();
    expect(onSessionDeleted).toHaveBeenCalledWith(SESSION_ID);
    expect(
      screen.queryByRole('dialog', { name: 'Notifications' }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Notifications' }),
    ).toBeDisabled();
    expect(getSessionNotifications).toHaveBeenCalledTimes(1);
  });

  test('Should render untrusted notification values and server errors as plain text and never log PII', async () => {
    const user = userEvent.setup();
    const logSpy = vi.spyOn(console, 'log').mockImplementation(() => undefined);
    const infoSpy = vi
      .spyOn(console, 'info')
      .mockImplementation(() => undefined);
    const warnSpy = vi
      .spyOn(console, 'warn')
      .mockImplementation(() => undefined);
    const errorSpy = vi
      .spyOn(console, 'error')
      .mockImplementation(() => undefined);
    const injection =
      '<img src=x onerror="alert(1)"> <script>alert(2)</script>';
    const webhook = 'https://hooks.example.com/aether?token=secret-token-value';
    const recipient = '<script>alert(1)</script>@example.com';
    const updateSessionNotifications = vi
      .fn<ConsoleApi['updateSessionNotifications']>()
      .mockRejectedValue(
        new ConsoleApiError(
          'notification_channel_unavailable',
          `${injection}`,
          409,
          `${injection}`,
        ),
      );
    const { container } = renderPanel({
      api: mockApi({
        getSessionNotifications: vi.fn(async () =>
          savedNotifications({
            webhooks: [
              makeNotificationWebhook({ url: webhook, enabled: true }),
            ],
            email: makeNotificationEmail({
              enabled: false,
              recipients: [recipient],
            }),
          }),
        ),
        updateSessionNotifications,
      }),
    });
    const panel = await openPanel(user);
    await waitForForm(panel);

    expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(webhook);
    expect(within(panel).getByLabelText('Recipient 1')).toHaveValue(recipient);
    expect(panel.querySelector('img')).toBeNull();
    expect(panel.querySelector('script')).toBeNull();
    expect(container.querySelector('img')).toBeNull();

    const webhookInput = within(panel).getByLabelText('Webhook URL 1');
    await user.clear(webhookInput);
    await user.type(webhookInput, `${webhook}/edited`);
    await user.click(within(panel).getByRole('button', { name: 'Save' }));
    const alert = await within(panel).findByRole('alert');
    expect(alert).toHaveTextContent(injection);
    expect(panel.querySelector('img')).toBeNull();
    expect(panel.querySelector('script')).toBeNull();

    const allLogs = [
      ...logSpy.mock.calls,
      ...infoSpy.mock.calls,
      ...warnSpy.mock.calls,
      ...errorSpy.mock.calls,
    ]
      .flat()
      .map((entry) => String(entry));
    for (const log of allLogs) {
      expect(log).not.toContain('secret-token-value');
      expect(log).not.toContain('owner@example.com');
      expect(log).not.toContain('kept@example.com');
      expect(log).not.toContain('alert(1)');
    }
  });

  test('Should support keyboard operable controls and labels, and have no horizontal overflow on mobile', async () => {
    const user = userEvent.setup();
    render(
      <div style={{ display: 'flex', height: '800px', width: '100%' }}>
        <DataPanel
          api={mockApi({
            getSessionNotifications: vi.fn(async () =>
              savedNotifications({
                webhooks: [
                  makeNotificationWebhook({
                    url: 'https://hooks.example.com/a',
                    enabled: true,
                  }),
                ],
                email: makeNotificationEmail({
                  enabled: false,
                  recipients: ['owner@example.com'],
                }),
              }),
            ),
          })}
          sessionId={SESSION_ID}
        />
      </div>,
    );
    await screen.findByText('Ada');
    const trigger = screen.getByRole('button', { name: 'Notifications' });
    trigger.focus();
    expect(trigger).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    const panel = screen.getByRole('dialog', { name: 'Notifications' });
    await waitForForm(panel);

    const addWebhook = within(panel).getByRole('button', {
      name: 'Add webhook',
    });
    addWebhook.focus();
    await user.keyboard('{Enter}');
    expect(within(panel).getByLabelText('Webhook URL 2')).toBeInTheDocument();
    const removeSecond = within(panel).getByRole('button', {
      name: 'Remove webhook 2',
    });
    removeSecond.focus();
    await user.keyboard(' ');
    expect(
      within(panel).queryByLabelText('Webhook URL 2'),
    ).not.toBeInTheDocument();

    expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/a',
    );
    expect(within(panel).getByLabelText('Recipient 1')).toHaveValue(
      'owner@example.com',
    );
    expect(
      within(panel).getByRole('checkbox', { name: 'Enable webhook 1' }),
    ).toBeChecked();
    expect(
      within(panel).getByRole('checkbox', {
        name: 'Enable email notifications',
      }),
    ).toBeEnabled();
    expect(panel.textContent).not.toMatch(/telegram/i);
    expect(
      within(panel).queryByRole('checkbox', { name: /telegram/i }),
    ).not.toBeInTheDocument();
    expect(
      within(panel).queryByRole('button', { name: /chat/i }),
    ).not.toBeInTheDocument();

    for (const [width, height] of [
      [1280, 900],
      [1440, 900],
      [390, 844],
    ] as const) {
      await page.viewport(width, height);
      expect(panel).toBeVisible();
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        document.documentElement.clientWidth + 1,
      );
      expect(panel.scrollWidth).toBeLessThanOrEqual(panel.clientWidth + 1);
    }
  });

  test('Should keep the notifications panel usable when records and stats fail to load', async () => {
    const user = userEvent.setup();
    renderPanel({
      api: mockApi({
        getSessionData: vi.fn(async () => {
          throw new ConsoleApiError(
            'internal_error',
            'Records failed on server.',
            500,
          );
        }),
        getSessionDataStats: vi.fn(async () => {
          throw new ConsoleApiError(
            'internal_error',
            'Stats failed on server.',
            500,
          );
        }),
        getSessionNotifications: vi.fn(async () =>
          savedNotifications({
            webhooks: [
              makeNotificationWebhook({
                url: 'https://hooks.example.com/a',
                enabled: true,
              }),
            ],
          }),
        ),
      }),
    });
    expect(
      await screen.findByText('Could not load website data'),
    ).toBeInTheDocument();
    expect(
      await screen.findByText('Submission statistics unavailable'),
    ).toBeInTheDocument();
    const panel = await openPanel(user);
    await waitForForm(panel);
    expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/a',
    );
  });

  test('Should integrate with MSW notifications handlers for load/save, 409 channel unavailable and deletion status', async () => {
    const session = makeSession({ id: SESSION_ID, title: 'Notify app' });
    seedMockSession({
      session,
      data: {
        collections: [
          makeSiteDataCollection({
            name: 'submissions',
            record_count: 1,
            size_bytes: 64,
          }),
        ],
        records: [
          makeSiteDataRecord({
            id: 'notify-row',
            data: { name: 'Ada' },
          }),
        ],
      },
      notifications: {
        webhooks: [{ url: 'https://hooks.example.com/aether', enabled: true }],
        email: { enabled: false, recipients: ['kept@example.com'] },
        available: { email: false },
      },
    });
    const user = userEvent.setup();
    renderPanel();
    expect(await screen.findByText('Ada')).toBeInTheDocument();
    const panel = await openPanel(user);
    await waitForForm(panel);
    expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/aether',
    );
    expect(
      within(panel).getByRole('checkbox', {
        name: 'Enable email notifications',
      }),
    ).toBeDisabled();
    expect(within(panel).getByLabelText('Recipient 1')).toHaveValue(
      'kept@example.com',
    );

    const webhookInput = within(panel).getByLabelText('Webhook URL 1');
    await user.clear(webhookInput);
    await user.type(webhookInput, 'https://hooks.example.com/saved');
    await user.click(within(panel).getByRole('button', { name: 'Save' }));
    expect(
      await within(panel).findByText(NOTIFICATION_SAVED_MESSAGE),
    ).toBeInTheDocument();
    expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/saved',
    );
    expect(within(panel).getByLabelText('Recipient 1')).toHaveValue(
      'kept@example.com',
    );

    worker.use(
      http.put(notificationsUrl(SESSION_ID), () =>
        HttpResponse.json(
          {
            error: {
              code: 'notification_channel_unavailable',
              message:
                'Email notifications are not configured on this deployment.',
            },
          },
          { status: 409 },
        ),
      ),
    );
    const conflictInput = within(panel).getByLabelText('Webhook URL 1');
    await user.clear(conflictInput);
    await user.type(conflictInput, 'https://hooks.example.com/conflict');
    await user.click(within(panel).getByRole('button', { name: 'Save' }));
    const alert = await within(panel).findByRole('alert');
    expect(alert).toHaveTextContent(
      'Email notifications are not configured on this deployment.',
    );
    expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/conflict',
    );
  });

  test('Should surface server 409 session_deleting from a real PUT and disable further editing', async () => {
    const session = makeSession({
      id: SESSION_ID,
      title: 'Deleting app',
      status: 'delete_ready',
    });
    seedMockSession({
      session,
      data: {
        records: [makeSiteDataRecord({ id: 'r1', data: { name: 'Ada' } })],
      },
      notifications: {
        webhooks: [{ url: 'https://hooks.example.com/a', enabled: true }],
        available: { email: false },
      },
    });
    const user = userEvent.setup();
    renderPanel();
    await screen.findByText('Ada');
    const panel = await openPanel(user);
    await waitForForm(panel);
    const input = within(panel).getByLabelText('Webhook URL 1');
    await user.clear(input);
    await user.type(input, 'https://hooks.example.com/b');
    await user.click(within(panel).getByRole('button', { name: 'Save' }));
    const alert = await within(panel).findByRole('alert');
    expect(alert).toHaveTextContent(NOTIFICATION_DELETING_MESSAGE);
    expect(
      panel.querySelector('[data-notifications-deletion-note="true"]'),
    ).not.toBeNull();
    expect(within(panel).getByLabelText('Webhook URL 1')).toBeDisabled();
    expect(within(panel).getByRole('button', { name: 'Save' })).toBeDisabled();
    expect(
      within(panel).getByRole('button', { name: 'Cancel' }),
    ).toBeDisabled();
  });

  test('Should ignore legacy telegram fields in MSW GET responses without Telegram UI and drop them from Save', async () => {
    const session = makeSession({ id: SESSION_ID, title: 'Legacy notify app' });
    seedMockSession({
      session,
      data: {
        records: [makeSiteDataRecord({ id: 'r1', data: { name: 'Ada' } })],
      },
      notifications: {
        rawGet: {
          session_id: SESSION_ID,
          webhooks: [
            { url: 'https://hooks.example.com/legacy', enabled: true },
          ],
          email: { enabled: false, recipients: ['legacy@example.com'] },
          telegram: { enabled: true, chat_ids: ['-100123456789'] },
          available: { webhook: true, email: false, telegram: true },
        },
      },
    });
    const capturedBodies: unknown[] = [];
    worker.use(
      http.put(notificationsUrl(SESSION_ID), async ({ request }) => {
        capturedBodies.push(await request.clone().json());
        return HttpResponse.json({
          session_id: SESSION_ID,
          webhooks: [
            { url: 'https://hooks.example.com/legacy-edited', enabled: true },
          ],
          email: { enabled: false, recipients: ['legacy@example.com'] },
          available: { webhook: true, email: false },
        });
      }),
    );
    const user = userEvent.setup();
    renderPanel();
    expect(await screen.findByText('Ada')).toBeInTheDocument();
    const panel = await openPanel(user);
    await waitForForm(panel);
    expect(within(panel).getByLabelText('Webhook URL 1')).toHaveValue(
      'https://hooks.example.com/legacy',
    );
    expect(within(panel).getByLabelText('Recipient 1')).toHaveValue(
      'legacy@example.com',
    );
    expect(
      within(panel).getByRole('checkbox', {
        name: 'Enable email notifications',
      }),
    ).toBeDisabled();
    expect(within(panel).getByText(EMAIL_UNAVAILABLE_HINT)).toBeInTheDocument();
    expect(panel.textContent).not.toMatch(/telegram/i);
    expect(
      within(panel).queryByRole('checkbox', { name: /telegram/i }),
    ).not.toBeInTheDocument();
    expect(
      within(panel).queryByRole('heading', { name: /telegram/i }),
    ).not.toBeInTheDocument();
    expect(
      within(panel).queryByLabelText(/telegram|chat id/i),
    ).not.toBeInTheDocument();
    expect(
      within(panel).queryByRole('button', { name: /telegram|chat id/i }),
    ).not.toBeInTheDocument();
    expect(
      panel.querySelector('[data-notifications-unavailable="telegram"]'),
    ).toBeNull();
    expect(
      panel.querySelector('[data-notifications-saved-unavailable="telegram"]'),
    ).toBeNull();

    const webhookInput = within(panel).getByLabelText('Webhook URL 1');
    await user.clear(webhookInput);
    await user.type(webhookInput, 'https://hooks.example.com/legacy-edited');
    await user.click(within(panel).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(capturedBodies).toHaveLength(1));
    expect(capturedBodies[0]).toEqual({
      webhooks: [
        { url: 'https://hooks.example.com/legacy-edited', enabled: true },
      ],
      email: { enabled: false, recipients: ['legacy@example.com'] },
    });
    expect(
      Object.keys(capturedBodies[0] as Record<string, unknown>).sort(),
    ).toEqual(['email', 'webhooks']);
    expect(capturedBodies[0]).not.toHaveProperty('telegram');
    expect(
      await within(panel).findByText(NOTIFICATION_SAVED_MESSAGE),
    ).toBeInTheDocument();
  });

  test('Should open Notifications modal immediately visible in viewport with many submission rows, update live active status badge on save, and restore focus on Escape/backdrop/close', async () => {
    await page.viewport(1280, 900);
    const user = userEvent.setup();
    const manyRecords = Array.from({ length: 24 }, (_, index) =>
      makeSiteDataRecord({
        id: `row-${index + 1}`,
        line: index + 1,
        submitted_at: `2026-12-19T08:${String(index).padStart(2, '0')}:00Z`,
        data: {
          name: `Visitor ${index + 1}`,
          email: `v${index + 1}@example.com`,
        },
      }),
    );
    const manyData = makeSiteDataResponse({
      collections: [
        makeSiteDataCollection({
          name: 'submissions',
          record_count: manyRecords.length,
          size_bytes: 4096,
        }),
      ],
      records: manyRecords,
      total_records: manyRecords.length,
      truncated: false,
    });
    let currentSettings = savedNotifications({
      webhooks: [],
      email: makeNotificationEmail({ enabled: false, recipients: [] }),
    });
    const pendingSave = deferred<SessionNotifications>();
    let useDeferredSave = false;
    const updateSessionNotifications = vi.fn<
      ConsoleApi['updateSessionNotifications']
    >(async (id, body) => {
      const next = makeSessionNotifications({
        session_id: id,
        webhooks: body.webhooks,
        email: body.email,
        available: allAvailable,
      });
      if (useDeferredSave) {
        return pendingSave.promise.then((resolved) => {
          currentSettings = resolved;
          return resolved;
        });
      }
      currentSettings = next;
      return next;
    });

    renderPanel({
      api: mockApi({
        getSessionData: vi.fn(async () => manyData),
        getSessionNotifications: vi.fn(async () => currentSettings),
        updateSessionNotifications,
      }),
    });
    expect(await screen.findByText('Visitor 1')).toBeInTheDocument();

    const trigger = screen.getByRole('button', { name: 'Notifications' });
    expect(
      trigger.querySelector('[data-notifications-active-indicator="true"]'),
    ).toBeNull();

    // Open modal without scrolling down the long submission table.
    const dialog = await openPanel(user);
    await waitForForm(dialog);
    const rect = dialog.getBoundingClientRect();
    expect(rect.width).toBeGreaterThan(200);
    expect(rect.height).toBeGreaterThan(150);
    expect(rect.top).toBeGreaterThanOrEqual(0);
    expect(rect.left).toBeGreaterThanOrEqual(0);
    expect(rect.bottom).toBeLessThanOrEqual(window.innerHeight);
    expect(rect.right).toBeLessThanOrEqual(window.innerWidth);

    // Enable a webhook and save (deferred first to test saving close-guard).
    await user.click(
      within(dialog).getByRole('button', { name: 'Add webhook' }),
    );
    await user.type(
      within(dialog).getByLabelText('Webhook URL 1'),
      'https://hooks.example.com/live',
    );
    useDeferredSave = true;
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(
      within(dialog).getByRole('button', { name: 'Saving…' }),
    ).toBeDisabled();
    expect(
      within(dialog).getByRole('button', {
        name: 'Close notifications dialog',
      }),
    ).toBeDisabled();

    // Escape and backdrop must not close while saving is in progress.
    await user.keyboard('{Escape}');
    expect(
      screen.getByRole('dialog', { name: 'Notifications' }),
    ).toBeInTheDocument();

    await act(async () => {
      pendingSave.resolve(
        makeSessionNotifications({
          session_id: SESSION_ID,
          webhooks: [
            makeNotificationWebhook({
              url: 'https://hooks.example.com/live',
              enabled: true,
            }),
          ],
          email: makeNotificationEmail({ enabled: false, recipients: [] }),
          available: allAvailable,
        }),
      );
    });
    useDeferredSave = false;

    expect(
      await within(dialog).findByText(NOTIFICATION_SAVED_MESSAGE),
    ).toBeInTheDocument();
    // Active status indicator updates live on the trigger button.
    const indicator = trigger.querySelector(
      '[data-notifications-active-indicator="true"]',
    );
    expect(indicator).not.toBeNull();
    expect(indicator?.textContent).toContain('On');
    expect(trigger).toHaveAttribute(
      'aria-description',
      'Active: 1 webhook enabled',
    );

    // Escape closes modal and returns focus to the trigger button.
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Notifications' }),
      ).not.toBeInTheDocument(),
    );
    expect(trigger).toHaveFocus();

    // Reopen, disable the webhook, save -> active indicator clears live.
    const dialog2 = await openPanel(user);
    await user.click(
      within(dialog2).getByRole('checkbox', { name: 'Enable webhook 1' }),
    );
    await user.click(within(dialog2).getByRole('button', { name: 'Save' }));
    expect(
      await within(dialog2).findByText(NOTIFICATION_SAVED_MESSAGE),
    ).toBeInTheDocument();
    expect(
      trigger.querySelector('[data-notifications-active-indicator="true"]'),
    ).toBeNull();

    // Backdrop click closes modal and returns focus to trigger button.
    await user.click(
      screen.getByRole('button', {
        name: 'Close notifications dialog overlay',
      }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Notifications' }),
      ).not.toBeInTheDocument(),
    );
    expect(trigger).toHaveFocus();
  });
});
