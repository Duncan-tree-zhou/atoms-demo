import { AuthApiError } from './auth-api';
import {
  DEFAULT_LOGIN_LOCALE,
  LOGIN_COPY,
  LOGIN_LOCALE_STORAGE_KEY,
  loginErrorMessage,
  readStoredLoginLocale,
  toLoginError,
  writeStoredLoginLocale,
} from './login-i18n';

function fakeStorage(
  initial: Record<string, string> = {},
  options: { throwRead?: boolean; throwWrite?: boolean } = {},
): Storage {
  const data = new Map(Object.entries(initial));
  return {
    get length() {
      return data.size;
    },
    clear: () => data.clear(),
    getItem: (key: string) => {
      if (options.throwRead) throw new DOMException('blocked', 'SecurityError');
      return data.get(key) ?? null;
    },
    key: (index: number) => [...data.keys()][index] ?? null,
    removeItem: (key: string) => {
      data.delete(key);
    },
    setItem: (key: string, value: string) => {
      if (options.throwWrite) {
        throw new DOMException('blocked', 'SecurityError');
      }
      data.set(key, value);
    },
  };
}

describe('Login locale storage helpers', () => {
  test('Should default to zh for missing/invalid values and handle storage exceptions', () => {
    expect(DEFAULT_LOGIN_LOCALE).toBe('zh');
    expect(readStoredLoginLocale(null)).toBe('zh');
    expect(readStoredLoginLocale(fakeStorage())).toBe('zh');
    expect(
      readStoredLoginLocale(fakeStorage({ [LOGIN_LOCALE_STORAGE_KEY]: 'en' })),
    ).toBe('en');
    expect(
      readStoredLoginLocale(fakeStorage({ [LOGIN_LOCALE_STORAGE_KEY]: 'zh' })),
    ).toBe('zh');
    for (const invalid of ['', 'fr', 'EN', 'zh-Hans', 'null']) {
      expect(
        readStoredLoginLocale(
          fakeStorage({ [LOGIN_LOCALE_STORAGE_KEY]: invalid }),
        ),
        invalid,
      ).toBe('zh');
    }
    expect(readStoredLoginLocale(fakeStorage({}, { throwRead: true }))).toBe(
      'zh',
    );
  });

  test('Should persist zh/en under the versioned key and swallow blocked writes', () => {
    const storage = fakeStorage();
    writeStoredLoginLocale('en', storage);
    expect(storage.getItem(LOGIN_LOCALE_STORAGE_KEY)).toBe('en');
    writeStoredLoginLocale('zh', storage);
    expect(storage.getItem(LOGIN_LOCALE_STORAGE_KEY)).toBe('zh');
    expect(storage.length).toBe(1);

    expect(() => writeStoredLoginLocale('en', null)).not.toThrow();
    expect(() =>
      writeStoredLoginLocale('en', fakeStorage({}, { throwWrite: true })),
    ).not.toThrow();
  });
});

