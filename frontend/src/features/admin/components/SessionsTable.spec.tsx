import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import '@/UI/Layout/global.css';
import { SessionStatuses } from '@/features/console/types';
import {
  makeSession,
  makeSessionRouteConfig,
  OTHER_SESSION_ID,
  publishedUrl,
  SESSION_ID,
} from '@/test/console-test-utils';
import { renderWithProviders } from '@/test/render';
import type { AdminSessionConfigState } from '../useAdminSessions';
import { SessionsTable } from './SessionsTable';

const DEFAULT_HEADERS = [
  'Session',
  'Status',
  'Published site',
  'Custom routes',
  'Updated',
  'Manage',
];

function sessionsTable(): HTMLElement {
  return screen.getByRole('table', { name: 'Retained sessions' });
}

function sessionHeaders(): string[] {
  return within(sessionsTable())
    .getAllByRole('columnheader')
    .map((header) => header.textContent?.trim() ?? '');
}

function sessionRow(sessionId: string): HTMLElement {
  const row = document.querySelector<HTMLElement>(
    `[data-admin-session="${sessionId}"]`,
  );
  if (!row) throw new Error(`No session row for ${sessionId}`);
  return row;
}

function configEntry(
  overrides: Partial<AdminSessionConfigState> = {},
): AdminSessionConfigState {
  return {
    config: makeSessionRouteConfig({ session_id: SESSION_ID }),
    loading: false,
    error: null,
    ...overrides,
  };
}

