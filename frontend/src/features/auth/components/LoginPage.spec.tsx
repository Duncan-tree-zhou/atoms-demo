import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { configureMockAuth, MOCK_FIXTURE_PASSWORD } from '@/mocks/handlers';
import { createRoutes } from '@/routes';
import {
  authLoginUrl,
  authMeUrl,
  MOCK_FIXTURE_USER,
  worker,
} from '@/test/console-test-utils';
import { renderRoutes } from '@/test/render';

const LOCALE_KEY = 'atoms.login.locale.v1';
const HAN_PATTERN = /[\u3400-\u9fff]/;

beforeEach(async () => {
  localStorage.clear();
  document.documentElement.lang = 'en';
  document.title = 'Aether';
  await page.viewport(1280, 800);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

function fillCredentials(username: string, password: string) {
  return async (user: ReturnType<typeof userEvent.setup>) => {
    await user.type(screen.getByLabelText(/^(Username|用户名)$/), username);
    await user.type(screen.getByLabelText(/^(Password|密码)$/), password);
  };
}

function submitButton() {
  return screen.getByRole('button', { name: /^(Sign in|登录)$/ });
}

function localeButtons() {
  const toggle = document.querySelector<HTMLElement>(
    '[data-login-locale-toggle]',
  );
  if (!toggle) throw new Error('Login locale toggle missing');
  const buttons = within(toggle).getAllByRole('button');
  const [zhButton, enButton] = buttons;
  if (!zhButton || !enButton) throw new Error('Locale buttons missing');
  return { toggle, zhButton, enButton };
}

function collectAccessibleStrings(root: HTMLElement): string[] {
  const values: string[] = [root.textContent ?? '', document.title];
  for (const element of root.querySelectorAll('*')) {
    for (const attribute of [
      'aria-label',
      'title',
      'placeholder',
      'alt',
      'lang',
    ]) {
      const value = element.getAttribute(attribute);
      if (value) values.push(value);
    }
  }
  for (const title of document.querySelectorAll('title')) {
    if (title.textContent) values.push(title.textContent);
  }
  return values;
}

function expectNoChineseInEnglishMode() {
  for (const value of collectAccessibleStrings(document.body)) {
    expect(value, value).not.toMatch(HAN_PATTERN);
  }
}

function textLineMetrics(
  element: HTMLElement,
): { top: number; width: number }[] {
  const rects: { top: number; width: number }[] = [];
  const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const range = document.createRange();
    range.selectNodeContents(node);
    for (const rect of Array.from(range.getClientRects())) {
      if (rect.width > 0 && rect.height > 0) {
        rects.push({ top: Math.round(rect.top), width: rect.width });
      }
    }
  }
  rects.sort((a, b) => a.top - b.top);
  const lines: { top: number; width: number }[] = [];
  for (const rect of rects) {
    const existing = lines.find((line) => Math.abs(line.top - rect.top) <= 2);
    if (existing) existing.width = Math.max(existing.width, rect.width);
    else lines.push({ ...rect });
  }
  return lines;
}

function expectNoHorizontalOverflow() {
  const doc = document.documentElement;
  const main = screen.getByRole('main');
  expect(doc.scrollWidth).toBeLessThanOrEqual(doc.clientWidth + 1);
  expect(main.scrollWidth).toBeLessThanOrEqual(main.clientWidth + 1);
}

function expectInsideViewport(element: HTMLElement, width: number) {
  const rect = element.getBoundingClientRect();
  expect(rect.left).toBeGreaterThanOrEqual(-0.5);
  expect(rect.right).toBeLessThanOrEqual(width + 0.5);
  expect(element.scrollWidth).toBeLessThanOrEqual(element.clientWidth + 1);
}

const SLOGAN = '好想法，值得一个真实的地址。';
const ENGLISH_COUNTER_LINE = 'Every idea deserves a real address.';
const SUPPORTING_COPY =
  '和 Aether 聊聊你想做的东西，它会一步步帮你把它变成可以访问的网站。';
const SUPPORTING_COPY_EN =
  'Tell Aether what you want to build — it will guide you, step by step, into a website the world can visit.';

describe('Login page', () => {
  test('Should default to Chinese with exact copy, brand lockup, accessible locale toggle, one h1 and a labeled sign-in region', () => {
    renderRoutes(createRoutes, { route: '/login', auth: 'unauthenticated' });

    expect(document.title).toBe('登录 | Aether');
    expect(document.documentElement.lang).toBe('zh-Hans');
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

    const toggleGroup = screen.getByRole('group', { name: '切换语言' });
    expect(toggleGroup).toBeVisible();
    expect(
      wordmark.compareDocumentPosition(toggleGroup) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    const { zhButton, enButton } = localeButtons();
    expect(zhButton).toBeVisible();
    expect(zhButton).toHaveTextContent('中文');
    expect(zhButton).toHaveAttribute('aria-pressed', 'true');
    expect(zhButton).toHaveAttribute('aria-label', '中文');
    expect(enButton).toBeVisible();
    expect(enButton).toHaveTextContent('EN');
    expect(enButton).toHaveAttribute('aria-pressed', 'false');
    expect(enButton).toHaveAttribute('aria-label', 'English');
    const wordmarkRect = wordmark.getBoundingClientRect();
    const toggleRect = localeButtons().toggle.getBoundingClientRect();
    expect(toggleRect.left).toBeGreaterThanOrEqual(wordmarkRect.right);
    expect(toggleRect.right).toBeLessThanOrEqual(1280);

    const capabilities = screen.getByRole('list', {
      name: 'Aether capabilities',
    });
    expect(
      within(capabilities)
        .getAllByRole('listitem')
        .map((item) => item.textContent),
    ).toEqual(['Plan first', 'Sandboxed agent', 'Publish in a click']);
    expect(screen.getByText('Aether · AI app builder console')).toBeVisible();

    const signInHeading = screen.getByRole('heading', {
      level: 2,
      name: '登录 Aether',
    });
    expect(signInHeading).toBeVisible();
    expect(screen.getAllByRole('heading', { level: 2 })).toHaveLength(1);
    const signInRegion = screen.getByRole('region', {
      name: '登录 Aether',
    });
    expect(signInRegion).toBeVisible();
    expect(signInRegion).toHaveAttribute('aria-labelledby', signInHeading.id);
    const descriptionId = signInRegion.getAttribute('aria-describedby');
    expect(descriptionId).toBeTruthy();
    expect(document.getElementById(descriptionId ?? '')?.textContent).toBe(
      '使用你的 Aether 账号进入控制台。',
    );

    const username = screen.getByLabelText('用户名');
    expect(username).toBeVisible();
    expect(username).toHaveAttribute('type', 'text');
    expect(username).toHaveAttribute('name', 'username');
    expect(username).toHaveAttribute('autocomplete', 'username');
    expect(username).toHaveAttribute('autocapitalize', 'none');
    expect(username).toHaveAttribute('spellcheck', 'false');
    expect(username).toHaveAttribute('required');
    expect(username).not.toHaveAttribute('placeholder');
    expect(username).toBeEnabled();

    const password = screen.getByLabelText('密码');
    expect(password).toBeVisible();
    expect(password).toHaveAttribute('type', 'password');
    expect(password).toHaveAttribute('name', 'password');
    expect(password).toHaveAttribute('autocomplete', 'current-password');
    expect(password).toHaveAttribute('required');
    expect(password).not.toHaveAttribute('placeholder');
    expect(password).toBeEnabled();
    expect(username.id).not.toBe(password.id);

    const submit = submitButton();
    expect(submit).toBeVisible();
    expect(submit).toHaveTextContent('登录');
    expect(submit).toBeEnabled();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('complementary', { name: 'Session sidebar' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: 'Build a site with Aether' }),
    ).not.toBeInTheDocument();
    expect(localStorage.getItem(LOCALE_KEY)).toBeNull();
  });

  test('Should switch every login string, visible error, aria label and document metadata between Chinese and English', async () => {
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/login', auth: 'unauthenticated' });

    await fillCredentials('ghost-user', 'wrong-password')(user);
    await user.click(submitButton());
    expect((await screen.findByRole('alert')).textContent).toBe(
      '用户名或密码无效。',
    );

    await user.click(localeButtons().enButton);

    expect(localStorage.getItem(LOCALE_KEY)).toBe('en');
    expect(document.title).toBe('Sign in | Aether');
    expect(document.documentElement.lang).toBe('en');
    const enHeading = screen.getByRole('heading', {
      level: 1,
      name: ENGLISH_COUNTER_LINE,
    });
    expect(enHeading).toBeVisible();
    expect(enHeading.textContent).toBe(ENGLISH_COUNTER_LINE);
    expect(enHeading).not.toHaveAttribute('lang');
    expect(screen.getAllByText(ENGLISH_COUNTER_LINE)).toHaveLength(1);
    const enSupporting = screen.getByText(SUPPORTING_COPY_EN);
    expect(enSupporting).toBeVisible();
    expect(enSupporting).not.toHaveAttribute('lang');
    expect(screen.queryByText(SUPPORTING_COPY)).not.toBeInTheDocument();

    const capabilities = screen.getByRole('list', {
      name: 'Aether capabilities',
    });
    expect(
      within(capabilities)
        .getAllByRole('listitem')
        .map((item) => item.textContent),
    ).toEqual(['Plan first', 'Sandboxed agent', 'Publish in a click']);
    expect(screen.getByText('Aether · AI app builder console')).toBeVisible();
    expect(
      screen.getByRole('heading', { level: 2, name: 'Sign in to Aether' }),
    ).toBeVisible();
    expect(
      screen.getByText('Use your Aether account to open the console.'),
    ).toBeVisible();
    expect(screen.getByLabelText('Username')).toBeVisible();
    expect(screen.getByLabelText('Password')).toBeVisible();
    const submit = screen.getByRole('button', { name: 'Sign in' });
    expect(submit).toBeVisible();
    expect(submit).toHaveTextContent('Sign in');
    expect((await screen.findByRole('alert')).textContent).toBe(
      'Invalid username or password.',
    );

    const enToggle = screen.getByRole('group', { name: 'Switch language' });
    expect(enToggle).toBeVisible();
    expect(localeButtons().zhButton).toHaveTextContent('ZH');
    expect(localeButtons().zhButton).toHaveAttribute('aria-label', 'Chinese');
    expect(localeButtons().zhButton).toHaveAttribute('aria-pressed', 'false');
    expect(localeButtons().enButton).toHaveAttribute('aria-pressed', 'true');
    expect(localeButtons().enButton).toHaveAttribute('aria-label', 'English');
    expectNoChineseInEnglishMode();

    await user.click(localeButtons().zhButton);
    expect(localStorage.getItem(LOCALE_KEY)).toBe('zh');
    expect(document.title).toBe('登录 | Aether');
    expect(document.documentElement.lang).toBe('zh-Hans');
    expect(
      screen.getByRole('heading', { level: 1, name: SLOGAN }),
    ).toBeVisible();
    expect(screen.getByText(ENGLISH_COUNTER_LINE)).toBeVisible();
    expect(screen.getByText(SUPPORTING_COPY)).toBeVisible();
    expect(
      screen.getByRole('heading', { level: 2, name: '登录 Aether' }),
    ).toBeVisible();
    expect(screen.getByLabelText('用户名')).toBeVisible();
    expect(screen.getByLabelText('密码')).toBeVisible();
    expect(submitButton()).toHaveTextContent('登录');
    expect(await screen.findByRole('alert')).toHaveTextContent(
      '用户名或密码无效。',
    );
  });

  test('Should toggle localized copy during loading while keeping the request pending and disabled state', async () => {
    let releaseLogin: (() => void) | undefined;
    worker.use(
      http.post(authLoginUrl, async () => {
        await new Promise<void>((resolve) => {
          releaseLogin = resolve;
        });
        return HttpResponse.json({ user: MOCK_FIXTURE_USER });
      }),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(submitButton());

    const zhPending = await screen.findByRole('button', {
      name: /正在登录/,
    });
    expect(zhPending).toBeDisabled();
    expect(zhPending).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByLabelText('用户名')).toBeDisabled();
    expect(screen.getByLabelText('密码')).toBeDisabled();

    await user.click(localeButtons().enButton);
    const enPending = screen.getByRole('button', { name: /Signing in/ });
    expect(enPending).toHaveTextContent('Signing in…');
    expect(enPending).toBeDisabled();
    expect(enPending).toHaveAttribute('aria-busy', 'true');
    expect(document.title).toBe('Sign in | Aether');
    expect(document.documentElement.lang).toBe('en');
    expect(
      screen.getByRole('heading', { level: 1, name: ENGLISH_COUNTER_LINE }),
    ).toBeVisible();
    expect(screen.getByLabelText('Username')).toBeDisabled();
    expect(screen.getByLabelText('Password')).toBeDisabled();
    expectNoChineseInEnglishMode();

    await user.click(localeButtons().zhButton);
    expect(screen.getByRole('button', { name: /正在登录/ })).toBeDisabled();
    expect(document.title).toBe('登录 | Aether');
    expect(document.documentElement.lang).toBe('zh-Hans');

    await waitFor(() => expect(releaseLogin).toBeDefined());
    await act(async () => {
      releaseLogin?.();
    });
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
    expect(document.title).toBe('Aether console');
    expect(document.documentElement.lang).toBe('en');
  });

  test('Should persist locale across reloads, fall back to Chinese for invalid values and handle blocked storage', async () => {
    localStorage.setItem(LOCALE_KEY, 'en');
    const first = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    expect(
      screen.getByRole('heading', { level: 1, name: ENGLISH_COUNTER_LINE }),
    ).toBeVisible();
    expect(document.title).toBe('Sign in | Aether');
    first.unmount();

    const reloaded = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    expect(
      screen.getByRole('heading', { level: 1, name: ENGLISH_COUNTER_LINE }),
    ).toBeVisible();
    expect(localeButtons().enButton).toHaveAttribute('aria-pressed', 'true');
    reloaded.unmount();

    localStorage.setItem(LOCALE_KEY, 'fr');
    const invalid = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    expect(
      screen.getByRole('heading', { level: 1, name: SLOGAN }),
    ).toBeVisible();
    expect(document.documentElement.lang).toBe('zh-Hans');
    expect(localeButtons().zhButton).toHaveAttribute('aria-pressed', 'true');
    invalid.unmount();
    localStorage.setItem(LOCALE_KEY, 'fr');

    const getSpy = vi
      .spyOn(Storage.prototype, 'getItem')
      .mockImplementation(() => {
        throw new DOMException('blocked', 'SecurityError');
      });
    const setSpy = vi
      .spyOn(Storage.prototype, 'setItem')
      .mockImplementation(() => {
        throw new DOMException('blocked', 'SecurityError');
      });
    try {
      const user = userEvent.setup();
      const blocked = renderRoutes(createRoutes, {
        route: '/login',
        auth: 'unauthenticated',
      });
      expect(
        screen.getByRole('heading', { level: 1, name: SLOGAN }),
      ).toBeVisible();
      await user.click(localeButtons().enButton);
      expect(
        screen.getByRole('heading', { level: 1, name: ENGLISH_COUNTER_LINE }),
      ).toBeVisible();
      expect(document.title).toBe('Sign in | Aether');
      expect(document.documentElement.lang).toBe('en');
      blocked.unmount();
    } finally {
      getSpy.mockRestore();
      setSpy.mockRestore();
    }
  });

  test('Should map zh login errors and toggle localizes a visible 429 error while preserving Retry-After in English', async () => {
    const zhCases = [
      {
        name: '401 invalid_credentials',
        handler: () =>
          HttpResponse.json(
            {
              error: {
                code: 'invalid_credentials',
                message: 'Invalid username or password.',
              },
            },
            { status: 401 },
          ),
        expected: '用户名或密码无效。',
        raw: 'invalid_credentials',
      },
      {
        name: '429 rate_limited',
        handler: () =>
          HttpResponse.json(
            { error: { code: 'rate_limited', message: 'rate_limited raw' } },
            { status: 429, headers: { 'Retry-After': '30' } },
          ),
        expected: '登录尝试过于频繁，请稍后再试。',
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
        expected: '暂时无法登录，请稍后重试。',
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
        expected: '暂时无法登录，请稍后重试。',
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
        expected: '暂时无法登录，请稍后重试。',
        raw: 'invalid_request',
      },
      {
        name: 'network failure',
        handler: () => HttpResponse.error(),
        expected: '暂时无法登录，请稍后重试。',
        raw: 'network_error',
      },
    ];

    for (const scenario of zhCases) {
      worker.resetHandlers();
      worker.use(http.post(authLoginUrl, scenario.handler));
      const user = userEvent.setup();
      const view = renderRoutes(createRoutes, {
        route: '/login',
        auth: 'unauthenticated',
      });
      await fillCredentials('fixture-user', 'wrong-password')(user);
      await user.click(submitButton());

      const alert = await screen.findByRole('alert');
      expect(alert.textContent, scenario.name).toBe(scenario.expected);
      expect(alert.textContent, scenario.name).not.toContain(scenario.raw);
      expect(alert.textContent, scenario.name).not.toContain('wrong-password');
      expect(screen.getAllByRole('alert'), scenario.name).toHaveLength(1);
      expect(view.router.state.location.pathname, scenario.name).toBe('/login');
      expect(submitButton(), scenario.name).toBeEnabled();
      expect(screen.getByLabelText('用户名'), scenario.name).toBeEnabled();
      expect(screen.getByLabelText('密码'), scenario.name).toBeEnabled();
      view.unmount();
    }

    worker.resetHandlers();
    worker.use(
      http.post(authLoginUrl, () =>
        HttpResponse.json(
          { error: { code: 'rate_limited', message: 'slow' } },
          { status: 429, headers: { 'Retry-After': '30' } },
        ),
      ),
    );
    const user = userEvent.setup();
    renderRoutes(createRoutes, { route: '/login', auth: 'unauthenticated' });
    await fillCredentials('fixture-user', 'wrong-password')(user);
    await user.click(submitButton());
    expect((await screen.findByRole('alert')).textContent).toBe(
      '登录尝试过于频繁，请稍后再试。',
    );
    await user.click(localeButtons().enButton);
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Too many sign-in attempts. Please wait 30 seconds and try again.',
    );
  });

  test('Should support keyboard focus order and submit with Enter, then open the console with username and Sign out', async () => {
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });

    const { zhButton, enButton } = localeButtons();
    const username = screen.getByLabelText('用户名');
    const password = screen.getByLabelText('密码');
    const submit = submitButton();
    const unfocusedUsername = {
      border: getComputedStyle(username).borderColor,
      shadow: getComputedStyle(username).boxShadow,
    };
    const unfocusedToggleShadow = getComputedStyle(enButton).boxShadow;

    (document.activeElement as HTMLElement | null)?.blur();
    await user.tab();
    expect(zhButton).toHaveFocus();
    expect(zhButton.className).toContain('focus-visible:ring-2');
    const focusedToggleShadow = getComputedStyle(zhButton).boxShadow;
    expect(getComputedStyle(zhButton).boxShadow).not.toBe(
      unfocusedToggleShadow,
    );
    expect(focusedToggleShadow).not.toBe('none');
    await user.tab();
    expect(enButton).toHaveFocus();
    expect(enButton.className).toContain('focus-visible:ring-2');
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
    const passwordToggle = screen.getByRole('button', { name: '显示密码' });
    expect(passwordToggle).toHaveFocus();
    expect(passwordToggle.className).toContain('focus-visible:ring-2');
    await user.tab();
    expect(submit).toHaveFocus();
    expect(submit.className).toContain('focus-visible:ring');

    await user.type(username, 'fixture-user');
    await user.type(password, `${MOCK_FIXTURE_PASSWORD}{Enter}`);

    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
    expect(router.state.historyAction).toBe('REPLACE');
    expect(document.title).toBe('Aether console');
    expect(document.documentElement.lang).toBe('en');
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
        return HttpResponse.json({ user: MOCK_FIXTURE_USER });
      }),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(submitButton());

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
        return HttpResponse.json({ user: MOCK_FIXTURE_USER });
      }),
    );
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(submitButton());

    const pending = await screen.findByRole('button', {
      name: /正在登录/,
    });
    expect(pending).toBeDisabled();
    expect(pending).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByLabelText('用户名')).toBeDisabled();
    expect(screen.getByLabelText('密码')).toBeDisabled();
    const form = screen.getByLabelText('用户名').closest('form');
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
    await user.click(submitButton());

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe('用户名或密码无效。');
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(alert.textContent).not.toContain('ghost-user');
    expect(alert.textContent).not.toContain('super-secret-pw');
    expect(document.body.textContent).not.toContain('ghost-user');
    expect(document.body.textContent).not.toContain('super-secret-pw');
    expect(router.state.location.pathname).toBe('/login');
    expect(submitButton()).toBeEnabled();
    expect(screen.getByLabelText('用户名')).toBeEnabled();
    expect(screen.getByLabelText('密码')).toBeEnabled();

    // Editing clears the stale error; retrying with the correct password works.
    const password = screen.getByLabelText('密码');
    await user.clear(password);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    await user.type(password, MOCK_FIXTURE_PASSWORD);
    const username = screen.getByLabelText('用户名');
    await user.clear(username);
    await user.type(username, 'fixture-user{Enter}');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
  });

  test('Should map 429, 503, 500, 400 and network errors to clear retryable English messages', async () => {
    localStorage.setItem(LOCALE_KEY, 'en');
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
      await user.click(submitButton());

      const alert = await screen.findByRole('alert');
      expect(alert.textContent, scenario.name).toMatch(scenario.expected);
      expect(alert.textContent, scenario.name).not.toContain(scenario.raw);
      expect(alert.textContent, scenario.name).not.toContain('wrong-password');
      expect(screen.getAllByRole('alert'), scenario.name).toHaveLength(1);
      expect(view.router.state.location.pathname, scenario.name).toBe('/login');
      expect(submitButton(), scenario.name).toBeEnabled();
      expect(screen.getByLabelText('Username'), scenario.name).toBeEnabled();
      expect(screen.getByLabelText('Password'), scenario.name).toBeEnabled();
      view.unmount();
    }
  });

  test('Should support configurable mock login failures and recover after reset', async () => {
    localStorage.setItem(LOCALE_KEY, 'en');
    configureMockAuth({ loginFailure: 'rate_limited', retryAfterSeconds: 12 });
    const user = userEvent.setup();
    const { router } = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'unauthenticated',
    });
    await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
    await user.click(submitButton());

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(
      /Too many sign-in attempts\. Please wait 12 seconds and try again\./,
    );
    expect(router.state.location.pathname).toBe('/login');

    configureMockAuth({ loginFailure: 'none' });
    await user.click(submitButton());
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
    await user.click(submitButton());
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
    await user.click(submitButton());
    await waitFor(() =>
      expect(unsafe.router.state.location.pathname).toBe('/'),
    );
    expect(unsafe.router.state.location.search).toBe('');
    expect(unsafe.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
  });

  test('Should redirect an already authenticated user opening /login to / or safe next with replace and no form flash', async () => {
    localStorage.setItem(LOCALE_KEY, 'zh');
    const root = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'authenticated',
    });
    expect(
      screen.queryByLabelText(/^(Password|密码)$/),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', { name: '登录 Aether' }),
    ).not.toBeInTheDocument();
    expect(document.title).not.toBe('登录 | Aether');
    expect(document.documentElement.lang).toBe('en');
    await waitFor(() => expect(root.router.state.location.pathname).toBe('/'));
    expect(root.router.state.historyAction).toBe('REPLACE');
    expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
    expect(document.title).toBe('Aether console');
    expect(document.documentElement.lang).toBe('en');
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
    await user.click(submitButton());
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
        return HttpResponse.json({ user: MOCK_FIXTURE_USER });
      }),
    );
    const authenticated = renderRoutes(createRoutes, {
      route: '/login',
      auth: 'boot',
    });
    expect(screen.getByRole('status')).toHaveTextContent(
      'Checking your session…',
    );
    expect(
      screen.queryByLabelText(/^(Password|密码)$/),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('heading', {
        name: /^(Sign in to Aether|登录 Aether)$/,
      }),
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
      await screen.findByRole('heading', { name: '登录 Aether' }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('用户名')).toBeVisible();
    expect(document.title).toBe('登录 | Aether');
    expect(document.documentElement.lang).toBe('zh-Hans');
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

    const { toggle } = localeButtons();
    const toggleRect = toggle.getBoundingClientRect();
    const wordmarkRect = screen
      .getByText('Aether', { selector: 'span' })
      .getBoundingClientRect();
    expect(toggleRect.left).toBeGreaterThanOrEqual(wordmarkRect.right);
    expect(toggleRect.top).toBeLessThanOrEqual(wordmarkRect.top + 40);
    expect(toggleRect.right).toBeLessThanOrEqual(heroRect.right + 1);

    const doc = document.documentElement;
    expect(doc.scrollWidth).toBeLessThanOrEqual(doc.clientWidth + 1);
    expect(doc.scrollHeight).toBeLessThanOrEqual(window.innerHeight + 1);
    expect(window.scrollY).toBe(0);
    expectNoHorizontalOverflow();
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
      expectInsideViewport(element, 390);
    }

    const { toggle, zhButton, enButton } = localeButtons();
    const wordmarkRect = screen
      .getByText('Aether', { selector: 'span' })
      .getBoundingClientRect();
    const toggleRect = toggle.getBoundingClientRect();
    expect(toggleRect.left).toBeGreaterThanOrEqual(wordmarkRect.right);
    expect(toggleRect.right).toBeLessThanOrEqual(390);
    for (const button of [zhButton, enButton]) {
      const rect = button.getBoundingClientRect();
      expect(rect.height).toBeGreaterThanOrEqual(44);
      expect(rect.width).toBeGreaterThanOrEqual(44);
    }

    const username = screen.getByLabelText('用户名');
    const password = screen.getByLabelText('密码');
    const submit = submitButton();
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

  test('Should keep the locale toggle accessible, stable and collision-free in both viewports', async () => {
    for (const [width, height] of [
      [1280, 900],
      [390, 844],
    ] as const) {
      localStorage.clear();
      await page.viewport(width, height);
      const user = userEvent.setup();
      const view = renderRoutes(createRoutes, {
        route: '/login',
        auth: 'unauthenticated',
      });
      const { toggle, zhButton, enButton } = localeButtons();
      const hero = document.querySelector<HTMLElement>('[data-login-hero]');
      if (!hero) throw new Error('Login hero missing');
      const wordmarkRect = screen
        .getByText('Aether', { selector: 'span' })
        .getBoundingClientRect();
      const before = {
        toggle: toggle.getBoundingClientRect(),
        zh: zhButton.getBoundingClientRect(),
        en: enButton.getBoundingClientRect(),
        wordmark: wordmarkRect,
        heroTop: hero.getBoundingClientRect().top,
        heroLeft: hero.getBoundingClientRect().left,
      };
      expect(before.toggle.left).toBeGreaterThanOrEqual(before.wordmark.right);
      expect(before.toggle.right).toBeLessThanOrEqual(width);
      for (const rect of [before.zh, before.en]) {
        expect(rect.height).toBeGreaterThanOrEqual(44);
        expect(rect.width).toBeGreaterThanOrEqual(44);
      }
      expect(zhButton.className).toContain('focus-visible:ring-2');
      expect(enButton.className).toContain('focus-visible:ring-2');

      (document.activeElement as HTMLElement | null)?.blur();
      await user.tab();
      expect(zhButton).toHaveFocus();
      await user.tab();
      expect(enButton).toHaveFocus();
      await user.keyboard('{Enter}');
      expect(enButton).toHaveAttribute('aria-pressed', 'true');
      expect(zhButton).toHaveAttribute('aria-pressed', 'false');
      expect(document.documentElement.lang).toBe('en');
      expect(document.title).toBe('Sign in | Aether');

      const after = {
        toggle: toggle.getBoundingClientRect(),
        zh: zhButton.getBoundingClientRect(),
        en: enButton.getBoundingClientRect(),
        heroTop: hero.getBoundingClientRect().top,
        heroLeft: hero.getBoundingClientRect().left,
      };
      expect(
        Math.abs(
          after.toggle.left -
            after.heroLeft -
            (before.toggle.left - before.heroLeft),
        ),
      ).toBeLessThan(1);
      expect(
        Math.abs(
          after.toggle.top -
            after.heroTop -
            (before.toggle.top - before.heroTop),
        ),
      ).toBeLessThan(1);
      expect(Math.abs(after.toggle.width - before.toggle.width)).toBeLessThan(
        1,
      );
      expect(Math.abs(after.zh.width - before.zh.width)).toBeLessThan(1);
      expect(Math.abs(after.en.width - before.en.width)).toBeLessThan(1);
      expect(Math.abs(after.toggle.height - before.toggle.height)).toBeLessThan(
        1,
      );
      expectNoHorizontalOverflow();
      view.unmount();
    }
  });

  test('Should render English default, error and loading layouts without overflow or orphan headline lines at 1280x900 and 390x844', async () => {
    for (const [width, height] of [
      [1280, 900],
      [390, 844],
    ] as const) {
      await page.viewport(width, height);
      localStorage.setItem(LOCALE_KEY, 'en');
      const user = userEvent.setup();
      const view = renderRoutes(createRoutes, {
        route: '/login',
        auth: 'unauthenticated',
      });

      expect(document.title).toBe('Sign in | Aether');
      expect(document.documentElement.lang).toBe('en');
      expectNoChineseInEnglishMode();
      const h1 = screen.getByRole('heading', {
        level: 1,
        name: ENGLISH_COUNTER_LINE,
      });
      const lines = textLineMetrics(h1);
      expect(lines.length, `${width}x${height}`).toBe(2);
      const lineWidths = lines.map((line) => line.width);
      const widest = Math.max(...lineWidths);
      const narrowest = Math.min(...lineWidths);
      expect(narrowest).toBeGreaterThan(widest * 0.5);
      expect(narrowest).toBeGreaterThan(100);
      expectInsideViewport(h1, width);
      expectInsideViewport(screen.getByText(SUPPORTING_COPY_EN), width);
      const card =
        document.querySelector<HTMLElement>('[data-login-card]') ?? null;
      expect(card).not.toBeNull();
      if (!card) throw new Error('Login card missing');
      expectInsideViewport(card, width);
      const chips = screen.getByRole('list', {
        name: 'Aether capabilities',
      });
      expectInsideViewport(chips, width);
      for (const chip of within(chips).getAllByRole('listitem')) {
        expectInsideViewport(chip, width);
      }
      const { toggle, zhButton, enButton } = localeButtons();
      expectInsideViewport(toggle, width);
      const wordmarkRect = screen
        .getByText('Aether', { selector: 'span' })
        .getBoundingClientRect();
      expect(toggle.getBoundingClientRect().left).toBeGreaterThanOrEqual(
        wordmarkRect.right,
      );
      for (const button of [zhButton, enButton]) {
        expect(button.getBoundingClientRect().height).toBeGreaterThanOrEqual(
          44,
        );
        expectInsideViewport(button, width);
      }
      const username = screen.getByLabelText('Username');
      const password = screen.getByLabelText('Password');
      const submit = screen.getByRole('button', { name: 'Sign in' });
      for (const element of [username, password, submit]) {
        expectInsideViewport(element, width);
      }
      expectNoHorizontalOverflow();
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        document.documentElement.clientWidth + 1,
      );

      await fillCredentials('ghost-user', 'wrong-password')(user);
      await user.click(submit);
      const alert = await screen.findByRole('alert');
      expect(alert).toBeVisible();
      expect(alert.textContent).toBe('Invalid username or password.');
      expectInsideViewport(alert, width);
      expectNoHorizontalOverflow();
      expectInsideViewport(submit, width);
      view.unmount();

      worker.resetHandlers();
      let releaseLogin: (() => void) | undefined;
      worker.use(
        http.post(authLoginUrl, async () => {
          await new Promise<void>((resolve) => {
            releaseLogin = resolve;
          });
          return HttpResponse.json({ user: MOCK_FIXTURE_USER });
        }),
      );
      const loadingView = renderRoutes(createRoutes, {
        route: '/login',
        auth: 'unauthenticated',
      });
      await fillCredentials('fixture-user', MOCK_FIXTURE_PASSWORD)(user);
      await user.click(screen.getByRole('button', { name: 'Sign in' }));
      const pending = await screen.findByRole('button', {
        name: /Signing in/,
      });
      expect(pending).toBeDisabled();
      expect(pending).toHaveTextContent('Signing in…');
      expectInsideViewport(pending, width);
      expect(screen.getByLabelText('Username')).toBeDisabled();
      expect(screen.getByLabelText('Password')).toBeDisabled();
      expectNoHorizontalOverflow();
      await waitFor(() => expect(releaseLogin).toBeDefined());
      await act(async () => {
        releaseLogin?.();
      });
      expect(await screen.findByText('No sessions yet')).toBeInTheDocument();
      loadingView.unmount();
      worker.resetHandlers();
    }
  });
});