describe('Login localized copy and errors', () => {
  test('Should expose the exact zh/en copy matrix', () => {
    expect(LOGIN_COPY.zh).toMatchObject({
      htmlLang: 'zh-Hans',
      title: '登录 | Aether',
      headline: '好想法，值得一个真实的地址。',
      showCounterLine: true,
      counterLine: 'Every idea deserves a real address.',
      supportingCopy:
        '和 Aether 聊聊你想做的东西，它会一步步帮你把它变成可以访问的网站。',
      capabilities: ['Plan first', 'Sandboxed agent', 'Publish in a click'],
      footer: 'Aether · AI app builder console',
      cardHeading: '登录 Aether',
      cardDescription: '使用你的 Aether 账号进入控制台。',
      usernameLabel: '用户名',
      passwordLabel: '密码',
      submitLabel: '登录',
      submittingLabel: '正在登录…',
      languageSwitcherLabel: '切换语言',
    });
    expect(LOGIN_COPY.en).toMatchObject({
      htmlLang: 'en',
      title: 'Sign in | Aether',
      headline: 'Every idea deserves a real address.',
      showCounterLine: false,
      supportingCopy:
        'Tell Aether what you want to build — it will guide you, step by step, into a website the world can visit.',
      capabilities: ['Plan first', 'Sandboxed agent', 'Publish in a click'],
      footer: 'Aether · AI app builder console',
      cardHeading: 'Sign in to Aether',
      cardDescription: 'Use your Aether account to open the console.',
      usernameLabel: 'Username',
      passwordLabel: 'Password',
      submitLabel: 'Sign in',
      submittingLabel: 'Signing in…',
      languageSwitcherLabel: 'Switch language',
      zhOptionText: 'ZH',
      enOptionText: 'EN',
    });
  });

  test('Should map auth errors to structured kinds without losing Retry-After', () => {
    expect(toLoginError(new Error('boom'))).toEqual({
      kind: 'unavailable',
      retryAfterSeconds: null,
    });
    expect(
      toLoginError(new AuthApiError('invalid_credentials', 'bad', 401)),
    ).toEqual({ kind: 'invalid_credentials', retryAfterSeconds: null });
    expect(
      toLoginError(new AuthApiError('invalid_request', 'bad', 400)),
    ).toEqual({ kind: 'invalid_request', retryAfterSeconds: null });
    expect(
      toLoginError(new AuthApiError('network_error', 'offline', 0)),
    ).toEqual({ kind: 'network', retryAfterSeconds: null });
    expect(
      toLoginError(new AuthApiError('rate_limited', 'slow down', 429, 30)),
    ).toEqual({ kind: 'rate_limited', retryAfterSeconds: 30 });
    expect(
      toLoginError(new AuthApiError('internal_error', 'boom', 500)),
    ).toEqual({ kind: 'unavailable', retryAfterSeconds: null });
    expect(toLoginError(new AuthApiError('login_failed', 'boom', 200))).toEqual(
      { kind: 'unavailable', retryAfterSeconds: null },
    );
  });

  test('Should render localized error copy preserving exact English messages and Retry-After', () => {
    expect(loginErrorMessage(null, 'zh')).toBeNull();
    expect(
      loginErrorMessage(
        { kind: 'invalid_credentials', retryAfterSeconds: null },
        'zh',
      ),
    ).toBe('用户名或密码无效。');
    expect(
      loginErrorMessage({ kind: 'rate_limited', retryAfterSeconds: 30 }, 'zh'),
    ).toBe('登录尝试过于频繁，请稍后再试。');
    for (const kind of ['invalid_request', 'network', 'unavailable'] as const) {
      expect(
        loginErrorMessage({ kind, retryAfterSeconds: null }, 'zh'),
        kind,
      ).toBe('暂时无法登录，请稍后重试。');
    }

    expect(
      loginErrorMessage(
        { kind: 'invalid_credentials', retryAfterSeconds: null },
        'en',
      ),
    ).toBe('Invalid username or password.');
    expect(
      loginErrorMessage({ kind: 'rate_limited', retryAfterSeconds: 30 }, 'en'),
    ).toBe('Too many sign-in attempts. Please wait 30 seconds and try again.');
    expect(
      loginErrorMessage({ kind: 'rate_limited', retryAfterSeconds: 1 }, 'en'),
    ).toBe('Too many sign-in attempts. Please wait 1 second and try again.');
    expect(
      loginErrorMessage(
        { kind: 'rate_limited', retryAfterSeconds: null },
        'en',
      ),
    ).toBe('Too many sign-in attempts. Please wait a moment and try again.');
    expect(
      loginErrorMessage(
        { kind: 'invalid_request', retryAfterSeconds: null },
        'en',
      ),
    ).toBe(
      'The sign-in request was not valid. Check your username and password and try again.',
    );
    expect(
      loginErrorMessage({ kind: 'network', retryAfterSeconds: null }, 'en'),
    ).toBe('Could not reach the server. Check your connection and try again.');
    expect(
      loginErrorMessage({ kind: 'unavailable', retryAfterSeconds: null }, 'en'),
    ).toBe('Sign in is temporarily unavailable. Please try again.');
  });
});