describe('Compact Sessions table', () => {
  test('Should render a compact semantic table with default common columns and sticky scroll container', () => {
    const longTitle =
      'A very long session title that must truncate inside the compact Sessions table without causing horizontal page overflow';
    const session = makeSession({
      id: SESSION_ID,
      title: longTitle,
      status: 'idle',
      published_url: publishedUrl(SESSION_ID),
      updated_at: '2026-12-20T09:00:00Z',
    });
    const configs: Record<string, AdminSessionConfigState> = {
      [SESSION_ID]: configEntry({
        config: makeSessionRouteConfig({
          session_id: SESSION_ID,
          route_names: ['my-shop', 'landing'],
        }),
      }),
    };
    renderWithProviders(
      <SessionsTable
        configs={configs}
        sessions={[session]}
        visibleColumns={[
          'session',
          'status',
          'published',
          'routes',
          'updated',
          'actions',
        ]}
      />,
    );

    const table = sessionsTable();
    expect(table.tagName).toBe('TABLE');
    expect(table.querySelector('caption')).toHaveTextContent(
      'Retained sessions',
    );
    expect(table.querySelector('thead')).not.toBeNull();
    expect(table.querySelector('tbody')).not.toBeNull();
    expect(table.querySelectorAll('th[scope="col"]')).toHaveLength(6);
    expect(sessionHeaders()).toEqual(DEFAULT_HEADERS);
    expect(
      within(table).queryByRole('columnheader', { name: 'Created' }),
    ).not.toBeInTheDocument();
    expect(
      within(table).queryByRole('columnheader', { name: 'Last error' }),
    ).not.toBeInTheDocument();

    const thead = table.querySelector('thead');
    expect(thead?.className).toContain('sticky');
    expect(thead?.className).toContain('top-0');
    const scrollContainer = table.closest('[data-admin-sessions-scroll]');
    expect(scrollContainer).not.toBeNull();
    if (!scrollContainer) throw new Error('Missing sessions scroll container');
    expect(scrollContainer.className).toContain('overflow-auto');
    expect(scrollContainer.className).toContain('max-h-80');
    expect(scrollContainer.className).toContain('min-w-0');

    const row = sessionRow(SESSION_ID);
    expect(row.tagName).toBe('TR');
    expect(row.querySelectorAll('td[data-session-column]')).toHaveLength(6);
    expect(row.querySelector('td[data-session-column="created"]')).toBeNull();
    expect(
      row.querySelector('td[data-session-column="last_error"]'),
    ).toBeNull();

    const titleSpan = within(row).getByText(longTitle);
    expect(titleSpan).toHaveAttribute('title', longTitle);
    expect(titleSpan.className).toContain('truncate');
    expect(titleSpan.className).toContain('max-w-32');
    const shortId = within(row).getByText('11111111…');
    expect(shortId.tagName).toBe('CODE');
    expect(shortId).toHaveAttribute('title', SESSION_ID);
    expect(within(row).getByText(`Full session ID: ${SESSION_ID}`)).toHaveClass(
      'sr-only',
    );
    expect(within(row).getByText('Idle')).toBeInTheDocument();
    expect(
      within(row).getByRole('link', {
        name: new RegExp(`Open published site for ${longTitle}`),
      }),
    ).toHaveAttribute('href', publishedUrl(SESSION_ID));
    expect(within(row).getByText('2 custom routes')).toBeInTheDocument();
    expect(within(row).getByText('/p/my-shop/')).toHaveAttribute(
      'title',
      '/p/my-shop/',
    );
    expect(within(row).getByText('/p/landing/')).toHaveAttribute(
      'title',
      '/p/landing/',
    );
    const updatedCell = within(row).getByText('Dec 20, 2026, 9:00 AM UTC');
    expect(updatedCell.closest('td')).toHaveClass('tabular-nums');
    expect(
      within(row).getByRole('link', {
        name: `Manage routes for ${longTitle}`,
      }),
    ).toHaveAttribute('href', `/admin/sessions/${SESSION_ID}`);
  });

  test('Should render every session status with the existing badge labels', () => {
    const sessions = SessionStatuses.map((status, index) =>
      makeSession({
        id: index === 0 ? SESSION_ID : `session-${status}`,
        title: `Status ${status}`,
        status,
      }),
    );
    renderWithProviders(
      <SessionsTable
        configs={{}}
        sessions={sessions}
        visibleColumns={['session', 'status', 'actions']}
      />,
    );
    const expectedLabels: Record<(typeof SessionStatuses)[number], string> = {
      idle: 'Idle',
      queued: 'Queued',
      generating: 'Generating',
      awaiting_plan: 'Plan ready',
      publishing: 'Publishing',
      failed: 'Failed',
      deleting: 'Deleting',
      delete_ready: 'Ready to delete',
      delete_failed: 'Delete failed',
    };
    for (const status of SessionStatuses) {
      const row = sessionRow(
        status === 'idle' ? SESSION_ID : `session-${status}`,
      );
      const badge = within(row)
        .getByText(expectedLabels[status])
        .closest('[data-status]');
      expect(badge).toHaveAttribute('data-status', status);
    }
    expect(sessionHeaders()).toEqual(['Session', 'Status', 'Manage']);
  });

  test('Should render safe published links, long URL truncation and Not published fallbacks', () => {
    const longUrl = `https://atoms.treezh.com/p/${'very-long-published-site-path-'.repeat(4)}${SESSION_ID}/`;
    const longSession = makeSession({
      id: SESSION_ID,
      title: 'Long published app',
      published_url: longUrl,
    });
    const unsafeSessions = [
      makeSession({
        id: OTHER_SESSION_ID,
        title: 'Unsafe published app',
        published_url: 'javascript:alert(1)',
      }),
      makeSession({
        id: 'empty-published',
        title: 'Empty published app',
        published_url: '',
      }),
      makeSession({
        id: 'data-published',
        title: 'Data published app',
        published_url: 'data:text/html,<h1>x</h1>',
      }),
    ];
    renderWithProviders(
      <SessionsTable
        configs={{}}
        sessions={[longSession, ...unsafeSessions]}
        visibleColumns={['session', 'published', 'actions']}
      />,
    );

    const longRow = sessionRow(SESSION_ID);
    const longLink = within(longRow).getByRole('link', {
      name: new RegExp(
        `Open published site for Long published app \\(opens in a new tab\\): ${longUrl.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`,
      ),
    });
    expect(longLink).toHaveAttribute('href', longUrl);
    expect(longLink).toHaveAttribute('target', '_blank');
    expect(longLink).toHaveAttribute('rel', 'noopener noreferrer');
    expect(longLink).toHaveAttribute('title', longUrl);
    const urlSpan = within(longLink).getByText(longUrl);
    expect(urlSpan.className).toContain('truncate');
    expect(longLink.querySelector('svg')).toHaveAttribute(
      'aria-hidden',
      'true',
    );

    for (const session of unsafeSessions) {
      const row = sessionRow(session.id);
      expect(within(row).getByText('Not published')).toBeInTheDocument();
      expect(
        within(row).queryByRole('link', { name: /Open published site/ }),
      ).not.toBeInTheDocument();
    }
  });

  test('Should render all custom route configuration states per row', () => {
    const sessions = [
      makeSession({ id: 'routes-loading', title: 'Routes loading' }),
      makeSession({ id: 'routes-load-error', title: 'Routes load error' }),
      makeSession({ id: 'routes-unavailable', title: 'Routes unavailable' }),
      makeSession({ id: 'routes-zero', title: 'Routes zero' }),
      makeSession({ id: 'routes-one', title: 'Routes one' }),
      makeSession({ id: 'routes-aliases', title: 'Routes aliases' }),
      makeSession({
        id: 'routes-refresh-error',
        title: 'Routes refresh error',
      }),
    ];
    const longAlias = `very-long-custom-route-alias-${'segment-'.repeat(6)}end`;
    const configs: Record<string, AdminSessionConfigState> = {
      'routes-loading': { config: null, loading: true, error: null },
      'routes-load-error': {
        config: null,
        loading: false,
        error: 'Could not fetch',
      },
      'routes-unavailable': { config: null, loading: false, error: null },
      'routes-zero': configEntry({
        config: makeSessionRouteConfig({
          session_id: 'routes-zero',
          route_names: [],
        }),
      }),
      'routes-one': configEntry({
        config: makeSessionRouteConfig({
          session_id: 'routes-one',
          route_names: ['only-route'],
        }),
      }),
      'routes-aliases': configEntry({
        config: makeSessionRouteConfig({
          session_id: 'routes-aliases',
          route_names: ['my-shop', longAlias],
        }),
      }),
      'routes-refresh-error': configEntry({
        config: makeSessionRouteConfig({
          session_id: 'routes-refresh-error',
          route_names: ['stale-route'],
        }),
        error: 'Refresh failed',
      }),
    };
    renderWithProviders(
      <SessionsTable
        configs={configs}
        sessions={sessions}
        visibleColumns={['session', 'routes', 'actions']}
      />,
    );

    expect(
      within(sessionRow('routes-loading')).getByText('Loading custom routes…'),
    ).toBeInTheDocument();
    expect(
      within(sessionRow('routes-load-error')).getByText(
        'Could not load custom routes.',
      ),
    ).toBeInTheDocument();
    expect(
      within(sessionRow('routes-unavailable')).getByText(
        'Custom routes unavailable.',
      ),
    ).toBeInTheDocument();
    expect(
      within(sessionRow('routes-zero')).getByText('0 custom routes'),
    ).toBeInTheDocument();
    expect(
      within(sessionRow('routes-one')).getByText('1 custom route'),
    ).toBeInTheDocument();
    expect(
      within(sessionRow('routes-one')).getByText('/p/only-route/'),
    ).toBeInTheDocument();

    const aliasesRow = sessionRow('routes-aliases');
    expect(within(aliasesRow).getByText('2 custom routes')).toBeInTheDocument();
    expect(within(aliasesRow).getByText('/p/my-shop/')).toBeInTheDocument();
    const longAliasCode = within(aliasesRow).getByText(`/p/${longAlias}/`);
    expect(longAliasCode).toHaveAttribute('title', `/p/${longAlias}/`);
    expect(longAliasCode.className).toContain('truncate');
    expect(longAliasCode.className).toContain('max-w-24');
    expect(
      within(aliasesRow).getByRole('list', {
        name: 'Custom route aliases for Routes aliases',
      }),
    ).toBeInTheDocument();

    const refreshRow = sessionRow('routes-refresh-error');
    expect(within(refreshRow).getByText('1 custom route')).toBeInTheDocument();
    expect(within(refreshRow).getByText('/p/stale-route/')).toBeInTheDocument();
    expect(
      within(refreshRow).getByText('Could not refresh custom routes.'),
    ).toBeInTheDocument();
  });

  test('Should show optional Created and Last error columns only when visible', async () => {
    const longError = `A very long last error message ${'that must truncate '.repeat(10)}end`;
    const session = makeSession({
      id: SESSION_ID,
      title: 'Optional columns session',
      created_at: '2026-12-18T12:00:00Z',
      updated_at: '2026-12-20T09:00:00Z',
      last_error: longError,
    });
    const emptyErrorSession = makeSession({
      id: OTHER_SESSION_ID,
      title: 'Empty error session',
      last_error: '   ',
    });
    const hiddenView = renderWithProviders(
      <SessionsTable
        configs={{}}
        sessions={[session, emptyErrorSession]}
        visibleColumns={['session', 'updated', 'actions']}
      />,
    );
    expect(sessionHeaders()).toEqual(['Session', 'Updated', 'Manage']);
    expect(
      document.querySelector('td[data-session-column="created"]'),
    ).toBeNull();
    expect(
      document.querySelector('td[data-session-column="last_error"]'),
    ).toBeNull();
    hiddenView.unmount();

    renderWithProviders(
      <SessionsTable
        configs={{}}
        sessions={[session, emptyErrorSession]}
        visibleColumns={[
          'session',
          'updated',
          'created',
          'last_error',
          'actions',
        ]}
      />,
    );
    expect(sessionHeaders()).toEqual([
      'Session',
      'Updated',
      'Created',
      'Last error',
      'Manage',
    ]);
    const row = sessionRow(SESSION_ID);
    const createdCell = within(row).getByText('Dec 18, 2026, 12:00 PM UTC');
    expect(createdCell.closest('td')).toHaveClass('tabular-nums');
    expect(
      within(row).getByText('Dec 20, 2026, 9:00 AM UTC').closest('td'),
    ).toHaveClass('tabular-nums');

    const errorSpan = within(row).getByText(longError);
    expect(errorSpan).toHaveAttribute('title', longError);
    expect(errorSpan).toHaveAttribute('tabindex', '0');
    expect(errorSpan.className).toContain('truncate');
    expect(errorSpan.className).toContain('max-w-60');
    await act(async () => {
      errorSpan.focus();
    });
    expect(errorSpan).toHaveFocus();
    const tooltip = await screen.findByRole('tooltip');
    expect(tooltip).toHaveTextContent(longError);
    fireEvent.blur(errorSpan);
    await waitFor(() =>
      expect(screen.queryByRole('tooltip')).not.toBeInTheDocument(),
    );

    const emptyRow = sessionRow(OTHER_SESSION_ID);
    const placeholder = within(emptyRow).getByText('—');
    expect(placeholder.parentElement?.className).toContain(
      'text-muted-foreground',
    );
    expect(within(emptyRow).getByText('No last error')).toHaveClass('sr-only');
  });

  test('Should keep locked columns rendered regardless of selection and encode Manage links', () => {
    const session = makeSession({
      id: 'session/id with spaces',
      title: 'Locked columns app',
    });
    const view = renderWithProviders(
      <SessionsTable
        configs={{}}
        sessions={[session]}
        visibleColumns={['status', 'status']}
      />,
    );
    expect(sessionHeaders()).toEqual(['Session', 'Status', 'Manage']);
    const row = sessionRow('session/id with spaces');
    expect(
      within(row).getByRole('link', {
        name: 'Manage routes for Locked columns app',
      }),
    ).toHaveAttribute('href', '/admin/sessions/session%2Fid%20with%20spaces');
    view.unmount();

    renderWithProviders(
      <SessionsTable
        configs={{}}
        sessions={[session]}
        visibleColumns={['session', 'actions']}
      />,
    );
    expect(sessionHeaders()).toEqual(['Session', 'Manage']);
  });
});
