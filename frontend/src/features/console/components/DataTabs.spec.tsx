import { act, cleanup, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { seedMockSession } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  connectSocket,
  dataUrl,
  emitFrame,
  installMockWebSocket,
  latestSocket,
  makeHistory,
  makeMessage,
  makePersistedThinking,
  makePlan,
  makePlanFrame,
  makeProgress,
  makeProgressFrame,
  makeSession,
  makeSessionDeletedFrame,
  makeSiteDataCollection,
  makeSiteDataRecord,
  makeThinkingDelta,
  makeTurnRecord,
  OTHER_SESSION_ID,
  publishUrl,
  SESSION_ID,
  worker,
} from '@/test/console-test-utils';
import { MockWebSocket } from '@/test/mock-websocket';
import { renderRoutes } from '@/test/render';

beforeEach(() => {
  installMockWebSocket();
});

function dataSeed(prefix: string) {
  return {
    collections: [
      makeSiteDataCollection({
        name: 'submissions',
        record_count: 1,
        size_bytes: 120,
      }),
      makeSiteDataCollection({
        name: 'contact',
        record_count: 1,
        size_bytes: 80,
      }),
    ],
    records: [
      makeSiteDataRecord({
        collection: 'submissions',
        line: 1,
        id: `${prefix}-sub`,
        submitted_at: '2026-12-19T08:00:00Z',
        data: {
          name: `${prefix} Submitter`,
          email: `${prefix.toLowerCase()}@example.com`,
        },
      }),
      makeSiteDataRecord({
        collection: 'contact',
        line: 1,
        id: `${prefix}-contact`,
        submitted_at: '2026-12-19T07:59:00Z',
        data: { name: `${prefix} Contact`, topic: 'sales' },
      }),
    ],
  };
}

function seedDataSession(
  session = makeSession({ title: 'Data app' }),
  messages = makeHistory(),
  turns: ReturnType<typeof makeTurnRecord>[] = [],
) {
  seedMockSession({
    session,
    messages,
    turns,
    data: dataSeed('Alpha'),
  });
  return session;
}

async function waitForSocketCount(count: number) {
  await waitFor(() => expect(MockWebSocket.instances).toHaveLength(count));
  return latestSocket();
}

async function openSession(
  user: ReturnType<typeof userEvent.setup>,
  session: ReturnType<typeof makeSession>,
  expectedSockets = 1,
) {
  renderRoutes(createRoutes, { route: '/' });
  await user.click(
    await screen.findByRole('button', {
      name: new RegExp(`^${session.title}`),
    }),
  );
  const socket = await waitForSocketCount(expectedSockets);
  await connectSocket(socket, session);
  expect(await screen.findByText('Connected')).toBeInTheDocument();
  return socket;
}

function getTabs() {
  return {
    chat: screen.getByRole('tab', { name: 'Chat' }),
    assets: screen.getByRole('tab', { name: 'Assets' }),
    data: screen.getByRole('tab', { name: 'Data' }),
    siteConfig: screen.getByRole('tab', { name: 'Site config' }),
    preview: screen.getByRole('tab', { name: 'Preview' }),
    list: screen.getByRole('tablist', { name: 'Console views' }),
  };
}

