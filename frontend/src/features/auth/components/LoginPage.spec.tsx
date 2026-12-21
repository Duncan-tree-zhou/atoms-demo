import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { configureMockAuth, MOCK_FIXTURE_PASSWORD } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import { authLoginUrl, authMeUrl, worker } from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

beforeEach(async () => {
  await page.viewport(1280, 800);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

function fillCredentials(username: string, password: string) {
  return async (user: ReturnType<typeof userEvent.setup>) => {
    await user.type(screen.getByLabelText('Username'), username);
    await user.type(screen.getByLabelText('Password'), password);
  };
}

const SLOGAN = '好想法，值得一个真实的地址。';
const ENGLISH_COUNTER_LINE = 'Every idea deserves a real address.';
const SUPPORTING_COPY =
  '和 Aether 聊聊你想做的东西，它会一步步帮你把它变成可以访问的网站。';

describe('Login page', () => {
  test('Should render the minimal Aether entry hero with exact copy, brand lockup, one h1 and a labeled sign-in region', () => {
    renderRoutes(createRoutes, { route: '/login', auth: 'unauthenticated' });

    expect(document.title).toBe('Sign in | Aether');
    expect(screen.getByRole('main')).toBeVisible();

    const h1s = screen.getAllByRole('heading', { level: 1 });
    expect(h1s).toHaveLength(1);
    const slogan = screen.getByRole('heading', { level: 1, name: SLOGAN });
    expect(slogan).toBeVisible();
    expect(slogan.textContent).toBe(SLOGAN);
    expect(slogan).toHaveAttribute('lang', 'zh-Hans');

    const counterLine = screen.getByText(ENGLISH_COUNTER_LINE);
    expect(counterLine).toBeVisible();
    const supportingCopy = screen.getByText(SUPPORTING_COPY);
    expect(supportingCopy).toBeVisible();
    expect(supportingCopy).toHaveAttribute('lang', 'zh-Hans');

    const wordmark = screen.getByText('Aether', { selector: 'span' });
    expect(wordmark).toBeVisible();
    expect(screen.getAllByText('Aether', { selector: 'span' })).toHaveLength(1);
    const lockup = wordmark.parentElement;
    expect(lockup).not.toBeNull();
    const mark = lockup?.querySelector('svg');
    expect(mark).not.toBeNull();
    expect(mark).toHaveAttribute('aria-hidden', 'true');

    const capabilities = screen.getByRole('list', {
      name: 'Aether capabilities',
    });
    expect(
      within(capabilities)
        .getAllByRole('listitem')
        .map((item) => item.textContent),
    ).toEqual(['Plan first', 'Sandboxed agent', 'Publish in a click']);

    const signInHeading = screen.getByRole('heading', {
      level: 2,
      name: 'Sign in to Aether',
    });
    expect(signInHeading).toBeVisible();
    expect(screen.getAllByRole('heading', { level: 2 })).toHaveLength(1);
    const signInRegion = screen.getByRole('region', {
      name: 'Sign in to Aether',
    });
    expect(signInRegion).toBeVisible();
    expect(signInRegion).toHaveAttribute('aria-labelledby', signInHeading.id);
    const descriptionId = signInRegion.getAttribute('aria-describedby');
    expect(descriptionId).toBeTruthy();
    expect(document.getElementById(descriptionId ?? '')?.textContent).toBe(
      'Use your Aether account to open the console.',
    );

    const username = screen.getByLabelText('Username');
    expect(username).toBeVisible();
    expect(username).toHaveAttribute('type', 'text');
    expect(username).toHaveAttribute('name', 'username');
    expect(username).toHaveAttribute('autocomplete', 'username');
    expect(username).toHaveAttribute('autocapitalize', 'none');
    expect(username).toHaveAttribute('spellcheck', 'false');
    expect(username).toHaveAttribute('required');
    expect(username).not.toHaveAttribute('placeholder');
    expect(username).toBeEnabled();

    const password = screen.getByLabelText('Password');
    expect(password).toBeVisible();
    expect(password).toHaveAttribute('type', 'password');
    expect(password).toHaveAttribute('name', 'password');
    expect(password).toHaveAttribute('autocomplete', 'current-password');
    expect(password).toHaveAttribute('required');
    expect(password).not.toHaveAttribute('placeholder');
    expect(password).toBeEnabled();
    expect(username.id).not.toBe(password.id);

    const submit = screen.getByRole('button', { name: 'Sign in' });
    expect(submit).toBeVisible();
    expect(submit).toBeEnabled();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: 'Build a site with Aether' }),
    ).not.toBeInTheDocument();
  });

  test('Should support keyboard focus order and submit with Enter, then open the console with username and Sign out', async () => {
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });

    const username = screen.getByLabelText('Username');
    const password = screen.getByLabelText('Password');
    const submit = screen.getByRole('button', { name: 'Sign in' });
    const unfocusedUsername = {
      border: getComputedStyle(username).borderColor,
      shadow: getComputedStyle(username).boxShadow,
    };

    await user.tab();
    expect(username).toHaveFocus();
    expect(username.className).toContain('focus-visible:ring-3');
    const focusedUsername = getComputedStyle(username);
    expect(focusedUsername.borderColor).not.toBe(unfocusedUsername.border);
    expect(focusedUsername.boxShadow).not.toBe(unfocusedUsername.shadow);
    await user.tab();
    expect(password).toHaveFocus();
    expect(password.className).toContain('focus-visible:ring-3');
    await user.tab();
    expect(submit).toHaveFocus();
    expect(submit.className).toContain('focus-visible:ring');

    await user.type(username, 'fixture-user');
    await user.type(password, `${MOCK_FIXTURE_PASSWORD}{Enter}`);

    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
    expect(router.state.historyAction).toBe('REPLACE');
    const sidebar = screen.getByRole('complementary', {
      name: 'Session sidebar',
    });
    expect(within(sidebar).getByText('fixture-user')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Sign out' }),
    ).toBeInTheDocument();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    expect(router.state.location.search).not.toContain('fixture-user');
  });

  test('Should POST JSON credentials with same-origin fetch and never put them in the URL or headers', async () => {
    let capturedUrl = '';
    let capturedBody: unknown = null;
    let capturedAuthorization: string | null = null;
    let capturedCredentials: RequestCredentials | null = null;
    worker.use(
      http.post(authLoginUrl, async ({ request }) => {
        capturedUrl = request.url;
        capturedBody = await request.json();
        capturedAuthorization = request.headers.get('authorization');
        capturedCredentials = request.credentials;
        return HttpResponse.json({ user: { username: 'fixture-user' } });
      }),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    const parsed = new URL(capturedUrl);
    expect(parsed.pathname).toBe('/api/auth/login');
    expect(parsed.search).toBe('');
    expect(capturedUrl).not.toContain('fixture-user');
    expect(capturedBody).toEqual({
      username: 'fixture-user',
      password: MOCK_FIXTURE_PASSWORD,
    });
    expect(capturedAuthorization).toBeNull();
    expect(capturedCredentials).toBe('same-origin');
    expect(router.state.location.search).toBe('');
  });

  test('Should disable inputs and show a busy button while signing in', async () => {
    let releaseLogin: (() => void) | undefined;
    worker.use(
      http.post(authLoginUrl, async () => {
        await new Promise<void>((resolve) => {
          releaseLogin = resolve;
        });
        return HttpResponse.json({ user: { username: 'fixture-user' } });
      }),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    const pending = await screen.findByRole('button', {
      name: /Signing in/,
    });
    expect(pending).toBeDisabled();
    expect(pending).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByLabelText('Username')).toBeDisabled();
    expect(screen.getByLabelText('Password')).toBeDisabled();
    const form = screen.getByLabelText('Username').closest('form');
    expect(form).not.toBeNull();
    expect(form).toHaveAttribute('aria-busy', 'true');

    await waitFor(() => expect(releaseLogin).toBeDefined());
    await act(async () => {
      releaseLogin?.();
    });
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
  });

  test('Should show the exact generic invalid-credentials error without echoing credentials and clear it on edit', async () => {
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('ghost-user', 'super-secret-pw')(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe('Invalid username or password.');
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(alert.textContent).not.toContain('ghost-user');
    expect(alert.textContent).not.toContain('super-secret-pw');
    expect(document.body.textContent).not.toContain('ghost-user');
    expect(document.body.textContent).not.toContain('super-secret-pw');
    expect(router.state.location.pathname).toBe('/login');
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled();
    expect(screen.getByLabelText('Username')).toBeEnabled();
    expect(screen.getByLabelText('Password')).toBeEnabled();

    // Editing clears the stale error; retrying with the correct password works.
    const password = screen.getByLabelText('Password');
    await user.clear(password);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    await user.type(password, MOCK_FIXTURE_PASSWORD);
    const username = screen.getByLabelText('Username');
    await user.clear(username);
    await user.type(username, 'fixture-user{Enter}');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
  });

  test('Should map 429, 503, 500, 400 and network errors to clear retryable messages', async () => {
    const cases = [
      {
        name: '429 rate_limited',
        handler: () =>
          HttpResponse.json(
            { error: { code: 'rate_limited', message: 'rate_limited raw' } },
            { status: 429, headers: { 'Retry-After': '30' } },
          ),
        expected:
          /Too many sign-in attempts\. Please wait 30 seconds and try again\./,
        raw: 'rate_limited',
      },
      {
        name: '503 service_unavailable',
        handler: () =>
          HttpResponse.json(
            {
              error: {
                code: 'service_unavailable',
                message: 'service_unavailable raw',
              },
            },
            { status: 503 },
          ),
        expected: /Sign in is temporarily unavailable\. Please try again\./,
        raw: 'service_unavailable',
      },
      {
        name: '500 internal_error',
        handler: () =>
          HttpResponse.json(
            {
              error: { code: 'internal_error', message: 'internal_error raw' },
            },
            { status: 500 },
          ),
        expected: /Sign in is temporarily unavailable\. Please try again\./,
        raw: 'internal_error',
      },
      {
        name: '400 invalid_request',
        handler: () =>
          HttpResponse.json(
            {
              error: {
                code: 'invalid_request',
                message: 'invalid_request raw',
              },
            },
            { status: 400 },
          ),
        expected: /sign-in request was not valid/i,
        raw: 'invalid_request',
      },
      {
        name: 'network failure',
        handler: () => HttpResponse.error(),
        expected:
          /Could not reach the server\. Check your connection and try again\./,
        raw: 'network_error',
      },
    ];

    for (const scenario of cases) {
      worker.resetHandlers();
      worker.use(http.post(authLoginUrl, scenario.handler));
      const user = userEvent.setup();
      const view = renderRoutes(createRoutes, {
        route: '/login',
        auth: 'unauthenticated',
      });
      await fillCredentials('fixture-user', 'wrong-password')(user);
      await user.click(screen.getByRole('button', { name: 'Sign in' }));

      const alert = await screen.findByRole('alert');
      expect(alert.textContent, scenario.name).toMatch(scenario.expected);
      expect(alert.textContent, scenario.name).not.toContain(scenario.raw);
      expect(alert.textContent, scenario.name).not.toContain('wrong-password');
      expect(screen.getAllByRole('alert'), scenario.name).toHaveLength(1);
      expect(view.router.state.location.pathname, scenario.name).toBe('/login');
      expect(
        screen.getByRole('button', { name: 'Sign in' }),
        scenario.name,
      ).toBeEnabled();
      expect(screen.getByLabelText('Username'), scenario.name).toBeEnabled();
      expect(screen.getByLabelText('Password'), scenario.name).toBeEnabled();
      view.unmount();
    }
  });

  test('Should support configurable mock login failures and recover after reset', async () => {
    configureMockAuth({ loginFailure: 'rate_limited', retryAfterSeconds: 12 });
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(
      /Too many sign-in attempts\. Please wait 12 seconds and try again\./,
    );
    expect(router.state.location.pathname).toBe('/login');

    configureMockAuth({ loginFailure: 'none' });
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
  });

  test('Should navigate to a safe next path with replace after login and fall back on unsafe next', async () => {
    const user = userEvent.setup();
    const safe = renderRoutes(createRoutes, {
      route: '/login?next=%2Fsessions%2Fabc%3Ftab%3Ddata',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() =>
      expect(safe.router.state.location.pathname).toBe('/sessions/abc'),
    );
    expect(safe.router.state.location.search).toBe('?tab=data');
    expect(safe.router.state.historyAction).toBe('REPLACE');
    expect(
      await screen.findByRole('heading', { name: /page not found/i }),
    ).toBeInTheDocument();
    safe.unmount();

    worker.resetHandlers();
    const unsafe = renderRoutes(createRoutes, {
      route: '/login?next=https%3A%2F%2Fevil.com',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() =>
      expect(unsafe.router.state.location.pathname).toBe('/'),
    );
    expect(unsafe.router.state.location.search).toBe('');
    expect(unsafe.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
  });

  test('Should redirect an already authenticated user opening /login to / or safe next with replace and no form flash', async () => {
    const root = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'authenticated',
    });
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: 'Sign in to Aether' }),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(root.router.state.location.pathname).toBe('/'));
    expect(root.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    root.unmount();

    const safe = renderRoutes(createRoutes, {
      route: '/login?next=%2Fsessions%2Fabc%3Ftab%3Ddata',
      auth: 'authenticated',
    });
    await waitFor(() =>
      expect(safe.router.state.location.pathname).toBe('/sessions/abc'),
    );
    expect(safe.router.state.location.search).toBe('?tab=data');
    expect(safe.router.state.historyAction).toBe('REPLACE');
    safe.unmount();

    const unsafe = renderRoutes(createRoutes, {
      route: '/login?next=%2F%2Fevil.com',
      auth: 'authenticated',
    });
    await waitFor(() =>
      expect(unsafe.router.state.location.pathname).toBe('/'),
    );
    expect(unsafe.router.state.location.search).toBe('');
    expect(unsafe.router.state.historyAction).toBe('REPLACE');
  });

  test('Should ignore self-referential /login next values for authenticated redirects and after login', async () => {
    const user = userEvent.setup();
    const authenticated = renderRoutes(createRoutes, {
      route: '/login?next=%2Flogin',
      auth: 'authenticated',
    });
    await waitFor(() =>
      expect(authenticated.router.state.location.pathname).toBe('/'),
    );
    expect(authenticated.router.state.location.search).toBe('');
    expect(authenticated.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    authenticated.unmount();

    const afterLogin = renderRoutes(createRoutes, {
      route: '/login?next=%2Flogin%3Fnext%3D%2Fsessions%2Fabc',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() =>
      expect(afterLogin.router.state.location.pathname).toBe('/'),
    );
    expect(afterLogin.router.state.location.search).toBe('');
    expect(afterLogin.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
  });

  test('Should show an auth-checking state while /me resolves on /login, then redirect or show the form', async () => {
    let releaseMe: (() => void) | undefined;
    worker.use(
      http.get(authMeUrl, async () => {
        await new Promise<void>((resolve) => {
          releaseMe = resolve;
        });
        return HttpResponse.json({ user: { username: 'fixture-user' } });
      }),
    );
    const authenticated = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'boot',
    });
    expect(screen.getByRole('status')).toHaveTextContent(
      'Checking your session…',
    );
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: 'Sign in to Aether' }),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(releaseMe).toBeDefined());
    await act(async () => {
      releaseMe?.();
    });
    await waitFor(() =>
      expect(authenticated.router.state.location.pathname).toBe('/'),
    );
    expect(authenticated.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    authenticated.unmount();

    worker.resetHandlers();
    configureMockAuth({ user: null });
    const unauthenticated = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'boot',
    });
    expect(screen.getByRole('status')).toHaveTextContent(
      'Checking your session…',
    );
    expect(
      await screen.findByRole('heading', { name: 'Sign in to Aether' }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('Username')).toBeVisible();
    expect(unauthenticated.router.state.location.pathname).toBe('/login');
  });

  test('Should compose the hero and sign-in card as two columns at 1280x900 without page overflow', async () => {
    await page.viewport(1280, 900);
    renderRoutes(createRoutes, { route: '/login', auth: 'unauthenticated' });

    const hero = document.querySelector<HTMLElement>('[data-login-hero]');
    const card = document.querySelector<HTMLElement>('[data-login-card]');
    expect(hero).not.toBeNull();
    expect(card).not.toBeNull();
    if (!hero || !card) throw new Error('Login layout markers missing');

    // DOM order keeps hero before the sign-in card on every viewport.
    expect(
      hero.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();

    const heroRect = hero.getBoundingClientRect();
    const cardRect = card.getBoundingClientRect();
    expect(heroRect.width).toBeGreaterThan(cardRect.width);
    expect(cardRect.left).toBeGreaterThanOrEqual(heroRect.right);
    expect(cardRect.right).toBeLessThanOrEqual(1280 - 48);
    expect(heroRect.left).toBeGreaterThanOrEqual(48);
    expect(cardRect.width).toBeLessThanOrEqual(392 + 1);
    expect(cardRect.width).toBeGreaterThanOrEqual(352 - 1);
    const heroCenter = (heroRect.top + heroRect.bottom) / 2;
    const cardCenter = (cardRect.top + cardRect.bottom) / 2;
    expect(Math.abs(heroCenter - cardCenter)).toBeLessThan(16);

    const doc = document.documentElement;
    expect(doc.scrollWidth).toBeLessThanOrEqual(doc.clientWidth + 1);
    expect(doc.scrollHeight).toBeLessThanOrEqual(window.innerHeight + 1);
    expect(window.scrollY).toBe(0);
  });

  test('Should stack the hero above the sign-in card at 390x844 with touch targets, no horizontal overflow and no blank scroll area', async () => {
    await page.viewport(390, 844);
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/login', auth: 'unauthenticated' });

    const hero = document.querySelector<HTMLElement>('[data-login-hero]');
    const card = document.querySelector<HTMLElement>('[data-login-card]');
    expect(hero).not.toBeNull();
    expect(card).not.toBeNull();
    if (!hero || !card) throw new Error('Login layout markers missing');

    const heroRect = hero.getBoundingClientRect();
    const cardRect = card.getBoundingClientRect();
    expect(cardRect.top).toBeGreaterThanOrEqual(heroRect.bottom);
    expect(heroRect.left).toBeGreaterThanOrEqual(0);
    expect(cardRect.left).toBeGreaterThanOrEqual(0);
    expect(cardRect.right).toBeLessThanOrEqual(390);

    for (const element of [
      screen.getByRole('heading', { level: 1, name: SLOGAN }),
      screen.getByText(ENGLISH_COUNTER_LINE),
      screen.getByText(SUPPORTING_COPY),
      screen.getByText('Aether', { selector: 'span' }),
    ]) {
      expect(element).toBeVisible();
      const rect = element.getBoundingClientRect();
      expect(rect.left).toBeGreaterThanOrEqual(0);
      expect(rect.right).toBeLessThanOrEqual(390);
      expect(element.scrollWidth).toBeLessThanOrEqual(element.clientWidth + 1);
    }

    const username = screen.getByLabelText('Username');
    const password = screen.getByLabelText('Password');
    const submit = screen.getByRole('button', { name: 'Sign in' });
    expect(username.getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
    expect(password.getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
    expect(submit.getBoundingClientRect().height).toBeGreaterThanOrEqual(44);
    expect(submit).toBeVisible();

    const doc = document.documentElement;
    const main = screen.getByRole('main');
    const expectNoOverflowOrBlankScroll = () => {
      expect(doc.scrollWidth).toBeLessThanOrEqual(doc.clientWidth + 1);
      expect(main.scrollWidth).toBeLessThanOrEqual(main.clientWidth + 1);
      // The page may scroll naturally when content is taller than the
      // viewport, but the document must end at the app shell (#156).
      expect(doc.scrollHeight).toBeLessThanOrEqual(
        Math.max(
          window.innerHeight,
          Math.ceil(main.getBoundingClientRect().height),
        ) + 1,
      );
      expect(window.scrollY).toBe(0);
    };

    expect(getComputedStyle(doc).overscrollBehaviorY).toBe('none');
    expect(getComputedStyle(main).position).toBe('relative');
    expectNoOverflowOrBlankScroll();
    window.scrollTo(0, doc.scrollHeight);
    expect(window.scrollY).toBeLessThanOrEqual(
      Math.max(0, doc.scrollHeight - window.innerHeight) + 1,
    );
    window.scrollTo(0, 0);

    await fillCredentials('ghost-user', 'wrong-password')(user);
    await user.click(submit);
    expect(await screen.findByRole('alert')).toBeVisible();
    expect(cardRect.bottom).toBeLessThanOrEqual(doc.scrollHeight + 1);
    expectNoOverflowOrBlankScroll();
  });
});