describe('Chat | Assets | Data | Site config top-level tabs', () => {
  test('Should default to Chat and switch accessible tab/tabpanel views without refetching while on Chat', async () => {
    const user = userEvent.setup();
    let dataRequests = 0;
    const session = seedDataSession();
    worker.use(
      http.get(dataUrl(session.id), () => {
        dataRequests += 1;
        return HttpResponse.json({
          collections: [
            makeSiteDataCollection({
              name: 'submissions',
              record_count: 1,
              size_bytes: 120,
            }),
          ],
          records: [
            makeSiteDataRecord({
              id: 'alpha-sub',
              data: { name: 'Alpha Submitter' },
            }),
          ],
          total_records: 1,
          truncated: false,
        });
      }),
    );
    await openSession(user, session);

    const { chat, assets, data, siteConfig, preview, list } = getTabs();
    expect(list).toBeInTheDocument();
    expect(
      within(list)
        .getAllByRole('tab')
        .map((tab) => tab.textContent?.replace(/\d+\+?$/, '').trim()),
    ).toEqual(['Chat', 'Assets', 'Data', 'Site config', 'Preview']);
    await waitFor(() =>
      expect(data.querySelector('[data-tab-count="data"]')?.textContent).toBe(
        '2',
      ),
    );
    expect(chat).toHaveAttribute('aria-selected', 'true');
    expect(chat).toHaveAttribute('aria-controls', 'console-panel-chat');
    expect(chat).toHaveAttribute('tabindex', '0');
    expect(assets).toHaveAttribute('aria-selected', 'false');
    expect(assets).toHaveAttribute('aria-controls', 'console-panel-assets');
    expect(assets).toHaveAttribute('tabindex', '-1');
    expect(data).toHaveAttribute('aria-selected', 'false');
    expect(data).toHaveAttribute('aria-controls', 'console-panel-data');
    expect(data).toHaveAttribute('tabindex', '-1');
    expect(siteConfig).toHaveAttribute('aria-selected', 'false');
    expect(siteConfig).toHaveAttribute(
      'aria-controls',
      'console-panel-site-config',
    );
    expect(siteConfig).toHaveAttribute('tabindex', '-1');
    expect(preview).toHaveAttribute('aria-selected', 'false');
    expect(preview).toHaveAttribute('aria-controls', 'console-panel-preview');
    expect(preview).toHaveAttribute('tabindex', '-1');
    const chatPanel = screen.getByRole('tabpanel', { name: 'Chat' });
    const dataPanel = document.getElementById('console-panel-data');
    const siteConfigPanel = document.getElementById(
      'console-panel-site-config',
    );
    expect(chatPanel).toHaveAttribute('id', 'console-panel-chat');
    expect(chatPanel).toHaveAttribute('aria-labelledby', 'console-tab-chat');
    expect(chatPanel).not.toHaveAttribute('hidden');
    expect(dataPanel).not.toBeNull();
    expect(dataPanel).toHaveAttribute('aria-labelledby', 'console-tab-data');
    expect(dataPanel).toHaveAttribute('hidden');
    expect(siteConfigPanel).not.toBeNull();
    expect(siteConfigPanel).toHaveAttribute(
      'aria-labelledby',
      'console-tab-site-config',
    );
    expect(siteConfigPanel).toHaveAttribute('hidden');
    expect(dataRequests).toBe(0);
    expect(
      screen.getByRole('textbox', { name: 'Message' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText('Build a coffee shop landing page'),
    ).toBeInTheDocument();

    await user.click(data);
    expect(chat).toHaveAttribute('aria-selected', 'false');
    expect(data).toHaveAttribute('aria-selected', 'true');
    expect(chatPanel).toHaveAttribute('hidden');
    expect(dataPanel).not.toHaveAttribute('hidden');
    expect(await screen.findByText('Alpha Submitter')).toBeInTheDocument();
    expect(dataRequests).toBe(1);
    expect(
      screen.queryByRole('textbox', { name: 'Message' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('article', { name: 'Your message' }),
    ).not.toBeInTheDocument();

    await user.click(chat);
    expect(chat).toHaveAttribute('aria-selected', 'true');
    expect(data).toHaveAttribute('aria-selected', 'false');
    expect(
      screen.getByRole('textbox', { name: 'Message' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText('Build a coffee shop landing page'),
    ).toBeInTheDocument();
    expect(dataRequests).toBe(1);
  });

  test('Should support keyboard arrows, wrapping, Home/End and Enter/Space activation across Chat | Assets | Data | Site config | Preview', async () => {
    const user = userEvent.setup();
    const session = seedDataSession();
    await openSession(user, session);
    const { chat, assets, data, siteConfig, preview } = getTabs();
    const chatPanel = document.getElementById('console-panel-chat');

    chat.focus();
    expect(document.activeElement).toBe(chat);

    await user.keyboard('{ArrowRight}');
    expect(assets).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(assets);
    expect(chatPanel).toHaveAttribute('hidden');

    await user.keyboard('{ArrowRight}');
    expect(data).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(data);

    await user.keyboard('{ArrowRight}');
    expect(siteConfig).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(siteConfig);
    expect(
      await screen.findByRole('heading', { name: 'Site configuration' }),
    ).toBeInTheDocument();

    await user.keyboard('{ArrowRight}');
    expect(preview).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(preview);

    await user.keyboard('{ArrowRight}');
    expect(chat).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(chat);

    await user.keyboard('{ArrowLeft}');
    expect(preview).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(preview);

    await user.keyboard('{ArrowLeft}');
    expect(siteConfig).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(siteConfig);

    await user.keyboard('{ArrowLeft}');
    expect(data).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(data);

    await user.keyboard('{Home}');
    expect(chat).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(chat);

    await user.keyboard('{End}');
    expect(preview).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(preview);

    await user.keyboard('{Enter}');
    expect(preview).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(preview);

    await user.keyboard('{ArrowLeft}');
    expect(siteConfig).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{ArrowLeft}');
    expect(data).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{ArrowLeft}');
    expect(assets).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{ArrowLeft}');
    expect(chat).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(chat);

    chat.focus();
    await user.keyboard(' ');
    expect(chat).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(chat);
    expect(
      await screen.findByRole('textbox', { name: 'Message' }),
    ).toBeInTheDocument();
  });

  test('Should persist the selected tab across session switches, reset filters, and reset to Chat on fresh mount', async () => {
    const user = userEvent.setup();
    const first = seedDataSession(
      makeSession({
        id: SESSION_ID,
        title: 'First data app',
        updated_at: '2026-12-19T08:10:00Z',
      }),
    );
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Second data app',
      updated_at: '2026-12-19T08:09:00Z',
    });
    seedMockSession({
      session: second,
      messages: [],
      turns: [],
      data: dataSeed('Beta'),
    });
    await openSession(user, first);
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    await user.click(getTabs().data);
    expect(await screen.findByText('Alpha Submitter')).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText('Collection'), 'contact');
    expect(await screen.findByText('Alpha Contact')).toBeInTheDocument();
    expect(screen.getByLabelText('Collection')).toHaveValue('contact');

    const firstSocket = latestSocket();
    await user.click(
      within(sidebar).getByRole('button', { name: /^Second data app/ }),
    );
    const secondSocket = await waitForSocketCount(2);
    expect(firstSocket.closedByClient).toBe(true);
    await connectSocket(secondSocket, second);
    expect(getTabs().data).toHaveAttribute('aria-selected', 'true');
    expect(await screen.findByText('Beta Submitter')).toBeInTheDocument();
    expect(screen.getByLabelText('Collection')).toHaveValue('');
    expect(
      await screen.findByText('2 matching records across all collections'),
    ).toBeInTheDocument();

    await user.click(
      within(sidebar).getByRole('button', { name: /^First data app/ }),
    );
    const thirdSocket = await waitForSocketCount(3);
    await connectSocket(thirdSocket, first);
    expect(getTabs().data).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByLabelText('Collection')).toHaveValue('');
    expect(await screen.findByText('Alpha Submitter')).toBeInTheDocument();

    cleanup();
    const reloadSocketCount = MockWebSocket.instances.length;
    renderRoutes(createRoutes, { route: '/' });
    await user.click(
      await screen.findByRole('button', { name: /^First data app/ }),
    );
    const reloadSocket = await waitForSocketCount(reloadSocketCount + 1);
    await connectSocket(reloadSocket, first);
    expect(getTabs().chat).toHaveAttribute('aria-selected', 'true');
    expect(getTabs().data).toHaveAttribute('aria-selected', 'false');
    expect(document.getElementById('console-panel-data')).toHaveAttribute(
      'hidden',
    );
    expect(localStorage.length).toBe(0);
  });

  test('Should reset to Welcome and Chat when a deleted session completes final deletion from the Data tab', async () => {
    const user = userEvent.setup();
    const session = seedDataSession(
      makeSession({ title: 'Deletable data app', status: 'delete_ready' }),
    );
    await openSession(user, session);
    await user.click(getTabs().data);
    expect(await screen.findByText('Alpha Submitter')).toBeInTheDocument();

    const chatRegion = screen.getByRole('region', { name: 'Session chat' });
    await user.click(
      within(chatRegion).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    await user.click(
      within(dialog).getByRole('button', {
        name: 'Final cleanup / Delete session',
      }),
    );

    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('tablist', { name: 'Console views' }),
    ).not.toBeInTheDocument();
  });

  test('Should reset to Chat when creating a new session from the Data tab', async () => {
    const user = userEvent.setup();
    const session = seedDataSession(
      makeSession({ title: 'Existing data app' }),
    );
    await openSession(user, session);
    await user.click(getTabs().data);
    expect(await screen.findByText('Alpha Submitter')).toBeInTheDocument();

    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    await user.click(
      within(sidebar).getByRole('button', { name: 'New session' }),
    );

    expect(
      await screen.findByRole('heading', { level: 1, name: 'New session' }),
    ).toBeInTheDocument();
    await screen.findByRole('tablist', { name: 'Console views' });
    expect(getTabs().chat).toHaveAttribute('aria-selected', 'true');
    expect(getTabs().data).toHaveAttribute('aria-selected', 'false');
    expect(document.getElementById('console-panel-data')).toHaveAttribute(
      'hidden',
    );
    expect(
      screen.queryByRole('region', { name: 'Website data' }),
    ).not.toBeInTheDocument();
    const newSocket = await waitForSocketCount(2);
    await connectSocket(
      newSocket,
      makeSession({
        id: 'session-0000-4000-8000-000000000001',
        title: 'New session',
      }),
    );
  });

  test('Should preserve collection filter and expanded rows across Chat/Data switches and reset them on session switch', async () => {
    const user = userEvent.setup();
    const first = makeSession({
      id: SESSION_ID,
      title: 'Preserve data app',
      updated_at: '2026-12-19T08:10:00Z',
    });
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Other data app',
      updated_at: '2026-12-19T08:09:00Z',
    });
    const collections = [
      makeSiteDataCollection({
        name: 'submissions',
        record_count: 1,
        size_bytes: 100,
      }),
      makeSiteDataCollection({
        name: 'contact',
        record_count: 1,
        size_bytes: 100,
      }),
    ];
    const subRecord = makeSiteDataRecord({
      collection: 'submissions',
      line: 1,
      id: 'preserve-sub',
      submitted_at: '2026-12-19T08:02:00Z',
      data: { name: 'Sub Person', email: 'sub@example.com' },
    });
    const contactRecord = makeSiteDataRecord({
      collection: 'contact',
      line: 1,
      id: 'preserve-contact',
      submitted_at: '2026-12-19T08:01:00Z',
      data: {
        name: 'Contact Person',
        email: 'contact@example.com',
        profile: { city: 'Paris' },
        extra: 'more',
      },
    });
    seedMockSession({ session: first, messages: [], turns: [] });
    seedMockSession({
      session: second,
      messages: [],
      turns: [],
      data: dataSeed('Other'),
    });
    const requests: (string | null)[] = [];
    worker.use(
      http.get(dataUrl(first.id), ({ request }) => {
        const query = new URL(request.url).searchParams;
        const collection = query.get('collection');
        requests.push(collection);
        const records = [subRecord, contactRecord].filter(
          (record) => collection === null || record.collection === collection,
        );
        return HttpResponse.json({
          collections,
          records,
          total_records: records.length,
          truncated: false,
        });
      }),
    );

    await openSession(user, first);
    await user.click(getTabs().data);
    expect(await screen.findByText('Sub Person')).toBeInTheDocument();
    expect(requests).toEqual([null]);

    await user.selectOptions(screen.getByLabelText('Collection'), 'contact');
    expect(
      await screen.findByText('1 matching record in contact'),
    ).toBeInTheDocument();
    expect(await screen.findByText('Contact Person')).toBeInTheDocument();
    expect(requests).toEqual([null, 'contact']);

    await user.click(
      screen.getByRole('button', {
        name: 'Show JSON details for contact record preserve-contact',
      }),
    );
    expect(document.querySelector('pre')?.textContent).toContain(
      '"profile": {',
    );

    await user.click(getTabs().chat);
    expect(
      screen.queryByRole('region', { name: 'Website data' }),
    ).not.toBeInTheDocument();

    await user.click(getTabs().data);
    expect(
      await screen.findByText('1 matching record in contact'),
    ).toBeInTheDocument();
    expect(await screen.findByText('Contact Person')).toBeInTheDocument();
    expect(screen.getByLabelText('Collection')).toHaveValue('contact');
    expect(requests).toEqual([null, 'contact', 'contact']);
    expect(
      screen.getByRole('button', {
        name: 'Hide JSON details for contact record preserve-contact',
      }),
    ).toHaveAttribute('aria-expanded', 'true');
    expect(document.querySelector('pre')?.textContent).toContain(
      '"profile": {',
    );

    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    await user.click(
      within(sidebar).getByRole('button', { name: /^Other data app/ }),
    );
    const secondSocket = await waitForSocketCount(2);
    await connectSocket(secondSocket, second);
    expect(await screen.findByText('Other Submitter')).toBeInTheDocument();
    expect(requests).toEqual([null, 'contact', 'contact']);
    expect(getTabs().data).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByLabelText('Collection')).toHaveValue('');
    expect(
      screen.getByText('2 matching records across all collections'),
    ).toBeInTheDocument();

    await user.click(
      within(sidebar).getByRole('button', { name: /^Preserve data app/ }),
    );
    const thirdSocket = await waitForSocketCount(3);
    await connectSocket(thirdSocket, first);
    expect(await screen.findByText('Sub Person')).toBeInTheDocument();
    expect(requests).toEqual([null, 'contact', 'contact', null]);
    expect(
      screen.getByText('2 matching records across all collections'),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('Collection')).toHaveValue('');
    expect(
      screen.getByRole('button', {
        name: 'Show JSON details for contact record preserve-contact',
      }),
    ).toHaveAttribute('aria-expanded', 'false');
    expect(document.querySelector('pre')).toBeNull();
  });

  test('Should keep the WebSocket connected while on Data and show live progress, plan, answer and activity after switching back to Chat', async () => {
    const user = userEvent.setup();
    const session = makeSession({
      title: 'Live background app',
      status: 'generating',
    });
    seedMockSession({
      session,
      messages: [makeMessage('u1', 'user', 'Build while on data')],
      turns: [],
      data: dataSeed('Live'),
    });
    const socket = await openSession(user, session);
    const technicalSwitch = screen.getByRole('switch', {
      name: /Technical details/i,
    });
    await user.click(technicalSwitch);
    expect(technicalSwitch).toHaveAttribute('aria-checked', 'true');

    await user.click(getTabs().data);
    expect(await screen.findByText('Live Submitter')).toBeInTheDocument();
    const socketCount = MockWebSocket.instances.length;

    await emitFrame(
      socket,
      makeProgressFrame({
        turn_id: 't1',
        seq: 1,
        progress: {
          stage: 'building',
          title: 'Building while on Data',
          plan: [{ id: 'step1', label: 'Build', status: 'in_progress' }],
        },
      }),
    );
    await emitFrame(
      socket,
      makePlanFrame({
        turn_id: 't1',
        plan: {
          title: 'Background plan',
          summary: 'Prepared while the Data tab was open.',
          steps: [{ id: 'step1', title: 'Do the work', detail: null }],
        },
      }),
    );
    await emitFrame(socket, {
      type: 'assistant_delta',
      turn_id: 't1',
      text: 'Live update while on Data',
    });
    await emitFrame(
      socket,
      makeThinkingDelta({
        turn_id: 't1',
        step: 1,
        text: 'Background thought',
      }),
    );

    expect(await screen.findByText('Live Submitter')).toBeInTheDocument();
    expect(MockWebSocket.instances).toHaveLength(socketCount);
    expect(latestSocket()).toBe(socket);
    expect(socket.closedByClient).toBe(false);

    await user.click(getTabs().chat);
    expect(
      screen.getByRole('region', { name: 'Progress: Building while on Data' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('region', { name: 'Plan: Background plan' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('article', { name: 'Aether is responding' }),
    ).toMatchTextContent('Live update while on Data');
    const activity = screen.getByRole('region', { name: 'Technical details' });
    await user.click(
      within(activity).getByRole('button', { name: /Technical details/ }),
    );
    expect(activity).toMatchTextContent('Background thought');
    expect(MockWebSocket.instances).toHaveLength(socketCount);
    expect(latestSocket()).toBe(socket);
  });

  test('Should preserve hydrated plan/progress/technical details, messages and composer draft across Chat and Data switches', async () => {
    const user = userEvent.setup();
    const plan = makePlan({
      title: 'Saved plan',
      summary: 'Plan hydrated from persisted turns.',
      status: 'approved',
    });
    const turn = makeTurnRecord({
      turn_id: 't1',
      kind: 'planning',
      status: 'completed',
      plan,
      progress: makeProgress({
        stage: 'wrapping_up',
        title: 'Saved progress',
        status: 'done',
        updated_at: '2026-12-19T08:00:05Z',
      }),
      activity: [makePersistedThinking(1, 'Saved thought')],
      truncated: false,
    });
    const session = makeSession({ title: 'Hydrated tab app' });
    seedMockSession({
      session,
      messages: [
        makeMessage('u1', 'user', 'Build the saved site', undefined, 't1'),
        makeMessage('a1', 'assistant', 'Saved final answer', undefined, 't1'),
      ],
      turns: [turn],
      data: dataSeed('Hydrated'),
    });
    await openSession(user, session);

    expect(
      await screen.findByRole('region', { name: 'Progress: Saved progress' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('region', { name: 'Plan: Saved plan' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('region', { name: 'Technical details' }),
    ).not.toBeInTheDocument();
    const technicalSwitch = screen.getByRole('switch', {
      name: /Technical details/i,
    });
    await user.click(technicalSwitch);
    const activity = await screen.findByRole('region', {
      name: 'Technical details',
    });
    await user.click(
      within(activity).getByRole('button', { name: /Technical details/ }),
    );
    expect(activity).toMatchTextContent('Saved thought');
    const textbox = screen.getByRole('textbox', { name: 'Message' });
    await user.type(textbox, 'Keep this draft');

    await user.click(getTabs().data);
    expect(await screen.findByText('Hydrated Submitter')).toBeInTheDocument();
    await user.click(getTabs().chat);

    expect(technicalSwitch).toHaveAttribute('aria-checked', 'true');
    expect(
      screen.getByRole('region', { name: 'Progress: Saved progress' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('region', { name: 'Plan: Saved plan' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('article', { name: 'Your message' }),
    ).toMatchTextContent('Build the saved site');
    expect(
      screen.getByRole('article', { name: 'Aether message' }),
    ).toMatchTextContent('Saved final answer');
    expect(
      screen.getByRole('region', { name: 'Technical details' }),
    ).toMatchTextContent('Saved thought');
    expect(screen.getByRole('textbox', { name: 'Message' })).toHaveValue(
      'Keep this draft',
    );
  });

  test('Should keep header status, technical switch, publish and delete controls usable on Data', async () => {
    const user = userEvent.setup();
    const session = seedDataSession(
      makeSession({ title: 'Header controls app', status: 'idle' }),
    );
    let publishCalls = 0;
    worker.use(
      http.post(publishUrl(session.id), () => {
        publishCalls += 1;
        return HttpResponse.json(
          {
            ...session,
            status: 'publishing',
            updated_at: '2026-12-19T08:20:00Z',
          },
          { status: 202 },
        );
      }),
    );
    await openSession(user, session);
    await user.click(getTabs().data);
    expect(await screen.findByText('Alpha Submitter')).toBeInTheDocument();

    const chatRegion = screen.getByRole('region', { name: 'Session chat' });
    expect(
      within(chatRegion).getByRole('heading', {
        level: 1,
        name: session.title,
      }),
    ).toBeVisible();
    expect(within(chatRegion).getAllByText('Idle').length).toBeGreaterThan(0);
    const technicalSwitch = within(chatRegion).getByRole('switch', {
      name: /Technical details/i,
    });
    await user.click(technicalSwitch);
    expect(technicalSwitch).toHaveAttribute('aria-checked', 'true');

    await user.click(
      within(chatRegion).getByRole('button', {
        name: `Delete session ${session.title}`,
      }),
    );
    const dialog = await screen.findByRole('dialog', {
      name: 'Delete session',
    });
    await user.click(
      within(dialog).getByRole('button', { name: 'Close delete dialog' }),
    );
    expect(getTabs().data).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText('Alpha Submitter')).toBeInTheDocument();

    await user.click(
      within(chatRegion).getByRole('button', { name: 'Publish' }),
    );
    await waitFor(() => expect(publishCalls).toBe(1));
    expect(
      await within(chatRegion).findByText('Publishing'),
    ).toBeInTheDocument();
    expect(getTabs().data).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText('Alpha Submitter')).toBeInTheDocument();
  });

  test('Should pause Data auto-refresh on tab leave and re-fetch on return without touching the WebSocket', async () => {
    vi.useFakeTimers({
      toFake: ['Date', 'setInterval', 'clearInterval'],
    });
    vi.setSystemTime(new Date('2026-12-19T08:30:00Z'));
    const user = userEvent.setup();
    const session = seedDataSession();
    let dataRequests = 0;
    worker.use(
      http.get(dataUrl(session.id), () => {
        dataRequests += 1;
        return HttpResponse.json({
          collections: [
            makeSiteDataCollection({
              name: 'submissions',
              record_count: 1,
              size_bytes: 120,
            }),
          ],
          records: [
            makeSiteDataRecord({
              id: `poll-${dataRequests}`,
              data: { name: `Poll ${dataRequests}` },
            }),
          ],
          total_records: 1,
          truncated: false,
        });
      }),
    );
    const socket = await openSession(user, session);
    expect(dataRequests).toBe(0);
    await user.click(getTabs().data);
    expect(await screen.findByText('Poll 1')).toBeInTheDocument();
    expect(dataRequests).toBe(1);

    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Poll 2')).toBeInTheDocument();
    expect(dataRequests).toBe(2);

    await user.click(getTabs().chat);
    await act(async () => {
      vi.advanceTimersByTime(15_000);
    });
    expect(dataRequests).toBe(2);

    await user.click(getTabs().data);
    expect(await screen.findByText('Poll 3')).toBeInTheDocument();
    expect(dataRequests).toBe(3);
    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(await screen.findByText('Poll 4')).toBeInTheDocument();
    expect(dataRequests).toBe(4);
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(latestSocket()).toBe(socket);
  });

  test('Should route a 404 session_not_found from /data through deletion cleanup to another session and Chat', async () => {
    vi.useFakeTimers({
      toFake: ['Date', 'setInterval', 'clearInterval'],
    });
    vi.setSystemTime(new Date('2026-12-19T08:35:00Z'));
    const user = userEvent.setup();
    const first = seedDataSession(
      makeSession({
        id: SESSION_ID,
        title: 'Gone data app',
        updated_at: '2026-12-19T08:10:00Z',
      }),
    );
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Survivor chat app',
      updated_at: '2026-12-19T08:09:00Z',
    });
    seedMockSession({
      session: second,
      messages: [],
      turns: [],
      data: dataSeed('Survivor'),
    });
    let dataCalls = 0;
    worker.use(
      http.get(dataUrl(first.id), () => {
        dataCalls += 1;
        return HttpResponse.json(
          {
            error: {
              code: 'session_not_found',
              message: 'Session not found.',
            },
          },
          { status: 404 },
        );
      }),
    );
    const socket = await openSession(user, first);
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    await user.click(getTabs().data);

    await waitFor(() =>
      expect(
        within(sidebar).queryByRole('button', { name: /^Gone data app/ }),
      ).not.toBeInTheDocument(),
    );
    expect(
      await screen.findByRole('heading', {
        level: 1,
        name: 'Survivor chat app',
      }),
    ).toBeInTheDocument();
    await screen.findByRole('tablist', { name: 'Console views' });
    expect(getTabs().chat).toHaveAttribute('aria-selected', 'true');
    expect(getTabs().data).toHaveAttribute('aria-selected', 'false');
    expect(
      screen.queryByRole('region', { name: 'Website data' }),
    ).not.toBeInTheDocument();
    expect(socket.closedByClient).toBe(true);
    expect(dataCalls).toBe(1);
    await act(async () => {
      vi.advanceTimersByTime(15_000);
    });
    expect(dataCalls).toBe(1);
  });

  test('Should stop polling, reset to Chat on a surviving session and then Welcome on session_deleted WebSocket frames', async () => {
    vi.useFakeTimers({
      toFake: ['Date', 'setInterval', 'clearInterval'],
    });
    vi.setSystemTime(new Date('2026-12-19T08:40:00Z'));
    const user = userEvent.setup();
    const first = seedDataSession(
      makeSession({
        id: SESSION_ID,
        title: 'Deleted data app',
        updated_at: '2026-12-19T08:10:00Z',
      }),
    );
    const second = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Second chat app',
      updated_at: '2026-12-19T08:09:00Z',
    });
    seedMockSession({
      session: second,
      messages: [],
      turns: [],
      data: dataSeed('Second'),
    });
    let firstDataCalls = 0;
    worker.use(
      http.get(dataUrl(first.id), () => {
        firstDataCalls += 1;
        return HttpResponse.json({
          collections: [
            makeSiteDataCollection({
              name: 'submissions',
              record_count: 1,
              size_bytes: 50,
            }),
          ],
          records: [
            makeSiteDataRecord({
              id: 'first-data',
              data: { name: 'First Data' },
            }),
          ],
          total_records: 1,
          truncated: false,
        });
      }),
    );
    const firstSocket = await openSession(user, first);
    await user.click(getTabs().data);
    expect(await screen.findByText('First Data')).toBeInTheDocument();
    expect(firstDataCalls).toBe(1);
    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    await waitFor(() => expect(firstDataCalls).toBe(2));

    await act(async () => {
      firstSocket.emitAndServerClose(makeSessionDeletedFrame(first.id));
    });

    await waitFor(() =>
      expect(
        screen.getByRole('heading', { level: 1, name: 'Second chat app' }),
      ).toBeInTheDocument(),
    );
    await screen.findByRole('tablist', { name: 'Console views' });
    expect(getTabs().chat).toHaveAttribute('aria-selected', 'true');
    expect(getTabs().data).toHaveAttribute('aria-selected', 'false');
    expect(
      screen.queryByRole('region', { name: 'Website data' }),
    ).not.toBeInTheDocument();
    expect(firstSocket.closedByClient).toBe(true);
    await act(async () => {
      vi.advanceTimersByTime(15_000);
    });
    expect(firstDataCalls).toBe(2);

    const secondSocket = await waitForSocketCount(2);
    await connectSocket(secondSocket, second);
    expect(await screen.findByText('Connected')).toBeInTheDocument();
    await act(async () => {
      secondSocket.emitAndServerClose(makeSessionDeletedFrame(second.id));
    });
    expect(
      await screen.findByRole('heading', { name: 'Build a site with Aether' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('tablist', { name: 'Console views' }),
    ).not.toBeInTheDocument();
  });

  test('Should mark tab selection as non-persistent across reload and not disconnect the socket on mobile-width layouts', async () => {
    const user = userEvent.setup();
    const originalMatchMedia = window.matchMedia;
    const mobile = {
      matches: false,
      media: '(min-width: 768px)',
      onchange: null,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      addListener: () => undefined,
      removeListener: () => undefined,
      dispatchEvent: () => true,
    };
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => mobile),
    );
    onTestFinished(() => {
      vi.stubGlobal('matchMedia', originalMatchMedia);
    });
    const session = seedDataSession(makeSession({ title: 'Mobile data app' }));
    const socket = await openSession(user, session);
    const { list, data, chat } = getTabs();
    expect(list.scrollWidth).toBeLessThanOrEqual(list.clientWidth + 1);
    expect(data).toBeVisible();
    expect(chat).toBeVisible();
    await user.click(data);
    expect(await screen.findByText('Alpha Submitter')).toBeInTheDocument();
    expect(latestSocket()).toBe(socket);
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.getAllByRole('article').length).toBeGreaterThanOrEqual(2);
    const panel = screen.getByRole('region', { name: 'Website data' });
    expect(panel.scrollWidth).toBeLessThanOrEqual(panel.clientWidth + 1);
  });
});
